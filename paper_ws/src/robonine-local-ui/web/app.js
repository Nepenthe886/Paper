/* SO-ARM101 本地控制台 —— 前端（无构建，原生 ESM） */
import { ArmViewer } from '/viewer.js'
const $ = (s) => document.querySelector(s)
const $$ = (s) => [...document.querySelectorAll(s)]
const api = async (path, body) => {
  const res = await fetch(path, body === undefined ? {} : {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status))
  return data
}
/* ---------- 页面内确认弹窗（避免浏览器“阻止更多对话框”） ---------- */
function uiDialog({ title, text = '', input = null, required = null, okText = '确认' }) {
  return new Promise((resolve) => {
    const back = $('#uiModal'); const ok = $('#uiModalOk'); const cancel = $('#uiModalCancel'); const inp = $('#uiModalInput')
    $('#uiModalTitle').textContent = title
    $('#uiModalText').textContent = text
    ok.textContent = okText
    inp.hidden = input === null
    inp.placeholder = input || ''
    inp.value = ''
    back.hidden = false
    setTimeout(() => { if (input === null) ok.focus(); else inp.focus() }, 30)
    const close = (value) => {
      back.hidden = true
      ok.onclick = null; cancel.onclick = null; inp.onkeydown = null
      resolve(value)
    }
    ok.onclick = () => {
      if (required !== null && inp.value.trim() !== required) {
        $('#uiModalText').textContent = text + `\n\n⚠ 请输入 ${required} 才能继续`
        return
      }
      close(input === null ? true : inp.value.trim())
    }
    cancel.onclick = () => close(false)
    inp.onkeydown = (e) => { if (e.key === 'Enter') ok.onclick() }
  })
}

const logLines = []
let state = null
let lastStateAt = 0
let calJobId = null
let calJob = null
const MAX_LOGS = 800

/* ---------- 日志 ---------- */
function pushLog(line) {
  for (const l of String(line).split('\n')) {
    if (!l.trim()) continue
    logLines.push(`${new Date().toLocaleTimeString('zh-CN', { hour12: false })}  ${l}`)
  }
  if (logLines.length > MAX_LOGS) logLines.splice(0, logLines.length - MAX_LOGS)
  renderLogs()
}
function renderLogs() {
  const text = logLines.length ? logLines.join('\n') : '（暂无）'
  const full = $('#fullLog'); if (full) full.textContent = text
  const tele = $('#teleopTerminal')
  if (tele) {
    const recent = logLines.filter(l => /遥操作|teleop|急停|已生成/.test(l)).slice(-120)
    tele.textContent = recent.length ? recent.join('\n') : '（暂无）'
  }
  const term = $('#calTerminal')
  if (term && term.dataset.manual !== '1') {
    const recent = logLines.filter(l => /校准|calibrate|备份|backup/.test(l)).slice(-140)
    if (recent.length) term.textContent = recent.join('\n')
  }
}

/* ---------- 渲染 ---------- */
function render() {
  if (!state) return
  const mock = state.mock
  const badge = $('#modeBadge')
  badge.textContent = mock ? '模拟模式 MOCK' : '真实硬件 REAL'
  badge.className = 'badge ' + (mock ? 'mock' : 'real')
  $('#sbMode').textContent = '模式：' + (mock ? '模拟（无硬件安全演示）' : state.motionAllowed ? '真实硬件 · 运动已解锁' : '真实硬件 · 只读')
  const mb = $('#motionBadge'); const mt = $('#motionToggle')
  if (mb) {
    mb.textContent = mock ? '模拟' : state.motionAllowed ? '⚠ 运动已解锁' : '只读'
    mb.className = 'badge ' + (mock ? 'mock' : state.motionAllowed ? 'real' : '')
  }
  if (mt) mt.textContent = state.motionAllowed && !mock ? '锁定（恢复只读）' : (mock ? '模拟模式' : '解锁运动')
  $('#sbToolchain').textContent = state.toolchainOk ? '工具链已就绪' : '⚠ 未找到 STS32XX-Firmware'
  const sbB = $('#sbBuild'); if (sbB) sbB.textContent = state.build ? '版本 ' + state.build : ''
  $('#sbError').textContent = state.lastError ? '最后错误：' + state.lastError : ''
  for (const role of ['leader', 'follower']) {
    const r = state.roles[role]
    $('#dot' + cap(role)).classList.toggle('on', r.connected)
    const pill = $('#pill' + cap(role))
    pill.textContent = r.connected ? (r.motors.length ? r.motors.length + ' 舵机' : '已连接（0 舵机）') : '未连接'
    pill.className = 'pill' + (r.connected ? ' on' : (r.error ? ' err' : ''))
    $('#hint' + cap(role)).textContent = r.connected
      ? '端口：' + r.port + (r.firmware ? ' · 固件 ' + r.firmware.major + '.' + r.firmware.minor : '') + (r.motors.length ? ' · ID：' + r.motors.map(m => m.id).join(',') : ' · 检查供电/总线接线')
      : '稳定名：/dev/soarm101-' + role
  }
  $('#motorTable').innerHTML = motorRows()
  $('#statusUpdated').textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false })
  $('#lanUrls').innerHTML = (state.lanUrls || []).map(u => `<li>${esc(u)}</li>`).join('') || '<li>（无）</li>'
  const t = state.teleop
  const ts = $('#teleopState')
  ts.textContent = t.active ? (t.mode === 'mock' ? '运行中（模拟）' : '运行中') : '未运行'
  ts.className = 'pill' + (t.active ? ' on' : '')
  const fw = state.roles.follower.firmware
  const useLegacy = !state.mock && !(fw && fw.major === 9)
  const fwOk = state.mock ? true : (fw ? fw.major === 9 : true)
  const bothConnected = state.roles.leader.connected && state.roles.follower.connected
  const legacyBtn = $('#teleopLegacyStart'), officialBtn = $('#teleopStart')
  if (legacyBtn && officialBtn) {
    legacyBtn.hidden = !useLegacy
    officialBtn.hidden = Boolean(useLegacy)
    legacyBtn.disabled = t.active || !state.motionAllowed || !bothConnected
    legacyBtn.title = t.active ? '遥操作运行中'
      : (!state.motionAllowed ? '请先在右上角「解锁运动」'
        : (!bothConnected ? '需要 leader 和 follower 都已连接'
          : '开始前需先点「释放两臂力矩（leader + follower）」'))
  }
  if (!state.mock && !fw && bothConnected && !window.__fwTried) {
    window.__fwTried = true
    refreshFirmware('follower'); refreshFirmware('leader')
  }
  $('#teleopStart').disabled = t.active || !state.motionAllowed || !bothConnected || !fwOk
  if (!fwOk) $('#teleopStart').title = 'follower 固件 ' + fw.major + '.' + fw.minor + '：官方遥操作要求 v9'
  else if (!bothConnected) $('#teleopStart').title = '需要 leader 和 follower 都已连接'
  else if (!state.motionAllowed) $('#teleopStart').title = '请先在右上角「解锁运动」'
  else $('#teleopStart').title = ''
  $('#teleopStop').disabled = !t.active
  $('#teleopLockHint').textContent = state.motionAllowed
    ? '✅ 运动已解锁：确认已点「释放两臂力矩（leader + follower）」后再点「开始 Legacy 遥操作」。'
    : '🔒 只读模式：点击页面右上角「解锁运动」后可开启遥操作（请确保机械臂已固定）。'
  const fwHint = $('#teleopFwHint')
  const lv = state.roles.leader.avgVoltage, fv = state.roles.follower.avgVoltage
  const swapped = !state.mock && lv !== null && fv !== null && lv > 9 && fv < 8
  if (swapped) {
    const warn = document.getElementById('roleSwapWarning') || (() => { const el = document.createElement('p'); el.id = 'roleSwapWarning'; el.className = 'warn'; $('#view-teleop .card').prepend(el); return el })()
    warn.textContent = `⚠ 疑似 USB 主从接反：leader 平均电压 ${lv}V（应为 ~5V 主臂），follower ${fv}V（应为 ~12V 从臂）。请按 README 修正 udev 符号链接后再操作。`
  } else { document.getElementById('roleSwapWarning')?.remove() }
  if (fwHint) {
    if (state.mock) fwHint.textContent = '模拟模式：不涉及固件/串口。'
    else if (!fw) fwHint.textContent = '固件版本未知（读取失败）：默认使用 Legacy 原厂固件模式。'
    else if (fw.major === 9) fwHint.textContent = `follower 固件 v${fw.major}.${fw.minor} ✅ 支持官方遥操作`
    else fwHint.textContent = `follower 固件 v${fw.major}.${fw.minor} ⚠ 官方主从遥操作需要 v9 扩展固件（当前为原厂固件）。`
  }
  if ($('#calState')) renderCalJob()
  const lock = state.motionAllowed ? '' : '🔒 只读模式（真实硬件默认）：校准与遥操作被禁用'
  const sb = $('#sbLock'); if (sb) { sb.textContent = lock; sb.style.color = state.motionAllowed ? '' : '#ffb454' }
}
const cap = (s) => s[0].toUpperCase() + s.slice(1)
const esc = (s) => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))

