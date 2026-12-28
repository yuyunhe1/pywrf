<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { formatDepartureTime } from '../utils/departureWindows'

const props = defineProps({ offer: { type: Object, required: true } })
const emit = defineEmits(['decide'])
const dialog = ref(null)
const decline = ref(null)
let previousFocus

onMounted(() => {
  previousFocus = document.activeElement
  dialog.value.showModal()
  decline.value.focus({ preventScroll: true })
})
onBeforeUnmount(() => {
  dialog.value?.close()
  if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true })
})

const decide = choice => { if (props.offer.choice === null) emit('decide', choice) }
</script>

<template>
  <dialog ref="dialog" class="future-search-dialog" aria-labelledby="future-search-title"
    aria-describedby="future-search-reason" :aria-busy="offer.choice !== null" @cancel.prevent="decide(false)">
    <header class="future-search-heading">
      <span class="future-search-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>
        </svg>
      </span>
      <h2 id="future-search-title">{{ offer.windLimited ? '指定时刻风场风速过大' : '继续搜索未来起飞时刻？' }}</h2>
    </header>
    <div class="future-search-time">
      <span>指定起飞</span>
      <time :datetime="offer.departureAt">{{ formatDepartureTime(offer.departureAt) }}</time>
      <span class="future-search-zone">北京时间</span>
    </div>
    <p id="future-search-reason" class="future-search-reason">{{ offer.windLimited ? '是否继续搜索未来时刻的可行航线？' : offer.reason }}</p>
    <p v-if="offer.error" class="future-search-error" role="alert">{{ offer.error }}</p>
    <footer class="future-search-actions">
      <button ref="decline" type="button" class="future-search-decline" :aria-disabled="offer.choice !== null" @click="decide(false)">
        {{ offer.choice === false ? '正在结束…' : '暂不搜索' }}
      </button>
      <button type="button" class="future-search-continue" :aria-disabled="offer.choice !== null" @click="decide(true)">
        {{ offer.choice === true ? '正在提交…' : '继续搜索' }}
      </button>
    </footer>
  </dialog>
</template>

<style scoped>
.future-search-dialog {
  box-sizing: border-box;
  width: min(410px, calc(100% - 32px));
  max-height: calc(100dvh - 32px);
  padding: clamp(18px, 4vw, 24px);
  border: 1px solid #42647c;
  border-radius: 14px;
  background: #112537;
  color: #edf7ff;
  box-shadow: 0 22px 64px #040b17aa;
}
.future-search-dialog::backdrop { background: #050e1ac7; }
.future-search-heading { display: flex; align-items: center; gap: 12px; }
.future-search-icon {
  flex: 0 0 38px; display: grid; place-items: center; width: 38px; height: 38px;
  color: #ffda9e; background: #edab3721; border: 1px solid #eeb24552; border-radius: 9px;
}
.future-search-icon svg { width: 23px; height: 23px; }
.future-search-heading h2 { display: block; margin: 0; font-size: clamp(17px, 4.5vw, 20px); line-height: 1.4; color: inherit; text-shadow: none; }
.future-search-heading h2::before { content: none; }
.future-search-time {
  display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 8px; margin-top: 18px;
  padding: 10px 12px; border: 1px solid #8dbbdb2f; border-radius: 7px; background: #091a2a; font-size: 13px;
}
.future-search-time span { color: #aac5d9; }
.future-search-time time { font-size: 15px; font-weight: 650; font-variant-numeric: tabular-nums; }
.future-search-time .future-search-zone { margin-inline-start: auto; }
.future-search-reason { margin: 13px 0 0; color: #d9e8f2; font-size: 14px; line-height: 1.6; }
.future-search-error { margin: 10px 0 0; color: #ffc7be; font-size: 13px; line-height: 1.5; }
.future-search-actions { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 20px; }
.future-search-actions button {
  min-height: 44px; margin: 0; padding: 8px; border-radius: 7px; border: 1px solid #5d8da6;
  font-size: 14px; font-weight: 650; text-shadow: none; box-shadow: none;
}
.future-search-actions .future-search-decline { color: #e3eff9; background: #20394c; }
.future-search-actions .future-search-decline:hover { background: #2b4b62; }
.future-search-actions .future-search-continue { color: #09252d; background: #89ded2; border-color: #89ded2; }
.future-search-actions .future-search-continue:hover { background: #a6f0e5; }
.future-search-actions button:focus-visible { outline: 2px solid #acebe6; outline-offset: 3px; }
.future-search-actions button[aria-disabled="true"] { opacity: .66; cursor: wait; }
@media (max-width: 350px) { .future-search-actions { grid-template-columns: 1fr; } }
</style>
