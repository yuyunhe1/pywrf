import test from 'node:test'
import assert from 'node:assert/strict'
import { AWAITING_FUTURE_CONFIRMATION, createFutureSearchConsent, createRangeComparison, pollRecommendationJob, pollDepartureRange } from './recommendations.js'
import { createPagePlanningGate } from './pagePlanning.js'
import { createCustomRouteDrawingController } from './customRouteDrawing.js'

const route = { points: [[1,2],[3,4]], analysis: { navigation_allowed: true } }

test('range results wait out one server comparison, never ten seconds per improvement', async () => {
  let clock=0
  const comparison=createRangeComparison({ now:()=>clock, wait:async ms=>{clock+=ms} })
  assert.equal(comparison.observe({feasible:false}),undefined)
  clock=1200
  assert.equal(comparison.observe({feasible:true,comparison_remaining_seconds:9}),10200)
  clock=5000
  assert.equal(comparison.observe({feasible:true,comparison_remaining_seconds:8}),10200)
  await comparison.settle()
  assert.equal(clock,10200)
  clock=16000
  await comparison.settle()
  assert.equal(clock,16000)
  const stopped=createRangeComparison()
  stopped.observe({feasible:true,comparison_remaining_seconds:10})
  await assert.rejects(stopped.settle(AbortSignal.abort()),{name:'AbortError'})
})

test('range polls stay light, accept a final profile after suppressed intermediate revisions',async()=>{
  let clock=0
  const calls=[],revisions=[]
  const result=await pollRecommendationJob({
    create:async()=>({job_id:'range',status:'running',revision:1,result:route,comparison_remaining_seconds:10}),
    get:async()=>{
      calls.push(clock)
      return clock<10100 ? {status:'running',revision:2,comparison_remaining_seconds:Math.max(0,10-clock/1000)}
        : {status:'completed',revision:3,result:{...route,selection_revision:8}}
    },
    now:()=>clock, wait:async ms=>{clock+=ms}, initialDisplayDelayMs:0,
    onCandidate:(_,state)=>revisions.push(state.revision),
  })
  assert.deepEqual(revisions,[1,3])
  assert.equal(result.result.selection_revision,8)
  assert.ok(calls.length<=7 && clock<10400)
})
const offer = (id, kind = 'first_solution_deadline') => ({ job_id: `job-${id}`, status: AWAITING_FUTURE_CONFIRMATION,
  workflow: { stage: AWAITING_FUTURE_CONFIRMATION, confirmation_id: id, requested_reason: kind,
    requested_departure_at: '2026-12-14T05:50:00Z', requested_reason_message: '搜索时限内未找到可行航线。' } })

test('an awaiting job keeps its owner polling and never submits a decision automatically', async () => {
  const status = offer('awaiting')
  let current, submissions = 0, released = false, polls = 0
  const choices = createFutureSearchConsent({ onChange: value => { current = value },
    submit: async (_id, confirmationId, choice) => {
      submissions++; assert.equal(confirmationId, 'awaiting'); assert.equal(choice, false)
    }, errorMessage: reason => reason.message })
  const result = await pollRecommendationJob({
    create: async () => ({ ...status, revision: 0, workflow_revision: 1 }),
    onCreated: () => () => { released = true }, onStatus: state => choices.update(state),
    onCandidate: () => assert.fail('a prompt is not a route'),
    wait: async () => {
      assert.equal(released, false)
      if (!polls) { assert.equal(submissions, 0); assert.equal(current.confirmationId, 'awaiting') }
      else await choices.decide(false)
    },
    get: async () => ++polls === 1 ? { ...status, workflow: null, workflow_revision: 1 }
      : { status: 'completed', revision: 0, workflow_revision: 2, workflow: { stage: 'future_declined' } },
    cancel: async () => assert.fail('decline is a completed decision'),
  })
  assert.equal(submissions, 1)
  assert.equal(current, null)
  assert.equal(result.workflow.stage, 'future_declined')
  assert.ok(released)
})

