/* Harness 前端 jsdom 自测：mock fetch + mock ArmViewer，覆盖四大功能关键流程。
 * 运行：node _selftest/ui-test.cjs
 * 注意：仅用于自测，不属于交付文件；交付文件为 ../index.html ../styles.css ../harness.js。
 */
const fs = require('fs')
const path = require('path')
const { JSDOM, VirtualConsole } = require('/home/nepenthe/zmf/Paper/Paper-dsh工作区/.scratch/domtest/node_modules/jsdom')

const WEB = path.resolve(__dirname, '..')
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
let passed = 0
const failures = []
function ok(cond, label, extra) {
  if (cond) { passed++; console.log('  PASS ' + label) }
  else { failures.push(label + (extra !== undefined ? ' | ' + JSON.stringify(extra) : '')); console.log('  FAIL ' + label + (extra !== undefined ? ' | ' + JSON.stringify(extra) : '')) }
}

/* ---------- 构造页面：去掉 module script，把 harness.js 的 import 换成 mock ArmViewer ---------- */
const MOCK_VIEWER = `
class ArmViewer {
  constructor(canvas) {
    this.canvas = canvas; this.robot = null; this.poses = []; this.views = []; this.resizeCalls = 0
    window.__armViewers = window.__armViewers || []; window.__armViewers.push(this)
  }
  async load(url) { this.loadedUrl = url; this.robot = { joints: {} }; return this.robot }
  setPose(angles, opts) { this.poses.push({ angles: JSON.parse(JSON.stringify(angles)), opts: opts || {} }) }
  setView(name) { this.views.push(name) }
  _resize() { this.resizeCalls++ }
  dispose() {}
}
`
let html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8')
html = html.replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/g, '')
html = html.replace(/<script[^>]*src="\/harness\.js"[^>]*><\/script>/g, '')
let js = fs.readFileSync(path.join(WEB, 'harness.js'), 'utf8')
if (!/^import \{ ArmViewer \} from '\.\/viewer\.js'$/m.test(js)) throw new Error('harness.js import 行未找到')
js = js.replace(/^import \{ ArmViewer \} from '\.\/viewer\.js'$/m, MOCK_VIEWER)

/* ---------- mock 后端 ---------- */
let callId = 0
const calls = []
const savedStorage = {}
const w0 = {} // 占位；真实 window 在下面赋值
const G_MIN = -0.174533, G_MAX = 1.74533
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v))
const fakeFk = (j) => ({
  x: 0.38 + 0.05 * j[0],
  y: -0.12 + 0.08 * j[1],
  z: 0.22 + 0.05 * j[2],
  roll: 0.2 * j[3],
  pitch: 0.5 * j[4],
  yaw: 0.2 * j[0],
})
const mock = {
  connected: false, motionAllowed: false, torqueOn: false, mockMode: false,
  actual: [0.35, 0.25, -0.45, 0.30, 0.20, 0.20],
  pending: null, // { joints, at }
  rejectMove: false, rejectCommand: false, rejectRestore: false,
  chatDelay: 40, chatResult: 'ok', lastChatBody: null,
  connectIds: [1, 2, 3, 4, 5, 6],
  connectError: null,
  offline: false,
}
const resetMock = () => {
  mock.connected = false; mock.motionAllowed = false; mock.torqueOn = false; mock.mockMode = false
  mock.actual = [0.35, 0.25, -0.45, 0.30, 0.20, 0.20]; mock.pending = null
  mock.rejectMove = false; mock.rejectCommand = false; mock.rejectRestore = false
  mock.chatDelay = 40; mock.chatResult = 'ok'; mock.lastChatBody = null
  mock.connectIds = [1, 2, 3, 4, 5, 6]; mock.connectError = null; mock.offline = false
  calls.length = 0
}
function statePayload() {
  if (mock.pending && Date.now() >= mock.pending.at) {
    mock.actual = mock.pending.joints.slice()
    mock.pending = null
  }
  return {
    ok: true, connected: mock.connected, port: mock.connected ? '/dev/soarm101-follower' : null,
    error: null, mock: mock.mockMode, motionAllowed: mock.motionAllowed, torqueOn: mock.torqueOn,
    joints: mock.connected ? Object.fromEntries(['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper'].map((n, i) => [n, mock.actual[i]])) : null,
    pose: mock.connected ? fakeFk(mock.actual) : null,
    limits: {},
  }
}
function requireMotion() {
  if (!mock.connected) { const e = new Error('follower 未连接'); e.status = 400; throw e }
  if (!mock.motionAllowed) { const e = new Error('只读模式：运动未解锁'); e.status = 403; throw e }
  if (!mock.torqueOn) { const e = new Error('力矩未使能，拒绝运动'); e.status = 409; throw e }
}
const routes = {
  'GET /api/ports': () => {
    if (mock.offline) { const e = new Error('not found'); e.status = 404; throw e }
    return {
    ports: [
      { path: '/dev/soarm101-leader', label: 'leader', stable: true, roleHint: 'leader' },
      { path: '/dev/soarm101-follower', label: 'follower', stable: true, roleHint: 'follower' },
    ], mock: false,
    }
  },
  'POST /api/connect': (b) => {
    if (mock.offline) { const e = new Error('not found'); e.status = 404; throw e }
    if (mock.connectError) { const e = new Error(mock.connectError); e.status = 400; throw e }
    if (b.role === 'follower') mock.connected = true
    return { ok: true, ids: mock.connectIds }
  },
  'GET /api/harness/state': () => {
    if (mock.offline) { const e = new Error('not found'); e.status = 404; throw e }
    return statePayload()
  },
  'POST /api/harness/move': (b) => {
    requireMotion()
    if (mock.rejectMove) { const e = new Error('安全拒绝：模拟拒绝 move'); e.status = 403; throw e }
    if (b.position[0] > 5) return { ok: false, error: 'IK 无解：目标不可达', positionError: 1.7, orientationError: 0.3 }
    const seed = b.seed
    let pose
    if (b.mode === 'pose') {
      pose = { x: b.position[0], y: b.position[1], z: b.position[2], roll: b.rpy[0], pitch: b.rpy[1], yaw: b.rpy[2] }
    } else {
      const base = fakeFk(seed)
      pose = { x: b.position[0], y: b.position[1], z: b.position[2], roll: base.roll, pitch: base.pitch, yaw: base.yaw }
    }
    const target6 = [...seed, G_MIN + clamp(b.gripperPercent, 0, 100) / 100 * (G_MAX - G_MIN)]
    mock.actual = target6.slice()
    mock.pending = null
    return { ok: true, joints: target6.slice(0, 5), targetJoints: target6, pose, positionError: 0.0002, orientationError: 0.0006, message: 'ok' }
  },
  'POST /api/harness/command': (b) => {
    requireMotion()
    if (mock.rejectCommand) { const e = new Error('安全拒绝：模拟拒绝 command'); e.status = 403; throw e }
    const j = b.joints.map((v, i) => clamp(v, ...[[-1.91986, 1.91986], [-1.74533, 1.74533], [-1.69, 1.69], [-1.65806, 1.65806], [-2.74385, 2.84121], [-0.174533, 1.74533]][i]))
    mock.pending = { joints: j, at: Date.now() + 350 }
    return { ok: true, joints: j, counts: [0, 0, 0, 0, 0, 0] }
  },
  'POST /api/safety/unlock': (b) => {
    if (b.confirm !== 'UNLOCK') { const e = new Error('确认参数不正确'); e.status = 400; throw e }
    mock.motionAllowed = true; return { ok: true, motionAllowed: true }
  },
  'POST /api/safety/lock': () => { mock.motionAllowed = false; return { ok: true, motionAllowed: false } },
  'POST /api/torque/restore': (b) => {
    if (mock.rejectRestore) { const e = new Error('恢复力矩失败：模拟'); e.status = 400; throw e }
    if (!mock.connected) { const e = new Error('follower 未连接'); e.status = 400; throw e }
    mock.torqueOn = true; return { ok: true }
  },
  'POST /api/torque/release': () => { mock.torqueOn = false; return { ok: true, stillOn: [] } },
  'POST /api/estop': () => {
    mock.torqueOn = false; mock.motionAllowed = false
    return { ok: true, torqueOff: { leader: '未连接', follower: [] }, errors: [] }
  },
  'POST /api/harness/chat': async (b) => {
    mock.lastChatBody = b
    await sleep(mock.chatDelay)
    if (mock.chatResult === 'fail') return { ok: false, error: 'Ollama 服务不可用（127.0.0.1:11434）' }
    return { ok: true, content: '这是第 ' + (b.messages.length) + ' 条请求的回复。', model: 'qwen3-vl:8b', totalMs: 1234 }
  },
}

