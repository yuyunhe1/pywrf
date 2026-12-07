<script setup>
import { computed } from 'vue'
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
        <header class="regional-wind-header">
          <h3>{{ area.label }}</h3>
          <p v-if="frame" class="regional-wind-meta">
            <span>{{ source }} · {{ frame.level }}</span>
            <span v-if="validTime"><time :datetime="frame.valid_time">{{ validTime }}</time> 北京时间</span>
          </p>
        </header>
        <p v-if="summary.status !== 'ready'" class="regional-wind-status" role="status">{{ statusText[summary.status] }}</p>
        <template v-else>
          <dl class="core-metrics regional-wind-metrics">
            <div class="core-metric">
              <dt>区域平均风速</dt>
              <dd><strong>{{ summary.meanSpeed.toFixed(2) }}</strong><small>m/s</small></dd>
            </div>
            <div class="core-metric">
              <dt>最高格点风速</dt>
              <dd><strong>{{ summary.maxSpeed.toFixed(2) }}</strong><small>m/s</small></dd>
            </div>
            <div class="core-metric">
              <dt>主要来向</dt>
              <dd>
                <strong>{{ summary.direction.label }}</strong>
                <small v-if="Number.isFinite(summary.direction.degrees)">{{ summary.direction.degrees }}°</small>
              </dd>
            </div>
            <div class="core-metric">
              <dt>达阈值格点占比</dt>
              <dd><strong>{{ formatShare(summary.strongShare) }}</strong></dd>
              <small v-if="Number.isFinite(summary.strongShare)" class="regional-wind-limit">≥ {{ thresholds.danger }} m/s</small>
            </div>
          </dl>
        </template>
      </section>

      <details v-if="summary.status === 'ready'" class="assessment-detail regional-wind-detail">
        <summary>查看风级分布</summary>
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
      </details>
    </div>
  </div>
</template>

<style scoped>
.regional-wind-header { padding-bottom: 10px; border-bottom: 1px solid #38515e; }
.regional-wind-header h3 { margin: 0; padding: 0; border: 0; font-size: 18px; letter-spacing: .2px; color: #edf8f6; }
.regional-wind-meta { display: flex; flex-wrap: wrap; gap: 2px 12px; margin: 5px 0 0; color: var(--text-muted); font-size: 12px; line-height: 1.7; }
.regional-wind-status { margin: 11px 0; color: var(--text-muted); line-height: 1.65; font-size: 14px; }
.regional-wind-metrics { gap: 8px; margin: 12px 0 0; }
.regional-wind-metrics dt { color: #c7dce6; font-size: 12px; line-height: 1.5; }
.regional-wind-metrics dd { margin: 0; }
.regional-wind-metrics small { font-size: 12px; }
.regional-wind-metrics .regional-wind-limit { margin-left: 0; }
.regional-wind-bands { display: grid; gap: 8px; margin: 0; padding: 0 12px; list-style: none; font-size: 12px; }
.regional-wind-bands li { display: grid; grid-template-columns: 52px minmax(0, 1fr) 52px; align-items: center; gap: 8px; }
.regional-wind-bands li > span:last-child { text-align: right; font-variant-numeric: tabular-nums; }
.regional-wind-track { height: 7px; overflow: hidden; border-radius: 4px; background: #0d1821; }
.regional-wind-track i { display: block; height: 100%; border-radius: inherit; }
</style>
