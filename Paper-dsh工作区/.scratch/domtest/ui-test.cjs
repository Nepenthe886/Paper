// 用 jsdom 验证页面脚本加载 + 按钮事件是否真正绑定
const fs = require('fs')
const { JSDOM, VirtualConsole } = require('jsdom')
const APP = '/home/nepenthe/zmf/Paper/paper_ws/src/robonine-local-ui'
let html = fs.readFileSync(APP + '/web/index.html', 'utf8').replace(/<script[^>]*src="\/app\.js"[^>]*><\/script>/g, '')
let js = fs.readFileSync(APP + '/web/app.js', 'utf8')
js = js.replace(/^import .*$/m, `const ArmViewer = class { constructor() {} async load() {} setPose() {} setView() {} _resize() {} }`)

const errors = []
const vc = new VirtualConsole()
vc.on('jsdomError', e => errors.push('jsdomError: ' + e.message))
vc.on('error', (...a) => errors.push('console.error: ' + a.join(' ')))

const state0 = {
  build: '2026-12-15-g', mock: false, motionAllowed: false, readonly: true, unlocked: false,
  roles: {
    leader: { connected: true, port: '/dev/soarm101-leader', firmware: null, motors: [1,2,3,4,5,6].map(i => ({ id: i, presentPosition: 2048 })), avgVoltage: 5.4 },
    follower: { connected: true, port: '/dev/soarm101-follower', firmware: { major: 3, minor: 10 }, motors: [1,2,3,4,5,6].map(i => ({ id: i, presentPosition: 2048 })), avgVoltage: 12.2 },
  },
  teleop: { active: false, mode: null, jobId: null, startedAt: null },
  lanUrls: ['http://10.0.0.1:8231'],
}
let state = JSON.parse(JSON.stringify(state0))
const calls = []
const routes = {
  '/api/info': () => ({ build: '2026-12-15-g', mock: false, motionAllowed: state.motionAllowed }),
  '/api/state': () => state,
  '/api/ports': () => ({ ports: [{ path: '/dev/soarm101-leader', label: 'leader', stable: true, roleHint: 'leader' }, { path: '/dev/soarm101-follower', label: 'follower', stable: true, roleHint: 'follower' }], mock: false }),
  '/api/camera/info': () => ({ device: null, cameras: [], frames: [] }),
  '/api/camera/calibration': () => ({ calibration: null, frames: [] }),
  '/api/endpoint/state': () => ({ active: false, done: false }),
  '/api/calibration/plan': () => ({ joints: [], gestures: [], anglesByRole: { follower: {}, leader: {} }, minGestures: 1, models: {}, motionAllowed: state.motionAllowed, mock: false }),
  '/api/logs': () => ({ lines: [] }),
  '/api/safety/unlock': () => { state = { ...state, motionAllowed: true, readonly: false }; return { ok: true } },
  '/api/safety/lock': () => { state = { ...state, motionAllowed: false, readonly: true }; return { ok: true } },
  '/api/teleop/legacy/start': () => ({ ok: true, mode: 'legacy' }),
  '/api/teleop/start': () => ({ ok: true, mode: 'official' }),
  '/api/teleop/stop': () => ({ ok: true }),
  '/api/endpoint/start': () => ({ active: true, done: false, rows: [], allEnough: false, samples: 0, order: [6,5,4,3,2,1] }),
  '/api/torque/release': () => ({ ok: true, both: { leader: { stillOn: [] }, follower: { stillOn: [] } } }),
  '/api/torque/restore': () => ({ ok: true, both: { leader: { stillOn: [] }, follower: { stillOn: [] } } }),
  '/api/estop': () => ({ ok: true, torqueOff: {}, errors: [] }),
  '/api/firmware/refresh': () => ({ ok: true, firmware: { major: 3, minor: 10 } }),
}
const dom = new JSDOM(html, { url: 'http://127.0.0.1:8231/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole: vc })
const w = dom.window
w.alert = (m) => { calls.push('ALERT: ' + m) }
w.confirm = () => true
w.EventSource = class {
  constructor(u) { this.url = u; this.l = {}; w.__es = this }
  addEventListener(t, f) { (this.l[t] ??= []).push(f) }
  close() {}
  emit(t, data) { for (const f of this.l[t] || []) f({ data: JSON.stringify(data) }) }
}
w.fetch = async (url, opts = {}) => {
  const path = String(url).split('?')[0]
  calls.push((opts.method || 'GET') + ' ' + path)
  const fn = routes[path]
  const data = fn ? fn() : { ok: true }
  return { ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data) }
}
w.addEventListener('error', e => errors.push('window.error: ' + (e.message || e.error)))
w.addEventListener('unhandledrejection', e => errors.push('unhandledrejection: ' + (e.reason?.message || e.reason)))
try { w.eval(js) } catch (e) { errors.push('eval error: ' + e.message) }

const sleep = ms => new Promise(r => setTimeout(r, ms))
const click = id => { const el = w.document.getElementById(id); if (!el) throw new Error('missing #' + id); el.click() }
;(async () => {
  await sleep(250)
  if (w.__es) w.__es.emit('hello', state0)
  await sleep(200)
  console.log('--- 加载后错误:', errors.length ? errors : '无')
  console.log('--- 加载后 API 调用:', [...new Set(calls.filter(c => !c.startsWith('ALERT')))])

  // 1) 右上角解锁按钮 → 应弹出输入确认框
  calls.length = 0
  click('motionToggle')
  await sleep(80)
  const modal = w.document.getElementById('uiModal')
  console.log('--- 点击「解锁运动」后弹窗 hidden=', modal.hidden, '标题=', w.document.getElementById('uiModalTitle').textContent)
  w.document.getElementById('uiModalInput').value = 'UNLOCK'
  click('uiModalOk')
  await sleep(250)
  console.log('--- 解锁流程调用:', calls)
  console.log('--- 解锁后状态栏:', w.document.getElementById('sbLock')?.textContent, '| 轨迹:', w.document.getElementById('motionBadge')?.textContent)

  // 2) 开始 Legacy 遥操作按钮
  calls.length = 0
  click('teleopLegacyStart')
  await sleep(150)
  console.log('--- 点击「开始 Legacy 遥操作」调用:', calls)

  // 3) 端点标定开始按钮
  calls.length = 0
  click('epStart')
  await sleep(150)
  console.log('--- 点击「开始端点标定」调用:', calls)

  // 4) 相机页切换不报错
  errors.length = 0
  const camTab = [...w.document.querySelectorAll('#tabs button')].find(b => b.dataset.view === 'camera')
  camTab.click()
  await sleep(200)
  console.log('--- 相机页点击后错误:', errors.length ? errors : '无')

  console.log('--- 最终错误:', errors.length ? errors : '无')
  process.exit(0)
})().catch(e => { console.error('TEST ERROR:', e); process.exit(1) })
