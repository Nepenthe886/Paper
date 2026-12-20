#!/usr/bin/env node
/**
 * SO-ARM101 本地控制台 —— 后端
 * 仅使用 Node 内置模块；串口驱动复用官方 STS32XX-Firmware/host/servo-driver。
 *
 * 用法:
 *   node server/index.mjs                 # 真实硬件模式（需要已接好串口）
 *   node server/index.mjs --mock          # 模拟模式（无硬件演示/开发）
 *   node server/index.mjs --port 8231 --host 0.0.0.0
 *
 * 设计:
 *  - REST 用于操作 (/api/...)
 *  - SSE (/api/events) 推送状态、日志、任务进度
 *  - 校准/烧录类危险操作复用官方 CLI（node tools/settings/cli.js ...），通过 stdin/stdout 代理
 */
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { solveIK as hkSolveIK, fk as hkFk, ARM_JOINT_NAMES as HK_ARM_JOINT_NAMES, JOINT_NAMES as HK_JOINT_NAMES, URDF_LIMITS as HK_URDF_LIMITS } from './harness_kinematics.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const APP_ROOT = path.resolve(__dirname, '..')
const WEB_ROOT = path.join(APP_ROOT, 'web')
const TOOLCHAIN = process.env.SOARM_TOOLCHAIN || path.resolve(APP_ROOT, '..', 'STS32XX-Firmware')
const CONTROL_ROOT = path.resolve(APP_ROOT, '..', 'so-arm101-control')
const BUS_LIB_PATH = path.join(CONTROL_ROOT, 'scripts', 'lib', 'bus.cjs')
const CLI_PRELOAD = path.join(CONTROL_ROOT, 'scripts', 'lib', 'cli-preload.cjs')

const argv = process.argv.slice(2)
const flag = (name) => argv.includes(name)
const opt = (name, dflt) => { const i = argv.indexOf(name); return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt }
const BUILD = '2026-12-15-g'
const MOCK = flag('--mock') || process.env.SOARM_MOCK === '1'
// 安全模型：真实硬件默认只读；页面右上角「解锁运动」可在运行中临时开启校准/遥操作/写 EEPROM。
// 兼容启动参数 --allow-motion（可选，一般用 UI 解锁即可）。
let motionUnlocked = flag('--allow-motion') || process.env.SOARM_ALLOW_MOTION === '1'
const motionAllowed = () => MOCK || motionUnlocked
let PORT = Number(opt('--port', process.env.PORT || 8231))
const EXPLICIT_PORT = argv.includes('--port') || Boolean(process.env.PORT)
const HOST = opt('--host', process.env.HOST || '0.0.0.0')
const BAUD = 1_000_000
const STABLE = { leader: '/dev/soarm101-leader', follower: '/dev/soarm101-follower' }

const logLines = []
const LOG_DIR = path.join(APP_ROOT, 'logs')
const logFilePath = () => path.join(LOG_DIR, `ui-${new Date().toISOString().slice(0, 10)}.log`)
let logStream = null
let logStreamDay = ''
let fileLogDisabled = process.env.SOARM_NO_FILE_LOG === '1'
function writeLogFile(line) {
  if (fileLogDisabled) return
  try {
    const day = new Date().toISOString().slice(0, 10)
    if (!logStream || logStreamDay !== day) {
      fs.mkdirSync(LOG_DIR, { recursive: true })
      if (logStream) { try { logStream.end() } catch {} }
      logStream = fs.createWriteStream(logFilePath(), { flags: 'a' })
      logStreamDay = day
      logStream.on('error', (error) => {
        fileLogDisabled = true
        try { logStream.destroy() } catch {}
        logStream = null
        console.error('日志文件写入失败，已禁用文件日志（服务继续运行）: ' + error.message)
      })
    }
    logStream.write(`${new Date().toISOString()} ${line}\n`)
  } catch (error) {
    fileLogDisabled = true
    console.error('日志文件写入异常，已禁用文件日志（服务继续运行）: ' + error.message)
  }
}

function log(line) {
  const text = String(line)
  for (const part of text.split(/\r?\n/)) {
    if (!part.trim()) continue
    logLines.push(`[${new Date().toLocaleTimeString('zh-CN', { hour12: false })}] ${part}`)
  }
  if (logLines.length > 2000) logLines.splice(0, logLines.length - 2000)
  writeLogFile(text)
  broadcast('log', { line: text })
}

/* ---------------- SSE ---------------- */
const sseClients = new Set()
function broadcast(event, data) {
  const payload = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
  for (const res of sseClients) { try { res.write(payload) } catch { sseClients.delete(res) } }
}

/* ---------------- 状态 ---------------- */
const roles = {
  leader:   { role: 'leader',   connected: false, port: null, driver: null, motors: [], error: null },
  follower: { role: 'follower', connected: false, port: null, driver: null, motors: [], error: null },
}
const jobs = new Map()          // jobId -> job
let teleop = { active: false, mode: null, jobId: null, startedAt: null }
let mockTeleopInterval = null
function publicJob(job) {
  if (!job) return null
  return { id: job.id, kind: job.kind, status: job.status, phase: job.phase, startedAt: job.startedAt, role: job.role, ids: job.ids, mockStep: job.mockStep }
}
let lastError = null

function snapshot() {
  return {
    build: BUILD,
    mock: MOCK,
    motionAllowed: motionAllowed(),
    readonly: !MOCK && !motionAllowed(),
    unlockable: !MOCK,
    toolchain: TOOLCHAIN,
    toolchainOk: fs.existsSync(path.join(TOOLCHAIN, 'package.json')),
    roles: {
      leader: { connected: roles.leader.connected, port: roles.leader.port, motors: roles.leader.motors, error: roles.leader.error },
      follower: { connected: roles.follower.connected, port: roles.follower.port, motors: roles.follower.motors, error: roles.follower.error },
    },
    teleop,
    jobs: [...jobs.values()].map(publicJob),
    lanUrls: lanUrls(),
    lastError,
  }
}
function lanUrls() {
  const urls = []
  for (const list of Object.values(os.networkInterfaces())) {
    for (const ni of list || []) {
      if (ni.family === 'IPv4' && !ni.internal) urls.push(`http://${ni.address}:${PORT}`)
    }
  }
  return [`http://localhost:${PORT}`, ...urls]
}

/* ---------------- 驱动：真实 / 模拟 ---------------- */
function loadDriverModule() {
  const req = createRequire(path.join(TOOLCHAIN, 'package.json'))
  try { return req('sts32xx-servo-driver') } catch { return req(path.join(TOOLCHAIN, 'host', 'servo-driver')) }
}
function loadBusLib() {
  const req = createRequire(import.meta.url)
  try { return req(BUS_LIB_PATH) } catch { return null }
}

const READ_KEYS = ['firmwareMajor', 'firmwareMinor', 'presentPosition', 'presentVoltage', 'presentTemperature', 'servoStatus', 'moving', 'torqueEnable']

class RealBus {
  constructor(port) { this.port = port; this.servo = null; this.ids = [] }
  async connect() {
    // 官方驱动首次 discover 在本机 CH343 上会丢首帧：优先用我们的"预热+重试"助手
    const lib = loadBusLib()
    if (lib?.connectBus) {
      const { servo, ids } = await lib.connectBus(this.port, { baudRate: BAUD, discovery: { expectedCount: 6 } })
      this.servo = servo
      this.ids = [...ids].sort((a, b) => a - b)
      this.alarms = new Map()
      this.firmware = await this._readFirmware()
      return this.ids
    }
    const { StsServo } = loadDriverModule()
    this.servo = new StsServo({ serial: { path: this.port, baudRate: BAUD } })
    const found = await this.servo.connect()
    this.ids = [...found.ids].sort((a, b) => a - b)
    this.alarms = found.alarms || new Map()
    this.firmware = await this._readFirmware()
    return this.ids
  }
  async _readFirmware() {
    if (!this.ids.length) return null
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const v = await busReadManyMap(this.servo, this.ids, ['firmwareMajor', 'firmwareMinor'], { timeoutMs: 400 })
        const first = Object.values(v || {}).find(x => x && Number.isInteger(x.firmwareMajor))
        if (first && Number.isInteger(first.firmwareMajor)) return { major: first.firmwareMajor, minor: first.firmwareMinor }
      } catch {}
      await new Promise(r => setTimeout(r, 120))
    }
    return null
  }
  async read() {
    const out = []
    for (const id of this.ids) {
      try {
        let v
        for (let attempt = 0; attempt < 3; attempt++) {
          try { v = await this.servo.bus.read(id, READ_KEYS, { timeoutMs: 120 }); break } catch (e) { if (attempt === 2) throw e }
        }
        out.push({ id, ...v, voltage: (v.presentVoltage / 10).toFixed(1) })
      } catch (e) { out.push({ id, error: e.message }) }
    }
    return out
  }
  async estop() {
    const { StsServo } = loadDriverModule()
    void StsServo
    for (const id of this.ids) {
      try { await this.servo.bus.write(id, { torqueEnable: 0 }) } catch (e) { log(`急停: ID ${id} 写力矩失败: ${e.message}`) }
    }
  }
  async close() { try { await this.servo.close() } catch {} }
}

class MockBus {
  constructor(port) { this.port = port; this.ids = [1, 2, 3, 4, 5, 6]; this.pos = {}; this.target = {}; this.teleopPhase = 0 }
  async connect() {
    for (const id of this.ids) { this.pos[id] = 2048; this.target[id] = 2048 }
    return this.ids
  }
  async read() {
    // 简单一阶趋近，模拟真实运动
    for (const id of this.ids) {
      const t = this.target[id] ?? this.pos[id]
      this.pos[id] = Math.round(this.pos[id] + (t - this.pos[id]) * 0.25)
    }
    const isLeader = this.port.includes('leader')
    if (teleop.active && isLeader) {
      this.teleopPhase += 0.08
      const wave = Math.round(Math.sin(this.teleopPhase) * 400)
      this.ids.forEach((id, i) => { this.pos[id] = 2048 + Math.round(wave * (1 - i * 0.12)) })
      const follower = roles.follower.driver
      if (follower && follower.setMockTargets) follower.setMockTargets(this.pos)
    }
    return this.ids.map(id => ({
      id, presentPosition: this.pos[id], presentVoltage: 120, presentTemperature: 33,
      servoStatus: 0, firmwareMajor: 9, firmwareMinor: 0, moving: this.target[id] !== this.pos[id] ? 1 : 0, torqueEnable: 1,
      voltage: '12.0',
    }))
  }
  setMockTargets(pos) { for (const [k, v] of Object.entries(pos)) this.target[k] = v }
  async estop() { for (const id of this.ids) this.target[id] = this.pos[id]; log('【模拟】已断力矩（急停）') }
  async close() {}
}

/* ---------------- 连接管理 ---------------- */
let pollTimer = null
let heartbeatTimer = null
const sleepMs = ms => new Promise(res => setTimeout(res, ms))
let busOpChain = Promise.resolve()
function serializeBusOp(fn) {
  const run = busOpChain.then(fn, fn)
  busOpChain = run.catch(() => {})
  return run
}
async function connectRole(role, port) {
  return serializeBusOp(async () => {
    const r = roles[role]; if (!r) throw new Error('未知角色: ' + role)
    if (r.connected) await disconnectRoleInner(role)
    let bus = null, lastErr = null
    // 断开后串口锁释放有延迟：遇到 lock port 自动重试（最多约 2.5s）
    for (let attempt = 0; attempt < 10; attempt++) {
      bus = MOCK ? new MockBus(port) : new RealBus(port)
      try {
        const ids = await bus.connect()
        r.closing = false
        r.connected = true; r.port = port; r.driver = bus; r.ids = ids; r.motors = []; r.error = null; r.firmware = bus.firmware || null
        log(`[${role}] 已连接 ${port}，发现 ${ids.length} 个舵机${ids.length ? ': ' + ids.join(',') : '（检查供电/总线接线）'}${r.firmware ? `，固件 ${r.firmware.major}.${r.firmware.minor}` : ''}`)
        r.motors = await bus.read().catch(() => [])
        if (MOCK) {
          // 模拟模式下自动给一点初始位置差异，便于看状态表
          ids.forEach((id, i) => bus.setMockTargets({ [id]: 2048 + (i % 3) * 120 }))
        }
        broadcast('state', snapshot()); return ids
      } catch (e) {
        lastErr = e
        try { await bus.close() } catch {}
        bus = null
        const lockBusy = /lock port|Resource temporarily unavailable/i.test(String(e.message))
        if (!lockBusy || attempt === 9) break
        await sleepMs(250)
      }
    }
    r.connected = false; r.driver = null; r.port = null; r.motors = []; r.error = lastErr?.message || '连接失败'
    log(`[${role}] 连接失败: ${r.error}`)
    broadcast('state', snapshot()); throw lastErr || new Error('连接失败')
  })
}
async function disconnectRoleInner(role) {
  const r = roles[role]; if (!r) return
  r.closing = true
  // 等待正在进行的轮询读取结束，避免关闭时串口仍被占用
  if (r.reading) { try { await r.reading } catch {} }
  if (r.connected && r.driver) {
    for (let attempt = 0; attempt < 4; attempt++) {
      try { await r.driver.close(); break }
      catch (e) { if (attempt === 3) log(`[${role}] 关闭串口告警: ${e.message}`); await sleepMs(150) }
    }
  }
  r.connected = false; r.driver = null; r.port = null; r.ids = []; r.motors = []
  log(`[${role}] 已断开`)
  broadcast('state', snapshot())
}
async function disconnectRole(role) { return serializeBusOp(() => disconnectRoleInner(role)) }
let busQuiet = 0
async function withBusQuiet(fn) { busQuiet++; try { return await fn() } finally { busQuiet-- } }

