<script setup>
import { computed } from 'vue'
import DepartureWheelColumn from './DepartureWheelColumn.vue'
import { changeDeparturePart } from '../utils/departurePicker'

const props = defineProps({ modelValue:String, available:Array, days:Array, label:String })
const emit = defineEmits(['update:modelValue'])
const date = computed(() => props.modelValue.slice(0,10))
const hour = computed(() => props.modelValue.slice(11,13))
const dates = computed(() => [...new Set(props.available.map(t => t.slice(0,10)))])
const hours = computed(() => [...new Set(props.available.filter(t => t.startsWith(date.value+'T')).map(t => t.slice(11,13)))])
const minutes = computed(() => props.available.filter(t => t.startsWith(date.value+'T'+hour.value+':')).map(t => t.slice(14)))
const dayLabel = d => ['今天','明天','后天'][props.days.indexOf(d)] + ' ' + d.slice(5).replace('-','/')
const change = (part, choice) => emit('update:modelValue', changeDeparturePart(props.modelValue,part,choice,props.available))
</script>

<template>
  <div role="group" :aria-label="label" class="departure-wheel">
    <DepartureWheelColumn label="日期" :values="dates" :selected="date" :format="dayLabel" @select="change('date',$event)" />
    <DepartureWheelColumn label="小时" :values="hours" :selected="hour" @select="change('hour',$event)" />
    <DepartureWheelColumn label="分钟" :values="minutes" :selected="modelValue.slice(14)" @select="change('minute',$event)" />
  </div>
</template>

<style scoped>
.departure-wheel { position:relative; isolation:isolate; display:grid; grid-template-columns:1.7fr 1fr 1fr;
  padding:10px 7px; border-radius:12px; border:1px solid #3c5a70; background:#112638; }
.departure-wheel::before { content:""; position:absolute; z-index:-1; left:7px; right:7px; top:77px; height:40px;
  box-sizing:border-box; pointer-events:none; border-block:1px solid #5aacc1; border-radius:6px;
  background:linear-gradient(90deg,#20465a,#225567 55%,#20465a); }
</style>
