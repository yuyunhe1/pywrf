<script setup>
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'

const props = defineProps({ label: String, values: Array, selected: String, format: Function })
const emit = defineEmits(['select'])
const list = ref()
const id = useId()
const index = computed(() => props.values.indexOf(props.selected))
function align() {
  const el = list.value, step = el?.firstElementChild?.offsetHeight
  if (step && index.value >= 0 && Math.round(el.scrollTop / step) !== index.value) el.scrollTop = index.value * step
}
function choose(i) {
  const value = props.values[i]
  if (value !== undefined && value !== props.selected) emit('select', value)
}
function onScroll() {
  const el = list.value, step = el?.firstElementChild?.offsetHeight
  if (step && el.clientHeight) choose(Math.round(el.scrollTop / step))
}
function onKey(event) {
  const positions = { ArrowDown: index.value+1, ArrowUp: index.value-1, Home: 0, End: props.values.length-1 }
  if (!(event.key in positions)) return
  event.preventDefault()
  choose(positions[event.key])
}
let observer
onMounted(() => {
  align()
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(align)
    observer.observe(list.value)
  }
})
onBeforeUnmount(() => observer?.disconnect())
watch([() => props.values, index], align, { flush:'post' })
</script>

<template>
  <div class="wheel-column">
    <span class="wheel-heading">{{ label }}</span>
    <div ref="list" class="wheel-list" role="listbox" tabindex="0" :aria-label="label"
      :aria-activedescendant="index >= 0 ? id + '-' + index : undefined" @scroll="onScroll" @keydown="onKey">
      <div v-for="(item,i) in values" :id="id + '-' + i" :key="item" role="option"
        :aria-selected="item === selected" class="wheel-option" @click="choose(i)">{{ format ? format(item) : item }}</div>
    </div>
  </div>
</template>

<style scoped>
.wheel-column { min-width:0; text-align:center; }
.wheel-heading { display:block; height:27px; color:#abd1e2; font-size:13px; }
.wheel-list { box-sizing:border-box; height:120px; padding:40px 0; overflow-y:auto; scrollbar-width:none;
  overscroll-behavior:contain; scroll-snap-type:y mandatory; border-radius:8px; touch-action:pan-y; }
.wheel-list::-webkit-scrollbar { display:none; }
.wheel-list:focus-visible { outline:2px solid #76dbe5; outline-offset:-2px; }
.wheel-option { height:40px; line-height:40px; cursor:pointer; scroll-snap-align:center; color:#9eb7cb;
  font:500 16px/40px ui-monospace, monospace; font-variant-numeric:tabular-nums; white-space:nowrap; }
.wheel-option[aria-selected=true] { color:#f2fdff; font-weight:750; }
</style>
