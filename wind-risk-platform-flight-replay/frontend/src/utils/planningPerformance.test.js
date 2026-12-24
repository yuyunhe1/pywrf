import assert from 'node:assert/strict'
import test from 'node:test'
import { unpackPlanningState } from './routePlanning.js'
import { pollRecommendationJob } from './recommendations.js'
import { windProjectionAxes, projectWindVector } from './windProjection.js'
import { createTileQueue } from './tileQueue.js'

test('compact and legacy polls agree without replacing differing fields or losing route samples', () => {
  const analysis = { navigation_allowed: true, samples: [{ lon: 119 }, { lon: 121 }] }
  const flight_profile = { analysis, segments: [{ start_seconds: 0, end_seconds: 500 }] }
  const result = { flight_profile, analysis, segments: flight_profile.segments }
  const compact = { profile_aliases: ['analysis', 'segments'], result: { flight_profile } }
  assert.deepEqual(unpackPlanningState(compact).result, result)
  assert.deepEqual(unpackPlanningState({ result }).result, result)
  assert.ok(!compact.result.analysis)
  compact.result.analysis = { navigation_allowed: false }
  assert.equal(unpackPlanningState(compact).result.analysis.navigation_allowed, false)
})

test('fast initial probes revert to regular polling and stop at completion', async () => {
  let elapsed = 0
  const times = []
  await pollRecommendationJob({
    create: async () => ({ job_id:'active', status:'queued', revision:0 }),
    get: async () => { times.push(elapsed); return { status: times.length === 5 ? 'completed' : 'running', revision:0 } },
    quickPoll:true, initialDisplayDelayMs:0, now:()=>elapsed, wait:async ms=>{ elapsed += ms },
  })
  assert.ok(times[0] <= 200 && times[1] < 750)
  assert.equal(times.at(-1)-times.at(-2),750)
})

test('tile queue relinquishes slots on unload or failure and ignores obsolete completions', async () => {
  const queue = createTileQueue(2), seen = []
  const tiles = Array.from({length: 6}, (_, i) => queue.add({removeAttribute(k) {delete this[k]}}, String(i), () => seen.push(i)))
  assert.deepEqual(tiles.filter(t=>t.src).map(t=>t.src),['0','1'])
  const late = tiles[0].onload
  queue.remove(tiles[0]); queue.remove(tiles[2]); late(); await Promise.resolve()
  assert.equal(tiles[3].src,'3'); assert.equal(tiles[4].src, undefined)
  tiles[1].onerror(new Error('unavailable')); tiles[3].onload(); await Promise.resolve()
  assert.equal(tiles[5].src,'5'); assert.deepEqual(seen,[1,3])
})

test('row and column projection matches full per-vector Web Mercator including pixel offsets', () => {
  let calls=0
  const project = (lat,lon) => {
    calls++
    return [Math.round(10*lon + 63.7),Math.round(80.23-200*Math.asinh(Math.tan(lat*Math.PI/180)))]
  }
  const invert = (x,y) => [(x-63.7)/10, Math.atan(Math.sinh((80.23-y)/200))*180/Math.PI]
  const { xs,ys } = windProjectionAxes({x:3,y:1,xMax:127,yMax:130},3,invert,project)
  assert.ok(calls < 180)
  for (let x=3;x<=127;x+=3) for(let y=1;y<=130;y+=3){
    const [lon,lat]=invert(x,y), dl=lon<0?5:-5, dp=lat<0?5:-5, k=Math.cos(lat/360*(2*Math.PI))
    const a=project(lat,lon+dl), b=project(lat+dp,lon)
    const u=2.4*.17,v=-1.3*.17
    assert.deepEqual(projectWindVector(xs[x],ys[y],.17,[2.4,-1.3,3]),[
      (a[0]-x)/dl/k*u+(b[0]-x)/dp*v, (a[1]-y)/dl/k*u+(b[1]-y)/dp*v,3])
  }
})
