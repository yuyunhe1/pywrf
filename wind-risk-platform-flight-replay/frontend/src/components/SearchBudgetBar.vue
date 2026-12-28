<script setup>
import { computed, shallowRef, onUnmounted, watch } from 'vue'
import { createBudgetMeter } from '../utils/searchFeedback.js'
import WorkspaceIcon from './WorkspaceIcon.vue'

const props = defineProps({ budget: { type: Object, required: true } })
const measure = createBudgetMeter()
const meter = shallowRef()
const tick = () => { meter.value = measure(props.budget, performance.now()) }
let timer
watch(() => props.budget, budget => {
  tick()
  if (budget.complete || budget.reconnecting) { clearInterval(timer); timer = undefined }
  else timer ??= setInterval(tick, 100)
}, { immediate: true })
onUnmounted(() => clearInterval(timer))
const fraction = computed(() => meter.value.fraction)
const percent = computed(() => Math.floor(fraction.value * 1000) / 10)
const timeLabel = computed(() => {
  const { detail, seconds, deep } = meter.value
  if (detail) return detail
  if (props.budget.complete) return '已完成'
  if (seconds == null) return props.budget.range ? '请稍候' : ''
  return deep || props.budget.comparisonEnds != null ? `剩余 ${seconds} 秒` : `预计还需 ${seconds} 秒`
})
</script>

<template>
  <div class="search-budget" :class="{ 'is-deep-search': meter.deep }" role="progressbar" aria-label="航线规划进度"
    aria-valuemin="0" aria-valuemax="100" :aria-valuenow="percent"
    :aria-valuetext="[meter.label, timeLabel, `${percent}%`].filter(Boolean).join('，')">
    <span class="budget-label"><WorkspaceIcon name="flight-time" />{{ meter.label }}</span>
    <span class="budget-time">{{ timeLabel }}</span>
    <strong class="budget-percent">{{ percent > 0 && percent < 100 ? percent.toFixed(1) : percent }}<span>%</span></strong>
    <div class="budget-track" :class="{ sweeping: !budget.reconnecting && !budget.complete }"
      :style="{ '--used': fraction }">
      <div class="budget-fill"></div>
      <div class="budget-tip"></div>
    </div>
  </div>
</template>

<style scoped>
.search-budget {
  display: grid; align-items: center; gap: 9px 16px; padding: 10px 14px 12px;
  grid-template-columns: minmax(0, 1fr) auto 70px;
  grid-template-areas: 'label time percent' 'track track track';
  border: 1px solid #a2d5d65c; border-radius: 4px 12px 4px 4px;
  color: var(--flight-text); background: linear-gradient(120deg, #193a4ff7, #0b2035fa 73%);
  box-shadow: 0 5px 20px #010b174d, inset 0 1px #dcfff012;
  font-variant-numeric: tabular-nums; white-space: nowrap; line-height: 1.2;
}
.budget-label { grid-area: label; display: flex; align-items: center; gap: 7px; font-size: 14px; font-weight: 650; }
.budget-label .workspace-icon { width: 18px; height: 18px; color: var(--flight-teal); }
.budget-time { grid-area: time; color: #bed5e3; font-size: 13px; }
.budget-percent { grid-area: percent; text-align: right; color: var(--flight-teal); font-size: 21px; }
.budget-percent span { margin-left: 2px; font-size: .7em; }
.budget-track {
  grid-area: track; position: relative; height: 7px; overflow: hidden; border-radius: 8px; background: #051624;
  box-shadow: inset 0 0 0 1px #81ccdf30, 0 1px 0 #b0f8ff10;
}
.budget-track::after {
  content: ''; position: absolute; inset: 0;
  background: repeating-linear-gradient(90deg, transparent 0 calc(10% - 1px), #57768380 calc(10% - 1px) 10%);
}
.budget-fill, .budget-tip {
  position: absolute; inset: 0; transition: transform .1s linear;
}
.budget-fill {
  transform: scaleX(var(--used)); transform-origin: left; overflow: hidden;
  background: linear-gradient(90deg, #398fda, #40cbd8 55%, #8af4d9);
}
.budget-tip {
  transform: translateX(calc((var(--used) - 1) * 100%));
  background: linear-gradient(90deg, transparent calc(100% - 10px), #d7fffa80 calc(100% - 2px), #e3fffb calc(100% - 2px));
}
.sweeping .budget-fill::before {
  content: ''; position: absolute; inset: 0;
  background: linear-gradient(105deg, transparent 28%, #ebffff70 50%, transparent 72%);
  animation: budget-sweep 2.8s ease-in-out infinite;
}
@keyframes budget-sweep { 0% { transform: translateX(-100%); } 75%, 100% { transform: translateX(100%); } }
/* The two panels can resize independently. Adapt to the space left by the
   legend, even when the browser window itself is wide. */
@container search-budget (max-width: 400px) {
  .is-deep-search .budget-label { white-space: normal; overflow-wrap: anywhere; line-height: 1.4; }
  .is-deep-search .budget-label .workspace-icon { display: none; }
}
@container search-budget (max-width: 334px) {
  .search-budget { padding: 9px 10px 10px; gap: 7px 8px; grid-template-columns: minmax(0, 1fr) auto 56px; }
  .budget-label { font-size: 13px; }
  .budget-label .workspace-icon { display: none; }
  .budget-time { font-size: 12px; }
  .budget-percent { font-size: 18px; }
}
@container search-budget (max-width: 245px) {
  .search-budget {
    grid-template-columns: 1fr auto;
    grid-template-areas: 'label percent' 'track track' 'time time';
  }
  .budget-time { text-align: right; }
  .budget-track { height: 6px; }
}
@container search-budget (max-width: 149px) {
  .search-budget {
    padding: 9px 6px; gap: 6px; justify-items: center;
    grid-template-columns: 1fr; grid-template-areas: 'label' 'percent' 'track' 'time';
  }
  .budget-track { width: 100%; }
}
@media (prefers-reduced-motion: reduce) {
  .budget-fill, .budget-tip { transition: none; }
  .sweeping .budget-fill::before { display: none; }
}
</style>
