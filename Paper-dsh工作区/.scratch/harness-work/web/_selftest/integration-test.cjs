/* 集成自测：真实 app.js（参考项目，只读）+ 新 harness.js（暂存）在同一页面运行，
 * 验证 app.js 的标签切换与 harness.js 的 onShow/onHide 协作正常、互不破坏。
 * 运行：node _selftest/integration-test.cjs
 * 说明：用 jsdom 模拟浏览器；app.js / viewer.js 从参考项目读取（不修改），EVENTSOURCE/fetch 为 mock。
 */
const fs = require('fs')
const path = require('path')
const { JSDOM, VirtualConsole } = require('/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/domtest/node_modules/jsdom')

const WEB = path.resolve(__dirname, '..')
const REF = '/home/nepenthe/zmf/Paper/paper_ws/src/robonine-local-ui/web'
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
let passed = 0
const failures = []
function ok(cond, label, extra) {
  if (cond) { passed++; console.log('  PASS ' + label) }
  else { failures.push(label + (extra !== undefined ? ' | ' + JSON.stringify(extra) : '')); console.log('  FAIL ' + label + (extra !== undefined ? ' | ' + JSON.stringify(extra) : '')) }
}

let html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8')
html = html.replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/g, '')
html = html.replace(/<script[^>]*src="\/harness\.js"[^>]*><\/script>/g, '')
const ORIGINAL_HTML = fs.readFileSync(path.join(REF, 'index.html'), 'utf8')
  .replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/g, '')

const MOCK_VIEWER = `
class MockArmViewer {
  constructor(canvas) {
    this.canvas = canvas; this.robot = null; this.poses = []; this.views = []; this.resizeCalls = 0; this.loadedUrl = null
    window.__armViewers = window.__armViewers || []; window.__armViewers.push(this)
  }
  async load(url) { this.loadedUrl = url; this.robot = { joints: {} }; return this.robot }
  setPose(angles, opts) { this.poses.push({ angles, opts: opts || {} }) }
  setView(name) { this.views.push(name) }
  _resize() { this.resizeCalls++ }
  dispose() {}
}
`
let appJs = fs.readFileSync(path.join(REF, 'app.js'), 'utf8')
if (!/^import \{ ArmViewer \} from '\/viewer\.js'$/m.test(appJs)) throw new Error('app.js import 行未找到')
appJs = appJs.replace(/^import \{ ArmViewer \} from '\/viewer\.js'$/m, 'const ArmViewer = window.__MockArmViewer')
let harnessJs = fs.readFileSync(path.join(WEB, 'harness.js'), 'utf8')
if (!/^import \{ ArmViewer \} from '\.\/viewer\.js'$/m.test(harnessJs)) throw new Error('harness.js import 行未找到')
harnessJs = harnessJs.replace(/^import \{ ArmViewer \} from '\.\/viewer\.js'$/m, 'const ArmViewer = window.__MockArmViewer')
const iife = (code) => '(function(){\n' + code + '\n})();'

const calls = []
const mock = { connected: false, motionAllowed: false, torqueOn: false, actual: [0.35, 0.25, -0.45, 0.30, 0.20, 0.20] }
const names = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper']
const fk = (j) => ({ x: 0.38 + 0.05 * j[0], y: -0.12 + 0.08 * j[1], z: 0.22 + 0.05 * j[2], roll: 0.2 * j[3], pitch: 0.5 * j[4], yaw: 0.2 * j[0] })
const appSnapshot = {
  build: 'integration-test', mock: false, motionAllowed: false, readonly: true, unlockable: true, toolchainOk: true,
  roles: {
    leader: { connected: false, port: null, motors: [], error: null },
    follower: { connected: false, port: null, motors: [], error: null },
  },
  teleop: { active: false, mode: null, jobId: null, startedAt: null },
  jobs: [], lanUrls: ['http://127.0.0.1:8321'], lastError: null,
}
const routes = {
  'GET /api/ports': () => ({
    ports: [
      { path: '/dev/soarm101-leader', label: 'leader', stable: true, roleHint: 'leader' },
      { path: '/dev/soarm101-follower', label: 'follower', stable: true, roleHint: 'follower' },
    ], mock: false,
  }),
  'GET /api/camera/info': () => ({ device: null, cameras: [], frames: [] }),
  'GET /api/camera/calibration': () => ({ calibration: null, frames: [] }),
  'GET /api/state': () => ({ ...appSnapshot, motionAllowed: mock.motionAllowed }),
  'POST /api/connect': (b) => { if (b.role === 'follower') mock.connected = true; return { ok: true, ids: [1, 2, 3, 4, 5, 6] } },
  'GET /api/harness/state': () => ({
    ok: true, connected: mock.connected, port: mock.connected ? '/dev/soarm101-follower' : null, error: null,
    mock: false, motionAllowed: mock.motionAllowed, torqueOn: mock.torqueOn,
    joints: mock.connected ? Object.fromEntries(names.map((n, i) => [n, mock.actual[i]])) : null,
    pose: mock.connected ? fk(mock.actual) : null,
  }),
  'POST /api/safety/unlock': () => { mock.motionAllowed = true; return { ok: true, motionAllowed: true } },
  'POST /api/safety/lock': () => { mock.motionAllowed = false; return { ok: true, motionAllowed: false } },
  'POST /api/torque/restore': () => { mock.torqueOn = true; return { ok: true } },
  'POST /api/torque/release': () => { mock.torqueOn = false; return { ok: true, stillOn: [] } },
  'POST /api/estop': () => { mock.motionAllowed = false; mock.torqueOn = false; return { ok: true, torqueOff: {}, errors: [] } },
  'POST /api/harness/command': (b) => { mock.actual = b.joints.slice(); return { ok: true, joints: b.joints, counts: [0, 0, 0, 0, 0, 0] } },
  'POST /api/harness/move': (b) => {
    const pose = { x: b.position[0], y: b.position[1], z: b.position[2], roll: b.rpy[0], pitch: b.rpy[1], yaw: b.rpy[2] }
    return { ok: true, joints: b.seed, targetJoints: [...b.seed, 0.2], pose, positionError: 0.0001, orientationError: 0.0001, message: 'ok' }
  },
  'POST /api/harness/chat': () => ({ ok: true, content: '集成测试回复', model: 'qwen3-vl:8b', totalMs: 10 }),
}

