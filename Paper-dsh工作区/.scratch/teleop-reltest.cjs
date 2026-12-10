#!/usr/bin/env node
// 相对映射受控微动测试：主臂 M1 转 +40 计数，验证从臂跟随方向/幅度
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const wrap = v => ((v % 4096) + 4096) % 4096
const MARGIN = 20
async function readAll(bus, ids, keys) { const o = {}; for (const id of ids) o[id] = await bus.read(id, keys, { timeoutMs: 250 }); return o }
function motionValues(s, position, speed, accel) {
  const scale = s.configurationFlags & 4 ? 1 : (s.motionRateScale || 1)
  return { acceleration: Math.min(Math.round(accel / 100), s.maximumAcceleration || 254), targetPosition: Math.round(position), goalPWM: 0, goalVelocity: Math.max(1, Math.floor(speed / scale)) }
}
;(async () => {
  const L = await connectBus('/dev/soarm101-leader', { discovery: { expectedCount: 6 } })
  const F = await connectBus('/dev/soarm101-follower', { discovery: { expectedCount: 6 } })
  const lb = L.servo.bus, fb = F.servo.bus
  const sKeys = ['minAngleLimit','maxAngleLimit','positionCorrection','presentPosition','maximumAcceleration','motionRateScale','configurationFlags','servoStatus','torqueEnable']
  const lset = await readAll(lb, L.ids, sKeys)
  let fset = await readAll(fb, F.ids, sKeys)
  console.log('主臂 L0:', L.ids.map(i => lset[i].presentPosition))
  console.log('从臂 F0:', F.ids.map(i => fset[i].presentPosition))
  const L0 = Object.fromEntries(L.ids.map(i => [i, lset[i].presentPosition]))
  const F0 = Object.fromEntries(F.ids.map(i => [i, fset[i].presentPosition]))
  try {
    // 从臂：断力矩 → 目标=当前 → 使能
    await fb.syncWrite(F.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 })
    for (const id of F.ids) {
      const s = fset[id], hold = Math.max(s.minAngleLimit + MARGIN, Math.min(s.maxAngleLimit - MARGIN, s.presentPosition))
      await fb.write(id, motionValues(s, hold + s.positionCorrection, 1, 1), { timeoutMs: 250 })
    }
    await fb.syncWrite(F.ids.map(id => ({ id, values: { torqueEnable: 1 } })), { timeoutMs: 250 })
    // 主臂：保持当前位置并使能
    for (const id of L.ids) {
      const s = lset[id]
      await lb.write(id, { targetPosition: s.presentPosition + s.positionCorrection, goalVelocity: 1, acceleration: 1 }, { timeoutMs: 250 })
    }
    await lb.syncWrite(L.ids.map(id => ({ id, values: { torqueEnable: 1 } })), { timeoutMs: 250 })
    await sleep(400)
    // 相对映射循环
    let mapping = null
    const loop = setInterval(async () => {
      try {
        const lp = {}
        for (const id of L.ids) lp[id] = (await lb.read(id, ['presentPosition'], { timeoutMs: 120 })).presentPosition
        if (!mapping) mapping = Object.fromEntries(F.ids.map(id => {
          const f = fset[id], l = lset[id]
          return [id, { fMin: f.minAngleLimit, fMax: f.maxAngleLimit, f0: F0[id], l0: L0[id], corr: f.positionCorrection,
            ratio: id === 6 ? (f.maxAngleLimit - f.minAngleLimit) / Math.max(1, l.maxAngleLimit - l.minAngleLimit) : 1 }]
        }))
        const entries = F.ids.map(id => {
          const m = mapping[id]
          const delta = wrap(lp[id] - m.l0 + 2048) - 2048
          const target = Math.max(m.fMin + MARGIN, Math.min(m.fMax - MARGIN, m.f0 + delta * m.ratio))
          return { id, values: motionValues(fset[id], target + m.corr, 900, 1000) }
        })
        await fb.syncWrite(entries, { timeoutMs: 150 })
      } catch (e) { /* 忽略单帧错误 */ }
    }, 40)
    await sleep(800)
    const before = await readAll(fb, F.ids, ['presentPosition'])
    const la = await readAll(lb, L.ids, ['presentPosition'])
    console.log('微动前 从臂:', F.ids.map(i => before[i].presentPosition), '主臂:', L.ids.map(i => la[i].presentPosition))
    console.log('\n>>> 主臂 M1 目标 +40 计数（约 3.5°）...')
    for (const id of L.ids) {
      const s = lset[id]
      const raw = id === 1 ? s.presentPosition + s.positionCorrection + 40 : s.presentPosition + s.positionCorrection
      await lb.write(id, { targetPosition: raw, goalVelocity: 200, acceleration: 10 }, { timeoutMs: 250 })
    }
    await sleep(1200)
    const afterF = await readAll(fb, F.ids, ['presentPosition', 'torqueEnable', 'servoStatus'])
    const afterL = await readAll(lb, L.ids, ['presentPosition'])
    const dL = L.ids.map(i => wrap(afterL[i].presentPosition - la[i].presentPosition + 2048) - 2048)
    const dF = F.ids.map(i => wrap(afterF[i].presentPosition - before[i].presentPosition + 2048) - 2048)
    console.log('主臂位移:', dL)
    console.log('从臂位移:', dF)
    console.log('从臂状态:', F.ids.map(i => ({ id: i, torque: afterF[i].torqueEnable, status: afterF[i].servoStatus })))
  } finally {
    try {
      // 主臂回原位并断力矩
      for (const id of L.ids) {
        const s = lset[id]
        await lb.write(id, { targetPosition: s.presentPosition + s.positionCorrection, goalVelocity: 300, acceleration: 20 }, { timeoutMs: 250 })
      }
      await sleep(1000)
      await lb.syncWrite(L.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 })
      // 从臂保持并断力矩
      const now = await readAll(fb, F.ids, ['presentPosition'])
      for (const id of F.ids) {
        const s = fset[id]
        const hold = Math.max(s.minAngleLimit + MARGIN, Math.min(s.maxAngleLimit - MARGIN, now[id].presentPosition))
        await fb.write(id, { targetPosition: hold + s.positionCorrection, goalVelocity: 1, acceleration: 1 }, { timeoutMs: 250 })
      }
      await sleep(200)
      await fb.syncWrite(F.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 })
      console.log('\n收尾：主臂力矩已关闭、从臂已停止并断力矩')
    } catch (e) { console.error('收尾失败:', e.message) }
    await L.servo.close(); await F.servo.close()
  }
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