test('specified polling wakes at both server deadlines and defers the future decision to the owner', async () => {
  const delays = []
  const states = [
    { status:'running', first_search_summary:{status:'searching', estimated_budget_seconds:15, search_elapsed_seconds:14.75} },
    { status:'running', first_search_summary:{status:'deep_search', deep_search_remaining_seconds:.125} },
    { status:AWAITING_FUTURE_CONFIRMATION, workflow_revision:2, workflow:offer('clock').workflow },
    { status:'completed', workflow_revision:3, workflow:{stage:'future_declined'} },
  ]
  await pollRecommendationJob({
    create: async () => ({job_id:'clock', workflow_revision:1, workflow:{stage:'specified_search'}, ...states.shift()}),
    get: async () => states.shift(), wait:async ms=>delays.push(ms), intervalMs:750,
  })
  assert.deepEqual(delays, [290, 165, 750])
})

test('the future search prompt distinguishes wind search limits from other outcomes', () => {
  let current
  const choices = createFutureSearchConsent({ onChange: value => { current = value } })
  choices.update(offer('deadline', 'first_solution_deadline'))
  assert.equal(current.windLimited, true)
  assert.equal(current.choice, null)
  choices.update(offer('deep-deadline', 'deep_search_deadline'))
  assert.equal(current.windLimited, true)
  choices.update(offer('wind', 'origin_wind_limit'))
  assert.equal(current.windLimited, true)
  for (const reason of ['data_insufficient', 'resource_limit', 'arrival_labels']) {
    choices.update(offer(reason, reason))
    assert.equal(current.windLimited, false)
  }
})

test('a failed confirmation can be retried, and duplicate clicks or stale responses cannot change another offer', async () => {
  const requests = []
  let current
  const choices = createFutureSearchConsent({ onChange: value => { current = value }, errorMessage: reason => reason.message,
    submit: (id, token, choice, signal) => new Promise((resolve, reject) => requests.push({ id, token, choice, signal, resolve, reject })) })
  const first = new AbortController()
  choices.update(offer('first'), first.signal)
  const offline = choices.decide(true)
  await choices.decide(false)
  assert.equal(requests.length, 1)
  requests[0].reject(new Error('连接暂不可用'))
  await offline
  assert.equal(current.choice, null)
  assert.equal(current.error, '连接暂不可用')

  const retry = choices.decide(true)
  first.abort()
  choices.reset()
  choices.update(offer('second'))
  requests[1].resolve()
  await retry
  assert.equal(current.confirmationId, 'second')
  const accepted = choices.decide(true)
  requests[2].resolve()
  await accepted
  choices.update(offer('second'))
  assert.equal(current, null)
  assert.equal(requests.length, 3)
})

test('declining during a connection failure closes the prompt and cancels the page task', async () => {
  let current, cancelled = 0
  const choices = createFutureSearchConsent({ onChange: value => { current = value },
    submit: async () => { throw new Error('offline') }, onDeclineFailure: () => { cancelled++ } })
  choices.update(offer('offline'))
  await choices.decide(false)
  assert.equal(current, null)
  assert.equal(cancelled, 1)
})

test('a forecast change invalidates a retained route before terminal publication',async()=>{
  let candidates=0,publications=0
  await assert.rejects(pollRecommendationJob({initialDisplayDelayMs:0,
    create:async()=>({job_id:'range',status:'running',revision:1,result:route,workflow_revision:1,
      workflow:{mode:'departure_range',stage:'range_search'}}),
    get:async()=>({job_id:'range',status:'cancelled',revision:2,result:route,workflow_revision:2,
      workflow:{mode:'departure_range',stage:'forecast_changed'}}),
    cancel:async()=>{},wait:async()=>{},onCandidate:()=>candidates++,onProgress:()=>publications++
  }),{name:'AbortError'})
  assert.equal(candidates,1)
  assert.equal(publications,1)
})
test('future recommendations never auto-publish an official route', async () => {
  let published = 0, latest
  const workflow = { stage: 'future_search', recommendations: [{ id: 'future', first_departure_at: '2026-11-08T09:00Z' }] }
  const result = await pollRecommendationJob({ create: async () => ({ job_id:'test', status:'completed', revision:0,
    workflow_revision:1,workflow }), get: async () => {}, cancel: async () => {},
    onProgress: () => published++, onWorkflow: value => { latest = value } })
  assert.equal(published, 0)
  assert.equal(result.result, undefined)
  assert.deepEqual(latest, workflow)
})

