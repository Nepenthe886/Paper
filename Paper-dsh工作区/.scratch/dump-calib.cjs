#!/usr/bin/env node
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
;(async () => {
  for (const [role, port] of [['leader', '/dev/soarm101-leader'], ['follower', '/dev/soarm101-follower']]) {
    const { servo, ids } = await connectBus(port, { discovery: { expectedCount: 6 } })
    console.log(`\n### ${role} (${port})`)
    const keys = ['minAngleLimit', 'maxAngleLimit', 'positionCorrection', 'presentPosition',
      'torqueEnable', 'servoStatus', 'presentVoltage', 'firmwareMajor', 'firmwareMinor']
    for (const id of ids) {
      const v = await servo.bus.read(id, keys, { timeoutMs: 250 })
      const center = (v.minAngleLimit + v.maxAngleLimit) / 2
      console.log(`M${id} fw=${v.firmwareMajor}.${v.firmwareMinor} pos=${v.presentPosition} corr=${v.positionCorrection} limit=[${v.minAngleLimit},${v.maxAngleLimit}] span=${v.maxAngleLimit - v.minAngleLimit} center=${center} torque=${v.torqueEnable} status=${v.servoStatus} V=${v.presentVoltage}`)
    }
    await servo.close()
  }
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
