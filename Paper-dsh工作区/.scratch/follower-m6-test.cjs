#!/usr/bin/env node
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const mv = (s, pos, speed, accel) => {
  const scale = s.configurationFlags & 4 ? 1 : (s.motionRateScale || 1)
  return { acceleration: Math.min(Math.round(accel/100), s.maximumAcceleration || 254), targetPosition: Math.round(pos), goalPWM: 0, goalVelocity: Math.max(1, Math.floor(speed/scale)) }
}
;(async () => {
  const { servo, ids } = await connectBus('/dev/soarm101-follower', { discovery: { expectedCount: 6 } })
  const bus = servo.bus
  const id = 6
  const keys = ['presentPosition','minAngleLimit','maxAngleLimit','torqueEnable','servoStatus','acceleration','goalVelocity','motionRateScale','maximumAcceleration','configurationFlags','presentVoltage','presentTemperature']
  let s = await bus.read(id, keys, { timeoutMs: 250 })
  console.log('M6 初始:', JSON.stringify(s))
  const p0 = s.presentPosition
  try {
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    await bus.write(id, mv(s, p0, 300, 500), { timeoutMs: 250 })
    await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await sleep(300)
    for (const delta of [80, 200, -80, 0]) {
      const target = Math.max(s.minAngleLimit, Math.min(s.maxAngleLimit, p0 + delta))
      await bus.write(id, mv(s, target, 300, 500), { timeoutMs: 250 })
      await sleep(1000)
      const r = await bus.read(id, ['presentPosition','torqueEnable','servoStatus'], { timeoutMs: 250 })
      console.log(`目标=${target}(delta ${delta}): 实际=${r.presentPosition} (变化 ${r.presentPosition-p0}) torque=${r.torqueEnable} status=${r.servoStatus}`)
    }
  } finally {
    try { await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 }) } catch {}
    const f = await bus.read(id, ['presentPosition','torqueEnable'], { timeoutMs: 250 })
    console.log('结束:', f)
    try { await servo.close() } catch {}
    process.exit(0)
  }
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