function motorRows() {
  const rows = []
  for (const role of ['leader', 'follower']) {
    const r = state.roles[role]
    if (!r.connected) continue
    if (!r.motors.length) {
      rows.push(`<tr><td>${role}</td><td colspan="8" class="hint">已连接但未发现舵机（检查电源/3-pin 总线接线）</td></tr>`)
      continue
    }
    for (const m of r.motors) {
      if (m.error) { rows.push(`<tr><td>${role}</td><td>${m.id}</td><td colspan="7" class="hint">读取失败：${esc(m.error)}</td></tr>`); continue }
      const pos = Number(m.presentPosition ?? 0)
      const pct = Math.max(0, Math.min(100, (pos / 4095) * 100)).toFixed(1)
      const status = '0x' + Number(m.servoStatus ?? 0).toString(16).padStart(2, '0')
      rows.push(`<tr>
        <td>${role}</td><td>${m.id}</td><td>${m.firmwareMajor}.${m.firmwareMinor}</td>
        <td>${pos}${m.moving ? ' <span class="hint">▲</span>' : ''}</td>
        <td><div class="bar"><i style="width:${pct}%"></i></div></td>
        <td>${m.voltage ?? (m.presentVoltage / 10).toFixed(1)} V</td>
        <td>${m.presentTemperature ?? '-'} °C</td>
        <td>${status}</td><td>${m.moving ? '是' : '否'}</td>
      </tr>`)
    }
  }
  return rows.length ? rows.join('') : '<tr><td colspan="9" class="hint">尚未连接到舵机总线。先在上方「连接」页连接 leader/follower。</td></tr>'
}

function renderCalJob() {
  if (!$('#calState')) return
  const job = calJob && state.jobs.find(j => j.id === calJob.id)
  if (job) { calJob = { ...calJob, ...job } }
  const st = $('#calState')
  const steps = $$('#calSteps .step')
  const enterBtn = $('#calEnter')
  const startBtn = $('#calStart')
  const stopBtn = $('#calStop')
  steps.forEach(s => s.classList.remove('active', 'done'))
  if (!calJob) { st.textContent = '未开始'; st.className = 'pill'; enterBtn.disabled = true; startBtn.disabled = false; stopBtn.disabled = true; return }
  const status = calJob.status
  st.textContent = status === 'running' ? '进行中' : status === 'done' ? '已完成' : status === 'error' ? '失败' : '已取消'
  st.className = 'pill' + (status === 'running' ? ' on' : status === 'error' ? ' err' : '')
  const phase = calJob.phase || ''
  if (status === 'running') {
    if (/reference|step1/i.test(phase)) { steps[0].classList.add('active') }
    else if (/limits|step2/i.test(phase)) { steps[0].classList.add('done'); steps[1].classList.add('active') }
    else { steps[0].classList.add('active') }
  } else if (status === 'done') { steps.forEach(s => s.classList.add('done')) }
  enterBtn.disabled = status !== 'running'
  startBtn.disabled = status === 'running' || (state && !state.motionAllowed)
  stopBtn.disabled = status !== 'running'
}

/* ---------- SSE ---------- */
function connectEvents() {
  const es = new EventSource('/api/events')
  es.addEventListener('hello', (e) => { state = JSON.parse(e.data); render() })
  es.addEventListener('state', (e) => { state = JSON.parse(e.data); render() })
  es.addEventListener('log', (e) => { pushLog(JSON.parse(e.data).line) })
  es.addEventListener('job', (e) => {
    const job = JSON.parse(e.data)
    if (job.kind === 'calibrate') {
      if (calJob && calJob.id === job.id) calJob = job
      else if (job.status === 'running') { calJob = job; }
      if (job.status !== 'running') calJob = job
    }
    if (state) render()
  })
  es.onerror = () => { $('#sbError').textContent = 'SSE 连接中断，正在重连…'; setTimeout(() => { es.close(); connectEvents() }, 3000) }
}

window.addEventListener('error', (e) => {
  try {
    const el = document.getElementById('serviceWarn') || document.getElementById('sbError')
    if (el) { el.textContent = '页面脚本错误：' + (e.message || e.error); el.style.display = '' }
  } catch {}
})
window.addEventListener('unhandledrejection', (e) => {
  try {
    const el = document.getElementById('serviceWarn') || document.getElementById('sbError')
    if (el) { el.textContent = '页面异步错误：' + (e.reason?.message || e.reason); el.style.display = '' }
  } catch {}
})

