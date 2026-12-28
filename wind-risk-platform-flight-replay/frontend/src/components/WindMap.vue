<script setup>
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import 'leaflet-velocity'
import 'leaflet-velocity/dist/leaflet-velocity.css'
import { onBeforeUnmount, onMounted, watch, ref, computed } from 'vue'
import WorkspaceIcon from './WorkspaceIcon.vue'
import SearchBudgetBar from './SearchBudgetBar.vue'
import { createWindSpeedCanvasLayer } from '../layers/WindSpeedCanvasLayer'
import { getRouteChartSample } from '../utils/routeChartSelection'
import { formatReplayTime } from '../utils/flightReplay'
import { createReplayVelocityLayer } from '../layers/ReplayVelocityLayer'
import { windFeelForRange } from '../utils/windFeel'
import { mergeSearchCorridors } from '../utils/searchCorridors'
import { RECOMMENDATION_COLORS } from '../utils/recommendations'
import { windBandIndex, WIND_BAND_COLORS, WIND_BAND_LABELS } from '../utils/windBands.js'
import { createFrameRenderGate } from '../utils/frameRenderGate.js'
import { createTileQueue } from '../utils/tileQueue.js'
import { downscaleWindBounds } from '../utils/wrfWindBackground.js'

const props = defineProps({
  wind: Object,
  heatmap: Object,
  wrfDomain: Array,
  gfsBackground: Object,
  layers: { type: Object, required: true },
  thresholds: { type: Object, required: true },
  analysis: Object,
  planner: Object,
  selectedSampleIndex: { type: Number, default: null },
  metadata: Object,
  flightMode: Boolean,
  flightProfile: Object,
  aircraftPosition: Object,
  customDrawing: Object,
  pickingCenter: Boolean,
  layoutInsets: { type: Object, default: () => ({ left: 12, right: 12 }) },
  dockHeight: { type: Number, default: 0 },
  searchProgress: Object,
  searchBudget: Object,
  candidatePreview: Object,
  recommendations: Array,
  recommendationPreview: Boolean,
  detourEndpoints: Array,
  frameKey: String,
  planningPoints: Array,
  requiredWaypoints: Array,
})
const emit = defineEmits(['center-picked', 'point-click', 'route-created', 'zoom-changed', 'view-change', 'drawing-point-add', 'drawing-point-move', 'wind-frame-ready'])
const frameGate = createFrameRenderGate((key) => emit('wind-frame-ready', key))
const budgetDock = ref(null)

let map
let heatLayer
let velocityLayer
let velocityBoundsKey
let gfsHeatLayer
let gfsVelocityLayer
let wrfBoundaryLayer
let routeGroup
let searchGroup
let recommendationGroup
let routeSelectionGroup
let flightProgressGroup
let drawnGroup
let customDraftGroup
let draftMarkers = []
let draftLine
let draftOutline
let drawingModeActive = false
let restoreDoubleClickZoom = false
let viewTimer

// WRF/WPS domain center near Wuhu Aerospace Industrial Park, about 10 km x 10 km.
const CHINA_INITIAL_BOUNDS = [[18.0, 73.0], [54.0, 135.0]]

const searchLines = computed(() => {
  if (props.customDrawing?.active || !props.layers.route) return []
  if (props.candidatePreview) return [{ direction: 'preview', points: props.candidatePreview.points }]
  return mergeSearchCorridors(props.searchProgress)
})
const renderSearchCorridors = () => {
  if (!searchGroup) return
  searchGroup.clearLayers()
  for (const line of searchLines.value) {
    for (const style of [{ color: '#0f172a', weight: 6, opacity: .9, className: 'search-corridor-outline' },
      { color: line.direction === 'preview' ? '#ffd08a' : '#00f3ff', weight: 4, opacity: 1,
        className: `search-corridor search-corridor-${line.direction}` }]) {
      L.polyline(line.points.map(([lon, lat]) => [lat, lon]), {
        pane: 'searchCorridorPane', ...style, dashArray: '10 8', dashOffset: '0',
        lineCap: 'round', lineJoin: 'round', interactive: false,
      }).addTo(searchGroup)
    }
  }
}

