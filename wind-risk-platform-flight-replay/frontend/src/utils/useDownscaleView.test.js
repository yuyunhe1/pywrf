import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useDownscaleView } from './useDownscaleView.js'

const result = { status: 'completed', job_id: 'a' }
const catalogue = {
  source: 'WRF 自定义降尺度', forecast_revision: 'isolated', levels: ['100m AGL', '200m AGL'],
  valid_times: [0, 10].map((m, i) => ({ cycle: '2031-01-01 00:00 UTC', label: `time${i}`,
    valid_time: `2031-01-01 03:${i}0 UTC`, forecast_hour: 3 + m / 60, forecast_minutes: 180 + m })),
}
const defer = () => {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { resolve, promise }
}

test('custom view has an independent catalogue; changing forecast clears it and never changes the planning level', async () => {
  const selected = []
  const view = useDownscaleView({ times: async () => catalogue, frame: async (id, target) => ({ id, ...target }),
    onSource: source => selected.push(source), onError: assert.fail })
  assert.ok(await view.open(result, '850 hPa'))
  assert.equal(view.fields.value.level, '100m AGL')
  view.selection.level = '200m AGL'
  view.selection.validTime = 'time1'
  assert.ok(!view.current.value)
  assert.ok(await view.load())
  assert.equal(view.fields.value.forecastMinutes, 190)
  assert.equal(view.fields.value.level, '200m AGL')
  assert.ok(view.current.value)
  view.selection.source = 'gfs'
  assert.deepEqual(selected, ['gfs'])
  assert.equal(view.job.value, null)
  assert.ok(!view.fields.value)
})

test('late custom frames cannot replace another job or restore an exited area', async () => {
  const first = defer(), last = defer()
  const view = useDownscaleView({ times: async () => catalogue,
    frame: async (id, selected) => id === 'a' ? first.promise : selected.forecastMinutes > 180 ? last.promise : { id },
    onError: assert.fail })
  const opening = view.open(result, '100m AGL')
  await Promise.resolve()
  assert.ok(await view.open({ ...result, job_id: 'b' }, '100m AGL'))
  first.resolve({ id: 'a' })
  assert.equal(await opening, false)
  assert.equal(view.fields.value.id, 'b')
  view.selection.validTime = 'time1'
  const late = view.load()
  view.exit()
  last.resolve({ id: 'b' })
  assert.equal(await late, false)
  assert.ok(!view.fields.value)
  assert.ok(!view.loading.value)
})
