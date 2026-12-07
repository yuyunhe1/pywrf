import test from 'node:test'
import assert from 'node:assert/strict'
import { availableDepartureMinutes, changeDeparturePart, fitDeparture } from './departurePicker.js'

const cycle = '2026-12-01 00:00 UTC'
const state = (source, hours, now) => availableDepartureMinutes({
  source: source === 'gfs' ? 'GFS GRIB2' : 'WRF cache',
  forecast_hours_by_cycle:{[cycle]:hours},
}, {source,cycle}, Date.parse(now))

test('WRF minutes intersect the selected run, remaining Beijing minutes and three calendar days', () => {
  const hours=Array.from({length:500},(_,i)=>i/6)
  const times=state('wrf',hours,'2026-12-01T23:59:20+08:00')
  assert.equal(times[0],'2026-12-02T00:00')
  assert.equal(times.at(-1),'2026-12-03T23:59')
  assert.equal(times.length,2*24*60)
  assert.deepEqual(state('wrf',[0,1/6],'2026-12-01T08:09:30+08:00'),['2026-12-01T08:10'])
  assert.deepEqual(state('wrf',[0,1/6],'2026-12-02T08:00:00+08:00'),[])
})

test('unavailable WRF frames and missing GFS interpolation hours stay out of the wheels', () => {
  const wrf=state('wrf',[0,2/6],'2026-12-01T08:09:00+08:00')
  assert.deepEqual(wrf,['2026-12-01T08:09','2026-12-01T08:20'])
  const gfs=state('gfs',[1,2,4],'2026-12-01T09:59:00+08:00')
  assert.deepEqual(gfs,['2026-12-01T09:59','2026-12-01T10:00','2026-12-01T12:00'])
  assert.deepEqual(availableDepartureMinutes({source:'GFS GRIB2',forecast_hours_by_cycle:{[cycle]:[1]}},
    {source:'wrf',cycle},Date.parse('2026-12-01T00:00Z')),[])
})

test('changing a column preserves lower units where available and clamps within the selected column', () => {
  const times=['2026-12-01T23:55','2026-12-02T00:10','2026-12-02T01:55','2026-12-02T02:00']
  assert.equal(changeDeparturePart(times[0],'date','2026-12-02',times),times[3])
  assert.equal(changeDeparturePart(times[2],'hour','00',times),times[1])
  assert.equal(changeDeparturePart(times[3],'minute','00',times),times[3])
  assert.equal(fitDeparture(times[0],times.slice(2)),times[2])
})
