/* SO-ARM101 机械臂 Harness —— 前端（原生 ESM，无外部依赖）
 * 四大区域：
 *   A. 摄像头（MJPEG，可关闭/添加，localStorage 持久化）
 *   B. follower URDF 3D 可视化（ArmViewer；与真机同步 + 6 关节滑块）
 *   C. 手动控制平台（连接/安全/力矩、位姿 IK、方向移动、M5 腕旋转、夹爪）
 *   D. 与本地多模态模型对话（可选附带画面）
 * 仅使用同源相对路径 API，不引用外部资源；不修改 app.js / viewer.js。
 */
import { ArmViewer } from './viewer.js'

/* ---------------- 常量 ---------------- */
const JOINT_NAMES = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper']
/* URDF 限位（rad），顺序与 JOINT_NAMES 一致 */
const JOINT_LIMITS = [
  [-1.91986, 1.91986],
  [-1.74533, 1.74533],
  [-1.69, 1.69],
  [-1.65806, 1.65806],
  [-2.74385, 2.84121],
  [-0.174533, 1.74533],
]
const GRIPPER_MIN = JOINT_LIMITS[5][0] // 0% = 闭合
const GRIPPER_MAX = JOINT_LIMITS[5][1] // 100% = 张开
const FOLLOWER_ROLE = 'follower'
const FOLLOWER_PORT_FALLBACK = '/dev/soarm101-follower'
const URDF_URL = '/models/so101/follower.urdf'

const CAMERA_KINDS = ['d435_rgb', 'd435_depth', 'wrist']
const CAMERA_LABELS = { d435_rgb: 'D435 RGB', d435_depth: 'D435 深度', wrist: '腕部相机' }
const CAMERA_ERROR_TEXT = {
  d435_rgb: '暂无画面 · 等待 RealSense D435 驱动/相机连接',
  d435_depth: '暂无深度画面 · 等待 RealSense D435 驱动',
  wrist: '暂无画面 · 等待腕部相机连接',
}
const CAMERA_STORAGE_KEY = 'soarm101.harness.cameras'
const CAMERA_TIMEOUT_MS = 8000

const STATE_POLL_MS = 250
const STATE_ERROR_POLL_MS = 1500
const WRIST_STEP_RAD = (10 * Math.PI) / 180
const DIR_DELTA = {
  up: [2, 1, '上（+Z）'],
  down: [2, -1, '下（−Z）'],
  fwd: [0, 1, '前（+X）'],
  back: [0, -1, '后（−X）'],
  left: [1, 1, '左（+Y）'],
  right: [1, -1, '右（−Y）'],
}
const MAX_QUEUE = 12
const MAX_CHAT_HISTORY = 20
const CHAT_TIMEOUT_MS = 180000
const POSE_SYNC_TOLERANCE_RAD = 0.03
const POSE_SYNC_TIMEOUT_MS = 4000
const POSE_INPUT_IDS = ['hPoseX', 'hPoseY', 'hPoseZ', 'hPoseRoll', 'hPosePitch', 'hPoseYaw']

/* ---------------- 小工具 ---------------- */
const $id = (id) => document.getElementById(id)
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v))
const radToDeg = (r) => (r * 180) / Math.PI
const degToRad = (d) => (d * Math.PI) / 180
const numFixed = (v, n) => {
  const s = Number(v).toFixed(n)
  return /^-0(\.0+)?$/.test(s) ? s.slice(1) : s
}
const fmtRad = (v) => (Number.isFinite(Number(v)) ? Number(v).toFixed(3) : '—')
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
const pctToGripperRad = (pct) => GRIPPER_MIN + (clamp(Number(pct), 0, 100) / 100) * (GRIPPER_MAX - GRIPPER_MIN)
const gripperRadToPct = (rad) => clamp(((Number(rad) - GRIPPER_MIN) / (GRIPPER_MAX - GRIPPER_MIN)) * 100, 0, 100)

function friendlyError(e) {
  const m = (e && e.message) || String(e)
  if (/Failed to fetch|NetworkError|Load failed|network error|fetch failed/i.test(m)) {
    return '无法连接后端服务（请确认控制台服务仍在运行）'
  }
  return m
}

function setText(id, text) {
  const el = $id(id)
  if (el && el.textContent !== text) el.textContent = text
}
function setCachedHtml(id, html) {
  const el = $id(id)
  if (el && el.innerHTML !== html) el.innerHTML = html
}
function setHidden(id, hidden) {
  const el = $id(id)
  if (el) el.hidden = !!hidden
}
function setPill(id, text, cls = '') {
  const el = $id(id)
  if (!el) return
  if (el.textContent !== text) el.textContent = text
  el.className = 'pill' + (cls ? ' ' + cls : '')
}
function setVal(id, text, cls = '') {
  const el = $id(id)
  if (!el) return
  if (el.textContent !== text) el.textContent = text
  el.className = cls || ''
}
function setHint(id, text, cls = '') {
  const el = $id(id)
  if (!el) return
  if (el.textContent !== text) el.textContent = text
  const next = 'hint' + (cls ? ' ' + cls : '')
  if (el.className !== next) el.className = next
}
/* 统一操作消息：写入所有 [data-harness-msg] 元素（手动控制卡片 + 3D 卡片） */
function notify(text, kind = 'info') {
  const nodes = document.querySelectorAll('#view-harness [data-harness-msg]')
  for (const el of nodes) {
    el.textContent = text || ''
    el.className = 'harness-msg' + (text ? ' ' + (kind || 'info') : '')
    el.hidden = !text
  }
}
function setTitle(el, disabled, reason) {
  if (!el) return
  const base = el.dataset.baseTitle || ''
  el.title = disabled ? reason || base : base
}
function setBtn(id, disabled, label, reason) {
  const el = $id(id)
  if (!el) return
  disabled = !!disabled
  if (el.disabled !== disabled) el.disabled = disabled
  if (label !== undefined && label !== null && el.textContent !== label) el.textContent = label
  setTitle(el, disabled, reason)
}

/* ---------------- 网络 ---------------- */
async function requestJson(path, { method = 'GET', body, timeoutMs = 12000, signal } = {}) {
  const ctrl = new AbortController()
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; ctrl.abort() }, timeoutMs)
  const onAbort = () => ctrl.abort()
  if (signal) {
    if (signal.aborted) ctrl.abort()
    else signal.addEventListener('abort', onAbort, { once: true })
  }
  try {
    const opts = { method, signal: ctrl.signal, cache: 'no-store' }
    if (body !== undefined) {
      opts.headers = { 'content-type': 'application/json' }
      opts.body = JSON.stringify(body)
    }
    const res = await fetch(path, opts)
    let data = null
    try { data = await res.json() } catch { data = null }
    if (!res.ok) {
      const err = new Error((data && data.error) || `HTTP ${res.status}`)
      err.status = res.status
      err.data = data
      throw err
    }
    return data || {}
  } catch (e) {
    if (e && e.name === 'AbortError') {
      if (timedOut) {
        const err = new Error(`请求超时（${Math.max(1, Math.round(timeoutMs / 1000))} 秒）`)
        err.timeout = true
        throw err
      }
      throw e
    }
    throw e
  } finally {
    clearTimeout(timer)
    if (signal) signal.removeEventListener('abort', onAbort)
  }
}
const getJson = (path, opts = {}) => requestJson(path, { ...opts, method: 'GET' })
const postJson = (path, body, opts = {}) => requestJson(path, { ...opts, method: 'POST', body: body ?? {} })

/* ---------------- 数据解析 ---------------- */
function jointsObjToArray(j) {
  if (!j || typeof j !== 'object') return null
  const out = JOINT_NAMES.map((n) => Number(j[n]))
  return out.every(Number.isFinite) ? out : null
}
function poseFrom(p) {
  if (!p || typeof p !== 'object') return null
  const out = {}
  for (const k of ['x', 'y', 'z', 'roll', 'pitch', 'yaw']) {
    const v = Number(p[k])
    if (!Number.isFinite(v)) return null
    out[k] = v
  }
  return out
}
function fmtPose(p) {
  if (!p) return '—'
  return `X ${numFixed(p.x, 4)} m · Y ${numFixed(p.y, 4)} m · Z ${numFixed(p.z, 4)} m · R ${numFixed(radToDeg(p.roll), 1)}° · P ${numFixed(radToDeg(p.pitch), 1)}° · Y ${numFixed(radToDeg(p.yaw), 1)}°`
}

