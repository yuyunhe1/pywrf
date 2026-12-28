import test from 'node:test'
import assert from 'node:assert/strict'
import { effectScope, nextTick, shallowRef } from 'vue'
import { clipWindCanvas, intersectCanvasRects, projectWindBounds } from './windCanvasBounds.js'
import { containsWindPoint, downscaleWindBounds, gfsBackgroundSelection, isGfsBackgroundFrame, wrfBackgroundTarget, wrfWindDomain } from './wrfWindBackground.js'
import { useWrfWindBackground } from './useWrfWindBackground.js'

const china = [73, 18, 135, 54]
const cycle = '2026-12-07 00:00 UTC'
const wrf = (valid_time, meta = {}) => ({
  metadata: { source_type: 'wrf', level: '100m AGL', valid_time, ...meta },
  velocity: [{ header: { nx: 61, ny: 51, lo1: 117, la1: 32.5, dx: 0.05, dy: 0.05 } }],
})
const targetAt = time => {
  const wind = wrf(`2026-12-07T${time}:00Z`)
  return wrfBackgroundTarget(wind, wrfWindDomain(wind), china)
}
const catalogue = {
  forecast_revision: 'gfs-r1', levels: ['100m AGL'],
  valid_times: [10, 11, 13].map(hour => ({ cycle, forecast_hour: hour, valid_time: `2026-12-07 ${hour}:00 UTC` })),
}

test('the WRF outline follows outer cell edges and loads a bounded GFS crop', () => {
  const wind = wrf('2026-12-07T10:20:00Z')
  const domain = wrfWindDomain(wind)
  assert.deepEqual(domain, [116.975, 29.975, 120.025, 32.525])
  assert.deepEqual(wrfBackgroundTarget(wind, domain, china).bbox, [115, 28.25, 122, 34.25])
  assert.equal(containsWindPoint(domain, domain[0], 31), true)
  assert.equal(containsWindPoint(domain, 116.9, 31), false)
  assert.equal(wrfWindDomain(wrf(wind.metadata.valid_time, { source_type: undefined, source: 'WRF · 飞行回放' }))?.[0], domain[0])
  assert.equal(wrfWindDomain(wrf(wind.metadata.valid_time, { source_type: 'gfs' })), null)
  assert.equal(wrfWindDomain(wrf(wind.metadata.valid_time, { level: '300m MSL' })), null)
})

test('all six WRF frames share their corresponding GFS hour and missing hours stay blank', () => {
  const first = targetAt('10:00')
  for (const time of ['10:10', '10:20', '10:30', '10:40', '10:50']) assert.equal(targetAt(time).key, first.key)
  assert.notEqual(targetAt('11:00').key, first.key)
  assert.deepEqual(gfsBackgroundSelection(catalogue, targetAt('10:50')), {
    source: 'gfs', cycle, forecastHour: 10, forecastMinutes: 600, level: '100m AGL', mapRevision: 'gfs-r1',
  })
  assert.equal(gfsBackgroundSelection(catalogue, targetAt('12:10')), null)
  assert.equal(gfsBackgroundSelection(catalogue, { ...first, level: '300m AGL' }), null)
})

test('a custom product uses the requested boundary instead of the outer model grid', () => {
  const bounds = [117.03, 30.01, 119.96, 32.41]
  const wind = wrf('2026-12-07T10:30:00Z', { downscale_bounds: bounds })
  assert.deepEqual(downscaleWindBounds(wind), bounds)
  assert.deepEqual(wrfWindDomain(wind), bounds)
  assert.equal(containsWindPoint(wrfWindDomain(wind), 117, 32), false)
  assert.equal(downscaleWindBounds(wrf(wind.metadata.valid_time, { downscale_bounds: [118, 30, 117, 32] })), null)
})

test('include clipping paints only the requested region when padding cells lie beyond it', () => {
  const map = { latLngToContainerPoint: ([lat, lon]) => ({ x: lon * 10, y: 100 - lat * 10 }) }
  const bounds = projectWindBounds(map, [2.125, 3.05, 5.125, 12])
  const clip = intersectCanvasRects([0, 0, 120, 100], bounds)
  const rects = []
  const context = { beginPath() {}, rect: (...rect) => rects.push(rect), clip: rule => assert.equal(rule, 'evenodd') }
  clipWindCanvas(context, clip)
  assert.deepEqual(rects, [[21.25, 0, 30, 69.5]])
})

test('canvas clipping cuts through coarse cells and trails even when WRF is partly offscreen', () => {
  const map = { latLngToContainerPoint: ([lat, lon]) => ({ x: lon * 10, y: 100 - lat * 10 }) }
  const area = [0, 0, 120, 100]
  const projected = projectWindBounds(map, [2, 3, 5, 12])
  const hole = intersectCanvasRects(area, projected)
  assert.deepEqual(hole, [20, 0, 50, 70])

  const rects = []
  const context = { beginPath() {}, rect: (...rect) => rects.push(rect), clip: rule => assert.equal(rule, 'evenodd') }
  clipWindCanvas(context, area, hole)
  const visible = (x, y) => rects.filter(([left, top, width, height]) => x >= left && x < left + width
    && y >= top && y < top + height).length % 2 === 1
  assert.equal(visible(19, 40), true)
  assert.equal(visible(21, 40), false)
  assert.equal(visible(51, 40), true)
  assert.equal(visible(35, 71), true)
  assert.equal(visible(35, -1), false)
  assert.equal(intersectCanvasRects(area, [120, 20, 140, 60]), null)
})

