// An illustrative airspace, independent of forecast data and map services.
const TAU = Math.PI * 2
const lerp = (a, b, t) => a + (b - a) * t
const clamp = (v, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, v))
const dot = (a, b) => a.x * b.x + a.y * b.y + a.z * b.z
const subtract = (a, b) => ({ x: a.x - b.x, y: a.y - b.y, z: a.z - b.z })
const normalize = v => { const length = Math.hypot(v.x, v.y, v.z) || 1; return { x: v.x / length, y: v.y / length, z: v.z / length } }
const cross = (a, b) => ({ x: a.y * b.z - a.z * b.y, y: a.z * b.x - a.x * b.z, z: a.x * b.y - a.y * b.x })
const point = (x, y, z) => ({ x, y, z })
const gaussian = (x, z, cx, cz, sx, sz, height) => height * Math.exp(-(((x - cx) / sx) ** 2) - ((z - cz) / sz) ** 2)
const terrainHeight = (x, z) => -1.8
  + gaussian(x, z, -12, -7, 8, 8, 6.2) + gaussian(x, z, 5, -12, 7, 5, 7.8)
  + gaussian(x, z, 16, 0, 6, 9, 4.2) + gaussian(x, z, -17, 12, 6, 5, 3.1)
  + Math.sin(x * .43 + z * .21) * Math.cos(z * .35) * .28

const routeNodes = [
  [-16, 6.2, 7], [-10, 8.8, -1], [0, 11, -6], [12, 10.4, -4],
  [17, 7.6, 5], [6, 6.4, 13], [-7, 6.6, 14], [-17, 6.2, 12],
]
const routeAt = progress => {
  const position = ((progress % 1 + 1) % 1) * routeNodes.length
  const index = Math.floor(position), t = position - index
  const p = [-1, 0, 1, 2].map(offset => routeNodes[(index + offset + routeNodes.length) % routeNodes.length])
  return point(...[0, 1, 2].map(axis => .5 * ((2 * p[1][axis]) + (-p[0][axis] + p[2][axis]) * t
    + (2 * p[0][axis] - 5 * p[1][axis] + 4 * p[2][axis] - p[3][axis]) * t * t
    + (-p[0][axis] + 3 * p[1][axis] - 3 * p[2][axis] + p[3][axis]) * t * t * t)))
}

const createTerrain = () => {
  const cells = [], contours = [], step = 1.4
  for (let z = -19; z < 20; z += step) for (let x = -26; x < 25; x += step) {
    const corners = [[x, z], [x + step, z], [x + step, z + step], [x, z + step]]
      .map(([px, pz]) => point(px, terrainHeight(px, pz), pz))
    const fade = clamp((1.18 - Math.hypot((x + 1) / 29, z / 24)) * 3)
    if (!fade) continue
    cells.push({ corners, fade, shade: clamp((corners[1].y - corners[3].y) * .3 + .5) })
    for (let level = -1; level < 7; level += .8) {
      const intersections = []
      corners.forEach((a, i) => {
        const b = corners[(i + 1) % 4]
        if ((a.y < level) !== (b.y < level)) {
          const t = (level - a.y) / (b.y - a.y)
          intersections.push(point(lerp(a.x, b.x, t), level + .025, lerp(a.z, b.z, t)))
        }
      })
      for (let i = 0; i + 1 < intersections.length; i += 2) contours.push({ points: intersections.slice(i, i + 2), fade })
    }
  }
  return { cells, contours }
}
const createStreams = () => Array.from({ length: 65 }, (_, index) => {
  const row = index % 13, layer = Math.floor(index / 13)
  const points = Array.from({ length: 61 }, (_, sample) => {
    const x = -31 + sample
    return point(x, 4.8 + layer * 2.5 + Math.sin(x * .13 + row * .45) * .8
      + Math.exp(-(((x + 5) / 10) ** 2)) * (1.4 + layer * .2),
    -22 + row * 3.5 + Math.sin(x * .11 + row * .3 + layer) * 2.2)
  })
  return { points, phase: (index * .61803398875) % 1, speed: .024 + (index % 5) * .003, layer }
})

