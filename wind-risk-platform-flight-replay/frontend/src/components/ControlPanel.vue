<script setup>
import CustomDownscaleDialog from './CustomDownscaleDialog.vue'
import DepartureRangeDialog from './DepartureRangeDialog.vue'
import WorkspaceIcon from './WorkspaceIcon.vue'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { exportForRoute, routeDistanceKm } from '../utils/routeRecords'
import { savedRouteFromExport } from '../utils/customRouteDrawing'
import { fromBeijingInput } from '../utils/flightReplay'
import {
  deleteExportedRoute,
  getExportedRouteUrl,
  getExportedWaypointUrl,
  listExportedRoutes,
  parseWaypointText,
  renameExportedRouteFile,
  renameExportedRouteName,
} from '../api'

const dataSources = [
  { value: 'gfs', label: 'GFS 原始数据' },
  { value: 'wrf', label: 'WRF 降尺度' },
]

const plannerTypes = [
  { value: 'astar', label: 'A*' },
  { value: 'lpa_star', label: 'LPA*' },
  { value: 'wa_lpa_star', label: 'WA-LPA*' },
]

const aircraftModels = [
  { value: 'fixed_wing', label: '固定翼无人机' },
]

const planningStrategies = [
  { value: 'distance_priority', label: '路程优先', hint: '在飞行约束内优先缩短航程。' },
  { value: 'balanced', label: '均衡避险', hint: '综合考虑航程和沿途风况。' },
  { value: 'wind_avoidance', label: '避风优先', hint: '优先绕开风影响较大的区域。' },
]

const props = defineProps({
  activeTab: { type: String, required: true },
  options: { type: Object, required: true },
  selection: { type: Object, required: true },
  layers: { type: Object, required: true },
  thresholds: { type: Object, required: true },
  flightSettings: { type: Object, required: true },
  planner: { type: Object, required: true },
  savedRoutes: { type: Array, required: true },
  areaSelection: { type: Object, required: true },
  areaPresets: { type: Object, required: true },
  downscaleViewport: Array,
  activeDownscale: Object,
  loading: Boolean,
  planningWeatherReady: Boolean,
  replayActive: Boolean,
  nativeLevel: { type: String, default: '' },
  picking: { type: String, default: '' },
  drawingActive: Boolean,
  drawingSaving: Boolean,
  savedCurrent: Boolean,
  savingRoute: Boolean,
  saveError: String,
  planningStatus: Object,
  recommendationBaseline: Object,
  recommendationRange: {type:Object,required:true},
  planningEntry: {type:String,default:'specified'},
  detourSegment: { type: Number, default: 0 },
  maxDetourPercent: { type: Number, default: 50 },
  recommending: Boolean,
  previewingRecommendation: Boolean,
})

const vFocus = {
  mounted: (el) => {
    // el might be the input itself or a wrapper
    if (el.tagName === 'INPUT') {
      el.focus()
    } else {
      const input = el.querySelector('input')
      if (input) input.focus()
    }
  }
}

const emit = defineEmits(['reload', 'clear-route', 'pick-start', 'pick-end', 'plan-route', 'cancel-plan', 'save-route', 'load-routes', 'delete-route', 'focus-area', 'import-route-file', 'draw-custom-route', 'recommend-range', 'export-route', 'notice', 'recommend-detour', 'detour-segment', 'detour-limit', 'cancel-recommendation', 'view-downscale', 'exit-downscale', 'pick-downscale-center'])
const settingsOpen = defineModel('settingsOpen', { type: Boolean, default: false })
const downscaleOpen = ref(false)
const downscaleStatus = ref('')
const downscaleLabels = { restoring: '恢复中', queued: '排队中', running: '计算中', failed: '未完成', completed: '已完成' }
// Editable planning templates, not ratings inferred from the aircraft's size.
const aircraftPresets = [
  { label: '小型', wind: 5.4, shear: 3.0 },
  { label: '中型', wind: 7.9, shear: 5.4 },
  { label: '大型', wind: 10.0, shear: 6.0 },
]
const currentPreset = computed(() => aircraftPresets.find(preset =>
  props.thresholds.max_route_wind_speed_mps === preset.wind && props.thresholds.maxHorizontalWindShear === preset.shear))