function startPolling() {
  if (pollTimer) return
  if (heartbeatTimer) clearInterval(heartbeatTimer)
  heartbeatTimer = setInterval(() => { try { broadcast('state', snapshot()) } catch {} }, 2000)
  pollTimer = setInterval(async () => {
    let changed = false
    if (busQuiet > 0) return
    for (const role of ['leader', 'follower']) {
      const r = roles[role]
      if (!r.connected || !r.driver || r.closing) continue
      try { r.reading = r.driver.read(); r.motors = await r.reading; changed = true } catch (e) { r.error = e.message } finally { r.reading = null }
    }
    if (changed) broadcast('state', snapshot())
  }, 500)
}

/* ---------------- 进程级错误日志（不因未捕获异常静默退出） ---------------- */
process.on('uncaughtException', (err) => {
  try { log('[崩溃] uncaughtException: ' + (err && err.stack || err)) } catch {}
  try { console.error('[崩溃] uncaughtException:', err) } catch {}
})
process.on('unhandledRejection', (err) => {
  try { log('[崩溃] unhandledRejection: ' + (err && err.stack || err)) } catch {}
  try { console.error('[崩溃] unhandledRejection:', err) } catch {}
})

/* ---------------- 端口枚举 ---------------- */
async function listPorts() {
  const known = new Set()
  const rows = []
  const add = (path, label, extra = {}) => {
    if (!path || known.has(path)) return; known.add(path)
    rows.push({ path, label: label || path, ...extra })
  }
  for (const [role, p] of Object.entries(STABLE)) {
    if (MOCK || fs.existsSync(p)) add(p, `${role === 'leader' ? '主臂 leader' : '从臂 follower'} (${p})`, { stable: true, roleHint: role })
  }
  if (!MOCK) {
    // 用 sysfs 枚举串口（不依赖 serialport 包的 list()，避免版本差异导致枚举失败）
    const SERIAL_HINTS = { '5C93131397': 'follower', '5CF7066707': 'leader' }
    try {
      const ttyDir = '/sys/class/tty'
      for (const dev of fs.readdirSync(ttyDir)) {
        if (!/^tty(ACM|USB)\d+$/.test(dev)) continue
        const devPath = '/dev/' + dev
        let serial = null
        let p = fs.realpathSync(path.join(ttyDir, dev, 'device'))
        for (let i = 0; i < 6 && p && p !== '/'; i++) {
          try { serial = fs.readFileSync(path.join(p, 'serial'), 'utf8').trim(); break } catch {}
          p = path.dirname(p)
        }
        if (!serial) continue
        const role = SERIAL_HINTS[serial]
        add(devPath, `${devPath} S/N ${serial}`, { serialNumber: serial, roleHint: role })
      }
    } catch (e) { log('串口枚举失败: ' + e.message) }
  }
  if (MOCK) { add('/dev/soarm101-follower', '从臂 follower (mock)', { mock: true }); add('/dev/soarm101-leader', '主臂 leader (mock)', { mock: true }) }
  return rows
}

/* ---------------- 任务：备份 / 校准 / 遥操作 ---------------- */
let jobSeq = 0
function createJob(kind, extra = {}) {
  const job = { id: `${kind}-${++jobSeq}`, kind, status: 'running', phase: extra.phase || 'start', startedAt: Date.now(), child: null, ...extra }
  jobs.set(job.id, job)
  broadcast('job', publicJob(job))
  return job
}
function setPhase(job, phase, message) { job.phase = phase; broadcast('job', publicJob(job)); if (message) log(message) }
function finishJob(job, status = 'done', message = null) {
  job.status = status; if (message) log(message); broadcast('job', publicJob(job))
  setTimeout(() => jobs.delete(job.id), 60_000)
}

function spawnToolchain(job, args, { onLine, autoFinish = true } = {}) {
  const env = { ...process.env }
  try { if (fs.existsSync(CLI_PRELOAD)) env.NODE_OPTIONS = [env.NODE_OPTIONS, `--require ${CLI_PRELOAD}`].filter(Boolean).join(' ') } catch {}
  const child = spawn(process.execPath, args, { cwd: TOOLCHAIN, stdio: ['pipe', 'pipe', 'pipe'], env })
  job.child = child
  const emit = (buf) => {
    const text = buf.toString()
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue
      log(`[${job.kind}] ${line}`)
      if (onLine) onLine(line)
    }
  }
  child.stdout.on('data', emit); child.stderr.on('data', emit)
  child.on('exit', (code) => {
    job.child = null
    if (!autoFinish) return
    if (job.status !== 'running') return
    if (code === 0) finishJob(job, 'done', `[${job.kind}] 完成`)
    else finishJob(job, 'error', `[${job.kind}] 退出码 ${code}`)
  })
  child.on('error', (e) => finishJob(job, 'error', `[${job.kind}] 启动失败: ${e.message}`))
  return child
}

async function startBackup(role) {
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  const job = createJob('backup', { role })
  try { fs.mkdirSync(path.join(TOOLCHAIN, 'tools/settings/backups', role), { recursive: true }) } catch {}
  const ids = (r.motors || []).map(m => m.id)
  if (!ids.length) throw new Error('总线上没有发现舵机，无法备份')
  if (MOCK) {
    log(`【模拟】开始备份 ${ids.length} 个舵机: ${ids.join(',')}`)
    let i = 0
    const t = setInterval(() => {
      if (i >= ids.length) { clearInterval(t); finishJob(job, 'done', '【模拟】备份完成') ; return }
      log(`【模拟】已备份 ID ${ids[i]}`); i++
    }, 400)
    return job
  }
  let idx = 0
  const next = () => {
    if (idx >= ids.length) { finishJob(job, 'done', `备份完成：${ids.length} 个舵机`); return }
    const id = ids[idx++]
    setPhase(job, `backup-${id}`)
    spawnToolchain(job, ['tools/settings/cli.js', 'backup', '--port', r.port, '--id', String(id), '--file', `tools/settings/backups/${role}/servo-${id}.json`], {
      autoFinish: false,
    }).on('exit', (code) => {
      if (job.status !== 'running') return
      if (code === 0) next(); else finishJob(job, 'error', `备份 ID ${id} 失败（退出码 ${code}）`)
    })
  }
  next()
  return job
}

async function startCalibrate(role, ids) {
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再试。')
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  const job = createJob('calibrate', { role, ids: ids || [] })
  const idList = ids && ids.length ? ids.join(',') : (r.motors || []).map(m => m.id).join(',')
  if (MOCK) {
    setPhase(job, 'reference', '【模拟】校准 步骤1/2：把各关节摆到可重复的参考位姿（SO-101 参考图），扶稳后点「确认/Enter」')
    job.mockStep = 'reference'
    return job
  }
  if (!idList) throw new Error('没有可校准的舵机 ID')
  log(`开始校准：role=${role} port=${r.port} ids=${idList}`)
  spawnToolchain(job, ['tools/settings/cli.js', 'calibrate', '--port', r.port, '--ids', idList, '--file', 'tools/settings/calibrations/arm.json'])
  setPhase(job, 'step1')
  return job
}

async function jobInput(jobId, text) {
  const job = jobs.get(jobId)
  if (!job) throw new Error('任务不存在')
  if (MOCK) {
    if (job.kind === 'calibrate') {
      if (job.mockStep === 'reference') {
        job.mockStep = 'limits'
        setPhase(job, 'limits', '【模拟】已保存参考位姿（各关节=2048）。步骤2/2：逐个关节从一端缓慢扫到另一端，完成后点「确认/Enter」')
      } else {
        job.mockStep = 'done'
        finishJob(job, 'done', '【模拟】校准完成：偏移+限位已保存（真实模式会写入舵机 EEPROM）')
      }
    }
    return job
  }
  if (job.child && job.child.stdin.writable) { job.child.stdin.write((text ?? '') + '\n'); log(`[${job.kind}] > ${text ?? 'Enter'}`) }
  return job
}
async function stopJob(jobId) {
  const job = jobs.get(jobId); if (!job) return
  job.status = 'cancelled'
  if (job.child) { try { job.child.kill('SIGINT') } catch {} }
  finishJob(job, 'cancelled', `[${job.kind}] 已取消`)
}

async function startTeleop() {
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再试。')
  if (teleop.active) throw new Error('遥操作已在运行')
  const L = roles.leader, F = roles.follower
  if (!L.connected || !F.connected) throw new Error('需要 leader 和 follower 都已连接')
  if (!MOCK) {
    if (!F.firmware) { try { F.firmware = await F.driver._readFirmware() } catch {} }
    if (!F.firmware) {
      throw new Error('读取 follower 固件版本失败。官方遥操作要求 v9；你的机械臂大概率是原厂固件，请改用「Legacy 遥操作（原厂固件）」按钮。')
    }
    if (F.firmware.major !== 9) {
      throw new Error(`官方主从遥操作要求 follower 固件为 v9 扩展固件（当前 ${F.firmware.major}.${F.firmware.minor}）。请使用「Legacy 遥操作（原厂固件）」按钮。`)
    }
  }
  const job = createJob('teleop')
  teleop = { active: true, mode: MOCK ? 'mock' : 'real', jobId: job.id, startedAt: Date.now() }
  broadcast('state', snapshot())
  if (MOCK) {
    mockTeleopInterval = setInterval(() => { log('【模拟】主从遥操作运行中…（拖动主臂 → 从臂跟随）') }, 5000)
    log('【模拟】遥操作已开始：主臂状态会映射到从臂')
    return { job: publicJob(job), teleop }
  }
  // 关键：遥操作 CLI 需要独占串口，先断开本 UI 进程持有的串口连接
  const ports = { leader: L.port || STABLE.leader, follower: F.port || STABLE.follower }
  await disconnectRole('leader')
  await disconnectRole('follower')
  await new Promise(r => setTimeout(r, 350))
  log('已释放串口，交给遥操作进程')
  const cfg = {
    leaderPort: ports.leader, followerPort: ports.follower, baudRate: BAUD, hz: 30, maxAgeMs: 100, acceleration: 1000, rampTimeMs: 50,
    joints: [1, 2, 3, 4, 5, 6].map(id => ({ leaderId: id, followerId: id, mapping: 'angle', direction: 1 })),
    profiles: Object.fromEntries([1, 2, 3, 4, 5, 6].map(id => [String(id), '../../host/arm-control/profile.example.json'])),
  }
  const cfgPath = path.join(TOOLCHAIN, 'tools/teleoperation/controller.local.json')
  fs.writeFileSync(cfgPath, JSON.stringify(cfg, null, 2))
  log(`已生成遥操作配置: ${cfgPath}`)
  const child = spawnToolchain(job, ['tools/teleoperation/cli.js', 'tools/teleoperation/controller.local.json', '--run'], { autoFinish: false })
  child.on('exit', async (code) => {
    if (teleop.jobId !== job.id) return
    teleop = { active: false, mode: null, jobId: null, startedAt: null }
    finishJob(job, code === 0 ? 'done' : 'error', code === 0 ? '[teleop] 遥操作结束（从臂保持 hold）' : `[teleop] 退出码 ${code}（检查日志）`)
    broadcast('state', snapshot())
    log('遥操作进程已退出，2 秒后自动重连串口…')
    await new Promise(r => setTimeout(r, 2000))
    for (const role of ['leader', 'follower']) {
      if (!roles[role].connected) {
        try { await connectRole(role, ports[role]); log(`[${role}] 已自动重连 ${ports[role]}`) }
        catch (e) { log(`[${role}] 自动重连失败: ${e.message}`) }
      }
    }
  })
  return { job, teleop }
}
async function stopTeleop() {
  if (teleop.mode === 'legacy') { await legacyTeleopStop(false); return }
  if (!teleop.active) return
  const job = jobs.get(teleop.jobId)
  if (mockTeleopInterval) { clearInterval(mockTeleopInterval); mockTeleopInterval = null }
  if (job) { job.status = 'cancelled'; if (job.child) { try { job.child.kill('SIGINT') } catch {} } finishJob(job, 'cancelled', '遥操作已停止') }
  teleop = { active: false, mode: null, jobId: null, startedAt: null }
  log('遥操作已停止（从臂保持当前 hold 位置；如需完全断电请按急停）')
  broadcast('state', snapshot())
}


/* ---------------- URDF 手势校准 ---------------- */
const CAL_JOINTS = [
  { servoId: 1, name: 'shoulder_pan',  label: '肩部旋转' },
  { servoId: 2, name: 'shoulder_lift', label: '肩部抬升' },
  { servoId: 3, name: 'elbow_flex',    label: '肘部弯曲' },
  { servoId: 4, name: 'wrist_flex',    label: '腕部俯仰' },
  { servoId: 5, name: 'wrist_roll',    label: '腕部旋转' },
  { servoId: 6, name: 'gripper',       label: '夹爪' },
]
// 手势定义（URDF 弧度，均为易摆姿态；参考零位 = 行程中点）
const CAL_GESTURES = [
  {
    id: 'ref',
    name: '参考姿态（手臂水平、夹爪闭合）',
    hint: '与照片一致：底座竖直，大臂和小臂水平伸直向前，腕部顺直，夹爪闭合',
    angles: { shoulder_pan: 0, shoulder_lift: 1.3, elbow_flex: -1.25, wrist_flex: -0.05, wrist_roll: 0, gripper: -0.1745 },
  },
]
const CAL_MIN_GESTURES = 1
// 参考姿态/滑块数值统一使用 leader 的关节量程（夹爪 0=闭合）；follower 仅在 3D 渲染时换算
function gestureAnglesFor(role) {
  const base = { ...CAL_GESTURES[0].angles }
  base.gripper = 0
  return base
}
const calSessions = new Map()   // role -> { captures: Map, computed }
function calSession(role) {
  if (!calSessions.has(role)) calSessions.set(role, { captures: new Map(), computed: null })
  return calSessions.get(role)
}
const wrap4096 = (v) => ((v % 4096) + 4096) % 4096
const normalizeCorrection = (v) => { const w = wrap4096(v); return w > 2047 ? w - 4096 : w }

