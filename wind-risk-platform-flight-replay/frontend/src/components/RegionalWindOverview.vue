<script setup>
import { computed, ref } from 'vue'
import WorkspaceIcon from './WorkspaceIcon.vue'
import { toBeijingInput } from '../utils/flightReplay.js'
import { summarizeRegionalWind } from '../utils/regionalWind.js'
import { WIND_BAND_COLORS, WIND_BAND_LABELS } from '../utils/windBands.js'

const props = defineProps({
  wind: Object,
  heatmap: Object,
  area: { type: Object, required: true },
  thresholds: { type: Object, required: true },
  state: { type: String, required: true },
})

const bandExpanded = ref(true)
const summary = computed(() => {
  if (props.state !== 'ready') return { status: props.state }
  if (!props.area.bounds) return { status: 'locating' }
  return summarizeRegionalWind(props.wind, props.heatmap, props.area.bounds, props.thresholds)
})
const frame = computed(() => props.state === 'ready' ? props.wind?.metadata : null)
const validTime = computed(() => toBeijingInput(frame.value?.valid_time).replace('T', ' '))
const source = computed(() => frame.value?.source_type?.toUpperCase() || frame.value?.source)

const statusText = {
  loading: '正在载入风场…',
  select: '请选择有效的风场时刻和高度。',
  reload: '风场选项已变更，点击左侧「加载风场」更新概况。',
  locating: '正在获取地图范围…',
  outside: '当前范围超出已加载风场，请调整地图范围或切换数据源。',
  missing: '当前范围暂无有效的风场数据。',
}
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 })
const formatShare = value => {
  if (!Number.isFinite(value)) return '—'
  if (value > 0 && value < 0.001) return '<0.1%'
  if (value < 1 && value > 0.999) return '>99.9%'
  return percent.format(value)
}
</script>

<template>
  <div class="panel-body">
    <div class="panel-content">
      <section class="regional-wind" aria-label="所选区域风况">
        <h2><WorkspaceIcon class="section-title-icon" name="weather" />区域风况</h2>
        <div class="region-body regional-wind-body" role="region" aria-label="区域风况" tabindex="0">
          <header class="regional-wind-header">
            <div class="regional-wind-heading-copy">
              <h3>{{ area.label }}</h3>
              <p v-if="frame" class="regional-wind-meta">
                <span>{{ source }} · {{ frame.level }}</span>
                <span v-if="validTime"><time :datetime="frame.valid_time">{{ validTime }}</time> 北京时间</span>
              </p>
            </div>
            <svg class="regional-wind-emblem" viewBox="0 0 64 64" fill="none" aria-hidden="true">
              <circle cx="32" cy="32" r="26" /><circle cx="32" cy="32" r="19" stroke-dasharray="2 4" />
              <path d="M32 3v7M32 54v7M3 32h7M54 32h7" />
              <path v-if="summary.status === 'ready' && Number.isFinite(summary.direction.degrees)" class="wind-heading-needle" d="m32 12 7 25-7-6-7 6 7-25Z" :transform="`rotate(${summary.direction.degrees} 32 32)`" />
              <path v-else class="wind-heading-flow" d="M19 26h20a4 4 0 1 0-4-4M17 33h29M20 40h15a4 4 0 1 1-4 4" />
            </svg>
          </header>
          <p v-if="summary.status !== 'ready'" class="regional-wind-status" role="status">{{ statusText[summary.status] }}</p>
          <dl v-else class="core-metrics regional-wind-metrics">
            <div class="core-metric core-metric-with-icon">
              <dt>区域平均风速</dt>
              <dd><strong>{{ summary.meanSpeed.toFixed(2) }}</strong><small>m/s</small></dd>
              <WorkspaceIcon class="metric-icon" name="wind-speed" />
            </div>
            <div class="core-metric core-metric-with-icon">
              <dt>最高格点风速</dt>
              <dd><strong>{{ summary.maxSpeed.toFixed(2) }}</strong><small>m/s</small></dd>
              <WorkspaceIcon class="metric-icon" name="wind-peak" />
            </div>
            <div class="core-metric core-metric-with-icon">
              <dt>主要来向</dt>
              <dd>
                <strong>{{ summary.direction.label }}</strong>
                <small v-if="Number.isFinite(summary.direction.degrees)">{{ summary.direction.degrees }}°</small>
              </dd>
              <WorkspaceIcon class="metric-icon" name="compass" />
            </div>
            <div class="core-metric core-metric-with-icon">
              <dt>达阈值格点占比</dt>
              <dd><strong>{{ formatShare(summary.strongShare) }}</strong></dd>
              <small v-if="Number.isFinite(summary.strongShare)" class="regional-wind-limit">≥ {{ thresholds.max_route_wind_speed_mps ?? thresholds.danger }} m/s</small>
              <WorkspaceIcon class="metric-icon" name="coverage" />
            </div>
          </dl>
          <div v-if="summary.status === 'ready'" class="region-note">
            <WorkspaceIcon name="coverage" />
            <div class="region-note-copy">
              <strong>{{ summary.coverageIncomplete ? '部分覆盖' : '完整覆盖' }}</strong>
              <span v-if="summary.coverageIncomplete">当前区域部分无数据，指标仅根据有效格点计算。</span>
              <span v-else>{{ summary.validCount.toLocaleString('zh-CN') }} 个有效格点参与区域统计。</span>
            </div>
          </div>
        </div>
      </section>

      <section class="regional-wind-detail">
        <div class="section-heading">
          <h2><WorkspaceIcon class="section-title-icon" name="distribution" />风级分布</h2>
          <button type="button" class="region-fold" :aria-expanded="bandExpanded" aria-controls="regional-wind-band-body"
            :aria-label="bandExpanded ? '收起风级分布' : '展开风级分布'" @click="bandExpanded = !bandExpanded">
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4" /></svg>
          </button>
        </div>
        <div v-show="bandExpanded" id="regional-wind-band-body" class="region-body" role="region" aria-label="风级分布" tabindex="0">
          <template v-if="summary.status === 'ready'">
            <ul v-if="summary.bandShares" class="regional-wind-bands">
              <li v-for="(share, index) in summary.bandShares" :key="WIND_BAND_LABELS[index]">
                <span>{{ WIND_BAND_LABELS[index] }}</span>
                <span class="regional-wind-track" aria-hidden="true">
                  <i :style="{ width: `${share * 100}%`, backgroundColor: WIND_BAND_COLORS[index] }"></i>
                </span>
                <span>{{ formatShare(share) }}</span>
              </li>
            </ul>
            <p v-else class="subtle">风级阈值尚未设置为递增数值。</p>
            <p class="subtle">
              有效格点 {{ summary.validCount.toLocaleString('zh-CN') }} / {{ summary.gridCount.toLocaleString('zh-CN') }}。
              平均值和最大值来自同一预报帧的空间统计，主要来向由平均风矢量换算。
            </p>
          </template>
          <p v-else class="empty-inline">风场加载后显示风级分布。</p>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.regional-wind-header { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 2px 0 4px; }
