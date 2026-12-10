#!/usr/bin/env node
const { connectBus } = require('/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/scripts/lib/bus.cjs')
const fs = require('node:fs')
const sleep = ms => new Promise(r => setTimeout(r, ms))
const wrap = v => ((v % 4096) + 4096) % 4096
const MARGIN = 20
const soft = {}
for (const role of ['follower','leader']) {
  const d=JSON.parse(fs.readFileSync(`/home/nepenthe/zmf/Paper/paper_ws/src/so-arm101-control/calibrations/limits-${role}.json`,'utf8'))
  soft[role]=d.joints
}
const mv=(s,pos,speed,accel)=>{const scale=s.configurationFlags&4?1:(s.motionRateScale||1);return{acceleration:Math.min(Math.round(accel/100),s.maximumAcceleration||254),targetPosition:Math.round(pos),goalPWM:0,goalVelocity:Math.max(1,Math.floor(speed/scale))}}
const clampSoft=(role,id,p)=>{const j=soft[role][String(id)];const lo=j.center-j.span/2+MARGIN,hi=j.center+j.span/2-MARGIN;return Math.max(lo,Math.min(hi,p))}
;(async()=>{
  const L=await connectBus('/dev/soarm101-leader',{discovery:{expectedCount:6}})
  const F=await connectBus('/dev/soarm101-follower',{discovery:{expectedCount:6}})
  const lb=L.servo.bus, fb=F.servo.bus
  const keys=['presentPosition','minAngleLimit','maxAngleLimit','torqueEnable','servoStatus','acceleration','goalVelocity','motionRateScale','maximumAcceleration','configurationFlags']
  const lset={},fset={}
  for(const id of L.ids) lset[id]=await lb.read(id,keys,{timeoutMs:250})
  for(const id of F.ids) fset[id]=await fb.read(id,keys,{timeoutMs:250})
  const readAll=async(bus,ids)=>{const r=await bus.readMany(ids,['presentPosition'],{timeoutMs:200});return Object.fromEntries(r.values)}
  const L0={},F0={}
  try{
    for(const id of F.ids){
      await fb.write(id,{torqueEnable:0},{timeoutMs:250})
      const cur=(await fb.read(id,['presentPosition'],{timeoutMs:250})).presentPosition
      F0[id]=cur
      const hold=clampSoft('follower',id,cur)
      await fb.write(id,mv(fset[id],hold,300,500),{timeoutMs:250})
      await fb.write(id,{torqueEnable:1},{timeoutMs:250})
      await sleep(60)
    }
    for(const id of L.ids){
      await lb.write(id,{torqueEnable:0},{timeoutMs:250})
      const cur=(await lb.read(id,['presentPosition'],{timeoutMs:250})).presentPosition
      L0[id]=cur
      const hold=clampSoft('leader',id,cur)
      await lb.write(id,mv(lset[id],hold,300,500),{timeoutMs:250})
      await lb.write(id,{torqueEnable:1},{timeoutMs:250})
      await sleep(60)
    }
    await sleep(400)
    console.log('基线 leader=',L.ids.map(i=>L0[i]),' follower=',F.ids.map(i=>F0[i]))
    const targetL={...L0}; const off={}; for(const id of F.ids) off[id]=0
    const prevL={...L0}; const prevT={...F0}; const MAX=45
    const samples=[]
    const loop=setInterval(async()=>{
      try{
        const lp=await readAll(lb,L.ids)
        const entries=[]
        for(const id of F.ids){
          const cur=lp[id]?.presentPosition
          if(!Number.isInteger(cur)) continue
          let step=0
          if(Number.isInteger(prevL[id])) step=wrap(cur-prevL[id]+2048)-2048
          prevL[id]=cur; off[id]+=step
          const desired=clampSoft('follower',id,F0[id]+off[id])
          const delta=wrap(desired-prevT[id]+2048)-2048
          const applied=Math.abs(delta)>MAX?Math.sign(delta)*MAX:delta
          const next=wrap(prevT[id]+applied); prevT[id]=next
          entries.push({id,values:mv(fset[id],next,900,1000)})
        }
        if(entries.length) await fb.syncWrite(entries,{timeoutMs:150})
      }catch{}
    },40)
    const phases=[{j:2,d:+250},{j:4,d:+250},{j:5,d:-250},{j:4,d:-250},{j:2,d:-250}]
    for(const ph of phases){
      const steps=Math.ceil(Math.abs(ph.d)/15)
      for(let k=0;k<steps;k++){
        const lim=clampSoft('leader',ph.j,targetL[ph.j]+Math.sign(ph.d)*15)
        targetL[ph.j]=lim
        await lb.write(ph.j,mv(lset[ph.j],lim,250,60),{timeoutMs:150})
        await sleep(50)
        const ll=await readAll(lb,L.ids); const ff=await readAll(fb,F.ids)
        samples.push({j:ph.j, l:ll[ph.j].presentPosition, f:ff[ph.j].presentPosition, sign:Math.sign(ph.d), idx:samples.length})
      }
      await sleep(300)
    }
    clearInterval(loop)
    // 分析每个阶段 follower 是否同向（与主臂变化方向一致）
    const byJoint={}
    for(const s of samples){(byJoint[s.j]??=[]).push(s)}
    let bad=0
    for(const [j,arr] of Object.entries(byJoint)){
      let prev=arr[0], rev=0, same=0
      for(const s of arr.slice(1)){
        const dl=wrap(s.l-prev.l+2048)-2048; const df=wrap(s.f-prev.f+2048)-2048
        if(Math.abs(dl)>5 && Math.abs(df)>5){ if((dl>0)===(df>0)) same++; else { rev++; bad++ } }
        prev=s
      }
      console.log(`M${j}: 同向样本=${same} 反向样本=${rev} 主臂范围=[${Math.min(...arr.map(x=>x.l))},${Math.max(...arr.map(x=>x.l))}] 从臂范围=[${Math.min(...arr.map(x=>x.f))},${Math.max(...arr.map(x=>x.f))}]`)
    }
    console.log('反向样本总数:', bad)
  }finally{
    try{
      for(const id of L.ids) await lb.write(id,{torqueEnable:0},{timeoutMs:250})
      const ff=await readAll(fb,F.ids)
      for(const id of F.ids){ const hold=clampSoft('follower',id,ff[id].presentPosition); await fb.write(id,mv(fset[id],hold,300,500),{timeoutMs:250}) }
      await sleep(200)
      for(const id of F.ids) await fb.write(id,{torqueEnable:0},{timeoutMs:250})
      console.log('收尾：两臂力矩已关闭')
    }catch(e){console.error('收尾失败',e.message)}
    try{await L.servo.close();await F.servo.close()}catch{}
    process.exit(0)
  }
})().catch(e=>{console.error('ERROR:',e.message);process.exit(1)})
