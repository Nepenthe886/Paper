#!/usr/bin/env node
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const mv = (s, pos, speed, accel) => {
  const scale = s.configurationFlags & 4 ? 1 : (s.motionRateScale || 1)
  return { acceleration: Math.min(Math.round(accel/100), s.maximumAcceleration || 254), targetPosition: Math.round(pos), goalPWM: 0, goalVelocity: Math.max(1, Math.floor(speed/scale)) }
}
;(async () => {
  const { servo, ids } = await connectBus('/dev/soarm101-leader', { discovery: { expectedCount: 6 } })
  const bus = servo.bus
  const keys = ['presentPosition','presentVoltage','torqueEnable','servoStatus','minAngleLimit','maxAngleLimit','acceleration','goalVelocity','motionRateScale','maximumAcceleration','configurationFlags']
  const st = {}
  for (const id of ids) st[id] = await bus.read(id, keys, { timeoutMs: 250 })
  console.log('初始: ', ids.map(i => `M${i} pos=${st[i].presentPosition} V=${st[i].presentVoltage} torque=${st[i].torqueEnable} status=${st[i].servoStatus}`).join(' | '))
  // 确保力矩关闭
  for (const id of ids) await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
  await sleep(300)
  // 逐关节：+40 计数驱动测试
  for (const id of ids) {
    const s = st[id]
    const p0 = (await bus.read(id, ['presentPosition'], { timeoutMs: 250 })).presentPosition
    const target = Math.max(s.minAngleLimit + 30, Math.min(s.maxAngleLimit - 30, p0 + 40))
    await bus.write(id, mv(s, target, 300, 40), { timeoutMs: 250 })
    await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await sleep(900)
    const r = await bus.read(id, ['presentPosition','torqueEnable','servoStatus'], { timeoutMs: 250 })
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    await sleep(250)
    const after = (await bus.read(id, ['presentPosition'], { timeoutMs: 250 })).presentPosition
    console.log(`M${id}: 起始=${p0} 目标=${target} 使能后位置=${r.presentPosition} (变化 ${((r.presentPosition-p0+2048)%4096-2048)}) torque=${r.torqueEnable} status=${r.servoStatus} 松开后=${after}`)
  }
  // 最终确认力矩全部关闭
  const fin = {}
  for (const id of ids) fin[id] = await bus.read(id, ['presentPosition','torqueEnable','servoStatus'], { timeoutMs: 250 })
  console.log('结束: ', ids.map(i => `M${i} pos=${fin[i].presentPosition} torque=${fin[i].torqueEnable}`).join(' | '))
  await servo.close().catch(()=>{})
  process.exit(0)
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