/* ---------------- 状态 ---------------- */
const S = {
  active: false,
  state: null,
  stateError: null,
  prevConnected: false,
  prevTorqueOn: false,
  stateTimer: null,
  stateAbort: null,
  autoConnectDone: false,
  connecting: false,
  connectError: null,
  connectPort: null,
  connectNote: null,
  target: { initialized: false, joints: null, pose: null },
  targetDirty: false,
  pendingPoseSync: null,
  draggingJoint: null,
  dragChanged: new Set(),
  queue: [],
  busy: false,
  queueLabel: '',
  safetyBusy: false,
  estopBusy: false,
  viewer: null,
  viewerReady: false,
  viewerLoading: false,
  viewerError: null,
  cameras: loadCameras(),
  camPanels: new Map(),
  camTimer: null,
  chat: { messages: [], busy: false },
}

/* =====================================================================
 * 摄像头
 * ===================================================================== */
function loadCameras() {
  const fallback = CAMERA_KINDS.slice()
  try {
    const raw = localStorage.getItem(CAMERA_STORAGE_KEY)
    if (raw === null) return fallback
    const arr = JSON.parse(raw)
    if (!Array.isArray(arr)) return fallback
    const set = new Set(arr.filter((k) => CAMERA_KINDS.includes(k)))
    return CAMERA_KINDS.filter((k) => set.has(k)) // 固定顺序
  } catch {
    return fallback
  }
}
function saveCameras() {
  try {
    localStorage.setItem(CAMERA_STORAGE_KEY, JSON.stringify(CAMERA_KINDS.filter((k) => S.cameras.includes(k))))
  } catch { /* 隐私模式等场景忽略 */ }
}

function createCameraPanel(kind) {
  const panel = document.createElement('div')
  panel.className = 'harness-cam-panel'
  panel.dataset.kind = kind
  const label = CAMERA_LABELS[kind] || kind
  panel.innerHTML = `
    <div class="harness-cam-head">
      <span class="harness-cam-title"><i class="harness-cam-dot"></i>${esc(label)}<span class="harness-cam-kind">${esc(kind)}</span></span>
      <button class="harness-cam-close" type="button" title="关闭「${esc(label)}」画面并断开推流" aria-label="关闭${esc(label)}">×</button>
    </div>
    <div class="harness-cam-view">
      <img class="harness-cam-img" alt="${esc(label)} 画面" draggable="false">
      <div class="harness-cam-placeholder"><span class="harness-cam-placeholder-text">等待画面…</span></div>
    </div>`
  const img = panel.querySelector('img')
  const placeholder = panel.querySelector('.harness-cam-placeholder-text')
  const closeBtn = panel.querySelector('.harness-cam-close')
  if (closeBtn) closeBtn.addEventListener('click', () => removeCamera(kind))
  return { panel, img, placeholder, startedAt: 0 }
}

function startCameraPanel(kind, ref) {
  if (!ref || !ref.img) return
  ref.panel.classList.remove('live', 'error', 'timeout')
  ref.startedAt = Date.now()
  if (ref.placeholder) ref.placeholder.textContent = '正在连接画面…'
  ref.img.onload = () => markCameraLive(kind)
  ref.img.onerror = () => markCameraError(kind)
  ref.img.setAttribute('src', `/api/harness/camera/${kind}`)
}

function markCameraLive(kind) {
  const ref = S.camPanels.get(kind)
  if (!ref) return
  ref.panel.classList.remove('error', 'timeout')
  ref.panel.classList.add('live')
  if (ref.placeholder) ref.placeholder.textContent = ''
}
function markCameraError(kind) {
  const ref = S.camPanels.get(kind)
  if (!ref) return
  ref.panel.classList.remove('live', 'timeout')
  ref.panel.classList.add('error')
  if (ref.placeholder) ref.placeholder.textContent = CAMERA_ERROR_TEXT[kind] || '暂无画面'
}
function stopCameraMonitor() {
  if (S.camTimer) { clearInterval(S.camTimer); S.camTimer = null }
}
function monitorCameras() {
  if (!S.active) return
  const now = Date.now()
  for (const [kind, ref] of S.camPanels) {
    if (!ref.panel.isConnected || !ref.img) continue
    if (ref.panel.classList.contains('error')) continue
    if (!ref.img.getAttribute('src')) continue
    if (ref.panel.classList.contains('live')) continue
    if (ref.img.naturalWidth > 0) { markCameraLive(kind); continue }
    if (now - ref.startedAt > CAMERA_TIMEOUT_MS) {
      ref.panel.classList.add('timeout')
      if (ref.placeholder) ref.placeholder.textContent = '暂无画面：相机未就绪（可点「重新加载全部」重试）'
    }
  }
}

function renderCameras() {
  const grid = $id('hCamGrid')
  if (!grid) return
  stopCameraMonitor()
  for (const ref of S.camPanels.values()) {
    if (ref.img) { ref.img.onload = null; ref.img.onerror = null; ref.img.removeAttribute('src') }
  }
  S.camPanels.clear()
  grid.textContent = ''
  for (const kind of CAMERA_KINDS) {
    if (!S.cameras.includes(kind)) continue
    const ref = createCameraPanel(kind)
    grid.appendChild(ref.panel)
    S.camPanels.set(kind, ref)
  }
  updateCameraToolbar()
}

function startCameras() {
  stopCameraMonitor()
  for (const [kind, ref] of S.camPanels) startCameraPanel(kind, ref)
  updateCameraToolbar()
  if (S.camPanels.size && S.active) S.camTimer = setInterval(monitorCameras, 500)
}

function stopCameraStreams() {
  stopCameraMonitor()
  for (const ref of S.camPanels.values()) {
    if (!ref.img) continue
    ref.img.onload = null
    ref.img.onerror = null
    ref.img.removeAttribute('src') // 清空 img.src 以断开 MJPEG
    ref.panel.classList.remove('live', 'error', 'timeout')
    if (ref.placeholder) ref.placeholder.textContent = '等待画面…'
  }
}

function addCamera(kind) {
  if (!CAMERA_KINDS.includes(kind) || S.cameras.includes(kind)) return
  S.cameras = CAMERA_KINDS.filter((k) => k === kind || S.cameras.includes(k))
  saveCameras()
  if (S.active) {
    const grid = $id('hCamGrid')
    if (grid && !S.camPanels.has(kind)) {
      const ref = createCameraPanel(kind)
      const idx = CAMERA_KINDS.indexOf(kind)
      let before = null
      let best = Infinity
      for (const [k, r] of S.camPanels) {
        const ki = CAMERA_KINDS.indexOf(k)
        if (ki > idx && ki < best) { best = ki; before = r.panel }
      }
      if (before) grid.insertBefore(ref.panel, before)
      else grid.appendChild(ref.panel)
      S.camPanels.set(kind, ref)
      startCameraPanel(kind, ref)
      if (!S.camTimer) S.camTimer = setInterval(monitorCameras, 500)
    }
  }
  updateCameraToolbar()
}

function removeCamera(kind) {
  const ref = S.camPanels.get(kind)
  if (ref) {
    if (ref.img) { ref.img.onload = null; ref.img.onerror = null; ref.img.removeAttribute('src') }
    ref.panel.remove()
    S.camPanels.delete(kind)
  }
  S.cameras = S.cameras.filter((k) => k !== kind)
  saveCameras()
  if (!S.camPanels.size) stopCameraMonitor()
  updateCameraToolbar()
}

function reloadCameras() {
  if (!S.active) return
  stopCameraStreams()
  renderCameras()
  startCameras()
}

