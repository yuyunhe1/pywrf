import test from 'node:test'
import assert from 'node:assert/strict'
import { createSearchFeedback, firstSearchBudget, createBudgetMeter } from './searchFeedback.js'

test('acknowledges submission immediately and samples only reported search work', () => {
  let time=0
  const rows=[], update=createSearchFeedback(s=>rows.push(s),()=>time)
  update({status:'submitting'})
  assert.equal(rows[0].label,'正在提交规划请求')
  update({status:'running',first_search_summary:{status:'preparing'}})
  assert.equal(rows[1].detail,'')
  const searching=forward_expanded=>({status:'running',first_search_summary:{status:'searching',
    forward_expanded,backward_expanded:2,first_solution_budget_seconds:360}})
  update(searching(1));time=1800;update(searching(13))
  assert.equal(rows.length,3)
  time=2000;update(searching(30))
  assert.match(rows.at(-1).detail,/正向扩展 30 个状态.*反向扩展 2 个状态/)
  assert.doesNotMatch(rows.at(-1).detail,/送验|预算|%/)
})

test('visibility uses the unpadded estimate; the 10s allowance is not the long server deadline',()=>{
  const summary={status:'searching',estimated_search_seconds:2.99,first_solution_budget_seconds:600,queue_wait_seconds:3}
  const task={status:'running',elapsed_seconds:10,queue_wait_seconds:2,first_search_summary:summary}
  assert.equal(firstSearchBudget(task),null)
  assert.equal(firstSearchBudget({...task,feasible:true},5000),null)
  summary.estimated_search_seconds=3
  assert.deepEqual(firstSearchBudget(task,undefined,10,123),{used:5,total:13,at:123,comparisonEnds:undefined,reconnecting:false})
  for (const status of ['submitting','queued','cancelled','completed','failed','awaiting_future_confirmation'])
    assert.equal(firstSearchBudget({...task,status}),null)
  for (const stage of ['future_search','baseline_windows','forecast_changed'])
    assert.equal(firstSearchBudget({...task,workflow:{stage}}),null)
  assert.equal(firstSearchBudget({...task,first_search_summary:undefined}),null)
})

test('specified deep search counts down from the server budget and shows the meter even for quick estimates', () => {
  const summary = { status: 'searching', estimated_search_seconds: 2, estimated_budget_seconds: 12,
    first_solution_budget_seconds: 72, deep_search_seconds: 60, search_elapsed_seconds: 10 }
  const state = { status: 'running', elapsed_seconds: 500, first_search_summary: summary }
  assert.equal(firstSearchBudget(state, undefined, 600, 100), null)

  const meter = createBudgetMeter()
  const feedback = []
  const update = createSearchFeedback(value => feedback.push(value), () => 100)
  update(state)
  summary.status = 'deep_search'
  summary.search_elapsed_seconds = 15
  summary.deep_search_remaining_seconds = 58
  update(state)
  const deep = firstSearchBudget(state, undefined, 600, 100)
  assert.equal(deep.used, 15)
  assert.deepEqual(feedback.at(-1), { label:'风速太大，正在深度搜索', detail:'' })
  assert.equal(meter(deep, 100).label, '风速太大，正在深度搜索')
  assert.equal(meter(deep, 100).seconds, 58)
  assert.equal(meter(deep, 40100).seconds, 18)
  assert.equal(meter(deep, 58100).seconds, 0)
  assert.ok(meter(deep, 58100).fraction < 1)

  summary.status = 'found'
  assert.equal(meter(firstSearchBudget({ ...state, feasible: true }, 63100, 660, 58100), 58100).label, '比较可行航线')
  assert.equal(firstSearchBudget({ ...state, status: 'awaiting_future_confirmation' }), null)
})

test('specified estimates prefer the server countdown over browser time and network delay', () => {
  const summary = { status: 'searching', estimated_search_seconds: 8, estimated_budget_seconds: 18,
    first_solution_budget_seconds: 78, deep_search_seconds: 60, search_elapsed_seconds: 6 }
  const state = { status: 'running', elapsed_seconds: 90, first_search_summary: summary }
  const meter = createBudgetMeter()
  const budget = firstSearchBudget(state, undefined, 120, 100)
  assert.equal(meter(budget, 100).seconds, 12)
  const lastNormal = meter(budget, 12100)
  assert.equal(lastNormal.label, '风速太大，正在深度搜索')
  assert.equal(lastNormal.seconds, 60)
  summary.status = 'deep_search'
  summary.search_elapsed_seconds = 22
  const deep = firstSearchBudget(state, undefined, 130, 12100)
  assert.equal(meter(deep, 12100).seconds, 56)
  assert.ok(meter(deep, 12100).fraction > lastNormal.fraction)
})

