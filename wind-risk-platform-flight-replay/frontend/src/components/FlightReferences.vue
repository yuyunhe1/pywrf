<script setup>
import { nextTick, ref } from 'vue'
import WorkspaceIcon from './WorkspaceIcon.vue'
import { flightReferences } from '../utils/flightReferences.js'

const dialog = ref(null)
const trigger = ref(null)
const body = ref(null)
const opened = ref(false)
const current = ref(null)
const heading = ref(null)

function show() {
  dialog.value.showModal()
  opened.value = true
}
async function select(item) {
  const previous = current.value
  current.value = item
  await nextTick()
  if (item) {
    body.value.scrollTop = 0
    heading.value.focus({ preventScroll: true })
  } else if (previous) {
    body.value.querySelectorAll('button')[flightReferences.findIndex(row => row.code === previous.code)]?.focus()
  }
}
function close() {
  current.value = null
  opened.value = false
  trigger.value?.focus({ preventScroll: true })
}
</script>

<template>
  <button ref="trigger" type="button" class="workspace-tool" title="条例和标准" aria-label="条例和标准"
    aria-haspopup="dialog" :aria-expanded="opened" @click="show">
    <WorkspaceIcon name="book" />
  </button>
  <Teleport to="body">
    <dialog ref="dialog" class="flight-references" aria-labelledby="reference-heading" @close="close"
      @keydown.stop @click.self="dialog.close()">
      <div class="reader">
        <header>
          <WorkspaceIcon name="book" />
          <h2 id="reference-heading">条例和标准</h2>
          <button type="button" aria-label="关闭条例和标准" class="close" @click="dialog.close()">×</button>
        </header>
        <div ref="body" class="pages">
          <ul v-if="!current">
            <li v-for="item in flightReferences" :key="item.code">
              <button type="button" class="entry" @click="select(item)">
                <span><small>{{ item.code }}</small>{{ item.title }}</span>
                <WorkspaceIcon name="arrow" />
              </button>
            </li>
          </ul>
          <article v-else>
            <small>{{ current.code }}</small>
            <h3 ref="heading" tabindex="-1">{{ current.title }}</h3>
            <div class="caption">航线规划要点 · 条文摘要</div>
            <section v-for="[number, topic, summary, anchor] in current.sections" :key="number">
              <h4><span>{{ number }}</span>{{ topic }}
                <a v-if="anchor" :href="current.url + '#:~:text=' + encodeURIComponent(anchor)" target="_blank"
                  rel="noopener noreferrer" :aria-label="'在新标签页查看' + number + '原文'">查原文 ↗</a>
              </h4>
              <p><template v-for="(part, i) in summary.split(/[【】]/)" :key="i"><mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template></template></p>
            </section>
            <div class="source">来源：{{ current.source }}</div>
          </article>
        </div>
        <footer v-if="current">
          <button type="button" @click="select(null)">‹ 返回目录</button>
          <a :href="current.url" target="_blank" rel="noopener noreferrer">查看官方原文 ↗</a>
        </footer>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.flight-references { box-sizing: border-box; padding: 0; margin: auto; width: min(650px, calc(100vw - 24px)); max-width: none; max-height: none; border: 1px solid #507c95; border-radius: 13px; background: #102336; color: #ecf6ff; box-shadow: 0 20px 70px #0008; overflow: hidden; }
.flight-references::backdrop { background: #05121ecc; }
.reader { display: flex; flex-direction: column; max-height: min(780px, 90vh); max-height: min(780px, 90dvh); text-align: left; }
header, footer { display: flex; align-items: center; flex: none; gap: 10px; padding: 12px 20px; background: #19384d; }
header { border-bottom: 1px solid #385c72; }
header .workspace-icon { width: 24px; height: 24px; color: #91e3e0; }
h2, h3, h4, ul, p { margin: 0; padding: 0; color: inherit; letter-spacing: normal; }
h2 { font-size: 19px; border: none; text-shadow: none; }
h2::before { content: none; }
.reader button, .reader a { margin: 0; width: auto; border: none; border-radius: 7px; background: transparent; color: #c9e3f0; box-shadow: none; font: inherit; cursor: pointer; text-decoration: none; }
.reader :is(button, a):focus-visible { outline: 2px solid #8ce8dd; outline-offset: -2px; }
.reader .close { margin-left: auto; padding: 0; width: 36px; height: 36px; font-size: 25px; line-height: 1; }
.pages { overflow: auto; overscroll-behavior: contain; scrollbar-width: thin; scrollbar-color: #507b92 transparent; }
ul { list-style: none; padding: 5px 12px; }
li { padding: 4px 0; }
li + li, section + section { border-top: 1px solid #315164; }
.reader .entry { display: flex; align-items: center; justify-content: space-between; width: 100%; text-align: left; padding: 13px 12px; gap: 10px; font-size: 16px; line-height: 1.55; color: #f2f9ff; white-space: normal; }
.entry .workspace-icon { width: 18px; height: 18px; flex: none; color: #85b6cc; }
.reader button:hover { background: #21455b; color: #fff; }
small { display: block; margin: 0 0 4px 5px; color: #83dbd6; font-size: 13px; font-weight: 600; }
article { padding: 20px 24px 14px; }
h3 { font-size: 19px; line-height: 1.55; outline: none; }
.caption { display: flex; align-items: center; gap: 8px; margin: 18px 0 3px; font-size: 13px; color: #b8d5e5; }
.caption::before { content: ''; background: #ffdc83; width: 4px; height: 14px; border-radius: 2px; }
section { padding: 14px 0; margin: 0; border: none; background: none; box-shadow: none; border-radius: 0; }
h4 { display: flex; flex-wrap: wrap; gap: 5px 10px; align-items: baseline; font-size: 16px; }
h4 span { color: #83dbd6; font-size: 14px; }
.reader h4 a { margin-left: auto; font-size: 13px; font-weight: 400; color: #a8d6ed; }
.reader h4 a:hover { text-decoration: underline; }
p { font-size: 15px; line-height: 1.85; color: #d5e5f0; margin-top: 7px; }
mark { color: #ffe29a; background: #f8bf3c22; border-radius: 3px; padding: 1px 2px; box-decoration-break: clone; }
.source { color: #a1bed1; font-size: 13px; }
footer { justify-content: space-between; border-top: 1px solid #375568; background: #112a3f; }
.reader footer :is(button, a) { font-size: 14px; padding: 10px 13px; line-height: 1.4; border: 1px solid #53758d; }
.reader footer a { background: #8cdfd7; color: #082d37; font-weight: 700; border-color: transparent; }
.reader footer a:hover { background: #acf3e9; }
@media (max-width: 520px) {
  header, footer { padding: 9px 12px; }
  article { padding: 16px; }
  .reader .entry { font-size: 15px; padding: 10px 5px; }
  h3 { font-size: 17px; }
}
</style>
