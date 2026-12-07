import test from 'node:test'
import assert from 'node:assert/strict'
import { createMapCatalogueLoader, mapSelection, waitForMapSelection, weatherTimeParams } from './mapSelection.js'
import { createPageRouteCache } from './pagePlanning.js'

const flush = () => new Promise(resolve => setImmediate(resolve))

test('only the last A catalogue can commit after A → B → A, even when old transports ignore abort',async()=>{
  const calls=[]
  const loader=createMapCatalogueLoader((source,signal)=>new Promise((resolve,reject)=>{
    calls.push({source,signal,resolve,reject})
  }))
  const accepted=[]
  const select=async source=>{
    const data=await loader.fetch(source)
    if (data) accepted.push(data.forecast_revision)
  }
  const first=select('gfs'); await flush()
  const second=select('wrf'); await flush()
  const last=select('gfs'); await flush()
  calls[2].resolve({forecast_revision:'current'})
  calls[1].reject(Error('old WRF 503'))
  calls[0].resolve({forecast_revision:'old'})
  await Promise.all([first,second,last])
  assert.deepEqual(accepted,['current'])
  assert.deepEqual(calls.map(call=>call.signal.aborted),[true,true,false])
})

test('rapid choices start one catalogue load and abort the superseded frame before transmission',async()=>{
  const sent=[]
  const loader=createMapCatalogueLoader(async source=>{sent.push(source); return {source}})
  const requests=['gfs','wrf','gfs','wrf'].map(source=>loader.fetch(source,{settleMs:10}))
  assert.deepEqual(await Promise.all(requests),[null,null,null,{source:'wrf'}])
  assert.deepEqual(sent,['wrf'])
  const previous=new AbortController()
  const stale=waitForMapSelection(previous.signal,50)
  previous.abort()
  assert.equal(await stale,false)
  assert.equal(await waitForMapSelection(new AbortController().signal,1),true)
})

test('requests derive cycle and exact minute from the selected map catalogue including forecast hour zero',()=>{
  const selected={source:'wrf',level:'100m AGL',validTime:'selected',cycle:'old GFS 06Z',forecastHour:5}
  const catalogue={source:'WRF cache',levels:[selected.level],forecast_revision:'map-version',
    valid_times:[{label:'selected',cycle:'WRF 00Z',forecast_hour:0,forecast_minutes:0}]}
  assert.equal(mapSelection(selected,{...catalogue,source:'GFS GRIB2'}),null)
  assert.equal(mapSelection({...selected,validTime:'stale'},catalogue),null)
  const map=mapSelection(selected,catalogue)
  assert.deepEqual(weatherTimeParams(map),{cycle:'WRF 00Z',forecast_minutes:0})
  assert.equal(map.mapRevision,'map-version')
  catalogue.valid_times[0]={label:'selected',cycle:'WRF 00Z',forecast_hour:1/3,forecast_minutes:20}
  assert.deepEqual(weatherTimeParams(mapSelection(selected,catalogue)),{cycle:'WRF 00Z',forecast_minutes:20})
})

test('a cached plan cannot bypass map revision checks after a local catalogue change',()=>{
  const cache=createPageRouteCache()
  const plan={points:[[1,1],[2,2]],analysis:{navigation_allowed:true}}
  const request={source:'wrf',level:'100m AGL',cycle:'00Z',forecast_minutes:20,map_revision:'map-A',
    start:plan.points[0],end:plan.points[1],planning_strategy:'wind_avoidance'}
  const version={planning_runtime_id:'server',forecast_revision:'server-stable'}
  cache.put(request,version,plan)
  assert.ok(cache.get(request,version))
  assert.equal(cache.get({...request,map_revision:'map-B'},version),undefined)
})