function applyPreset({ wind, shear }) {
  Object.assign(props.thresholds, { max_route_wind_speed_mps: wind, maxHorizontalWindShear: shear })
}
function setWindLimit({ target }, key) {
  const limit = target.valueAsNumber
  if (!Number.isFinite(limit) || limit <= 0) {
    target.value = props.thresholds[key]
    emit('notice', '风速和水平风切变上限必须是大于 0 的数值。')
    return
  }
  props.thresholds[key] = limit
}
const editingDeparture = ref(false)
function chooseDepartureMode(mode) {
  if (mode === 'now' || mode === 'forecast') props.planner.departureMode = mode
  else if (mode === 'scheduled') editingDeparture.value = true
}
function confirmDeparture(value) {
  props.planner.departureAt = value
  props.planner.departureMode = 'scheduled'
  editingDeparture.value = false
}
const panelContentRef = ref()
const tabScrollPositions = new Map()
watch(() => props.activeTab, async (id, previous) => {
  if (id !== 'weather') downscaleOpen.value = false
  const panel = panelContentRef.value
  const previousTab = panel?.querySelector(`#control-tabpanel-${previous}`)
  if (previousTab?.getClientRects().length) {
    tabScrollPositions.set(previous, Array.from(previousTab.querySelectorAll('.region-body'), body => body.scrollTop))
  }
  await nextTick()
  if (props.activeTab !== id || !panel) return
  const positions = tabScrollPositions.get(id) || []
  panel.querySelectorAll(`#control-tabpanel-${id} > section > .region-body`).forEach((body, index) => {
    body.scrollTop = positions[index] || 0
  })
})
const specifiedPlanning = computed(() => props.planner.planning && props.planningEntry !== 'recommended')
const rangePlanning = computed(() => props.planner.planning && props.planningEntry === 'recommended')
const waypointDraft = computed(() => {
  const inputs = [props.planner.startText, props.planner.endText]
  const points = inputs.map(text => {
    const parts = (text || '').trim().split(',').map(part => part.trim())
    const [longitude, latitude] = parts.map(Number)
    return parts.length === 2 && parts.every(Boolean) && Math.abs(longitude) <= 180 && Math.abs(latitude) <= 90
      ? [longitude, latitude] : null
  })
  const count = points.filter(Boolean).length
  const distance = count === 2 ? routeDistanceKm(points) : null
  const invalid = points.some((point, index) => !point && inputs[index]?.trim())
  return { count, distance, invalid }
})
const waypointNote = computed(() => {
  const { distance, invalid } = waypointDraft.value
  if (invalid) return '请检查坐标，格式为“经度, 纬度”。'
  if (distance === 0) return '起点与终点重合，请重新选点。'
  if (distance !== null) return `起终点直线距离约 ${distance.toFixed(2)} km，实际航程以规划结果为准。`
  return '可在地图上选点，也可直接输入经纬度。'
})
const planningNote = computed(() => {
  if (props.loading) return { title: '正在加载风场', detail: '风场加载完成后可继续。' }
  if (!waypointDraft.value.distance) return { title: '待完善航点', detail: '请在航线任务设置中填写有效且不同的起点和终点。' }
  if (!props.planningWeatherReady) return { title: '待选择风场', detail: '请在风场预测可视化中选择有效时刻和高度。' }
  if (props.planner.departureMode === 'scheduled') {
    const departure = fromBeijingInput(props.planner.departureAt)
    if (!departure || Date.parse(departure) < Math.floor(Date.now() / 60000) * 60000) {
      return { title: '待确认起飞时间', detail: '请选择未来的起飞时刻，或切换为现在起飞。' }
    }
  }
  const speed = Number(props.flightSettings.averageGroundSpeedMps)
  if (props.planner.algorithm !== 'wrf_v3' && (!Number.isFinite(speed) || speed <= 0)) {
    return { title: '待设置飞行参数', detail: '请在参数配置中填写大于 0 的平均对地速度。' }
  }
  const strategy = planningStrategies.find(item => item.value === props.planner.strategy)
  return { title: '规划条件已填写', detail: strategy?.hint ?? '点击规划航线后计算航线与风险。' }
})
const areaTarget = computed(() => {
  for (const kind of ['project', 'province', 'region']) {
    const target = props.areaPresets[kind]?.find(item => item.value === props.areaSelection[kind])
    if (target) return target
  }
  return null
})
const areaTargetCenter = computed(() => {
  const target = areaTarget.value
  const center = target?.center ?? target?.bounds?.[0].map((coordinate, index) => (coordinate + target.bounds[1][index]) / 2)
  if (!center) return ''
  const [latitude, longitude] = center
  return `${longitude.toFixed(2)}°E · ${latitude.toFixed(2)}°N`
})
const handleAreaChange = (kind, value) => {
  emit('focus-area', { kind, value })
}

const handleSourceClear = () => {
  props.selection.source = ''
}

const handleLevelClear = () => {
  props.selection.level = ''
}

const handleValidTimeClear = () => {
  props.selection.validTime = ''
}

const formatRouteDate = (value) => {
  if (!value) return '未记录日期'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '未记录日期'
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit'
  }).format(date)
}

const showJsonDialog = ref(false)
const jsonFiles = ref([])
const historySearch = ref('')
const exportSearch = ref('')
const routeRows = computed(() => props.savedRoutes.map(route => {
  const distance = routeDistanceKm(route.points)
  return { ...route, distanceText: Number.isFinite(distance) ? `约 ${distance.toFixed(1)} km` : '里程未知' }
}))
const filteredRoutes = computed(() => routeRows.value.filter(route => route.name.toLocaleLowerCase().includes(historySearch.value.trim().toLocaleLowerCase())))
const filteredExports = computed(() => jsonFiles.value.filter(row => (row.route_name || '').toLocaleLowerCase().includes(exportSearch.value.trim().toLocaleLowerCase())).map(row => {
  const route = savedRouteFromExport(row, routeRows.value)
  return { ...row, sourceLabel: route ? (route.source || 'wrf').toUpperCase() : '未登记', level: route?.level || '未登记', distanceText: route?.distanceText || '未登记' }
}))
const jsonImportInput = ref()
const editingJsonFile = ref('')
const editingJsonFileName = ref('')
const editingJsonRouteFile = ref('')
const editingJsonRouteName = ref('')

const openJsonDialog = async () => {
  showJsonDialog.value = true
  await refreshJsonDialog()
}

const refreshJsonDialog = async () => {
  try {
    jsonFiles.value = await listExportedRoutes()
  } catch (error) {
    console.error('获取JSON文件列表失败', error)
  }
}