function updateCameraToolbar() {
  const active = CAMERA_KINDS.filter((k) => S.cameras.includes(k))
  const available = CAMERA_KINDS.filter((k) => !active.includes(k))
  const select = $id('hCamAdd')
  if (select) {
    const prev = select.value
    select.innerHTML = available.length
      ? '<option value="">选择要添加的画面…</option>' + available.map((k) => `<option value="${k}">${esc(CAMERA_LABELS[k])}（${k}）</option>`).join('')
      : '<option value="">（全部画面已显示）</option>'
    if (available.includes(prev)) select.value = prev
    select.disabled = !available.length
  }
  const addBtn = $id('hCamAddBtn')
  if (addBtn) {
    const canAdd = !!(select && select.value && !active.includes(select.value))
    addBtn.disabled = !canAdd
    setTitle(addBtn, addBtn.disabled, '没有可添加的画面')
  }
  if (!S.active) {
    setPill('hCameraSummary', '已关闭', '')
    setHint('hCamHint', '切到本标签页后启动 MJPEG 画面流。', '')
    return
  }
  if (!active.length) {
    setPill('hCameraSummary', '未显示画面', '')
    setHint('hCamHint', '未显示任何画面：用「添加画面」把需要的画面加回。', 'harness-hint-warn')
  } else {
    setPill('hCameraSummary', `显示 ${active.length}/${CAMERA_KINDS.length}`, active.length === CAMERA_KINDS.length ? 'on' : '')
    setHint('hCamHint', '点击面板右上角 × 可关闭该画面并断开对应 MJPEG 推流；关闭后用「添加画面」加回。', '')
  }
}

/* =====================================================================
 * 3D 视图
 * ===================================================================== */
function setViewerUI(state, detail) {
  const pill = $id('hUrdfState')
  if (pill) {
    const text = state === 'ready' ? '已加载' : state === 'loading' ? '加载中…' : state === 'error' ? '加载失败' : '未加载'
    if (pill.textContent !== text) pill.textContent = text
    pill.className = 'pill' + (state === 'ready' ? ' on' : state === 'error' ? ' err' : '')
  }
  const overlay = $id('hUrdfOverlay')
  if (overlay) {
    overlay.hidden = state === 'ready'
    const span = overlay.querySelector('span') || overlay
    const text = state === 'ready' ? ''
      : state === 'error' ? (detail || '3D 视图加载失败')
      : state === 'loading' ? '3D 场景加载中…'
      : '3D 场景将在切到本标签页后加载'
    if (span.textContent !== text) span.textContent = text
  }
  setHidden('hViewerRetry', state !== 'error')
}

async function ensureViewer() {
  if (S.viewerLoading || S.viewerReady || !S.active) return
  S.viewerLoading = true
  S.viewerError = null
  setViewerUI('loading')
  try {
    if (!S.viewer) {
      const canvas = $id('hUrdfCanvas')
      if (!canvas) throw new Error('找不到 3D 画布元素')
      S.viewer = new ArmViewer(canvas)
    }
    await S.viewer.load(URDF_URL)
    if (!S.viewer.robot) throw new Error('URDF 模型为空')
    S.viewerReady = true
    const arr = jointsObjToArray(S.state && S.state.joints)
    if (arr) {
      const obj = {}
      JOINT_NAMES.forEach((n, i) => { obj[n] = arr[i] })
      try { S.viewer.setPose(obj, { animate: false }) } catch { /* 忽略渲染异常 */ }
    }
    setViewerUI('ready')
    try { S.viewer._resize() } catch { /* ignore */ }
  } catch (e) {
    S.viewerError = friendlyError(e)
    if (S.viewer && !S.viewer.robot) {
      try { S.viewer.dispose && S.viewer.dispose() } catch { /* ignore */ }
      S.viewer = null
    }
    setViewerUI('error', `3D 视图加载失败：${S.viewerError}\n可点下方「重试加载 3D」重试（需已部署 /models/so101/follower.urdf）`)
  } finally {
    S.viewerLoading = false
  }
}

/* =====================================================================
 * 状态轮询与状态渲染
 * ===================================================================== */
function stopStatePolling() {
  if (S.stateTimer) { clearTimeout(S.stateTimer); S.stateTimer = null }
  if (S.stateAbort) { try { S.stateAbort.abort() } catch { /* ignore */ } S.stateAbort = null }
}

function startStatePolling() {
  stopStatePolling()
  const loop = async () => {
    if (!S.active) return
    await pollStateOnce()
    if (!S.active) return
    if (!S.autoConnectDone && !S.connecting) {
      S.autoConnectDone = true
      const st = S.state
      if (!st || st.connected !== true) connectFollower().catch(() => {})
    }
    if (!S.active) return
    S.stateTimer = setTimeout(loop, S.stateError ? STATE_ERROR_POLL_MS : STATE_POLL_MS)
  }
  loop()
}

async function pollStateOnce() {
  if (!S.active) return null
  const ctrl = new AbortController()
  S.stateAbort = ctrl
  try {
    const data = await getJson('/api/harness/state', { timeoutMs: 4000, signal: ctrl.signal })
    if (S.stateAbort === ctrl) S.stateAbort = null
    if (!S.active) return null
    if (!data || typeof data !== 'object' || data.ok === false) {
      throw new Error((data && data.error) || '状态接口返回异常')
    }
    S.stateError = null
    applyState(data)
    return data
  } catch (e) {
    if (S.stateAbort === ctrl) S.stateAbort = null
    if (e && e.name === 'AbortError') return null
    if (!S.active) return null
    S.stateError = friendlyError(e)
    renderStateUI()
    return null
  }
}

function applyState(st) {
  S.state = st
  const connected = st.connected === true
  const wasConnected = S.prevConnected
  const wasTorqueOn = S.prevTorqueOn
  S.prevConnected = connected
  S.prevTorqueOn = connected && st.torqueOn === true
  // 1) 连接建立/重连时，用实际关节初始化（重置）本地目标
  const syncOnConnect = connected && (!wasConnected || !S.target.initialized)
  // 2) 力矩重新使能时（机械臂可能被手移动过），若用户没有未执行的位姿修改，则把目标刷新为实际位置
  const syncOnTorque = connected && st.torqueOn === true && !wasTorqueOn && !syncOnConnect
    && S.target.initialized && !S.targetDirty && !S.pendingPoseSync && !S.busy
  if (syncOnConnect || syncOnTorque) {
    syncTargetFromActual(st)
  }
  // 3D 同步：每 ~250ms 用实际关节驱动 ArmViewer（animate 平滑）
  if (S.viewerReady && S.viewer) {
    const arr = jointsObjToArray(st.joints)
    if (arr) {
      const obj = {}
      JOINT_NAMES.forEach((n, i) => { obj[n] = arr[i] })
      try { S.viewer.setPose(obj, { animate: true }) } catch { /* ignore */ }
    }
  }
  resolvePendingPoseSync(st)
  renderStateUI()
}

function resolvePendingPoseSync(st) {
  if (!S.pendingPoseSync) return
  const actual = jointsObjToArray(st && st.joints)
  const target = S.target.joints
  const pose = poseFrom(st && st.pose)
  const elapsed = Date.now() - S.pendingPoseSync.at
  if (!actual || !target || !pose) {
    if (elapsed > POSE_SYNC_TIMEOUT_MS) {
      S.pendingPoseSync = null
      notify('目标关节已发送，但未能读取实际位姿；目标位姿未更新（可点「同步当前」）', 'warn')
    }
    return
  }
  let maxDiff = 0
  for (let i = 0; i < 5; i++) maxDiff = Math.max(maxDiff, Math.abs(actual[i] - target[i]))
  if (maxDiff <= POSE_SYNC_TOLERANCE_RAD) {
    S.pendingPoseSync = null
    S.target.pose = pose
    setPoseInputs(pose)
    return
  }
  if (elapsed > POSE_SYNC_TIMEOUT_MS) {
    S.pendingPoseSync = null
    notify('目标关节已发送，但 4 秒内实际关节未到达目标；目标位姿未更新（可点「同步当前」）', 'warn')
  }
}