test('specified route retains 30 second and final publication cadence', async () => {
  let time = 0, polls = 0
  const publications = []
  const result = await pollRecommendationJob({ now: () => time, intervalMs:10000,
    create: async () => ({ job_id:'test',status:'running',revision:1,result:route }),
    get: async () => ++polls < 4 ? { status:'running',revision:2,result:{ ...route, cost:1 } }
      : { status:'completed',revision:3,result:{ ...route, cost:0 } },
    cancel: async () => {}, wait: async ms => { time += ms }, onProgress: value => publications.push([time,value.cost]) })
  assert.deepEqual(publications, [[30000,1],[40000,0]])
  assert.equal(result.result.cost,0)
})

test('older workflow revisions cannot restore stale recommendations', async () => {
  const workflows = []
  await pollRecommendationJob({ create:async () => ({ job_id:'a',status:'running',workflow_revision:3,
    workflow:{ recommendations:[] } }), get:async () => ({ status:'completed',workflow_revision:2,workflow:{ recommendations:[{id:'old'}] } }),
    cancel:async () => {}, wait:async () => {}, onWorkflow: value => workflows.push(value) })
  assert.deepEqual(workflows,[{recommendations:[]}])
})

test('completing a drawing evaluates ordered geometry without saving it', async () => {
  let saved = 0, evaluated, state
  const drawing = createCustomRouteDrawingController({ save:async () => { saved++ }, onChange:value => { state=value },
    onComplete:async payload => { evaluated=payload } })
  drawing.begin();drawing.add([117,30]);drawing.add([118,31]);drawing.move(1,[118.1,31])
  await drawing.complete({source:'wrf',level:'100m AGL'})
  assert.equal(saved,0)
  assert.deepEqual(evaluated.points,[[117,30],[118.1,31]])
  assert.equal(state.active,false)
})

test('a failed drawing evaluation keeps its draft editable and retryable', async () => {
  let state
  const drawing = createCustomRouteDrawingController({ onChange:value => { state=value }, onComplete:async () => { throw new Error('network') } })
  drawing.begin();drawing.add([117,30]);drawing.add([118,31])
  await drawing.complete({source:'gfs',level:'100m AGL'})
  assert.equal(state.active,true)
  assert.equal(state.saving,false)
  assert.equal(state.error,'network')
  assert.equal(state.points.length,2)
})

test('a suspended range tab obtains a fresh sequence once and publishes only the resumed result',async()=>{
  const released=[], submitted=[], selected=[]
  let sequence=0
  const gate=createPagePlanningGate({ owner:{clientId:'page',nextSequence:()=>++sequence},
    cancelPage:async (_,seq)=>{released.push(seq); return {compute_finished:true}} })
  const output=await gate.run(owner=>{
    const payload={departure_end_at:'2026-12-25T03:00:00Z',cycle:'same',required_waypoints:route.points,
      client_instance_id:owner.client_instance_id,client_request_sequence:owner.client_request_sequence}
    return pollDepartureRange(payload,owner,body=>pollRecommendationJob({signal:owner.signal,
      create:async()=>{submitted.push(body);return {job_id:`job-${body.client_request_sequence}`,status:'running',revision:0}},
      wait:async()=>{},cancel:async()=>assert.fail('expired job was already stopped'),
      get:async id=>id==='job-1'?{status:'cancelled',cancel_reason:'owner_timeout',revision:4}
        :{status:'completed',revision:1,result:route},onCandidate:r=>selected.push(r),
    }),null,()=>Date.parse('2026-12-24T09:38:47Z'))
  })
  assert.deepEqual(submitted[1],{...submitted[0],client_request_sequence:2})
  assert.deepEqual(released,[1,2]);assert.deepEqual(selected,[route]);assert.equal(output.result,route)
})

test('owner recovery cannot revive a user cancellation, expired interval or superseded route', async()=>{
  for (const mode of ['cancel','expired','aborted','twice']) {
    const controller=new AbortController()
    let count=0
    const owner={signal:controller.signal,renewSequence:async()=>{if(mode==='aborted')controller.abort();return 2}}
    const payload={departure_end_at:mode==='expired'?'2026-12-24T07:00:00Z':'2026-12-25T03:00:00Z'}
    await assert.rejects(pollDepartureRange(payload,owner,()=>pollRecommendationJob({
      create:async()=>({job_id:`job-${++count}`,status:'cancelled',cancel_reason:mode==='cancel'?undefined:'owner_timeout'}),
    }),null,()=>Date.parse('2026-12-24T09:38:47Z')),mode==='expired'?/已过/:mode==='twice'?/连接中断/:{name:'AbortError'})
    assert.equal(count,mode==='twice'?2:1)
  }
})