function makeDom() {
  resetMock()
  const errors = []
  const vc = new VirtualConsole()
  vc.on('jsdomError', (e) => errors.push('jsdomError: ' + e.message))
  vc.on('error', (...a) => errors.push('console.error: ' + a.join(' ')))
  vc.on('warn', (...a) => { const s = a.join(' '); if (!/Not implemented|Could not parse CSS/.test(s)) errors.push('console.warn: ' + s) })
  const dom = new JSDOM(html, { url: 'http://127.0.0.1:8321/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole: vc })
  const w = dom.window
  w.fetch = async (url, opts = {}) => {
    const pathname = String(url).split('?')[0]
    const method = (opts.method || 'GET').toUpperCase()
    const body = opts.body ? JSON.parse(opts.body) : undefined
    const rec = { id: ++callId, method, path: pathname, body, at: Date.now() }
    calls.push(rec)
    const fn = routes[method + ' ' + pathname]
    if (!fn) {
      const err = new Error('no mock route: ' + method + ' ' + pathname)
      err.status = 404
      throw err
    }
    try {
      const data = await fn(body, rec)
      return { ok: true, status: 200, json: async () => data }
    } catch (e) {
      return { ok: false, status: e.status || 500, json: async () => ({ error: e.message }) }
    }
  }
  w.addEventListener('error', (e) => errors.push('window.error: ' + (e.message || e.error || 'unknown') + ' target=' + (e.target && e.target.tagName)))
  w.addEventListener('unhandledrejection', (e) => errors.push('unhandledrejection: ' + (e.reason && e.reason.message || e.reason)))
  w.alert = (m) => errors.push('ALERT: ' + m)
  w.confirm = () => true
  try { w.eval(js) } catch (e) { errors.push('eval error: ' + e.message + '\n' + e.stack) }
  return { dom, w, errors }
}

/* ---------- 测试辅助 ---------- */
function mkHelpers(w) {
  const $ = (id) => w.document.getElementById(id)
  const fire = (el, type, init = {}) => el.dispatchEvent(new w.Event(type, { bubbles: true, cancelable: true, ...init }))
  const setVal = (id, v) => { const el = $(id); el.value = String(v); fire(el, 'input') }
  const click = (id) => { const el = $(id); if (!el) throw new Error('missing #' + id); el.click() }
  const waitFor = async (cond, timeout = 4000, label = 'condition') => {
    const t0 = Date.now()
    while (Date.now() - t0 < timeout) { if (cond()) return true; await sleep(15) }
    throw new Error('waitFor timeout: ' + label)
  }
  const settle = async (ms = 120) => sleep(ms)
  return { $, fire, setVal, click, waitFor, settle }
}
const lastCall = (method, p) => [...calls].reverse().find((c) => c.method === method && c.path === p)
const countCalls = (method, p) => calls.filter((c) => c.method === method && c.path === p).length
const texts = (w, sel) => [...w.document.querySelectorAll(sel)].map((e) => e.textContent)

/* ============================================================
 * 场景 1：首屏不启动；切到 harness 后自动连接/初始化/相机/3D
 * ============================================================ */
async function scenario1() {
  console.log('\n== 场景 1：首屏不启动 + 切换到 harness 的 onShow ==')
  const { dom, w, errors } = makeDom()
  const { $, click, waitFor, settle } = mkHelpers(w)
  await settle(120)
  ok(errors.length === 0, '加载后无 JS 错误', errors)
  ok($('tabs').querySelector('button[data-view="harness"]') !== null, '存在「机械臂 Harness」标签按钮')
  ok($('view-harness') !== null && $('view-harness').classList.contains('view'), '#view-harness 存在且为 .view')
  ok(countCalls('GET', '/api/harness/state') === 0, '首屏不轮询 /api/harness/state')
  ok(w.document.querySelectorAll('#hCamGrid img').length === 0, '首屏不创建相机 img（不启动 MJPEG）')
  ok(w.__armViewers === undefined, '首屏不创建 ArmViewer（不加载 URDF）')
  ok(errors.length === 0, '首屏加载无错误', errors)

  // 切换标签（模拟 app.js 的 active 切换）
  w.document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'))
  const tab = w.document.querySelector('#tabs button[data-view="harness"]')
  tab.classList.add('active')
  w.document.querySelectorAll('.view').forEach((v) => v.classList.remove('active'))
  $('view-harness').classList.add('active')
  tab.click()
  await waitFor(() => $('hConnPill').textContent.includes('已连接'), 3000, '自动连接 follower')
  await waitFor(() => countCalls('GET', '/api/harness/state') >= 2, 2000, '状态轮询')
  ok(countCalls('GET', '/api/harness/state') >= 2, '进入标签后 ~250ms 轮询 /api/harness/state')
  const connBody = lastCall('POST', '/api/connect')
  ok(connBody && connBody.body.role === 'follower' && connBody.body.port === '/dev/soarm101-follower', '自动连接 follower 使用角色/稳定名端口', connBody && connBody.body)
  ok($('hStatusConn').textContent.includes('已连接'), '状态条显示已连接', $('hStatusConn').textContent)
  ok($('hConnPill').className.includes('on'), '连接 pill 高亮')
  ok($('hStatusMotion').textContent === '只读', '未解锁时显示只读', $('hStatusMotion').textContent)
  ok($('hStatusTorque').textContent === '未使能', '未 restore 时显示未使能', $('hStatusTorque').textContent)
  // 初始目标来自实际关节
  const actual = mock.actual
  ok(Math.abs(Number($('hJoint0').value) - actual[0]) < 1e-3 && Math.abs(Number($('hJoint4').value) - actual[4]) < 1e-3, '滑块初值 = 实际关节', [$('hJoint0').value, $('hJoint4').value])
  ok(Math.abs(Number($('hJoint5').value) - actual[5]) < 1e-3, '夹爪滑块初值 = 实际夹爪弧度', $('hJoint5').value)
  const expectPct = Math.round((actual[5] - G_MIN) / (G_MAX - G_MIN) * 100)
  ok(Number($('hGripperPct').value) === expectPct, '夹爪百分比输入由实际夹爪换算', { got: $('hGripperPct').value, expectPct })
  const pose0 = fakeFk(actual)
  ok(Math.abs(Number($('hPoseX').value) - pose0.x) < 0.001, '位姿输入 X 初始化为实际位姿', $('hPoseX').value)
  ok(Math.abs(Number($('hPoseRoll').value) - pose0.roll * 180 / Math.PI) < 0.02, '位姿输入 Roll 初始化为实际位姿（度）', $('hPoseRoll').value)
  ok($('hActualPose').textContent.includes('X 0.') && $('hManualActualPose').textContent === $('hActualPose').textContent, '实际位姿读数显示', $('hActualPose').textContent)
  ok($('hActualJoints').textContent.includes('shoulder_pan'), '实际关节读数显示', $('hActualJoints').textContent)
  // 3D
  await waitFor(() => w.__armViewers && w.__armViewers.length === 1 && $('hUrdfState').textContent === '已加载', 3000, '3D viewer 初始化')
  ok(w.__armViewers && w.__armViewers.length === 1, 'ArmViewer 已初始化一次', w.__armViewers && w.__armViewers.length)
  const viewer = w.__armViewers[0]
  ok(viewer.loadedUrl === '/models/so101/follower.urdf', 'URDF 路径正确', viewer.loadedUrl)
  ok(viewer.poses.length >= 1, '每 ~250ms 用实际关节 setPose', viewer.poses.length)
  const posedBefore = viewer.poses.length
  await settle(320)
  ok(viewer.poses.length > posedBefore, '加载后持续每 ~250ms setPose（与真机同步）', { before: posedBefore, after: viewer.poses.length })
  ok(viewer.poses[viewer.poses.length - 1].opts.animate === true, '周期同步 setPose 使用 animate:true', viewer.poses[viewer.poses.length - 1].opts)
  ok(viewer.poses[viewer.poses.length - 1].angles.shoulder_pan === actual[0] && viewer.poses[viewer.poses.length - 1].angles.gripper === actual[5], 'setPose 传入实际 6 关节')
  ok($('hUrdfState').textContent === '已加载' && $('hUrdfOverlay').hidden === true, '3D 加载状态 UI 正确')
  w.document.querySelector('[data-harness-view="iso"]').click()
  ok(viewer.views[0] === 'iso', '视角按钮切换 3D 视角')
  // 相机
  const imgs = [...w.document.querySelectorAll('#hCamGrid img')]
  ok(imgs.length === 3, '默认 3 个摄像头面板', imgs.length)
  ok(imgs.map((i) => i.getAttribute('src')).join(',') === '/api/harness/camera/d435_rgb,/api/harness/camera/d435_depth,/api/harness/camera/wrist', '三个 MJPEG img src 正确', imgs.map((i) => i.getAttribute('src')))
  ok($('hCameraSummary').textContent === '显示 3/3', '相机计数显示 3/3', $('hCameraSummary').textContent)
  ok(JSON.parse(w.localStorage.getItem('soarm101.harness.cameras')).length === 3, '默认相机选择持久化')
  // 默认禁用所有运动控件
  ok($('hMoveBtn').disabled === true, '只读时「移动到目标」禁用')
  ok($('hDirFwd').disabled === true && $('hWristRight').disabled === true && $('hGripperOpen').disabled === true, '只读时方向/腕/夹爪按钮禁用')
  ok($('hJoint2').disabled === true, '只读时关节滑块禁用')
  ok($('hUnlockBtn').disabled === false, '只读时「解锁运动」可点')
  ok($('hLockBtn').disabled === true, '只读时「锁定」禁用')
  ok($('hTorqueRestoreBtn').disabled === false, '已连接但未使能时「使能保持」可点', $('hTorqueRestoreBtn').disabled)
  ok($('hTorqueReleaseBtn').disabled === false, '已连接时「释放力矩」可点')
  // 未解锁时点击方向按钮：应报错/不入队（按钮 disabled，click 不触发）
  const beforeMove = countCalls('POST', '/api/harness/move')
  $('hDirFwd').click()
  await settle(80)
  const afterMove = countCalls('POST', '/api/harness/move')
  ok(beforeMove === afterMove, '禁用状态下点击不发 move', afterMove - beforeMove)
  // 同步按钮只改本地，不改目标（当前一致）
  $('hSyncBtn').click()
  await settle(30)
  ok($('hMsg').textContent.includes('重置为实际值'), '「同步当前」给出本地同步提示', $('hMsg').textContent)
  ok(errors.length === 0, '场景 1 无 JS 错误', errors)
  dom.window.close()
}

/* ============================================================
 * 场景 2：解锁 → 使能 → 方向移动（含连点排队）→ 位姿 IK → 失败处理
 * ============================================================ */
async function scenario2() {
  console.log('\n== 场景 2：解锁/使能/方向移动/连点排队/位姿 IK/失败 ==')
  const { dom, w, errors } = makeDom()
  const { $, click, setVal, waitFor, settle, fire } = mkHelpers(w)
  w.document.querySelector('#tabs button[data-view="harness"]').click()
  await waitFor(() => $('hConnPill').textContent.includes('已连接'), 3000, '连接')
  // 解锁
  click('hUnlockBtn')
  await waitFor(() => $('hStatusMotion').textContent === '已解锁', 2000, '解锁')
  ok(lastCall('POST', '/api/safety/unlock').body.confirm === 'UNLOCK', '解锁携带 confirm=UNLOCK')
  ok($('hMoveBtn').disabled === true, '解锁后未使能力矩仍禁用运动')
  // 使能保持
  click('hTorqueRestoreBtn')
  await waitFor(() => $('hStatusTorque').textContent === '已使能', 2000, '使能')
  ok(lastCall('POST', '/api/torque/restore').body.role === 'follower', '使能保持 role=follower')
  ok($('hMoveBtn').disabled === false && $('hDirFwd').disabled === false, '解锁+使能后运动按钮启用')
  ok($('hJoint2').disabled === false, '解锁+使能后滑块启用')
  ok($('hGateHint').textContent.includes('可发送运动指令'), '运动条件提示更新', $('hGateHint').textContent)

  // 位姿输入基线 & 方向移动（默认 1cm）
  setVal('hPoseX', '0.3'); setVal('hPoseY', '0'); setVal('hPoseZ', '0.2')
  setVal('hPoseRoll', '0'); setVal('hPosePitch', '0'); setVal('hPoseYaw', '0')
  setVal('hGripperPct', '50')
  const seed0 = mock.actual.slice(0, 5)
  calls.length = 0
  click('hDirFwd')
  await waitFor(() => countCalls('POST', '/api/harness/move') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '前移完成')
  let mv = lastCall('POST', '/api/harness/move').body
  ok(Math.abs(mv.position[0] - 0.31) < 1e-6 && mv.position[1] === 0 && mv.position[2] === 0.2, '前 = +X +1cm', mv.position)
  ok(mv.mode === 'position', '方向按钮 mode=position', mv.mode)
  ok(JSON.stringify(mv.seed.map((v) => +v.toFixed(4))) === JSON.stringify(seed0.map((v) => +v.toFixed(4))), 'seed=本地目标臂关节', mv.seed)
  ok(mv.gripperPercent === 50, 'gripperPercent 取自输入框', mv.gripperPercent)
  ok(Array.isArray(mv.rpy) && mv.rpy.length === 3, 'rpy 以弧度数组发送', mv.rpy)
  ok($('hPoseX').value === '0.3100', '成功后 X 输入更新为返回位姿', $('hPoseX').value)
  ok($('hMsg').textContent.includes('已到达') && $('hMsg').textContent.includes('位置误差'), '成功消息含误差', $('hMsg').textContent)
  ok($('hStatusSync').textContent === '已同步', '目标位姿状态=已同步', $('hStatusSync').textContent)

  // 仅位置模式下姿态被返回 pose 校正：把 Roll 改成 15，返回 pose 的 roll 应是 fakeFk(seed).roll 而不是 15°
  setVal('hPoseRoll', '15')
  ok($('hStatusSync').textContent === '已修改（未执行）', '编辑输入后状态=已修改（未执行）', $('hStatusSync').textContent)
  click('hDirLeft')
  await waitFor(() => countCalls('POST', '/api/harness/move') === 2 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '左移完成')
  mv = lastCall('POST', '/api/harness/move').body
  ok(Math.abs(mv.position[0] - 0.31) < 1e-6 && Math.abs(mv.position[1] - 0.01) < 1e-6, '左 = +Y +1cm（基于当前目标位姿）', mv.position)
  const expectRoll = fakeFk(mock.actual.slice(0, 5)).roll * 180 / Math.PI
  ok(Math.abs(Number($('hPoseRoll').value) - expectRoll) < 0.05, '位置模式成功后 Roll 被返回 pose 校正（避免漂移）', { got: $('hPoseRoll').value, expectRoll })

  // 连点 3 次前移：应串行执行 3 次，X 递增 0.31 → 0.32 → 0.33 → 0.34
  setVal('hPoseX', '0.3'); setVal('hPoseY', '0'); setVal('hPoseZ', '0.2')
  setVal('hPoseRoll', '0'); setVal('hPosePitch', '0'); setVal('hPoseYaw', '0')
  calls.length = 0
  click('hDirFwd'); click('hDirFwd'); click('hDirFwd')
  await waitFor(() => countCalls('POST', '/api/harness/move') === 3 && !$('hStatusQueue').textContent.includes('执行中'), 5000, '连点 3 次完成')
  const xs = calls.filter((c) => c.method === 'POST' && c.path === '/api/harness/move').map((c) => +c.body.position[0].toFixed(4))
  ok(JSON.stringify(xs) === JSON.stringify([0.31, 0.32, 0.33]), '快速连点 3 次按顺序逐步执行，不丢步数', xs)
  ok(Math.abs(Number($('hPoseX').value) - 0.33) < 1e-6, '连点后最终 X=0.33', $('hPoseX').value)
  ok(lastCall('POST', '/api/harness/move').body.position[0] === 0.33, '串行：同一时刻只有一个请求（顺序递增）')

  // 步长 5cm + 后移
  const stepEl = $('hDirStep'); stepEl.value = '0.05'; fire(stepEl, 'change')
  calls.length = 0
  click('hDirBack')
  await waitFor(() => countCalls('POST', '/api/harness/move') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '后移')
  ok(Math.abs(lastCall('POST', '/api/harness/move').body.position[0] - 0.28) < 1e-6, '后 = -X，步长 5cm', lastCall('POST', '/api/harness/move').body.position[0])

  // 各方向轴映射
  setVal('hPoseX', '0.3'); setVal('hPoseY', '0'); setVal('hPoseZ', '0.2'); setVal('hPoseRoll', '0'); setVal('hPosePitch', '0'); setVal('hPoseYaw', '0')
  const dirCases = [['hDirUp', 2, 0.25], ['hDirDown', 2, 0.15], ['hDirLeft', 1, 0.05], ['hDirRight', 1, -0.05]]
  for (const [id, axis, expect] of dirCases) {
    calls.length = 0
    click(id)
    await waitFor(() => countCalls('POST', '/api/harness/move') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, id)
    const pos = lastCall('POST', '/api/harness/move').body.position
    ok(Math.abs(pos[axis] - expect) < 1e-6, `${id} → 轴${axis}=${expect}`, pos)
    // 重置基准，避免累计
    setVal('hPoseX', '0.3'); setVal('hPoseY', '0'); setVal('hPoseZ', '0.2')
  }

  // 「移动到目标」pose 模式
  const modeEl = $('hIkMode'); modeEl.value = 'pose'; fire(modeEl, 'change')
  setVal('hPoseX', '0.4'); setVal('hPoseY', '-0.05'); setVal('hPoseZ', '0.25')
  setVal('hPoseRoll', '10'); setVal('hPosePitch', '-5'); setVal('hPoseYaw', '20')
  setVal('hGripperPct', '70')
  calls.length = 0
  click('hMoveBtn')
  await waitFor(() => countCalls('POST', '/api/harness/move') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '移动到目标 pose')
  mv = lastCall('POST', '/api/harness/move').body
  ok(mv.mode === 'pose', 'IK 模式默认/选择 pose', mv.mode)
  ok(Math.abs(mv.rpy[0] - 10 * Math.PI / 180) < 1e-9 && Math.abs(mv.rpy[1] + 5 * Math.PI / 180) < 1e-9 && Math.abs(mv.rpy[2] - 20 * Math.PI / 180) < 1e-9, '度→弧度转换正确', mv.rpy)
  ok(mv.gripperPercent === 70, 'move 携带 gripperPercent=70', mv.gripperPercent)
  ok(Math.abs(Number($('hPoseX').value) - 0.4) < 1e-6 && Math.abs(Number($('hPoseRoll').value) - 10) < 0.01 && Math.abs(Number($('hPoseYaw').value) - 20) < 0.01, '成功后目标位姿 = 返回 pose', [$('hPoseX').value, $('hPoseRoll').value, $('hPoseYaw').value])
  ok(Math.abs(Number($('hJoint5').value) - (G_MIN + 0.7 * (G_MAX - G_MIN))) < 1e-3, '成功后夹爪滑块 = targetJoints[5]', $('hJoint5').value)

  // position 模式
  modeEl.value = 'position'; fire(modeEl, 'change')
  setVal('hPoseRoll', '30')
  calls.length = 0
  click('hMoveBtn')
  await waitFor(() => countCalls('POST', '/api/harness/move') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '移动到目标 position')
  mv = lastCall('POST', '/api/harness/move').body
  ok(mv.mode === 'position', '仅位置模式 mode=position', mv.mode)
  const expectRoll2 = fakeFk(mock.actual.slice(0, 5)).roll * 180 / Math.PI
  ok(Math.abs(Number($('hPoseRoll').value) - expectRoll2) < 0.05, '仅位置模式后目标 Roll 被返回 pose 校正（非输入 30°）', { got: $('hPoseRoll').value, expectRoll2 })

  // IK 失败（ok:false HTTP 200）
  setVal('hPoseX', '6'); setVal('hPoseY', '0'); setVal('hPoseZ', '0.2')
  const beforeX = $('hMsg').textContent
  calls.length = 0
  click('hMoveBtn')
  await waitFor(() => $('hMsg').textContent.includes('IK 无解'), 3000, 'IK 失败提示')
  ok($('hMsg').textContent.includes('IK 无解') && $('hMsg').textContent.includes('位置误差'), 'IK 无解错误显示（含残差）', $('hMsg').textContent)
  ok($('hMsg').className.includes('err'), '错误消息样式为 err')
  ok($('hPoseX').value === '6', 'IK 失败不修改目标输入')
  ok($('hStatusQueue').textContent === '空闲', '失败后队列/按钮状态恢复', $('hStatusQueue').textContent)
  ok($('hMoveBtn').disabled === false, '失败后按钮恢复可用')

  // 安全拒绝（HTTP 4xx）
  mock.rejectMove = true
  setVal('hPoseX', '0.4'); setVal('hPoseY', '0'); setVal('hPoseZ', '0.2')
  calls.length = 0
  click('hDirFwd')
  await waitFor(() => $('hMsg').textContent.includes('模拟拒绝 move'), 3000, '4xx 错误提示')
  ok($('hMsg').textContent.includes('安全拒绝') && $('hMsg').className.includes('err'), 'HTTP 4xx 错误显示', $('hMsg').textContent)
  ok($('hPoseX').value === '0.4', '4xx 失败不修改目标')
  ok($('hMoveBtn').disabled === false, '请求失败后按钮恢复可用')
  mock.rejectMove = false

  // 非法输入不发送
  calls.length = 0
  setVal('hPoseX', '')
  click('hDirFwd')
  await settle(60)
  ok(countCalls('POST', '/api/harness/move') === 0, '非法位姿输入不发送 move')
  ok($('hMsg').textContent.includes('位姿输入无效'), '非法输入错误提示', $('hMsg').textContent)
  ok($('hTargetPose').textContent.includes('输入无效'), '目标位姿读数显示输入无效', $('hTargetPose').textContent)

  ok(errors.length === 0, '场景 2 无 JS 错误', errors)
  dom.window.close()
}

/* ============================================================
 * 场景 3：M5 腕旋转、夹爪、滑块、同步、命令失败回滚
 * ============================================================ */
async function scenario3() {
  console.log('\n== 场景 3：M5 腕旋转/夹爪/关节滑块/同步/失败回滚 ==')
  const { dom, w, errors } = makeDom()
  const { $, click, setVal, waitFor, settle, fire } = mkHelpers(w)
  w.document.querySelector('#tabs button[data-view="harness"]').click()
  await waitFor(() => $('hConnPill').textContent.includes('已连接'), 3000, '连接')
  click('hUnlockBtn'); await waitFor(() => $('hStatusMotion').textContent === '已解锁', 2000, '解锁')
  click('hTorqueRestoreBtn'); await waitFor(() => $('hStatusTorque').textContent === '已使能', 2000, '使能')

  // 腕部右转 +10°
  calls.length = 0
  const wrist0 = mock.actual[4]
  click('hWristRight')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '右转命令')
  let cmd = lastCall('POST', '/api/harness/command').body.joints
  ok(cmd.length === 6 && Math.abs(cmd[4] - (wrist0 + 10 * Math.PI / 180)) < 1e-6, '右转 = wrist_roll +10°', cmd[4])
  ok(cmd.slice(0, 4).every((v, i) => Math.abs(v - mock.actual[i]) < 0.02), '其余臂关节保持目标值')
  ok($('hJoint4').value === String(Number((wrist0 + 10 * Math.PI / 180).toFixed(4))), '成功后腕部滑块显示新目标', $('hJoint4').value)
  ok($('hStatusSync').textContent === '等待实际到位…' || $('hStatusSync').textContent === '已同步', '命令成功后等待/完成目标位姿同步', $('hStatusSync').textContent)
  await waitFor(() => $('hStatusSync').textContent === '已同步', 3000, '实际到位后位姿同步')
  const expectWristPose = fakeFk(mock.actual.slice(0, 5))
  ok(Math.abs(Number($('hPosePitch').value) - expectWristPose.pitch * 180 / Math.PI) < 0.05, '命令成功后按 FK(state.pose) 更新目标位姿', { pitch: $('hPosePitch').value, expect: expectWristPose.pitch * 180 / Math.PI })

  // 腕部左转两次（快速连点）→ -(20°)
  calls.length = 0
  const wrist1 = mock.actual[4]
  click('hWristLeft'); click('hWristLeft')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 2 && !$('hStatusQueue').textContent.includes('执行中'), 5000, '左转两次')
  const cmds = calls.filter((c) => c.path === '/api/harness/command').map((c) => c.body.joints[4])
  ok(Math.abs(cmds[0] - (wrist1 - 10 * Math.PI / 180)) < 1e-6 && Math.abs(cmds[1] - (wrist1 - 20 * Math.PI / 180)) < 1e-6, '连点两次左转逐条累加', cmds)

  // 腕部限位：从 -2.70 左转 → 截断到下限 -2.74385；再左转 → 已在限位，不发送
  mock.actual[4] = -2.70; mock.pending = null
  await settle(400) // 等轮询刷新实际
  click('hSyncBtn')
  await settle(40)
  ok(Math.abs(Number($('hJoint4').value) - (-2.70)) < 1e-3, '同步当前把滑块重置为实际关节', $('hJoint4').value)
  calls.length = 0
  click('hWristLeft')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '限位截断命令')
  const cmdLimit = lastCall('POST', '/api/harness/command').body.joints
  ok(Math.abs(cmdLimit[4] - (-2.74385)) < 1e-3, '腕部旋转超限时截断在限位 -2.74385', cmdLimit[4])
  await waitFor(() => $('hStatusSync').textContent === '已同步', 3000, '截断后到位')
  ok(Math.abs(Number($('hJoint4').value) - (-2.74385)) < 1e-3, '滑块显示截断后的目标', $('hJoint4').value)
  calls.length = 0
  click('hWristLeft')
  await waitFor(() => $('hMsg').textContent.includes('已在限位'), 2000, '已在限位提示')
  ok(countCalls('POST', '/api/harness/command') === 0, '已在限位时不发送命令', countCalls('POST', '/api/harness/command'))
  ok($('hMsg').textContent.includes('已在限位'), '到达限位时给出提示', $('hMsg').textContent)

  // 夹爪：张开 100%
  click('hSyncBtn'); await settle(30)
  calls.length = 0
  click('hGripperOpen')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '张开')
  cmd = lastCall('POST', '/api/harness/command').body.joints
  ok(Math.abs(cmd[5] - G_MAX) < 1e-6, '张开 100% → gripper=upper(1.74533)', cmd[5])
  ok($('hGripperPct').value === '100' && $('hJoint5').value === String(Number(G_MAX.toFixed(4))), '张开后夹爪输入/滑块为 100% / 上限', [$('hGripperPct').value, $('hJoint5').value])
  await waitFor(() => $('hStatusSync').textContent === '已同步', 3000, '张开后同步')
  // 夹爪：闭合 0%
  calls.length = 0
  click('hGripperClose')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '闭合')
  cmd = lastCall('POST', '/api/harness/command').body.joints
  ok(Math.abs(cmd[5] - G_MIN) < 1e-6, '闭合 0% → gripper=lower(-0.174533)', cmd[5])
  ok($('hGripperPct').value === '0', '闭合后夹爪输入为 0%', $('hGripperPct').value)
  await waitFor(() => $('hStatusSync').textContent === '已同步', 3000, '闭合后同步')
  // 数值输入 30% + 按输入开合
  calls.length = 0
  setVal('hGripperPct', '30')
  click('hGripperApply')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '按输入开合')
  cmd = lastCall('POST', '/api/harness/command').body.joints
  ok(Math.abs(cmd[5] - (G_MIN + 0.3 * (G_MAX - G_MIN))) < 1e-6, '按输入 30% 换算夹爪弧度', cmd[5])
  await waitFor(() => $('hStatusSync').textContent === '已同步', 3000, '30% 同步')
  // 输入越界自动截断
  const gp = $('hGripperPct'); gp.value = '150'; fire(gp, 'change')
  ok(gp.value === '100', '夹爪输入 >100 自动截断为 100', gp.value)
  setVal('hGripperPct', '40')
  ok(Math.abs(Number($('hJoint5').value) - (G_MIN + 0.4 * (G_MAX - G_MIN))) < 1e-3, '夹爪百分比输入同步本地目标/夹爪滑块', $('hJoint5').value)

  // 关节滑块：拖动只改本地，change 才发送全部 6 关节
  calls.length = 0
  const sl2 = $('hJoint2')
  sl2.value = '0.5'; fire(sl2, 'input')
  await settle(80)
  ok(countCalls('POST', '/api/harness/command') === 0, '拖动滑块（input）不发送请求')
  ok($('hJointVal2').textContent === '0.500', '拖动时显示目标值（rad）', $('hJointVal2').textContent)
  await settle(300) // 轮询若干次，确认不会被实际状态覆盖
  ok(sl2.value === '0.5', '轮询不会用实际状态覆盖滑块目标值', sl2.value)
  fire(sl2, 'change')
  await waitFor(() => countCalls('POST', '/api/harness/command') === 1 && !$('hStatusQueue').textContent.includes('执行中'), 3000, '滑块发送')
  cmd = lastCall('POST', '/api/harness/command').body.joints
  ok(cmd.length === 6 && Math.abs(cmd[2] - 0.5) < 1e-6, '松开滑块发送全部 6 关节目标（含修改的 elbow_flex）', cmd)
  ok(Math.abs(cmd[4] - mock.actual[4]) < 0.1 && Number($('hGripperPct').value) === 40, '滑块指令携带当前目标腕/夹爪', { wrist: cmd[4], pct: $('hGripperPct').value })
  await waitFor(() => $('hStatusSync').textContent === '已同步', 3000, '滑块后同步')
  ok($('hJoint2').value === '0.5', '发送成功后滑块保持目标值', $('hJoint2').value)
  const zPose = fakeFk(mock.actual.slice(0, 5)).z
  ok(Math.abs(Number($('hPoseZ').value) - zPose) < 0.001, '滑块命令成功后按实际 FK 更新目标位姿', { got: $('hPoseZ').value, zPose })

  // 命令失败：滑块回滚 + 错误显示
  mock.rejectCommand = true
  calls.length = 0
  sl2.value = '-0.8'; fire(sl2, 'input'); fire(sl2, 'change')
  await waitFor(() => $('hMsg').textContent.includes('模拟拒绝 command'), 3000, '命令失败')
  ok($('hMsg').className.includes('err'), '命令失败样式 err')
  ok(sl2.value === String(Number($('hJoint2').value)) && Math.abs(Number(sl2.value) - 0.5) < 1e-3, '命令失败后滑块回滚为已确认目标', sl2.value)
  ok($('hJointVal2').textContent === '0.500', '回滚后数值显示恢复', $('hJointVal2').textContent)
  ok($('hStatusQueue').textContent === '空闲' && $('hMoveBtn').disabled === false, '失败后队列/按钮恢复')
  mock.rejectCommand = false

  // 夹爪失败时输入框恢复
  setVal('hGripperPct', '40')
  mock.rejectCommand = true
  calls.length = 0
  click('hGripperOpen')
  await waitFor(() => $('hMsg').textContent.includes('模拟拒绝 command'), 3000, '夹爪失败')
  ok($('hGripperPct').value === '40', '夹爪命令失败时输入保持原值', $('hGripperPct').value)
  mock.rejectCommand = false

  // 滑块与「同步当前」：把目标重置为实际
  mock.actual = [0.1, 0.2, -0.3, 0.4, 0.5, 1.0]; mock.pending = null
  await settle(400)
  click('hSlidersSync')
  await settle(50)
  ok($('hJoint0').value === '0.1' && $('hJoint3').value === '0.4' && $('hJoint5').value === '1', '滑块「同步当前」重置为实际关节', [$('hJoint0').value, $('hJoint3').value, $('hJoint5').value])
  const pctSync = Math.round((1.0 - G_MIN) / (G_MAX - G_MIN) * 100)
  ok(Number($('hGripperPct').value) === pctSync, '同步后夹爪百分比随实际夹爪更新', [$('hGripperPct').value, pctSync])
  // 滑块存在时同步当前按钮可用（即使只读）
  click('hLockBtn'); await waitFor(() => $('hStatusMotion').textContent === '只读', 2000, '锁定')
  ok($('hSyncBtn').disabled === false, '只读时「同步当前」仍可用（仅本地操作）')
  ok($('hMoveBtn').disabled === true && $('hJoint0').disabled === true, '锁定后运动按钮/滑块禁用')

  // 力矩重新使能时自动把目标刷新为实际（模拟手移动过机械臂）
  click('hTorqueReleaseBtn')
  await waitFor(() => $('hStatusTorque').textContent === '未使能', 2000, '释放力矩')
  mock.actual = [0.7, -0.4, 0.3, -0.2, 0.1, 0.5]; mock.pending = null
  await settle(400) // 等轮询读到被手移动后的实际
  ok($('hStatusSync').textContent === '已同步', '手移动后目标未变（仍显示已同步）', $('hStatusSync').textContent)
  click('hTorqueRestoreBtn')
  await waitFor(() => $('hStatusTorque').textContent === '已使能', 2000, '重新使能')
  ok(Math.abs(Number($('hJoint0').value) - 0.7) < 1e-3 && Math.abs(Number($('hJoint2').value) - 0.3) < 1e-3, '重新使能力矩后目标自动刷新为实际关节', [$('hJoint0').value, $('hJoint2').value])
  ok(Math.abs(Number($('hPoseX').value) - (0.38 + 0.05 * 0.7)) < 0.002, '重新使能后目标位姿刷新为实际位姿', $('hPoseX').value)
  // 用户有未执行的位姿修改时，使能不应覆盖
  click('hTorqueReleaseBtn')
  await waitFor(() => $('hStatusTorque').textContent === '未使能', 2000, '再次释放')
  setVal('hPoseX', '0.4321')
  click('hTorqueRestoreBtn')
  await waitFor(() => $('hStatusTorque').textContent === '已使能', 2000, '再次使能')
  ok($('hPoseX').value === '0.4321', '有未执行的位姿修改时，使能保持不覆盖用户输入', $('hPoseX').value)

  ok(errors.length === 0, '场景 3 无 JS 错误', errors)
  dom.window.close()
}

