import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { baseParse } from '@vue/compiler-dom'
import { departureRangeBounds, recommendedRangeRequest, createDepartureRangePrompt, futureDepartureBounds } from './departureRange.js'
import { createCustomRouteDrawingController } from './customRouteDrawing.js'

const now=Date.parse('2026-11-16T07:00Z')
const settings=()=>({departureStartAt:'2026-11-16T16:00',departureEndAt:'2026-11-16T18:00',requiredWaypoints:[]})
const selection={source:'wrf',level:'100m AGL'}
const points=[[117,30],[117.2,30.1],[117.5,30.3]]

function harness() {
  const range=settings(), requests=[]
  let state, dialog
  const drawing=createCustomRouteDrawingController({
    now:()=>now, onChange:value=>{state=value},
    save:()=>assert.fail('draft must never be saved automatically'),
    onComplete:payload=>{range.requiredWaypoints=payload.points},
  })
  drawing.begin()
  points.forEach(point=>drawing.add(point))
  const prompt=createDepartureRangePrompt({now:()=>now,onChange:value=>{dialog=value},
    complete:()=>drawing.complete(selection),
    recommend:bounds=>{
      assert.equal(state.active,false)
      requests.push(recommendedRangeRequest({...range,...bounds},now))
    }})
  return {drawing,prompt,requests,get state(){return state},get dialog(){return dialog}}
}

test('finishing opens the required range prompt; cancelling preserves every editable waypoint',async()=>{
  const app=harness()
  app.prompt.open('drawing')
  assert.equal(app.dialog,'drawing')
  assert.equal(app.requests.length,0)
  app.prompt.cancel()
  await app.prompt.confirm(settings())  // delayed confirmation from a closed prompt
  assert.equal(app.dialog,null)
  assert.deepEqual(app.state.points,points)
  assert.equal(app.state.active,true)
  assert.equal(app.requests.length,0)
})

test('only one confirmation submits after drawing completes with ordered anchors and Beijing minute bounds',async()=>{
  const app=harness()
  app.drawing.move(1,[117.21,30.11])
  app.prompt.open('drawing')
  await Promise.all([app.prompt.confirm(settings()),app.prompt.confirm(settings())])
  assert.equal(app.requests.length,1)
  const request=app.requests[0]
  assert.equal(request.mode,'departure_range')
  assert.deepEqual(request.required_waypoints,[[117,30],[117.21,30.11],[117.5,30.3]])
  assert.equal(request.departure_start_at,'2026-11-16T08:00:00.000Z')
  assert.equal(request.departure_end_at,'2026-11-16T10:00:00.000Z')
})

test('missing, reversed or past bounds leave the prompt and geometry available; a valid retry launches',async()=>{
  const app=harness()
  app.prompt.open('drawing')
  for(const invalid of [{departureStartAt:''},{departureEndAt:''},{departureStartAt:'2026-11-16T14:59'},
      {departureEndAt:'2026-11-16T15:10'}]) {
    await assert.rejects(app.prompt.confirm({...settings(),...invalid}))
    assert.equal(app.dialog,'drawing')
    assert.deepEqual(app.state.points,points)
  }
  assert.equal(app.requests.length,0)
  await app.prompt.confirm(settings())
  assert.equal(app.requests.length,1)
})

test('single-minute range is valid, and a failed geometry confirmation cannot submit a recommendation',async()=>{
  const range={...settings(),departureEndAt:settings().departureStartAt}
  assert.equal(futureDepartureBounds(range,now).departure_end_at,departureRangeBounds(range,now).departure_start_at)
  const app=harness();app.drawing.clear();app.prompt.open('drawing')
  await app.prompt.confirm(range)
  assert.equal(app.requests.length,0)
  assert.equal(app.state.active,true)
})

test('reopening the time dialog uses confirmed waypoints without completing a second drawing',async()=>{
  const app=harness();app.prompt.open('drawing');await app.prompt.confirm(settings())
  app.prompt.open('replan')
  await app.prompt.confirm({...settings(),departureEndAt:'2026-11-16T19:20'})
  assert.equal(app.requests.length,2)
  assert.deepEqual(app.requests[1].required_waypoints,points)
  assert.equal(app.requests[1].departure_end_at,'2026-11-16T11:20:00.000Z')
})

test('disposing the drawing while confirmation finishes cannot start an obsolete job',async()=>{
  let finish, calls=0
  const prompt=createDepartureRangePrompt({now:()=>now,onChange:()=>{},
    complete:()=>new Promise(resolve=>{finish=resolve}),recommend:()=>{calls++}})
  prompt.open('drawing')
  const submitted=prompt.confirm(settings())
  prompt.cancel()
  finish({points})
  await submitted
  assert.equal(calls,0)
})

const allNodes=node=>[node,...(node.children||[]).flatMap(allNodes)]
const attribute=(node,name)=>node.props?.find(p=>p.type===6&&p.name===name)?.value?.content
const model=node=>node.props?.find(p=>p.type===7&&p.name==='model')?.exp?.content
test('the recommended panel omits the range checkbox; the dialog owns both required minute inputs',()=>{
  const tree=name=>allNodes(baseParse(parse(readFileSync(new URL('../components/'+name+'.vue',import.meta.url),'utf8')).descriptor.template.content))
  const nodes=tree('ControlPanel')
  const recommended=allNodes(nodes.find(n=>n.tag==='section'&&attribute(n,'class')==='route-recommendation-section'))
  assert.ok(!recommended.some(n=>n.tag==='input'&&attribute(n,'type')==='checkbox'))
  assert.ok(!recommended.some(n=>attribute(n,'type')==='datetime-local'))
  const inputs=tree('DepartureRangeDialog').filter(n=>n.tag==='DepartureTimePicker')
  assert.deepEqual(inputs.map(model),['start','end'])
  assert.ok(nodes.find(n=>n.tag==='DepartureRangeDialog')?.props.some(p=>p.name==='single'))
  assert.equal(tree('DepartureRangeDialog').filter(n=>attribute(n,'native-type')==='submit').length,1)
  const picker=tree('DepartureTimePicker')
  assert.deepEqual(picker.filter(n=>n.tag==='DepartureWheelColumn').map(n=>attribute(n,'label')),['日期','小时','分钟'])
  assert.ok(!picker.some(n=>n.tag==='button'||n.tag==='el-button'))
})
