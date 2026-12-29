import test from 'node:test'
import assert from 'node:assert/strict'
import { departureFrame, selectedDepartureFrame } from './departureFrame.js'

const utc = stamp => new Date(stamp).toISOString().slice(0, 16).replace('T', ' ')

test('WRF departures snap to the ten-minute observation at or before departure', () => {
  const rows = [
    { label: '2026-12-28 23:10 北京时间', valid_time: '2026-12-28 15:10 UTC', cycle: '2026-12-28 06:00 UTC', forecast_hour: 550 / 60 },
    { label: '2026-12-28 23:20 北京时间', valid_time: '2026-12-28 15:20 UTC', cycle: '2026-12-28 06:00 UTC', forecast_hour: 560 / 60 },
  ]
  const selected = { source: 'wrf', cycle: '2026-12-28 06:00 UTC', forecastHour: 47.5 }
  // 23:27 北京时间 is 15:27 UTC; it must use 15:20 UTC, not the next 15:30 frame.
  const departure = Date.parse('2026-12-28T15:27:00Z')
  assert.equal(departureFrame(selected, rows, departure), rows[1])
  assert.equal(departureFrame(selected, rows, Date.parse('2026-12-28T15:20:00Z')), rows[1])
  assert.equal(departureFrame(selected, rows, Date.parse('2026-12-28T15:19:59Z')), rows[0])
})

test('WRF never bridges a missing ten-minute interval or falls back to another cycle', () => {
  const rows = [
    { label: '2026-12-28 23:20 北京时间', valid_time: '2026-12-28 15:20 UTC', cycle: '2026-12-28 00:00 UTC', forecast_hour: 920 / 60 },
  ]
  const selected = { source: 'wrf', cycle: '2026-12-28 06:00 UTC', forecastHour: 47.5 }
  assert.throws(() => departureFrame(selected, rows, Date.parse('2026-12-28T15:27:00Z')),
    /没有对应的风场数据/)
  assert.throws(() => departureFrame({ ...selected, cycle: '2026-12-29 00:00 UTC' }, rows,
    Date.parse('2026-12-28T15:27:00Z')), /没有对应的风场数据/)
})

test('GFS uses a catalogue row when the exact cycle observation is listed', () => {
  const rows = [
    { label: '2026-12-29 00:00 北京时间', valid_time: '2026-12-28 16:00 UTC', cycle: '2026-12-28 06:00 UTC', forecast_hour: 10 },
  ]
  const selected = { source: 'gfs', cycle: '2026-12-28 06:00 UTC', forecastHour: 10 }
  const frame = departureFrame(selected, rows, Date.parse('2026-12-28T16:40:00Z'))
  assert.equal(frame, rows[0])
  assert.equal(frame.valid_time, utc(Date.parse('2026-12-28T16:00:00Z')) + ' UTC')
})

test('GFS asks for the started current hour omitted from the catalogue', () => {
  const rows = [
    { label: '2026-12-29 00:00 北京时间', valid_time: '2026-12-28 16:00 UTC', cycle: '2026-12-28 06:00 UTC', forecast_hour: 10 },
  ]
  const selected = { source: 'gfs', cycle: '2026-12-28 06:00 UTC', forecastHour: 10 }
  const departure = Date.parse('2026-12-28T15:40:00Z')
  const frame = departureFrame(selected, rows, departure)
  assert.deepEqual(frame, {
    cycle: '2026-12-28 06:00 UTC', forecast_hour: 9,
    valid_time: '2026-12-28 15:00 UTC', label: '2026-12-28 23:00 北京时间',
  })
})

test('GFS rejects times that do not belong to an integral hour of the selected cycle', () => {
  const selected = { source: 'gfs', cycle: '2026-12-28 06:00 UTC', forecastHour: 10 }
  assert.throws(() => departureFrame(selected, [], Date.parse('2026-12-28T05:00:00Z')), /没有对应的风场数据/)
  const farFuture = Date.now() + 5 * 3600000
  assert.throws(() => departureFrame(selected, [], farFuture), /没有对应的风场数据/)
})

test('default departure preserves the displayed GFS or WRF frame across midnight and cycle changes', () => {
  for (const minutes of [720, 730]) {
    const row = { label: minutes === 720 ? '2026-12-29 02:00 北京时间' : '2026-12-29 02:10 北京时间',
      cycle: '2026-12-28 06:00 UTC', forecast_hour: minutes / 60 }
    const selected = { validTime: row.label, cycle: row.cycle, forecastMinutes: minutes }
    const other = { ...row, cycle: '2026-12-28 00:00 UTC', forecast_hour: row.forecast_hour + 6 }
    assert.equal(selectedDepartureFrame(selected, [other, row]), row)
    assert.throws(() => selectedDepartureFrame(selected, [other]), /预报已更新/)
  }
})
