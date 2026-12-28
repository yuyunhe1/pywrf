<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { createDownscaleJob, getDownscaleJob, getDownscaleOptions } from '../api.js'
import { canUpdateDownscaleJob, centeredDownscaleBounds, checkDownscaleBounds, describeDownscaleProgress } from '../utils/customDownscale.js'
import WorkspaceIcon from './WorkspaceIcon.vue'

const open = defineModel({ type: Boolean, default: false })
const props = defineProps({ viewport: Array })
const emit = defineEmits(['view-downscale', 'status', 'pick-center'])
const dialog = ref(null)
const closeButton = ref(null)
const mapCenterButton = ref(null)
const boundsAlert = ref(null)
const boundsNotice = ref('')
const draft = reactive({ west: '', south: '', east: '', north: '' })
const hours = ref(6)
const options = ref(null)
const job = ref(null)
// Persist only the opaque handle in this tab; never store geolocation or drafts.
const sessionKey = 'custom-wrf:last-job'
const jobLifetime = new AbortController()
watch(job, result => {
  emit('status', result?.status || '')
  try {
    if (result?.job_id) sessionStorage.setItem(sessionKey, result.job_id)
    else sessionStorage.removeItem(sessionKey)
  } catch { /* Restricted storage should not block calculating a forecast. */ }
})
const submitting = ref(false)
const locating = ref(false)
const loadingOptions = ref(false)
const error = ref('')
const optionsError = ref('')
const pollError = ref('')
const regionalBounds = computed(() => checkDownscaleBounds(draft))
const active = computed(() => ['restoring', 'queued', 'running'].includes(job.value?.status))
const progress = computed(() => describeDownscaleProgress(job.value, { reconnecting: Boolean(pollError.value) }))
const windowHours = [6, 12, 24]
const directions = [
  { key: 'north', name: '最北纬度', min: -90, max: 90 },
  { key: 'west', name: '最西经度', min: -180, max: 180 },
  { key: 'east', name: '最东经度', min: -180, max: 180 },
  { key: 'south', name: '最南纬度', min: -90, max: 90 },
]
const stages = {
  restoring: '正在恢复任务状态',
  queued: '等待服务器计算',
  preparing: '正在检查并准备 GFS 数据',
  waiting_gpu: '等待 GPU 计算资源',
  geogrid: '正在生成区域地形网格',
  meteorology: '正在处理模式输入',
  integrating: '正在计算高分辨率风场',
  exporting: '正在整理 10 分钟风场',
  completed: '自定义风场已就绪',
  failed: '降尺度未完成',
}
const timeFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const localTime = value => value && Number.isFinite(Date.parse(value))
  ? timeFormatter.format(new Date(value)) : ''
const describeError = (exception, fallback) => {
  const detail = exception.response?.data?.detail
  return (typeof detail === 'string' && detail) || detail?.message || fallback
}

let focusBeforeOpening
let lifetime
let pollTimer
let locationRevision = 0

async function loadOptions() {
  const controller = lifetime
  if (!controller || controller.signal.aborted || loadingOptions.value) return
  loadingOptions.value = true
  optionsError.value = ''
  try {
    const next = await getDownscaleOptions(controller.signal)
    if (!controller.signal.aborted) {
      options.value = next
      if (next.hours?.length && !next.hours.includes(hours.value)) hours.value = next.hours[0]
    }
  } catch (exception) {
    if (!controller.signal.aborted) {
      options.value = null
      optionsError.value = describeError(exception, '暂时无法获取服务器的 GFS 数据范围。')
    }
  } finally {
    if (!controller.signal.aborted) loadingOptions.value = false
  }
}

function schedulePoll(delay = 4000) {
  const controller = jobLifetime
  if (controller.signal.aborted || !active.value) return
  clearTimeout(pollTimer)
  const jobId = job.value.job_id
  pollTimer = setTimeout(async () => {
    const stillCurrent = () => !controller.signal.aborted && active.value && job.value?.job_id === jobId
    if (!stillCurrent()) return
    try {
      const next = await getDownscaleJob(jobId, controller.signal)
      if (!stillCurrent()) return
      if (canUpdateDownscaleJob(job.value, next)) {
        pollError.value = ''
        job.value = next
        if (next.bounds) Object.assign(draft, next.bounds)
        if (windowHours.includes(next.hours)) hours.value = next.hours
      }
    } catch (exception) {
      if (!stillCurrent()) return
      if ([404, 410].includes(exception.response?.status)) {
        pollError.value = ''
        job.value = { ...job.value, status: 'failed', stage: 'failed', detail: '该任务已失效，请重新提交。' }
      } else {
        pollError.value = '暂时无法读取进度，正在重新连接。'
      }
    }
    schedulePoll(pollError.value || !open.value ? 15000 : 4000)
  }, delay)
}

