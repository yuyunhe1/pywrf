<script setup>
import { computed } from 'vue'
import { durationLabel } from '../utils/routeRecords'
import { departureWindowDecision, emptyDepartureWindowMessage, formatDepartureTime } from '../utils/departureWindows'

const props = defineProps({ departureWindows: Object })
defineEmits(['window-cancel'])
const currentDepartureDecision = computed(() => departureWindowDecision(props.departureWindows))
const windowLength = item => item.start === item.end ? '指定时刻起飞' : durationLabel((Date.parse(item.end) - Date.parse(item.start)) / 1000)
</script>

<template>
  <section class="departure-windows" aria-live="polite">
    <div class="region-caption">{{ departureWindows.result?.low_wind_certified ? '限定时间段内的低风窗口' : '未来可起飞窗口' }}</div>
    <p class="current-departure" :style="{ color: currentDepartureDecision?.color }">现在起飞：{{ currentDepartureDecision?.level }}
      <span v-if="currentDepartureDecision?.level !== '允许通航'">{{ currentDepartureDecision?.message }}</span></p>
    <button v-if="departureWindows.loading && departureWindows.route?.v3 && !departureWindows.message" class="secondary" @click="$emit('window-cancel')">停止窗口计算</button>
    <template v-if="departureWindows.result && !departureWindows.error">
      <ul v-if="departureWindows.result.departure_windows.length" class="departure-window-list">
        <li v-for="(item, index) in departureWindows.result.departure_windows" :key="`${item.start}-${item.end}`" :class="{ 'nearest-window': index === 0 }">
          <span v-if="index === 0" class="window-badge">最近起飞窗口 · 北京时间</span>
          <strong>{{ formatDepartureTime(item.start) }}<template v-if="item.start !== item.end"> — {{ formatDepartureTime(item.end) }}</template><template v-else> 起飞</template></strong>
          <span class="window-duration">{{ item.start === item.end ? '指定时刻起飞' : `起飞窗口长度 ${windowLength(item)}` }}</span>
          <span>{{ item.arrival_bounds ? '预计到达范围' : '预计到达' }} {{ formatDepartureTime(item.first_arrival) }}<template v-if="item.start !== item.end"> — {{ formatDepartureTime(item.last_arrival) }}</template></span>
        </li>
      </ul>
      <p v-else class="empty-inline">{{ emptyDepartureWindowMessage(departureWindows.result.empty_reason) }}</p>
      <p v-if="departureWindows.result.coverage_incomplete" class="coverage-note">部分时段未确认</p>
      <details v-if="departureWindows.result.unconfirmed_ranges?.length" class="assessment-detail">
        <summary>未确认时段（{{ departureWindows.result.unconfirmed_ranges.length }} 段）</summary>
        <p v-for="(item, index) in departureWindows.result.unconfirmed_ranges.slice(0, 12)" :key="index">{{ formatDepartureTime(item.start) }} — {{ formatDepartureTime(item.end) }}<br>{{ item.reason }}</p>
      </details>
    </template>
    <p v-else class="empty-inline">{{ departureWindows.error || departureWindows.message || (departureWindows.loading ? '正在计算跨小时通航窗口…' : '等待有效数据后重新评估。') }}</p>
  </section>
</template>
