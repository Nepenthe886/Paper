#!/usr/bin/env node
'use strict'
// 只读读取 SO-ARM101 舵机状态（ID/固件/位置/电压/温度/状态），不使能力矩、不发送运动指令。
// 用法: node read-bus.js --port /dev/ttyACM0 [--baud 1000000] [--ids 1,2,3] [--ids-only]
const { connectBus, readMotorStable } = require('./lib/bus.cjs')

function usage() {
  console.log('用法: node read-bus.js --port /dev/ttyACM0 [--baud 1000000] [--ids 1,2,3] [--ids-only]')
  console.log('只读：发现舵机并读取位置/电压/温度/状态/固件版本，不会使能力矩或发送运动指令。')
}
function parse(argv) {
  const o = { port: '', baudRate: 1000000, ids: null, idsOnly: false }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--port') o.port = argv[++i] || ''
    else if (a === '--baud') o.baudRate = Number(argv[++i])
    else if (a === '--ids') o.ids = String(argv[++i] || '').split(',').map(Number).filter(Number.isFinite)
    else if (a === '--ids-only') o.idsOnly = true
    else if (a === '-h' || a === '--help') { usage(); process.exit(0) }
    else { console.error('未知参数:', a); usage(); process.exit(2) }
  }
  return o
}
async function main() {
  const o = parse(process.argv.slice(2))
  if (!o.port) { usage(); process.exit(2) }
  const { servo, ids: discoveredIds, discovery } = await connectBus(o.port, { baudRate: o.baudRate, discovery: { expectedCount: 6 } })
  const found = { ids: discoveredIds, alarms: discovery.alarms || new Map() }
  try {
    const ids = (o.ids && o.ids.length ? o.ids : found.ids).slice().sort((a, b) => a - b)
    if (o.idsOnly) { console.log(ids.join(',')); return }
    console.log(`端口: ${o.port}  波特率: ${o.baudRate}  发现 ${ids.length} 个舵机`)
    if (found.alarms && found.alarms.size) {
      for (const [id, alarm] of found.alarms) console.log(`  报警 ID ${id}: ${Array.isArray(alarm) ? alarm.join(',') : alarm}`)
    }
    const keys = ['firmwareMajor', 'firmwareMinor', 'modelMajor', 'modelMinor', 'presentPosition',
      'presentVoltage', 'presentTemperature', 'servoStatus', 'moving']
    console.log('ID\t固件\t位置\t电压(V)\t温度(C)\t状态\tmoving')
    for (const id of ids) {
      const v = await readMotorStable(servo, id, keys, { timeoutMs: 120, attempts: 3 })
      const voltage = (v.presentVoltage / 10).toFixed(1)
      const status = '0x' + Number(v.servoStatus).toString(16).padStart(2, '0')
      console.log([id, `${v.firmwareMajor}.${v.firmwareMinor}`, v.presentPosition, voltage,
        v.presentTemperature, status, v.moving].join('\t'))
    }
    console.log('\n提示: 固件 9.0 = Robonine 扩展 v9；3.10 = 原厂 Feetech 固件（replay 需 v9，replay-legacy 可兼容）。')
  } finally {
    await servo.close().catch(() => {})
  }
}
main().catch((e) => { console.error('错误:', e.message); process.exit(1) })