/* ---------- 页面操作 ---------- */
async function refreshPorts() {
  try {
    const { ports, mock } = await api('/api/ports')
    for (const role of ['leader', 'follower']) {
      const sel = $('#port' + cap(role))
      const current = sel.value || (state?.roles?.[role]?.port) || ''
      sel.innerHTML = ports.map(p => {
        const hint = p.roleHint && p.roleHint !== role ? `（${p.roleHint}？）` : ''
        return `<option value="${esc(p.path)}">${esc(p.label || p.path)}${hint}</option>`
      }).join('') || '<option value="">（无可用端口）</option>'
      if (current && [...sel.options].some(o => o.value === current)) sel.value = current
    }
    $('#portsInfo').textContent = (mock ? '【模拟模式】端口为虚拟设备。' : '') + '可用端口：' + (ports.map(p => p.path).join('  ') || '无')
  } catch (e) { pushLog('端口刷新失败：' + e.message) }
}

let connBusy = null
async function doConnect(role) {
  if (connBusy) return
  const port = $('#port' + cap(role)).value
  if (!port) return alert('请选择串口')
  connBusy = role
  try {
    pushLog(`连接 ${role} → ${port}`)
    const res = await api('/api/connect', { role, port })
    if (!res.ids || res.ids.length === 0) {
      pushLog(`⚠ ${role} 串口已打开，但没有发现任何舵机：请检查机械臂电源开关和总线连接`)
      alert('串口已打开，但总线上没有发现舵机！\n请检查：\n1) 机械臂电源是否打开（从臂 12V、主臂 5V）\n2) 舵机总线插头是否插好\n3) 电源后重新点连接')
    } else {
      pushLog(`✅ ${role} 已连接，发现 ${res.ids.length} 个舵机`)
    }
    await refreshStateNow()
  } catch (e) {
    pushLog(`连接失败：${e.message}`); alert('连接失败：' + e.message)
    await refreshStateNow().catch(() => {})
  }
  finally { connBusy = null }
}
async function refreshStateNow() {
  state = await api('/api/state')
  render()
}
async function doDisconnect(role) {
  if (connBusy) return
  connBusy = role
  try { await api('/api/disconnect', { role }); await refreshStateNow() } catch (e) { pushLog(e.message) }
  finally { connBusy = null }
}
async function doBackup(role) {
  try { await api('/api/backup', { role }); $('#view-status') && null } catch (e) { alert('备份失败：' + e.message) }
}
async function startCalibration() {
  const role = $('#calRole').value
  const ids = $('#calIds').value.trim().split(/[,\s]+/).filter(Boolean).map(Number).filter(n => Number.isFinite(n))
  $('#calTerminal').dataset.manual = '1'
  try {
    const { job } = await api('/api/calibrate/start', { role, ids })
    calJob = job; pushLog(`校准任务已开始：${job.id}`); renderCalJob()
  } catch (e) { pushLog('校准启动失败：' + e.message); alert(e.message) }
}
async function calEnter() {
  if (!calJob) return
  try { await api('/api/job/input', { jobId: calJob.id, text: '' }) } catch (e) { pushLog('输入失败：' + e.message) }
}
async function calStop() {
  if (!calJob) return
  try { await api('/api/job/stop', { jobId: calJob.id }) } catch (e) { pushLog(e.message) }
}
async function teleopStart() {
  if (!confirm('将从臂会立即跟随主臂运动！确认机械臂已固定、周围安全？')) return
  try { await api('/api/teleop/start'); pushLog('遥操作已启动') } catch (e) { alert('启动失败：' + e.message) }
}
async function teleopStop() { try { await api('/api/teleop/stop') } catch (e) { pushLog(e.message) } }
async function estop() {
  // 急停绝不弹确认框（浏览器可能拦截弹窗导致急停被取消）
  const el = $('#teleopTorqueHint') || $('#limitsHint')
  try {
    const r = await api('/api/estop', {}, { timeoutMs: 5000 })
    pushLog('⚠ 已执行急停')
    const bad = Object.entries(r.torqueOff || {}).filter(([, v]) => Array.isArray(v) && v.length).map(([k, v]) => k + ':M' + v.join(',')).join('；')
    if (el) el.textContent = bad ? '⚠ 急停已执行，但部分力矩未关闭：' + bad : '✅ 急停已执行：两臂力矩已断开'
    if (r.errors?.length) pushLog('急停异常: ' + r.errors.join('；'))
  } catch (e) {
    const msg = e.name === 'AbortError' ? '控制服务无响应（可能被挂起）' : e.message
    if (el) el.textContent = '❌ 急停失败：' + msg + '——请立即手动断开电源！'
    alert('急停失败：' + msg + '\n请立即手动断开机械臂电源！')
  }
}



/* ---------- 关节限位标定 ---------- */
let limitsTimer = null
let limitsPreviewData = null
const limitsRoleEl = () => ($('#limitsRole')?.value || 'follower')