const renderRecommendations = () => {
  if (!recommendationGroup) return
  recommendationGroup.clearLayers()
  if (props.customDrawing?.active || !props.layers.route) return
  for (const [index, card] of (props.recommendations || []).entries()) {
    const points = card.segment_points || card.plan.points
    for (const style of [{ color: '#0f172a', weight: 6, opacity: .9 }, { color: RECOMMENDATION_COLORS[index], weight: 4, opacity: 1 }]) {
      L.polyline(points.map(([lon,lat]) => [lat,lon]), { pane: 'recommendationPane', ...style, dashArray: '10 8',
        dashOffset: '0', lineCap: 'round', lineJoin: 'round', interactive: false, className: 'recommendation-route' }).addTo(recommendationGroup)
    }
    if (points.length >= 2) {
      const middle=points.length === 2 ? [(points[0][0]+points[1][0])/2,(points[0][1]+points[1][1])/2] : points[Math.floor(points.length/2)]
      L.circleMarker([middle[1],middle[0]], { pane: 'recommendationPane', radius: 4,
        color: RECOMMENDATION_COLORS[index], fillColor: RECOMMENDATION_COLORS[index], fillOpacity: 1, interactive: false })
        .bindTooltip(`方案 ${index+1}`, { permanent: true, direction: 'top', className: 'recommendation-label' }).addTo(recommendationGroup)
    }
  }
  for (const [index, point] of (props.detourEndpoints || []).entries()) {
    L.circleMarker([point[1],point[0]], { pane: 'recommendationPane', radius: 7, color: '#ffb347', weight: 2, fillOpacity: .8 })
      .bindTooltip(index === 0 ? '绕行端点 A' : '绕行端点 B', { permanent: true, direction: 'bottom' }).addTo(recommendationGroup)
  }
}

const velocityOptions = (data) => {
  const thresholds = { ...props.thresholds }
  return {
    data, displayValues: false,
    velocityScale: .007, maxVelocity: thresholds.danger + 5,
    particleAge: 60, colorScale: [...WIND_BAND_COLORS],
    colorIndex: speed => windBandIndex(speed, thresholds),
    visibleBands: [...activeBlocks.value],
  }
}

const downscaleBounds = computed(() => downscaleWindBounds(props.wind))

const renderWind = () => {
  if (!map) return
  if (!props.layers.velocity || !props.wind?.velocity) {
    velocityLayer?.remove()
    velocityLayer = null
    return
  }
  const key = props.frameKey
  const boundsKey = downscaleBounds.value?.join(',')
  if (velocityLayer && velocityBoundsKey !== boundsKey) {
    velocityLayer.remove()
    velocityLayer = null
  }
  velocityBoundsKey = boundsKey
  const options = { ...velocityOptions(props.wind.velocity), lineWidth: 4, particleMultiplier: 1 / 400,
    includeBounds: downscaleBounds.value, opacity: .98, onFrameReady: () => frameGate.ready(key, 'velocity') }
  if (velocityLayer) velocityLayer.setOptions(options)
  else velocityLayer = createReplayVelocityLayer(options).addTo(map)
}

const heatBlocks = computed(() => [
  { min: 0, max: props.thresholds.safe, label: `0–${props.thresholds.safe}` },
  { min: props.thresholds.safe, max: props.thresholds.notice, label: `${props.thresholds.safe}–${props.thresholds.notice}` },
  { min: props.thresholds.notice, max: props.thresholds.warning, label: `${props.thresholds.notice}–${props.thresholds.warning}` },
  { min: props.thresholds.warning, max: props.thresholds.danger, label: `${props.thresholds.warning}–${props.thresholds.danger}` },
  { min: props.thresholds.danger, max: Infinity, label: `${props.thresholds.danger}+` },
].map((block, i) => ({ ...block, name: WIND_BAND_LABELS[i], color: WIND_BAND_COLORS[i], feel: windFeelForRange(block.min, block.max) })))
const legendCollapsed = ref(false)
const activeBlocks = ref([])
const hoveredBand = ref(null)
const focusedBand = ref(null)
const describedBand = computed(() => hoveredBand.value ?? focusedBand.value)
const windFeel = computed(() => heatBlocks.value[describedBand.value])
const dismissWindFeel = () => { hoveredBand.value = focusedBand.value = null }

const toggleBlock = (i) => {
  activeBlocks.value = activeBlocks.value.includes(i)
    ? activeBlocks.value.filter(index => index !== i) : [...activeBlocks.value, i]
}
function toggleLegend() {
  dismissWindFeel()
  legendCollapsed.value = !legendCollapsed.value
}
const showAllBands = () => { activeBlocks.value = [] }
watch(() => props.layers.heatmap || props.layers.velocity, visible => { if (!visible) dismissWindFeel() })