async function calibrationCapture(role, gestureId) {
  const gesture = CAL_GESTURES.find(g => g.id === gestureId)
  if (!gesture) throw new Error('未知手势: ' + gestureId)
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  let positions = {}
  if (MOCK) {
    const dirs = { 1: 1, 2: 1, 3: 1, 4: 1, 5: -1, 6: 1 }
    for (const j of CAL_JOINTS) {
      positions[j.servoId] = Math.round(2048 + 651.9 * gestureAnglesFor(role)[j.name] * dirs[j.servoId] + (Math.random() - 0.5) * 2)
    }
  } else {
    r.motors = await r.driver.read().catch(() => r.motors)
    for (const m of r.motors) if (!m.error) positions[m.id] = m.presentPosition
    if (!Object.keys(positions).length) throw new Error('未读到舵机位置，无法采集')
  }
  const session = calSession(role)
  session.captures.set(gestureId, { angles: gesture.angles, positions, at: new Date().toISOString() })
  session.computed = null
  log(`[手势校准] ${role} 采集「${gesture.name}」: ` + Object.entries(positions).map(([id, p]) => `M${id}=${p}`).join(' '))
  return { gestureId, positions, count: session.captures.size }
}

async function calibrationCompute(role) {
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  const session = calSession(role)
  const gesture = CAL_GESTURES[0]
  const ref = session.captures.get(gesture.id)
  if (!ref) throw new Error(`请先采集「${gesture.name}」`)
  const result = { role, gesture: gesture.id, joints: [] }
  for (const joint of CAL_JOINTS) {
    const id = joint.servoId
    const reportedRef = ref.positions[id]
    if (!Number.isInteger(reportedRef)) throw new Error(`M${id} 没有有效读数，请重新采集`)
    let oldCorrection = 0
    if (!MOCK) {
      try {
        const read = await r.driver.servo.bus.read(id, ['positionCorrection'], { timeoutMs: 250 })
        oldCorrection = Number(read.positionCorrection)
      } catch (error) {
        throw new Error(`读取 M${id} 当前偏移失败: ${error.message}（可重试）`)
      }
    }
    const newCorrection = normalizeCorrection(reportedRef + oldCorrection - 2048)
    result.joints.push({ servoId: id, name: joint.name, label: joint.label, reportedRef, oldCorrection, newCorrection })
  }
  result.ready = true
  session.computed = result
  log(`[校准] 已计算 ${result.joints.length} 个电机的归零偏移（未写入）`)
  return result
}

async function calibrationApply(role, confirm) {
  if (confirm !== 'APPLY') throw new Error('写入需要 confirm="APPLY"')
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再写入。')
  const computed = calSession(role).computed
  if (!computed?.ready) throw new Error('请先点击「计算偏移」')
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  const job = createJob('calibrate-apply', { role })
  log(`[手势校准] 开始写入 ${role} 的归零偏移（positionCorrection）…`)
  try {
    for (const j of computed.joints) {
      if (MOCK) { log(`【模拟】M${j.servoId} ${j.label}: positionCorrection ${j.oldCorrection} → ${j.newCorrection}`); j.verified = true; continue }
      await r.driver.servo.settings.save(j.servoId, { positionCorrection: j.newCorrection }, { verify: true })
      const after = Number((await r.driver.servo.bus.read(j.servoId, ['positionCorrection'], { timeoutMs: 250 })).positionCorrection)
      if (after !== j.newCorrection) throw new Error(`M${j.servoId} 写入校验失败：读回 ${after} ≠ ${j.newCorrection}`)
      j.verified = true
      log(`[手势校准] M${j.servoId} ${j.label}: ${j.oldCorrection} → ${j.newCorrection} ✓`)
    }
    const dir = path.join(CONTROL_ROOT, 'calibrations')
    try {
      fs.mkdirSync(dir, { recursive: true })
      const file = path.join(dir, `${role}-${new Date().toISOString().replaceAll(':', '-')}.json`)
      fs.writeFileSync(file, JSON.stringify({
        format: 'soarm101-gesture-calibration', version: 1, createdAt: new Date().toISOString(),
        mock: MOCK, role, gestures: computed.capturedGestures, joints: computed.joints,
        note: 'positionCorrection 已写入舵机 EEPROM；参考零位时应回报 2048',
      }, null, 2))
      log(`[手势校准] 校准记录: ${file}`)
    } catch (error) { log('[手势校准] 保存记录失败: ' + error.message) }
    finishJob(job, 'done', '[手势校准] 完成：偏移已写入并校验（参考零位处应读回 2048）')
    return { ok: true, job: publicJob(job), joints: computed.joints }
  } catch (error) {
    finishJob(job, 'error', '[手势校准] 写入失败: ' + error.message)
    throw error
  }
}

async function calibrationVerify(role) {
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  let positions = {}
  if (MOCK) positions = Object.fromEntries(CAL_JOINTS.map(j => [j.servoId, 2048]))
  else {
    r.motors = await r.driver.read().catch(() => r.motors)
    for (const m of r.motors) if (!m.error) positions[m.id] = m.presentPosition
  }
  const rows = CAL_JOINTS.map(j => ({ servoId: j.servoId, label: j.label, position: positions[j.servoId] ?? null,
    delta: positions[j.servoId] == null ? null : positions[j.servoId] - 2048 }))
  return { role, rows }
}


/* ---------------- 关节限位标定（软件限位：支持跨编码器零点） ---------------- */
function softLimitsPath(role) { return path.join(CONTROL_ROOT, 'calibrations', `limits-${role}.json`) }
function clipSoft(soft) {
  if (!soft || !(soft.span >= 64)) return soft
  const lower = soft.center - soft.span / 2
  const upper = soft.center + soft.span / 2
  if (lower >= 0 && upper < 4096) { soft.clipped = false; return soft }
  const cl = Math.max(0, lower)
  const cu = Math.min(4095, upper)
  return { ...soft, center: (cl + cu) / 2, span: cu - cl, clipped: true, clipLoss: Math.round((upper - lower) - (cu - cl)) }
}
function loadSoftLimits(role) {
  try {
    const file = softLimitsPath(role)
    if (!fs.existsSync(file)) return null
    const doc = JSON.parse(fs.readFileSync(file, 'utf8'))
    const joints = (doc && doc.joints) || null
    if (!joints) return null
    const out = {}
    for (const [id, v] of Object.entries(joints)) out[id] = clipSoft(v)
    return out
  } catch { return null }
}
function softSpan(role, joints, fallback) {
  const soft = loadSoftLimits(role)
  const spans = {}
  for (const id of Object.keys(joints)) {
    const s = soft?.[id]
    spans[id] = s && s.span >= 64 ? s.span : fallback[id]
  }
  return spans
}
// 绕圈安全的软限位钳制：返回 0..4095
function softClamp(lim, value, margin = 20) {
  if (!lim || !(lim.span >= 64)) return wrap4096(value)
  const d = wrap4096(value - lim.center + 2048) - 2048
  const half = Math.max(1, lim.span / 2 - margin)
  const cd = Math.max(-half, Math.min(half, d))
  return wrap4096(lim.center + cd)
}
function softDistanceFromCenter(lim, value) {
  if (!lim) return 0
  return Math.abs(wrap4096(value - lim.center + 2048) - 2048)
}

async function busReadManyMap(servo, ids, keys, options = {}) {
  const result = await servo.bus.readMany(ids, keys, options)
  const values = result?.values instanceof Map ? Object.fromEntries(result.values) : (result?.values || {})
  if (result?.missingIds?.length) values._missingIds = result.missingIds
  return values
}

const LIMIT_MARGIN = 10
const LIMIT_MIN_TRAVEL = 64
const limitSessions = new Map()

function limitSession(role) { return limitSessions.get(role) || null }

async function readReportedPositions(r) {
  const motors = await r.driver.read()
  const out = {}
  for (const m of motors) if (!m.error && Number.isInteger(m.presentPosition)) out[m.id] = m.presentPosition
  return out
}

async function limitsStart(role) {
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  if (limitSessions.get(role)?.timer) clearInterval(limitSessions.get(role).timer)
  const positions = MOCK
    ? Object.fromEntries(r.ids.map(id => [id, 2048]))
    : await readReportedPositions(r)
  const ids = r.ids.filter(id => Number.isInteger(positions[id]))
  if (!ids.length) throw new Error('未读到有效位置')
  const ranges = {}
  for (const id of ids) ranges[id] = { min: positions[id], max: positions[id], prev: positions[id], current: positions[id], window: [positions[id]] }
  const session = { role, ids, ranges, samples: MOCK ? 10 : 0, timer: null, startedAt: Date.now(), lastError: null }
  if (MOCK) {
    const mockRanges = { 1: [736, 3481], 2: [1858, 4232], 3: [-164, 2040], 4: [1939, 4205], 5: [138, 3976], 6: [2054, 3498] }
    for (const id of ids) { ranges[id].min = mockRanges[id][0]; ranges[id].max = mockRanges[id][1]; ranges[id].current = ranges[id].max }
  } else {
    session.timer = setInterval(async () => {
      try {
        const pos = await readReportedPositions(roles[role])
        for (const id of session.ids) {
          const p = pos[id]
          if (!Number.isInteger(p)) continue
          const range = session.ranges[id]
          const step = wrap4096(p - range.prev + 2048) - 2048
          range.current += step
          range.prev = p
          range.window.push(range.current)
          if (range.window.length > 3) range.window.shift()
          if (range.window.length === 3) {
            const confirmed = [...range.window].sort((a, b) => a - b)[1]
            range.min = Math.min(range.min, confirmed)
            range.max = Math.max(range.max, confirmed)
          }
        }
        session.samples++
      } catch (error) { session.lastError = error.message }
    }, 120)
  }
  limitSessions.set(role, session)
  log(`[限位] 开始记录 ${role} 的关节行程；请先释放力矩，再缓慢把每个关节从一端扫到另一端`)
  return { role, ids, mock: MOCK }
}

function limitsStatus(role) {
  const session = limitSession(role)
  if (!session) return { hasSession: false, rows: [], samples: 0 }
  const rows = session.ids.map(id => {
    const g = session.ranges[id]
    return { id, current: Math.round(g.current), min: Math.round(g.min), max: Math.round(g.max), span: Math.round(g.max - g.min) }
  })
  return { hasSession: true, recording: Boolean(session.timer) && !MOCK, mock: MOCK, samples: session.samples, rows, lastError: session.lastError }
}

function limitsPreview(role) {
  const session = limitSession(role)
  if (!session) throw new Error('还没有开始记录限位')
  if (session.timer) { clearInterval(session.timer); session.timer = null }
  if (session.samples < (MOCK ? 1 : 10)) throw new Error(`采样不足（${session.samples}/10），请把每个关节缓慢扫完整`)
  const rows = session.ids.map(id => {
    const g = session.ranges[id]
    const min = Math.round(g.min), max = Math.round(g.max), span = max - min
    const crossing = min < 0 || max >= 4096
    let issue = null
    if (span < LIMIT_MIN_TRAVEL) issue = `行程太小（${span}/${LIMIT_MIN_TRAVEL}），请重新扫一遍`
    else if (span >= 4096) issue = '行程异常（≥4096）'
    // 跨圈行程无法写入 EEPROM：裁剪到 0..4095 内最大不跨圈区间（最多损失约 10°）
    const cl = Math.max(0, min)
    const cu = Math.min(4095, max)
    const cspan = cu - cl
    const center = Math.round((cl + cu) / 2)
    const clipped = crossing
    const eepromWritable = cspan >= LIMIT_MIN_TRAVEL && span < 4096
    return { id, label: CAL_JOINTS.find(j => j.servoId === id)?.label || ('M' + id),
      measuredMin: min, measuredMax: max, span, center, crossing, clipped, spanAfterClip: cspan,
      minAngleLimit: eepromWritable ? cl + LIMIT_MARGIN : null,
      maxAngleLimit: eepromWritable ? cu - LIMIT_MARGIN : null,
      eepromWritable, issue }
  })
  const problems = rows.filter(r => r.issue)
  if (problems.length) throw new Error(problems.map(r => `M${r.id}: ${r.issue}`).join('；'))
  return { role, rows, ready: true }
}

async function limitsApply(role, confirm) {
  if (confirm !== 'APPLY') throw new Error('写入需要 confirm="APPLY"')
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再写入。')
  const plan = limitsPreview(role)
  const r = roles[role]
  const written = []
  const soft = {}
  for (const row of plan.rows) {
    soft[row.id] = row.clipped
      ? { center: row.center, span: row.spanAfterClip, measuredMin: row.minAngleLimit - LIMIT_MARGIN, measuredMax: row.maxAngleLimit + LIMIT_MARGIN, margin: LEGACY.margin, crossing: false, clippedFrom: { min: row.measuredMin, max: row.measuredMax } }
      : { center: row.center, span: row.span, measuredMin: row.measuredMin, measuredMax: row.measuredMax, margin: LEGACY.margin, crossing: false }
    if (row.eepromWritable && !MOCK) {
      await r.driver.servo.settings.save(row.id, { minAngleLimit: row.minAngleLimit, maxAngleLimit: row.maxAngleLimit }, { verify: true })
      soft[row.id].eeprom = { minAngleLimit: row.minAngleLimit, maxAngleLimit: row.maxAngleLimit }
      log(`[限位] M${row.id} (${row.label}): EEPROM ${row.minAngleLimit}–${row.maxAngleLimit}${row.clipped ? '（跨圈已裁剪）' : ''} ✓`)
    } else if (MOCK) {
      log(`【模拟】M${row.id} 限位 center=${row.center} span=${row.spanAfterClip ?? row.span}${row.clipped ? '（已裁剪）' : ''}`)
    } else {
      log(`[限位] M${row.id} (${row.label}): 跳过 EEPROM（center=${row.center} span=${row.span}）`)
    }
    written.push(row)
  }
  try {
    const dir = path.join(CONTROL_ROOT, 'calibrations')
    fs.mkdirSync(dir, { recursive: true })
    fs.writeFileSync(softLimitsPath(role), JSON.stringify({ format: 'soarm101-soft-limits', version: 1, createdAt: new Date().toISOString(), role, mock: MOCK, joints: soft }, null, 2))
    log(`[限位] 软件限位已保存: ${softLimitsPath(role)}（Legacy 遥操作会优先使用）`)
  } catch (error) { log('[限位] 保存软件限位失败: ' + error.message) }
  try {
    const dir = path.join(CONTROL_ROOT, 'calibrations')
    fs.mkdirSync(dir, { recursive: true })
    const file = path.join(dir, `limits-${role}-${new Date().toISOString().replaceAll(':', '-')}.json`)
    fs.writeFileSync(file, JSON.stringify({ format: 'soarm101-limits-calibration', version: 1, createdAt: new Date().toISOString(), role, mock: MOCK, rows: written }, null, 2))
    log(`[限位] 记录: ${file}`)
  } catch (error) { log('[限位] 保存记录失败: ' + error.message) }
  return { ok: true, rows: written }
}