async function limitsRefresh() {
  try {
    const st = await api('/api/limits/status?role=' + limitsRoleEl())
    const box = $('#limitsTable')
    if (!st.hasSession) { if (box) box.innerHTML = '<p class="hint">还没有开始。</p>'; return st }
    const rows = st.rows.map(r => `<tr><td>M${r.id}</td><td>${r.current}</td><td>${r.min}</td><td>${r.max}</td><td>${r.span}${r.span < 64 ? ' ⚠ 太小' : ''}</td></tr>`).join('')
    if (box) box.innerHTML = `<table class="cal"><thead><tr><th>电机</th><th>当前</th><th>最小</th><th>最大</th><th>行程</th></tr></thead><tbody>${rows}</tbody></table>
      <p class="hint">采样 ${st.samples} 次${st.recording ? ' · 记录中…' : ''}${st.lastError ? ' · 错误: ' + st.lastError : ''}</p>`
    const pill = $('#limitsState'); if (pill) { pill.textContent = st.recording ? '记录中' : '已停止'; pill.className = 'pill' + (st.recording ? ' on' : '') }
    return st
  } catch (e) { return null }
}
function limitsStartPoll() {
  if (limitsTimer) return
  limitsTimer = setInterval(() => { if ($('#view-limits')?.classList.contains('active')) limitsRefresh() }, 500)
}
async function limitsStartRecord() {
  try {
    await api('/api/limits/start', { role: limitsRoleEl() })
    limitsPreviewData = null; $('#limitsApply').disabled = true
    $('#limitsPreviewBox').innerHTML = '<p class="hint">记录中…请缓慢扫动各关节。</p>'
    limitsStartPoll(); await limitsRefresh()
    pushLog('[限位] 开始记录 ' + limitsRoleEl())
  } catch (e) { alert('开始失败：' + e.message) }
}
async function limitsReleaseTorque() {
  try { const r = await api('/api/torque/release', { role: limitsRoleEl() }); pushLog(`[限位] 已释放 ${limitsRoleEl()} 力矩`); alert(r.stillOn?.length ? '部分电机力矩未关闭：M' + r.stillOn.join(',') : '力矩已释放，可以手动摆臂了。') }
  catch (e) { alert('释放失败：' + e.message) }
}
async function limitsPreviewFn() {
  try {
    limitsPreviewData = await api('/api/limits/preview', { role: limitsRoleEl() })
    const rows = limitsPreviewData.rows.map(r => {
      const method = r.eepromWritable ? 'EEPROM' : (r.crossing ? '软件限位（跨编码器零点）' : '仅软件限位')
      return `<tr><td>M${r.id}</td><td>${r.label}</td><td>${r.measuredMin}</td><td>${r.measuredMax}</td><td>${r.span}</td><td>${r.center}</td><td>${method}</td></tr>`
    }).join('')
    const hasSoft = limitsPreviewData.rows.some(r => !r.eepromWritable)
    $('#limitsPreviewBox').innerHTML = `<table class="cal"><thead><tr><th>电机</th><th>关节</th><th>测量最小</th><th>测量最大</th><th>行程</th><th>中心</th><th>写入方式</th></tr></thead><tbody>${rows}</tbody></table>
      <p class="hint">不跨零点的关节写入 EEPROM 限位；跨零点的关节（如 M2/M3/M4）会保存为<b>软件限位</b>（中心+半程），由 Legacy 遥操作执行绕圈安全的钳制，不需要重做偏移校准。${hasSoft ? '本次有跨圈关节。' : ''}写入后掉电保存，已有设置备份可回滚。</p>`
    $('#limitsApply').disabled = false
  } catch (e) { alert('预览失败：' + e.message) }
}
async function limitsApplyFn() {
  if (!state?.motionAllowed) return alert('当前只读：请先点右上角「解锁运动」再写入。')
  const ok = await uiDialog({ title: '写入关节限位', text: '将把限位写入 ' + limitsRoleEl() + ' 的 6 个舵机 EEPROM（写入不运动）。', input: '输入 APPLY 确认', required: 'APPLY', okText: '写入' })
  if (!ok) return
  try {
    const r = await api('/api/limits/apply', { role: limitsRoleEl(), confirm: 'APPLY' })
    pushLog('[限位] 已写入并校验')
    alert('限位已写入并校验完成。')
    limitsPreviewData = null; $('#limitsApply').disabled = true
  } catch (e) { alert('写入失败：' + e.message) }
}
async function limitsResetFn() {
  try { await api('/api/limits/reset', { role: limitsRoleEl() }); limitsPreviewData = null; $('#limitsApply').disabled = true; $('#limitsTable').innerHTML = '<p class="hint">还没有开始。</p>'; $('#limitsPreviewBox').innerHTML = '<p class="hint">扫完后点「停止并预览」。</p>' } catch (e) { alert(e.message) }
}
/* ---------- URDF 手势校准 ---------- */
let armViewer = null
let calPlan = null
let calRole = 'follower'
let calIndex = 0
let calCaptured = new Set()
let calComputed = null
let calBusy = false
let calAngles = null
// 滑块/数值统一用 leader 的关节量程（两臂显示同一套参考数值）
const JOINT_LIMITS = {
  follower: { shoulder_pan: [-1.92, 1.92], shoulder_lift: [-1.745, 1.745], elbow_flex: [-1.69, 1.69], wrist_flex: [-1.658, 1.658], wrist_roll: [-2.744, 2.841], gripper: [0, 0.785] },
  leader:   { shoulder_pan: [-1.92, 1.92], shoulder_lift: [-1.745, 1.745], elbow_flex: [-1.69, 1.69], wrist_flex: [-1.658, 1.658], wrist_roll: [-2.744, 2.841], gripper: [0, 0.785] },
}
// follower 的 URDF 夹爪关节量程与 leader 不同（0 只是半开），显示时做换算：
// leader 空间 0(闭合)..0.785(张开) → follower URDF -0.1745(闭合)..1.745(张开)
const FOLLOWER_GRIPPER_CLOSED = -0.1745
const FOLLOWER_GRIPPER_OPEN = 1.745
const LEADER_GRIPPER_OPEN = 0.785
function toViewerAngles(role, angles) {
  const out = { ...angles }
  if (role === 'follower' && Number.isFinite(out.gripper)) {
    const t = Math.max(0, Math.min(1, out.gripper / LEADER_GRIPPER_OPEN))
    out.gripper = FOLLOWER_GRIPPER_CLOSED + t * (FOLLOWER_GRIPPER_OPEN - FOLLOWER_GRIPPER_CLOSED)
  }
  return out
}
const poseKey = (role) => 'soarm101.displayPose.v2.' + role
function defaultAngles(role) {
  try { const saved = JSON.parse(localStorage.getItem(poseKey(role))); if (saved && typeof saved === 'object') return saved } catch {}
  const base = { ...(calPlan?.gestures?.[0]?.angles ?? calPlan?.anglesByRole?.[role] ?? {}) }
  base.gripper = 0   // leader 空间：0 = 闭合（follower 渲染时换算）
  return base
}
function applyAngles(angles, { animate = false } = {}) {
  calAngles = { ...angles }
  if (armViewer) armViewer.setPose(toViewerAngles(calRole, calAngles), { animate })
  renderJointSliders()
}
function renderJointSliders() {
  const box = $('#urdfSliders')
  if (!box || !calPlan || !calAngles) return
  const limits = JOINT_LIMITS[calRole] || JOINT_LIMITS.follower
  box.innerHTML = calPlan.joints.map(j => {
    const [lo, hi] = limits[j.name] || [-3.2, 3.2]
    const v = calAngles[j.name] ?? 0
    return `<div class="joint-row">
      <label>${j.label}</label>
      <input type="range" data-joint="${j.name}" min="${lo}" max="${hi}" step="0.01" value="${v}">
      <span class="val" data-val="${j.name}">${Number(v).toFixed(2)}</span>
    </div>`
  }).join('')
  $$('#urdfSliders input[type=range]').forEach(inp => inp.addEventListener('input', () => {
    const name = inp.dataset.joint
    calAngles[name] = Number(inp.value)
    const valEl = $(`#urdfSliders .val[data-val="${name}"]`)
    if (valEl) valEl.textContent = Number(inp.value).toFixed(2)
    if (armViewer) armViewer.setPose(toViewerAngles(calRole, calAngles), { animate: false })
  }))
}

