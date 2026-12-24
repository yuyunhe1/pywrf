// In Leaflet's default Web Mercator CRS, screen x depends only on longitude
// and y only on latitude. Keep the original five-degree finite differences,
// including pixel rounding, but project each row and column just once.
export function windProjectionAxes(bounds, step, invert, project) {
  const xs = [], ys = []
  const [lon0, lat0] = invert(bounds.x, bounds.y)
  for (let x = bounds.x; x <= bounds.xMax; x += step) {
    const lon = invert(x, bounds.y)[0]
    const delta = lon < 0 ? 5 : -5
    xs[x] = { lon, delta, shifted: project(lat0, lon + delta)[0] - x, offset: project(lat0, lon)[0] - x }
  }
  for (let y = bounds.y; y <= bounds.yMax; y += step) {
    const lat = invert(bounds.x, y)[1]
    const delta = lat < 0 ? 5 : -5
    ys[y] = { lat, delta, cos: Math.cos(lat / 360 * (2 * Math.PI)),
      shifted: project(lat + delta, lon0)[1] - y, offset: project(lat, lon0)[1] - y }
  }
  return { xs, ys }
}

export function projectWindVector(col, row, scale, wind) {
  const u = wind[0] * scale, v = wind[1] * scale
  wind[0] = col.shifted / col.delta / row.cos * u + col.offset / row.delta * v
  wind[1] = row.offset / col.delta / row.cos * u + row.shifted / row.delta * v
  return wind
}