const filterRanges = computed(() => activeBlocks.value.length
  ? activeBlocks.value.map(i => [heatBlocks.value[i].min, heatBlocks.value[i].max]) : null)

const renderHeatmap = () => {
  if (!map) return
  if (props.layers.heatmap && props.heatmap?.wind_speed) {
    const options = {
      filterRanges: filterRanges.value,
      includeBounds: downscaleWindBounds(props.heatmap),
      windVelocity: props.wind?.velocity,
      thresholds: props.thresholds,
      showMutation: props.layers.mutation
    }
    if (heatLayer) heatLayer.setData(props.heatmap.wind_speed, options)
    else heatLayer = createWindSpeedCanvasLayer(props.heatmap.wind_speed, options).addTo(map)
    const key = props.frameKey
    requestAnimationFrame(() => frameGate.ready(key, 'heatmap'))
  } else if (heatLayer) {
    map.removeLayer(heatLayer)
    heatLayer = null
  }
}

const renderGfsBackground = () => {
  if (!map) return
  const fields = props.wrfDomain && props.gfsBackground?.fields
  if (props.layers.heatmap && fields?.heatmap?.wind_speed) {
    const options = { pane: 'gfsHeatPane', opacity: .37, excludeBounds: props.wrfDomain, filterRanges: filterRanges.value }
    if (gfsHeatLayer) gfsHeatLayer.setData(fields.heatmap.wind_speed, options)
    else gfsHeatLayer = createWindSpeedCanvasLayer(fields.heatmap.wind_speed, options).addTo(map)
  } else {
    gfsHeatLayer?.remove()
    gfsHeatLayer = null
  }

  if (props.layers.velocity && fields?.wind?.velocity) {
    const options = { ...velocityOptions(fields.wind.velocity), paneName: 'gfsVelocityPane', excludeBounds: props.wrfDomain,
      lineWidth: 2.5, particleMultiplier: 1 / 750, frameRate: 10, opacity: .73 }
    if (gfsVelocityLayer) gfsVelocityLayer.setOptions(options)
    else gfsVelocityLayer = createReplayVelocityLayer(options).addTo(map)
  } else {
    gfsVelocityLayer?.remove()
    gfsVelocityLayer = null
  }
}

const renderWrfBoundary = () => {
  if (!map) return
  wrfBoundaryLayer?.remove()
  wrfBoundaryLayer = null
  if (!props.wrfDomain || !(props.layers.velocity || props.layers.heatmap)) return
  const [west, south, east, north] = props.wrfDomain
  const bounds = [[south, west], [north, east]]
  const style = { pane: 'wrfBoundaryPane', dashArray: '7 6', lineCap: 'butt', fill: false, interactive: false }
  wrfBoundaryLayer = L.layerGroup([
    L.rectangle(bounds, { ...style, color: '#162b37', weight: 4, opacity: .85 }),
    L.rectangle(bounds, { ...style, color: '#ff394b', weight: 2.5, opacity: 1 }),
  ]).addTo(map)
}

const gfsValidTime = computed(() => props.gfsBackground?.fields?.wind.metadata.valid_time)
const gfsTimeLabel = computed(() => gfsValidTime.value && new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
}).format(Date.parse(gfsValidTime.value)))

const endpoints = new Map()
let routeLine, routeOutline, lastGeometry, lastEvents
const eventMarkers = []

function updateEndpoint(label, text, sample, color, direction = 'right') {
  const pair = text?.split(',').slice(0,2).map(Number)
  const point = pair?.length === 2 && pair.every(Number.isFinite) ? [pair[1],pair[0]] : sample && [sample.lat,sample.lon]
  const marker = endpoints.get(label)
  if (!point) {
    if (marker) { routeGroup.removeLayer(marker); endpoints.delete(label) }
  } else if (marker) {
    if (!marker.getLatLng().equals(point)) marker.setLatLng(point)
  } else {
    endpoints.set(label,L.circleMarker(point,{radius:6,fillColor:color,color:'#fff',weight:2,opacity:1,fillOpacity:1})
      .bindTooltip(label, { permanent: true, direction, offset: [0, direction === 'top' ? -6 : direction === 'bottom' ? 6 : 0] }).addTo(routeGroup))
  }
}