function stopWatching() {
  lifetime?.abort()
  lifetime = undefined
  loadingOptions.value = false
  invalidateLocation()
}

watch(open, visible => {
  if (visible) {
    focusBeforeOpening = document.activeElement
    dialog.value.showModal()
    closeButton.value.focus({ preventScroll: true })
    lifetime = new AbortController()
    if (!job.value) {
      prefillFromMap()
      loadOptions()
    }
  } else {
    stopWatching()
    boundsAlert.value?.close()
    dialog.value?.close()
    if (focusBeforeOpening?.getClientRects().length) focusBeforeOpening.focus({ preventScroll: true })
  }
}, { flush: 'post' })
onMounted(() => {
  let id
  try { id = sessionStorage.getItem(sessionKey) } catch { return }
  if (!/^[a-f0-9]{32}$/.test(id)) return
  job.value = { job_id: id, status: 'restoring', stage: 'restoring' }
  schedulePoll(0)
})
onBeforeUnmount(() => {
  stopWatching()
  jobLifetime.abort()
  clearTimeout(pollTimer)
})

function prefillFromMap() {
  if (Object.values(draft).some(value => value !== '')) return
  const bounds = props.viewport
  if (!Array.isArray(bounds) || bounds.length !== 4) return
  const [west, south, east, north] = bounds
  const centered = centeredDownscaleBounds((west + east) / 2, (south + north) / 2)
  if (centered) Object.assign(draft, centered)
}

function invalidateLocation() {
  locationRevision++
  locating.value = false
}

function editBoundary() {
  invalidateLocation()
  error.value = ''
}

function setCenter(lon, lat) {
  const centered = centeredDownscaleBounds(lon, lat)
  if (centered) {
    Object.assign(draft, centered)
    error.value = ''
  } else error.value = '该位置无法生成有效范围，请重新选点或手动填写坐标。'
}

function fromMap() {
  invalidateLocation()
  // Release the native modal's inert backdrop without ending the form session.
  dialog.value.close()
  emit('pick-center', point => {
    if (!open.value || !dialog.value) return
    if (point) setCenter(point.lon, point.lat)
    dialog.value.showModal()
    mapCenterButton.value?.focus({ preventScroll: true })
  })
}

function fromDeviceLocation() {
  if (!navigator.geolocation || !window.isSecureContext) {
    error.value = '此页面无法使用浏览器定位，请手动填写坐标。'
    return
  }
  error.value = ''
  const revision = ++locationRevision
  locating.value = true
  navigator.geolocation.getCurrentPosition(({ coords }) => {
    if (locationRevision !== revision) return
    locating.value = false
    setCenter(coords.longitude, coords.latitude)
  }, (exception) => {
    if (locationRevision !== revision) return
    locating.value = false
    error.value = exception.code === 1
      ? '定位权限未开启，请允许浏览器获取位置或手动填写坐标。'
      : '暂时无法获取当前位置，请重试或手动填写坐标。'
  }, { timeout: 12000, maximumAge: 0 })
}

function showBoundsAlert(message) {
  boundsNotice.value = message
  if (dialog.value?.open) boundsAlert.value?.showModal()
  else error.value = message
}