function syncTargetFromActual(st) {
  const src = st || S.state
  const arr = jointsObjToArray(src && src.joints)
  if (!arr) return false
  S.target.joints = arr.map((v, i) => clamp(v, JOINT_LIMITS[i][0], JOINT_LIMITS[i][1]))
  S.target.initialized = true
  S.pendingPoseSync = null
  const p = poseFrom(src && src.pose)
  if (p) {
    S.target.pose = p
    setPoseInputs(p)
  } else {
    S.targetDirty = false
    updateTargetPoseReadout()
  }
  renderTargetUI()
  return true
}

function motionBlockReason() {
  const st = S.state
  if (!st) return '尚未读取到 harness 状态'
  if (st.connected !== true) return '未连接 follower'
  if (st.motionAllowed !== true) return '只读模式（请先点「解锁运动」）'
  if (st.torqueOn !== true) return '力矩未使能（请先点「使能保持」）'
  if (!Array.isArray(S.target.joints)) return '尚未获取目标关节（请先连接并同步）'
  return ''
}

function renderStateUI() {
  const st = S.state
  const hasState = !!st
  const connected = !!(st && st.connected === true)
  const mock = !!(st && st.mock === true)
  const motionAllowed = !!(st && st.motionAllowed === true)
  const torqueOn = !!(st && st.torqueOn === true)
  const actual = jointsObjToArray(st && st.joints)
  const actualPose = poseFrom(st && st.pose)
  const hasTarget = Array.isArray(S.target.joints)
  const motionReason = motionBlockReason()
  const canMove = motionReason === ''

  /* --- 连接状态 --- */
  if (S.connecting) setPill('hConnPill', '连接中…', '')
  else if (S.stateError && !connected) setPill('hConnPill', '后端未就绪', 'err')
  else if (connected) setPill('hConnPill', mock ? '已连接 · MOCK' : '已连接', 'on')
  else if (S.connectError) setPill('hConnPill', '连接失败', 'err')
  else setPill('hConnPill', hasState ? '未连接' : '检测中', '')

  const portText = (st && st.port) || S.connectPort || FOLLOWER_PORT_FALLBACK
  setVal('hStatusConn',
    S.connecting ? '连接中…' : connected ? `已连接 ${portText}` : S.stateError && !hasState ? '后端未就绪' : S.connectError ? '连接失败' : hasState ? '未连接' : '检测中…',
    connected ? 'ok' : S.connecting || !hasState ? '' : S.connectError || S.stateError ? 'err' : 'warn')
  setVal('hStatusMotion', mock ? '模拟允许' : motionAllowed ? '已解锁' : hasState ? '只读' : '—', motionAllowed ? 'ok' : hasState ? 'warn' : '')
  setVal('hStatusTorque', !connected ? '—' : torqueOn ? '已使能' : '未使能', !connected ? '' : torqueOn ? 'ok' : 'warn')
  const syncState = S.pendingPoseSync ? '等待实际到位…' : !hasTarget ? '未初始化' : S.targetDirty ? '已修改（未执行）' : '已同步'
  setVal('hStatusSync', syncState, S.pendingPoseSync ? 'warn' : !hasTarget ? '' : S.targetDirty ? 'warn' : 'ok')
  setVal('hStatusQueue',
    S.busy ? `执行中：${S.queueLabel || '…'}${S.queue.length ? `（排队 ${S.queue.length}）` : ''}` : '空闲',
    S.busy ? 'ok' : '')

  /* --- 连接提示 --- */
  let connHint = ''
  let connCls = ''
  if (S.connecting) {
    connHint = `正在连接 follower${S.connectPort ? `（${S.connectPort}）` : ''}…`
  } else if (S.stateError) {
    connHint = `无法读取 harness 状态：${S.stateError}。请确认后端已更新并重启控制台服务。`
    connCls = 'harness-hint-err'
  } else if (connected) {
    const parts = [`已连接：${portText}`]
    if (mock) parts.push('模拟模式（不驱动真实硬件）')
    if (S.connectNote) parts.push(S.connectNote)
    if (st && st.error) parts.push(`服务端提示：${st.error}`)
    connHint = parts.join(' · ')
    connCls = S.connectNote ? 'harness-hint-warn' : ''
  } else if (S.connectError) {
    connHint = `连接失败：${S.connectError}。请检查从臂供电/串口后点「重试连接」。`
    connCls = 'harness-hint-err'
  } else if (!hasState) {
    connHint = '正在检测 follower 连接…'
  } else {
    connHint = (st && st.error) ? `未连接 follower：${st.error}` : '未连接 follower。'
  }
  setHint('hConnHint', connHint, connCls)

  /* --- 运动条件提示 --- */
  if (S.stateError) {
    setHint('hGateHint', `⚠ 状态刷新失败：${S.stateError}（正在自动重试；运动指令可能失败）`, 'harness-hint-warn')
  } else if (!hasState) {
    setHint('hGateHint', '正在等待 harness 状态…')
  } else if (motionReason) {
    setHint('hGateHint', `⛔ 运动控制已禁用：${motionReason}`, 'harness-hint-warn')
  } else {
    setHint('hGateHint', '✅ 可发送运动指令：命令按顺序逐条执行，同一时刻只发送一条；快速连点会排队。', 'harness-hint-ok')
  }

  /* --- 按钮启用状态 --- */
  const motionDisabled = !canMove
  const motionTitle = motionReason || undefined
  setBtn('hConnectBtn', connected || S.connecting, S.connecting ? '连接中…' : '连接 follower', S.connecting ? '正在连接 follower…' : connected ? 'follower 已连接' : undefined)
  // 连接失败，或已连接但一直读不到关节（如串口已开但未发现舵机）时显示「重试连接」
  const showRetry = !S.connecting && ((!connected && Boolean(S.connectError)) || (connected && !actual))
  setHidden('hRetryBtn', !showRetry)
  if (showRetry) {
    const r = $id('hRetryBtn')
    if (r) { r.disabled = false; setTitle(r, false) }
  }
  setBtn('hUnlockBtn', mock || motionAllowed || S.safetyBusy, undefined,
    mock ? '模拟模式默认允许运动，无需解锁' : motionAllowed ? '当前已解锁' : S.safetyBusy ? '正在执行安全操作…' : undefined)
  setBtn('hLockBtn', mock || !motionAllowed || S.safetyBusy, undefined,
    mock ? '模拟模式默认允许运动，无需锁定' : !motionAllowed ? '当前已是只读' : S.safetyBusy ? '正在执行安全操作…' : undefined)
  setBtn('hTorqueRestoreBtn', !connected || torqueOn || S.safetyBusy, undefined,
    !connected ? '未连接 follower' : torqueOn ? '力矩已使能' : S.safetyBusy ? '正在执行安全操作…' : undefined)
  setBtn('hTorqueReleaseBtn', !connected || S.safetyBusy, undefined,
    !connected ? '未连接 follower' : S.safetyBusy ? '正在执行安全操作…' : undefined)
  setBtn('hEstopBtn', S.estopBusy, S.estopBusy ? '急停中…' : '急停', S.estopBusy ? '正在执行急停…' : undefined)
  setBtn('hSyncBtn', !actual, undefined, !actual ? '尚未获取实际关节' : undefined)
  setBtn('hSlidersSync', !actual, undefined, !actual ? '尚未获取实际关节' : undefined)
  // 关节命令后目标位姿待实际到位再更新（最多 4 秒）；期间禁用「移动到目标」，避免用旧姿态覆盖刚发的腕部旋转
  setBtn('hMoveBtn', motionDisabled || S.busy || Boolean(S.pendingPoseSync), S.busy ? '执行中…' : '移动到目标',
    motionDisabled ? motionTitle : S.busy ? '正在执行上一条命令…' : '等待实际到位更新目标位姿…')

  for (const id of ['hDirUp', 'hDirFwd', 'hDirLeft', 'hDirDown', 'hDirBack', 'hDirRight',
    'hWristLeft', 'hWristRight', 'hGripperOpen', 'hGripperClose', 'hGripperApply']) {
    setBtn(id, motionDisabled, undefined, motionTitle)
  }
  for (let i = 0; i < 6; i++) {
    const sl = $id('hJoint' + i)
    if (!sl) continue
    const disabled = motionDisabled
    if (sl.disabled !== disabled) sl.disabled = disabled
    setTitle(sl, disabled, motionTitle)
  }

  /* --- 实际读数 --- */
  setText('hActualPose', actualPose ? fmtPose(actualPose) : '—')
  setText('hManualActualPose', actualPose ? fmtPose(actualPose) : '—')
  setCachedHtml('hActualJoints', actual
    ? JOINT_NAMES.map((n, i) => `<span class="harness-joint-chip"><span class="jn">${n}</span>${esc(fmtRad(actual[i]))}</span>`).join('')
    : '—')
}

