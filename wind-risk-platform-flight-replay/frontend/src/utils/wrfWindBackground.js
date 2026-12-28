import { windGridBounds } from './windGrid.js'

const HOUR_MS = 3600000
const NEARBY_KM = 180
const KM_PER_DEGREE = 111.2
const GFS_GRID_DEGREES = 0.25

export const containsWindPoint = ([west, south, east, north], lon, lat) =>
  lon >= west && lon <= east && lat >= south && lat <= north

export function downscaleWindBounds(wind) {
  const bbox = wind?.metadata?.downscale_bounds
  if (!Array.isArray(bbox) || bbox.length !== 4 || !bbox.every(Number.isFinite)) return null
  const [west, south, east, north] = bbox
  return west < east && south < north && west >= -180 && east <= 180 && south >= -90 && north <= 90
    ? bbox : null
}

export function wrfWindDomain(wind) {
  const metadata = wind?.metadata
  // Frozen replay frames use a source label instead of source_type.
  if (!metadata || (metadata.source_type !== 'wrf' && !/^WRF\b/.test(metadata.source || ''))
    || metadata.altitude_reference === 'MSL' || !/\bAGL\b/.test(metadata.level || '')) return null
  return downscaleWindBounds(wind) ?? windGridBounds(wind.velocity?.[0]?.header)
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
  const customJobId = wind.metadata.downscale_job_id
  const forcingCycle = customJobId ? wind.metadata.cycle : null
  const revision = customJobId ? wind.metadata.forecast_revision : null
  return { hour, level, bbox, forcingCycle, key: JSON.stringify([hour, level, bbox, domain, customJobId, forcingCycle, revision]) }
}

const catalogueTime = value => typeof value === 'string'
  ? Date.parse(value.endsWith(' UTC') ? value.replace(' UTC', ':00Z').replace(' ', 'T') : value) : NaN

export function gfsBackgroundSelection(catalogue, target, { forcing = false } = {}) {
  if (!catalogue?.forecast_revision || !catalogue.levels?.includes(target.level)) return null
  if (forcing) {
    // The public catalogue can hide already elapsed time slots, even when
    // the exact GFS batch used as input for this custom result is still readable.
    const cycleTime = catalogueTime(target.forcingCycle)
    const forecastHour = (target.hour - cycleTime) / HOUR_MS
    if (!Number.isInteger(forecastHour) || forecastHour < 0) return null
    const cycle = new Date(cycleTime).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'
    return { source: 'gfs', level: target.level, cycle, forecastHour,
      forecastMinutes: forecastHour * 60, mapRevision: catalogue.forecast_revision }
  }
  const row = catalogue.valid_times?.find(item => catalogueTime(item.valid_time) === target.hour)
  if (!row?.cycle || !Number.isFinite(row.forecast_hour)) {
    return target.forcingCycle ? { source: 'gfs', level: target.level,
      validTime: new Date(target.hour).toISOString().slice(0, 16).replace('T', ' ') + ' UTC',
      mapRevision: catalogue.forecast_revision } : null
  }
  return { source: 'gfs', level: target.level, cycle: row.cycle, forecastHour: row.forecast_hour,
    forecastMinutes: row.forecast_minutes ?? Math.round(row.forecast_hour * 60), mapRevision: catalogue.forecast_revision }
}

export function isGfsBackgroundFrame(fields, selection, target) {
  const metadata = fields?.wind?.metadata
  if (metadata?.source_type !== 'gfs' || metadata.level !== target.level
    || catalogueTime(metadata.valid_time) !== target.hour) return false
  // A custom frame and its GFS counterpart have separate cache versions.
  if (target.forcingCycle && (!Number.isFinite(catalogueTime(metadata.cycle))
    || (selection.cycle && catalogueTime(metadata.cycle) !== catalogueTime(selection.cycle))
    || metadata.forecast_revision !== selection.mapRevision)) return false
  return true
}
