<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'

const emit = defineEmits(['switch'])
const status = ref(null)
const gatewayOffline = ref(false)
let timer, controller

async function poll() {
  controller = new AbortController()
  try {
    const res = await fetch('/api/platform/status', { cache:'no-store', signal:controller.signal })
    if (res.headers.get('x-platform-session') === 'required') {
      window.dispatchEvent(new Event('platform-session-expired'))
      return
    }
    if (res.ok) {
      const next = await res.json()
      if (['server','local'].includes(next.active)) {
        const previous = status.value?.active
        gatewayOffline.value = false
        status.value = next
        if (previous && previous !== next.active) emit('switch')
      }
    }
  } catch {
    gatewayOffline.value = true
  } finally {
    if (!controller.signal.aborted) timer = setTimeout(poll, status.value ? 2000 : 30000)
  }
}
onMounted(poll)
onBeforeUnmount(() => { clearTimeout(timer); controller?.abort() })
</script>
<template>
  <span v-if="status" class="platform-node" :class="{ standby:gatewayOffline || status.server_reconnecting || status.active !== 'server' }" role="status"
    :title="status.sync_error || (status.local_forced ? '已固定为本机模式' : '当前处理新请求的后端')">
    {{ gatewayOffline ? '后端连接中' : status.server_reconnecting ? '服务器重连中' : status.active === 'server' ? '服务器计算' : status.local_ready ? '本机接管' : '后端连接中' }}
    <span v-if="status.pending_saves"> · {{ status.pending_saves }} 条等待同步</span>
  </span>
</template>
<style scoped>
.platform-node { display:inline-flex; align-items:center; gap:6px; color:#aae7d7; font-size:12px; white-space:nowrap; }
.platform-node::before { content:''; width:6px; height:6px; flex-shrink:0; border-radius:50%; background:currentColor; }
.platform-node.standby { color:#ffdc92 }
</style>
