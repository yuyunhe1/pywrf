export function projectWindBounds(map, [west, south, east, north]) {
  const topLeft = map.latLngToContainerPoint([north, west])
  const bottomRight = map.latLngToContainerPoint([south, east])
  return [topLeft.x, topLeft.y, bottomRight.x, bottomRight.y]
}

export function intersectCanvasRects(first, second) {
  const left = Math.max(first[0], second[0])
  const top = Math.max(first[1], second[1])
  const right = Math.min(first[2], second[2])
  const bottom = Math.min(first[3], second[3])
  return left < right && top < bottom ? [left, top, right, bottom] : null
}

// Clip coarse cells and particle trails that cross the WRF edge. The hole is
// already intersected with the drawing area, including at the viewport edges.
export function clipWindCanvas(context, area, hole) {
  context.beginPath()
  const addRect = ([left, top, right, bottom]) => context.rect(left, top, right - left, bottom - top)
  addRect(area)
  if (hole) addRect(hole)
  context.clip('evenodd')
}