const renderRoute = () => {
  if (!map) return
  const drawing = props.customDrawing?.active
  const demo = Array.isArray(props.planningPoints)
  const points = props.planner?.points
  const samples = demo ? props.flightProfile?.analysis?.samples : props.analysis?.samples
  const fallback = index => samples?.length >= 2 ? samples.at(index) : points?.length >= 2
    ? {lon:points.at(index)[0],lat:points.at(index)[1]} : null
  updateEndpoint('起点',!drawing && props.planner?.startText || '',!drawing && fallback(0),'#44d7b6')
  updateEndpoint('终点',!drawing && props.planner?.endText || '',!drawing && fallback(-1),'#ea5455')

  // Only user-selected intermediate stops are mandatory; routing vertices are not.
  const via = !drawing && props.layers.route ? props.requiredWaypoints?.slice(1, -1) : null
  const activeLabels = new Set(['起点', '终点'])
  via?.forEach(([lon, lat], index) => {
    const label = `途径点${index + 1}`
    activeLabels.add(label)
    updateEndpoint(label, '', { lon, lat }, '#f5ab3a', index % 2 ? 'bottom' : 'top')
  })
  for (const label of endpoints.keys()) {
    if (!activeLabels.has(label)) updateEndpoint(label, '', null)
  }

  let geometry
  if (!drawing && props.layers.route && (!props.recommendationPreview || points?.length)) {
    if (demo) geometry = props.planningPoints
    else if ((props.flightMode || props.recommendationPreview) && points?.length) geometry = points
    else geometry = samples?.length ? samples : points
  }
  if (geometry?.length < 2) geometry = undefined
  if (geometry !== lastGeometry) {
    lastGeometry = geometry
    if (geometry) {
      const latlngs = geometry === samples ? geometry.map(p=>[p.lat,p.lon]) : geometry.map(p=>[p[1],p[0]])
      if (routeLine) {
        routeOutline.setLatLngs(latlngs)
        routeLine.setLatLngs(latlngs)
      } else {
        const style = {lineCap:'round',lineJoin:'round'}
        routeOutline=L.polyline(latlngs,{...style,color:'#0f172a',weight:6,opacity:.9}).addTo(routeGroup)
        routeLine=L.polyline(latlngs,{...style,color:'#00f3ff',weight:4,opacity:1}).addTo(routeGroup)
      }
    } else if (routeLine) {
      routeGroup.removeLayer(routeLine)
      routeGroup.removeLayer(routeOutline)
      routeLine=routeOutline=undefined
    }
  }
  for (const marker of endpoints.values()) marker.bringToFront()
  const events = geometry && props.flightMode && !demo ? props.flightProfile?.events : undefined
  if (events === lastEvents) return
  lastEvents=events
  for (const marker of eventMarkers.splice(0)) routeGroup.removeLayer(marker)
  for (const event of events || []) {
    const label = document.createElement('div')
    label.textContent = `${formatReplayTime(event.eta)} 北京时间 · ${event.reason}`
    eventMarkers.push(L.circleMarker([event.lat,event.lon],{color:'#fff',weight:1,fillColor:'#ea5455',fillOpacity:1,radius:4})
      .bindTooltip(label).addTo(routeGroup))
  }
}

const clearRoute = () => {
  drawnGroup?.clearLayers()
  routeGroup?.clearLayers()
  routeLine=routeOutline=lastGeometry=lastEvents=undefined
  endpoints.clear()
  eventMarkers.length=0
  routeSelectionGroup?.clearLayers()
  flightProgressGroup?.clearLayers()
}

const renderFlightProgress = () => {
  if (!map || !flightProgressGroup) return
  flightProgressGroup.clearLayers()
  const profile = props.flightProfile, position = props.aircraftPosition
  if (props.customDrawing?.active || !props.flightMode || !props.layers.route || !profile || !position) return
  const passed = profile.analysis.samples.filter((sample) => sample.elapsed_seconds <= position.elapsed_seconds)
    .map((sample) => [sample.lat, sample.lon])
  passed.push([position.lat, position.lon])
  if (passed.length > 1) L.polyline(passed, { color: '#e2e8f0', weight: 2, dashArray: '7, 6',
    opacity: .75, interactive: false, pane: 'flightProgressPane' }).addTo(flightProgressGroup)
  const icon = L.divIcon({ className: 'flight-aircraft-icon', iconSize: [28, 28], iconAnchor: [14, 14],
    html: `<svg width="28" height="28" viewBox="0 0 28 28" role="img" aria-label="飞机预计位置" style="transform: rotate(${position.flight_heading}deg); filter: drop-shadow(0 1px 3px #000)"><path d="M14 2 L18 11 L25 17 L25 20 L17 17 L17 23 L20 26 L14 24 L8 26 L11 23 L11 17 L3 20 L3 17 L10 11 Z" fill="white" stroke="#0f172a" stroke-width="1.3"/></svg>` })
  const at = new Date(Date.parse(profile.departure_at) + position.elapsed_seconds * 1000).toISOString()
  L.marker([position.lat, position.lon], { icon, interactive: false, pane: 'flightProgressPane' })
    .bindTooltip(`飞机预计位置 · ${formatReplayTime(at)} 北京时间`, { direction: 'top', offset: [0, -10] })
    .addTo(flightProgressGroup)
}

