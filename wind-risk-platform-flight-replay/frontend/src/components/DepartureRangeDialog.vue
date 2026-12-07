<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import DepartureTimePicker from './DepartureTimePicker.vue'
import { availableDepartureMinutes, fitDeparture } from '../utils/departurePicker'
import { futureDepartureBounds } from '../utils/departureRange'
import { fromBeijingInput, toBeijingInput } from '../utils/flightReplay'

const props = defineProps({ previous:Object, single:Boolean, options:Object, selection:Object })
const emit = defineEmits(['cancel','confirm'])
const now = ref(Date.now())
let clock
onMounted(() => { clock = setInterval(() => { now.value = Date.now() }, 15000) })
onBeforeUnmount(() => clearInterval(clock))
const available = computed(() => availableDepartureMinutes(props.options,props.selection,now.value))
const days = computed(() => [0,1,2].map(offset => toBeijingInput(new Date(now.value+offset*86400000)).slice(0,10)))
const start = ref(props.previous.departureStartAt || '')
const end = ref(props.previous.departureEndAt || '')
const endOptions = computed(() => available.value.filter(t => t >= start.value))
const error = ref('')
watch(available, values => { start.value = fitDeparture(start.value, values) }, { immediate:true })
watch(endOptions, values => {
  const later = start.value && toBeijingInput(new Date(Date.parse(fromBeijingInput(start.value)) + 3600000))
  end.value = fitDeparture(end.value || later,values)
}, { immediate:true })
watch([start,end], () => { error.value = '' })

function submit() {
  const current = availableDepartureMinutes(props.options,props.selection,Date.now())
  if (!current.includes(start.value) || (!props.single && !current.includes(end.value))) {
    now.value = Date.now()
    error.value = '可选时刻已更新，请重新确认。'
    return
  }
  if (props.single) { emit('confirm', start.value); return }
  const settings = { departureStartAt:start.value, departureEndAt:end.value }
  try { futureDepartureBounds(settings) }
  catch (reason) { error.value = reason.message; return }
  emit('confirm',settings)
}
</script>

<template>
  <el-dialog :model-value="true" :title="single ? '选择起飞时间' : '选择未来起飞时间段'" width="min(420px, 94vw)"
    align-center append-to-body class="glass-dialog departure-range-dialog"
    @update:model-value="visible => { if (!visible) $emit('cancel') }">
    <form @submit.prevent="submit">
      <template v-if="available.length">
        <p class="time-heading">{{ single ? '起飞时间' : '最早起飞' }}<span>北京时间</span></p>
        <DepartureTimePicker v-model="start" :available="available" :days="days" :label="single ? '起飞时间' : '最早起飞'" />
        <template v-if="!single">
          <p class="time-heading">最晚起飞</p>
          <DepartureTimePicker v-model="end" :available="endOptions" :days="days" label="最晚起飞" />
        </template>
      </template>
      <p v-else role="status">当前预报批次没有可选的未来时刻，请切换风场批次。</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <el-button class="time-confirm" native-type="submit" type="primary" :disabled="!available.length">{{ single ? '确认' : '确认并推荐' }}</el-button>
    </form>
  </el-dialog>
</template>

<style scoped>
form { max-height:72dvh; overflow-y:auto; }
.time-heading { display:flex; justify-content:space-between; align-items:center; margin:12px 0 7px; font-weight:650; color:#e1f6ff; }
.time-heading:first-child { margin-top:0; }
.time-heading span { color:#a2bccc; font-size:12px; font-weight:400; }
.time-confirm { width:100%; min-height:40px; margin-top:16px; }
[role="alert"] { color:#ffb5ae; }
</style>