function makeDom(htmlText, { withHarness = true, withApp = true } = {}) {
  const errors = []
  const vc = new VirtualConsole()
  vc.on('jsdomError', (e) => errors.push('jsdomError: ' + e.message))
  vc.on('error', (...a) => errors.push('console.error: ' + a.join(' ')))
  const dom = new JSDOM(htmlText, { url: 'http://127.0.0.1:8321/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole: vc })
  const w = dom.window
  w.__MockArmViewer = w.eval('(' + MOCK_VIEWER.replace(/^class MockArmViewer/, 'class ') + ')')
  w.EventSource = class {
    constructor(u) { this.url = u; this.l = {}; w.__es = this }
    addEventListener(t, f) { (this.l[t] = this.l[t] || []).push(f) }
    close() {}
    emit(t, data) { for (const f of this.l[t] || []) f({ data: JSON.stringify(data) }) }
  }
  w.fetch = async (url, opts = {}) => {
    const pathname = String(url).split('?')[0]
    const method = (opts.method || 'GET').toUpperCase()
    const body = opts.body ? JSON.parse(opts.body) : undefined
    calls.push({ method, path: pathname, body })
    const fn = routes[method + ' ' + pathname]
    if (!fn) return { ok: false, status: 404, json: async () => ({ error: 'not found' }) }
    try { const data = await fn(body); return { ok: true, status: 200, json: async () => data } }
    catch (e) { return { ok: false, status: e.status || 500, json: async () => ({ error: e.message }) } }
  }
  w.alert = (m) => errors.push('ALERT: ' + m)
  w.confirm = () => true
  w.addEventListener('error', (e) => errors.push('window.error: ' + (e.message || e.error)))
  w.addEventListener('unhandledrejection', (e) => errors.push('unhandledrejection: ' + (e.reason && e.reason.message || e.reason)))
  try {
    if (withApp) w.eval(iife(appJs))
    if (withHarness) w.eval(iife(harnessJs))
  } catch (e) { errors.push('eval error: ' + e.message + '\n' + e.stack) }
  return { dom, w, errors }
}
const countCalls = (method, p) => calls.filter((c) => c.method === method && c.path === p).length
const tabOf = (w, view) => w.document.querySelector(`#tabs button[data-view="${view}"]`)

;(async () => {
  console.log('\n== 集成 1：app.js + harness.js 同页；真实标签切换 ==')
  calls.length = 0
  const { dom, w, errors } = makeDom(html)
  await sleep(120)
  if (w.__es) w.__es.emit('hello', appSnapshot)
  await sleep(120)
  const $ = (id) => w.document.getElementById(id)
  ok(errors.length === 0, '加载 app.js + harness.js 后无 JS 错误', errors)
  ok($('sbMode').textContent.includes('真实硬件'), 'app.js 正常渲染（SSE hello）', $('sbMode').textContent)
  ok($('hCameraSummary').textContent === '已关闭', '首屏 harness 未启动（相机已关闭）')
  ok(countCalls('GET', '/api/harness/state') === 0, '首屏 harness 不轮询')
  ok(w.document.querySelectorAll('#hCamGrid img').length === 0, '首屏 harness 不启动相机')

  // 用真实 app.js 的点击处理切换标签：点 harness
  tabOf(w, 'harness').click()
  await sleep(80)
  ok(tabOf(w, 'harness').classList.contains('active'), '点击后 tab 按钮 active（app.js）')
  ok($('view-harness').classList.contains('active'), '点击后 #view-harness.active（app.js）')
  ok(!$('view-connect').classList.contains('active'), '点击后 #view-connect 取消 active（app.js）')
  ok($('hConnPill').textContent.includes('已连接'), 'harness.js onShow 自动连接 follower', $('hConnPill').textContent)
  await sleep(320)
  ok(w.document.querySelectorAll('#hCamGrid img').length === 3, '切到 harness 后 3 路相机启动')
  ok(w.__armViewers && w.__armViewers.length === 1, '切到 harness 后创建 1 个 ArmViewer（含 app.js 自己的 viewer 未初始化）', w.__armViewers && w.__armViewers.length)
  ok(countCalls('GET', '/api/harness/state') >= 2, 'harness 状态轮询运行中', countCalls('GET', '/api/harness/state'))

  // 通过顶部按钮解锁 + 使能（app.js 的 motionToggle 需要 uiModal 输入 UNLOCK；直接调用 harness 的按钮更简单）
  $('hUnlockBtn').click()
  await sleep(80)
  ok(mock.motionAllowed === true, 'harness 解锁调用 /api/safety/unlock')
  $('hTorqueRestoreBtn').click()
  await sleep(80)
  ok(mock.torqueOn === true, 'harness 使能调用 /api/torque/restore')

  // 切到 logs（app.js 切换 .active；harness.js 应 onHide）
  tabOf(w, 'logs').click()
  await sleep(60)
  ok(tabOf(w, 'logs').classList.contains('active') && $('view-logs').classList.contains('active'), '切到日志标签（app.js）')
  ok(!$('view-harness').classList.contains('active'), '离开后 #view-harness 取消 active')
  const imgs = [...w.document.querySelectorAll('#hCamGrid img')]
  ok(imgs.length === 3 && imgs.every((im) => im.getAttribute('src') === null), '离开 harness 后清空所有相机 img.src', imgs.map((im) => im.getAttribute('src')))
  const atHide = countCalls('GET', '/api/harness/state')
  await sleep(650)
  ok(countCalls('GET', '/api/harness/state') <= atHide + 1, '离开 harness 后停止轮询', { atHide, now: countCalls('GET', '/api/harness/state') })
  ok(errors.length === 0, '切走过程无 JS 错误', errors)

  // 切回 harness：复用 viewer、重启相机与轮询
  tabOf(w, 'harness').click()
  await sleep(320)
  ok($('view-harness').classList.contains('active'), '切回 harness 正常显示')
  ok(w.__armViewers.length === 1, '切回后不重复创建 ArmViewer', w.__armViewers.length)
  ok(w.document.querySelectorAll('#hCamGrid img').length === 3 && [...w.document.querySelectorAll('#hCamGrid img')].every((im) => im.getAttribute('src')), '切回后相机流重启')
  ok(countCalls('GET', '/api/harness/state') >= atHide + 2, '切回后恢复状态轮询', { atHide, now: countCalls('GET', '/api/harness/state') })
  ok(errors.length === 0, '切回后无 JS 错误', errors)
  dom.window.close()

  console.log('\n== 集成 2：旧 index.html（无 harness 结构）+ harness.js 存在时静默跳过、不报错 ==')
  calls.length = 0
  const r2 = makeDom(ORIGINAL_HTML, { withHarness: true, withApp: true })
  await sleep(120)
  if (r2.w.__es) r2.w.__es.emit('hello', appSnapshot)
  await sleep(120)
  ok(r2.errors.length === 0, '无 #view-harness 时 harness.js 不报错', r2.errors)
  // app.js 标签切换照常工作
  r2.w.document.querySelector('#tabs button[data-view="logs"]').click()
  await sleep(60)
  ok(r2.w.document.getElementById('view-logs').classList.contains('active'), '旧页面标签切换仍正常（app.js）')
  ok(countCalls('GET', '/api/harness/state') === 0, '旧页面不产生 harness 请求')
  ok(r2.errors.length === 0, '旧页面无错误', r2.errors)
  r2.dom.window.close()

  console.log('\n========================================')
  console.log(`PASS: ${passed}  FAIL: ${failures.length}`)
  if (failures.length) { console.log('FAILURES:'); failures.forEach((f) => console.log(' - ' + f)); process.exit(1) }
  process.exit(0)
})().catch((e) => { console.error('\nTEST CRASH:', e); process.exit(2) })