async function submit() {
  if (submitting.value || active.value || locating.value || !options.value?.hours?.includes(hours.value)) return
  if (regionalBounds.value.error) {
    if (regionalBounds.value.width > 300 || regionalBounds.value.height > 300) showBoundsAlert(regionalBounds.value.error)
    else error.value = regionalBounds.value.error
    return
  }
  const [west, south, east, north] = regionalBounds.value.bbox
  const available = options.value?.bounds
  if (available && (west < available.west || south < available.south
    || east > available.east || north > available.north)) {
    showBoundsAlert(`已下载的 GFS 数据覆盖有限，请将经度调整到 ${available.west}°E – ${available.east}°E，纬度调整到 ${available.south}°N – ${available.north}°N。`)
    return
  }
  submitting.value = true
  error.value = ''
  try {
    job.value = await createDownscaleJob({ west, south, east, north, hours: hours.value }, jobLifetime.signal)
    schedulePoll(0)
  } catch (exception) {
    const detail = describeError(exception, '提交失败，请稍后重试。')
    if (detail.includes('覆盖范围')) showBoundsAlert(detail)
    else error.value = detail
  } finally {
    submitting.value = false
  }
}

function configureAgain() {
  job.value = null
  pollError.value = ''
  options.value = null
  loadOptions()
}

function viewWind() {
  emit('view-downscale', job.value)
  open.value = false
}
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="downscale-dialog" aria-labelledby="downscale-title"
      @cancel.prevent="open = false">
      <header class="downscale-header">
        <span class="downscale-icon"><WorkspaceIcon name="coverage" /></span>
        <h2 id="downscale-title">自定义降尺度</h2>
        <button ref="closeButton" type="button" class="downscale-close"
          aria-label="关闭自定义降尺度" @click="open = false">×</button>
      </header>

      <form v-if="!job" class="downscale-form" novalidate @submit.prevent="submit">
        <fieldset :disabled="submitting" class="bounds-fieldset">
          <legend>地理范围</legend>
          <div class="bounds-grid">
            <label v-for="direction in directions" :key="direction.key" :class="`bounds-${direction.key}`">
              <span>{{ direction.name }}</span>
              <span class="coordinate-entry">
                <input v-model="draft[direction.key]" type="number" inputmode="decimal" step="any"
                  :min="direction.min" :max="direction.max" placeholder="—" @input="editBoundary" />
                <span aria-hidden="true">°</span>
              </span>
            </label>
            <div class="bounds-compass" aria-hidden="true"><WorkspaceIcon name="compass" /></div>
          </div>
          <div class="bounds-footer">
            <span class="bounds-size">
              <strong v-if="regionalBounds.width != null">
                {{ regionalBounds.width.toFixed(1) }} × {{ regionalBounds.height.toFixed(1) }} 公里
              </strong>
              <span>上限 300 × 300 公里</span>
            </span>
            <div class="center-actions">
              <button type="button" class="downscale-secondary" :disabled="locating" @click="fromDeviceLocation">
                <WorkspaceIcon name="location" />
                {{ locating ? '正在定位…' : '以当前位置为中心降尺度' }}
              </button>
              <button ref="mapCenterButton" type="button" class="downscale-secondary" @click="fromMap">
                <WorkspaceIcon name="crosshair" />
                在地图中选择降尺度中心
              </button>
            </div>
          </div>
          <p v-if="options?.bounds" class="downscale-meta">
            GFS 覆盖：{{ options.bounds.west }}°E – {{ options.bounds.east }}°E　{{ options.bounds.south }}°N – {{ options.bounds.north }}°N
          </p>
          <div v-if="optionsError" class="downscale-meta data-retry" role="status">
            <span>{{ optionsError }}</span>
            <button type="button" class="downscale-secondary" @click="loadOptions">重试</button>
          </div>
        </fieldset>

        <fieldset :disabled="submitting" class="downscale-duration">
          <legend>预报时长</legend>
          <div class="hours-options">
            <label v-for="duration in windowHours" :key="duration">
              <input v-model="hours" type="radio" name="downscale-duration" :value="duration"
                :disabled="Boolean(options?.hours && !options.hours.includes(duration))" />
              <span>未来 {{ duration }} 小时</span>
            </label>
          </div>
        </fieldset>

        <p v-if="error" class="downscale-feedback downscale-error" role="alert">{{ error }}</p>
        <button class="downscale-submit" type="submit" :disabled="submitting || locating || !options?.hours?.includes(hours)">
          {{ submitting ? '正在提交…' : loadingOptions ? '正在检查 GFS 覆盖…' : '对当前区域降尺度' }}
        </button>
      </form>

      <section v-else class="downscale-result" :aria-busy="active">
        <div class="downscale-state" :class="`state-${job.status}`" aria-live="polite">
          <div class="downscale-state-title">
            <span class="state-light" aria-hidden="true"></span>
            <strong>{{ stages[job.stage] || stages[job.status] || '正在处理' }}</strong>
          </div>
          <p v-if="pollError || job.detail" class="downscale-detail">{{ pollError || job.detail }}</p>
          <div v-if="progress" class="downscale-progress">
            <div class="downscale-track" :class="{ 'progress-moving': progress.animated }"
              role="progressbar" :aria-label="progress.label" aria-valuemin="0" aria-valuemax="100"
              :aria-valuenow="progress.percent ?? undefined">
              <span v-if="progress.percent != null || progress.animated"
                :style="{ '--progress-width': progress.percent != null ? progress.percent + '%' : '28%' }"></span>
            </div>
            <div class="downscale-progress-info">
              <span v-if="progress.eta != null">预计完成 <time :datetime="new Date(progress.eta).toISOString()">{{ timeFormatter.format(progress.eta) }}</time>（北京时间）</span>
              <span v-else-if="job.status === 'completed'">已完成</span>
              <span v-else-if="progress.duration">{{ job.stage === 'waiting_gpu' ? '剩余计算约' : '预计计算耗时' }} {{ progress.duration }}</span>
              <span v-else>{{ pollError ? '等待状态恢复' : progress.label === '等待计算' ? '开始计算后估时' : '预计完成时间待更新' }}</span>
              <strong v-if="progress.percent != null">{{ progress.percent }}%</strong>
            </div>
          </div>
        </div>
        <dl class="downscale-result-meta" v-if="job.bounds">
          <dt>经度范围</dt><dd>{{ job.bounds.west }}°E – {{ job.bounds.east }}°E</dd>
          <dt>纬度范围</dt><dd>{{ job.bounds.south }}°N – {{ job.bounds.north }}°N</dd>
          <template v-if="job.start_time && job.end_time">
            <dt>预报范围</dt><dd>{{ localTime(job.start_time) }} 至 {{ localTime(job.end_time) }}</dd>
          </template>
          <dt>预报时长</dt><dd>{{ job.hours }} 小时</dd>
          <template v-if="job.cycle">
            <dt>GFS 起报</dt><dd>{{ localTime(job.cycle) }}（北京时间）</dd>
          </template>
        </dl>
        <button v-if="active" type="button" class="downscale-secondary" @click="open = false">后台继续计算</button>
        <div v-else class="downscale-result-actions">
          <button type="button" class="downscale-secondary" @click="configureAgain">重新配置</button>
          <button v-if="job.status === 'completed'" type="button" class="downscale-submit" @click="viewWind">查看风场</button>
        </div>
      </section>
    </dialog>
    <dialog ref="boundsAlert" class="downscale-dialog bounds-alert" role="alertdialog" aria-labelledby="bounds-alert-title" aria-describedby="bounds-alert-detail">
      <h2 id="bounds-alert-title">所选范围超过限制</h2>
      <p id="bounds-alert-detail">{{ boundsNotice }}</p>
      <button type="button" class="downscale-submit" autofocus @click="boundsAlert.close()">调整范围</button>
    </dialog>
  </Teleport>