const downloadFile = (url, fileName) => {
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
}

const exportRouteFile = (routeFile, format) => {
  if (format === 'waypoints') {
    if (!routeFile?.waypoint_file_name) return
    downloadFile(getExportedWaypointUrl(routeFile.waypoint_file_name), routeFile.waypoint_file_name)
    return
  }
  if (!routeFile?.file_name) return
  downloadFile(getExportedRouteUrl(routeFile.file_name), routeFile.file_name)
}

const exportSavedRoute = async (route, format) => {
  try {
    await refreshJsonDialog()
    const file = exportForRoute(route, jsonFiles.value, props.savedRoutes)
    if (!file) throw new Error('未找到该航线对应的导出文件')
    if (format === 'waypoints' && !file.waypoint_file_name) throw new Error('该航线暂无航点文件')
    exportRouteFile(file, format)
  } catch (reason) { emit('notice', reason.response?.data?.detail || reason.message) }
}

const triggerJsonImport = () => {
  jsonImportInput.value?.click()
}

const nameFromRouteFile = (fileName) => {
  return fileName.replace(/\.(json|waypoints)$/i, '').replace(/_\d{14}$/, '') || '导入航线'
}

const extractRoutePoints = (payload) => {
  const candidates = Array.isArray(payload)
    ? payload
    : payload?.points || payload?.waypoints || payload?.route || payload?.coordinates || []
  if (!Array.isArray(candidates)) return []
  return candidates.map((point) => {
    if (Array.isArray(point)) {
      const result = [Number(point[0]), Number(point[1])]
      point.slice(2).map(Number).forEach((value) => {
        if (Number.isFinite(value)) result.push(value)
      })
      return result
    }
    if (point && typeof point === 'object') {
      const lon = Number(point.lon ?? point.longitude ?? point.lng)
      const lat = Number(point.lat ?? point.latitude)
      const altitudeAmsl = Number(point.altitude_amsl_m ?? point.altitude_m ?? point.ele)
      const altitudeAgl = Number(point.altitude_agl_m ?? point.agl_m)
      const terrain = Number(point.terrain_height_m ?? point.terrain_alt_m ?? point.hgt_surface_m)
      const result = [lon, lat]
      if (Number.isFinite(altitudeAmsl)) result.push(altitudeAmsl)
      else if (Number.isFinite(altitudeAgl) && Number.isFinite(terrain)) result.push(altitudeAgl + terrain)
      if (Number.isFinite(altitudeAgl)) result.push(altitudeAgl)
      if (Number.isFinite(terrain)) result.push(terrain)
      return result
    }
    return [Number.NaN, Number.NaN]
  }).filter(([lon, lat]) => Number.isFinite(lon) && Number.isFinite(lat))
}

const handleJsonImport = async (event) => {
  const file = event.target.files?.[0]
  if (!file) return
  try {
    const isWaypointFile = /\.waypoints$/i.test(file.name)
    const isJsonFile = /\.json$/i.test(file.name)
    if (!isWaypointFile && !isJsonFile) throw new Error('请选择 .json 或 .waypoints 航线文件')
    const payload = isWaypointFile
      ? await parseWaypointText(await file.text())
      : JSON.parse(await file.text())
    const points = extractRoutePoints(payload)
    if (points.length < 2) throw new Error('航线文件至少需要包含 2 个有效航点')
    const name = payload?.mission_name || payload?.name || payload?.route_name || nameFromRouteFile(file.name)
    const missionItems = Array.isArray(payload?.mission_items) ? payload.mission_items : null
    emit('import-route-file', { name, points, missionItems, raw: payload })
    showJsonDialog.value = false
  } catch (error) {
    console.error('导入航线文件失败', error)
    emit('notice', error.response?.data?.detail || error.message || '导入航线文件失败')
  } finally {
    event.target.value = ''
  }
}

const startRenameJsonRoute = (row) => {
  editingJsonFile.value = row.file_name
  editingJsonFileName.value = row.file_name || ''
}

const confirmRenameJsonFile = async (row) => {
  if (editingJsonFile.value !== row.file_name) return
  const fileName = editingJsonFileName.value.trim()
  editingJsonFile.value = ''
  editingJsonFileName.value = ''
  if (!fileName || fileName === row.file_name) {
    return
  }
  try {
    const updated = await renameExportedRouteFile(row.file_name, fileName)
    jsonFiles.value = jsonFiles.value.map((item) => item.file_name === row.file_name ? updated : item)
  } catch (error) {
    console.error('重命名 JSON 文件失败', error)
    emit('notice', error.response?.data?.detail || error.message || '重命名 JSON 文件失败')
  }
}

const startRenameJsonRouteName = (row) => {
  editingJsonRouteFile.value = row.file_name
  editingJsonRouteName.value = row.route_name || ''
}

const confirmRenameJsonRouteName = async (row) => {
  if (editingJsonRouteFile.value !== row.file_name) return
  const routeName = editingJsonRouteName.value.trim()
  editingJsonRouteFile.value = ''
  editingJsonRouteName.value = ''
  if (!routeName || routeName === row.route_name) {
    return
  }
  try {
    const updated = await renameExportedRouteName(row.file_name, routeName)
    jsonFiles.value = jsonFiles.value.map((item) => item.file_name === row.file_name ? updated : item)
    emit('load-routes')
  } catch (error) {
    console.error('重命名历史航线失败', error)
    emit('notice', error.response?.data?.detail || error.message || '重命名历史航线失败')
  }
}