/* ============================================================
 * 场景 4：摄像头关闭/添加/持久化/onHide/onShow/占位
 * ============================================================ */
async function scenario4() {
  console.log('\n== 场景 4：摄像头面板关闭/添加/持久化/onHide/onShow/错误占位 ==')
  const { dom, w, errors } = makeDom()
  const { $, click, waitFor, settle, fire } = mkHelpers(w)
  const tab = w.document.querySelector('#tabs button[data-view="harness"]')
  const otherTab = w.document.querySelector('#tabs button[data-view="logs"]')
  tab.click()
  await waitFor(() => $('hConnPill').textContent.includes('已连接'), 3000, '连接')
  // 初始无 active class（未加载 app.js），主动同步一次 class 以测试 onHide 的标签判定
  $('view-harness').classList.add('active')

  // img 加载/错误事件
  const wristImg = w.document.querySelector('.harness-cam-panel[data-kind="wrist"] img')
  wristImg.dispatchEvent(new w.Event('load'))
  ok(w.document.querySelector('.harness-cam-panel[data-kind="wrist"]').classList.contains('live'), 'img load → 面板 live')
  const rgbImg = w.document.querySelector('.harness-cam-panel[data-kind="d435_rgb"] img')
  rgbImg.dispatchEvent(new w.Event('error'))
  ok(w.document.querySelector('.harness-cam-panel[data-kind="d435_rgb"]').classList.contains('error'), 'img error → 面板 error')
  ok(w.document.querySelector('.harness-cam-panel[data-kind="d435_rgb"] .harness-cam-placeholder-text').textContent.includes('等待 RealSense'), '错误占位提示（D435）', w.document.querySelector('.harness-cam-panel[data-kind="d435_rgb"] .harness-cam-placeholder-text').textContent)
  // 关闭深度面板
  const depthPanel = w.document.querySelector('.harness-cam-panel[data-kind="d435_depth"]')
  const depthImg = depthPanel.querySelector('img')
  depthPanel.querySelector('.harness-cam-close').click()
  ok(w.document.querySelector('.harness-cam-panel[data-kind="d435_depth"]') === null, '点击 × 移除深度面板')
  ok(depthImg.getAttribute('src') === null && depthImg.src === '', '关闭面板清空 img.src（断开 MJPEG）', depthImg.getAttribute('src'))
  ok(JSON.stringify(JSON.parse(w.localStorage.getItem('soarm101.harness.cameras'))) === JSON.stringify(['d435_rgb', 'wrist']), '关闭后 localStorage 持久化', w.localStorage.getItem('soarm101.harness.cameras'))
  ok($('hCameraSummary').textContent === '显示 2/3', '计数更新 2/3', $('hCameraSummary').textContent)
  const options = [...$('hCamAdd').options].map((o) => o.value)
  ok(options.includes('d435_depth') && !options.includes('wrist'), '添加下拉只列已关闭的源', options)
  // 添加回来（应按固定顺序插回 d435_rgb 与 wrist 之间）
  $('hCamAdd').value = 'd435_depth'; fire($('hCamAdd'), 'change')
  ok($('hCamAddBtn').disabled === false, '选择后可点添加')
  click('hCamAddBtn')
  const order = [...w.document.querySelectorAll('.harness-cam-panel')].map((p) => p.dataset.kind)
  ok(JSON.stringify(order) === JSON.stringify(['d435_rgb', 'd435_depth', 'wrist']), '添加后面板顺序保持 d435_rgb/d435_depth/wrist', order)
  const newDepthImg = w.document.querySelector('.harness-cam-panel[data-kind="d435_depth"] img')
  ok(newDepthImg.getAttribute('src') === '/api/harness/camera/d435_depth', '添加后新面板启动 MJPEG 流')
  ok(w.document.querySelectorAll('.harness-cam-panel[data-kind="wrist"]').length === 1, '每个源至多一个面板（不重复）')
  ok($('hCameraSummary').textContent === '显示 3/3', '计数恢复 3/3')
  // 全部关闭
  for (const btn of [...w.document.querySelectorAll('.harness-cam-close')]) btn.click()
  ok(w.document.querySelectorAll('.harness-cam-panel').length === 0, '可关闭全部面板')
  ok($('hCameraSummary').textContent === '未显示画面', '全部关闭后显示未显示画面', $('hCameraSummary').textContent)
  ok(JSON.stringify(JSON.parse(w.localStorage.getItem('soarm101.harness.cameras'))) === '[]', '全部关闭持久化为 []')
  ok($('hCamHint').textContent.includes('未显示任何画面'), '空画面时给出可见提示', $('hCamHint').textContent)
  ok($('hCamAddBtn').disabled === true, '无可添加时按钮禁用')
  // 重新加载全部（无面板）
  click('hCamReloadBtn'); await settle(30)
  // 加回三个并「重新加载全部」
  for (const kind of ['d435_rgb', 'd435_depth', 'wrist']) {
    $('hCamAdd').value = kind; fire($('hCamAdd'), 'change'); click('hCamAddBtn')
  }
  ok(w.document.querySelectorAll('.harness-cam-panel').length === 3, '重新加回 3 个面板')
  const oldImgs = [...w.document.querySelectorAll('#hCamGrid img')]
  click('hCamReloadBtn'); await settle(30)
  const newImgs = [...w.document.querySelectorAll('#hCamGrid img')]
  ok(newImgs.length === 3 && newImgs.every((im) => im.getAttribute('src') && im.getAttribute('src').startsWith('/api/harness/camera/')), '重新加载全部后 3 路流重新启动')
  ok(newImgs[0] !== oldImgs[0], '重新加载重建面板')

  // 切走：停止轮询 + 清空所有 img.src
  await waitFor(() => countCalls('GET', '/api/harness/state') >= 3, 2000, '轮询中')
  otherTab.click()
  await settle(60)
  const callsAtHide = countCalls('GET', '/api/harness/state')
  const srcsAfterHide = [...w.document.querySelectorAll('#hCamGrid img')].map((im) => im.getAttribute('src'))
  ok(srcsAfterHide.length === 3 && srcsAfterHide.every((s) => s === null), '切走后清空所有相机 img.src', srcsAfterHide)
  ok($('hCameraSummary').textContent === '已关闭', '切走后相机 pill 显示已关闭', $('hCameraSummary').textContent)
  await settle(700)
  ok(countCalls('GET', '/api/harness/state') <= callsAtHide + 1, '切走后停止轮询（最多 1 次在途请求）', { atHide: callsAtHide, now: countCalls('GET', '/api/harness/state') })
  // 切回：恢复轮询与相机
  const beforeShow = countCalls('GET', '/api/harness/state')
  tab.click()
  await waitFor(() => countCalls('GET', '/api/harness/state') >= beforeShow + 2, 2000, '重新轮询')
  const srcsAfterShow = [...w.document.querySelectorAll('#hCamGrid img')].map((im) => im.getAttribute('src'))
  ok(JSON.stringify(srcsAfterShow) === JSON.stringify(['/api/harness/camera/d435_rgb', '/api/harness/camera/d435_depth', '/api/harness/camera/wrist']), '切回后相机流重新启动', srcsAfterShow)
  ok(w.__armViewers.length === 1, '切回后复用同一个 ArmViewer（不重复创建）')
  ok(w.__armViewers[0].resizeCalls >= 2, '切回时调用 _resize()', w.__armViewers[0].resizeCalls)

  // 持久化：新页面加载时读取 localStorage（关闭 wrist 后模拟刷新）
  const wristPanel = w.document.querySelector('.harness-cam-panel[data-kind="wrist"]')
  wristPanel.querySelector('.harness-cam-close').click()
  const stored = w.localStorage.getItem('soarm101.harness.cameras')
  ok(JSON.stringify(JSON.parse(stored)) === JSON.stringify(['d435_rgb', 'd435_depth']), '关闭 wrist 后持久化', stored)
  ok(errors.length === 0, '场景 4 无 JS 错误', errors)
  dom.window.close()
}