function limitsReset(role) {
  const session = limitSession(role)
  if (session?.timer) clearInterval(session.timer)
  limitSessions.delete(role)
  return { ok: true }
}

async function releaseTorque(role) { return withBusQuiet(() => releaseTorqueInner(role)) }
async function releaseTorqueInner(role) {
  if (role === 'both') {
    const results = {}
    for (const name of ['leader', 'follower']) results[name] = await releaseTorque(name)
    return { ok: true, both: results }
  }
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  if (MOCK) { log(`【模拟】已释放 ${role} 力矩`); return { ok: true } }
  for (const id of r.ids) {
    await r.driver.servo.bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
  }
  const verify = await busReadManyMap(r.driver.servo, r.ids, ['torqueEnable'], { timeoutMs: 250 }).catch(() => null)
  const still = verify ? Object.entries(verify).filter(([id, v]) => id !== '_missingIds' && v.torqueEnable !== 0).map(([id]) => id) : []
  log(`[${role}] 已释放力矩${still.length ? '，但 M' + still.join(',') + ' 仍未关闭' : ''}`)
  return { ok: true, stillOn: still }
}

async function restoreTorque(role) { return withBusQuiet(() => restoreTorqueInner(role)) }
async function restoreTorqueInner(role) {
  if (role === 'both') {
    const results = {}
    for (const name of ['leader', 'follower']) results[name] = await restoreTorque(name)
    return { ok: true, both: results }
  }
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  if (MOCK) { log(`【模拟】已恢复 ${role} 力矩`); return { ok: true } }
  const bus = r.driver.servo.bus
  const softLimits = loadSoftLimits(role)
  const pos = await busReadManyMap(r.driver.servo, r.ids, ['presentPosition', 'servoStatus'], { timeoutMs: 250 })
  const settings = {}
  for (const id of r.ids) {
    settings[id] = await bus.read(id, ['minAngleLimit', 'maxAngleLimit', 'positionCorrection',
      'acceleration', 'goalVelocity', 'motionRateScale', 'maximumAcceleration', 'configurationFlags'], { timeoutMs: 250 })
    const p = pos[id]?.presentPosition
    if (!Number.isInteger(p)) throw new Error(`M${id} 读不到当前位置，无法安全恢复力矩`)
    const soft = softLimits?.[id]
    if (soft) {
      const dist = softDistanceFromCenter(soft, p)
      if (dist > soft.span / 2 + 200) throw new Error(`M${id} 当前位置 ${p} 超出已记录行程（中心 ${soft.center} 半程 ${Math.round(soft.span / 2)}）太多，请先摆回行程内再恢复力矩`)
    } else {
      const lo = settings[id].minAngleLimit, hi = settings[id].maxAngleLimit
      const out = p < lo - 10 ? (lo - 10 - p) : p > hi + 10 ? (p - (hi + 10)) : 0
      if (out > 200) throw new Error(`M${id} 当前位置 ${p} 超出限位 ${lo}–${hi} 太多，请先摆回限位内再恢复力矩`)
      if (out > 0) log(`[${role}] M${id} 当前略微越限 ${out} 计数，恢复时目标会夹到限位内`)
    }
  }
  // 逐电机：断力矩 → 读当前位置 → 目标=当前位置 → 使能（避免恢复瞬间跳变）
  for (const id of r.ids) {
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    const cur = await bus.read(id, ['presentPosition'], { timeoutMs: 250 })
    const soft = softLimits?.[id]
    const hold = soft ? softClamp(soft, cur.presentPosition) : Math.max(settings[id].minAngleLimit + 10, Math.min(settings[id].maxAngleLimit - 10, cur.presentPosition))
    await bus.write(id, legacyMotionValues(settings[id], Math.round(hold), 300, 500), { timeoutMs: 250 })
    let enabled = false
    for (let attempt = 0; attempt < 3 && !enabled; attempt++) {
      try { await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 }) } catch {}
      await new Promise(resolve => setTimeout(resolve, 70))
      try { enabled = (await bus.read(id, ['torqueEnable'], { timeoutMs: 250 })).torqueEnable === 1 } catch {}
    }
  }
  await new Promise(resolve => setTimeout(resolve, 100))
  const health = await busReadManyMap(r.driver.servo, r.ids, ['torqueEnable', 'servoStatus'], { timeoutMs: 250 }).catch(() => null)
  if (health) {
    const bad = Object.entries(health).filter(([id, v]) => id !== '_missingIds' && (v.torqueEnable !== 1 || v.servoStatus !== 0))
      .map(([id, v]) => `M${id}(torque=${v.torqueEnable},status=${v.servoStatus})`)
    if (bad.length) {
      const badIds = bad.map(x => Number(String(x).match(/M(\d+)/)?.[1])).filter(Boolean)
      for (const id of badIds) { try { await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 }) } catch {} }
      await new Promise(resolve => setTimeout(resolve, 150))
      const retry = await busReadManyMap(r.driver.servo, r.ids, ['torqueEnable', 'servoStatus'], { timeoutMs: 250 }).catch(() => null)
      const still = retry ? Object.entries(retry).filter(([id, v]) => id !== '_missingIds' && (v.torqueEnable !== 1 || v.servoStatus !== 0)) : []
      if (still.length) {
        await bus.syncWrite(r.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 }).catch(() => {})
        throw new Error('恢复力矩后检查异常，已再次断电：' + still.map(([id, v]) => `M${id}(torque=${v.torqueEnable},status=${v.servoStatus})`).join(' '))
      }
    }
  }
  log(`[${role}] 已恢复力矩（目标已锁定为当前位置）`)
  return { ok: true }
}

/* ---------------- legacy 主从遥操作（原厂固件） ---------------- */
const LEGACY = { speed: 900, accel: 1000, hz: 25, margin: 20 }
let legacyTeleop = null

function legacyMotionValues(settings, position, speed, acceleration) {
  const scale = settings.configurationFlags & 4 ? 1 : (settings.motionRateScale || 1)
  return {
    acceleration: Math.min(Math.round(acceleration / 100), settings.maximumAcceleration || 254),
    targetPosition: Math.round(position),
    goalPWM: 0,
    goalVelocity: Math.max(1, Math.floor(speed / scale)),
  }
}

async function legacyTeleopStart() {
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再试。')
  if (teleop.active) throw new Error('遥操作已在运行')
  const L = roles.leader, F = roles.follower
  if (!L.connected || !F.connected) throw new Error('需要 leader 和 follower 都已连接')
  if (MOCK) return startTeleop()
  if (F.firmware?.major === 9) throw new Error('follower 已是 v9 固件，请使用官方遥操作按钮')
  const fset = {}, lset = {}
  for (const id of F.ids) fset[id] = await F.driver.servo.bus.read(id,
    ['minAngleLimit', 'maxAngleLimit', 'positionCorrection', 'presentPosition',
      'acceleration', 'goalVelocity', 'motionRateScale', 'maximumAcceleration', 'configurationFlags'], { timeoutMs: 250 })
  for (const id of L.ids) lset[id] = await L.driver.servo.bus.read(id,
    ['minAngleLimit', 'maxAngleLimit', 'torqueEnable', 'presentPosition'], { timeoutMs: 250 })
  for (const id of L.ids) if (lset[id].torqueEnable !== 0) throw new Error(`leader M${id} 力矩未关闭：请先点远程控制页的「释放两臂力矩（leader + follower）」按钮，再开始遥操作`)
  const softF = loadSoftLimits('follower')
  const softL = loadSoftLimits('leader')
  for (const id of F.ids) {
    const soft = softF?.[id]
    const span = soft && soft.span >= LIMIT_MIN_TRAVEL ? soft.span : (fset[id].maxAngleLimit - fset[id].minAngleLimit)
    if (span < LIMIT_MIN_TRAVEL) throw new Error(`follower M${id} 位置限位无效（还没做「关节限位」），请先完成限位标定`)
    if (!soft) {
      const p = fset[id].presentPosition
      if (!(p >= fset[id].minAngleLimit - 10 && p <= fset[id].maxAngleLimit + 10)) throw new Error(`follower M${id} 当前位置 ${p} 超出已保存限位 ${fset[id].minAngleLimit}–${fset[id].maxAngleLimit}，请重做限位标定或把关节摆回限位内`)
    }
  }
  // 准备 follower：逐电机"断力矩 → 读当前位置 → 目标锁当前位置 → 使能"（避免姿态过时导致启动跳变）
  const fsetup = F.driver.servo.bus
  for (const id of F.ids) {
    await fsetup.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    const cur = await fsetup.read(id, ['presentPosition'], { timeoutMs: 250 })
    const fMin = fset[id].minAngleLimit, fMax = fset[id].maxAngleLimit
    const soft = softF?.[id]
    const hold = soft ? softClamp(soft, cur.presentPosition) : Math.max(fMin + LEGACY.margin, Math.min(fMax - LEGACY.margin, cur.presentPosition))
    // targetPosition 与 presentPosition 同一坐标系（已含校正），不需要再加 positionCorrection
    const raw = Math.max(0, Math.min(4095, Math.round(hold)))
    await fsetup.write(id, legacyMotionValues(fset[id], raw, 1, 1), { timeoutMs: 250 })
    await fsetup.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await new Promise(r => setTimeout(r, 80))
  }
  await new Promise(r => setTimeout(r, 150))
  const health = await busReadManyMap(F.driver.servo, F.ids, ['torqueEnable', 'servoStatus'], { timeoutMs: 250 }).catch(() => null)
  if (health) {
    const bad = Object.entries(health).filter(([id, v]) => id !== '_missingIds' && (v.torqueEnable !== 1 || v.servoStatus !== 0)).map(([id, v]) => `M${id}(torque=${v.torqueEnable},status=${v.servoStatus})`)
    if (bad.length) {
      await F.driver.servo.bus.syncWrite(F.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 }).catch(() => {})
      throw new Error('从臂使能异常，已断电：' + bad.join(' '))
    }
  }
  const map = {}
  for (const id of F.ids) {
    const fMin = fset[id].minAngleLimit, fMax = fset[id].maxAngleLimit
    const lMin = lset[id].minAngleLimit, lMax = lset[id].maxAngleLimit
    const soft = softF?.[id] || null
    const target0 = soft ? softClamp(soft, fset[id].presentPosition) : Math.max(fMin + LEGACY.margin, Math.min(fMax - LEGACY.margin, fset[id].presentPosition))
    const fSpan = soft && soft.span >= 64 ? soft.span : (fMax - fMin)
    const lSpan = (softL?.[id] && softL[id].span >= 64) ? softL[id].span : (lMax - lMin)
    map[id] = {
      fMin, fMax, lMin, lMax, soft,
      l0: lset[id].presentPosition,        // 启动时主臂位姿（离合基准）
      f0: fset[id].presentPosition,        // 启动时从臂位姿
      target0,                             // 从臂保持位（启动瞬间不动作）
      // 夹爪按行程比例映射，其余关节 1:1 位移
      ratio: id === 6 ? fSpan / Math.max(1, lSpan) : 1,
      corr: fset[id].positionCorrection,
    }
  }
  // 启动前重新采样两臂当前位姿作为离合基准（setup 期间机械臂可能移动/下沉）
  const mapFresh = {}
  const freshF = await busReadManyMap(F.driver.servo, F.ids, ['presentPosition'], { timeoutMs: 250 })
  const freshL = await busReadManyMap(L.driver.servo, L.ids, ['presentPosition'], { timeoutMs: 250 })
  for (const id of F.ids) {
    mapFresh[id] = { ...map[id], l0: freshL[id]?.presentPosition ?? map[id].l0, f0: freshF[id]?.presentPosition ?? map[id].f0 }
  }
  teleop = { active: true, mode: 'legacy', jobId: null, startedAt: Date.now() }
  const startTarget = {}
  for (const id of F.ids) startTarget[id] = freshF[id]?.presentPosition ?? mapFresh[id].f0
  legacyTeleop = { fset, map: mapFresh, timer: null, prevL: {}, prevTarget: startTarget, frames: 0, startedAt: Date.now(), lastClampLog: 0 }
  log('[遥操作] 启动基线 leader=' + JSON.stringify(L.ids.map(id => mapFresh[id].l0)) + ' follower=' + JSON.stringify(L.ids.map(id => mapFresh[id].f0)))
  log('[遥操作] 映射模式=absolute（从臂将平滑对齐到主臂姿态），follower 软限位=' + JSON.stringify(F.ids.map(id => [mapFresh[id].fMin, mapFresh[id].fMax])))
  broadcast('state', snapshot())
  log('Legacy 主从遥操作已启动（原厂固件，绝对映射）：从臂会平滑对齐到主臂当前姿态，之后实时镜像；限速 + 软限位兜底；按「急停」立即断电')
  const tick = async () => {
    if (!legacyTeleop) return
    try {
      const lp = await busReadManyMap(L.driver.servo, L.ids, ['presentPosition'], { timeoutMs: 200 })
      const entries = []
      const prev = legacyTeleop.prevL || {}
      const prevTarget = legacyTeleop.prevTarget || {}
      const clampedIds = []
      const MAX_SLEW = 45   // 每帧最多移动计数（25Hz ≈ 1100 计数/秒），平滑对齐与镜像
      for (const id of F.ids) {
        const leaderPos = lp[id]?.presentPosition
        if (!Number.isInteger(leaderPos)) continue
        const m = map[id]
        if (!Number.isFinite(prevTarget[id])) prevTarget[id] = m.f0
        // 绝对映射：从臂目标 = 主臂当前姿态；夹爪按两臂行程比例换算
        let desired
        if (id === 6) {
          const lsoft = softL?.[id]
          const lCenter = lsoft ? lsoft.center : (m.lMin + m.lMax) / 2
          const lSpan = (lsoft && lsoft.span >= 64) ? lsoft.span : (m.lMax - m.lMin)
          const fCenter = m.soft ? m.soft.center : (m.fMin + m.fMax) / 2
          const fSpan = (m.soft && m.soft.span >= 64) ? m.soft.span : (m.fMax - m.fMin)
          desired = fCenter + ((wrap4096(leaderPos - lCenter + 2048) - 2048) / Math.max(1, lSpan)) * fSpan
        } else {
          desired = leaderPos
        }
        // 软限位兜底（裁剪后的区间不跨 0/4096，固件与软件一致）
        if (m.soft) {
          const clamped = softClamp(m.soft, desired)
          if (Math.abs(wrap4096(desired - clamped + 2048) - 2048) > 2) clampedIds.push(id)
          desired = clamped
        } else {
          const before = desired
          desired = Math.max(m.fMin + LEGACY.margin, Math.min(m.fMax - LEGACY.margin, desired))
          if (Math.abs(desired - before) > 2) clampedIds.push(id)
        }
        // 限速平滑
        const delta = wrap4096(desired - prevTarget[id] + 2048) - 2048
        const applied = Math.abs(delta) > MAX_SLEW ? Math.sign(delta) * MAX_SLEW : delta
        const next = wrap4096(prevTarget[id] + applied)
        prevTarget[id] = next
        entries.push({ id, values: legacyMotionValues(fset[id], Math.round(next), LEGACY.speed, LEGACY.accel) })
      }
      if (clampedIds.length && Date.now() - (legacyTeleop.lastClampLog || 0) > 2000) {
        legacyTeleop.lastClampLog = Date.now()
        log('[遥操作] 目标到达限位被夹紧: M' + [...new Set(clampedIds)].join(','))
      }
      legacyTeleop.prevL = prev
      legacyTeleop.prevTarget = prevTarget
      if (clampedIds.length && Date.now() - (legacyTeleop.lastClampLog || 0) > 2000) {
        legacyTeleop.lastClampLog = Date.now()
        log('[遥操作] 目标到达限位被夹紧: M' + [...new Set(clampedIds)].join(','))
      }
      legacyTeleop.prevL = prev
      legacyTeleop.frames++
      if (legacyTeleop.frames % 50 === 0) {
        const fNow = await busReadManyMap(F.driver.servo, F.ids, ['presentPosition', 'servoStatus'], { timeoutMs: 200 }).catch(() => ({}))
        const snap = F.ids.map(id => ({ id, l: prev[id], t: entries.find(e => e.id === id)?.values.targetPosition, f: fNow[id]?.presentPosition, s: fNow[id]?.servoStatus }))
        log('[遥操作] 状态 ' + JSON.stringify(snap))
      }
      if (entries.length) await F.driver.servo.bus.syncWrite(entries, { timeoutMs: 150 })
    } catch (error) {
      if (!legacyTeleop) return
      log('Legacy 遥操作错误: ' + error.message + '（已停止并切断从臂力矩）')
      await legacyTeleopStop(true)
    }
  }
  legacyTeleop.timer = setInterval(() => { tick() }, Math.round(1000 / LEGACY.hz))
  return { ok: true, mode: 'legacy' }
}

