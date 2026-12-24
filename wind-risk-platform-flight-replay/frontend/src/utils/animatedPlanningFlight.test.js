import test from 'node:test'
import assert from 'node:assert/strict'
import { createPlanningDemoController, createAnimatedPlanningFlight } from './planningDemo.js'

const at = minutes => new Date(Date.parse('2026-11-15T00:00:00Z') + minutes * 60000).toISOString()
const level = '100m AGL', model = 'NATIVE_WRF_TEN_MINUTE_HOLD_V1'
const arc = (a, b) => {
  const r = Math.PI / 180
  return 12742000 * Math.asin(Math.sqrt(Math.sin((b[1]-a[1])*r/2)**2
    + Math.cos(a[1]*r)*Math.cos(b[1]*r)*Math.sin((b[0]-a[0])*r/2)**2))
}
const route = (turn = .04, cost = 100) => {
  const points = [[0,0],[.04,0],[.04,turn],[.08,.04]]
  const duration = points.slice(1).reduce((sum,p,i)=>sum+arc(points[i],p)/10,0)
  return { points, objective_cost: cost, objective_model: 'SUPERCOVER_WIND_EXPOSURE_V5', dataset_id: 'frozen',
    time_aware: true, departure_at: at(3), level, average_ground_speed_mps: 10, analysis: { navigation_allowed: true },
    flight_profile: { dataset_id: 'frozen', level, departure_at: at(3), flight_duration_seconds: duration,
      average_ground_speed_mps: 10, frame_times: Array.from({length:20},(_,i)=>at(i*10)), wind_time_model:model,
      analysis: { samples: points.map((p,i)=>({lon:p[0],lat:p[1],elapsed_seconds:i*300})) } } }
}
const wind = time => ({available:true,metadata:{dataset_id:'frozen',level,cycle:at(0),valid_time:time,
  wind_time_model:model,wind_time_step_seconds:600},velocity:[2,0].map(value=>({
    header:{nx:2,ny:2,lo1:0,la1:1,dx:1,dy:1},data:Array(4).fill(value)}))})
const flush = async () => { for(let i=0;i<40;i++) await Promise.resolve() }
const setup = ({ finish = async () => {} } = {}) => {
  let clock=0, sequence=0, state, current=true, finishCalls=0, plays=0, animation
  const timers=new Map(), requests=[], paints=[], published=[]
  const demo=createPlanningDemoController({requestFrame:async(_id,time)=>{requests.push(time);return wind(time)},
    onChange:value=>{
      if (value.active && value.index >= 0 && value.points !== state?.points && !value.loading) {
        paints.push({at:clock,index:value.index,profile:value.profile})
      }
      state=value
    },onComplete:()=>animation.drawn(),
    setTimer:(run,ms)=>{assert.equal(ms,500);timers.set(++sequence,{run,at:clock+ms});return sequence},clearTimer:id=>timers.delete(id)})
  animation=createAnimatedPlanningFlight({isCurrent:()=>current,show:(value,options)=>demo.show(value,options),
    stopPreview:()=>demo.dismiss(),publish:value=>published.push(value),play:()=>plays++,
    now:()=>clock,setTimer:(run,ms)=>{timers.set(++sequence,{run,at:clock+ms});return sequence},clearTimer:id=>timers.delete(id)})
  animation.registerFinish(()=>{finishCalls++;return finish()})
  const ack=()=>{if(state?.pendingMapKey) demo.acknowledgeMap(state.pendingMapKey)}
  const tick=async()=>{
    const [id,task]=[...timers].sort((a,b)=>a[1].at-b[1].at)[0]
    timers.delete(id);clock=task.at;task.run();await flush();ack();await flush()
  }
  const drain=async()=>{for(let i=0;timers.size&&i<30;i++) await tick()}
  return {animation,demo,timers,requests,paints,published,state:()=>state,ack,tick,drain,
    clock:()=>clock,finishCalls:()=>finishCalls,plays:()=>plays,obsolete:()=>{current=false;animation.cancel()}}
}