test('background requests use low priority and only the active hour can paint', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const requests = []
  const scope = effectScope()
  t.after(() => scope.stop())
  const target = shallowRef(targetAt('10:10'))
  let catalogueCalls = 0
  const background = scope.run(() => useWrfWindBackground(target, {
    requestTimes: async (source, _signal, options) => {
      assert.equal(source, 'gfs')
      assert.equal(options.autoDownload, false)
      catalogueCalls++
      return catalogue
    },
    requestFrame: (selection, bbox, options) => new Promise(resolve => { requests.push({ selection, bbox, options, resolve }) }),
  }))
  const settle = async () => { for (let i = 0; i < 5; i++) await nextTick() }
  const fields = (id, hour) => ({ wind: { metadata: { source_type: 'gfs', level: '100m AGL',
    frame_id: id, valid_time: `2026-12-07T${hour}:00:00Z` } } })
  assert.equal(background.value.status, 'loading')
  t.mock.timers.tick(120)
  await settle()
  assert.equal(requests[0].options.background, true)
  assert.deepEqual(requests[0].bbox, target.value.bbox)

  target.value = targetAt('10:50')
  await settle()
  assert.equal(requests[0].options.signal.aborted, false)
  target.value = targetAt('11:00')
  await settle()
  assert.equal(requests[0].options.signal.aborted, true)
  t.mock.timers.tick(120)
  await settle()
  assert.equal(requests.length, 2)
  assert.equal(catalogueCalls, 1)

  const current = fields('now', 11)
  requests[1].resolve(current)
  requests[0].resolve(fields('old', 10))
  await settle()
  assert.deepEqual(background.value, { status: 'ready', fields: current })

  target.value = targetAt('12:00')
  assert.equal(background.value.status, 'loading')
  await settle()
  t.mock.timers.tick(120)
  await settle()
  assert.deepEqual(background.value, { status: 'missing', fields: null })
  assert.equal(requests.length, 2)

  target.value = null
  await settle()
  assert.equal(background.value, null)
})


const customWind = (time, id = 'custom-job', origin = cycle) => wrf(time, {
  downscale_bounds: [117, 30, 119, 32], downscale_job_id: id, cycle: origin, forecast_revision: 'custom-r2',
})
const backgroundTarget = wind => wrfBackgroundTarget(wind, wrfWindDomain(wind), china)
const exactGfs = (valid_time, requestedCycle, revision = 'gfs-r1') => ({ wind: { metadata: {
  source_type: 'gfs', level: '100m AGL', valid_time, cycle: requestedCycle, forecast_revision: revision, frame_id: 'test-gfs',
} } })

test('custom background looks up the GFS input batch and its held hour even when the catalogue hides it', () => {
  const wind = customWind('2026-12-07T09:20:00Z')
  const requested = backgroundTarget(wind)
  const selection = gfsBackgroundSelection(catalogue, requested, { forcing: true })
  assert.deepEqual(selection, {
    source: 'gfs', level: '100m AGL', cycle, forecastHour: 9, forecastMinutes: 540, mapRevision: 'gfs-r1',
  })
  assert.equal(gfsBackgroundSelection(catalogue, requested).validTime, '2026-12-07 09:00 UTC')
  assert.equal(requested.key, backgroundTarget(customWind('2026-12-07T09:50:00Z')).key)
  assert.notEqual(requested.key, backgroundTarget(customWind('2026-12-07T09:50:00Z', 'replacement')).key)
  assert.equal(isGfsBackgroundFrame(exactGfs('2026-12-07T09:00:00Z', cycle), selection, requested), true)
  assert.equal(isGfsBackgroundFrame(exactGfs('2026-12-07T09:00:00Z', cycle, 'gfs-r0'), selection, requested), false)
  assert.equal(isGfsBackgroundFrame(exactGfs('2026-12-07T09:00:00Z', '2026-12-07 06:00 UTC'), selection, requested), false)
  assert.equal(isGfsBackgroundFrame(exactGfs('2026-12-07T10:00:00Z', cycle), selection, requested), false)
})

test('missing exact custom input falls back only to a GFS frame at the same relevant hour', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const scope = effectScope()
  t.after(() => scope.stop())
  const requested = backgroundTarget(customWind('2026-12-07T10:20:00Z', 'custom-job', '2026-12-07 06:00 UTC'))
  const target = shallowRef(requested)
  const queried = []
  const background = scope.run(() => useWrfWindBackground(target, {
    requestTimes: async () => catalogue,
    requestFrame: async selection => {
      queried.push(selection)
      if (selection.cycle === requested.forcingCycle) {
        throw Object.assign(new Error('Missing batch'), { response: { status: 404 } })
      }
      return exactGfs('2026-12-07T10:00:00Z', cycle)
    },
  }))
  t.mock.timers.tick(120)
  for (let i = 0; i < 10; i++) await nextTick()
  assert.deepEqual(queried.map(candidate => [candidate.cycle, candidate.forecastHour]), [[requested.forcingCycle, 4], [cycle, 10]])
  assert.equal(background.value.status, 'ready')
  assert.equal(background.value.fields.wind.metadata.cycle, cycle)
})