async function legacyTeleopStop(cutTorque = false) {
  if (!legacyTeleop) return
  const state = legacyTeleop
  legacyTeleop = null
  if (state.timer) clearInterval(state.timer)
  const F = roles.follower
  try {
    if (F.connected && !MOCK) {
      if (cutTorque) {
        await F.driver.servo.bus.syncWrite(F.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 })
        log('Legacy 遥操作已停止：已切断从臂力矩')
      } else {
        const pos = await busReadManyMap(F.driver.servo, F.ids, ['presentPosition'], { timeoutMs: 250 })
        // 用完整 motionValues（连续寄存器 0x29..0x2E），否则 syncWrite 会报非连续布局错误
        const softF = loadSoftLimits('follower')
        for (const id of F.ids) {
          const soft = softF?.[id]
          const cur = pos[id]?.presentPosition ?? 2048
          const raw = Math.max(0, Math.min(4095, Math.round(soft ? softClamp(soft, cur) : cur)))
          await F.driver.servo.bus.write(id, legacyMotionValues(state.fset[id] || {}, raw, 300, 500), { timeoutMs: 250 })
        }
        log('Legacy 遥操作已停止：从臂保持当前位置（力矩仍开；需要断电请按急停）')
      }
    }
  } catch (error) { log('停止遥操作时处理从臂失败: ' + error.message) }
  teleop = { active: false, mode: null, jobId: null, startedAt: null }
  broadcast('state', snapshot())
}


/* ---------------- 相机（UVC：显示 / 抓帧 / 棋盘格标定） ---------------- */
const CAMERA_HELPER = path.join(APP_ROOT, 'server', 'camera_helper.py')
const CAMERA_DIR = path.join(CONTROL_ROOT, 'calibrations', 'camera-frames')
const CAMERA_CALIB = path.join(CONTROL_ROOT, 'calibrations', 'camera.json')
let cameraInfoCache = { at: 0, data: null }

function runCameraHelper(args, { timeoutMs = 30000 } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', [CAMERA_HELPER, ...args], { stdio: ['ignore', 'pipe', 'pipe'] })
    let out = '', err = ''
    const timer = setTimeout(() => { try { child.kill('SIGKILL') } catch {} ; reject(new Error('相机助手超时')) }, timeoutMs)
    child.stdout.on('data', d => { out += d.toString() })
    child.stderr.on('data', d => { err += d.toString() })
    child.on('error', e => { clearTimeout(timer); reject(e) })
    child.on('exit', code => {
      clearTimeout(timer)
      const text = out.trim().split('\n').filter(Boolean).pop() || ''
      try {
        const data = JSON.parse(text)
        if (data.error) return reject(new Error(data.error))
        resolve(data)
      } catch { reject(new Error(text || err || '相机助手无输出')) }
    })
  })
}
async function cameraInfo(force = false) {
  if (!force && cameraInfoCache.data && Date.now() - cameraInfoCache.at < 15000) return cameraInfoCache.data
  const data = await runCameraHelper(['info'], { timeoutMs: 20000 })
  cameraInfoCache = { at: Date.now(), data }
  return data
}
function listCameraFrames() {
  try {
    if (!fs.existsSync(CAMERA_DIR)) return []
    return fs.readdirSync(CAMERA_DIR).filter(f => /^frame-\d+\.jpg$/.test(f)).sort()
  } catch { return [] }
}


/* ---------------- 逐关节端点标定（方案 A：机械限位两点法） ---------------- */
const URDF_LIMITS = {
  follower: { 1: [-1.91986, 1.91986], 2: [-1.74533, 1.74533], 3: [-1.69, 1.69], 4: [-1.65806, 1.65806], 5: [-2.74385, 2.84121], 6: [-0.174533, 1.74533] },
  leader:   { 1: [-1.91986, 1.91986], 2: [-1.74533, 1.74533], 3: [-1.69, 1.69], 4: [-1.65806, 1.65806], 5: [-2.74385, 2.84121], 6: [0, 0.785398] },
}
// 当前手摆参考姿态（水平）对应的 URDF 角度，用于自动判定方向
const REF_ANGLES = {
  follower: { 1: 0, 2: 1.3, 3: -1.25, 4: -0.05, 5: 0, 6: -0.174533 },
  leader:   { 1: 0, 2: 1.3, 3: -1.25, 4: -0.05, 5: 0, 6: 0 },
}
const ENDPOINT_ORDER = [6, 5, 4, 3, 2, 1]
const endpointSessions = new Map()

function endpointSession(role) { return endpointSessions.get(role) || null }
function stopEndpointTimer(s) { if (s?.timer) { clearInterval(s.timer); s.timer = null } }

async function endpointReleaseAll(role) {
  if (MOCK) return
  for (const id of roles[role].ids) {
    try { await roles[role].driver.servo.bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 }) } catch {}
  }
}

// 仅在“完成/取消”时用来稳住当前姿态：目标=当前读数，不做软限位夹紧（自由扫动后可能超出旧软限位）
async function endpointHoldAll(role, speed = 300, accel = 500) {
  const r = roles[role]
  if (MOCK) return
  const set = {}
  for (const id of r.ids) set[id] = await r.driver.servo.bus.read(id, ['acceleration', 'goalVelocity', 'motionRateScale', 'maximumAcceleration', 'configurationFlags'], { timeoutMs: 250 })
  for (const id of r.ids) {
    const bus = r.driver.servo.bus
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    const cur = (await bus.read(id, ['presentPosition'], { timeoutMs: 250 })).presentPosition
    await bus.write(id, legacyMotionValues(set[id], cur, speed, accel), { timeoutMs: 250 })
    await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await new Promise(res => setTimeout(res, 40))
  }
}

function endpointStartSampling(s) {
  const r = roles[s.role]
  const ids = s.order
  s.samples = 0
  if (MOCK) {
    const mock = { 1: [735, 3478], 2: [1861, 4215], 3: [-166, 2039], 4: [1917, 4209], 5: [139, 3980], 6: [2051, 3516] }
    for (const id of ids) { const [mn, mx] = mock[id]; s.ranges[id] = { min: mn, max: mx, current: mx, prev: mx } }
    s.samples = 10
    return
  }
  s.timer = setInterval(async () => {
    if (s.busy) return
    s.busy = true
    try {
      const map = await busReadManyMap(r.driver.servo, ids, ['presentPosition'], { timeoutMs: 200 })
      for (const id of ids) {
        const cur = map[id]?.presentPosition
        if (!Number.isInteger(cur)) continue
        const g = s.ranges[id]
        if (!g) { s.ranges[id] = { min: cur, max: cur, current: cur, prev: cur }; continue }
        const step = wrap4096(cur - g.prev + 2048) - 2048
        g.prev = cur; g.current += step
        if (g.current < g.min) g.min = g.current
        if (g.current > g.max) g.max = g.current
      }
      s.samples++
    } catch {} finally { s.busy = false }
  }, 100)
}

async function endpointStart(role) {
  if (endpointSessions.has(role)) throw new Error('该臂已在端点标定中，请先完成或取消')
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再开始。')
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  // 注意：松开全部关节，不锁任何电机；否则某些关节会被其他关节的固定姿态挡住，到不了真正的机械极限
  await withBusQuiet(() => endpointReleaseAll(role))
  const s = { role, order: [...ENDPOINT_ORDER], ranges: {}, samples: 0, timer: null, done: false, startedAt: Date.now() }
  endpointSessions.set(role, s)
  endpointStartSampling(s)
  log(`[端点] 开始 ${role} 端点标定：已松开全部 6 个关节（全部可自由活动，请扶住机械臂）；请把每个关节分别推到两端机械限位`)
  return endpointState(role)
}

function endpointState(role) {
  const s = endpointSession(role)
  if (!s) return { active: false, done: false }
  const rows = s.order.map((id, i) => {
    const g = s.ranges[id]
    const span = g ? Math.round(g.max - g.min) : 0
    return {
      id, index: i, current: g ? Math.round(g.current) : null, min: g ? Math.round(g.min) : null, max: g ? Math.round(g.max) : null,
      span: g ? span : null, enough: Boolean(g) && span >= LIMIT_MIN_TRAVEL,
    }
  })
  return { role, active: !s.done, done: s.done, samples: s.samples, rows, allEnough: rows.every(r => r.enough),
    preview: s.preview || null, order: s.order }
}

async function endpointNext(role) {
  const s = endpointSession(role)
  if (!s) throw new Error('没有进行中的端点标定')
  if (s.done) return endpointState(role)
  const short = s.order.filter(id => { const g = s.ranges[id]; return !g || (g.max - g.min) < LIMIT_MIN_TRAVEL })
  if (short.length) throw new Error(`这些关节行程不足：M${short.join(',')}（需推到两端限位）。继续扫动后再点「完成记录」`)
  const over = s.order.filter(id => { const g = s.ranges[id]; return (g.max - g.min) >= 4096 })
  if (over.length) throw new Error(`这些关节行程异常（≥4096）：M${over.join(',')}，请点「重置记录」后重扫`)
  stopEndpointTimer(s)
  // 记录完成：把当前姿态锁住，方便查看预览/输入 APPLY；写 EEPROM 前还会再释放全部力矩
  if (!MOCK) await withBusQuiet(() => endpointHoldAll(role)).catch(e => log(`[端点] 锁定当前姿态失败: ${e.message}`))
  log(`[端点] 全部关节端点已记录：${s.order.map(id => { const g = s.ranges[id]; return `M${id}[${Math.round(g.min)},${Math.round(g.max)}]` }).join(' ')}`)
  s.done = true
  s.preview = await endpointPreview(role)
  log('[端点] 全部 6 个关节端点已记录并锁定当前位置，可预览并应用标定')
  return endpointState(role)
}

async function endpointRetry(role) {
  const s = endpointSession(role)
  if (!s || s.done) throw new Error('没有可重置记录的端点标定')
  stopEndpointTimer(s)
  s.ranges = {}; s.samples = 0
  endpointStartSampling(s)
  log(`[端点] 已重置 ${role} 的端点记录（全部关节仍自由，重新扫动）`)
  return endpointState(role)
}

async function endpointCancel(role) {
  const s = endpointSession(role)
  if (!s) return { ok: true }
  stopEndpointTimer(s)
  if (!MOCK) await withBusQuiet(() => endpointHoldAll(role)).catch(e => log(`[端点] 取消时锁定姿态失败: ${e.message}`))
  endpointSessions.delete(role)
  log(`[端点] 已取消 ${role} 端点标定（当前姿态已锁住）`)
  return { ok: true }
}