const removeJsonFile = async (fileName) => {
  try {
    await deleteExportedRoute(fileName)
    // 刷新列表
    jsonFiles.value = await listExportedRoutes()
    emit('load-routes')
  } catch (error) {
    console.error('删除JSON文件失败', error)
  }
}

const playRouteFromDialog = (row) => {
  showJsonDialog.value = false
  const route = savedRouteFromExport(row, props.savedRoutes)
  if (route) {
    emit('plan-route', route)
  } else {
    emit('notice', '无法确定对应航线，请从左侧历史列表选择具体记录')
  }
}

const beginCustomDrawing = () => {
  showJsonDialog.value = false
  emit('draw-custom-route')
}

onMounted(refreshJsonDialog)
defineExpose({ refreshJsonDialog })

</script>

<template>
  <!-- JSON 文件列表弹窗 -->
  <el-dialog v-model="showJsonDialog" title="历史航线列表" width="min(1100px, calc(100vw - 24px))" class="glass-dialog" destroy-on-close>
    <div style="display: flex; justify-content: flex-end; gap: 8px; margin-bottom: 12px;">
      <button class="ghost" :disabled="drawingActive || drawingSaving" style="width: auto; padding: 4px 10px; margin: 0; font-size: 12px; display: flex; align-items: center; gap: 4px;" @click="triggerJsonImport">
        <svg viewBox="0 0 24 24" width="12" height="12" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="17 8 12 3 7 8"></polyline><line x1="12" y1="3" x2="12" y2="15"></line></svg>
        导入航线文件
      </button>
      <input type="file" ref="jsonImportInput" style="display: none;" accept=".json,.waypoints" @change="handleJsonImport" />
    </div>
    <input v-model="exportSearch" class="history-search" type="search" aria-label="搜索历史航线列表" placeholder="搜索航线名称" />
    <el-table :data="filteredExports" class="glass-table" style="width: 100%" height="400">
      <el-table-column label="航线名称" min-width="120">
        <template #default="scope">
          <div v-if="editingJsonRouteFile === scope.row.file_name" style="display: flex; gap: 4px; align-items: center;">
            <input class="glass-input-inline" v-model="editingJsonRouteName" v-focus @blur="confirmRenameJsonRouteName(scope.row)" @keyup.enter="confirmRenameJsonRouteName(scope.row)" />
          </div>
          <div v-else @click="startRenameJsonRouteName(scope.row)" style="cursor: pointer; width: 100%; min-height: 24px; display: flex; align-items: center;">
            {{ scope.row.route_name }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="文件名称" min-width="150">
        <template #default="scope">
          <div v-if="editingJsonFile === scope.row.file_name" style="display: flex; gap: 4px; align-items: center;">
            <input class="glass-input-inline" v-model="editingJsonFileName" v-focus @blur="confirmRenameJsonFile(scope.row)" @keyup.enter="confirmRenameJsonFile(scope.row)" />
          </div>
          <div v-else @click="startRenameJsonRoute(scope.row)" style="cursor: pointer; width: 100%; min-height: 24px; display: flex; flex-direction: column; justify-content: center; align-items: flex-start;">
            <span>{{ scope.row.file_name }}</span>
            <span v-if="scope.row.waypoint_file_name" class="subtle" style="font-size: 12px;">{{ scope.row.waypoint_file_name }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="sourceLabel" label="数据源" width="90" />
      <el-table-column prop="level" label="高度" min-width="115" />
      <el-table-column prop="distanceText" label="里程" width="115" />
      <el-table-column prop="time" label="时间" width="180" />
      <el-table-column label="操作" width="220" fixed="right" align="center">
        <template #default="scope">
          <div style="display: flex; justify-content: center; gap: 8px;">
            <el-popover
              placement="bottom-end"
              trigger="click"
              :width="156"
              popper-class="route-export-popover">
              <template #reference>
                <el-button type="primary" link size="small" class="glass-table-btn">
                  导出
                </el-button>
              </template>
              <div class="route-export-options">
                <button type="button" class="route-export-option" @click="exportRouteFile(scope.row, 'json')">
                  <span class="route-export-option-icon">JSON</span>
                  <span>导出 JSON</span>
                </button>
                <button
                  type="button"
                  class="route-export-option"
                  :disabled="!scope.row.waypoint_file_name"
                  @click="exportRouteFile(scope.row, 'waypoints')">
                  <span class="route-export-option-icon">WPT</span>
                  <span>导出航点文件</span>
                </button>
              </div>
            </el-popover>
            <el-button type="success" link size="small" class="glass-table-btn"
              @click="playRouteFromDialog(scope.row)">
              回放
            </el-button>
            <el-button type="danger" link size="small"
              @click="removeJsonFile(scope.row.file_name)">
              删除
            </el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>
  </el-dialog>
  <CustomDownscaleDialog v-model="downscaleOpen" @pick-center="$emit('pick-downscale-center', $event)"
    @status="downscaleStatus = $event" :viewport="downscaleViewport" @view-downscale="$emit('view-downscale', $event)" />
  <div class="panel-body control-body" :inert="drawingSaving" :aria-busy="drawingSaving">
    <div ref="panelContentRef" class="panel-content">
      <div v-show="activeTab === 'weather'" id="control-tabpanel-weather" class="control-tab-panel" role="tabpanel" aria-labelledby="control-tab-weather" tabindex="0">
      <!-- 1. 数据选择 -->
      <section class="wind-data-section">
        <h2><WorkspaceIcon class="section-title-icon" name="data-source" />数据选择</h2>
        <div class="region-body" role="region" aria-label="数据选择" tabindex="0">
          <div class="grid-2">
            <label>数据源
              <el-select v-model="selection.source" class="glass-select" popper-class="glass-select-popper" filterable
                clearable placeholder="请选择数据源" @clear="handleSourceClear">
                <el-option v-if="activeDownscale" label="自定义 WRF" value="custom" />
                <el-option v-for="item in dataSources" :key="item.value" :label="item.label" :value="item.value" />
              </el-select>
            </label>
            <label>高度层
              <input v-if="nativeLevel" :value="nativeLevel" readonly aria-label="当前 V3 风场高度" />
              <el-select v-else v-model="selection.level" class="glass-select" popper-class="glass-select-popper" filterable
                clearable placeholder="请选择高度层" @clear="handleLevelClear">
                <el-option v-for="level in options.levels" :key="level" :label="level" :value="level" />
              </el-select>
            </label>
          </div>
          <div class="wind-resolution" aria-label="风场数据分辨率">
            <div :class="{ selected: selection.source === 'gfs' }" aria-label="GFS 数据：时间分辨率 1 小时，空间分辨率 0.25 度，约 25 公里">
              <strong>GFS</strong><span>1 小时</span><span>0.25°（约 25 km）</span>
            </div>
            <div :class="{ selected: selection.source === 'wrf' || activeDownscale }" aria-label="WRF 降尺度数据：时间分辨率 10 分钟，空间分辨率 3 公里">
              <strong>WRF 降尺度</strong><span>10 分钟</span><span>3 km</span>
            </div>
          </div>
          <label>风场时刻选择
            <el-select v-model="selection.validTime" class="glass-select" popper-class="glass-select-popper" filterable
              clearable placeholder="请选择风场时刻" :disabled="!options.valid_times.length" @clear="handleValidTimeClear">
              <el-option v-for="item in options.valid_times" :key="`${item.label}-${item.cycle}`" :label="item.label.replace('北京时间', '').trim()"
                :value="item.label" />
            </el-select>
          </label>
          <div v-if="selection.source === 'wrf' && options.lookahead" class="subtle" role="status" style="margin-top: 8px; line-height: 1.6;">
            <template v-if="!options.lookahead.available">
              {{ options.lookahead.target_valid_time_bj }} 的 WRF 产物尚未就绪，每 10 分钟自动查询，当前显示已有数据。
            </template>
            <template v-if="options.remote_sync?.running">正在同步最新 WRF 风场，完成后自动更新。</template>
            <template v-else-if="options.remote_sync?.last_error">同步暂未成功，将自动重试。</template>
          </div>
          <div class="wind-layer-options">
            <div id="wind-layer-label" class="field-label">风场图层</div>
            <div class="segmented-control" role="group" aria-labelledby="wind-layer-label">
              <button type="button" :class="{ active: layers.velocity }"
                @click="layers.velocity = true; layers.heatmap = false">风向粒子流</button>
              <button type="button" :class="{ active: layers.heatmap }"
                @click="layers.heatmap = true; layers.velocity = false">风速热力图</button>
            </div>
            <button v-if="layers.heatmap" type="button" class="layer-toggle" role="switch"
              :aria-checked="layers.mutation" @click="layers.mutation = !layers.mutation">
              <span>水平风切变区域高亮</span><span class="layer-toggle-track" aria-hidden="true"></span>
            </button>
          </div>
          <button class="primary wind-load-button"
            :disabled="loading || !selection.source || !selection.level || !selection.validTime || !options.valid_times.length"
            @click="$emit('reload')">{{ loading ? '加载中...' : '加载风场' }}</button>
        </div>
      </section>

      <!-- 2. 区域选择 -->
      <section class="region-location">

        <h2><WorkspaceIcon class="section-title-icon" name="location" />区域定位</h2>
        <div class="region-body" role="region" aria-label="区域定位" tabindex="0">
          <div class="grid-3">
            <label>区域选择
              <el-select :model-value="areaSelection.region" class="glass-select" popper-class="glass-select-popper"
                filterable clearable placeholder="请选择区域" @update:model-value="handleAreaChange('region', $event)"
                @clear="handleAreaChange('region', '')">
                <el-option v-for="item in areaPresets.region" :key="item.value" :label="item.label" :value="item.value" />
              </el-select>
            </label>
            <label>省份选择
              <el-select :model-value="areaSelection.province" class="glass-select" popper-class="glass-select-popper"
                filterable clearable placeholder="请选择省份" @update:model-value="handleAreaChange('province', $event)"
                @clear="handleAreaChange('province', '')">
                <el-option v-for="item in areaPresets.province" :key="item.value" :label="item.label"
                  :value="item.value" />
              </el-select>
            </label>
            <label>项目选择
              <el-select :model-value="areaSelection.project" class="glass-select" popper-class="glass-select-popper"
                filterable clearable placeholder="请选择项目" @update:model-value="handleAreaChange('project', $event)"
                @clear="handleAreaChange('project', '')">
                <el-option v-for="item in areaPresets.project" :key="item.value" :label="item.label"
                  :value="item.value" />
              </el-select>
            </label>
          </div>
          <div v-if="areaTargetCenter && !activeDownscale" class="region-location-summary" role="status">
            <strong>{{ areaTarget?.label }}</strong>
            <span>{{ areaTargetCenter }}</span>
          </div>
          <div v-if="activeDownscale" class="region-location-summary downscale-active">
            <span role="status">显示自定义 WRF · {{ activeDownscale.hours }} 小时</span>
            <button type="button" class="text-button" @click="$emit('exit-downscale')">返回常规预报</button>
          </div>
          <div id="control-actions-weather"></div>
        </div>
        <div class="region-location-actions">
          <button type="button" class="primary wind-load-button" @click="downscaleOpen ? $emit('pick-downscale-center') : downscaleOpen = true">
            {{ downscaleOpen ? '返回降尺度设置' : '自定义降尺度' }}<span v-if="!downscaleOpen && downscaleStatus && !activeDownscale" aria-live="polite"> · {{ downscaleLabels[downscaleStatus] }}</span>
          </button>
        </div>
      </section>
      </div>
      <div v-show="activeTab === 'specified'" id="control-tabpanel-specified" class="control-tab-panel" role="tabpanel" aria-labelledby="control-tab-specified" tabindex="0">
      <section class="route-planning-section" :inert="drawingActive" :aria-disabled="drawingActive">
        <div class="section-heading"><h2><WorkspaceIcon class="section-title-icon" name="planning" />航线任务设置</h2><button class="text-button danger-text" @click="$emit('clear-route')">清除航线</button></div>
        <div class="region-body" role="region" aria-label="航线任务设置" tabindex="0">
          <label>航线名称<input v-model="planner.name" type="text" maxlength="120" placeholder="请输入航线名称" /></label>
          <label class="route-endpoint is-start">起点<div class="input-group"><input v-model="planner.startText" type="text" placeholder="经度, 纬度" />
            <button type="button" class="secondary pick-endpoint" :aria-pressed="picking === 'start'"
              @click="$emit('pick-start')">{{ picking === 'start' ? '选点中' : '选起点' }}</button></div></label>
          <label class="route-endpoint is-end">终点<div class="input-group"><input v-model="planner.endText" type="text" placeholder="经度, 纬度" />
            <button type="button" class="secondary pick-endpoint" :aria-pressed="picking === 'end'"
              @click="$emit('pick-end')">{{ picking === 'end' ? '选点中' : '选终点' }}</button></div></label>
          <div class="region-note">
            <WorkspaceIcon name="route-distance" />
            <div class="region-note-copy">
              <strong>航点准备 · {{ waypointDraft.count }}/2</strong>
              <span>{{ waypointNote }}</span>
            </div>
          </div>
        </div>
      </section>
      <section class="route-departure-section" :inert="drawingActive" :aria-disabled="drawingActive">
        <h2><WorkspaceIcon class="section-title-icon" name="flight" />起飞与规划</h2>
        <div class="region-body" role="region" aria-label="起飞与规划" tabindex="0">
          <label>起飞时间（北京时间）<el-select :model-value="planner.departureMode" class="glass-select" popper-class="glass-select-popper"
            aria-label="规划起飞方式" @update:model-value="chooseDepartureMode">
            <el-option value="forecast" :label="selection.validTime ? selection.validTime.slice(5, 16) : '请选择起飞时间'" />
            <el-option label="现在起飞" value="now" />
            <el-option label="选择未来起飞时间" value="scheduled" />
          </el-select></label>
          <button v-if="planner.departureMode === 'scheduled'" type="button" class="secondary" aria-label="修改规划起飞时间（北京时间）" @click="editingDeparture = true">{{ planner.departureAt.replace('T',' ') || '选择起飞时间' }}</button>
          <DepartureRangeDialog v-if="editingDeparture" single :options="options" :selection="selection"
            :previous="{ departureStartAt:planner.departureAt }" @cancel="editingDeparture = false" @confirm="confirmDeparture" />
          <label>规划策略<el-select v-model="planner.strategy" class="glass-select" popper-class="glass-select-popper">
            <el-option v-for="item in planningStrategies" :key="item.value" :label="item.label" :value="item.value" />
          </el-select></label>
          <div v-if="!specifiedPlanning" class="region-note">
            <WorkspaceIcon name="flight-time" />
            <div class="region-note-copy">
              <strong>{{ planningNote.title }}</strong>
              <span>{{ planningNote.detail }}</span>
            </div>
          </div>
          <button v-if="!specifiedPlanning" class="primary" :disabled="loading || savingRoute || !planner.startText || !planner.endText" @click="$emit('plan-route', {forceReplan:Boolean(planningStatus?.cache_hit)})">{{ planningStatus?.cache_hit ? '重新优化航线' : '规划航线' }}</button>
          <button v-else class="secondary" :disabled="planningStatus?.stopping" @click="$emit('cancel-plan')">{{ planningStatus?.stopping ? '正在停止规划…' : '停止当前规划' }}</button>
          <div id="control-actions-specified"></div>
        </div>
      </section>
      </div>

      <div v-show="activeTab === 'recommended'" id="control-tabpanel-recommended" class="control-tab-panel" role="tabpanel" aria-labelledby="control-tab-recommended" tabindex="0">
      <section class="route-recommendation-drawing">
        <h2><WorkspaceIcon class="section-title-icon" name="route-distance" />航线设置</h2>
        <div class="region-body region-body--top" role="region" aria-label="航线设置" tabindex="0">
          <button class="primary" :disabled="drawingSaving || drawingActive" @click="$emit('draw-custom-route')">自定义绘制航线</button>
        </div>
      </section>
      <section class="route-recommendation-section">
        <h2><WorkspaceIcon class="section-title-icon" name="recommended" />起飞推荐</h2>
        <div class="region-body region-body--top" role="region" aria-label="起飞推荐" tabindex="0">
          <template v-if="recommendationRange.requiredWaypoints.length && !drawingActive">
            <p>{{ recommendationRange.name }} · {{ recommendationRange.requiredWaypoints.length }} 个必经航点</p>
            <button v-if="!rangePlanning" class="primary" :disabled="savingRoute" @click="$emit('recommend-range')">选择时间段并重新推荐</button>
            <button v-else class="secondary" @click="$emit('cancel-plan')">停止推荐，保留已确认航线</button>
          </template>
          <template v-if="recommendationBaseline && !drawingActive && !rangePlanning">
            <p>{{ recommendationBaseline.name }} · {{ recommendationBaseline.points.length }} 个固定航点</p>
            <label>绕行航段（相邻航点）
              <select :value="detourSegment" aria-label="绕行航段" @change="$emit('detour-segment', Number($event.target.value))">
                <option v-for="(_, index) in recommendationBaseline.points.slice(1)" :key="index" :value="index">航点 {{ index + 1 }} → {{ index + 2 }}</option>
              </select>
            </label>
            <label>允许增加里程上限（%）<input :value="maxDetourPercent" aria-label="允许绕行增加里程百分比" type="number" min="0" step="10" @change="$emit('detour-limit', Number($event.target.value))" /></label>
            <button v-if="!recommending" class="primary" :disabled="!Number.isFinite(maxDetourPercent) || maxDetourPercent < 0" @click="$emit('recommend-detour')">推荐绕行</button>
            <button v-else class="secondary" @click="$emit('cancel-recommendation')">停止推荐，保留已确认方案</button>
          </template>
          <p v-if="!drawingActive && !recommendationRange.requiredWaypoints.length && !recommendationBaseline" class="empty-inline">请先绘制航线。</p>
          <div id="control-actions-recommended"></div>
        </div>
      </section>
      </div>

      <div v-show="activeTab === 'history'" id="control-tabpanel-history" class="control-tab-panel" role="tabpanel" aria-labelledby="control-tab-history" tabindex="0">
      <section class="route-history-search">
        <div class="section-heading"><h2><WorkspaceIcon class="section-title-icon" name="route-search" />航线查询</h2><button class="text-button" @click="openJsonDialog">更多...</button></div>
        <div class="region-body region-body--top" role="region" aria-label="航线查询" tabindex="0">
          <input v-model="historySearch" type="search" class="history-search" aria-label="搜索历史航线" placeholder="搜索航线名称" />
        </div>
      </section>
      <section class="route-history-section">
        <div class="section-heading"><h2><WorkspaceIcon class="section-title-icon" name="history" />历史航线</h2><span class="section-heading-meta">{{ savedRoutes.length }} 条</span></div>
        <div class="region-body region-body--top" role="region" aria-label="历史航线" tabindex="0">
          <div class="route-list">
            <p v-if="!savedRoutes.length" class="empty-inline">暂无保存的航线</p>
            <p v-else-if="!filteredRoutes.length" class="empty-inline">未找到匹配航线</p>
            <article v-for="route in filteredRoutes" :key="route.route_id" class="saved-route" :data-route-id="route.route_id">
              <button class="saved-route-button ghost" @click="$emit('plan-route', route)">
                <span class="saved-route-name" :title="route.name">{{ route.name }}</span>
                <span class="saved-route-meta">{{ (route.source || 'wrf').toUpperCase() }} · {{ route.level }} · {{ route.distanceText }}</span>
                <span class="saved-route-date">{{ formatRouteDate(route.created_at) }}</span>
              </button>
              <div class="saved-route-actions">
                <el-popover trigger="click" :width="172" popper-class="route-export-popover">
                  <template #reference><button class="text-button" title="导出航线">导出</button></template>
                  <div class="route-export-options"><button class="route-export-option" @click="exportSavedRoute(route, 'json')">导出 JSON</button>
                    <button class="route-export-option" @click="exportSavedRoute(route, 'waypoints')">导出航点文件</button></div>
                </el-popover>
                <button class="text-button" title="回放航线" @click="$emit('plan-route', route)">回放</button>
                <button class="text-button danger-text" title="删除航线" @click="$emit('delete-route', route.route_id)">删除</button>
              </div>
            </article>
          </div>
          <div id="control-actions-history"></div>
        </div>
      </section>
      </div>

      <el-dialog v-model="settingsOpen" append-to-body class="glass-dialog settings-dialog"
        title="参数配置" width="min(530px, calc(100vw - 24px))">
      <div class="workspace settings-content">
      <section class="flight-settings-section">
        <h2><WorkspaceIcon class="section-title-icon" name="decision" />通航安全限制</h2>
        <div class="preset-heading"><strong>机型预设</strong><span aria-live="polite">{{ currentPreset ? currentPreset.label + ' · 已应用' : '自定义' }}</span></div>
        <div class="aircraft-presets" role="group" aria-label="机型预设，数值依次为风速和水平风切变上限">
          <button v-for="preset in aircraftPresets" type="button" :key="preset.label" :aria-pressed="currentPreset === preset"
            :aria-label="`${preset.label}，最高风速 ${preset.wind}，最大水平风切变 ${preset.shear} 米每秒`" @click="applyPreset(preset)">
            <strong>{{ preset.label }}</strong>
            <span>{{ preset.wind.toFixed(1) }} / {{ preset.shear.toFixed(1) }}</span>
          </button>
        </div>
        <div class="settings-pair">
          <label>航程最高风速限制 (m/s)<input type="number" min="0" step="any"
            :value="thresholds.max_route_wind_speed_mps" @change="setWindLimit($event, 'max_route_wind_speed_mps')"
            @keydown.enter.prevent="$event.target.blur()" title="起点、沿途及终点的风速达到此值时禁止通航" /></label>
          <label>最大水平风切变 (m/s)<input type="number" min="0" step="any"
            :value="thresholds.maxHorizontalWindShear" @change="setWindLimit($event, 'maxHorizontalWindShear')"
            @keydown.enter.prevent="$event.target.blur()" /></label>
        </div>
        <p class="preset-note">预设仅供规划参考，请按机型手册和任务要求调整。</p>
      </section>

      <section class="advanced-settings">
        <h2><WorkspaceIcon class="section-title-icon" name="settings" />飞行与规划</h2>
        <div>
          <div class="settings-pair">
            <label :inert="drawingActive">飞行器类型<el-select v-model="planner.aircraftModel" class="glass-select" popper-class="glass-select-popper">
              <el-option v-for="item in aircraftModels" :key="item.value" :label="item.label" :value="item.value" />
            </el-select></label>
            <label v-if="nativeLevel || planner.algorithm === 'wrf_v3'">固定空速 (m/s)<input value="10" type="number" disabled /></label>
            <label v-else>平均对地速度 (m/s)<input v-model.number="flightSettings.averageGroundSpeedMps" type="number" min="0" step="any" /></label>
          </div>
          <label :inert="drawingActive">规划算法<el-select v-model="planner.algorithm" class="glass-select" popper-class="glass-select-popper">
            <el-option v-for="item in plannerTypes" :key="item.value" :label="item.label" :value="item.value" />
          </el-select></label>
          <div v-if="planner.algorithm === 'wrf_v3'" class="v3-settings">
            <label>固定海拔高度 MSL（米）<input v-model.number="planner.altitudeMslM" type="number" min="1" max="20000" step="10" /></label>
            <label><input v-model="planner.constrainHeadings" type="checkbox" />约束起终点航向</label>
            <div v-if="planner.constrainHeadings" class="grid-2">
              <label>起点航向（°）<input v-model.number="planner.startHeadingDeg" type="number" min="0" max="360" /></label>
              <label>终点航向（°）<input v-model.number="planner.endHeadingDeg" type="number" min="0" max="360" /></label>
            </div>
          </div>
        </div>
      </section>
      </div>
      </el-dialog>
    </div>
    <!-- The shared planning and save actions belong to the active second region. -->
    <Teleport defer :to="`#control-actions-${activeTab}`">
      <footer v-if="!drawingActive && (activeTab === 'specified' || planner.planning)" class="planning-actions">
        <div v-if="planningStatus?.label" class="planning-progress" role="status">
          <strong>{{ planningStatus.label }}</strong>
          <span v-if="Number.isFinite(planningStatus.elapsed) && (!planningStatus.searchBudget || planningStatus.searchBudget.queued)">
            {{ planningStatus.searchBudget?.queued ? '已排队' : '已用时' }} {{ Math.floor(planningStatus.elapsed) }} 秒
          </span>
        </div>
        <p v-if="Number.isFinite(planningStatus?.queue_wait_seconds)" class="planning-message">排队 {{ planningStatus.queue_wait_seconds.toFixed(1) }}s · 快照准备 {{ (planningStatus.preparation_seconds || 0).toFixed(1) }}s</p>
        <p v-if="planner.planningMessage && !planner.planning && planner.planningMessage !== planningStatus?.label" class="planning-message">{{ planner.planningMessage }}</p>
        <button v-if="planner.planning" class="secondary" @click="$emit('cancel-plan')">{{ planner.points.length ? '停止优化，保留当前航线' : '取消规划' }}</button>
        <div v-if="activeTab === 'specified'" class="grid-2">
          <button class="ghost" :disabled="!planner.points.length || savingRoute || savedCurrent || previewingRecommendation" @click="$emit('save-route')">{{ previewingRecommendation ? '采用后可保存' : savingRoute ? '保存中…' : savedCurrent ? '已保存' : '保存航线' }}</button>
          <el-popover trigger="click" :width="180" popper-class="route-export-popover" :disabled="!savedCurrent || savingRoute || previewingRecommendation">
            <template #reference><span :title="previewingRecommendation ? '采用并保存后可导出' : savedCurrent ? '导出当前已保存版本' : '请先保存当前航线'" class="export-trigger"><button class="ghost" :disabled="!savedCurrent || savingRoute || previewingRecommendation">导出</button></span></template>
            <div class="route-export-options"><button class="route-export-option" @click="$emit('export-route', 'json')">导出 JSON</button>
              <button class="route-export-option" @click="$emit('export-route', 'waypoints')">导出航点文件</button></div>
          </el-popover>
        </div>
        <p v-if="activeTab === 'specified' && saveError" class="save-error" role="alert">{{ saveError }}</p>
      </footer>
      <div v-if="drawingActive" class="drawing-panel-note">正在绘制航线，请使用地图下方工具栏完成绘制。</div>
    </Teleport>
  </div>
</template>

<style scoped>
</style>