/* ============================================================
 * 场景 5：缺少部分 DOM 元素时不应崩溃（存在性检查）
 * ============================================================ */
async function scenario5() {
  console.log('\n== 场景 5：缺少部分 harness 元素时不报错（存在性检查） ==')
  const strip = ['hChatInput', 'hUrdfCanvas', 'hCamGrid', 'hGripperPct', 'hJoint2', 'hStatusConn', 'hEstopBtn', 'hPoseX', 'hDirFwd']
  const originalHtml = html
  let stripped = html
  for (const id of strip) stripped = stripped.replace(new RegExp(`\\s+id="${id}"`, 'g'), '')
  html = stripped
  let r
  try { r = makeDom() } finally { html = originalHtml }
  const { dom, w, errors } = r
  if (!w.document.getElementById('view-harness')) throw new Error('strip broke #view-harness')
  ok(w.document.getElementById('hChatInput') === null && w.document.getElementById('hUrdfCanvas') === null, '测试前提：目标元素已移除')
  w.document.querySelector('#tabs button[data-view="harness"]').click()
  await sleep(500)
  ok(w.document.getElementById('hConnPill').textContent.includes('已连接'), '缺元素时仍能加载状态并连接', w.document.getElementById('hConnPill').textContent)
  ok(w.document.getElementById('hUrdfState').textContent === '加载失败', '缺 canvas 时 3D 显示加载失败而非崩溃', w.document.getElementById('hUrdfState').textContent)
  ok(errors.length === 0, '缺元素时无未捕获 JS 错误', errors)
  // 点击可用的动作按钮也不应崩溃
  w.document.getElementById('hUnlockBtn').click()
  await sleep(80)
  w.document.getElementById('hTorqueRestoreBtn').click()
  await sleep(80)
  w.document.getElementById('hSyncBtn').click()
  await sleep(80)
  w.document.querySelector('#tabs button[data-view="logs"]').click()
  await sleep(80)
  ok(errors.length === 0, '缺元素时操作/切走仍无未捕获错误', errors)
  dom.window.close()
}

