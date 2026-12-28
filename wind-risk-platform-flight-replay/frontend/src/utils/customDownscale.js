const RADIANS_PER_DEGREE = Math.PI / 180
const KM_PER_DEGREE = 6371.0088 * RADIANS_PER_DEGREE
const WGS84_EQUATORIAL_RADIUS_KM = 6378.137
const WGS84_ECCENTRICITY_SQUARED = 0.00669437999014
const BOUNDARIES = ['west', 'south', 'east', 'north']

function parseCoordinate(value) {
  if (value === '' || value == null || typeof value === 'boolean') return NaN
  if (typeof value === 'string' && !value.trim()) return NaN
  return Number(value)
}

function meridianDistanceFromEquator(latitude) {
  const angle = latitude * RADIANS_PER_DEGREE
  const e2 = WGS84_ECCENTRICITY_SQUARED
  const e4 = e2 ** 2
  const e6 = e2 ** 3
  return WGS84_EQUATORIAL_RADIUS_KM * (
    (1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * angle
    - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * Math.sin(2 * angle)
    + (15 * e4 / 256 + 45 * e6 / 1024) * Math.sin(4 * angle)
    - 35 * e6 / 3072 * Math.sin(6 * angle)
  )
}

export function checkDownscaleBounds(draft) {
  const bbox = BOUNDARIES.map(boundary => parseCoordinate(draft[boundary]))
  const [west, south, east, north] = bbox
  if (!bbox.every(Number.isFinite)) return { error: '请填写四个边界的经纬度。' }
  if (Math.abs(west) > 180 || Math.abs(east) > 180 || Math.abs(south) > 90 || Math.abs(north) > 90) {
    return { error: '经度须在 −180° 至 180°，纬度须在 −90° 至 90°。' }
  }
  if (west >= east || south >= north) {
    return { error: '最东经度须大于最西经度，最北纬度须大于最南纬度。' }
  }
  const widestLatitude = south > 0 ? south : north < 0 ? north : 0
  const angle = widestLatitude * RADIANS_PER_DEGREE
  const parallelRadius = WGS84_EQUATORIAL_RADIUS_KM * Math.cos(angle)
    / Math.sqrt(1 - WGS84_ECCENTRICITY_SQUARED * Math.sin(angle) ** 2)
  const width = (east - west) * RADIANS_PER_DEGREE * parallelRadius
  const height = meridianDistanceFromEquator(north) - meridianDistanceFromEquator(south)
  return {
    bbox,
    width,
    height,
    error: width > 300 || height > 300 ? '降尺度范围不能超过 300 × 300 公里。' : '',
  }
}

export function centeredDownscaleBounds(longitude, latitude) {
  if (!Number.isFinite(longitude) || Math.abs(longitude) >= 180
    || !Number.isFinite(latitude) || Math.abs(latitude) >= 90) return null
  const halfHeight = Math.min(50 / KM_PER_DEGREE, 90 - Math.abs(latitude))
  const widestLatitude = Math.max(0, Math.abs(latitude) - halfHeight)
  const halfWidth = Math.min(50 / (KM_PER_DEGREE * Math.cos(widestLatitude * RADIANS_PER_DEGREE)), 180 - Math.abs(longitude))
  const draft = {
    west: (longitude - halfWidth).toFixed(5),
    east: (longitude + halfWidth).toFixed(5),
    north: (latitude + halfHeight).toFixed(5),
    south: (latitude - halfHeight).toFixed(5),
  }
  return checkDownscaleBounds(draft).error ? null : draft
}

const activeDownscaleStatuses = new Set(['queued', 'running'])
const terminalDownscaleStatuses = new Set(['completed', 'failed'])
const timestamp = value => typeof value === 'string' ? Date.parse(value) : NaN

export function canUpdateDownscaleJob(current, next) {
  if (!current?.job_id || next?.job_id !== current.job_id
    || !(activeDownscaleStatuses.has(next.status) || terminalDownscaleStatuses.has(next.status))) return false
  if (terminalDownscaleStatuses.has(current.status)) return false
  if (current.status === 'running' && next.status === 'queued') return false
  const observed = timestamp(next.updated_at || next.created_at)
  const previous = timestamp(current.updated_at || current.created_at)
  return !Number.isFinite(previous) || Number.isFinite(observed) && observed >= previous
}

export function describeDownscaleProgress(job, { reconnecting = false, now = Date.now() } = {}) {
  if (job?.status === 'completed') return { label: '任务已完成', percent: 100, animated: false }
  if (!activeDownscaleStatuses.has(job?.status)) return null
  const progress = job.progress
  const value = progress?.percent
  const percent = job.status === 'running' && Number.isFinite(value) && value >= 0 && value < 100
    ? Math.floor(value) : null
  if (job.status === 'queued' || job.stage === 'waiting_gpu') {
    const seconds = job.stage === 'waiting_gpu' ? progress?.remaining_seconds : progress?.estimated_duration_seconds
    return {
      label: '等待计算', percent, eta: null, animated: !reconnecting && percent === null,
      duration: !reconnecting ? formatDownscaleDuration(seconds) : '',
    }
  }
  const eta = timestamp(progress?.estimated_completion_at)
  const observedAt = timestamp(progress?.observed_at || job.updated_at)
  const remaining = Number.isFinite(progress?.remaining_seconds) ? progress.remaining_seconds
    : (eta - (Number.isFinite(observedAt) ? observedAt : now)) / 1000
  const hasEstimate = !reconnecting && Number.isFinite(eta) && remaining > 0
  return {
    label: '任务进度', percent,
    eta: hasEstimate ? eta : null,
    duration: hasEstimate ? formatDownscaleDuration(remaining) : '',
    animated: !reconnecting && percent === null,
  }
}

function formatDownscaleDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return ''
  const minutes = Math.ceil(seconds / 60)
  if (minutes < 60) return minutes + ' 分钟'
  const hours = Math.floor(minutes / 60)
  return hours + ' 小时' + (minutes % 60 ? ' ' + minutes % 60 + ' 分钟' : '')
}
