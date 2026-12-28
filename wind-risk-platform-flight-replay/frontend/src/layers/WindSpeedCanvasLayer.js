import L from 'leaflet'
import { windGridWindow } from '../utils/windGrid.js'
import { clipWindCanvas, intersectCanvasRects, projectWindBounds } from '../utils/windCanvasBounds.js'

let cachedHatchPattern = null
const getHatchPattern = (context) => {
  if (!cachedHatchPattern) {
    const canvas = document.createElement('canvas')
    canvas.width = 16
    canvas.height = 16
    const ctx = canvas.getContext('2d')
    ctx.strokeStyle = 'rgba(0, 243, 255, 0.7)'
    ctx.lineWidth = 2
    ctx.beginPath()
    ctx.moveTo(0, 16)
    ctx.lineTo(16, 0)
    ctx.moveTo(-8, 8)
    ctx.lineTo(8, -8)
    ctx.moveTo(8, 24)
    ctx.lineTo(24, 8)
    ctx.stroke()
    cachedHatchPattern = context.createPattern(canvas, 'repeat')
  }
  return cachedHatchPattern
}

const COLOR_STOPS = [
  [0, [37, 99, 235]],
  [1.5, [34, 197, 94]],
  [3.3, [250, 204, 21]],
  [5.4, [249, 115, 22]],
  [7.9, [239, 68, 68]],
  [10, [126, 34, 206]],
]

const interpolateColor = (speed) => {
  const value = Math.max(COLOR_STOPS[0][0], Math.min(speed, COLOR_STOPS.at(-1)[0]))
  const upperIndex = COLOR_STOPS.findIndex(([stop]) => value <= stop)
  if (upperIndex <= 0) return `rgb(${COLOR_STOPS[0][1].join(',')})`
  const [lowerValue, lowerColor] = COLOR_STOPS[upperIndex - 1]
  const [upperValue, upperColor] = COLOR_STOPS[upperIndex]
  const ratio = (value - lowerValue) / (upperValue - lowerValue)
  const rgb = lowerColor.map((channel, index) => Math.round(channel + (upperColor[index] - channel) * ratio))
  return `rgb(${rgb.join(',')})`
}

