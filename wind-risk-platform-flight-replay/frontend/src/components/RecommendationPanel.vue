<script setup>
import { formatDepartureTime } from '../utils/departureWindows'
import { RECOMMENDATION_COLORS } from '../utils/recommendations'
const props=defineProps({ workflow: Object, previewId: String, adopting: Boolean, busy: Boolean, selectedId:String, pendingId:String })
const emit=defineEmits(['preview', 'adopt', 'close-preview', 'cancel','select'])
const cardTitle = (card, index) => {
  const label = `方案 ${index + 1}`
  if (props.workflow.mode === 'departure_range') {
    const time = formatDepartureTime(card.recommended_departure_at || card.first_departure_at)
    return `${label}${index === 0 ? ' · 最推荐' : ''} · ${time} 起飞`
  }
  return `${label}${index === 0 ? ' · 当前最早已确认' : ''} · ${formatDepartureTime(card.first_departure_at)}`
}
const activateCard=(card,event)=>{
  if(props.workflow?.mode!=='departure_range') return
  if(event.type==='keydown') {
    if(event.target!==event.currentTarget || !['Enter',' '].includes(event.key)) return
    event.preventDefault()
  }
  emit('select',card)
}
const minutes = value => Number.isFinite(value) ? `${value.toFixed(1)} 分钟` : '—'
const earliestContinuous = card => card.windows.departure_windows.some(row => Date.parse(row.start) <= Date.parse(card.first_departure_at)
  && Date.parse(card.first_departure_at) <= Date.parse(row.end) && Date.parse(row.end) > Date.parse(row.start))
</script>
<template>
  <section v-if="workflow && (workflow.mode !== 'specified_time' || workflow.recommendations?.length)" class="recommendation-results" aria-live="polite">
    <div class="region-caption-row"><strong class="region-caption">{{ workflow.mode === 'departure_range' ? '推荐起飞时间' : workflow.mode === 'fixed_route' ? '局部绕行推荐' : '起飞方案' }}</strong>
      <button v-if="busy" class="text-button" @click="$emit('cancel')">停止</button></div>
    <template v-if="workflow.mode === 'departure_range'">
      <p>{{ formatDepartureTime(workflow.departure_start_at) }} — {{ formatDepartureTime(workflow.departure_end_at) }}</p>
      <p v-if="Number.isFinite(workflow.min_verified_peak_mps)">最低已确认峰值 {{ workflow.min_verified_peak_mps.toFixed(2) }} m/s · 择短上限 {{ workflow.peak_wind_limit_mps.toFixed(2) }} m/s</p>
    </template>
    <div v-for="(card,index) in workflow.recommendations || []" :key="card.id" class="recommendation-card" :data-recommendation-id="card.id"
      :class="{ 'selectable-card':workflow.mode === 'departure_range', 'selected-card':workflow.mode === 'departure_range' && selectedId === card.id }"
      :role="workflow.mode === 'departure_range' ? 'button' : undefined" :tabindex="workflow.mode === 'departure_range' ? 0 : undefined"
      :aria-pressed="workflow.mode === 'departure_range' ? selectedId === card.id : undefined" :aria-busy="pendingId === card.id || undefined"
      :aria-label="workflow.mode === 'departure_range' ? `切换到${cardTitle(card, index)}` : undefined"
      @click="activateCard(card,$event)" @keydown="activateCard(card,$event)"
      :style="{ '--recommendation-color': RECOMMENDATION_COLORS[index] }">
      <strong>{{ cardTitle(card, index) }}</strong>
      <span v-if="workflow.mode === 'departure_range' && selectedId === card.id" class="selected-badge">当前显示</span>
      <span v-if="pendingId === card.id" class="switching-badge" role="status">切换中…</span>
      <p>{{ card.plan.distance_km.toFixed(2) }} km · {{ card.plan.level }}</p>
      <p v-if="workflow.mode === 'departure_range'">全程峰值 {{ card.max_contact_wind_speed_mps.toFixed(2) }} m/s · {{ busy ? '比较中' : '当前已确认结果' }}</p>
      <p>{{ earliestContinuous(card) ? '推荐起飞时刻位于已确认窗口内' : '推荐起飞时刻已单点验收' }}</p>
      <ul class="recommended-windows" v-if="card.windows.departure_windows.length">
        <li v-for="item in card.windows.departure_windows.slice(0,4)" :key="item.start+item.end">
          {{ formatDepartureTime(item.start) }}{{ item.start === item.end ? ' · 指定时刻起飞' : ' — '+formatDepartureTime(item.end) }}</li>
      </ul>
      <p v-else>仅所列起飞时刻已验证，连续窗口待确认</p>
      <div v-if="card.metrics" class="recommendation-benefits">
        <p v-if="!card.metrics.baseline_has_windows">原路径暂无确认窗口</p>
        <p v-else>最早起飞提前 {{ minutes(card.metrics.earlier_minutes) }}</p>
        <p>新增 {{ minutes(card.metrics.gained_minutes) }} · 减少 {{ minutes(card.metrics.lost_minutes) }} · 净变化 {{ minutes(card.metrics.net_minutes) }}</p>
        <p>增加 {{ card.metrics.extra_distance_km.toFixed(2) }} km · 航时增加 {{ minutes(card.metrics.extra_flight_seconds/60) }}</p>
      </div>
      <div v-if="workflow.mode !== 'departure_range'" class="grid-2"><button class="ghost" :disabled="adopting" @click="$emit('preview',card)">{{ previewId === card.id ? '正在预览' : '预览' }}</button>
        <button class="primary" :disabled="adopting" @click="$emit('adopt',card)">{{ adopting ? '复核中…' : '采用方案' }}</button></div>
    </div>
    <button v-if="previewId" class="secondary" @click="$emit('close-preview')">关闭方案预览</button>
  </section>
</template>
<style scoped>
.recommendation-results { color:var(--flight-text); }
.recommendation-card { border:0; border-bottom:1px solid #74adbf27; padding:10px 0; margin-top:4px; background:transparent; border-radius:0; }
.recommendation-card strong { display:block; color:var(--recommendation-color); font-size:15px; line-height:1.5; }
.recommendation-card p { margin:6px 0; font-size:12px; line-height:1.6; color:#b4cfdc; }
.recommendation-card p:first-of-type { color:#f0fbff; font-size:14px; font-weight:600; }
.selectable-card { cursor:pointer; outline:1px solid transparent; transition:outline-color .15s,background .15s; }
.selectable-card:hover { background:#1c405373; }
.selectable-card:focus-visible { outline:2px solid #65d7f0; outline-offset:2px; }
.selected-card { padding-inline:8px; outline-color:transparent; background:#245365; }
.selected-badge,.switching-badge { display:inline-block; margin:8px 8px 0 0; padding:3px 8px; border-radius:4px; font-size:12px; }
.selected-badge { color:#fff; background:#17617c; }
.switching-badge { color:#fff; background:#34485a; }
.recommended-windows { list-style:none; padding:0; color:#b6f7d0; }
.recommended-windows li { padding:5px 0; font-size:13px; }
.recommendation-benefits { font-size:12px; color:#dce9f3; }
</style>
