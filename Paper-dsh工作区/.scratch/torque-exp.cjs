#!/usr/bin/env node
// 用法: node torque-exp.cjs <端口> [candidateValues...]  默认 0 2
// 流程: 读状态 → 写候选 torqueEnable → 等 1.2s 看位置漂移 → 安全恢复(目标=当前, 再使能) → 读回
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = (ms) => new Promise(r => setTimeout(r, ms))
;(async () => {
  const port = process.argv[2]
  const candidates = process.argv.slice(3).map(Number)
  if (!port) { console.error('用法: node torque-exp.cjs <端口> [0 2]'); process.exit(2) }
  const { servo, ids } = await connectBus(port, { discovery: { expectedCount: 6 } })
  const bus = servo.bus
  const keys = ['firmwareMajor', 'firmwareMinor', 'presentPosition', 'presentVoltage', 'torqueEnable', 'servoStatus', 'positionCorrection']
  const readAll = async () => {
    const out = {}
    for (const id of ids) out[id] = await bus.read(id, keys, { timeoutMs: 250 })
    return out
  }
  const snapshot = async (label) => {
    const s = await readAll()
    console.log(`[${label}]`)
    for (const id of ids) console.log(`  M${id}: pos=${s[id].presentPosition} torque=${s[id].torqueEnable} status=${s[id].servoStatus} 电压=${s[id].presentVoltage}`)
    return s
  }
  const maxDrift = (a, b) => Math.max(...ids.map(id => Math.abs(a[id].presentPosition - b[id].presentPosition)))
  const before = await snapshot('初始')
  for (const value of candidates) {
    console.log(`\n>>> 写 torqueEnable=${value} ...`)
    for (const id of ids) await bus.write(id, { torqueEnable: value }, { timeoutMs: 250 })
    await sleep(150)
    const justAfter = await snapshot(`写入 ${value} 后立即`)
    await sleep(1200)
    const later = await snapshot(`等待 1.2s 后`)
    console.log(`  → 漂移(最大位置变化)=${maxDrift(justAfter, later)}  (读回 torque=${later[ids[0]].torqueEnable})`)
    console.log('  → 安全恢复力矩（目标=当前位置）...')
    for (const id of ids) {
      const s = later[id]
      const raw = Math.max(0, Math.min(4095, s.presentPosition + (s.positionCorrection || 0)))
      await bus.write(id, { targetPosition: raw, goalVelocity: 1, acceleration: 1 }, { timeoutMs: 250 })
    }
    for (const id of ids) await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await sleep(300)
    const restored = await snapshot('恢复后')
    console.log(`  → 恢复后 torque=${restored[ids[0]].torqueEnable}`)
  }
  await servo.close()
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