const renderRouteSelection = () => {
  if (!map || !routeSelectionGroup) return
  routeSelectionGroup.clearLayers()
  if (props.customDrawing?.active || !props.layers.route) return
  const sample = getRouteChartSample(props.analysis?.samples, props.selectedSampleIndex)
  if (!sample) return
  const latlng = [sample.lat, sample.lon]
  L.circleMarker(latlng, {
    pane: 'routeSelectionPane',
    radius: 15,
    color: '#ff3b30',
    weight: 2,
    fillColor: '#ff3b30',
    fillOpacity: 0.2,
    interactive: false,
  }).addTo(routeSelectionGroup)
  const marker = L.circleMarker(latlng, {
    pane: 'routeSelectionPane',
    radius: 7,
    color: '#fff',
    weight: 2,
    fillColor: '#ff3b30',
    fillOpacity: 1,
    interactive: false,
  }).addTo(routeSelectionGroup)
  const label = document.createElement('div')
  label.style.whiteSpace = 'pre-line'
  label.style.width = '280px'
  label.style.lineHeight = '1.6'
  label.textContent = `航线里程 ${Number(sample.distance_km || 0).toFixed(3)} km\n位置 ${sample.lon.toFixed(5)}, ${sample.lat.toFixed(5)}`
  if (props.flightMode) label.textContent += `\n预计经过 ${formatReplayTime(sample.eta)} 北京时间\n风速 ${Number.isFinite(sample.wind_speed) ? sample.wind_speed.toFixed(2) + ' m/s' : '数据不足'}\n${sample.reason}`
  marker.bindTooltip(label, { permanent: true, direction: 'top', offset: [0, -15] })
  map.panInside(latlng, { padding: [40, 40] })
}

const clearDrawnRoute = () => {
  drawnGroup?.clearLayers()
}

const synchronizeDrawingMode = () => {
  if (!map) return
  const active = Boolean(props.customDrawing?.active)
  if (active === drawingModeActive) return
  drawingModeActive = active
  if (active) {
    map.closePopup()
    drawnGroup.clearLayers()
    restoreDoubleClickZoom = map.doubleClickZoom.enabled()
    map.doubleClickZoom.disable()
  } else {
    if (restoreDoubleClickZoom) map.doubleClickZoom.enable()
  }
}

const renderCustomRoute = () => {
  if (!map || !customDraftGroup) return
  customDraftGroup.clearLayers()
  draftMarkers = []
  draftLine = draftOutline = undefined
  if (!props.customDrawing?.active) return
  const points = props.customDrawing.points.map(([lon, lat]) => [lat, lon])
  if (points.length > 1) {
    draftOutline = L.polyline(points, { pane: 'customRoutePane', color: '#0f172a', weight: 6, interactive: false }).addTo(customDraftGroup)
    draftLine = L.polyline(points, { pane: 'customRoutePane', color: '#00f3ff', weight: 4, interactive: false,
      className: 'custom-route-preview' }).addTo(customDraftGroup)
  }
  points.forEach((point, index) => {
    const marker = L.marker(point, { pane: 'customRoutePane', draggable: !props.customDrawing.saving,
      bubblingMouseEvents: false, autoPan: true, title: `航点 ${index + 1}`,
      icon: L.divIcon({ className: 'custom-route-waypoint', iconSize: [28, 28], iconAnchor: [14, 14],
        html: `<span>${index + 1}</span>` }),
    }).addTo(customDraftGroup)
    marker.on('drag', () => {
      const positions = draftMarkers.map((item) => item.getLatLng())
      draftLine?.setLatLngs(positions)
      draftOutline?.setLatLngs(positions)
    })
    marker.on('dragend', () => {
      if (props.customDrawing?.saving) return
      const position = marker.getLatLng().wrap()
      emit('drawing-point-move', { index, lon: position.lng, lat: position.lat })
    })
    draftMarkers.push(marker)
  })
}