test('verified departure-range routes never enter the specified-time drawing or autoplay',async()=>{
  const app=setup()
  const result={...route(),mode:'departure_range',range_comparison_complete:true}
  try{
    assert.equal(app.animation.receive(result),false)
    assert.equal(await app.animation.terminal(result),null)
    assert.equal(app.requests.length,0)
    assert.equal(app.timers.size,0)
    assert.equal(app.published.length,0)
    assert.equal(app.finishCalls(),0)
    assert.equal(app.plays(),0)
  }finally{app.demo.dispose()}
})

test('five seconds from the first accepted route, no rewinds during comparison, one final replay',async()=>{
  const app=setup(), first=route(), second=route(.06,90), best=route(.05,80)
  try {
    app.animation.receive(first,{comparison_remaining_seconds:5})
    app.animation.receive(second,{comparison_remaining_seconds:4})
    app.animation.receive(best,{comparison_remaining_seconds:2,display_updates:[first,second]})
    app.animation.receive(route(.09,120))
    assert.equal(app.timers.size,1)
    assert.equal(app.requests.length,0)
    await app.tick()
    assert.equal(app.clock(),5000)
    assert.equal(app.paints.length,0) // terminal response still in flight
    assert.equal(app.finishCalls(),0)
    const done=app.animation.terminal(best)
    await flush();app.ack();await app.drain()
    assert.equal(await done,best)
    assert.ok(app.paints.length >= 2)
    for(const [i,paint] of app.paints.entries()) {
      assert.equal(paint.profile,best.flight_profile)
      assert.equal(paint.index,i)
      assert.equal(paint.at,5000+i*500)
    }
    assert.equal(app.animation.receive(route(.05,75)),false)
    assert.equal(app.plays(),1)
    assert.deepEqual(app.published,[best])
  } finally {app.demo.dispose()}
})

test('early exhaustive completion waits only the remaining server time, including a late first poll',async()=>{
  for (const remaining of [4.2,0]) {
    const app=setup(), first=route()
    try {
      app.animation.receive(first,{comparison_remaining_seconds:remaining})
      const done=app.animation.terminal(first)
      if (remaining) assert.equal(app.requests.length,0)
      await flush();app.ack();await app.drain();await done
      assert.equal(app.paints[0].at,remaining*1000)
      assert.equal(app.clock(),app.paints.at(-1).at)
      assert.equal(app.finishCalls(),0)
      assert.equal(app.plays(),1)
    } finally { app.demo.dispose() }
  }
})

test('older nodes get a single finish request before drawing and can still deliver a better final result',async()=>{
  const app=setup(), best=route(.03,80)
  try {
    app.animation.receive(route())
    await app.tick()
    assert.equal(app.finishCalls(),1)
    assert.equal(app.requests.length,0)
    const done=app.animation.terminal(best)
    await flush();app.ack();await app.drain();await done
    assert.equal(app.finishCalls(),1)
    assert.deepEqual(app.published,[best])
  } finally {app.demo.dispose()}
})

test('cancellation, replacement and stale timers cannot draw or replay a withheld route',async()=>{
  for (const early of [true,false]) {
    const app=setup(), first=route()
    try {
      app.animation.receive(first,{comparison_remaining_seconds:3})
      assert.equal(app.animation.receive({...route(.07,70),dataset_id:'other'}),false)
      if (early) app.animation.terminal(first)
      const timer=[...app.timers.values()][0]
      app.obsolete();timer.run();await flush()
      assert.equal(await app.animation.terminal(first),null)
      assert.equal(app.timers.size,0)
      assert.equal(app.requests.length,0)
      assert.equal(app.plays(),0)
      assert.deepEqual(app.published,[])
    } finally {app.demo.dispose()}
  }
})

test('explicit retention picks the verified best without animating earlier geometry',async()=>{
  const app=setup(), first=route(), best=route(.06,70)
  try {
    app.animation.receive(first)
    app.animation.cancel({retain:true,result:best})
    assert.deepEqual(app.published,[best])
    assert.equal(app.requests.length+app.timers.size+app.plays(),0)
    assert.equal(await app.animation.done,null)
  } finally {app.demo.dispose()}
})
