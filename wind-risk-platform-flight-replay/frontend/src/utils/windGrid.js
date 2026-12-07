// Use the same cell edges for drawing, source boundaries and regional summaries.
export function windGridBounds(header) {
  if (!header) return null
  const { nx, ny, lo1, la1, dx, dy } = header
  if (!Number.isInteger(nx) || !Number.isInteger(ny) || nx < 1 || ny < 1
    || ![lo1, la1, dx, dy].every(Number.isFinite) || dx <= 0 || dy <= 0) return null
  return [lo1 - dx / 2, la1 - (ny - 0.5) * dy, lo1 + (nx - 0.5) * dx, la1 + dy / 2]
}

export function windGridWindow(header, bounds) {
  const gridBounds = windGridBounds(header)
  if (!gridBounds || bounds?.length !== 4 || !bounds.every(Number.isFinite)) return null
  const { nx, ny, dx, dy } = header
  const [west, south, east, north] = bounds
  if (west >= east || south >= north) return null
  const [westEdge, southEdge, eastEdge, northEdge] = gridBounds
  return {
    westEdge, northEdge,
    colStart: Math.max(0, Math.floor((west - westEdge) / dx)),
    colEnd: Math.min(nx - 1, Math.ceil((east - westEdge) / dx) - 1),
    rowStart: Math.max(0, Math.floor((northEdge - north) / dy)),
    rowEnd: Math.min(ny - 1, Math.ceil((northEdge - south) / dy) - 1),
    fullyCovered: west >= westEdge && east <= eastEdge && south >= southEdge && north <= northEdge,
  }
}
