<script setup>
import { defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import LoginView from './components/LoginView.vue'

const Workspace = defineAsyncComponent(() => import('./App.vue'))
const username = ref('')
const checking = ref(true)
const pending = ref(false)
const error = ref('')

async function sessionRequest(action = '', credentials) {
  const response = await fetch(`/api/session${action ? '/' + action : ''}`, {
    method: action ? 'POST' : 'GET',
    ...(credentials ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(credentials) } : {}),
    cache: 'no-store',
    signal: AbortSignal.timeout(10_000),
  })
  const state = await response.json()
  if (!response.ok) throw Error(state.detail || '登录服务暂时不可用。')
  return state
}

async function signIn(credentials) {
  if (pending.value || checking.value) return
  pending.value = true
  error.value = ''
  try {
    username.value = (await sessionRequest('login', credentials)).username
  } catch (reason) {
    error.value = reason instanceof SyntaxError || ['TypeError', 'TimeoutError'].includes(reason.name)
      ? '无法连接登录服务，请稍后重试。' : reason.message
  } finally {
    pending.value = false
  }
}

async function signOut() {
  if (pending.value) return
  pending.value = true
  error.value = ''
  try {
    await sessionRequest('logout')
    window.location.reload()
  } catch {
    error.value = '退出登录未完成，请重试。'
    pending.value = false
  }
}

const expire = () => { if (username.value) window.location.reload() }
onMounted(async () => {
  window.addEventListener('platform-session-expired', expire)
  try {
    username.value = (await sessionRequest()).username || ''
  } catch {
    error.value = '暂时无法确认登录状态，请登录或稍后重试。'
  } finally {
    checking.value = false
  }
})
onBeforeUnmount(() => window.removeEventListener('platform-session-expired', expire))
</script>

<template>
  <Workspace v-if="username" :signing-out="pending" @sign-out="signOut" />
  <LoginView v-else :checking="checking" :pending="pending" :error="error" @login="signIn" />
  <div v-if="username && error" class="error-toast" role="alert">{{ error }}</div>
</template>
