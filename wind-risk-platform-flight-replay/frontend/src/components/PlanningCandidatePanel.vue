<script setup>
import { durationLabel } from '../utils/routeRecords'

defineProps({ candidates: { type: Array, required: true }, selectedId: String })
defineEmits(['select'])

const metrics = [
  { label: '最大风速', key: 'max_wind_speed_mps', unit: 'm/s', basis: 'wind' },
  { label: '最大水平风切变', key: 'max_horizontal_wind_shear_mps', unit: 'm/s' },
  { label: '航线里程', key: 'distance_km', unit: 'km', basis: 'distance' },
  { label: '预计航时', key: 'flight_duration_seconds' },
]
const valueLabel = (candidate, metric) => {
  const value = candidate[metric.key]
  if (!Number.isFinite(value)) return '—'
  return metric.unit ? value.toFixed(metric.unit === 'km' && value >= 1 ? 1 : 2) : durationLabel(value)
}
</script>

<template>
  <div class="planning-candidates" role="region" aria-label="送检的候选航线">
    <header class="candidates-heading">
      <h2>送检候选</h2>
      <span>尚未确认可飞</span>
    </header>
    <button v-for="(candidate, index) in candidates" :key="candidate.id" type="button" class="candidate-card"
      :aria-pressed="selectedId === candidate.id" @click="$emit('select', candidate.id)">
      <span class="candidate-heading">
        <strong>候选 {{ index + 1 }}</strong>
        <span class="candidate-action" aria-hidden="true">{{ selectedId === candidate.id ? '预览中' : '地图预览' }}</span>
      </span>
      <span class="candidate-metrics">
        <span v-for="metric in metrics" :key="metric.key" class="candidate-metric"
          :class="{ 'ranking-metric': metric.basis === candidate.basis }">
          <span>{{ metric.label }}</span>
          <strong>{{ valueLabel(candidate, metric) }}<small v-if="metric.unit && Number.isFinite(candidate[metric.key])">{{ metric.unit }}</small></strong>
        </span>
      </span>
    </button>
  </div>
</template>

<style scoped>
.planning-candidates { display: grid; gap: 10px; }
.candidates-heading, .candidate-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.candidates-heading { margin: 0 0 2px; }
.candidates-heading h2 { margin: 0; font-size: 16px; color: var(--flight-text, #f1f7ff); }
.candidates-heading > span { color: #ffd99a; font-size: 12px; white-space: nowrap; }
.candidate-card {
  display: grid; gap: 9px; width: 100%; min-width: 0; padding: 10px 12px; text-align: left;
  border: 1px solid #65819d59; border-radius: 9px; background: var(--surface-raised, #192a40);
  color: var(--flight-text, #f1f7ff); font: inherit; cursor: pointer; margin: 0;
}
.candidate-card:hover, .candidate-card:focus-visible { border-color: #88cbe7; }
.candidate-card:focus-visible { outline: 2px solid #9ae3ff; outline-offset: 2px; }
.candidate-card[aria-pressed="true"] { border-color: #ffd08a; background: #233447; }
.candidate-heading strong { font-size: 14px; }
.candidate-action { color: #a9d7ee; font-size: 12px; }
.candidate-card[aria-pressed="true"] .candidate-action { color: #ffd08a; }
.candidate-metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 10px; }
.candidate-metric { display: grid; gap: 2px; align-content: start; padding-top: 5px; border-top: 1px solid #849cb232; }
.candidate-metric > span { color: #b8c9dc; font-size: 12px; }
.candidate-metric strong { font-size: 16px; line-height: 1.25; font-variant-numeric: tabular-nums; }
.candidate-metric small { margin-inline-start: 4px; color: #b8c9dc; font-size: 12px; font-weight: 500; white-space: nowrap; }
.ranking-metric strong { color: #9ae3ff; }
</style>