/* =====================================================================
 * 目标位姿/关节 UI
 * ===================================================================== */
function setPoseInputs(pose) {
  const p = poseFrom(pose)
  if (!p) return
  const set = (id, v) => { const e = $id(id); if (e) e.value = v }
  set('hPoseX', numFixed(p.x, 4))
  set('hPoseY', numFixed(p.y, 4))
  set('hPoseZ', numFixed(p.z, 4))
  set('hPoseRoll', numFixed(radToDeg(p.roll), 2))
  set('hPosePitch', numFixed(radToDeg(p.pitch), 2))
  set('hPoseYaw', numFixed(radToDeg(p.yaw), 2))
  S.targetDirty = false
  updateTargetPoseReadout()
}

function readNumInput(id) {
  const e = $id(id)
  if (!e) return NaN
  const s = String(e.value).trim()
  if (s === '') return NaN
  const v = Number(s)
  return Number.isFinite(v) ? v : NaN
}
function readPoseInputs() {
  const x = readNumInput('hPoseX'), y = readNumInput('hPoseY'), z = readNumInput('hPoseZ')
  const r = readNumInput('hPoseRoll'), p = readNumInput('hPosePitch'), yw = readNumInput('hPoseYaw')
  const gp = readNumInput('hGripperPct')
  if (![x, y, z, r, p, yw].every(Number.isFinite)) {
    return { ok: false, error: '位姿输入无效：X/Y/Z 与 Roll/Pitch/Yaw 均须为数字' }
  }
  if (!Number.isFinite(gp)) {
    return { ok: false, error: '夹爪开合输入无效：须为 0–100 的数字' }
  }
  const rpy = [degToRad(r), degToRad(p), degToRad(yw)]
  return {
    ok: true,
    position: [x, y, z],
    rpy,
    rpyDeg: [r, p, yw],
    gripperPercent: clamp(gp, 0, 100),
    pose: { x, y, z, roll: rpy[0], pitch: rpy[1], yaw: rpy[2] },
  }
}
function updateTargetPoseReadout() {
  const el = $id('hTargetPose')
  if (!el) return
  const x = readNumInput('hPoseX'), y = readNumInput('hPoseY'), z = readNumInput('hPoseZ')
  const r = readNumInput('hPoseRoll'), p = readNumInput('hPosePitch'), yw = readNumInput('hPoseYaw')
  const poseOk = [x, y, z, r, p, yw].every(Number.isFinite)
  const poseText = poseOk
    ? fmtPose({ x, y, z, roll: degToRad(r), pitch: degToRad(p), yaw: degToRad(yw) })
    : '位姿输入无效'
  const gp = readNumInput('hGripperPct')
  const gpText = Number.isFinite(gp) ? `${Math.round(clamp(gp, 0, 100))}%` : '—'
  const text = `${poseText} · 夹爪 ${gpText}`
  if (el.textContent !== text) el.textContent = text
}
function renderTargetUI() {
  const t = Array.isArray(S.target.joints) ? S.target.joints : null
  for (let i = 0; i < 6; i++) {
    const sl = $id('hJoint' + i)
    const valEl = $id('hJointVal' + i)
    const dragging = S.draggingJoint === i
    if (sl && t && !dragging) {
      const text = String(Number(t[i].toFixed(4)))
      if (sl.value !== text) sl.value = text
    }
    if (valEl) {
      const v = dragging && sl ? Number(sl.value) : t ? t[i] : 0
      const text = fmtRad(v)
      if (valEl.textContent !== text) valEl.textContent = text
    }
  }
  const gp = $id('hGripperPct')
  if (gp && t && S.draggingJoint !== 5) {
    const text = String(Math.round(gripperRadToPct(t[5])))
    if (gp.value !== text) gp.value = text
  }
  updateTargetPoseReadout()
}

/* 夹爪百分比输入 → 本地目标夹爪（同步夹爪滑块显示；不发送请求） */
function applyGripperInputToTarget() {
  const v = readNumInput('hGripperPct')
  if (!Number.isFinite(v)) return
  const pct = clamp(v, 0, 100)
  if (Array.isArray(S.target.joints)) S.target.joints[5] = pctToGripperRad(pct)
  if (S.draggingJoint !== 5) {
    const rad = pctToGripperRad(pct)
    const sl = $id('hJoint5')
    if (sl) sl.value = String(Number(rad.toFixed(4)))
    setText('hJointVal5', fmtRad(rad))
  }
}

function readSliderValues() {
  return JOINT_NAMES.map((_, i) => {
    const sl = $id('hJoint' + i)
    const v = sl ? Number(sl.value) : NaN
    return Number.isFinite(v) ? clamp(v, JOINT_LIMITS[i][0], JOINT_LIMITS[i][1]) : 0
  })
}

function handleSync() {
  const ok = syncTargetFromActual(S.state)
  renderTargetUI()
  renderStateUI()
  if (!ok) {
    notify('尚未获取实际关节，无法同步（请确认已连接 follower）', 'warn')
    return
  }
  notify('已将目标关节 / 目标位姿 / 夹爪开合重置为实际值', 'ok')
}

/* =====================================================================
 * 命令队列（串行）
 * ===================================================================== */
function enqueue(label, run) {
  if (!S.active) return
  if (S.queue.length >= MAX_QUEUE) {
    notify(`命令队列已满（最多 ${MAX_QUEUE} 条），请稍候再操作`, 'warn')
    return
  }
  S.queue.push({ label, run })
  renderStateUI()
  pumpQueue()
}

async function pumpQueue() {
  if (S.busy) return
  S.busy = true
  try {
    while (S.queue.length && S.active) {
      const item = S.queue.shift()
      S.queueLabel = item.label
      renderStateUI()
      try {
        const msg = await item.run()
        if (msg) notify(msg, 'ok')
      } catch (e) {
        if (!e || e.name !== 'AbortError') notify(`${item.label} 失败：${friendlyError(e)}`, 'err')
        S.queue.length = 0 // 失败后清空剩余队列，避免连续失败
      }
      renderTargetUI()
      renderStateUI()
    }
  } catch (e) {
    S.queue.length = 0
    notify(`命令队列异常：${friendlyError(e)}`, 'err')
  } finally {
    S.busy = false
    S.queueLabel = ''
    renderTargetUI()
    renderStateUI()
  }
}