async function ensureViewer() {
  if (!$('#urdfCanvas')) return
  if (!calPlan) {
    try { calPlan = await api('/api/calibration/plan') } catch (e) { pushLog('校准计划加载失败: ' + e.message); return }
    $('#urdfProgress').textContent = `0/${calPlan.gestures.length}`
  }
  if (!armViewer) {
    const canvas = $('#urdfCanvas')
    if (!canvas.clientWidth) return
    armViewer = new ArmViewer(canvas)
    armViewer._resize()
  }
  const modelUrl = calPlan.models[calRole]
  if (armViewer.robot === null || armViewer._loadedUrl !== modelUrl) {
    try { await armViewer.load(modelUrl); armViewer._loadedUrl = modelUrl; }
    catch (e) { pushLog('URDF 加载失败: ' + e.message); $('#urdfGestureText').textContent = 'URDF 加载失败: ' + e.message; return }
  }
  calAngles = defaultAngles(calRole)
  renderCalGestures()
  selectGesture(calIndex, { snap: true, keepAngles: true })
}

function renderCalGestures() {
  if (!calPlan) return
  const wrap = $('#urdfGestures')
  wrap.innerHTML = calPlan.gestures.map((g, i) => {
    const done = calCaptured.has(g.id)
    return `<div class="g-item ${i === calIndex ? 'active' : ''} ${done ? 'done' : ''}" data-gesture="${i}">
      <div class="num">${done ? '✓' : i + 1}</div>
      <div><div class="t">${g.name}</div><div class="d">${g.hint}</div></div>
      ${done ? '<div class="badge2">已采集</div>' : ''}
    </div>`
  }).join('')
  $$('#urdfGestures .g-item').forEach(el => el.addEventListener('click', () => selectGesture(Number(el.dataset.gesture))))
  updateCalButtons()
}

function selectGesture(i, { snap = true, keepAngles = false } = {}) {
  if (!calPlan || calBusy) return
  calIndex = Math.max(0, Math.min(calPlan.gestures.length - 1, i))
  renderCalGestures()
  const g = calPlan.gestures[calIndex]
  const done = calCaptured.has(g.id)
  if (!keepAngles) calAngles = defaultAngles(calRole)
  $('#urdfGestureText').textContent = `${calIndex + 1}/${calPlan.gestures.length} · ${g.name} — ${g.hint}（${done ? '已采集，可重新采集覆盖' : '未采集'}）`
  if (armViewer) armViewer.setPose(toViewerAngles(calRole, calAngles), { animate: !snap })
  renderJointSliders()
}

function updateCalButtons() {
  if (!$('#urdfApply')) return
  const g0 = calPlan?.gestures?.[0]
  const canCompute = Boolean(calPlan) && Boolean(g0) && calCaptured.has(g0.id)
  $('#urdfCapture').disabled = calBusy
  $('#urdfCompute').disabled = !canCompute || calBusy
  $('#urdfApply').disabled = !(calComputed?.ready) || calBusy
  $('#urdfApply').title = (state?.motionAllowed ? '' : '需先在右上角「解锁运动」')
  const info = $('#urdfStepsInfo')
  if (info) {
    const cap = calCaptured.size > 0 ? '✅' : '❌'
    const comp = calComputed?.ready ? '✅' : '❌'
    const perm = state?.mock ? '模拟' : state?.motionAllowed ? '✅ 已解锁' : '❌ 只读（点右上角解锁）'
    info.textContent = `步骤状态：采集 ${cap} · 计算 ${comp} · 运动权限 ${perm}`
  }
  $('#urdfProgress').textContent = `${calCaptured.size}/${calPlan ? calPlan.gestures.length : 0}`
  if (calPlan) {
    const el = $('#urdfMissing')
    const g0 = calPlan.gestures[0]
    if (el) el.textContent = calCaptured.has(g0.id) ? '已采集参考姿态 ✅ 可以计算偏移' : '⚠ 请先保存参考姿态'
  }
  $('#urdfRolePill').textContent = calRole + (calPlan?.mock ? ' · MOCK' : '')
}

async function calCaptureCurrent() {
  if (!calPlan) return
  const g = calPlan.gestures[calIndex]
  calBusy = true; updateCalButtons()
  try {
    const res = await api('/api/calibration/capture', { role: calRole, gestureId: g.id })
    const wasDone = calCaptured.has(g.id)
    calCaptured.add(g.id)
    pushLog(`[手势校准] ${wasDone ? '已重新采集并覆盖' : '已采集'}「${g.name}」`)
    pushLog('已保存 S 形折叠姿态，可以点「计算偏移」了（可重复保存覆盖）')
  } catch (e) { alert('采集失败：' + e.message) }
  finally { calBusy = false; renderCalGestures(); }
}

async function calCompute() {
  calBusy = true; updateCalButtons()
  try {
    calComputed = await api('/api/calibration/compute', { role: calRole })
    pushLog('[手势校准] 偏移计算完成（未写入）')
    renderCalResult()
  } catch (e) { alert('计算失败：' + e.message) }
  finally { calBusy = false; updateCalButtons() }
}

function renderCalResult() {
  const box = $('#urdfResult')
  if (!calComputed) { box.innerHTML = ''; return }
  const rows = calComputed.joints.map(j => `<tr>
      <td>M${j.servoId}</td><td>${j.label}</td><td>${j.reportedRef}</td>
      <td>${j.oldCorrection}</td><td><b>${j.newCorrection}</b></td></tr>`).join('')
  box.innerHTML = `<table class="cal"><thead><tr><th>电机</th><th>关节</th><th>折叠姿态读数</th><th>原偏移</th><th>新偏移</th></tr></thead><tbody>${rows}</tbody></table>
    <p class="hint">写入后，保持在 S 形折叠姿态时各舵机应读回 <b>2048</b>。</p>`
}

async function calApply() {
  if (!calComputed?.ready) return alert('请先完成「保存参考姿态」和「计算偏移」')
  if (!state?.motionAllowed) {
    return alert('当前是只读模式：请先点右上角「解锁运动」（需要输入 UNLOCK 确认），再回来写入。')
  }
  const typed = await uiDialog({
    title: '写入电机 EEPROM',
    text: '将把归零偏移写入 6 个舵机的 EEPROM（不会让机械臂运动）。\n确认现场安全、机械臂已扶稳/固定。',
    input: '输入 APPLY 确认', required: 'APPLY', okText: '写入',
  })
  if (!typed) return
  calBusy = true; updateCalButtons()
  try {
    const res = await api('/api/calibration/apply', { role: calRole, confirm: 'APPLY' })
    pushLog('[校准] 偏移已写入并校验')
    try {
      const v = await api('/api/calibration/verify', { role: calRole })
      const dev = v.rows.map(r => `M${r.servoId}=${r.position}(${r.delta >= 0 ? '+' : ''}${r.delta})`).join(' ')
      $('#urdfResult').innerHTML += `<p class="hint">当前读数（保持参考零位时应≈2048）：${dev}</p>`
    } catch {}
    alert('校准完成：偏移已写入电机 EEPROM。保持参考位姿时读回应≈2048。')
  } catch (e) { alert('写入失败：' + e.message) }
  finally { calBusy = false; updateCalButtons() }
}

