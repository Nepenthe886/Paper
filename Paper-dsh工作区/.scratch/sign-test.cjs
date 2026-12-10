#!/usr/bin/env node
// 判定 targetPosition(raw) 与 presentPosition(reported) 的关系：
// 在从臂 M5 上，用两种假设的 raw 目标，看它在 1 秒内趋向哪个 reported 值
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
;(async () => {
  const { servo, ids } = await connectBus('/dev/soarm101-follower', { discovery: { expectedCount: 6 } })
  const bus = servo.bus
  const id = 5
  const s = await bus.read(id, ['presentPosition', 'positionCorrection', 'minAngleLimit', 'maxAngleLimit',
    'maximumAcceleration', 'motionRateScale', 'configurationFlags', 'servoStatus'], { timeoutMs: 250 })
  const R = s.presentPosition, C = s.positionCorrection
  console.log(`M5 当前 reported=${R} corr=${C} 限位=[${s.minAngleLimit},${s.maxAngleLimit}]`)
  const mv = (raw) => ({ acceleration: 10, targetPosition: Math.round(raw), goalPWM: 0, goalVelocity: 300 })
  try {
    // Case A: reported = raw - corr  → 保持当前位置 raw = R + C
    const rawA = Math.max(0, Math.min(4095, R + C))
    console.log(`\nCase A: 写 raw=${rawA} (=R+corr)，若 reported=raw-corr 应保持 ${R}`)
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    await bus.write(id, mv(rawA), { timeoutMs: 250 })
    await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await sleep(1200)
    const a = await bus.read(id, ['presentPosition'], { timeoutMs: 250 })
    console.log(`  → 1.2s 后 reported=${a.presentPosition} (若≈${R} 则假设A成立；若≈${R - 2 * C} 则B)`)
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
    await sleep(300)
    const mid = await bus.read(id, ['presentPosition'], { timeoutMs: 250 })
    // Case B: reported = raw + corr  → 保持当前位置 raw = R - C
    const rawB = Math.max(0, Math.min(4095, mid.presentPosition - C))
    console.log(`\nCase B: 写 raw=${rawB} (=R-corr)，若 reported=raw+corr 应保持 ${mid.presentPosition}`)
    await bus.write(id, mv(rawB), { timeoutMs: 250 })
    await bus.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
    await sleep(1200)
    const b = await bus.read(id, ['presentPosition'], { timeoutMs: 250 })
    console.log(`  → 1.2s 后 reported=${b.presentPosition}（若≈${mid.presentPosition} 则假设B成立）`)
    await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
  } finally {
    try { await bus.write(id, { torqueEnable: 0 }, { timeoutMs: 250 }) } catch {}
    try { await servo.close() } catch {}
    process.exit(0)
  }
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