/* 发送 /api/harness/move；成功返回消息并更新本地目标 */
async function doMove({ position, rpy, mode, gripperPercent, label }) {
  const seed = S.target.joints.slice(0, 5).map(Number)
  if (!seed.every(Number.isFinite)) throw new Error('本地目标关节无效，请先点「同步当前」')
  const pct = clamp(Number(gripperPercent), 0, 100)
  const body = {
    position: position.map(Number),
    rpy: rpy.map(Number),
    mode: mode === 'position' ? 'position' : 'pose',
    seed,
    gripperPercent: pct,
  }
  const data = await postJson('/api/harness/move', body, { timeoutMs: 15000 })
  if (!data || data.ok !== true) {
    let msg = (data && data.error) || 'IK 求解失败'
    const extra = []
    const pe = Number(data && data.positionError)
    const oe = Number(data && data.orientationError)
    if (data && data.positionError !== undefined && data.positionError !== null && Number.isFinite(pe)) extra.push(`位置误差 ${(pe * 1000).toFixed(1)} mm`)
    if (mode !== 'position' && data && data.orientationError !== undefined && data.orientationError !== null && Number.isFinite(oe)) extra.push(`姿态误差 ${radToDeg(oe).toFixed(2)}°`)
    if (extra.length) msg += `（${extra.join('，')}）`
    throw new Error(msg)
  }
  const respPose = poseFrom(data.pose)
  let armJoints = Array.isArray(data.joints) && data.joints.length >= 5 ? data.joints.slice(0, 5).map(Number) : null
  let target6 = Array.isArray(data.targetJoints) && data.targetJoints.length >= 6 ? data.targetJoints.slice(0, 6).map(Number) : null
  if (!target6) target6 = [...(armJoints || seed), pctToGripperRad(pct)]
  if (!target6.every(Number.isFinite)) throw new Error('后端返回的关节数据无效')
  S.target.joints = target6.map((v, i) => clamp(v, JOINT_LIMITS[i][0], JOINT_LIMITS[i][1]))
  S.target.initialized = true
  S.pendingPoseSync = null
  if (respPose) {
    S.target.pose = respPose
    setPoseInputs(respPose)
  } else {
    // 契约中成功应返回 pose；缺失时保守更新位置、保留姿态
    const base = S.target.pose || { x: 0, y: 0, z: 0, roll: body.rpy[0], pitch: body.rpy[1], yaw: body.rpy[2] }
    const fallback = { ...base, x: body.position[0], y: body.position[1], z: body.position[2] }
    S.target.pose = fallback
    setPoseInputs(fallback)
  }
  renderTargetUI()
  const parts = []
  const pe = Number(data.positionError)
  const oe = Number(data.orientationError)
  if (data.positionError !== undefined && data.positionError !== null && Number.isFinite(pe)) parts.push(`位置误差 ${(pe * 1000).toFixed(1)} mm`)
  if (mode !== 'position' && data.orientationError !== undefined && data.orientationError !== null && Number.isFinite(oe)) parts.push(`姿态误差 ${radToDeg(oe).toFixed(2)}°`)
  return `${label}：已到达${parts.length ? `（${parts.join('，')}）` : ''}`
}

/* 发送 /api/harness/command（6 关节直接目标）；成功返回消息并更新本地目标 */
async function doCommand(joints6, { label = '关节指令', successText = '已发送 6 关节目标' } = {}) {
  const send = joints6.map((v, i) => clamp(Number(v), JOINT_LIMITS[i][0], JOINT_LIMITS[i][1]))
  if (!send.every(Number.isFinite)) throw new Error('关节目标无效')
  const data = await postJson('/api/harness/command', { joints: send }, { timeoutMs: 15000 })
  if (!data || data.ok !== true) throw new Error((data && data.error) || '关节指令被拒绝')
  let result = Array.isArray(data.joints) && data.joints.length >= 6 ? data.joints.slice(0, 6).map(Number) : send
  if (!result.every(Number.isFinite)) result = send
  S.target.joints = result.map((v, i) => clamp(v, JOINT_LIMITS[i][0], JOINT_LIMITS[i][1]))
  S.target.initialized = true
  const extraPose = poseFrom(data.pose) || poseFrom(data.targetPose)
  if (extraPose) {
    S.target.pose = extraPose
    setPoseInputs(extraPose)
    S.pendingPoseSync = null
  } else {
    // 契约只返回 joints：等实际关节收敛到目标后，用 state.pose（FK）更新目标位姿
    S.pendingPoseSync = { at: Date.now() }
  }
  renderTargetUI()
  return `${label}：${successText}`
}

function enqueueMoveToTarget() {
  const parsed = readPoseInputs()
  if (!parsed.ok) { notify(parsed.error, 'err'); return }
  const modeEl = $id('hIkMode')
  const mode = modeEl && modeEl.value === 'position' ? 'position' : 'pose'
  const snapshot = { position: parsed.position.slice(), rpy: parsed.rpy.slice(), gripperPercent: parsed.gripperPercent, mode }
  const label = mode === 'position' ? '移动到目标（仅位置）' : '移动到目标（位置+姿态）'
  enqueue(label, async () => {
    const block = motionBlockReason()
    if (block) throw new Error(block)
    return await doMove({ ...snapshot, label })
  })
}

function enqueueDirection(dir, step) {
  const def = DIR_DELTA[dir]
  if (!def || !(step > 0)) return
  const [axis, sign, text] = def
  const label = `向${text}移动 ${Math.round(step * 100)} cm`
  enqueue(label, async () => {
    const block = motionBlockReason()
    if (block) throw new Error(block)
    const parsed = readPoseInputs()
    if (!parsed.ok) throw new Error(parsed.error)
    let position, rpy
    if (!S.targetDirty && S.target.pose) {
      // 以最近一次同步/IK 结果（全精度）为基准
      position = [S.target.pose.x, S.target.pose.y, S.target.pose.z]
      rpy = [S.target.pose.roll, S.target.pose.pitch, S.target.pose.yaw]
    } else {
      position = parsed.position.slice()
      rpy = parsed.rpy.slice()
    }
    position[axis] = Number((position[axis] + sign * step).toFixed(6))
    return await doMove({ position, rpy, mode: 'position', gripperPercent: parsed.gripperPercent, label })
  })
}

function enqueueWrist(sign) {
  const label = sign < 0 ? 'M5 腕部左转 10°' : 'M5 腕部右转 10°'
  enqueue(label, async () => {
    const block = motionBlockReason()
    if (block) throw new Error(block)
    const joints = S.target.joints.slice(0, 6)
    const [lo, hi] = JOINT_LIMITS[4]
    const next = clamp(joints[4] + sign * WRIST_STEP_RAD, lo, hi)
    if (Math.abs(next - joints[4]) < 1e-6) {
      return `${label}：wrist_roll 已在限位（${fmtRad(joints[4])} rad），未发送`
    }
    joints[4] = next
    return await doCommand(joints, {
      label,
      successText: `已发送（wrist_roll ≈ ${radToDeg(next).toFixed(1)}°）`,
    })
  })
}

function enqueueGripper(pct, label) {
  enqueue(label, async () => {
    const block = motionBlockReason()
    if (block) throw new Error(block)
    const p = Number(pct)
    if (!Number.isFinite(p)) throw new Error('夹爪开合输入无效')
    const clamped = clamp(p, 0, 100)
    const joints = S.target.joints.slice(0, 6)
    joints[5] = pctToGripperRad(clamped)
    return await doCommand(joints, {
      label,
      successText: `已发送（夹爪 ${Math.round(clamped)}%，gripper ≈ ${fmtRad(joints[5])} rad）`,
    })
  })
}

/* =====================================================================
 * 连接与安全操作
 * ===================================================================== */
async function resolveFollowerPort() {
  try {
    const data = await getJson('/api/ports', { timeoutMs: 4000 })
    const ports = Array.isArray(data && data.ports) ? data.ports : []
    const pick = ports.find((p) => p && p.roleHint === 'follower' && /follower/i.test(String(p.path || '')))
      || ports.find((p) => p && p.roleHint === 'follower')
      || ports.find((p) => p && /follower/i.test(String(p.path || '')))
    if (pick && pick.path) return String(pick.path)
  } catch { /* 端口枚举失败时回退到稳定名 */ }
  return (S.state && S.state.port) || FOLLOWER_PORT_FALLBACK
}

async function connectFollower() {
  if (S.connecting || !S.active) return
  S.connecting = true
  S.connectError = null
  S.connectNote = null
  renderStateUI()
  try {
    const port = await resolveFollowerPort()
    S.connectPort = port
    renderStateUI()
    const res = await postJson('/api/connect', { role: FOLLOWER_ROLE, port }, { timeoutMs: 30000 })
    if (res && res.ok === false) throw new Error(res.error || '连接失败')
    if (Array.isArray(res && res.ids) && res.ids.length === 0) {
      S.connectNote = '串口已连接但未发现舵机：请检查从臂 12V 供电与总线接线'
    }
    await pollStateOnce()
    if (!S.active) return
    if (S.stateError) throw new Error(S.stateError)
    if (!S.state || S.state.connected !== true) throw new Error((S.state && S.state.error) || '连接后仍未检测到 follower')
    const nowPort = S.state.port || port
    notify(`已连接 follower：${nowPort}${S.connectNote ? `（${S.connectNote}）` : ''}`, S.connectNote ? 'warn' : 'ok')
  } catch (e) {
    S.connectError = friendlyError(e)
    notify(`连接 follower 失败：${S.connectError}`, 'err')
  } finally {
    S.connecting = false
    renderStateUI()
  }
}

