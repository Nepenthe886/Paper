#!/usr/bin/env node
// 验证绝对映射：程序把主臂摆到目标姿态，检查从臂能否复现主臂姿态（误差）
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const fs=require('node:fs')
const sleep=ms=>new Promise(r=>setTimeout(r,ms))
const wrap=v=>((v%4096)+4096)%4096
const MARGIN=20
const soft={}
for(const role of ['follower','leader']){
  const d=JSON.parse(fs.readFileSync(`/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/limits-${role}.json`,'utf8'))
  soft[role]=d.joints
}
const mv=(s,pos,speed,accel)=>{const scale=s.configurationFlags&4?1:(s.motionRateScale||1);return{acceleration:Math.min(Math.round(accel/100),s.maximumAcceleration||254),targetPosition:Math.round(pos),goalPWM:0,goalVelocity:Math.max(1,Math.floor(speed/scale))}}
const clampJ=(role,id,p)=>{const j=soft[role][String(id)];const lo=j.center-j.span/2+MARGIN,hi=j.center+j.span/2-MARGIN;return Math.max(lo,Math.min(hi,p))}
;(async()=>{
  console.error('STEP: start')

  const L=await connectBus('/dev/soarm101-leader',{discovery:{expectedCount:6}})
  const F=await connectBus('/dev/soarm101-follower',{discovery:{expectedCount:6}})
  const lb=L.servo.bus, fb=F.servo.bus
  const keys=['presentPosition','torqueEnable','servoStatus','acceleration','goalVelocity','motionRateScale','maximumAcceleration','configurationFlags']
  const lset={},fset={}
  for(const id of L.ids) lset[id]=await lb.read(id,keys,{timeoutMs:250})
  for(const id of F.ids) fset[id]=await fb.read(id,keys,{timeoutMs:250})
  const readAll=async(bus,ids)=>{const r=await bus.readMany(ids,['presentPosition'],{timeoutMs:200});return Object.fromEntries(r.values)}
  try{
    // follower 使能保持
    for(const id of F.ids){
      await fb.write(id,{torqueEnable:0},{timeoutMs:250})
      const cur=(await fb.read(id,['presentPosition'],{timeoutMs:250})).presentPosition
      await fb.write(id,mv(fset[id],clampJ('follower',id,cur),300,500),{timeoutMs:250})
      await fb.write(id,{torqueEnable:1},{timeoutMs:250})
      await sleep(60)
    }
    // leader 使能保持（用于程序驱动）
    for(const id of L.ids){
      await lb.write(id,{torqueEnable:0},{timeoutMs:250})
      const cur=(await lb.read(id,['presentPosition'],{timeoutMs:250})).presentPosition
      await lb.write(id,mv(lset[id],clampJ('leader',id,cur),300,500),{timeoutMs:250})
      await lb.write(id,{torqueEnable:1},{timeoutMs:250})
      await sleep(60)
    }
    await sleep(400)
    console.error('STEP: enabled')
    // 绝对映射目标函数
    const absTarget=id=>{
      const lc=soft['leader'][String(id)].center, ls=soft['leader'][String(id)].span
      const fc=soft['follower'][String(id)].center, fs=soft['follower'][String(id)].span
      return {lc,ls,fc,fs}
    }
    const computeTarget=(id,leaderPos)=>{
      const {lc,ls,fc,fs}=absTarget(id)
      let t
      if(id===6){ t=fc+((wrap(leaderPos-lc+2048)-2048)/Math.max(1,ls))*fs }
      else { t=leaderPos }
      return clampJ('follower',id,t)
    }
    // 让主臂摆到几个姿态
    const poses=[{2:-200},{1:+250},{4:+200},{5:-180}]
    for(const ph of poses){
      const j=Number(Object.keys(ph)[0]), d=ph[j]
      const cur=(await lb.read(j,['presentPosition'],{timeoutMs:250})).presentPosition
      await lb.write(j,mv(lset[j],clampJ('leader',j,cur+d),250,60),{timeoutMs:250})
      await sleep(1200)
    }
    console.error('STEP: poses done')
    // 运行绝对映射 6 秒
    const prevT={}
    const loop=setInterval(async()=>{
      try{
        const lp=await readAll(lb,L.ids)
        const entries=[]
        for(const id of F.ids){
          const cur=lp[id]?.presentPosition
          if(!Number.isInteger(cur)) continue
          const desired=computeTarget(id,cur)
          if(!Number.isFinite(prevT[id])) prevT[id]=desired
          const delta=wrap(desired-prevT[id]+2048)-2048
          const applied=Math.abs(delta)>45?Math.sign(delta)*45:delta
          const next=wrap(prevT[id]+applied); prevT[id]=next
          entries.push({id,values:mv(fset[id],next,900,1000)})
        }
        if(entries.length) await fb.syncWrite(entries,{timeoutMs:150})
      }catch{}
    },40)
    await sleep(4000)
    clearInterval(loop)
    console.error('STEP: loop done')
    await sleep(500)
    const ll=await readAll(lb,L.ids); const ff=await readAll(fb,F.ids)
    console.log('主臂姿态 leader=', L.ids.map(i=>ll[i].presentPosition))
    console.log('从臂姿态 follower=', F.ids.map(i=>ff[i].presentPosition))
    console.log('绝对映射误差(从臂-主臂):', L.ids.map(i=>{const d=wrap(ff[i].presentPosition-ll[i].presentPosition+2048)-2048; return (i===6? 'n/a' : d)}))
  }finally{
    try{
      for(const id of F.ids) await fb.write(id,{torqueEnable:0},{timeoutMs:250})
      const lf=await readAll(lb,L.ids)
      for(const id of L.ids) await lb.write(id,mv(lset[id],clampJ('leader',id,lf[id].presentPosition),300,500),{timeoutMs:250})
      await sleep(200)
      for(const id of L.ids) await lb.write(id,{torqueEnable:0},{timeoutMs:250})
      console.log('收尾：两臂力矩已关闭')
    }catch(e){console.error('收尾失败',e.message)}
    try{await L.servo.close();await F.servo.close()}catch{}
    setTimeout(()=>process.exit(0),200)
  }
})().catch(e=>{console.error('ERROR:',e.message);process.exit(1)})
