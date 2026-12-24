import { WIND_BAND_LABELS, windBandIndex } from './windBands.js'
import { windGridWindow } from './windGrid.js'

const compass = ['北风', '东北风', '东风', '东南风', '南风', '西南风', '西风', '西北风']

const predominantWind = (east, north, totalSpeed, maxSpeed) => {
  if (maxSpeed <= 0.2) return { label: '静风' }
  // The average vector has little directional information when opposing winds cancel.
  if (Math.hypot(east, north) / totalSpeed < 0.25) return { label: '风向分散' }
  const angle = (Math.atan2(east, north) * 180 / Math.PI + 180) % 360
  return { label: compass[Math.round(angle / 45) % compass.length], degrees: Math.round(angle) % 360 }
}

export function summarizeRegionalWind(wind, heatmap, bounds, thresholds = {}) {
  const [east, north] = wind?.velocity || []
  const grid = windGridWindow(east?.header, bounds)
  if (!grid || !north?.data || !east.data) return { status: 'missing' }
  const { colStart, colEnd, rowStart, rowEnd, fullyCovered } = grid
  if (colStart > colEnd || rowStart > rowEnd) return { status: 'outside' }

  const width = east.header.nx
  const speeds = heatmap?.metadata === wind.metadata ? heatmap?.wind_speed?.data : null
  const { safe, notice, warning, danger } = thresholds
  const limits = [safe, notice, warning, danger]
  const speedBands = { safe, notice, warning, danger }
  const bandCounts = limits.every((limit, i) => Number.isFinite(limit) && limit >= 0 && (!i || limit > limits[i - 1]))
    ? Array(WIND_BAND_LABELS.length).fill(0) : null
  const routeLimit = thresholds.max_route_wind_speed_mps ?? danger
  const hasLimit = Number.isFinite(routeLimit) && routeLimit > 0
  const gridCount = (colEnd - colStart + 1) * (rowEnd - rowStart + 1)
  let validCount = 0, strongCount = 0, maxSpeed = 0, speedSum = 0, eastSum = 0, northSum = 0

  for (let row = rowStart; row <= rowEnd; row++) {
    for (let col = colStart; col <= colEnd; col++) {
      const index = row * width + col
      const u = east.data[index], v = north.data[index]
      if (!Number.isFinite(u) || !Number.isFinite(v)) continue
      const speed = speeds?.[index] ?? Math.hypot(u, v)
      if (!Number.isFinite(speed)) continue
      validCount++
      maxSpeed = Math.max(maxSpeed, speed)
      speedSum += speed
      eastSum += u
      northSum += v
      if (hasLimit && speed >= routeLimit) strongCount++
      if (bandCounts) bandCounts[windBandIndex(speed, speedBands)]++
    }
  }

  if (!validCount) return { status: 'missing' }
  return {
    status: 'ready',
    meanSpeed: speedSum / validCount,
    maxSpeed,
    direction: predominantWind(eastSum, northSum, speedSum, maxSpeed),
    strongShare: hasLimit ? strongCount / validCount : null,
    bandShares: bandCounts?.map(count => count / validCount),
    coverageIncomplete: !fullyCovered || validCount < gridCount,
    gridCount,
    validCount,
  }
}
