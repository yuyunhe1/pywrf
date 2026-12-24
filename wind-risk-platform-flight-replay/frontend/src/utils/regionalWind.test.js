import test from 'node:test'
import assert from 'node:assert/strict'
import { summarizeRegionalWind } from './regionalWind.js'
import { windFrameFields } from './windFrameCodec.js'

const thresholds = { safe: 1, notice: 2, warning: 3, danger: 4 }
const header = { nx: 3, ny: 3, lo1: 0, la1: 2, dx: 1, dy: 1 }
const frame = (east, north = Array(9).fill(0)) => windFrameFields({
  available: true, metadata: { source_type: 'wrf' },
  velocity: [east, north].map(data => ({ header, data })),
})
const summarize = (fields, bounds = [-0.5, -0.5, 2.5, 2.5]) =>
  summarizeRegionalWind(fields.wind, fields.heatmap, bounds, thresholds)

test('changing the voyage limit updates exceedances without changing wind bands', () => {
  const { wind, heatmap } = frame([1, 2, 3, 1, 2, 3, 1, 2, 3])
  const at = limit => summarizeRegionalWind(wind, heatmap, [-0.5, -0.5, 2.5, 2.5],
    { ...thresholds, max_route_wind_speed_mps: limit })
  assert.equal(at(2).strongShare, 2 / 3)
  assert.equal(at(8).strongShare, 0)
  assert.deepEqual(at(2).bandShares, at(8).bandShares)
})

test('regional wind uses the same intersecting cells as the map, including threshold equality', () => {
  const east = [99, 99, 99, 99, 3, 0, 99, 99, 99]
  const north = [0, 0, 0, 0, 0, 4, 0, 0, 0]
  const result = summarize(frame(east, north), [0.5, 0.5, 2.5, 1.5])
  assert.equal(result.validCount, 2)
  assert.equal(result.meanSpeed, 3.5)
  assert.equal(result.maxSpeed, 4)
  assert.equal(result.strongShare, 0.5)
  assert.deepEqual(result.direction, { label: '西南风', degrees: 217 })
  assert.deepEqual(result.bandShares, [0, 0, 0.5, 0.5, 0])
  assert.equal(result.coverageIncomplete, false)
})

test('partial forecast coverage and missing grid cells do not count as zero wind', () => {
  const fields = frame([null, 2, 8, null, 0, 1, null, 2, 4])
  const result = summarize(fields, [-1, -0.5, 2.5, 2.5])
  assert.equal(result.coverageIncomplete, true)
  assert.equal(result.gridCount, 9)
  assert.equal(result.validCount, 6)
  assert.equal(result.meanSpeed, 17 / 6)
  assert.equal(result.strongShare, 2 / 6)
  assert.deepEqual(summarize(fields, [2.5, 0, 5, 2]), { status: 'outside' })
  assert.deepEqual(summarize(fields, [0, 1.8, 0.1, 2.1]), { status: 'missing' })
  assert.equal(summarize(fields, [0.69, 1.8, 0.72, 2.1]).maxSpeed, 2)
})

test('wind direction handles opposing flows, near-north vectors and calm conditions', () => {
  const opposing = frame([2, -2, 0, 0, 0, 0, 0, 0, 0])
  const calm = frame(Array(9).fill(0.2))
  const northerly = frame([1, -1, 0, 0, 0, 0, 0, 0, 0], [-5, -5, 0, 0, 0, 0, 0, 0, 0])
  assert.deepEqual(summarize(opposing).direction, { label: '风向分散' })
  assert.deepEqual(summarize(calm).direction, { label: '静风' })
  assert.deepEqual(summarize(northerly).direction, { label: '北风', degrees: 0 })
})

test('summary follows the loaded vectors when a heatmap belongs to another frame', () => {
  const fields = frame(Array(9).fill(3))
  const other = frame(Array(9).fill(8))
  const result = summarizeRegionalWind(fields.wind, other.heatmap, [0.5, 0.5, 1.5, 1.5], { ...thresholds, danger: '' })
  assert.equal(result.meanSpeed, 3)
  assert.equal(result.strongShare, null)
  assert.equal(result.bandShares, undefined)
})
