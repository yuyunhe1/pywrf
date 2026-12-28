import assert from 'node:assert/strict'
import { test } from 'node:test'
import { canUpdateDownscaleJob, centeredDownscaleBounds, checkDownscaleBounds, describeDownscaleProgress } from './customDownscale.js'

test('downscale coordinates must be complete, ordered, and within geographical bounds', () => {
  const valid = { west: '117', east: 118, south: 30, north: 31 }
  assert.deepEqual(checkDownscaleBounds(valid).bbox, [117, 30, 118, 31])
  assert.match(checkDownscaleBounds({ ...valid, west: '' }).error, /请填写/)
  assert.match(checkDownscaleBounds({ ...valid, west: 118 }).error, /须大于/)
  assert.match(checkDownscaleBounds({ ...valid, north: 91 }).error, /纬度须在/)
})

test('the limit checks both axes independently and measures width at the widest latitude', () => {
  assert.equal(checkDownscaleBounds({ west: 5, east: 9, south: 60, north: 62 }).error, '')
  assert.match(checkDownscaleBounds({ west: 5, east: 9, south: -1, north: 1 }).error, /300 × 300/)
  assert.match(checkDownscaleBounds({ west: 5, east: 5.01, south: 30, north: 33 }).error, /300 × 300/)
  assert.match(checkDownscaleBounds({ west: 5, east: 7.696, south: -.01, north: .01 }).error, /300 × 300/)
})

test('the initial device range is small and centered without wrapping across the dateline', () => {
  const result = checkDownscaleBounds(centeredDownscaleBounds(117.96, 30.55))
  const [west, south, east, north] = result.bbox
  assert.ok(Math.abs((west + east) / 2 - 117.96) < 0.00001)
  assert.ok(Math.abs((south + north) / 2 - 30.55) < 0.00001)
  assert.ok(Math.abs(result.width - 100) < 1)
  assert.ok(Math.abs(result.height - 100) < 1)
  assert.equal(centeredDownscaleBounds(NaN, 0), null)
  const dateline = centeredDownscaleBounds(179.9, 60)
  assert.equal(checkDownscaleBounds(dateline).error, '')
  assert.ok(Number(dateline.east) <= 180)
})


test('downscale progress only uses confirmed server estimates and handles the queue and interruptions', () => {
  const job = { job_id: 'a', status: 'running', stage: 'integrating', progress: {
    percent: 36.5, estimated_completion_at: '2030-01-02T06:05:00+00:00', observed_at: '2030-01-02T06:00:00Z', remaining_seconds: 300,
  } }
  const exact = describeDownscaleProgress(job, { now: Date.parse('2030-01-03T06:00:00Z') })
  assert.equal(exact.percent, 36)
  assert.equal(exact.eta, Date.parse(job.progress.estimated_completion_at))
  assert.equal(exact.duration, '5 分钟')
  const expired = describeDownscaleProgress({ ...job, progress: { ...job.progress, remaining_seconds: 0 } })
  assert.equal(expired.eta, null)
  const reconnecting = describeDownscaleProgress(job, { reconnecting: true })
  assert.equal(reconnecting.eta, null)
  assert.equal(reconnecting.percent, 36)
  assert.equal(describeDownscaleProgress({ ...job, status: 'failed' }), null)
  assert.equal(describeDownscaleProgress({ ...job, status: 'completed' }).percent, 100)
  assert.equal(describeDownscaleProgress({ ...job, progress: undefined }).animated, true)
  const queued = describeDownscaleProgress({ ...job, status: 'queued', progress: { ...job.progress, estimated_duration_seconds: 3900 } })
  assert.equal(queued.duration, '1 小时 5 分钟')
  assert.equal(queued.eta, null)
  assert.equal(queued.percent, null)
  assert.equal(queued.animated, true)
  const wait = describeDownscaleProgress({ ...job, stage: 'waiting_gpu' })
  assert.equal(wait.eta, null)
  assert.equal(wait.percent, exact.percent)
  assert.equal(wait.duration, '5 分钟')
  assert.equal(wait.animated, false)
})

test('custom downscale statuses cannot regress after a delayed response', () => {
  const current = { job_id: 'a', status: 'running', updated_at: '2030-01-02T06:00:00Z' }
  assert.equal(canUpdateDownscaleJob(current, { ...current, job_id: 'b' }), false)
  assert.equal(canUpdateDownscaleJob(current, { ...current, status: 'queued' }), false)
  assert.equal(canUpdateDownscaleJob(current, { ...current, updated_at: '2030-01-02T05:59:00Z' }), false)
  assert.equal(canUpdateDownscaleJob(current, { ...current, status: 'completed', updated_at: '2030-01-02T06:01:00Z' }), true)
  assert.equal(canUpdateDownscaleJob({ ...current, status: 'completed' }, current), false)
})