function calReset() {
  calCaptured = new Set(); calComputed = null; calIndex = 0
  api('/api/calibration/reset', { role: calRole }).catch(() => {})
  $('#urdfResult').innerHTML = ''
  renderCalGestures()
  if (calPlan && armViewer) armViewer.setPose(toViewerAngles(calRole, defaultAngles(calRole)), { animate: false })
  selectGesture(0)
}

async function switchCalRole(role) {
  calRole = role
  calCaptured = new Set(); calComputed = null; calIndex = 0
  $('#urdfResult').innerHTML = ''
  await ensureViewer()
  calAngles = defaultAngles(calRole)
  renderCalGestures(); selectGesture(0, { snap: true, keepAngles: true })
}



/* ---------- 逐关节端点标定 ---------- */
let epTimer = null
let epData = null
const epRoleEl = () => ($('#epRole')?.value || 'follower')

async function epRefresh() {
  try {
    const d = await api('/api/endpoint/state?role=' + epRoleEl())
    epData = d
    renderEndpoint()
  } catch (e) { const el = $('#epLive'); if (el) el.textContent = '状态读取失败：' + e.message }
}
function epStartPoll() {
  if (epTimer) return
  epTimer = setInterval(() => { if ($('#view-endpoint')?.classList.contains('active')) epRefresh() }, 300)
}
function renderEndpoint() {
  const d = epData
  const st = $('#epState'); const live = $('#epLive'); const prog = $('#epProgress'); const res = $('#epResult'); const apply = $('#epApply')
  if (!st) return
  if (!d || (!d.active && !d.done)) {
    st.textContent = '未开始'; st.className = 'pill'
    if (prog) prog.innerHTML = '<p class="hint">未开始。</p>'
    if (live) live.textContent = ''
    if (apply) apply.disabled = true
    return
  }
  st.textContent = d.done ? '已记录，待写入' : '记录中（全部关节已松开）'
  st.className = 'pill' + (d.done ? ' on' : '')
  const rows = d.rows || []
  const table = rows.map(r => {
    const state = d.done ? '✅ 已记录' : (r.enough ? '✅ 行程足够' : '⏳ 还需再推两端')
    return `<tr${(!d.done && !r.enough) ? ' style="color:#f0a742"' : ''}><td>M${r.id}</td><td>${state}</td><td>${r.current ?? '-'}</td><td>${r.min ?? '-'}</td><td>${r.max ?? '-'}</td><td>${r.span ?? '-'}</td></tr>`
  }).join('')
  if (prog) prog.innerHTML = `<table class="cal"><thead><tr><th>电机</th><th>状态</th><th>当前</th><th>最小</th><th>最大</th><th>行程</th></tr></thead><tbody>${table}</tbody></table>
    <p class="hint">采样 ${d.samples ?? 0} 次${d.done ? ' · 全部完成，当前姿态已锁住' : (d.allEnough ? ' · 全部关节行程足够，可以点「完成记录并预览」' : ' · 请继续把未达标的关节推到两端（可同时移动其他关节）')}</p>`
  if (live && !d.done) live.textContent = d.allEnough
    ? '✅ 6 个关节行程都够了：点「完成记录并预览」。'
    : '全部关节已松开：逐个把关节推到两端机械限位（端点停 1 秒）；可同时移动其他关节以到达真正极限。'
  else if (live) live.textContent = '全部关节已记录并锁住当前姿态：检查结果，确认后点「应用端点标定」。'
  if (d.preview && d.preview.joints) {
    const p = d.preview.joints
    const r2 = (d.order || []).map(id => p[id]).filter(Boolean).map(j => `<tr><td>M${j.id}</td><td>[${j.lower}, ${j.upper}]</td><td>${j.span}</td><td>${j.scale}</td><td>${j.expectedScale}</td><td>${j.sign > 0 ? '+1' : '-1'}${j.weakDirection ? '（默认）' : ''}</td><td>${j.referenceResidualDeg}°</td><td>${j.oldCorr} → <b>${j.newCorr}</b></td><td>${j.eepromMin}–${j.eepromMax}</td></tr>`).join('')
    if (res) res.innerHTML = `<table class="cal"><thead><tr><th>电机</th><th>URDF量程(rad)</th><th>实测行程(计数)</th><th>比例(计数/rad)</th><th>理论值</th><th>方向</th><th>参考残差</th><th>偏移 旧→新</th><th>新 EEPROM 限位</th></tr></thead><tbody>${r2}</tbody></table>
      <p class="hint">比例应接近 651.9；参考残差反映原手摆参考姿态的误差（单位度）。方向为"计数增加 = URDF 正方向"的符号（+1 表示一致）；M1/M4/M5 参考角接近中点，方向按默认 +1。写入后建议在两端限位核对读数。</p>`
    if (apply) apply.disabled = false
  } else {
    if (res) res.innerHTML = '<p class="hint">6 个关节行程都足够后，点「完成记录并预览」。</p>'
    if (apply) apply.disabled = true
  }
}
async function epUnlock() {
  try {
    const typed = await uiDialog({ title: '解锁运动权限', text: '端点标定需要释放/使能力矩和写 EEPROM。', input: '输入 UNLOCK 确认', required: 'UNLOCK', okText: '解锁' })
    if (!typed) return
    await api('/api/safety/unlock', { confirm: 'UNLOCK' })
    state = await api('/api/state'); render()
  } catch (e) { alert(e.message) }
}
async function epStart() {
  try {
    const d = await api('/api/endpoint/start', { role: epRoleEl() })
    epData = d; epStartPoll(); renderEndpoint()
  } catch (e) { alert('开始失败：' + e.message) }
}
async function epNext() {
  try {
    const d = await api('/api/endpoint/next', { role: epRoleEl() })
    epData = d; renderEndpoint()
  } catch (e) { alert(e.message) }
}
async function epRetry() {
  try { epData = await api('/api/endpoint/retry', { role: epRoleEl() }); renderEndpoint() } catch (e) { alert(e.message) }
}
async function epCancel() {
  try { await api('/api/endpoint/cancel', { role: epRoleEl() }); pushLog('[端点] 已取消，当前姿态已锁住'); epData = null; renderEndpoint(); await refreshStateNow() } catch (e) { alert(e.message) }
}
async function epApply() {
  if (!state?.motionAllowed) return alert('请先点「解锁运动」')
  const ok = await uiDialog({ title: '应用端点标定', text: '将按 URDF 限位反算的零点/方向/比例写入偏移与限位 EEPROM。\n写入前会释放全部力矩（请先扶住机械臂）。', input: '输入 APPLY 确认', required: 'APPLY', okText: '写入' })
  if (!ok) return
  try {
    const d = await api('/api/endpoint/apply', { role: epRoleEl(), confirm: 'APPLY' })
    pushLog('[端点] 标定已写入 ' + epRoleEl())
    const rows = d.rows.map(r => `<tr><td>M${r.id}</td><td>${r.oldCorr} → ${r.newCorr}</td><td>${r.eepromMin}–${r.eepromMax}</td><td>${r.scale}</td><td>${r.sign > 0 ? '+1' : '-1'}</td><td>${r.referenceResidualDeg}°</td></tr>`).join('')
    $('#epResult').innerHTML = `<p>✅ 已写入并校验（两臂力矩已释放，请扶住；需要保持请点「恢复两臂力矩」）。</p>
      <table class="cal"><thead><tr><th>电机</th><th>偏移</th><th>新限位</th><th>比例</th><th>方向</th><th>参考残差</th></tr></thead><tbody>${rows}</tbody></table>`
    epData = null; $('#epApply').disabled = true; $('#epState').textContent = '已应用'; $('#epState').className = 'pill on'
  } catch (e) { alert('写入失败：' + e.message) }
}

