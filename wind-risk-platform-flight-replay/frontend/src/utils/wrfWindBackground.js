import { windGridBounds } from './windGrid.js'

const HOUR_MS = 3600000
const NEARBY_KM = 180
const KM_PER_DEGREE = 111.2
const GFS_GRID_DEGREES = 0.25

export const containsWindPoint = ([west, south, east, north], lon, lat) =>
  lon >= west && lon <= east && lat >= south && lat <= north

export function wrfWindDomain(wind) {
  const metadata = wind?.metadata
  // Frozen replay frames use a source label instead of source_type.
  if (!metadata || (metadata.source_type !== 'wrf' && !/^WRF\b/.test(metadata.source || ''))
    || metadata.altitude_reference === 'MSL' || !/\bAGL\b/.test(metadata.level || '')) return null
  return windGridBounds(wind.velocity?.[0]?.header)
}

export function wrfBackgroundTarget(wind, domain, [minLon, minLat, maxLon, maxLat]) {
  const stamp = Date.parse(wind?.metadata?.valid_time)
  if (!domain || !Number.isFinite(stamp)) return null
  const [west, south, east, north] = domain
  const centerLatitude = (south + north) / 2
  const latPadding = NEARBY_KM / KM_PER_DEGREE
  const lonPadding = latPadding / Math.cos(centerLatitude * Math.PI / 180)
  // Round outward to native GFS centres so the cropped grid has interpolation
  // neighbours and keeps one cache key across the hour's WRF frames.
  const lower = value => Math.floor(value / GFS_GRID_DEGREES) * GFS_GRID_DEGREES
  const upper = value => Math.ceil(value / GFS_GRID_DEGREES) * GFS_GRID_DEGREES
  const bbox = [Math.max(minLon, lower(west - lonPadding)), Math.max(minLat, lower(south - latPadding)),
    Math.min(maxLon, upper(east + lonPadding)), Math.min(maxLat, upper(north + latPadding))]
  if (bbox[0] >= bbox[2] || bbox[1] >= bbox[3]) return null
  const hour = Math.floor(stamp / HOUR_MS) * HOUR_MS
  const level = wind.metadata.level
  return { hour, level, bbox, key: JSON.stringify([hour, level, bbox, domain]) }
}

const catalogueTime = value => typeof value === 'string'
  ? Date.parse(value.endsWith(' UTC') ? value.replace(' UTC', ':00Z').replace(' ', 'T') : value) : NaN

export function gfsBackgroundSelection(catalogue, target) {
  if (!catalogue?.forecast_revision || !catalogue.levels?.includes(target.level)) return null
  const row = catalogue.valid_times?.find(item => catalogueTime(item.valid_time) === target.hour)
  if (!row?.cycle || !Number.isFinite(row.forecast_hour)) return null
  return { source: 'gfs', level: target.level, cycle: row.cycle, forecastHour: row.forecast_hour,
    forecastMinutes: row.forecast_minutes ?? Math.round(row.forecast_hour * 60), mapRevision: catalogue.forecast_revision }
}