function endpointComputeRow(role, id, g, oldCorr) {
  const [lower, upper] = URDF_LIMITS[role][id]
  const refAngle = REF_ANGLES[role][id]
  const spanAngle = upper - lower
  const rawMin = g.min + oldCorr
  const rawMax = g.max + oldCorr
  const span = rawMax - rawMin
  const rawRef = 2048 + oldCorr
  const rawAt = (angle, sign) => sign > 0 ? rawMin + ((angle - lower) / spanAngle) * span : rawMax - ((angle - lower) / spanAngle) * span
  const errPlus = wrap4096(rawAt(refAngle, 1) - rawRef + 2048) - 2048
  const errMinus = wrap4096(rawAt(refAngle, -1) - rawRef + 2048) - 2048
  const weak = Math.abs(refAngle - (lower + upper) / 2) < 0.25
  const sign = weak ? 1 : (Math.abs(errPlus) <= Math.abs(errMinus) ? 1 : -1)
  const rawZero = rawAt(0, sign)
  const newCorr = Math.round(normalizeCorrection(rawZero - 2048))
  const scale = span / spanAngle
  const repA = wrap4096(rawMin - newCorr), repB = wrap4096(rawMax - newCorr)
  const repMin = Math.min(repA, repB), repMax = Math.max(repA, repB)
  const eepromMin = Math.max(0, Math.round(repMin) + LIMIT_MARGIN)
  const eepromMax = Math.min(4095, Math.round(repMax) - LIMIT_MARGIN)
  const chosenErr = (sign > 0 ? errPlus : errMinus) / (scale || 1) * 180 / Math.PI
  return { id, lower, upper, measuredMin: Math.round(g.min), measuredMax: Math.round(g.max), span: Math.round(span),
    scale: Number(scale.toFixed(2)), expectedScale: Number((4096 / (2 * Math.PI)).toFixed(2)), sign,
    weakDirection: weak, referenceAngle: refAngle, referenceResidualDeg: Number(chosenErr.toFixed(2)),
    oldCorr, newCorr, repMin: Math.round(repMin), repMax: Math.round(repMax), eepromMin, eepromMax,
    roundTripOk: eepromMin >= 0 && eepromMax <= 4095 && eepromMin < eepromMax }
}

async function endpointPreview(role) {
  const s = endpointSession(role)
  if (!s || !s.done) throw new Error('端点尚未全部记录')
  const r = roles[role]
  const joints = {}
  for (const id of s.order) {
    let oldCorr = 0
    if (!MOCK) {
      try { oldCorr = Number((await r.driver.servo.bus.read(id, ['positionCorrection'], { timeoutMs: 250 })).positionCorrection) } catch {}
    }
    joints[id] = endpointComputeRow(role, id, s.ranges[id], oldCorr)
  }
  return { role, joints }
}

async function endpointApply(role, confirm) {
  if (confirm !== 'APPLY') throw new Error('写入需要 confirm="APPLY"')
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面右上角「解锁运动」后再写入。')
  const s = endpointSession(role)
  if (!s || !s.done) throw new Error('请先完成全部 6 个关节的端点记录')
  const r = roles[role]
  if (!r.connected) throw new Error(`${role} 未连接`)
  // 先释放全部力矩（写 EEPROM 要求力矩关闭；请先扶住机械臂）
  if (!MOCK) await withBusQuiet(async () => { for (const id of r.ids) await r.driver.servo.bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 }) })
  const rows = []
  const softJoints = {}
  for (const id of s.order) {
    const oldCorr = MOCK ? 0 : Number((await r.driver.servo.bus.read(id, ['positionCorrection'], { timeoutMs: 250 })).positionCorrection)
    const row = endpointComputeRow(role, id, s.ranges[id], oldCorr)
    if (!row.roundTripOk) throw new Error(`M${id} 计算出的限位越界 [${row.eepromMin},${row.eepromMax}]，已中止（未写入）`)
    if (!MOCK) {
      await r.driver.servo.settings.save(id, { positionCorrection: row.newCorr }, { verify: true })
      await r.driver.servo.settings.save(id, { minAngleLimit: row.eepromMin, maxAngleLimit: row.eepromMax }, { verify: true })
      const back = await r.driver.servo.bus.read(id, ['positionCorrection', 'minAngleLimit', 'maxAngleLimit'], { timeoutMs: 250 })
      if (back.positionCorrection !== row.newCorr || back.minAngleLimit !== row.eepromMin || back.maxAngleLimit !== row.eepromMax) {
        throw new Error(`M${id} 写入校验失败：读回 corr=${back.positionCorrection} limits=[${back.minAngleLimit},${back.maxAngleLimit}]`)
      }
      log(`[端点] M${id}: 偏移 ${row.oldCorr} → ${row.newCorr}，限位 [${row.eepromMin},${row.eepromMax}]，比例=${row.scale} 方向=${row.sign > 0 ? '+' : '-'}${row.weakDirection ? '(默认)' : ''}`)
    } else {
      log(`【模拟】M${id}: corr ${row.oldCorr}→${row.newCorr} 限位 [${row.eepromMin},${row.eepromMax}]`)
    }
    row.label = CAL_JOINTS.find(j => j.servoId === id)?.label || ('M' + id)
    rows.push(row)
    softJoints[id] = { center: (row.eepromMin + row.eepromMax) / 2, span: row.eepromMax - row.eepromMin, measuredMin: row.eepromMin, measuredMax: row.eepromMax, margin: LIMIT_MARGIN, crossing: false }
  }
  if (!MOCK) {
    try {
      const dir = path.join(CONTROL_ROOT, 'calibrations')
      fs.mkdirSync(dir, { recursive: true })
      fs.writeFileSync(softLimitsPath(role), JSON.stringify({ format: 'soarm101-soft-limits', version: 2, createdAt: new Date().toISOString(), role, method: 'endpoint', joints: softJoints }, null, 2))
      fs.writeFileSync(path.join(dir, `endpoint-${role}-${new Date().toISOString().replaceAll(':', '-')}.json`),
        JSON.stringify({ format: 'soarm101-endpoint-calibration', version: 1, createdAt: new Date().toISOString(), role, rows }, null, 2))
    } catch (e) { log('[端点] 保存记录失败: ' + e.message) }
  }
  endpointSessions.delete(role)
  broadcast('state', snapshot())
  log(`[端点] ${role} 端点标定写入完成（两臂力矩已释放，请扶住机械臂；需要保持请点「恢复两臂力矩」）`)
  return { ok: true, role, rows }
}

/* ---------------- Harness（机械臂综合控制：URDF/IK/相机/对话） ---------------- */
// 与 real_bring_up/config/follower_calibration.yaml 共用同一套 follower 端点标定：
//   angle_i = refAngle_i + sign_i * (count_i - refCount_i) / cpr_i
//   count_i = refCount_i + sign_i * (angle_i - refAngle_i) * cpr_i
const HARNESS_CAL_PATH = path.resolve(APP_ROOT, '..', 'real', 'bring_up', 'config', 'follower_calibration.yaml')
const HARNESS_MODEL = process.env.SOARM_HARNESS_MODEL || 'qwen3-vl:8b'
const HARNESS_OLLAMA = process.env.SOARM_HARNESS_OLLAMA || 'http://127.0.0.1:11434'
const HARNESS_CAMERA_SH = path.join(__dirname, 'harness_camera.sh')
const HARNESS_JOINT_NAMES = [...HK_ARM_JOINT_NAMES, 'gripper']
const HARNESS_JOINT_IDS = [1, 2, 3, 4, 5, 6]
const HARNESS_GRIPPER_CLOSED = HK_URDF_LIMITS.gripper[0]
const HARNESS_GRIPPER_OPEN = HK_URDF_LIMITS.gripper[1]
const HARNESS_SPEED = Math.max(1, Number(process.env.SOARM_HARNESS_SPEED || 800))
const HARNESS_ACCEL = Math.max(1, Number(process.env.SOARM_HARNESS_ACCEL || 1000))
function harnessYamlArray(text, key) {
  const m = text.match(new RegExp(key + '\\s*:\\s*\\[([^\\]]*)\\]'))
  if (!m) return null
  const vals = m[1].split(',').map(x => Number(x.trim())).filter(Number.isFinite)
  return vals.length ? vals : null
}
function loadHarnessCalibration() {
  const fallback = {
    countsPerRadian: [708.384986405, 677.522302373, 655.621301775, 693.581655670, 689.518107236, 772.971821427],
    signs: [1, 1, 1, 1, 1, 1],
    referenceCounts: [2048, 2048, 2048, 2048, 2048, 2048],
    referenceAngles: [0, 0, 0, 0, 0, 0],
    expectedCorrections: [-1563, -1285, 943, -1965, -434, -2027],
    source: 'fallback',
  }
  try {
    const text = fs.readFileSync(HARNESS_CAL_PATH, 'utf8')
    const cpr = harnessYamlArray(text, 'counts_per_radian')
    const signs = harnessYamlArray(text, 'signs')
    const refCounts = harnessYamlArray(text, 'reference_counts')
    const refAngles = harnessYamlArray(text, 'reference_angles')
    const expected = harnessYamlArray(text, 'expected_position_corrections')
    if (cpr && cpr.length === 6 && signs && signs.length === 6) {
      return {
        countsPerRadian: cpr, signs,
        referenceCounts: refCounts && refCounts.length === 6 ? refCounts : fallback.referenceCounts,
        referenceAngles: refAngles && refAngles.length === 6 ? refAngles : fallback.referenceAngles,
        expectedCorrections: expected && expected.length === 6 ? expected : null,
        source: HARNESS_CAL_PATH,
      }
    }
  } catch {}
  return fallback
}
const harnessCal = loadHarnessCalibration()

function harnessPoseFromJoints(joints) {
  const arm = HK_ARM_JOINT_NAMES.map(n => Number(joints[n]))
  if (!arm.every(Number.isFinite)) return null
  try {
    const p = hkFk(arm)
    return { x: p.position[0], y: p.position[1], z: p.position[2], roll: p.rpy[0], pitch: p.rpy[1], yaw: p.rpy[2] }
  } catch { return null }
}

function harnessState() {
  const r = roles.follower
  const out = {
    ok: true,
    connected: Boolean(r.connected),
    port: r.port || null,
    error: r.error || null,
    mock: MOCK,
    motionAllowed: motionAllowed(),
    torqueOn: false,
    joints: null,
    pose: null,
    gripperPercent: null,
    limits: Object.fromEntries(HK_JOINT_NAMES.map(n => [n, HK_URDF_LIMITS[n].slice()])),
    gripper: { closed: HARNESS_GRIPPER_CLOSED, open: HARNESS_GRIPPER_OPEN },
    calibration: { source: harnessCal.source },
  }
  if (!r.connected) return out
  const byId = new Map((r.motors || []).filter(m => m && Number.isInteger(m.id)).map(m => [m.id, m]))
  const joints = {}
  let torqueOn = true
  for (let i = 0; i < 6; i++) {
    const m = byId.get(HARNESS_JOINT_IDS[i])
    if (!m || !Number.isInteger(m.presentPosition)) {
      out.error = out.error || `尚未读到 M${HARNESS_JOINT_IDS[i]} 位置，请稍候或重试连接`
      return out
    }
    joints[HARNESS_JOINT_NAMES[i]] = harnessCal.referenceAngles[i] +
      harnessCal.signs[i] * (m.presentPosition - harnessCal.referenceCounts[i]) / harnessCal.countsPerRadian[i]
    if (!MOCK && m.torqueEnable !== 1) torqueOn = false
  }
  out.joints = joints
  out.pose = harnessPoseFromJoints(joints)
  out.torqueOn = MOCK ? true : torqueOn
  out.gripperPercent = Math.max(0, Math.min(100,
    (joints.gripper - HARNESS_GRIPPER_CLOSED) / (HARNESS_GRIPPER_OPEN - HARNESS_GRIPPER_CLOSED) * 100))
  return out
}

// 发送 6 关节目标（弧度）到真机 follower（或 MOCK）。安全门控在函数内完成。
async function harnessSendJoints(joints6) {
  if (!Array.isArray(joints6) || joints6.length !== 6 || !joints6.every(v => Number.isFinite(Number(v)))) {
    throw new Error('joints 必须是 6 个有限数值（弧度）')
  }
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面「解锁运动」后再操作。')
  const r = roles.follower
  if (!r.connected || !r.driver) throw new Error('follower 未连接')
  const target = joints6.map(Number)
  return serializeBusOp(() => withBusQuiet(async () => {
    const targetCounts = {}
    const targetAngles = {}
    if (MOCK) {
      for (let i = 0; i < 6; i++) {
        const name = HARNESS_JOINT_NAMES[i]
        const [lo, hi] = HK_URDF_LIMITS[name]
        const angle = Math.max(lo, Math.min(hi, target[i]))
        const count = Math.round(harnessCal.referenceCounts[i] + harnessCal.signs[i] * (angle - harnessCal.referenceAngles[i]) * harnessCal.countsPerRadian[i])
        targetCounts[HARNESS_JOINT_IDS[i]] = count
        targetAngles[name] = angle
      }
      r.driver.setMockTargets(targetCounts)
      log(`[harness] 模拟关节目标: ${HARNESS_JOINT_NAMES.map(n => `${n}=${targetAngles[n].toFixed(3)}`).join(' ')}`)
      return { joints: HARNESS_JOINT_NAMES.map(n => targetAngles[n]), counts: HARNESS_JOINT_IDS.map(id => targetCounts[id]) }
    }
    const bus = r.driver.servo.bus
    const settings = {}
    for (const id of HARNESS_JOINT_IDS) {
      settings[id] = await bus.read(id, ['minAngleLimit', 'maxAngleLimit', 'positionCorrection', 'torqueEnable',
        'servoStatus', 'acceleration', 'goalVelocity', 'motionRateScale', 'maximumAcceleration', 'configurationFlags'], { timeoutMs: 300 })
    }
    for (let i = 0; i < 6; i++) {
      const id = HARNESS_JOINT_IDS[i]
      const st = settings[id]
      if (st.torqueEnable !== 1) throw new Error(`M${id} 力矩未使能：请先点「使能保持」后再运动`)
      if (st.servoStatus !== 0) throw new Error(`M${id} 舵机状态异常（servoStatus=${st.servoStatus}），拒绝运动`)
      if (harnessCal.expectedCorrections && st.positionCorrection !== harnessCal.expectedCorrections[i]) {
        throw new Error(`M${id} 的 positionCorrection=${st.positionCorrection} 与标定配置期望 ${harnessCal.expectedCorrections[i]} 不一致，拒绝运动（请重新确认 follower 标定）`)
      }
      const name = HARNESS_JOINT_NAMES[i]
      const [lo, hi] = HK_URDF_LIMITS[name]
      let angle = Math.max(lo, Math.min(hi, target[i]))
      let count = Math.round(harnessCal.referenceCounts[i] + harnessCal.signs[i] * (angle - harnessCal.referenceAngles[i]) * harnessCal.countsPerRadian[i])
      const eMin = Math.min(st.minAngleLimit, st.maxAngleLimit), eMax = Math.max(st.minAngleLimit, st.maxAngleLimit)
      if (Number.isFinite(eMin) && Number.isFinite(eMax) && eMax > eMin) count = Math.max(eMin, Math.min(eMax, count))
      angle = harnessCal.referenceAngles[i] + harnessCal.signs[i] * (count - harnessCal.referenceCounts[i]) / harnessCal.countsPerRadian[i]
      targetCounts[id] = count
      targetAngles[name] = angle
    }
    const writes = HARNESS_JOINT_IDS.map(id => ({ id, values: legacyMotionValues(settings[id], targetCounts[id], HARNESS_SPEED, HARNESS_ACCEL) }))
    try {
      await bus.syncWrite(writes, { timeoutMs: 300 })
    } catch (e) {
      for (const w of writes) await bus.write(w.id, w.values, { timeoutMs: 300 })
    }
    log(`[harness] 发送关节目标: ${HARNESS_JOINT_NAMES.map(n => `${n}=${targetAngles[n].toFixed(3)}`).join(' ')} counts=${HARNESS_JOINT_IDS.map(id => targetCounts[id]).join(',')}`)
    return { joints: HARNESS_JOINT_NAMES.map(n => targetAngles[n]), counts: HARNESS_JOINT_IDS.map(id => targetCounts[id]) }
  }))
}

