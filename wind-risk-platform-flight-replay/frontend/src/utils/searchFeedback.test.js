import test from 'node:test'
import assert from 'node:assert/strict'
import { createSearchFeedback } from './searchFeedback.js'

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
  assert.match(rows.at(-1).detail,/正向扩展 30 个状态.*反向扩展 2 个状态.*360 秒/)
  assert.doesNotMatch(rows.at(-1).detail,/送验|%/)
})

test('future search drops previous counters and distinguishes unknown from an origin wind block',()=>{
  const rows=[], update=createSearchFeedback(s=>rows.push(s))
  update({status:'running',first_search_summary:{status:'searching',forward_expanded:100}})
  update({status:'running',workflow:{stage:'future_search',requested_status:'unknown'}})
  assert.equal(rows.at(-1).detail,'指定时刻的路线尚未确认')
  const blocked=[]
  createSearchFeedback(s=>blocked.push(s))({status:'running',workflow:{stage:'future_search',requested_status:'blocked',requested_reason:'origin_wind_limit'}})
  assert.equal(blocked[0].detail,'指定时刻起点风速达到上限')
})
