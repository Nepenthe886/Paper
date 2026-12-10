#!/usr/bin/env node
// 逐关节方向测试：每次只让主臂一个关节 +40 计数，观察从臂同关节位移方向
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const wrap = v => ((v % 4096) + 4096) % 4096
const MARGIN = 20
function motionValues(s, position, speed, accel) {
  const scale = s.configurationFlags & 4 ? 1 : (s.motionRateScale || 1)
  return { acceleration: Math.min(Math.round(accel / 100), s.maximumAcceleration || 254), targetPosition: Math.round(position), goalPWM: 0, goalVelocity: Math.max(1, Math.floor(speed / scale)) }
}
const readMap = async (bus, ids, keys) => Object.fromEntries((await bus.readMany(ids, keys, { timeoutMs: 200 })).values)
;(async () => {
  const L = await connectBus('/dev/soarm101-leader', { discovery: { expectedCount: 6 } })
  const F = await connectBus('/dev/soarm101-follower', { discovery: { expectedCount: 6 } })
  const lb = L.servo.bus, fb = F.servo.bus
  const keys = ['minAngleLimit','maxAngleLimit','presentPosition','maximumAcceleration','motionRateScale','configurationFlags','torqueEnable']
  const lset = {}, fset = {}
  for (const id of L.ids) lset[id] = await lb.read(id, keys, { timeoutMs: 250 })
  for (const id of F.ids) fset[id] = await fb.read(id, keys, { timeoutMs: 250 })
  const L0 = {}, F0 = {}
  const results = []
  try {
    // 从臂使能（逐电机）
    for (const id of F.ids) {
      await fb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const cur = await fb.read(id, ['presentPosition'], { timeoutMs: 250 })
      F0[id] = cur.presentPosition
      const s = fset[id]
      const hold = Math.max(s.minAngleLimit + MARGIN, Math.min(s.maxAngleLimit - MARGIN, cur.presentPosition))
      await fb.write(id, motionValues(s, hold, 300, 500), { timeoutMs: 250 })
      await fb.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
      await sleep(70)
    }
    // 主臂使能（逐电机，保持当前位置）
    for (const id of L.ids) {
      await lb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const cur = await lb.read(id, ['presentPosition'], { timeoutMs: 250 })
      L0[id] = cur.presentPosition
      const s = lset[id]
      const hold = Math.max(s.minAngleLimit + MARGIN, Math.min(s.maxAngleLimit - MARGIN, cur.presentPosition))
      await lb.write(id, motionValues(s, hold, 300, 500), { timeoutMs: 250 })
      await lb.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
      await sleep(70)
    }
    await sleep(500)
    let map = null
    const loop = setInterval(async () => {
      try {
        const lp = await readMap(lb, L.ids, ['presentPosition'])
        if (!map) map = Object.fromEntries(F.ids.map(id => {
          const f = fset[id], l = lset[id]
          return [id, { fMin: f.minAngleLimit, fMax: f.maxAngleLimit, f0: F0[id], l0: L0[id],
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
    const argJoints = process.argv[2] ? process.argv[2].split(',').map(Number) : L.ids
    const stepDelta = process.argv[3] ? Number(process.argv[3]) : 40
    for (const j of argJoints) {
      const baseF = (await readMap(fb, F.ids, ['presentPosition']))[j].presentPosition
      const curL = (await lb.read(j, ['presentPosition'], { timeoutMs: 250 })).presentPosition
      await lb.write(j, motionValues(lset[j], curL + stepDelta, 200, 40), { timeoutMs: 250 })
      await sleep(1300)
      const afterF = (await readMap(fb, F.ids, ['presentPosition']))[j].presentPosition
      const afterL = (await lb.read(j, ['presentPosition'], { timeoutMs: 250 })).presentPosition
      const dL = wrap(afterL - curL + 2048) - 2048
      const dF = wrap(afterF - baseF + 2048) - 2048
      results.push({ joint: j, dL, dF, same: dL !== 0 && Math.sign(dL) === Math.sign(dF) })
      console.log(`M${j}: 主臂 ${dL >= 0 ? '+' : ''}${dL} → 从臂 ${dF >= 0 ? '+' : ''}${dF}  ${dL !== 0 ? (Math.sign(dL) === Math.sign(dF) ? '同向 ✓' : '反向 ❌') : '主臂未动?'}`)
      // 主臂回原位
      await lb.write(j, motionValues(lset[j], curL, 200, 40), { timeoutMs: 250 })
      await sleep(900)
    }
    clearInterval(loop)
    await sleep(300)
    console.log('\n结论:', results.map(r => `M${r.joint}:${r.same ? '同向' : '反向'}`).join(' '))
  } finally {
    try {
      // 主臂回基准并断力矩
      for (const id of L.ids) await lb.write(id, motionValues(lset[id], L0[id], 300, 40), { timeoutMs: 250 })
      await sleep(1000)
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