/* ---------- 相机（显示 / 抓帧 / 棋盘格标定） ---------- */
let cameraData = null
function cameraStreamUrl(undistort) {
  return '/api/camera/stream?undistort=' + (undistort ? '1' : '0') + '&t=' + Date.now()
}
async function loadCameraInfo(force = false) {
  try {
    const data = await api('/api/camera/info')
    cameraData = data
    const frames = data.frames || []
    const el = $('#cameraInfo')
    if (el) {
      el.textContent = data.device
        ? `设备：${data.device}  ·  ${data.width}×${data.height} @ ${Math.round(data.fps)}fps  ·  标定帧 ${frames.length} 张`
        : '未找到可用相机（检查 USB 连接）'
    }
    const cnt = $('#cameraFrameCount'); if (cnt) cnt.textContent = '标定帧：' + frames.length
    const last = frames[frames.length - 1]
    const thumb = $('#cameraLastFrame')
    if (thumb) {
      if (last) { thumb.src = '/api/camera/frame/' + encodeURIComponent(last) + '?t=' + Date.now(); thumb.style.display = '' }
      else thumb.style.display = 'none'
    }
    const st = $('#cameraState')
    if (st) { st.textContent = data.device ? '已连接' : '未连接'; st.className = 'pill' + (data.device ? ' on' : ' err') }
  } catch (e) { pushLog('相机信息读取失败: ' + e.message) }
}
function openCameraStream() {
  const img = $('#cameraStream')
  if (!img) return
  const undistort = Boolean($('#cameraUndistort')?.checked)
  img.src = cameraStreamUrl(undistort)
  const st = $('#cameraState'); if (st) { st.textContent = '画面中'; st.className = 'pill on' }
}
function drawChessboard() {
  const board = $('#cbBoard')?.value || 'charuco'
  const hint = $('#cbPatternHint')
  if (hint) hint.textContent = board === 'charuco'
    ? '使用已打印的 lab ChArUco 板（8×5、方格 35mm、marker 26mm）'
    : '普通棋盘格：内角点 = 列×行，用屏幕显示或打印均可'
  const canvas = $('#cbPattern'); if (!canvas) return
  const cols = Math.max(3, Math.min(20, Number($('#cbCols')?.value) || 9))
  const rows = Math.max(3, Math.min(20, Number($('#cbRows')?.value) || 6))
  const sqCols = cols + 1, sqRows = rows + 1
  const cell = Math.floor(Math.min(canvas.width / sqCols, canvas.height / sqRows))
  const w = cell * sqCols, h = cell * sqRows
  const g = canvas.getContext('2d')
  g.fillStyle = '#ffffff'; g.fillRect(0, 0, canvas.width, canvas.height)
  const ox = Math.floor((canvas.width - w) / 2), oy = Math.floor((canvas.height - h) / 2)
  for (let r = 0; r < sqRows; r++) for (let c = 0; c < sqCols; c++) {
    g.fillStyle = (r + c) % 2 ? '#000000' : '#ffffff'
    g.fillRect(ox + c * cell, oy + r * cell, cell, cell)
  }
  g.strokeStyle = '#888'; g.strokeRect(ox, oy, w, h)
}
async function cameraSnapshot() {
  try {
    const d = await api('/api/camera/snapshot', {})
    pushLog(`[相机] 已抓拍 ${d.name}（共 ${d.count} 帧）`)
    await loadCameraInfo()
  } catch (e) { alert('抓拍失败：' + e.message) }
}
async function cameraCalibrate() {
  const board = $('#cbBoard')?.value || 'charuco'
  const cols = Number($('#cbCols')?.value) || (board === 'charuco' ? 8 : 9)
  const rows = Number($('#cbRows')?.value) || (board === 'charuco' ? 5 : 6)
  const square = Number($('#cbSquare')?.value) || (board === 'charuco' ? 35 : 25)
  const marker = Number($('#cbMarker')?.value) || 26
  const dict = $('#cbDict')?.value || 'DICT_4X4_50'
  const box = $('#cameraCalibResult')
  try {
    const d = await api('/api/camera/calibrate', { board, cols, rows, square, marker, dict, minFrames: 6 })
    const m = d.camera_matrix
    box.innerHTML = `<p>✅ 标定完成（${d.board}${d.dictionary ? ' / ' + d.dictionary : ''}）：RMS 误差 <b>${d.rms.toFixed(2)}</b> px，使用 ${d.used_frames.length}/${d.total_frames} 帧</p>
      <p>fx=${m[0][0].toFixed(1)} fy=${m[1][1].toFixed(1)} cx=${m[0][2].toFixed(1)} cy=${m[1][2].toFixed(1)}</p>
      <p>畸变系数：${d.dist_coeffs.map(x => x.toFixed(3)).join(', ')}</p>
      <p class="hint">勾选「显示矫正后画面」可查看去畸变效果。</p>`
    const st = $('#cameraCalibState'); if (st) { st.textContent = '已标定'; st.className = 'pill on' }
    pushLog(`[相机] 标定完成 RMS=${d.rms.toFixed(2)}`)
  } catch (e) { box.textContent = '❌ 标定失败：' + e.message }
}
async function cameraClearFrames() {
  if (!confirm('清空所有标定帧？')) return
  try { await api('/api/camera/frames/clear', {}); await loadCameraInfo(); const box = $('#cameraCalibResult'); if (box) box.textContent = '' }
  catch (e) { alert(e.message) }
}

