#!/usr/bin/env node
// 闭环测试：程序化驱动主臂（模拟手），同时跑相对映射驱动从臂，记录两者位置
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const wrap = v => ((v % 4096) + 4096) % 4096
const MARGIN = 20
function mv(s, pos, speed, accel) {
  const scale = s.configurationFlags & 4 ? 1 : (s.motionRateScale || 1)
  return { acceleration: Math.min(Math.round(accel/100), s.maximumAcceleration || 254), targetPosition: Math.round(pos), goalPWM: 0, goalVelocity: Math.max(1, Math.floor(speed/scale)) }
}
function softClamp(lim, value) {
  if (!lim || !(lim.span >= 64)) return wrap(value)
  const d = wrap(value - lim.center + 2048) - 2048
  const half = Math.max(1, lim.span / 2 - MARGIN)
  return wrap(lim.center + Math.max(-half, Math.min(half, d)))
}
function loadSoft(role) {
  try { return require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/limits-' + role + '.json').joints } catch { return {} }
}
;(async () => {
  const L = await connectBus('/dev/soarm101-leader', { discovery: { expectedCount: 6 } })
  const F = await connectBus('/dev/soarm101-follower', { discovery: { expectedCount: 6 } })
  const lb = L.servo.bus, fb = F.servo.bus
  const keys = ['presentPosition','minAngleLimit','maxAngleLimit','torqueEnable','servoStatus','acceleration','goalVelocity','motionRateScale','maximumAcceleration','configurationFlags']
  const lset = {}, fset = {}
  for (const id of L.ids) lset[id] = await lb.read(id, keys, { timeoutMs: 250 })
  for (const id of F.ids) fset[id] = await fb.read(id, keys, { timeoutMs: 250 })
  const softF = loadSoft('follower'), softL = loadSoft('leader')
  const readL = async () => { const r = await lb.readMany(L.ids, ['presentPosition'], { timeoutMs: 200 }); return Object.fromEntries(r.values) }
  const readF = async () => { const r = await fb.readMany(F.ids, ['presentPosition'], { timeoutMs: 200 }); return Object.fromEntries(r.values) }
  const L0 = {}, F0 = {}
  try {
    // 从臂使能（保持当前位置）
    for (const id of F.ids) {
      await fb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const cur = (await fb.read(id, ['presentPosition'], { timeoutMs: 250 })).presentPosition
      F0[id] = cur
      const lim = softF[String(id)]
      const hold = lim ? softClamp(lim, cur) : Math.max(fset[id].minAngleLimit + MARGIN, Math.min(fset[id].maxAngleLimit - MARGIN, cur))
      await fb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      await fb.write(id, mv(fset[id], hold, 300, 500), { timeoutMs: 250 })
      await fb.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
      await sleep(60)
    }
    // 主臂使能（保持当前位置，准备由程序驱动）
    for (const id of L.ids) {
      await lb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const cur = (await lb.read(id, ['presentPosition'], { timeoutMs: 250 })).presentPosition
      L0[id] = cur
      const lim = softL[String(id)]
      const hold = lim ? softClamp(lim, cur) : Math.max(lset[id].minAngleLimit + MARGIN, Math.min(lset[id].maxAngleLimit - MARGIN, cur))
      await lb.write(id, mv(lset[id], hold, 300, 500), { timeoutMs: 250 })
      await lb.write(id, { torqueEnable: 1 }, { timeoutMs: 250 })
      await sleep(60)
    }
    await sleep(400)
    console.log('基线 leader=', L.ids.map(i=>L0[i]), ' follower=', F.ids.map(i=>F0[i]))
    const maxSlewPerFrame = 60
    const targetL = {}; for (const id of L.ids) targetL[id] = L0[id]
    const off = {}; for (const id of F.ids) off[id] = 0
    const prevL = {}; for (const id of L.ids) prevL[id] = L0[id]
    const prevT = {}; for (const id of F.ids) prevT[id] = F0[id]
    const log = []
    let phase = 0
    const phases = [
      { joint: 1, delta: 150 }, { joint: 4, delta: 150 }, { joint: 6, delta: -200 }, { joint: 5, delta: 120 },
    ]
    const loop = setInterval(async () => {
      try {
        // 推进主臂目标（模拟手缓慢移动）
        if (phase < phases.length) {
          const ph = phases[phase]
          targetL[ph.joint] = wrap(targetL[ph.joint] + Math.sign(ph.delta) * 15)
          if (Math.abs(wrap(targetL[ph.joint] - (L0[ph.joint] + ph.delta))) < 15) phase++
        }
        for (const id of L.ids) {
          const lim = softL[String(id)]
          const t = lim ? softClamp(lim, targetL[id]) : Math.max(lset[id].minAngleLimit + 10, Math.min(lset[id].maxAngleLimit - 10, targetL[id]))
          await lb.write(id, mv(lset[id], t, 200, 40), { timeoutMs: 150 })
        }
        const lp = await readL()
        for (const id of F.ids) {
          let step = 0
          if (Number.isInteger(prevL[id]) && Number.isInteger(lp[id]?.presentPosition)) step = wrap(lp[id].presentPosition - prevL[id] + 2048) - 2048
          prevL[id] = lp[id]?.presentPosition ?? prevL[id]
          off[id] += step
          const lim = softF[String(id)]
          const desired = lim ? softClamp(lim, F0[id] + off[id]) : Math.max(fset[id].minAngleLimit + MARGIN, Math.min(fset[id].maxAngleLimit - MARGIN, F0[id] + off[id]))
          const delta = wrap(desired - prevT[id] + 2048) - 2048
          const applied = Math.abs(delta) > maxSlewPerFrame ? Math.sign(delta) * maxSlewPerFrame : delta
          const next = wrap(prevT[id] + applied); prevT[id] = next
          await fb.write(id, mv(fset[id], next, 900, 1000), { timeoutMs: 120 })
        }
      } catch (e) { log.push('ERR ' + e.message) }
    }, 40)
    for (let s = 0; s < 24; s++) {
      await sleep(500)
      const fl = await readF(); const ll = await readL()
      log.push(`t=${(s+1)*0.5}s L=${L.ids.map(i=>ll[i]?.presentPosition)} F=${F.ids.map(i=>fl[i]?.presentPosition)}`)
    }
    clearInterval(loop)
    const lastL = await readL(); const lastF = await readF()
    const dL = L.ids.map(i => wrap(lastL[i].presentPosition - L0[i] + 2048) - 2048)
    const dF = F.ids.map(i => wrap(lastF[i].presentPosition - F0[i] + 2048) - 2048)
    console.log('主臂总位移 =', dL)
    console.log('从臂总位移 =', dF)
    console.log('同向关节:', L.ids.filter((i,k) => Math.sign(dL[k]) === Math.sign(dF[k]) && Math.abs(dL[k]) > 10))
    console.log(log.slice(-8).join('\n'))
  } finally {
    try {
      for (const id of L.ids) await lb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      const fl = await readF()
      for (const id of F.ids) {
        const lim = softF[String(id)]
        const hold = lim ? softClamp(lim, fl[id].presentPosition) : fl[id].presentPosition
        await fb.write(id, mv(fset[id], hold, 300, 500), { timeoutMs: 250 })
      }
      await sleep(200)
      for (const id of F.ids) await fb.write(id, { torqueEnable: 0 }, { timeoutMs: 250 })
      console.log('收尾: 两臂力矩已关闭')
    } catch (e) { console.error('收尾失败', e.message) }
    try { await L.servo.close(); await F.servo.close() } catch {}
    process.exit(0)
  }
})().catch(e => { console.error('ERROR:', e.message); process.exit(1) })