test('range estimates share the three-second threshold and finish evenly over ten seconds',()=>{
  const task={status:'running',workflow:{stage:'range_search'},first_search_summary:{status:'searching',estimated_search_seconds:2.98}}
  assert.equal(firstSearchBudget(task),null)
  task.first_search_summary.estimated_search_seconds=4.2
  const budget={...firstSearchBudget(task,undefined,2,100),range:true}
  const meter=createBudgetMeter()
  assert.equal(budget.total,15)
  const first=meter(budget,100)
  assert.equal(first.label,'搜索起飞方案')
  const locked={...budget,comparisonEnds:10100}
  const ticks=Array.from({length:11},(_,i)=>meter(locked,100+1000*i))
  assert.equal(ticks[0].label,'比较起飞方案')
  assert.equal(ticks[0].fraction,first.fraction)
  assert.ok(Math.abs(ticks[5].fraction-(first.fraction+ticks[10].fraction)/2)<1e-9)
  assert.equal(meter({...locked,complete:true},10200).fraction,1)
})

test('no regression on wind recalibration, no false 100% on overrun, linear final comparison',()=>{
  const meter=createBudgetMeter(), budget={total:15,used:3,at:1000}
  const start=meter(budget,1000).fraction
  assert.ok(start>0)
  assert.equal(meter({...budget,total:55},1100).fraction,start)
  assert.equal(meter({...budget,reconnecting:true},3900).fraction,start)
  const over=meter(budget,30000)
  assert.equal(over.seconds,null)
  assert.ok(over.fraction<1)
  const final={...budget,comparisonEnds:35000}
  const ticks=[0,1,2,3,4,5].map(i=>meter(final,30000+i*1000).fraction)
  assert.equal(ticks[0],over.fraction)
  for(let i=2;i<6;i++)assert.ok(Math.abs(ticks[i]-ticks[i-1]-(ticks[1]-ticks[0]))<1e-10)
  assert.ok(ticks[5]<1)
  assert.equal(meter({...final,complete:true},35100).fraction,1)
})

test('future search shows its current phase without repeating the original search explanation',()=>{
  const rows=[], update=createSearchFeedback(s=>rows.push(s))
  update({status:'running',first_search_summary:{status:'searching',forward_expanded:100}})
  update({status:'running',workflow:{stage:'future_search',requested_status:'unknown'}})
  assert.deepEqual(rows.at(-1), { label:'正在比较未来起飞时刻', detail:'' })
})


test('range estimate reflects actual work, not a second charge for upload, queue or loading',()=>{
  const state={status:'running',elapsed_seconds:6,queue_wait_seconds:1,
    first_search_summary:{mode:'departure_range',status:'searching',estimated_search_seconds:4.3,
      range_phase:'probe',probe_seconds:4,round_started_seconds:2,queue_wait_seconds:1}}
  const budget=firstSearchBudget(state,undefined,24,100)
  assert.equal(budget.used,4)
  assert.equal(budget.total,15)
  const meter=createBudgetMeter()
  assert.equal(meter(budget,100).seconds,11)
  const long=meter(budget,3100)
  assert.equal(long.seconds,null)
  assert.match(long.detail,/已用/)
  state.first_search_summary.range_phase='deep'
  state.elapsed_seconds=49
  const deeper=meter(firstSearchBudget(state,undefined,100,4100),4100)
  assert.equal(deeper.label,'深入搜索')
  assert.ok(deeper.fraction>=long.fraction && deeper.fraction<.75)
  state.feasible=true
  state.first_feasible_elapsed_seconds=48
  const finishing=firstSearchBudget(state,13100,101,4100)
  assert.equal(meter(finishing,4100).seconds,9)
  assert.equal(meter(finishing,8100).seconds,5)
  assert.equal(meter({...finishing,complete:true},13110).fraction,1)
})

test('a quick estimate cannot hide a slow cold start or report a false deadline in a blocked corridor',()=>{
  const summary={mode:'departure_range',range_phase:'screen',status:'searching',estimated_search_seconds:.6,
    screen_frames:4,screen_total:15}
  const state={first_search_summary:summary,status:'running',elapsed_seconds:.1}
  assert.equal(firstSearchBudget(state),null)
  state.elapsed_seconds=6
  const meter=createBudgetMeter()
  assert.equal(meter(firstSearchBudget(state,undefined,9,10),10).detail,'风场 4/15')
  Object.assign(summary,{range_phase:'probe',anchor_delay:true})
  const duration=meter(firstSearchBudget(state,undefined,9,20),20)
  assert.equal(duration.seconds,null)
  assert.equal(duration.label,'查找低风通道')
})

test('a corridor pass reserves a short poll and one comparison, not a full failed search round',()=>{
  const task={status:'running',elapsed_seconds:.4,first_search_summary:{mode:'departure_range',
    status:'searching',range_phase:'corridors',estimated_search_seconds:20,screen_seconds:.05,direct_minutes:0}}
  const budget=firstSearchBudget(task,undefined,2,100)
  assert.equal(createBudgetMeter()(budget,100).seconds,11)
})

test('range masks and deep search report real work instead of counting down a stale 15 s estimate',()=>{
  const summary={mode:'departure_range',status:'searching',estimated_search_seconds:14.67,compared_departure_minutes:49}
  const state={status:'running',elapsed_seconds:1184,first_search_summary:summary}
  const meter=createBudgetMeter()
  for(const phase of ['reachability','grid','deep']) {
    summary.range_phase=phase
    const reading=meter(firstSearchBudget(state,undefined,1184,1),1)
    assert.equal(reading.seconds,null)
    assert.ok(reading.fraction<1)
    if(phase==='deep')assert.match(reading.detail,/49 个时刻/)
  }
})