/* ---------- 事件绑定 ---------- */
$$('#tabs button').forEach(btn => btn.addEventListener('click', () => {
  $$('#tabs button').forEach(b => b.classList.remove('active'))
  btn.classList.add('active')
  $$('.view').forEach(v => v.classList.remove('active'))
  $('#view-' + btn.dataset.view).classList.add('active')
  if (btn.dataset.view === 'urdfcal') setTimeout(() => ensureViewer(), 30)
  if (btn.dataset.view === 'connect') refreshPorts()
  if (btn.dataset.view === 'camera') { loadCameraInfo(true); drawChessboard(); setTimeout(openCameraStream, 50) }
  if (btn.dataset.view === 'endpoint') { epStartPoll(); epRefresh() }
}))
$$('[data-connect]').forEach(b => b.addEventListener('click', () => doConnect(b.dataset.connect)))
$$('[data-disconnect]').forEach(b => b.addEventListener('click', () => doDisconnect(b.dataset.disconnect)))
$$('[data-backup]').forEach(b => b.addEventListener('click', () => doBackup(b.dataset.backup)))
if ($('#refreshPorts')) $('#refreshPorts').addEventListener('click', refreshPorts)
if ($('#calStart')) $('#calStart').addEventListener('click', startCalibration)
if ($('#calEnter')) $('#calEnter').addEventListener('click', calEnter)
if ($('#calStop')) $('#calStop').addEventListener('click', calStop)
if ($('#teleopStart')) $('#teleopStart').addEventListener('click', teleopStart)
if ($('#teleopStop')) $('#teleopStop').addEventListener('click', teleopStop)
if ($('#estopTop')) $('#estopTop').addEventListener('click', estop)
if ($('#estopMain')) $('#estopMain').addEventListener('click', estop)
if ($('#estopTeleop')) $('#estopTeleop').addEventListener('click', estop)
if ($('#clearLogs')) $('#clearLogs').addEventListener('click', () => { logLines.length = 0; renderLogs() })
$$('[data-view]').filter(b => ['side','iso','top'].includes(b.dataset.view)).forEach(b => b.addEventListener('click', () => { if (armViewer) armViewer.setView(b.dataset.view) }))
if ($('#urdfSavePose')) $('#urdfSavePose').addEventListener('click', () => {
  if (!calAngles) return
  localStorage.setItem(poseKey(calRole), JSON.stringify(calAngles))
  pushLog(`已保存 ${calRole} 的显示参考姿态`)
})
if ($('#urdfResetPose')) $('#urdfResetPose').addEventListener('click', () => {
  localStorage.removeItem(poseKey(calRole))
  applyAngles(defaultAngles(calRole))
})
if ($('#epUnlock')) $('#epUnlock').addEventListener('click', epUnlock)
if ($('#epStart')) $('#epStart').addEventListener('click', epStart)
if ($('#epNext')) $('#epNext').addEventListener('click', epNext)
if ($('#epRetry')) $('#epRetry').addEventListener('click', epRetry)
if ($('#epCancel')) $('#epCancel').addEventListener('click', epCancel)
if ($('#epApply')) $('#epApply').addEventListener('click', epApply)
if ($('#epRole')) $('#epRole').addEventListener('change', () => { epData = null; epRefresh(); renderEndpoint() })
if ($('#cameraSnap')) $('#cameraSnap').addEventListener('click', cameraSnapshot)
if ($('#cameraReopen')) $('#cameraReopen').addEventListener('click', () => openCameraStream())
if ($('#cameraUndistort')) $('#cameraUndistort').addEventListener('change', () => openCameraStream())
if ($('#cbDraw')) $('#cbDraw').addEventListener('click', drawChessboard)
if ($('#cameraCalibrate')) $('#cameraCalibrate').addEventListener('click', cameraCalibrate)
if ($('#cameraClearFrames')) $('#cameraClearFrames').addEventListener('click', cameraClearFrames)
if ($('#motionToggle')) $('#motionToggle').addEventListener('click', async () => {
  if (!state) return
  if (state.mock) return
  try {
    if (state.motionAllowed) {
      const ok = await uiDialog({ title: '锁定运动权限', text: '将恢复只读模式（校准写入/遥操作被禁用）。', okText: '锁定' })
      if (!ok) return
      await api('/api/safety/lock', {})
    } else {
      const typed = await uiDialog({
        title: '解锁运动权限',
        text: '解锁后可在页面执行：写入校准 EEPROM、主从遥操作。\n请确认机械臂已固定、周围无人、可随时断电。',
        input: '输入 UNLOCK 确认', required: 'UNLOCK', okText: '解锁',
      })
      if (!typed) return
      await api('/api/safety/unlock', { confirm: 'UNLOCK' })
    }
    state = await api('/api/state')
    try { calPlan = await api('/api/calibration/plan') } catch {}
    if (calPlan) calPlan.motionAllowed = state.motionAllowed
    render(); updateCalButtons()
    pushLog(state.motionAllowed ? '运动权限：已解锁' : '运动权限：只读')
  } catch (e) { pushLog('运动权限操作失败: ' + e.message); alert(e.message) }
})
if ($('#teleopLegacyStart')) $('#teleopLegacyStart').addEventListener('click', async () => {
  try { await api('/api/teleop/legacy/start', {}); pushLog('[遥操作] Legacy 模式已启动') }
  catch (e) { alert('Legacy 遥操作启动失败：' + e.message) }
})
if ($('#teleopRestoreLeader')) $('#teleopRestoreLeader').addEventListener('click', async () => {
  const el = $('#teleopTorqueHint')
  try {
    await api('/api/torque/restore', { role: 'both' }); pushLog('[遥操作] 已恢复两臂力矩')
    if (el) el.textContent = '✅ 两臂力矩已恢复（保持当前位置）'
  } catch (e) { if (el) el.textContent = '❌ 恢复两臂力矩失败：' + e.message }
})
if ($('#teleopReleaseLeader')) $('#teleopReleaseLeader').addEventListener('click', async () => {
  try {
    const r = await api('/api/torque/release', { role: 'both' })
    const bad = []
    for (const [role, res] of Object.entries(r.both || {})) if (res?.stillOn?.length) bad.push(role + ': M' + res.stillOn.join(','))
    pushLog('[遥操作] 已释放两臂力矩')
    const el = $('#teleopTorqueHint')
    if (el) el.textContent = bad.length ? '⚠ 部分电机未关闭：' + bad.join('；') : '✅ leader 和 follower 力矩都已释放（两臂应变软，注意扶住）'
  } catch (e) { alert('释放失败：' + e.message) }
})
if ($('#urdfPrev')) $('#urdfPrev').addEventListener('click', () => selectGesture(calIndex - 1))
if ($('#urdfNext')) $('#urdfNext').addEventListener('click', () => selectGesture(calIndex + 1))
if ($('#urdfCapture')) $('#urdfCapture').addEventListener('click', calCaptureCurrent)
if ($('#urdfCompute')) $('#urdfCompute').addEventListener('click', calCompute)
if ($('#urdfApply')) $('#urdfApply').addEventListener('click', calApply)
if ($('#urdfReset')) $('#urdfReset').addEventListener('click', calReset)
if ($('#urdfRole')) $('#urdfRole').addEventListener('change', (e) => { switchCalRole(e.target.value) })
window.addEventListener('resize', () => { if (armViewer) armViewer._resize() })
loadCameraInfo().catch(() => {})
refreshPorts().catch(() => {})

/* ---------- 启动 ---------- */
refreshPorts()
connectEvents()
pushLog('控制台已加载。')