async function harnessMove(body) {
  const position = body && body.position
  const rpy = body && body.rpy
  const mode = body && body.mode === 'position' ? 'position' : 'pose'
  if (!Array.isArray(position) || position.length !== 3 || !position.every(v => Number.isFinite(Number(v)))) {
    throw new Error('position 必须是 3 个有限数值 [x,y,z]（米）')
  }
  if (!Array.isArray(rpy) || rpy.length !== 3 || !rpy.every(v => Number.isFinite(Number(v)))) {
    throw new Error('rpy 必须是 3 个有限数值 [roll,pitch,yaw]（弧度）')
  }
  if (!motionAllowed()) throw new Error('安全锁：当前为只读模式。请点击页面「解锁运动」后再操作。')
  const r = roles.follower
  if (!r.connected) throw new Error('follower 未连接')
  let seed = body && body.seed
  if (!Array.isArray(seed) || seed.length !== 5 || !seed.every(v => Number.isFinite(Number(v)))) {
    const st = harnessState()
    if (!st.joints) throw new Error('无法获取当前关节角，请先连接并确认状态')
    seed = HK_ARM_JOINT_NAMES.map(n => st.joints[n])
  }
  const sol = hkSolveIK({ position: position.map(Number), rpy: rpy.map(Number), seed: seed.map(Number), mode })
  if (!sol || !sol.success || !Array.isArray(sol.joints)) {
    return {
      ok: false,
      error: (sol && sol.message) || 'IK 求解失败',
      positionError: sol && Number.isFinite(sol.positionError) ? sol.positionError : null,
      orientationError: sol && Number.isFinite(sol.orientationError) ? sol.orientationError : null,
    }
  }
  let gripperAngle
  const pct = Number(body && body.gripperPercent)
  if (Number.isFinite(pct)) {
    gripperAngle = HARNESS_GRIPPER_CLOSED + Math.max(0, Math.min(100, pct)) / 100 * (HARNESS_GRIPPER_OPEN - HARNESS_GRIPPER_CLOSED)
  } else {
    const st = harnessState()
    gripperAngle = st.joints && Number.isFinite(st.joints.gripper) ? st.joints.gripper : HARNESS_GRIPPER_CLOSED
  }
  const cmd = await harnessSendJoints([...sol.joints, gripperAngle])
  const arm = cmd.joints.slice(0, 5)
  const poseObj = harnessPoseFromJoints(Object.fromEntries(HARNESS_JOINT_NAMES.map((n, i) => [n, cmd.joints[i]])))
  return {
    ok: true,
    joints: arm,
    targetJoints: cmd.joints,
    pose: poseObj,
    positionError: Number.isFinite(sol.positionError) ? sol.positionError : null,
    orientationError: Number.isFinite(sol.orientationError) ? sol.orientationError : null,
    message: sol.message || 'IK 成功',
  }
}

async function harnessCommand(body) {
  const joints = body && body.joints
  if (!Array.isArray(joints) || joints.length !== 6 || !joints.every(v => Number.isFinite(Number(v)))) {
    throw new Error('joints 必须是 6 个有限数值（弧度）')
  }
  const cmd = await harnessSendJoints(joints.map(Number))
  const poseObj = harnessPoseFromJoints(Object.fromEntries(HARNESS_JOINT_NAMES.map((n, i) => [n, cmd.joints[i]])))
  return { ok: true, joints: cmd.joints, counts: cmd.counts, pose: poseObj, targetPose: poseObj }
}

function serveHarnessCamera(req, res, kind) {
  if (!['wrist', 'd435_rgb', 'd435_depth'].includes(kind)) return sendJson(res, 404, { error: 'unknown camera kind' })
  res.writeHead(200, {
    'content-type': 'multipart/x-mixed-replace; boundary=frame',
    'cache-control': 'no-store', connection: 'close',
  })
  const child = spawn('bash', [HARNESS_CAMERA_SH, '--stream', '--kind', kind], { stdio: ['ignore', 'pipe', 'pipe'], env: process.env })
  let buffer = Buffer.alloc(0)
  let stderr = ''
  child.stderr.on('data', d => { stderr = (stderr + d.toString()).slice(-1200) })
  child.stdout.on('data', chunk => {
    buffer = Buffer.concat([buffer, chunk])
    while (buffer.length >= 4) {
      const n = buffer.readUInt32LE(0)
      if (n <= 0 || n > 5 * 1024 * 1024) { buffer = Buffer.alloc(0); break }
      if (buffer.length < 4 + n) break
      const jpeg = buffer.subarray(4, 4 + n)
      buffer = buffer.subarray(4 + n)
      try {
        res.write(`--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${jpeg.length}\r\n\r\n`)
        res.write(jpeg)
        res.write('\r\n')
      } catch { try { child.kill('SIGKILL') } catch {} ; return }
    }
  })
  let stopped = false
  const stop = () => {
    if (stopped) return
    stopped = true
    try { child.kill('SIGKILL') } catch {}
    try { if (!res.writableEnded) res.end() } catch {}
  }
  req.on('close', stop)
  req.on('error', stop)
  child.on('error', e => { log(`[harness] 相机助手启动失败(${kind}): ${e.message}`); stop() })
  child.on('exit', code => {
    if (code && code !== 0 && code !== null && stderr.trim()) log(`[harness] 相机 ${kind} 退出: ${stderr.trim().split('\n').slice(-1)[0]}`)
    stop()
  })
}

function harnessSnapshot(kind) {
  return new Promise((resolve, reject) => {
    if (!['wrist', 'd435_rgb', 'd435_depth'].includes(kind)) return reject(new Error('不支持的画面类型'))
    const child = spawn('bash', [HARNESS_CAMERA_SH, '--kind', kind, '--once'], { stdio: ['ignore', 'pipe', 'pipe'], env: process.env })
    const chunks = []
    let err = ''
    const timer = setTimeout(() => { try { child.kill('SIGKILL') } catch {} ; reject(new Error('抓拍画面超时')) }, 25000)
    child.stdout.on('data', d => chunks.push(d))
    child.stderr.on('data', d => { err = (err + d.toString()).slice(-1200) })
    child.on('error', e => { clearTimeout(timer); reject(e) })
    child.on('exit', code => {
      clearTimeout(timer)
      if (code === 0 && chunks.length) return resolve(Buffer.concat(chunks))
      const tail = err.trim().split('\n').slice(-2).join(' | ')
      reject(new Error(tail || `抓拍失败（退出码 ${code}）`))
    })
  })
}

async function harnessChat(body) {
  const raw = Array.isArray(body && body.messages) ? body.messages : []
  const clean = raw
    .filter(m => m && (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string' && m.content.trim())
    .slice(-20)
    .map(m => ({ role: m.role, content: m.content }))
  while (clean.length && clean[0].role !== 'user') clean.shift()
  if (!clean.length) throw new Error('对话消息为空')
  let attach = body && body.attach
  if (attach && !['wrist', 'd435_rgb'].includes(attach)) attach = null
  if (attach) {
    const jpg = await harnessSnapshot(attach)
    const last = clean[clean.length - 1]
    if (last && last.role === 'user') last.images = [jpg.toString('base64')]
  }
  const system = {
    role: 'system',
    content: '你是 SO-101 机械臂的本地视觉助手。请用简洁中文回答；如果附带相机画面，请结合画面内容回答。',
  }
  const payload = {
    model: HARNESS_MODEL,
    messages: [system, ...clean],
    stream: false,
    think: false,
    options: { num_ctx: 8192, temperature: 0.3 },
  }
  const t0 = Date.now()
  let resp
  try {
    resp = await fetch(`${HARNESS_OLLAMA}/api/chat`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload), signal: AbortSignal.timeout(170000),
    })
  } catch (e) {
    if (e && (e.name === 'TimeoutError' || e.name === 'AbortError')) throw new Error('本地模型响应超时（170 秒）')
    throw new Error(`无法连接本地 Ollama（${HARNESS_OLLAMA}）：${e && e.message ? e.message : e}`)
  }
  if (!resp.ok) {
    let detail = ''
    try { detail = (await resp.text()).slice(0, 300) } catch {}
    throw new Error(`Ollama HTTP ${resp.status}${detail ? ': ' + detail : ''}`)
  }
  const data = await resp.json().catch(() => null)
  const content = String((data && data.message && data.message.content) || '').trim()
  if (!content) throw new Error('本地模型返回空回复（检查模型是否已加载）')
  return { ok: true, content, model: HARNESS_MODEL, totalMs: Date.now() - t0 }
}

/* ---------------- HTTP ---------------- */
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon' }

