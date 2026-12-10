#!/usr/bin/env node
// 用法: node torque-diag.cjs <端口> [要写入的 torqueEnable 值，例如 0 或 2]
// 只读打印 6 个舵机状态；若给了写入值，则对该端口全部舵机写一次 torqueEnable 并读回。
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
;(async () => {
  const port = process.argv[2]
  const writeVal = process.argv[3] === undefined ? null : Number(process.argv[3])
  if (!port) { console.error('用法: node torque-diag.cjs <端口> [0|1|2]'); process.exit(2) }
  console.log('连接', port, '...')
  const { servo, ids } = await connectBus(port, { discovery: { expectedCount: 6 } })
  console.log('发现 IDs:', ids.join(','))
  const keys = ['firmwareMajor', 'firmwareMinor', 'presentPosition', 'presentVoltage', 'presentTemperature', 'torqueEnable', 'servoStatus']
  const before = []
  for (const id of ids) {
    const s = await servo.bus.read(id, keys, { timeoutMs: 250 })
    before.push(s)
    console.log(`M${id}: fw=${s.firmwareMajor}.${s.firmwareMinor} pos=${s.presentPosition} 电压=${s.presentVoltage} 温度=${s.presentTemperature} torqueEnable=${s.torqueEnable} status=${s.servoStatus}`)
  }
  if (writeVal !== null) {
    console.log(`\n>>> 写入 torqueEnable=${writeVal} ...`)
    for (const id of ids) await servo.bus.write(id, { torqueEnable: writeVal }, { timeoutMs: 250 })
    await new Promise(r => setTimeout(r, 250))
    for (const id of ids) {
      const s = await servo.bus.read(id, ['torqueEnable', 'servoStatus', 'presentPosition'], { timeoutMs: 250 })
      console.log(`M${id}: 读回 torqueEnable=${s.torqueEnable} status=${s.servoStatus} pos=${s.presentPosition}`)
    }
    console.log('\n请用手轻推该臂，感受是否变松（自由/滑行）。')
  }
  await servo.close()
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
