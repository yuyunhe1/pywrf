<script setup>
import { ref } from 'vue'
import WorkspaceIcon from './WorkspaceIcon.vue'
import landscape from '../assets/login-landscape.webp'

defineProps({ checking: Boolean, pending: Boolean, error: String })
const emit = defineEmits(['login'])
const username = ref('')
const password = ref('')
const visiblePassword = ref(false)
</script>

<template>
  <main class="login-screen">
    <section class="login-hero" aria-labelledby="platform-title">
      <img :src="landscape" alt="" fetchpriority="high" />
      <div class="login-identity">
        <div class="login-emblem"><WorkspaceIcon name="flight" /></div>
        <h1 id="platform-title">御风智航</h1>
        <p>面向低空无人机通航决策的风场预报平台</p>
      </div>
    </section>

    <section class="login-panel" aria-labelledby="login-title">
      <div class="login-card">
        <div class="login-title-row">
          <h2 id="login-title">登录工作台</h2>
          <span class="login-version">V3</span>
        </div>
        <form :aria-busy="checking || pending"
          @submit.prevent="emit('login', { username: username.trim(), password })">
          <div class="login-field">
            <label for="login-username">账号</label>
            <input id="login-username" v-model="username" name="username" autocomplete="username"
              autocapitalize="none" spellcheck="false" maxlength="128" placeholder="输入账号" required />
          </div>
          <div class="login-field">
            <label for="login-password">密码</label>
            <div class="login-password">
              <input id="login-password" v-model="password" name="password" :type="visiblePassword ? 'text' : 'password'"
                autocomplete="current-password" maxlength="512" placeholder="输入密码" required />
              <button type="button" class="login-password-toggle" :aria-pressed="visiblePassword"
                aria-label="显示密码" @click="visiblePassword = !visiblePassword">{{ visiblePassword ? '隐藏' : '显示' }}</button>
            </div>
          </div>
          <p v-if="error" class="login-error" role="alert">{{ error }}</p>
          <button type="submit" class="login-submit" :disabled="checking || pending">
            {{ checking ? '检查登录状态…' : pending ? '正在登录…' : '登录' }}
            <WorkspaceIcon v-if="!checking && !pending" name="arrow" />
          </button>
        </form>
      </div>
    </section>
  </main>
</template>

<style scoped>
.login-screen {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(340px, 1fr);
  gap: clamp(16px, 2.5vw, 42px);
  height: 100dvh;
  overflow: auto;
  padding: clamp(12px, 2vw, 30px);
  color: #f4fafb;
  background: radial-gradient(ellipse at 92% 12%, #1b323a 0, transparent 52%), #0b141c;
  color-scheme: dark;
}
.login-hero { position: relative; isolation: isolate; min-height: 470px; overflow: hidden; border: 1px solid #ffffff24; border-radius: 16px; background: #163644; }
.login-hero > img, .login-hero::after { position: absolute; inset: 0; width: 100%; height: 100%; }
.login-hero > img { object-fit: cover; object-position: center 44%; }
.login-hero::after { content: ''; background: linear-gradient(155deg, #08151bed, #091d27aa 36%, #08162414 65%, #0b161c77); }
.login-identity { position: relative; z-index: 1; padding: clamp(28px, 5.5vw, 88px); }
.login-emblem { display: grid; place-items: center; width: 52px; height: 52px; border-radius: 12px; background: #84e5c4; color: #102720; }
.login-emblem .workspace-icon { width: 29px; height: 29px; }
.login-identity h1 { margin: 22px 0 9px; font-size: clamp(40px, 5.5vw, 86px); line-height: 1.15; font-weight: 800; letter-spacing: .035em; }
.login-identity p { margin: 0; max-width: 30em; color: #e5f2f5; font-size: clamp(15px, 1.35vw, 22px); line-height: 1.65; }
.login-panel { display: grid; align-items: center; justify-items: center; padding: clamp(8px, 2vw, 28px); }
.login-card { width: 100%; max-width: 410px; padding: clamp(22px, 2.8vw, 40px); border: 1px solid #4c6b75; border-radius: 16px; background: #14242ef2; box-shadow: 0 16px 58px #0004; }
.login-title-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 29px; }
.login-title-row h2 { display: block; margin: 0; padding: 0; border: 0; color: #f4fafb; font-size: clamp(24px, 2.1vw, 32px); font-weight: 750; letter-spacing: .015em; text-shadow: none; }
.login-version { color: #a9ecd7; border: 1px solid #4c8275; border-radius: 6px; padding: 3px 8px; font-size: 12px; font-weight: 700; }
.login-card form { display: grid; gap: 18px; }
.login-field { display: grid; gap: 7px; min-width: 0; }
.login-field label { display: block; margin: 0; color: #d9e7ec; font-size: 14px; }
.login-field input { box-sizing: border-box; display: block; width: 100%; min-height: 49px; padding: 11px 12px; border: 1px solid #55717c; border-radius: 8px; background: #0c1a23; color: #f5fafc; font-size: 16px; letter-spacing: normal; box-shadow: none; }
.login-field input::placeholder { color: #99abb5; }
.login-field input:focus { outline: 2px solid #81dfc2; outline-offset: 1px; }
.login-password { position: relative; }
.login-password input { padding-inline-end: 62px; }
.login-password-toggle { position: absolute; top: 5px; right: 5px; margin: 0; width: auto; min-height: 39px; padding: 4px 9px; border: 0; border-radius: 6px; color: #b7e8dc; background: transparent; box-shadow: none; text-shadow: none; font-size: 13px; }
.login-password-toggle:hover { color: #fff; background: #284653; transform: none; }
.login-error { margin: 0; color: #ffbabb; font-size: 14px; line-height: 1.55; }
.login-submit { display: flex; justify-content: space-between; align-items: center; gap: 8px; min-height: 50px; margin: 4px 0 0; padding: 10px 15px; border: 1px solid transparent; border-radius: 8px; color: #102b22; background: #88e6c7; box-shadow: none; text-shadow: none; font-size: 16px; font-weight: 750; }
.login-submit:hover:not(:disabled) { background: #b0f5df; transform: none; }
.login-submit:disabled { opacity: .7; cursor: wait; }
.login-screen button:focus-visible { outline: 2px solid #98f1d4; outline-offset: 3px; }
@media (max-width: 760px) {
  .login-screen { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto 1fr; gap: 14px; }
  .login-hero { min-height: clamp(220px, 37dvh, 300px); }
  .login-hero > img { object-position: center 35%; }
  .login-identity { padding: 24px; }
  .login-emblem { width: 40px; height: 40px; }
  .login-emblem .workspace-icon { width: 24px; height: 24px; }
  .login-identity h1 { margin-top: 13px; }
  .login-panel { align-items: start; }
  .login-title-row { margin-bottom: 20px; }
}
</style>