function sendJson(res, code, obj) { const body = JSON.stringify(obj); res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' }); res.end(body) }
function readBody(req) {
  return new Promise((resolve, reject) => {
    let data = ''; req.on('data', c => { data += c; if (data.length > 1e6) reject(new Error('请求体过大')) })
    req.on('end', () => { try { resolve(data ? JSON.parse(data) : {}) } catch (e) { reject(e) } })
    req.on('error', reject)
  })
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host}`)
  const p = url.pathname
  try {
    if (p === '/api/events') {
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', connection: 'keep-alive', 'x-accel-buffering': 'no' })
      res.write(`event: hello\ndata: ${JSON.stringify(snapshot())}\n\n`)
      sseClients.add(res)
      const hb = setInterval(() => { try { res.write(': ping\n\n') } catch {} }, 15000)
      req.on('close', () => { clearInterval(hb); sseClients.delete(res) })
      return
    }
    if (p === '/api/info') return sendJson(res, 200, { ...snapshot(), mock: MOCK, host: HOST, port: PORT })
    if (p === '/api/state') return sendJson(res, 200, snapshot())
    if (p === '/api/ports') return sendJson(res, 200, { ports: await listPorts(), mock: MOCK })
    if (p === '/api/connect' && req.method === 'POST') {
      const b = await readBody(req)
      const ids = await connectRole(b.role, b.port)
      return sendJson(res, 200, { ok: true, ids })
    }
    if (p === '/api/disconnect' && req.method === 'POST') {
      const b = await readBody(req); await disconnectRole(b.role); return sendJson(res, 200, { ok: true })
    }
    if (p === '/api/calibration/plan') {
      return sendJson(res, 200, {
        joints: CAL_JOINTS,
        gestures: CAL_GESTURES,
        anglesByRole: { follower: gestureAnglesFor('follower'), leader: gestureAnglesFor('leader') },
        minGestures: CAL_MIN_GESTURES,
        models: { follower: '/models/so101/follower.urdf', leader: '/models/so101/leader.urdf' },
        motionAllowed: motionAllowed(),
        mock: MOCK,
      })
    }
    if (p === '/api/calibration/capture' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await calibrationCapture(b.role || 'follower', b.gestureId))
    }
    if (p === '/api/calibration/compute' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await calibrationCompute(b.role || 'follower'))
    }
    if (p === '/api/calibration/apply' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await calibrationApply(b.role || 'follower', b.confirm))
    }
    if (p === '/api/calibration/verify' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await calibrationVerify(b.role || 'follower'))
    }
    if (p === '/api/calibration/reset' && req.method === 'POST') {
      const b = await readBody(req)
      calSessions.delete(b.role || 'follower')
      return sendJson(res, 200, { ok: true })
    }
    if (p === '/api/safety/unlock' && req.method === 'POST') {
      const b = await readBody(req)
      if (b.confirm !== 'UNLOCK') throw new Error('确认参数不正确')
      motionUnlocked = true
      log('⚠ 已通过页面解锁运动/写入权限（本服务进程内有效）')
      broadcast('state', snapshot())
      return sendJson(res, 200, { ok: true, motionAllowed: motionAllowed() })
    }
    if (p === '/api/safety/lock' && req.method === 'POST') {
      motionUnlocked = false
      log('已锁定运动/写入权限（恢复只读）')
      broadcast('state', snapshot())
      return sendJson(res, 200, { ok: true, motionAllowed: motionAllowed() })
    }
    if (p === '/api/torque/release' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await releaseTorque(b.role || 'leader'))
    }
    if (p === '/api/torque/restore' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await restoreTorque(b.role || 'leader'))
    }
    if (p === '/api/camera/info') {
      return sendJson(res, 200, { ...(await cameraInfo(true)), frames: listCameraFrames() })
    }
    if (p === '/api/camera/snapshot' && req.method === 'POST') {
      await cameraInfo()
      const data = await runCameraHelper(['snapshot', '--outdir', CAMERA_DIR], { timeoutMs: 20000 })
      log(`[相机] 已抓拍标定帧: ${data.file}`)
      return sendJson(res, 200, { ...data, frames: listCameraFrames() })
    }
    if (p === '/api/camera/frames' && req.method === 'POST') {
      return sendJson(res, 200, { frames: listCameraFrames() })
    }
    if (p === '/api/camera/frames/clear' && req.method === 'POST') {
      for (const f of listCameraFrames()) { try { fs.unlinkSync(path.join(CAMERA_DIR, f)) } catch {} }
      return sendJson(res, 200, { ok: true, frames: [] })
    }
    if (p === '/api/camera/calibration') {
      let data = null
      try { data = JSON.parse(fs.readFileSync(CAMERA_CALIB, 'utf8')) } catch {}
      return sendJson(res, 200, { calibration: data, frames: listCameraFrames() })
    }
    if (p === '/api/camera/calibrate' && req.method === 'POST') {
      const b = await readBody(req)
      const board = b.board === 'chessboard' ? 'chessboard' : 'charuco'
      const cols = Math.max(3, Math.min(30, Number(b.cols) || (board === 'charuco' ? 8 : 9)))
      const rows = Math.max(3, Math.min(30, Number(b.rows) || (board === 'charuco' ? 5 : 6)))
      const square = Number(b.square) || (board === 'charuco' ? 35 : 25)
      const marker = Number(b.marker) || 26
      const dict = typeof b.dict === 'string' && /^DICT_[A-Za-z0-9_]+$/.test(b.dict) ? b.dict : 'DICT_4X4_50'
      const minFrames = Math.max(4, Math.min(30, Number(b.minFrames) || 6))
      const data = await runCameraHelper(['calibrate', '--dir', CAMERA_DIR, '--out', CAMERA_CALIB,
        '--board', board, '--cols', String(cols), '--rows', String(rows), '--square', String(square),
        '--marker', String(marker), '--dict', dict, '--min-frames', String(minFrames)], { timeoutMs: 180000 })
      log(`[相机] 标定完成(${board}${data.dictionary ? '/' + data.dictionary : ''})：RMS=${data.rms.toFixed(2)}，使用 ${data.used_frames.length}/${data.total_frames} 帧`)
      return sendJson(res, 200, data)
    }
    if (p.startsWith('/api/camera/frame/')) {
      const name = path.basename(decodeURIComponent(p.slice('/api/camera/frame/'.length)))
      const full = path.join(CAMERA_DIR, name)
      if (!/^frame-\d+\.jpg$/.test(name) || !full.startsWith(CAMERA_DIR) || !fs.existsSync(full)) return sendJson(res, 404, { error: 'not found' })
      res.writeHead(200, { 'content-type': 'image/jpeg', 'cache-control': 'no-store' })
      return fs.createReadStream(full).pipe(res)
    }
    if (p === '/api/camera/stream') {
      const q = new URL(req.url, 'http://x').searchParams
      const undistort = q.get('undistort') === '1'
      const info = await cameraInfo()
      if (!info.device) return sendJson(res, 503, { error: '没有可用相机' })
      res.writeHead(200, { 'content-type': 'multipart/x-mixed-replace; boundary=frame', 'cache-control': 'no-store', connection: 'close' })
      const args = ['stream', '--device', info.device, '--width', String(info.width || 640), '--height', String(info.height || 480)]
      if (undistort) { args.push('--undistort', '--calibration', CAMERA_CALIB) }
      const child = spawn('python3', [CAMERA_HELPER, ...args], { stdio: ['ignore', 'pipe', 'ignore'] })
      let buffer = Buffer.alloc(0)
      child.stdout.on('data', chunk => {
        buffer = Buffer.concat([buffer, chunk])
        while (buffer.length >= 4) {
          const n = buffer.readUInt32LE(0)
          if (n <= 0 || n > 5 * 1024 * 1024) { buffer = Buffer.alloc(0); break }
          if (buffer.length < 4 + n) break
          const jpeg = buffer.subarray(4, 4 + n)
          buffer = buffer.subarray(4 + n)
          try {
            res.write(`--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${jpeg.length}\r\n\r\n`)
            res.write(jpeg)
            res.write('\r\n')
          } catch { try { child.kill('SIGKILL') } catch {} ; return }
        }
      })
      const stop = () => { try { child.kill('SIGKILL') } catch {} ; try { res.end() } catch {} }
      req.on('close', stop)
      child.on('exit', () => { try { res.end() } catch {} })
      return
    }
    if (p === '/api/endpoint/state') {
      const role = new URL(req.url, 'http://x').searchParams.get('role') || 'follower'
      return sendJson(res, 200, endpointState(role))
    }
    if (p === '/api/endpoint/start' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await endpointStart(b.role || 'follower'))
    }
    if (p === '/api/endpoint/next' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await endpointNext(b.role || 'follower'))
    }
    if (p === '/api/endpoint/retry' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await endpointRetry(b.role || 'follower'))
    }
    if (p === '/api/endpoint/cancel' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await endpointCancel(b.role || 'follower'))
    }
    if (p === '/api/endpoint/apply' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await endpointApply(b.role || 'follower', b.confirm))
    }
    if (p === '/api/limits/start' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await limitsStart(b.role || 'follower'))
    }
    if (p === '/api/limits/status') {
      const role = new URL(req.url, 'http://x').searchParams.get('role') || 'follower'
      return sendJson(res, 200, limitsStatus(role))
    }
    if (p === '/api/limits/preview' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, limitsPreview(b.role || 'follower'))
    }
    if (p === '/api/limits/apply' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, await limitsApply(b.role || 'follower', b.confirm))
    }
    if (p === '/api/limits/reset' && req.method === 'POST') {
      const b = await readBody(req)
      return sendJson(res, 200, limitsReset(b.role || 'follower'))
    }
    if (p === '/api/teleop/legacy/start' && req.method === 'POST') {
      return sendJson(res, 200, await legacyTeleopStart())
    }
    if (p === '/api/teleop/legacy/stop' && req.method === 'POST') {
      await legacyTeleopStop(false)
      return sendJson(res, 200, { ok: true })
    }
    if (p === '/api/firmware/refresh' && req.method === 'POST') {
      const b = await readBody(req)
      const r = roles[b.role || 'follower']
      if (!r.connected) throw new Error(`${b.role || 'follower'} 未连接`)
      if (r.driver && typeof r.driver._readFirmware === 'function') r.firmware = await r.driver._readFirmware()
      broadcast('state', snapshot())
      return sendJson(res, 200, { ok: true, firmware: r.firmware || null })
    }
    if (p === '/api/backup' && req.method === 'POST') {
      const b = await readBody(req); const job = await startBackup(b.role); return sendJson(res, 200, { ok: true, job: publicJob(job) })
    }
    if (p === '/api/calibrate/start' && req.method === 'POST') {
      const b = await readBody(req)
      if (b.role && b.role !== 'follower') log('注意：通常校准 follower；leader 只读/手动摆位也可校准')
      const job = await startCalibrate(b.role || 'follower', b.ids)
      return sendJson(res, 200, { ok: true, job: publicJob(job) })
    }
    if (p === '/api/job/input' && req.method === 'POST') {
      const b = await readBody(req); const job = await jobInput(b.jobId, b.text ?? ''); return sendJson(res, 200, { ok: true, job: publicJob(job) })
    }
    if (p === '/api/job/stop' && req.method === 'POST') {
      const b = await readBody(req); await stopJob(b.jobId); return sendJson(res, 200, { ok: true })
    }
    if (p === '/api/teleop/start' && req.method === 'POST') {
      const r = await startTeleop(); return sendJson(res, 200, { ok: true, job: publicJob(r.job), teleop: r.teleop })
    }
    if (p === '/api/teleop/stop' && req.method === 'POST') { await stopTeleop(); return sendJson(res, 200, { ok: true }) }
    if (p === '/api/logs') {
      const n = Math.min(2000, Number(new URL(req.url, 'http://x').searchParams.get('limit') || 300))
      return sendJson(res, 200, { build: BUILD, file: logFilePath(), lines: logLines.slice(-n) })
    }
    if (p === '/api/estop' && req.method === 'POST') {
      log('⚠ 急停：立即停止遥操作并断开两臂力矩')
      const report = { ok: true, torqueOff: {}, errors: [] }
      try { if (legacyTeleop) await legacyTeleopStop(true) } catch (e) { report.errors.push('停止遥操作: ' + e.message) }
      try { if (teleop.active) await stopTeleop() } catch (e) { report.errors.push('停止遥操作: ' + e.message) }
      for (const role of ['leader', 'follower']) {
        const r = roles[role]
        if (!r.connected || !r.driver) { report.torqueOff[role] = '未连接'; continue }
        try {
          if (MOCK) { await r.driver.estop(); report.torqueOff[role] = []; continue }
          const bus = r.driver.servo.bus
          // 最快路径：一次 syncWrite 断全部力矩；失败再逐电机兜底
          try {
            await bus.syncWrite(r.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 300 })
          } catch (e) {
            for (const id of r.ids) {
              try { await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 300 }) } catch (e2) { report.errors.push(`${role} M${id}: ${e2.message}`) }
            }
          }
          const v = await busReadManyMap(r.driver.servo, r.ids, ['torqueEnable'], { timeoutMs: 300 }).catch(() => null)
          const stillOn = v ? Object.entries(v).filter(([id, x]) => id !== '_missingIds' && x.torqueEnable !== 0).map(([id]) => Number(id)) : []
          report.torqueOff[role] = stillOn
          if (stillOn.length) report.errors.push(`${role} 力矩未关闭: M${stillOn.join(',')}`)
          log(`[急停] ${role} 力矩已断开${stillOn.length ? '（未关闭: M' + stillOn.join(',') + '）' : ''}`)
        } catch (e) { report.errors.push(`${role}: ${e.message}`); log('[急停] ' + role + ' 失败: ' + e.message) }
      }
      motionUnlocked = false
      log('急停完成：已恢复只读锁定' + (report.errors.length ? '；异常: ' + report.errors.join('；') : ''))
      broadcast('state', snapshot())
      return sendJson(res, 200, report)
    }
    if (p === '/api/harness/state') return sendJson(res, 200, harnessState())
    if (p === '/api/harness/move' && req.method === 'POST') return sendJson(res, 200, await harnessMove(await readBody(req)))
    if (p === '/api/harness/command' && req.method === 'POST') return sendJson(res, 200, await harnessCommand(await readBody(req)))
    if (p === '/api/harness/chat' && req.method === 'POST') return sendJson(res, 200, await harnessChat(await readBody(req)))
    if (p.startsWith('/api/harness/camera/')) return serveHarnessCamera(req, res, decodeURIComponent(p.slice('/api/harness/camera/'.length)))
    if (p.startsWith('/api/')) return sendJson(res, 404, { error: 'not found' })

    // 静态文件
    let file = p === '/' ? '/index.html' : p
    file = path.normalize(file).replace(/^(\.\.[/\\])+/, '')
    const full = path.join(WEB_ROOT, file)
    if (!full.startsWith(WEB_ROOT) || !fs.existsSync(full) || fs.statSync(full).isDirectory()) return sendJson(res, 404, { error: 'not found' })
    res.writeHead(200, { 'content-type': MIME[path.extname(full)] || 'application/octet-stream', 'cache-control': 'no-store' })
    fs.createReadStream(full).pipe(res)
  } catch (e) {
    lastError = e.message
    log('请求错误: ' + e.message)
    if (!res.headersSent) sendJson(res, 400, { error: e.message })
  }
})

startPolling()
function listenWithFallback(port, attempt = 0) {
  server.once('error', (error) => {
    if (error.code === 'EADDRINUSE' && !EXPLICIT_PORT && attempt < 9) {
      console.error(`端口 ${port} 已被占用，自动改用 ${port + 1} …`)
      PORT = port + 1
      setTimeout(() => listenWithFallback(PORT, attempt + 1), 60)
      return
    }
    console.error(`\n启动失败：${error.message}`)
    if (error.code === 'EADDRINUSE') {
      console.error(`  端口 ${port} 被占用。可以：① 关掉占用它的旧进程（在旧终端按 Ctrl+C，或 pkill -f "server/index.mjs"）；`)
      console.error('  ② 或指定其它端口：./start.sh --port 8321')
    }
    process.exitCode = 1
  })
  server.listen(port, HOST, () => {
    console.log(`\n  SO-ARM101 本地控制台已启动${MOCK ? '（模拟模式）' : '（真实硬件模式）'}`)
    console.log(`   安全锁: ${MOCK ? '模拟模式（无真实硬件，运动操作仅虚拟）' : motionAllowed() ? '⚠ 已允许运动/写入（可通过页面「锁定」恢复只读）' : '只读模式（默认；在页面右上角点「解锁运动」开启校准/遥操作）'}`)
    for (const u of lanUrls()) console.log('   ' + u)
    console.log(`   工具链: ${TOOLCHAIN}${fs.existsSync(path.join(TOOLCHAIN, 'package.json')) ? '' : '  ⚠ 未找到'}`)
    console.log('')
  })
}
listenWithFallback(PORT)

// 忽略挂起信号：防止 Ctrl+Z 把控制服务冻结（冻结后急停/遥操作都会失效）
try {
  process.on('SIGTSTP', () => { console.log('\n⚠ 收到挂起信号（Ctrl+Z）已忽略：控制服务必须保持运行；退出请按 Ctrl+C。') })
  process.on('SIGTTIN', () => {})
  process.on('SIGTTOU', () => {})
} catch {}

process.on('SIGINT', () => { if (teleop.active) stopTeleop(); for (const r of Object.values(roles)) r.driver?.close?.(); server.close(() => process.exit(0)) })