const focusArea = (target) => {
  if (!map || !target) return
  if (Array.isArray(target.bounds)) {
    const viewport = map.getSize()
    const leftPadding = Math.min(props.layoutInsets.left + 20, viewport.x / 2 - 20)
    const rightPadding = Math.min(props.layoutInsets.right + 20, viewport.x / 2 - 20)
    const bottomHeight = Math.max(props.dockHeight, budgetDock.value?.offsetHeight ?? 0)
    map.flyToBounds(target.bounds, {
      paddingTopLeft: [leftPadding, Math.min(130, viewport.y / 3)],
      paddingBottomRight: [rightPadding, Math.min(bottomHeight + 48, viewport.y / 3)],
      maxZoom: target.maxZoom || 11,
      duration: 0.8,
    })
    return
  }
  if (Array.isArray(target.center)) {
    map.flyTo(target.center, target.zoom || map.getZoom(), {
      duration: 0.8,
    })
  }
}

const reportVisibleArea = () => {
  clearTimeout(viewTimer)
  viewTimer = setTimeout(() => {
    const size = map?.getSize()
    if (!size || size.x <= props.layoutInsets.left + props.layoutInsets.right || !size.y) return
    const topLeft = map.containerPointToLatLng([props.layoutInsets.left, 0])
    const bottomRight = map.containerPointToLatLng([size.x - props.layoutInsets.right, size.y])
    emit('view-change', [topLeft.lng, bottomRight.lat, bottomRight.lng, topLeft.lat])
  }, 120)
}

defineExpose({ clearRoute, clearDrawnRoute, focusArea, closePopup: () => map?.closePopup() })
watch(() => [props.layoutInsets.left, props.layoutInsets.right], reportVisibleArea, { flush: 'post' })
watch([() => props.frameKey, () => props.layers.velocity, () => props.layers.heatmap,
  () => props.wind, () => props.heatmap], () => frameGate.reset(props.frameKey,
  [...(props.layers.velocity && props.wind?.velocity ? ['velocity'] : []),
    ...(props.layers.heatmap && props.heatmap?.wind_speed ? ['heatmap'] : [])]), { immediate: true })
watch(() => props.customDrawing?.active, synchronizeDrawingMode)
watch(searchLines, renderSearchCorridors)
watch(() => [props.recommendations, props.detourEndpoints, props.layers.route, props.customDrawing?.active], renderRecommendations, { deep: true })
watch([() => props.customDrawing?.active, () => props.customDrawing?.points, () => props.customDrawing?.saving], renderCustomRoute)
// Frames are replaced atomically; traversing every U/V value on every update
// adds work without detecting any legitimate in-place weather edits.
const bandChanges = [activeBlocks, () => props.thresholds.safe,
  () => props.thresholds.notice, () => props.thresholds.warning, () => props.thresholds.danger]
watch([() => props.wind, () => props.frameKey, () => props.layers.velocity, ...bandChanges], renderWind)
watch(
  [() => props.heatmap, () => props.wind, () => props.frameKey, () => props.layers.heatmap,
    () => props.layers.mutation, () => props.thresholds.maxHorizontalWindShear, ...bandChanges],
  renderHeatmap,
)
const domainKey = computed(() => props.wrfDomain?.join(','))
watch([domainKey, () => props.layers.heatmap || props.layers.velocity], renderWrfBoundary)
watch([domainKey, () => props.gfsBackground?.fields, () => props.layers.velocity, () => props.layers.heatmap,
  ...bandChanges], renderGfsBackground)
watch([() => props.analysis?.samples, () => props.flightMode, () => props.flightProfile, () => props.layers.route,
  () => props.recommendationPreview, () => props.planner?.startText, () => props.planner?.endText,
  () => props.planner?.points, () => props.customDrawing?.active, () => props.planningPoints, () => props.requiredWaypoints], renderRoute)
watch(() => [props.aircraftPosition, props.flightMode, props.layers.route, props.customDrawing?.active], renderFlightProgress, { deep: true })
watch([() => props.selectedSampleIndex, () => props.analysis?.samples, () => props.layers.route, () => props.customDrawing?.active], renderRouteSelection, { flush: 'post' })

