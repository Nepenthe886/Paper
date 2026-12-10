#!/usr/bin/env node
// 相对映射微动测试 v2：逐电机安全使能 + readMany 读取 + 主臂 M1 +40 计数
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const wrap = v => ((v % 4096) + 4096) % 4096
const MARGIN = 20
function motionValues(s, position, speed, accel) {
  const scale = s.configurationFlags & 4 ? 1 : (s.motionRateScale || 1)
  return { acceleration: Math.min(Math.round(accel / 100), s.maximumAcceleration || 254), targetPosition: Math.round(position), goalPWM: 0, goalVelocity: Math.max(1, Math.floor(speed / scale)) }
}
const readMap = async (bus, ids, keys) => {
  const res = await bus.readMany(ids, keys, { timeoutMs: 200 })
  return Object.fromEntries(res.values)
}
;(async () => {
  const L = await connectBus('/dev/soarm101-leader', { discovery: { expectedCount: 6 } })
  const F = await connectBus('/dev/soarm101-follower', { discovery: { expectedCount: 6 } })
  const lb = L.servo.bus, fb = F.servo.bus
  const sKeys = ['minAngleLimit','maxAngleLimit','positionCorrection','presentPosition','maximumAcceleration','motionRateScale','configurationFlags','servoStatus','torqueEnable']
  const lset = {}, fset = {}
  for (const id of L.ids) lset[id] = await lb.read(id, sKeys, { timeoutMs: 250 })
  for (const id of F.ids) fset[id] = await fb.read(id, sKeys, { timeoutMs: 250 })
  const L0 = {}, F0 = {}
  try {
    // 从臂逐电机安全使能（读当前 → 写目标 → 使能）
    for (const id of F.ids) {
      await fb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const cur = await fb.read(id, ['presentPosition'], { timeoutMs: 250 })
      F0[id] = cur.presentPosition
      const s = fset[id]
      const hold = Math.max(s.minAngleLimit + MARGIN, Math.min(s.maxAngleLimit - MARGIN, cur.presentPosition))
      await fb.write(id, motionValues(s, hold, 300, 500), { timeoutMs: 250 })
      await fb.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
      await sleep(80)
    }
    // 主臂逐电机安全使能（保持当前位置）
    for (const id of L.ids) {
      await lb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const cur = await lb.read(id, ['presentPosition'], { timeoutMs: 250 })
      L0[id] = cur.presentPosition
      const s = lset[id]
      await lb.write(id, motionValues(s, cur.presentPosition, 300, 500), { timeoutMs: 250 })
      await lb.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
      await sleep(80)
    }
    await sleep(400)
    const base = await readMap(fb, F.ids, ['presentPosition'])
    console.log('使能后从臂基准:', F.ids.map(i => base[i].presentPosition), '（对比启动前:', F.ids.map(i => F0[i]), '）')
    console.log('主臂基准:', L.ids.map(i => L0[i]))
    // 相对映射循环
    let map = null
    const loop = setInterval(async () => {
      try {
        const lp = await readMap(lb, L.ids, ['presentPosition'])
        if (!map) map = Object.fromEntries(F.ids.map(id => {
          const f = fset[id], l = lset[id]
          return [id, { fMin: f.minAngleLimit, fMax: f.maxAngleLimit, f0: F0[id], l0: L0[id], corr: f.positionCorrection,
            ratio: id === 6 ? (f.maxAngleLimit - f.minAngleLimit) / Math.max(1, l.maxAngleLimit - l.minAngleLimit) : 1 }]
        }))
        const entries = F.ids.map(id => {
          const m = map[id]
          const delta = wrap(lp[id].presentPosition - m.l0 + 2048) - 2048
          const target = Math.max(m.fMin + MARGIN, Math.min(m.fMax - MARGIN, m.f0 + delta * m.ratio))
          return { id, values: motionValues(fset[id], target, 900, 1000) }
        })
        await fb.syncWrite(entries, { timeoutMs: 150 })
      } catch {}
    }, 40)
    await sleep(600)
    const b2 = await readMap(fb, F.ids, ['presentPosition'])
    console.log('循环稳定后从臂:', F.ids.map(i => b2[i].presentPosition))
    console.log('\n>>> 主臂 M1 目标 +40 计数（约 3.5°）...')
    for (const id of L.ids) {
      const cur = await lb.read(id, ['presentPosition'], { timeoutMs: 200 })
      const s = lset[id]
      const raw = cur.presentPosition + (id === 1 ? 40 : 0)
      await lb.write(id, motionValues(s, raw, 150, 20), { timeoutMs: 250 })
    }
    await sleep(1500)
    const afterF = await readMap(fb, F.ids, ['presentPosition'])
    const afterL = await readMap(lb, L.ids, ['presentPosition'])
    const dF = F.ids.map(i => wrap(afterF[i].presentPosition - b2[i].presentPosition + 2048) - 2048)
    const dL = L.ids.map(i => wrap(afterL[i].presentPosition - L0[i] + 2048) - 2048)
    console.log('主臂位移:', dL)
    console.log('从臂位移:', dF)
    clearInterval(loop)
    await sleep(200)
  } finally {
    try {
      // 主臂回原基准并断力矩
      for (const id of L.ids) {
        const s = lset[id]
        await lb.write(id, motionValues(s, L0[id], 300, 40), { timeoutMs: 250 })
      }
      await sleep(1200)
      await lb.syncWrite(L.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 })
      // 从臂保持后断力矩
      const now = await readMap(fb, F.ids, ['presentPosition'])
      for (const id of F.ids) {
        const s = fset[id]
        const hold = Math.max(s.minAngleLimit + MARGIN, Math.min(s.maxAngleLimit - MARGIN, now[id].presentPosition))
        await fb.write(id, motionValues(s, hold, 300, 500), { timeoutMs: 250 })
      }
      await sleep(200)
      await fb.syncWrite(F.ids.map(id => ({ id, values: { torqueEnable: 0 } })), { timeoutMs: 250 })
      console.log('收尾完成：两臂力矩已断开')
    } catch (e) { console.error('收尾失败:', e.message) }
    try { await L.servo.close(); await F.servo.close() } catch {}
    process.exit(0)
  }
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
