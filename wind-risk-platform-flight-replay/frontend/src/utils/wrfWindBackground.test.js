import test from 'node:test'
import assert from 'node:assert/strict'
import { effectScope, nextTick, shallowRef } from 'vue'
import { clipWindCanvas, intersectCanvasRects, projectWindBounds } from './windCanvasBounds.js'
import { containsWindPoint, gfsBackgroundSelection, wrfBackgroundTarget, wrfWindDomain } from './wrfWindBackground.js'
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