async function safetyAction(label, fn, ok) {
  if (S.safetyBusy) return
  S.safetyBusy = true
  renderStateUI()
  try {
    const res = await fn()
    await pollStateOnce()
    let out = typeof ok === 'function' ? ok(res) : ok
    if (typeof out === 'string') out = { text: out, kind: 'ok' }
    if (out && out.text) notify(out.text, out.kind || 'ok')
  } catch (e) {
    notify(`${label}失败：${friendlyError(e)}`, 'err')
  } finally {
    S.safetyBusy = false
    renderStateUI()
  }
}

function unlockMotion() {
  safetyAction('解锁运动', () => postJson('/api/safety/unlock', { confirm: 'UNLOCK' }, { timeoutMs: 8000 }),
    '运动权限已解锁：现在可在已使能力矩的前提下发送运动指令')
}
function lockMotion() {
  if (S.safetyBusy) return
  S.queue.length = 0
  safetyAction('锁定', () => postJson('/api/safety/lock', {}, { timeoutMs: 8000 }),
    '运动权限已锁定（恢复只读）；目标关节保持不变')
}
function restoreTorque() {
  safetyAction('使能保持', () => postJson('/api/torque/restore', { role: FOLLOWER_ROLE }, { timeoutMs: 30000 }),
    '已发送「使能保持」：follower 力矩已使能并锁定当前位置')
}
function releaseTorque() {
  safetyAction('释放力矩', () => postJson('/api/torque/release', { role: FOLLOWER_ROLE }, { timeoutMs: 10000 }),
    (res) => {
      S.pendingPoseSync = null // 力矩释放后机械臂不会继续到位，取消目标位姿同步等待
      const still = res && Array.isArray(res.stillOn) ? res.stillOn : []
      return still.length
        ? { text: `⚠ 已发送释放力矩，但 M${still.join(',')} 仍未关闭，请检查供电或手动断电`, kind: 'warn' }
        : { text: '已释放 follower 力矩（机械臂会变软，请扶住）；运动指令需重新「使能保持」', kind: 'ok' }
    })
}

async function doEstop() {
  if (S.estopBusy) return
  S.estopBusy = true
  S.queue.length = 0
  S.pendingPoseSync = null
  renderStateUI()
  try {
    const res = await postJson('/api/estop', {}, { timeoutMs: 8000 })
    const errs = res && Array.isArray(res.errors) ? res.errors : []
    await pollStateOnce()
    if (errs.length) notify(`⚠ 急停已执行，但存在异常：${errs.join('；')}`, 'warn')
    else notify('⚠ 急停已执行：力矩已断开并恢复只读锁定。请确认机械臂状态后再操作。', 'warn')
  } catch (e) {
    notify(`急停失败：${friendlyError(e)} —— 请立即手动断开机械臂电源！`, 'err')
  } finally {
    S.estopBusy = false
    renderStateUI()
  }
}

/* =====================================================================
 * 对话
 * ===================================================================== */
function scrollChat() {
  const box = $id('hChatMessages')
  if (box) box.scrollTop = box.scrollHeight
}
function setChatStatus(text, cls = '') {
  const el = $id('hChatStatus')
  if (!el) return
  if (el.textContent !== text) el.textContent = text
  el.className = 'harness-chat-status' + (cls ? ' ' + cls : '')
}
function updateChatEmpty() {
  const box = $id('hChatMessages')
  const empty = $id('hChatEmpty')
  if (!box || !empty) return
  empty.hidden = box.querySelector('.harness-chat-row') !== null
}
function appendChatRow(role, text, { thinking = false } = {}) {
  const box = $id('hChatMessages')
  if (!box) return null
  const row = document.createElement('div')
  row.className = `harness-chat-row ${role}${thinking ? ' thinking' : ''}`
  const bubble = document.createElement('div')
  bubble.className = 'harness-chat-bubble'
  const whoText = role === 'user' ? '我' : role === 'assistant' ? '助手' : ''
  if (whoText) {
    const who = document.createElement('span')
    who.className = 'harness-chat-role'
    who.textContent = whoText
    bubble.appendChild(who)
  }
  const body = document.createElement('span')
  body.className = 'harness-chat-text'
  body.textContent = text
  bubble.appendChild(body)
  row.appendChild(bubble)
  box.appendChild(row)
  updateChatEmpty()
  scrollChat()
  return row
}
function buildChatHistory() {
  const msgs = S.chat.messages.map((m) => ({ role: m.role, content: m.content }))
  let start = Math.max(0, msgs.length - MAX_CHAT_HISTORY)
  while (start < msgs.length && msgs[start].role !== 'user') start++
  return msgs.slice(start)
}
function currentAttachKind() {
  const sel = $id('hChatAttachKind')
  const v = sel && sel.value
  return v === 'wrist' || v === 'd435_rgb' ? v : 'wrist'
}
function renderChatControls() {
  const busy = S.chat.busy
  setBtn('hChatSend', busy, busy ? '思考中…' : '发送', busy ? '模型正在回答，请稍候…' : undefined)
  setBtn('hChatClear', busy, undefined, busy ? '等待回答完成后可清空' : undefined)
  const box = $id('hChatAttach')
  const sel = $id('hChatAttachKind')
  if (sel) sel.disabled = !(box && box.checked)
}
async function sendChat() {
  const chat = S.chat
  if (chat.busy) return
  const input = $id('hChatInput')
  const text = input ? String(input.value || '').trim() : ''
  if (!text) { if (input) input.focus(); return }
  const attachBox = $id('hChatAttach')
  const attach = attachBox && attachBox.checked ? currentAttachKind() : null

  chat.busy = true
  chat.messages.push({ role: 'user', content: text })
  const userRow = appendChatRow('user', text)
  if (input) input.value = ''
  const thinkRow = appendChatRow('assistant', '模型思考中…（首次可能较慢，通常 10–90 秒）', { thinking: true })
  setChatStatus('模型思考中…（首次可能较慢）', 'thinking')
  renderChatControls()

  const body = { messages: buildChatHistory() }
  if (attach) body.attach = attach
  try {
    const data = await requestJson('/api/harness/chat', { method: 'POST', body, timeoutMs: CHAT_TIMEOUT_MS })
    if (!data || data.ok !== true) throw new Error((data && data.error) || '模型暂时不可用')
    const content = String(data.content === undefined || data.content === null ? '' : data.content).trim()
    if (!content) throw new Error('模型返回了空内容')
    if (thinkRow) thinkRow.remove()
    chat.messages.push({ role: 'assistant', content })
    appendChatRow('assistant', content)
    const meta = []
    if (data.model) meta.push(`模型 ${data.model}`)
    if (data.totalMs !== undefined && data.totalMs !== null && Number.isFinite(Number(data.totalMs))) {
      meta.push(`耗时 ${(Number(data.totalMs) / 1000).toFixed(1)} 秒`)
    }
    setChatStatus('回答完成' + (meta.length ? `（${meta.join(' · ')}）` : ''), 'ok')
    if (data.model) setPill('hChatModelPill', String(data.model), '')
  } catch (e) {
    if (thinkRow) thinkRow.remove()
    // 回滚本条用户消息，恢复输入框，便于直接重试
    const last = chat.messages[chat.messages.length - 1]
    if (last && last.role === 'user' && last.content === text) chat.messages.pop()
    if (userRow) userRow.remove()
    if (input && !input.value.trim()) input.value = text
    const msg = friendlyError(e)
    appendChatRow('error', `发送失败：${msg}`)
    setChatStatus(`请求失败：${msg}`, 'err')
    updateChatEmpty()
  } finally {
    chat.busy = false
    renderChatControls()
    scrollChat()
  }
}
function clearChat() {
  if (S.chat.busy) return
  S.chat.messages.length = 0
  const box = $id('hChatMessages')
  if (box) {
    for (const row of [...box.querySelectorAll('.harness-chat-row')]) row.remove()
  }
  updateChatEmpty()
  setChatStatus('已清空对话（模型加载后首次回答可能需要 10–90 秒）', '')
  const input = $id('hChatInput')
  if (input) input.focus()
  scrollChat()
}