export const createLoginFlightScene = canvas => {
  const ctx = canvas?.getContext('2d', { alpha: true })
  if (!ctx) return () => {}
  const terrain = createTerrain(), streams = createStreams()
  const route = Array.from({ length: 241 }, (_, i) => routeAt(i / 240))
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
  let width = 0, height = 0, pixelRatio = 1, frame = 0, last = 0, elapsed = 0, disposed = false
  let pointer = { x: 0, y: 0 }, drift = { x: 0, y: 0 }
  let camera, forward, right, up, focal, origin

  const project = value => {
    const delta = subtract(value, camera), depth = dot(delta, forward), scale = focal / Math.max(1, depth)
    return { x: origin.x + dot(delta, right) * scale, y: origin.y - dot(delta, up) * scale, depth, scale }
  }
  const path = (points, close = false) => {
    ctx.beginPath()
    points.forEach((p, i) => { const v = project(p); ctx[i ? 'lineTo' : 'moveTo'](v.x, v.y) })
    if (close) ctx.closePath()
  }
  const stroke = (points, color, lineWidth = 1) => {
    path(points); ctx.strokeStyle = color; ctx.lineWidth = lineWidth; ctx.stroke()
  }
  const ring = (center, radius, color) => {
    stroke(Array.from({ length: 49 }, (_, i) => point(center.x + Math.cos(i / 48 * TAU) * radius,
      center.y, center.z + Math.sin(i / 48 * TAU) * radius)), color)
  }

  const drawTerrain = time => {
    for (let x = -32; x <= 30; x += 3) stroke([point(x, -2.5, -25), point(x, -2.5, 25)], 'rgba(66,140,170,.07)', .7)
    for (let z = -25; z <= 25; z += 3) stroke([point(-32, -2.5, z), point(30, -2.5, z)], 'rgba(66,140,170,.07)', .7)
    const cells = terrain.cells.map(cell => ({ ...cell, depth: project(cell.corners[0]).depth })).sort((a, b) => b.depth - a.depth)
    for (const cell of cells) {
      path(cell.corners, true)
      ctx.fillStyle = `rgba(${11 + cell.shade * 7},${38 + cell.shade * 13},${53 + cell.shade * 19},${cell.fade * .83})`
      ctx.fill(); ctx.strokeStyle = `rgba(82,179,189,${cell.fade * .075})`; ctx.lineWidth = .65; ctx.stroke()
    }
    for (const contour of terrain.contours) stroke(contour.points, `rgba(103,213,211,${contour.fade * .24})`, .8)
    const sweep = (time * 1.3 % 58) - 29
    stroke(Array.from({ length: 60 }, (_, i) => {
      const z = -19 + i * .65
      return point(sweep, terrainHeight(sweep, z) + .07, z)
    }), 'rgba(98,242,222,.25)', 1.1)
  }

  const drawStreams = time => {
    ctx.lineCap = 'round'
    for (let index = 0; index < streams.length; index += width < 700 ? 2 : 1) {
      const stream = streams[index]
      stroke(stream.points, `rgba(80,182,215,${stream.layer === 2 ? .065 : .035})`, .65)
      const head = ((time * stream.speed + stream.phase) % 1) * 60
      const alpha = Math.sin(head / 60 * Math.PI) * (stream.layer > 2 ? .38 : .6)
      for (let tail = 7; tail >= 0; tail--) {
        const at = head - tail
        if (at <= 0 || at >= 60) continue
        const i = Math.floor(at), t = at - i, a = stream.points[i], b = stream.points[i + 1]
        const p = point(lerp(a.x, b.x, t), lerp(a.y, b.y, t), lerp(a.z, b.z, t))
        stroke([p, point(p.x + .55, p.y, p.z + .04)],
          `rgba(${stream.layer < 2 ? '108,242,218' : '100,198,255'},${alpha * (1 - tail / 8)})`, tail < 2 ? 1.65 : .9)
      }
    }
  }

  const drawCorridor = time => {
    for (let i = 0; i < route.length - 1; i++) {
      const a = route[i], b = route[i + 1], side = normalize(point(-(b.z - a.z), 0, b.x - a.x))
      path([point(a.x + side.x * .5, a.y - .12, a.z + side.z * .5), point(b.x + side.x * .5, b.y - .12, b.z + side.z * .5),
        point(b.x - side.x * .5, b.y - .12, b.z - side.z * .5), point(a.x - side.x * .5, a.y - .12, a.z - side.z * .5)], true)
      ctx.fillStyle = 'rgba(68,204,220,.055)'; ctx.fill()
    }
    ctx.setLineDash([4, 7]); stroke(route, 'rgba(122,219,224,.32)'); ctx.setLineDash([])
    for (const phase of [.04, .28, .52, .76]) {
      const waypoint = routeAt(phase), ground = point(waypoint.x, terrainHeight(waypoint.x, waypoint.z) + .1, waypoint.z)
      stroke([ground, waypoint], 'rgba(125,202,207,.18)', .8)
      const pulse = (time * .32 + phase) % 1
      ring(ground, .55 + pulse * 1.8, `rgba(115,239,218,${(1 - pulse) * .38})`)
      ring(ground, .48, 'rgba(156,245,227,.55)')
      const p = project(waypoint)
      ctx.beginPath(); ctx.arc(p.x, p.y, 2.1, 0, TAU); ctx.fillStyle = '#f3d2a1'; ctx.fill()
    }
  }

  const drawAircraft = (phase, scale, time, secondary = false) => {
    const position = routeAt(phase), ahead = routeAt(phase + .003)
    const yaw = Math.atan2(-(ahead.x - position.x), -(ahead.z - position.z)), roll = Math.sin(phase * TAU * 2 - .5) * .16
    const transform = ([x, y, z]) => {
      const rx = (x * Math.cos(roll) + y * Math.sin(roll)) * scale, ry = (y * Math.cos(roll) - x * Math.sin(roll)) * scale
      return point(position.x + rx * Math.cos(yaw) + z * scale * Math.sin(yaw), position.y + ry,
        position.z - rx * Math.sin(yaw) + z * scale * Math.cos(yaw))
    }
    const center = project(position), radius = center.scale * 6 * scale
    const aura = ctx.createRadialGradient(center.x, center.y, 0, center.x, center.y, radius)
    aura.addColorStop(0, 'rgba(84,220,232,.13)'); aura.addColorStop(1, 'rgba(84,220,232,0)')
    ctx.fillStyle = aura; ctx.fillRect(center.x - radius, center.y - radius, radius * 2, radius * 2)
    for (let i = 1; i <= 25; i++) stroke([routeAt(phase - i * .0018), routeAt(phase - (i - 1) * .0018)],
      `rgba(139,250,228,${(1 - i / 26) * .68})`, secondary ? 1.2 : 2.1)
    const pieces = [
      { color: '#74aab9', points: [[-.2,.1,-.9],[-4.8,.02,.25],[-4.45,.02,.94],[-.23,.1,.6]] },
      { color: '#bde0e4', points: [[.2,.1,-.9],[4.8,.02,.25],[4.45,.02,.94],[.23,.1,.6]] },
      { color: '#74adb7', points: [[-.18,.2,1.2],[-1.7,.12,2],[-1.65,.12,2.3],[-.1,.24,2.1]] },
      { color: '#c1e5e7', points: [[.18,.2,1.2],[1.7,.12,2],[1.65,.12,2.3],[.1,.24,2.1]] },
      { color: '#32637d', points: [[0,.06,-3],[-.4,.16,-.8],[-.27,.12,1.4],[0,.22,2.5],[0,-.15,-.1]] },
      { color: '#d9f0eb', points: [[0,.06,-3],[0,.52,-.8],[0,.32,2.5],[-.27,.26,1.3],[-.4,.25,-.8]] },
      { color: '#a1cdd2', points: [[0,.06,-3],[.4,.25,-.8],[.27,.26,1.3],[0,.32,2.5],[0,.52,-.8]] },
      { color: '#287a97', points: [[0,.36,1.15],[0,1.5,1.9],[0,.32,2.5]] },
      { color: '#214c65', points: [[-.19,.43,-1.5],[0,.55,-.82],[.19,.43,-1.5],[0,.24,-2.25]] },
    ].map(piece => ({ ...piece, points: piece.points.map(transform) }))
    pieces.sort((a, b) => project(b.points[0]).depth - project(a.points[0]).depth)
    for (const piece of pieces) {
      path(piece.points, true); ctx.fillStyle = piece.color; ctx.fill()
      ctx.strokeStyle = 'rgba(210,247,248,.5)'; ctx.lineWidth = .65; ctx.stroke()
    }
    // The lift rotors and banking turns belong to the scene, not the login form.
    for (const x of [-1.8, 1.8]) {
      stroke([transform([x,.22,-1.05]), transform([x,.22,1.3])], '#30627b', Math.max(1, center.scale * .11 * scale))
      for (const z of [-1.05, 1.3]) {
        stroke(Array.from({ length: 33 }, (_, i) => transform([x + Math.cos(i / 32 * TAU) * .74,.34,z + Math.sin(i / 32 * TAU) * .74])), 'rgba(132,232,237,.36)', .75)
        const angle = time * 35 * Math.sign(x) + z
        stroke([transform([x - Math.cos(angle) * .74,.35,z - Math.sin(angle) * .74]),
          transform([x + Math.cos(angle) * .74,.35,z + Math.sin(angle) * .74])], 'rgba(209,253,249,.72)', 1.3)
      }
    }
    for (const x of [-4.7, 4.7]) {
      const light = project(transform([x,.07,.4]))
      ctx.beginPath(); ctx.arc(light.x, light.y, secondary ? 1.4 : 2, 0, TAU)
      ctx.fillStyle = x < 0 ? '#77ffe0' : '#ffd093'; ctx.shadowColor = ctx.fillStyle; ctx.shadowBlur = 9
      ctx.fill(); ctx.shadowBlur = 0
    }
    if (!secondary && width > 760) {
      const labelX = center.x + center.scale * 4.4, labelY = center.y - center.scale * 2.3
      ctx.beginPath(); ctx.moveTo(center.x + center.scale * 1.4, center.y - center.scale * .5)
      ctx.lineTo(labelX - 8, labelY + 5); ctx.lineTo(labelX + 65, labelY + 5)
      ctx.strokeStyle = 'rgba(161,228,235,.38)'; ctx.lineWidth = .7; ctx.stroke()
      ctx.font = '10px "Microsoft YaHei", sans-serif'; ctx.fillStyle = 'rgba(189,235,239,.75)'; ctx.fillText('低空飞行航迹', labelX, labelY)
    }
  }

  const draw = time => {
    if (!width || !height) return
    ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0); ctx.clearRect(0, 0, width, height)
    drift.x = lerp(drift.x, pointer.x, .035); drift.y = lerp(drift.y, pointer.y, .035)
    camera = point(28 + drift.x * 1.5 + Math.sin(time * .06) * .7, 27 + drift.y, 39)
    forward = normalize(subtract(point(-1, 3, 1), camera)); right = normalize(cross(forward, point(0, 1, 0))); up = cross(right, forward)
    focal = Math.min(width * (width < 800 ? 1.5 : .86), height * 1.3)
    origin = { x: width * (width < 900 ? .44 : .36), y: height * .57 }
    ctx.save()
    const light = ctx.createRadialGradient(origin.x, origin.y, 0, origin.x, origin.y, focal * .72)
    light.addColorStop(0, 'rgba(20,100,116,.16)'); light.addColorStop(1, 'rgba(4,18,32,0)')
    ctx.fillStyle = light; ctx.fillRect(0, 0, width, height)
    drawTerrain(time); drawCorridor(time); drawStreams(time)
    const phase = .14 + time / 48
    const aircraft = [{ phase, scale: 1.15, secondary: false }, { phase: phase + .48, scale: .58, secondary: true }]
      .sort((a, b) => project(routeAt(b.phase)).depth - project(routeAt(a.phase)).depth)
    aircraft.forEach(plane => drawAircraft(plane.phase, plane.scale, time, plane.secondary))
    ctx.restore()
  }
  const tick = now => {
    if (disposed || document.hidden || reducedMotion.matches) return
    frame = requestAnimationFrame(tick)
    if (now - last < 1000 / 36) return
    if (last) elapsed += Math.min((now - last) / 1000, .1)
    last = now; draw(elapsed)
  }
  const start = () => {
    cancelAnimationFrame(frame); last = 0
    if (!document.hidden && !reducedMotion.matches && !disposed) frame = requestAnimationFrame(tick)
    else draw(elapsed)
  }
  const resize = () => {
    const box = canvas.getBoundingClientRect(); width = box.width; height = box.height
    pixelRatio = Math.min(window.devicePixelRatio || 1, 1.75)
    canvas.width = Math.round(width * pixelRatio); canvas.height = Math.round(height * pixelRatio); draw(elapsed)
  }
  const move = event => { pointer = { x: clamp(event.clientX / Math.max(width, 1) - .5, -.5, .5), y: clamp(event.clientY / Math.max(height, 1) - .5, -.5, .5) } }
  const observer = new ResizeObserver(resize)
  observer.observe(canvas)
  document.addEventListener('visibilitychange', start); reducedMotion.addEventListener('change', start)
  window.addEventListener('pointermove', move, { passive: true })
  resize(); start()
  return () => {
    disposed = true; cancelAnimationFrame(frame); observer.disconnect()
    document.removeEventListener('visibilitychange', start); reducedMotion.removeEventListener('change', start)
    window.removeEventListener('pointermove', move)
  }
}