export const createWindSpeedCanvasLayer = (windSpeed, options = {}) => {
  const WindSpeedCanvasLayer = L.Layer.extend({
    options: { pane: 'windHeatPane', opacity: 0.55, filterRanges: null, ...options },

    initialize(data, layerOptions) {
      L.setOptions(this, layerOptions)
      this.windSpeed = data
    },

    setData(data, layerOptions) {
      this.windSpeed = data
      L.setOptions(this, layerOptions)
      this.redraw()
    },

    onAdd(map) {
      this.map = map
      this.canvas = L.DomUtil.create('canvas', 'wind-speed-canvas-layer')
      this.canvas.style.pointerEvents = 'none'
      this.canvas.style.opacity = this.options.opacity
      map.getPane(this.options.pane).appendChild(this.canvas)
      map.on('moveend zoomend resize', this.redraw, this)
      this.redraw()
    },

    onRemove(map) {
      map.off('moveend zoomend resize', this.redraw, this)
      L.DomUtil.remove(this.canvas)
      this.canvas = null
      this.map = null
    },

    redraw() {
      if (!this.map || !this.canvas || !this.windSpeed?.header) return
      const size = this.map.getSize()
      const ratio = window.devicePixelRatio || 1
      const topLeft = this.map.containerPointToLayerPoint([0, 0])
      L.DomUtil.setPosition(this.canvas, topLeft)
      this.canvas.style.width = `${size.x}px`
      this.canvas.style.height = `${size.y}px`
      this.canvas.width = Math.round(size.x * ratio)
      this.canvas.height = Math.round(size.y * ratio)

      const context = this.canvas.getContext('2d')
      context.setTransform(ratio, 0, 0, ratio, 0, 0)
      context.clearRect(0, 0, size.x, size.y)
      const includeBounds = this.options.includeBounds
      if (includeBounds) {
        const area = intersectCanvasRects([0, 0, size.x, size.y], projectWindBounds(this.map, includeBounds))
        if (!area) return
        clipWindCanvas(context, area)
      } else if (this.options.excludeBounds) {
        const area = [0, 0, size.x, size.y]
        const hole = intersectCanvasRects(area, projectWindBounds(this.map, this.options.excludeBounds))
        if (hole && hole.every((value, i) => value === area[i])) return
        if (hole) clipWindCanvas(context, area, hole)
      }
      // Resetting the canvas dimensions above resets the clipping path as well.
      this.drawVisibleCells(context, topLeft)
    },

    drawVisibleCells(context, topLeft) {
      const { nx, ny, lo1, la1, dx, dy } = this.windSpeed.header
      const bounds = this.map.getBounds()
      const viewport = [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()]
      const visible = this.options.includeBounds ? intersectCanvasRects(viewport, this.options.includeBounds) : viewport
      if (!visible) return
      const cells = windGridWindow(this.windSpeed.header, visible)
      if (!cells) return
      const { westEdge, northEdge, colStart, colEnd, rowStart, rowEnd } = cells
      // Both paint passes share the same projected grid. Projecting every
      // cell twice was particularly expensive at the nationwide GFS zoom.
      const columns = []
      for (let col = colStart; col <= colEnd; col++) {
        const west = westEdge + col * dx
        const x1 = this.map.latLngToLayerPoint([la1, west]).x - topLeft.x
        const x2 = this.map.latLngToLayerPoint([la1, west + dx]).x - topLeft.x
        columns[col] = { x: Math.floor(x1), width: Math.ceil(x2 - x1) + 1 }
      }

      for (let row = rowStart; row <= rowEnd; row += 1) {
        const north = northEdge - row * dy
        const south = north - dy
        const y1 = this.map.latLngToLayerPoint([north, lo1]).y - topLeft.y
        const y2 = this.map.latLngToLayerPoint([south, lo1]).y - topLeft.y
        for (let col = colStart; col <= colEnd; col += 1) {
          const i = row * nx + col
          const speed = this.windSpeed.data[i]
          if (!Number.isFinite(speed)) continue
          if (this.options.filterRanges && this.options.filterRanges.length > 0) {
            const inRange = this.options.filterRanges.some(([min, max]) => speed >= min && speed <= max)
            if (!inRange) continue
          }
          context.fillStyle = interpolateColor(speed)
          context.fillRect(columns[col].x, Math.floor(y1), columns[col].width, Math.ceil(y2 - y1) + 1)
        }
      }

      // Second pass: Highlight blocks with large differences
      if (this.options.showMutation && this.options.windVelocity && this.options.thresholds) {
        const [uSource, vSource] = this.options.windVelocity
        if (!uSource || !vSource) return
        const uData = uSource.data
        const vData = vSource.data
        const thresholds = this.options.thresholds

        const hatchPattern = getHatchPattern(context)

        for (let row = rowStart; row <= rowEnd; row += 1) {
          const north = northEdge - row * dy
          const south = north - dy
          const y1 = this.map.latLngToLayerPoint([north, lo1]).y - topLeft.y
          const y2 = this.map.latLngToLayerPoint([south, lo1]).y - topLeft.y

          for (let col = colStart; col <= colEnd; col += 1) {
            const i = row * nx + col
            const speed = this.windSpeed.data[i]
            if (!Number.isFinite(speed)) continue

            if (this.options.filterRanges && this.options.filterRanges.length > 0) {
              const inRange = this.options.filterRanges.some(([min, max]) => speed >= min && speed <= max)
              if (!inRange) continue
            }

            const u1 = uData[i]
            const v1 = vData[i]
            let highlight = false

            const neighbors = [
              [row - 1, col, 'top'],
              [row + 1, col, 'bottom'],
              [row, col - 1, 'left'],
              [row, col + 1, 'right']
            ]

            for (const [nr, nc, edge] of neighbors) {
              if (nr >= 0 && nr < ny && nc >= 0 && nc < nx) {
                const ni = nr * nx + nc
                const speed2 = this.windSpeed.data[ni]
                if (!Number.isFinite(speed2)) continue

                const u2 = Number(uData[ni])
                const v2 = Number(vData[ni])
                if (![u1, v1, u2, v2].every(Number.isFinite)) continue
                const shearThreshold = thresholds.maxHorizontalWindShear !== undefined
                  ? Number(thresholds.maxHorizontalWindShear)
                  : 5.4
                const vectorDifference = Math.hypot(u2 - u1, v2 - v1)
                const isMutation = vectorDifference >= shearThreshold

                if (isMutation) {
                  // Only draw if we are looking right or bottom, OR if the neighbor would be filtered out
                  let neighborFiltered = false
                  if (this.options.filterRanges && this.options.filterRanges.length > 0) {
                    neighborFiltered = !this.options.filterRanges.some(([min, max]) => speed2 >= min && speed2 <= max)
                  }

                  const isForward = nr > row || nc > col
                  if (isForward || neighborFiltered) {
                    const rectX = columns[col].x
                    const rectY = Math.floor(y1)
                    const rectW = columns[col].width
                    const rectH = Math.ceil(y2 - y1) + 1

                    context.beginPath()
                    if (edge === 'top') {
                      context.moveTo(rectX, rectY)
                      context.lineTo(rectX + rectW, rectY)
                    } else if (edge === 'bottom') {
                      context.moveTo(rectX, rectY + rectH)
                      context.lineTo(rectX + rectW, rectY + rectH)
                    } else if (edge === 'left') {
                      context.moveTo(rectX, rectY)
                      context.lineTo(rectX, rectY + rectH)
                    } else if (edge === 'right') {
                      context.moveTo(rectX + rectW, rectY)
                      context.lineTo(rectX + rectW, rectY + rectH)
                    }

                    // Outer glow
                    context.strokeStyle = 'rgba(0, 243, 255, 0.4)'
                    context.lineWidth = 6
                    context.stroke()

                    // Inner bright line
                    context.strokeStyle = '#00f3ff'
                    context.lineWidth = 2
                    context.stroke()
                  }
                }
              }
            }
          }
        }
      }
    },
  })

  return new WindSpeedCanvasLayer(windSpeed, options)
}