/* =====================================================================
 * 页签切换（app.js 负责 .active 切换；这里负责 onShow / onHide）
 * ===================================================================== */
function showHarness() {
  if (S.active) return
  S.active = true
  S.autoConnectDone = false
  S.connectError = null
  S.draggingJoint = null
  S.dragChanged.clear()
  renderStateUI()
  renderTargetUI()
  renderChatControls()
  renderCameras()
  startCameras()
  startStatePolling()
  requestAnimationFrame(() => {
    if (!S.active) return
    if (S.viewerReady) { try { S.viewer && S.viewer._resize() } catch { /* ignore */ } }
    else ensureViewer().catch(() => {})
  })
}

function hideHarness() {
  if (!S.active) return
  S.active = false
  stopStatePolling()
  stopCameraStreams()
  S.queue.length = 0 // 丢弃尚未执行的排队命令；在途请求允许完成
  S.draggingJoint = null
  S.dragChanged.clear()
  S.autoConnectDone = false
  updateCameraToolbar()
  renderStateUI()
}

function onTabsClick(e) {
  const btn = e.target && e.target.closest ? e.target.closest('button[data-view]') : null
  if (!btn) return
  const view = btn.dataset.view
  if (view === 'harness') {
    if (!S.active) showHarness()
  } else if (S.active) {
    hideHarness()
  }
}

/* =====================================================================
 * 事件绑定与初始化
 * ===================================================================== */
function bindEvents() {
  const view = $id('view-harness')
  if (!view) return

  /* 3D 视角按钮 / 重试 */
  view.querySelectorAll('[data-harness-view]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const name = btn.dataset.harnessView
      if (S.viewer && S.viewerReady) {
        try { S.viewer.setView(name) } catch { /* ignore */ }
      }
    })
  })
  const viewerRetry = $id('hViewerRetry')
  if (viewerRetry) viewerRetry.addEventListener('click', () => { S.viewerReady = false; ensureViewer() })

  /* 关节滑块：拖动只改本地目标（DOM 草稿），松手发送全部 6 关节 */
  for (let i = 0; i < 6; i++) {
    const sl = $id('hJoint' + i)
    if (!sl) continue
    sl.addEventListener('input', () => {
      const v = Number(sl.value)
      S.draggingJoint = i
      S.dragChanged.add(i)
      setText('hJointVal' + i, fmtRad(v))
      if (i === 5) {
        const gp = $id('hGripperPct')
        if (gp) gp.value = String(Math.round(gripperRadToPct(v)))
        updateTargetPoseReadout()
      }
    })
    sl.addEventListener('change', () => {
      const snapshot = readSliderValues()
      const changed = new Set(S.dragChanged)
      S.draggingJoint = null
      S.dragChanged.clear()
      if (!changed.size) return
      enqueue('发送关节目标', async () => {
        const block = motionBlockReason()
        if (block) throw new Error(block)
        const base = Array.isArray(S.target.joints) ? S.target.joints.slice(0, 6) : snapshot.slice()
        for (const idx of changed) base[idx] = snapshot[idx]
        const joints = base.map((v, i) => clamp(Number(v), JOINT_LIMITS[i][0], JOINT_LIMITS[i][1]))
        return await doCommand(joints, { label: '发送关节目标', successText: '已发送 6 关节目标（松开滑块）' })
      })
    })
  }
  const slSync = $id('hSlidersSync')
  if (slSync) slSync.addEventListener('click', handleSync)

  /* 手动控制：连接 / 安全 */
  const bind = (id, ev, fn) => { const el = $id(id); if (el) el.addEventListener(ev, fn) }
  bind('hConnectBtn', 'click', () => connectFollower())
  bind('hRetryBtn', 'click', () => connectFollower())
  bind('hUnlockBtn', 'click', unlockMotion)
  bind('hLockBtn', 'click', lockMotion)
  bind('hTorqueRestoreBtn', 'click', restoreTorque)
  bind('hTorqueReleaseBtn', 'click', releaseTorque)
  bind('hEstopBtn', 'click', doEstop)
  bind('hSyncBtn', 'click', handleSync)

  /* 位姿输入：只更新本地目标草稿，不直接发命令 */
  for (const id of POSE_INPUT_IDS) {
    bind(id, 'input', () => {
      S.targetDirty = true
      updateTargetPoseReadout()
      if (S.active) renderStateUI() // 立即刷新「目标位姿：已修改（未执行）」
    })
  }
  /* 夹爪百分比输入：与本地目标夹爪保持同一份数据（改输入即改目标，不发送；由命令按钮发送） */
  bind('hGripperPct', 'input', () => {
    applyGripperInputToTarget()
    updateTargetPoseReadout()
  })
  const gp = $id('hGripperPct')
  if (gp) gp.addEventListener('change', () => {
    const v = readNumInput('hGripperPct')
    if (Number.isFinite(v)) {
      gp.value = String(Math.round(clamp(v, 0, 100)))
      applyGripperInputToTarget()
    } else {
      renderTargetUI() // 非法/空输入：恢复为本地目标值
    }
    updateTargetPoseReadout()
  })
  bind('hMoveBtn', 'click', enqueueMoveToTarget)

  /* 方向移动 */
  for (const id of ['hDirUp', 'hDirFwd', 'hDirLeft', 'hDirDown', 'hDirBack', 'hDirRight']) {
    const btn = $id(id)
    if (!btn) continue
    btn.addEventListener('click', () => {
      const dir = btn.dataset.harnessDir
      const stepEl = $id('hDirStep')
      const step = Number(stepEl && stepEl.value) || 0.01
      // 点击时先做一次输入校验，错误立即提示；执行时以最新目标为准重新读取
      const parsed = readPoseInputs()
      if (!parsed.ok) { notify(parsed.error, 'err'); return }
      enqueueDirection(dir, step)
    })
  }

  /* 腕部旋转 / 夹爪 */
  bind('hWristLeft', 'click', () => enqueueWrist(-1))
  bind('hWristRight', 'click', () => enqueueWrist(1))
  bind('hGripperOpen', 'click', () => enqueueGripper(100, '夹爪张开 100%'))
  bind('hGripperClose', 'click', () => enqueueGripper(0, '夹爪闭合 0%'))
  bind('hGripperApply', 'click', () => {
    const v = readNumInput('hGripperPct')
    if (!Number.isFinite(v)) { notify('夹爪开合输入无效：须为 0–100 的数字', 'err'); return }
    enqueueGripper(clamp(v, 0, 100), '按输入开合夹爪')
  })

  /* 摄像头工具栏 */
  const camSelect = $id('hCamAdd')
  if (camSelect) camSelect.addEventListener('change', updateCameraToolbar)
  bind('hCamAddBtn', 'click', () => {
    const sel = $id('hCamAdd')
    if (sel && sel.value) addCamera(sel.value)
  })
  bind('hCamReloadBtn', 'click', reloadCameras)

  /* 对话 */
  bind('hChatSend', 'click', () => sendChat())
  bind('hChatClear', 'click', clearChat)
  const chatInput = $id('hChatInput')
  if (chatInput) {
    chatInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault()
        sendChat()
      }
    })
  }
  bind('hChatAttach', 'change', renderChatControls)
}

function init() {
  const view = $id('view-harness')
  if (!view) return // index.html 未加入 harness 结构时静默跳过，不影响现有页面
  // 记录所有控件的初始 title，禁用时临时替换为原因说明
  view.querySelectorAll('button, input, select, textarea').forEach((el) => {
    el.dataset.baseTitle = el.title || ''
  })
  bindEvents()
  saveCameras() // 首次加载即写入默认相机选择，后续关闭/添加在此基础上持久化
  updateCameraToolbar()
  setViewerUI('idle')
  updateTargetPoseReadout()
  renderStateUI()
  renderChatControls()
  const tabs = $id('tabs')
  if (tabs) tabs.addEventListener('click', onTabsClick)
  // 首屏默认不是 harness：仅当它已被设为 active 时才启动（正常不会发生）
  if (view.classList.contains('active')) showHarness()
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true })
else init()