.regional-wind-heading-copy { min-width: 0; }
.regional-wind-header h3 { margin: 0; padding: 0; border: 0; font-size: 19px; font-weight: 750; line-height: 1.45; letter-spacing: .02em; color: #f2fbff; overflow-wrap: anywhere; }
.regional-wind-emblem { width: 58px; height: 58px; flex-shrink: 0; stroke: #7fc6d185; stroke-width: .9; }
.wind-heading-needle { fill: #b2ece5; stroke: #d4fff2; stroke-width: 1; }
.wind-heading-flow { stroke: #a1dfdf; stroke-width: 1.2; stroke-linecap: round; }
.regional-wind-meta { display: flex; flex-direction: column; gap: 3px; margin: 6px 0 0; color: #9fbfce; font-size: 12px; line-height: 1.6; font-variant-numeric: tabular-nums; }
.regional-wind-meta time { color: #d5eaf3; }
.regional-wind-status { margin: 11px 0; color: var(--text-muted); line-height: 1.65; font-size: 14px; }
.regional-wind-metrics {
  flex: 1 0 auto;
  align-content: space-between;
  row-gap: 15px;
  padding-block: 14px;
  margin: 0;
  background: linear-gradient(120deg, #24607180, #20435b80);
}
.regional-wind-metrics dt { color: #bcd8e3; font-size: 12px; line-height: 1.35; font-weight: 500; }
.regional-wind-metrics dd { margin: 0; }
.regional-wind-metrics .metric-icon { top: 21px; bottom: auto; }
.regional-wind-metrics small { font-size: 11px; }
.regional-wind-metrics .regional-wind-limit { margin-left: 0; }
.regional-wind-bands { display: grid; flex: 1 0 auto; align-content: space-between; gap: 10px; margin: 0; padding: 4px 8px; list-style: none; font-size: 13px; color: #bcd4df; }
.regional-wind-bands li { display: grid; grid-template-columns: 52px minmax(0, 1fr) 52px; align-items: center; gap: 8px; min-height: 24px; }
.regional-wind-bands li > span:last-child { text-align: right; font-variant-numeric: tabular-nums; color: #e9fbff; font-weight: 650; }
.regional-wind-track { height: 8px; overflow: hidden; border-radius: 2px; background: #071f31; }
.regional-wind-track i { display: block; height: 100%; border-radius: inherit; }
</style>
