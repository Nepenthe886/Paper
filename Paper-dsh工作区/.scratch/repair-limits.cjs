#!/usr/bin/env node
// 修复：把跨圈软限位裁剪到 0..4095 内，写入 EEPROM，并同步软件限位 JSON
const fs = require('node:fs')
const path = require('node:path')
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const CAL='/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations'
const MARGIN=10
function clip(soft){
  const lower=soft.center-soft.span/2, upper=soft.center+soft.span/2
  if (lower>=0 && upper<4096) return { ...soft, clipped:false }
  const cl=Math.max(0,lower), cu=Math.min(4095,upper)
  return { ...soft, center:(cl+cu)/2, span:cu-cl, clipped:true, clipLoss:Math.round((upper-lower)-(cu-cl)) }
}
;(async()=>{
  const stamp=new Date().toISOString().replaceAll(':','-')
  for (const [role,port] of [['follower','/dev/soarm101-follower'],['leader','/dev/soarm101-leader']]) {
    const file=path.join(CAL,`limits-${role}.json`)
    const doc=JSON.parse(fs.readFileSync(file,'utf8'))
    const {servo,ids}=await connectBus(port,{discovery:{expectedCount:6}})
    // 备份当前 EEPROM
    const backup={}
    for (const id of ids) backup[id]=await servo.bus.read(id,['minAngleLimit','maxAngleLimit','presentPosition','positionCorrection'],{timeoutMs:250})
    fs.writeFileSync(path.join(CAL,`eeprom-backup-${role}-${stamp}.json`),JSON.stringify(backup,null,2))
    console.log(`### ${role}（已备份 EEPROM）`)
    const newJoints={}
    for (const [idStr,j] of Object.entries(doc.joints)) {
      const id=Number(idStr)
      const c=clip(j)
      newJoints[idStr]={ center:c.center, span:c.span, measuredMin:c.clipped?c.center-c.span/2:j.measuredMin, measuredMax:c.clipped?c.center+c.span/2:j.measuredMax, margin:20, crossing:false, clipped:!!c.clipped, clippedFrom:c.clipped?{min:j.measuredMin,max:j.measuredMax}:undefined }
      if (c.clipped) {
        const minA=Math.round(c.center-c.span/2)+MARGIN
        const maxA=Math.round(c.center+c.span/2)-MARGIN
        await servo.settings.save(id,{minAngleLimit:minA,maxAngleLimit:maxA},{verify:true})
        const read=await servo.bus.read(id,['minAngleLimit','maxAngleLimit'],{timeoutMs:250})
        console.log(`M${id}: 原跨圈 → 裁剪 center=${Math.round(c.center)} span=${Math.round(c.span)}（损失 ${c.clipLoss}）→ EEPROM [${read.minAngleLimit},${read.maxAngleLimit}] 校验=${read.minAngleLimit===minA&&read.maxAngleLimit===maxA}`)
      } else {
        console.log(`M${id}: 不跨圈，EEPROM=[${backup[id].minAngleLimit},${backup[id].maxAngleLimit}] 保持`)
      }
    }
    doc.joints=newJoints
    doc.repairedAt=new Date().toISOString()
    fs.writeFileSync(file,JSON.stringify(doc,null,2))
    console.log(`软件限位已更新: ${file}`)
    await servo.close()
  }
  console.log('完成')
  process.exit(0)
})().catch(e=>{console.error('ERROR:',e.message);process.exit(1)})