onMounted(() => {
  map = L.map('wind-map', { zoomControl: false, attributionControl: true }).fitBounds(CHINA_INITIAL_BOUNDS, { padding: [12, 12] })
  map.createPane('windHeatPane')
  map.getPane('windHeatPane').style.zIndex = 350
  for (const [name, zIndex] of [['gfsHeatPane', 340], ['gfsVelocityPane', 360], ['wrfBoundaryPane', 395]]) {
    const pane = map.createPane(name)
    pane.style.zIndex = zIndex
    pane.style.pointerEvents = 'none'
  }
  map.createPane('searchCorridorPane')
  map.getPane('searchCorridorPane').style.zIndex = 390
  map.getPane('searchCorridorPane').style.pointerEvents = 'none'
  map.createPane('routeSelectionPane')
  map.createPane('recommendationPane')
  map.getPane('recommendationPane').style.zIndex = 420
  map.getPane('recommendationPane').style.pointerEvents = 'none'
  map.getPane('routeSelectionPane').style.zIndex = 620
  map.getPane('routeSelectionPane').style.pointerEvents = 'none'
  map.createPane('flightProgressPane')
  map.getPane('flightProgressPane').style.zIndex = 610
  map.getPane('flightProgressPane').style.pointerEvents = 'none'
  map.createPane('customRoutePane')
  map.getPane('customRoutePane').style.zIndex = 625
  const tiles = createTileQueue()
  const basemap = L.gridLayer({
    maxZoom: 18,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  })
  basemap.createTile = ({ z, x, y }, done) => tiles.add(document.createElement('img'), `/api/map-tiles/${z}/${x}/${y}.png`, done)
  basemap.on('tileunload', ({ tile }) => tiles.remove(tile))
  basemap.addTo(map)
  routeGroup = L.featureGroup().addTo(map)
  searchGroup = L.layerGroup().addTo(map)
  recommendationGroup = L.layerGroup().addTo(map)
  routeSelectionGroup = L.layerGroup().addTo(map)
  flightProgressGroup = L.layerGroup().addTo(map)
  drawnGroup = L.featureGroup().addTo(map)
  customDraftGroup = L.layerGroup().addTo(map)
  map.on('click', ({ latlng }) => {
    if (props.pickingCenter) {
      const { lng, lat } = latlng.wrap()
      emit('center-picked', { lon: lng, lat })
      return
    }
    if (props.customDrawing?.active) {
      if (!props.customDrawing.saving) {
        const position = latlng.wrap()
        emit('drawing-point-add', { lon: position.lng, lat: position.lat })
      }
      return
    }
    emit('point-click', { lon: latlng.lng, lat: latlng.lat, map })
  })
  map.on('zoomend', () => emit('zoom-changed', map.getZoom()))
  map.on('moveend resize', reportVisibleArea)
  reportVisibleArea()
  renderWind()
  renderHeatmap()
  renderGfsBackground()
  renderWrfBoundary()
  renderRoute()
  renderSearchCorridors()
  renderRecommendations()
  renderRouteSelection()
  renderFlightProgress()
  synchronizeDrawingMode()
  renderCustomRoute()
})

onBeforeUnmount(() => {
  clearTimeout(viewTimer)
  map?.remove()
})
</script>