/* ============================================================
 * 场景 6：状态接口不可用（后端未就绪）→ 不白屏 → 恢复后可重试连接
 * ============================================================ */
async function scenario6() {
  console.log('\n== 场景 6：/api/harness/state 不可用时不白屏，恢复后可重试 ==')
  const { dom, w, errors } = makeDom()
  const { $, click, waitFor, settle } = mkHelpers(w)
  mock.offline = true
  w.document.querySelector('#tabs button[data-view="harness"]').click()
  await waitFor(() => $('hConnPill').textContent === '后端未就绪', 3000, '后端未就绪提示')
  await settle(120)
  ok($('hConnPill').textContent === '后端未就绪' && $('hConnPill').className.includes('err'), '连接 pill 显示后端未就绪', $('hConnPill').textContent)
  ok($('hConnHint').textContent.includes('无法读取 harness 状态') && $('hConnHint').className.includes('harness-hint-err'), '连接提示显示状态接口错误', $('hConnHint').textContent)
  ok($('hGateHint').textContent.includes('状态刷新失败'), '运动条件提示显示状态刷新失败', $('hGateHint').textContent)
  ok($('hMoveBtn').disabled === true && $('hDirFwd').disabled === true && $('hJoint0').disabled === true, '后端不可用时运动按钮/滑块禁用')
  ok(w.document.querySelectorAll('#hCamGrid img').length === 3, '相机面板仍渲染占位（不白屏）')
  ok($('hUrdfState').textContent === '已加载' || $('hUrdfState').textContent === '加载中…', '3D 区域仍可用', $('hUrdfState').textContent)
  ok($('hActualPose').textContent === '—' && $('hActualJoints').textContent === '—', '无状态时读数为 —')
  await sleep(1700) // 等待 1.5s 重试
  ok(countCalls('GET', '/api/harness/state') >= 2 && countCalls('GET', '/api/harness/state') <= 4, '后端不可用时按较低频率重试状态接口（不狂刷）', { state: countCalls('GET', '/api/harness/state') })
  ok(countCalls('GET', '/api/ports') === 1, '自动连接仅尝试一次，不反复刷 /api/ports（失败后由重试按钮触发）', countCalls('GET', '/api/ports'))
  ok(errors.length === 0, '后端不可用过程中无未捕获 JS 错误', errors)

  // 后端恢复 → 点重试连接 → 恢复可用
  mock.offline = false
  const retryBtn = $('hRetryBtn')
  ok(!retryBtn.hidden, '连接失败后显示「重试连接」按钮', retryBtn.hidden)
  retryBtn.click()
  await waitFor(() => $('hConnPill').textContent.includes('已连接'), 3000, '恢复后重试连接')
  await waitFor(() => $('hMoveBtn').title.includes('解锁') || $('hMoveBtn').title.includes('只读'), 2000, '门控恢复')
  ok($('hConnPill').textContent.includes('已连接'), '重试后连接成功', $('hConnPill').textContent)
  ok($('hStatusMotion').textContent === '只读', '恢复后状态刷新为只读', $('hStatusMotion').textContent)
  ok($('hPoseX').value !== '0.3', '恢复后目标位姿由实际位姿初始化', $('hPoseX').value)
  ok($('hRetryBtn').hidden === true, '连接成功后重试按钮隐藏')
  ok(errors.length === 0, '恢复后无 JS 错误', errors)
  dom.window.close()
}

/* ---------- 主流程 ---------- */
;(async () => {
  await scenario1()
  await scenario2()
  await scenario3()
  await scenario4()
  await scenario5()
  await scenario6()
  console.log('\n========================================')
  console.log(`PASS: ${passed}  FAIL: ${failures.length}`)
  if (failures.length) { console.log('FAILURES:'); failures.forEach((f) => console.log(' - ' + f)); process.exit(1) }
  process.exit(0)
})().catch((e) => { console.error('\nTEST CRASH:', e); process.exit(2) })