</template>

<style scoped>
.downscale-dialog {
  width: min(520px, calc(100% - 24px));
  max-height: calc(100dvh - 24px);
  box-sizing: border-box;
  padding: clamp(14px, 4vw, 24px);
  overflow: auto;
  scrollbar-width: thin;
  scrollbar-color: #527d91 transparent;
  border: 1px solid #4a6d83;
  border-radius: 14px;
  background: #112537;
  color: #edf7ff;
  box-shadow: 0 24px 76px #050c17c9;
}
.downscale-dialog::backdrop { background: #050e1ac7; }
.bounds-alert { max-width: min(385px, calc(100vw - 32px)); }
.bounds-alert::backdrop { background: #0109149c; }
.bounds-alert h2 { margin: 0; padding: 0; border: 0; color: #ffe1ad; font-size: 17px; text-shadow: none; }
.bounds-alert h2::before { content: none; }
.bounds-alert p { margin: 12px 0 18px; font-size: 14px; color: #deedf7; line-height: 1.8; }
.downscale-header { display: flex; gap: 12px; align-items: center; padding-bottom: 14px; border-bottom: 1px solid #7299b33a; }
.downscale-header h2 { margin: 0; padding: 0; border: 0; color: inherit; text-shadow: none; font-size: 21px; line-height: 1.4; }
.downscale-header h2::before { content: none; }
.downscale-icon { display: grid; flex: none; place-items: center; width: 36px; height: 36px; color: #a1eee6; background: #27bdbe23; border: 1px solid #74d4d450; border-radius: 8px; }
.downscale-icon svg { width: 20px; height: 20px; }
.downscale-close { width: 36px; min-height: 36px; margin-left: auto; padding: 0; color: #d3e6f2; background: #213b4d; font-size: 23px; line-height: 1; }
.downscale-form, .downscale-result { display: grid; gap: 16px; padding-top: 14px; }
.downscale-dialog fieldset { min-width: 0; margin: 0; padding: 0; border: 0; }
.downscale-dialog legend { padding: 0; margin-bottom: 9px; color: #deedf7; font-size: 14px; font-weight: 700; }
.bounds-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(44px, 15vw, 92px) minmax(0, 1fr);
  grid-template-areas: '. north .' 'west compass east' '. south .';
  align-items: center;
  gap: 3px 8px;
  padding: 11px;
  border: 1px solid #42728a65;
  border-radius: 10px;
  background-color: #0b1c2b;
  background-image: linear-gradient(#6891ac10 1px, transparent 1px), linear-gradient(90deg, #6891ac10 1px, transparent 1px);
  background-size: 24px 24px;
  background-position: center;
}
.bounds-grid label { display: grid; min-width: 0; text-align: center; gap: 4px; margin: 0; font-size: 12px; color: #c1d9e9; }
.bounds-north { grid-area: north; }
.bounds-west { grid-area: west; }
.bounds-east { grid-area: east; }
.bounds-south { grid-area: south; }
.bounds-north, .bounds-south { width: max(100%, 108px); justify-self: center; }
.bounds-compass { grid-area: compass; place-self: center; color: #a8e8e5; }
.bounds-compass svg { display: block; width: clamp(28px, 9vw, 44px); height: clamp(28px, 9vw, 44px); }
.coordinate-entry { position: relative; display: block; min-width: 0; color: #a2bccd; }
.coordinate-entry > span { position: absolute; right: 8px; top: 50%; transform: translateY(-50%); pointer-events: none; }
.coordinate-entry input { box-sizing: border-box; display: block; width: 100%; min-height: 38px; margin: 0; padding: 7px 15px 7px 4px; text-align: center; border: 1px solid #52788e; border-radius: 6px; color: #eef8ff; background: #142b3c; font-size: 14px; font-variant-numeric: tabular-nums; appearance: textfield; }
.coordinate-entry input::-webkit-inner-spin-button, .coordinate-entry input::-webkit-outer-spin-button { appearance: none; }
.bounds-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-top: 9px; }
.bounds-size, .downscale-meta { color: #b3cddf; font-size: 12px; line-height: 1.5; font-variant-numeric: tabular-nums; }
.bounds-size { display: grid; }
.bounds-size strong { color: #e4f6ff; font-size: 13px; }
.center-actions { display: grid; gap: 7px; margin-inline-start: auto; }
.downscale-dialog .center-actions button { width: 100%; justify-content: flex-start; }
.center-actions svg { color: #a1eee6; }
.downscale-dialog .downscale-secondary { width: auto; display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 36px; padding: 6px 10px; border: 1px solid #557e95; border-radius: 7px; color: #e1f3ff; background: #203b50; font-size: 13px; }
.downscale-secondary svg { width: 15px; height: 15px; flex: none; }
.downscale-meta { margin: 8px 0 0; }
.data-retry { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.hours-options { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.hours-options label { position: relative; display: block; min-width: 0; margin: 0; }
.hours-options input { position: absolute; width: 1px; height: 1px; opacity: 0; }
.hours-options span { display: grid; place-items: center; min-height: 39px; padding: 4px 2px; border: 1px solid #55788a; border-radius: 7px; color: #d7eaf4; background: #182f41; font-size: 13px; text-align: center; cursor: pointer; }
.hours-options input:checked + span { color: #cbfffa; border-color: #7ed9d2; background: #174746; }
.hours-options input:disabled + span { opacity: .45; cursor: not-allowed; }
.downscale-dialog :is(button, .coordinate-entry input):focus-visible, .hours-options input:focus-visible + span { outline: 2px solid #acebe6; outline-offset: 2px; }
.coordinate-entry input:focus-visible { box-shadow: none; }
.downscale-feedback { margin: 0; padding: 9px 11px; border-radius: 6px; font-size: 13px; line-height: 1.5; }
.downscale-error { border: 1px solid #ba705c; color: #ffd4c9; background: #47303a; }
.downscale-dialog .downscale-submit { min-height: 45px; padding: 9px 12px; border: 1px solid #86e0dc; border-radius: 8px; color: #062f3b; background: linear-gradient(108deg, #a1e8dc, #72cddd); font-size: 14px; font-weight: 700; }
.downscale-dialog .downscale-submit:hover:not(:disabled) { background: #a8efeb; }
.downscale-state { padding: 12px; border: 1px solid #57879a; border-radius: 8px; background: #0c1d2d; }
.downscale-state-title { display: flex; align-items: center; gap: 9px; }
.downscale-progress { display: grid; gap: 8px; margin-top: 13px; }
.downscale-track { height: 7px; overflow: hidden; border-radius: 999px; background: #081522; box-shadow: inset 0 0 0 1px #41617d; }
.downscale-track > span { display: block; width: var(--progress-width); height: 100%; border-radius: inherit; background: linear-gradient(90deg, #4894c5, #81e0d6); }
.downscale-progress-info { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; color: #b7d4e3; font-size: 12px; font-variant-numeric: tabular-nums; }
.downscale-progress-info time { color: #e3f8ff; font-weight: 650; margin-inline-start: 3px; }
.downscale-progress-info strong { color: #a1eee6; }
.state-light { width: 8px; height: 8px; flex: none; border-radius: 50%; background: #81dce3; }
.state-completed .state-light { background: #91daaa; }
.state-failed .state-light { background: #f2a48b; }
.downscale-state strong { font-size: 15px; }
.downscale-detail { margin: 4px 0 0; font-size: 13px; color: #b4cfe1; overflow-wrap: anywhere; }
.downscale-result-meta { display: grid; grid-template-columns: auto 1fr; gap: 8px 12px; margin: 0; font-size: 13px; }
.downscale-result-meta dt { color: #b8d1e2; }
.downscale-result-meta dd { margin: 0; }
.downscale-result-actions { display: flex; gap: 9px; justify-content: flex-end; }
.downscale-result-actions .downscale-submit { width: auto; min-width: 115px; }
.downscale-result { background: none; border: 0; box-shadow: none; margin: 0; padding-inline: 0; padding-bottom: 0; }
.downscale-result-meta dd { font-variant-numeric: tabular-nums; }
.downscale-dialog::-webkit-scrollbar { display: block; width: 5px; }
.downscale-dialog::-webkit-scrollbar-thumb { background: #527d91; border-radius: 3px; }
@media (max-width: 400px) {
  .bounds-grid { gap: 4px; padding: 7px; grid-template-columns: minmax(0,1fr) 40px minmax(0,1fr); }
  .coordinate-entry input { font-size: 13px; }
  .bounds-footer { align-items: center; }
  .bounds-footer .downscale-secondary { font-size: 12px; padding: 4px 7px; }
  .downscale-result-meta { grid-template-columns: 1fr; gap: 3px; }
  .downscale-result-meta dd { margin-bottom: 6px; }
}
@media (prefers-reduced-motion: no-preference) {
  .downscale-track > span { transition: width 400ms ease-out; }
  .progress-moving > span { animation: downscale-travel 1.8s ease-in-out infinite; }
  @keyframes downscale-travel { from { transform: translateX(-100%); } to { transform: translateX(460%); } }
  .state-running .state-light, .state-queued .state-light { animation: downscale-pulse 1.6s ease-out infinite; }
  @keyframes downscale-pulse { from { box-shadow: 0 0 0 0 #81dce388; } to { box-shadow: 0 0 0 7px #81dce300; } }
}
@media (prefers-reduced-motion: reduce) {
  .downscale-dialog button { transition: none; }
}
</style>