<template>
  <div class="map-viewport" :class="{ 'picking-center': pickingCenter }">
    <main id="wind-map" class="wind-map"></main>
    <div v-if="pickingCenter" class="center-pick-hint">
      <WorkspaceIcon name="crosshair" />
      <span role="status">点击地图选择降尺度中心</span>
      <button type="button" title="取消选点 (Esc)" @click="emit('center-picked')">取消选点</button>
    </div>
    <div v-if="searchLines.length && !candidatePreview" class="search-corridor-status" role="status" :style="{ left: `${layoutInsets.left + 12}px` }">
      <span style="color: #00f3ff">候选航线 · 虚线</span>
    </div>
    <div class="wind-legend-position">
      <div v-if="layers.heatmap || layers.velocity" class="wind-heat-legend" :class="{ collapsed: legendCollapsed }" aria-label="风速等级筛选"
        @keydown.esc.stop="dismissWindFeel">
        <div v-if="wrfDomain && !legendCollapsed" class="wind-source-legend" aria-label="风场数据来源">
          <span><i class="wrf-boundary-swatch" aria-hidden="true"></i>{{ downscaleBounds ? '自定义降尺度范围' : 'WRF 降尺度范围' }}</span>
          <span :title="gfsValidTime ? `${formatReplayTime(gfsValidTime)} 北京时间` : undefined">
            <i class="gfs-background-swatch" aria-hidden="true"></i>
            {{ gfsTimeLabel ? `GFS 周边 · ${gfsTimeLabel}` : gfsBackground?.status === 'loading' ? '正在加载 GFS 周边' : '周边暂无 GFS' }}
          </span>
        </div>
        <div class="wind-legend-heading">
          <button type="button" class="legend-toggle" aria-controls="wind-levels" :aria-expanded="!legendCollapsed"
            :title="legendCollapsed ? '展开风速等级' : '收起风速等级'" @click="toggleLegend">
            <strong>风速等级<span v-if="!legendCollapsed">m/s</span></strong>
            <span v-if="legendCollapsed && activeBlocks.length" class="filter-count">{{ activeBlocks.length }}</span>
            <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="m3 6 5 5 5-5" fill="none" stroke="currentColor" stroke-width="1.8" /></svg>
          </button>
          <button v-if="!legendCollapsed" type="button" class="legend-reset" :disabled="!activeBlocks.length" @click="showAllBands">全部</button>
        </div>
        <div v-show="!legendCollapsed" id="wind-levels" class="legend-blocks">
          <button v-for="(block, i) in heatBlocks" :key="block.name" type="button" class="legend-block"
            :aria-pressed="activeBlocks.length === 0 || activeBlocks.includes(i)"
            :aria-describedby="describedBand === i ? 'wind-feel-tooltip' : undefined"
            @pointerenter="$event.pointerType !== 'touch' && (hoveredBand = i)" @pointerleave="hoveredBand = null"
            @focus="focusedBand = $event.currentTarget.matches(':focus-visible') ? i : null" @blur="focusedBand = null"
            @click="toggleBlock(i)">
            <span class="legend-swatch" :style="{ backgroundColor: block.color }" aria-hidden="true"></span>
            <span>{{ block.name }}</span><span class="legend-range">{{ block.label }}</span>
          </button>
        </div>
        <div v-if="!legendCollapsed && windFeel?.feel.length" id="wind-feel-tooltip" class="wind-feel-content" role="tooltip">
          <div class="wind-feel-heading">{{ windFeel.label }} m/s · 地面参考感受</div>
          <p v-for="feel in windFeel.feel" :key="feel.name" class="wind-feel-item">
            <b>{{ feel.name }}</b> {{ feel.description }}
          </p>
        </div>
      </div>
      <div v-if="searchBudget" ref="budgetDock" class="wind-budget-dock">
        <SearchBudgetBar :budget="searchBudget" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.picking-center .wind-map:not(.leaflet-drag-target) { cursor: crosshair; }
.picking-center :deep(.leaflet-interactive) { pointer-events: none; }
.center-pick-hint {
  position: absolute; z-index: 675; top: 14px; left: var(--map-left); right: var(--map-right);
  margin: auto; width: fit-content; max-width: calc(100% - var(--map-left) - var(--map-right));
  display: flex; align-items: center; gap: 10px; padding: 6px 7px 6px 14px;
  border: 1px solid #67c6cd99; border-radius: 10px; background: #102b3ef5; color: #f4ffff;
  box-shadow: 0 5px 20px #020c1660; font-size: 14px; pointer-events: none;
}
.center-pick-hint svg { color: #94eee0; width: 19px; height: 19px; }
.center-pick-hint button {
  pointer-events: auto; flex: none; width: auto; margin: 0; padding: 6px 11px; min-height: 36px;
  background: #204359; border: 1px solid #6c9aaa; border-radius: 6px; color: #edffff; font-size: 13px;
}
@media (max-width: 480px) {
  .center-pick-hint { top: 40px; gap: 7px; padding-left: 10px; font-size: 13px; }
}
.search-corridor-status { position: absolute; top: 14px; z-index: 665; display: flex; gap: 14px; padding: 6px 10px; background: #111e30e8; border-radius: 5px; font-size: 12px; pointer-events: none; }
.wind-source-legend { display: grid; gap: 3px; margin-bottom: 7px; padding-bottom: 6px; border-bottom: 1px solid #56707c; color: #d1e2e9; font-size: 12px; line-height: 1.35; }
.wind-source-legend span { display: flex; align-items: center; gap: 7px; font-variant-numeric: tabular-nums; }
.wrf-boundary-swatch { width: 19px; border-top: 3px dashed #ff394b; }
.gfs-background-swatch { width: 19px; height: 6px; border-radius: 2px; background: #8aa8b9; }
:deep(.custom-route-waypoint) { display: flex; align-items: center; justify-content: center; border: 2px solid #00f3ff; border-radius: 50%; color: #fff; background: #07121cf2; font-size: 12px; font-weight: 700; box-shadow: 0 2px 8px #0009; cursor: grab; }
:deep(.custom-route-waypoint.leaflet-drag-target) { cursor: grabbing; }
</style>
