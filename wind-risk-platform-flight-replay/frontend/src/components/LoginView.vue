<script setup>
import { ref } from 'vue'
import WorkspaceIcon from './WorkspaceIcon.vue'
import LoginFlightScene from './LoginFlightScene.vue'

defineProps({ checking: Boolean, pending: Boolean, error: String })
const emit = defineEmits(['login'])
const username = ref('')
const password = ref('')
const visiblePassword = ref(false)
</script>

<template>
  <main class="login-screen" aria-labelledby="platform-title">
    <div class="login-backdrop" aria-hidden="true">
      <LoginFlightScene />
      <div class="login-vignette"></div>
      <div class="login-grain"></div>
    </div>

    <header class="login-masthead">
      <div class="masthead-rule" aria-hidden="true"><i></i><i></i><i></i></div>
      <div class="masthead-identity">
        <div class="masthead-brand">
          <span class="masthead-emblem"><WorkspaceIcon name="flight" /></span>
          <h1 id="platform-title">御风智航</h1>
        </div>
        <p>面向低空无人机通航决策的风场预报平台</p>
      </div>
      <div class="masthead-rule is-right" aria-hidden="true"><i></i><i></i><i></i></div>
    </header>

    <div class="login-content">
      <div class="login-story">
        <div class="story-index"><span></span> WIND &amp; FLIGHT INTELLIGENCE</div>
        <h2>御风而行<span>智航低空</span></h2>
        <p class="story-description">洞察风的变化，探索更从容的飞行。</p>
        <div class="story-capabilities">
          <span><WorkspaceIcon name="weather" />风场预报</span>
          <span><WorkspaceIcon name="planning" />航线规划</span>
          <span><WorkspaceIcon name="decision" />通航决策</span>
        </div>
      </div>

      <section class="login-panel" aria-labelledby="login-title">
        <div class="login-card">
          <div class="card-edge-mark" aria-hidden="true"><i></i><i></i><i></i></div>
          <div class="login-card-topline"><span>FLIGHT DECK ACCESS</span><WorkspaceIcon name="flight" /></div>
          <div class="login-title-row">
            <div class="login-access-symbol" aria-hidden="true">
              <svg viewBox="0 0 64 64" fill="none"><path d="M10 43 32 10l22 33-22-9-22 9Z" /><path d="M32 10v24M17 48h30M24 54h16" /><path class="access-wind" d="M6 24h13M45 24h13M2 31h11M51 31h11" /></svg>
            </div>
            <div><h2 id="login-title">登录工作台</h2><p>开启您的低空飞行决策</p></div>
          </div>

          <form :aria-busy="checking || pending" @submit.prevent="emit('login', { username: username.trim(), password })">
            <div class="login-field">
              <label for="login-username">用户账号<span>ACCOUNT</span></label>
              <div class="login-input-wrap">
                <svg class="login-input-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="3.5" /><path d="M5 21v-3a7 7 0 0 1 14 0v3" /></svg>
                <input id="login-username" v-model="username" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="128" placeholder="请输入账号" :disabled="checking || pending" required />
              </div>
            </div>
            <div class="login-field">
              <label for="login-password">登录密码<span>PASSWORD</span></label>
              <div class="login-input-wrap login-password">
                <svg class="login-input-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="10" width="14" height="11" rx="2" /><path d="M8 10V6a4 4 0 0 1 8 0v4M12 14v3" /></svg>
                <input id="login-password" v-model="password" name="password" :type="visiblePassword ? 'text' : 'password'" autocomplete="current-password" maxlength="512" placeholder="请输入密码" :disabled="checking || pending" required />
                <button type="button" class="login-password-toggle" :aria-pressed="visiblePassword" :aria-label="visiblePassword ? '隐藏密码' : '显示密码'" aria-controls="login-password" @click="visiblePassword = !visiblePassword">
                  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" /><circle cx="12" cy="12" r="3" /><path v-if="!visiblePassword" d="m3 3 18 18" /></svg>
                </button>
              </div>
            </div>
            <p v-if="error" class="login-error" role="alert">{{ error }}</p>
            <button type="submit" class="login-submit" :disabled="checking || pending">
              <span v-if="checking || pending" class="login-button-spinner" aria-hidden="true"></span>
              <span>{{ checking ? '检查登录状态…' : pending ? '正在登录…' : '进入决策工作台' }}</span>
              <WorkspaceIcon v-if="!checking && !pending" name="arrow" />
            </button>
          </form>
          <div class="login-card-footer"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 3 8 4v5c0 5-8 9-8 9s-8-4-8-9V7l8-4Z" /><path d="m8 12 3 3 5-6" /></svg><span>账号由平台管理员统一分配</span></div>
        </div>
        <div class="login-panel-caption" aria-hidden="true"><span></span>以风为据 · 以智领航<span></span></div>
      </section>
    </div>

    <footer class="login-footer"><span>御风智航 · 低空通航决策</span><span class="scene-caption">低空风场与航迹 · 动态示意</span><span>WIND FIELD · FLIGHT PLANNING</span></footer>
  </main>
</template>

<style scoped>
.login-screen {
  --login-ice: var(--flight-ice);
  --login-teal: var(--flight-teal);
  position: relative;
  isolation: isolate;
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100dvh;
  overflow: auto;
  color: #eef8fd;
  color-scheme: dark;
  background: #040e1d;
}
.login-backdrop { position: fixed; z-index: -1; inset: 0; overflow: hidden; background: radial-gradient(ellipse at 28% 45%, #10364288, transparent 54%), radial-gradient(ellipse at 100% 22%, #143c674d, transparent 50%), linear-gradient(135deg, #030d1a, #081b2d 65%, #0a1b2c); }
.login-vignette { position: absolute; inset: 0; background: linear-gradient(0deg, #040f20f5, transparent 28%, transparent 78%, #040e1dc7), linear-gradient(90deg, #030c1720 45%, #08172938 62%, #07132396); }
.login-grain { position: absolute; inset: 0; opacity: .035; background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 180 180' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.8' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Cpath fill='%23fff' filter='url(%23n)' d='M0 0h180v180H0z'/%3E%3C/svg%3E"); }
.login-masthead { position: relative; display: grid; grid-template-columns: minmax(24px, 1fr) auto minmax(24px, 1fr); align-items: center; gap: clamp(20px, 4vw, 70px); width: min(1640px, calc(100% - 100px)); margin: 0 auto; padding: clamp(24px, 4.2vh, 50px) 0 22px; flex-shrink: 0; animation: masthead-arrive .8s ease both; }
.masthead-identity { text-align: center; }
.masthead-brand { display: flex; align-items: center; justify-content: center; gap: 19px; }
.masthead-emblem { position: relative; display: grid; place-items: center; width: 53px; height: 57px; color: #baf9f0; border: 1px solid #98e5e54d; border-radius: 4px 16px 4px 16px; background: linear-gradient(145deg, #7de7e51c, #2e6fa40c); box-shadow: inset 0 1px #d3ffff26, 0 0 28px #47cfc218; transform: rotate(-4deg); }
.masthead-emblem::after { content: ''; position: absolute; right: -5px; top: -5px; width: 9px; height: 9px; border-top: 1px solid #a3e8e9; border-right: 1px solid #a3e8e9; }
.masthead-emblem :deep(svg) { width: 33px; height: 33px; transform: rotate(4deg); }
.masthead-brand h1 { margin: 0; padding-left: .16em; color: #e3faff; font-size: clamp(32px, 3.1vw, 52px); line-height: 1.3; font-weight: 800; letter-spacing: .16em; background: linear-gradient(175deg, #fff 10%, #d7f1f8 42%, #76b6c8 58%, #dcfaff 80%); background-clip: text; -webkit-background-clip: text; -webkit-text-fill-color: transparent; text-shadow: none; filter: drop-shadow(0 2px 0 #102b3c) drop-shadow(0 0 18px #8bcadb21); }
.masthead-identity > p { margin: 15px 0 0; color: #b1cad8; font-size: clamp(12px, 1.1vw, 17px); line-height: 1.8; letter-spacing: .12em; }
.masthead-rule { position: relative; display: flex; align-items: center; gap: 5px; height: 1px; background: linear-gradient(90deg, transparent, #78bcd752); }
.masthead-rule::after { content: ''; position: absolute; right: 0; top: 7px; width: 58%; height: 1px; background: linear-gradient(90deg, transparent, #548eab29); }
.masthead-rule i { width: 3px; height: 12px; flex-shrink: 0; background: #83c9da; transform: skew(-28deg); }
.masthead-rule i:first-child { margin-left: auto; opacity: .25; }
.masthead-rule i:nth-child(2) { opacity: .5; }
.masthead-rule.is-right { transform: scaleX(-1); }
.login-content { position: relative; display: grid; grid-template-columns: minmax(0, 1fr) minmax(340px, 420px); align-items: center; column-gap: clamp(50px, 9vw, 180px); width: min(1510px, calc(100% - 120px)); min-height: 540px; flex: 1 0 auto; margin: 0 auto; padding: 30px 0 36px; }
.login-story { align-self: end; padding: 0 0 clamp(16px, 4vh, 48px); max-width: 580px; pointer-events: none; }
.story-index { display: flex; align-items: center; gap: 10px; color: #8fbac9; font: 10px/1.6 Consolas, monospace; letter-spacing: .19em; }
.story-index > span { width: 25px; height: 2px; background: #81dbd3; box-shadow: 0 0 12px #68e7d64d; }
.login-story h2 { display: block; margin: 17px 0 14px; padding: 0; color: #d9edf3; border: 0; font-size: clamp(27px, 2.9vw, 46px); line-height: 1.3; font-weight: 600; letter-spacing: .08em; text-shadow: 0 2px 12px #031120; }
.login-story h2::before { display: none; }
.login-story h2 > span { margin-left: .65em; color: #8fd9d9; font-weight: 400; }
.story-description { margin: 0; color: #9fb9c9; font-size: 14px; line-height: 1.8; letter-spacing: .08em; }
.story-capabilities { display: flex; flex-wrap: wrap; gap: 15px 24px; margin-top: 26px; }
.story-capabilities > span { display: inline-flex; align-items: center; gap: 9px; color: #c1d8df; font-size: 12px; letter-spacing: .07em; }
.story-capabilities > span + span { padding-left: 24px; border-left: 1px solid #85c3d02b; }
.story-capabilities :deep(svg) { width: 17px; height: 17px; color: #84d7d6; }
.login-panel { position: relative; padding: 0; margin: 0; min-width: 0; border: 0; border-radius: 0; background: none; box-shadow: none; }
.login-card { position: relative; width: 100%; padding: 26px 34px 23px; border: 1px solid transparent; border-radius: 6px 22px 6px 22px; background: linear-gradient(145deg, #163249ee, #0c2035f2 45%, #0c1e30f7) padding-box, linear-gradient(145deg, #a0e8ed80, #4e7e9b3b 38%, #263f5d52 65%, #5cb4c64d) border-box; box-shadow: 0 28px 80px #01081280, 0 0 50px #48a9c008, inset 0 1px #d0f5fa0d; backdrop-filter: blur(18px); animation: console-arrive .85s .1s both; }
.login-card::before { content: ''; position: absolute; top: -1px; left: 32px; right: 90px; height: 2px; background: linear-gradient(90deg, #91f6e9, #5dbbde70, transparent); box-shadow: 0 2px 13px #8de7e839; }
.login-card::after { content: ''; position: absolute; bottom: 11px; right: 11px; width: 16px; height: 16px; border-right: 1px solid #8bd5dd65; border-bottom: 1px solid #8bd5dd65; pointer-events: none; }
.card-edge-mark { position: absolute; left: -3px; top: 68px; display: grid; gap: 5px; }
.card-edge-mark i { width: 4px; height: 17px; background: #a1eadd; box-shadow: 0 0 10px #64e7d24d; }
.card-edge-mark i:nth-child(2) { opacity: .55; }
.card-edge-mark i:nth-child(3) { opacity: .2; }
.login-card-topline { display: flex; align-items: center; justify-content: space-between; margin-bottom: 28px; padding-bottom: 15px; border-bottom: 1px solid #91c0d325; color: #9dbccf; font: 10px/1.5 Consolas, monospace; letter-spacing: .2em; }
.login-card-topline :deep(svg) { width: 17px; height: 17px; color: #94dcd8; }
.login-title-row { display: flex; align-items: center; gap: 15px; margin-bottom: 29px; }
.login-access-symbol { display: grid; place-items: center; width: 54px; height: 60px; flex-shrink: 0; border: 1px solid #85d8dd2e; border-radius: 4px 12px 4px 12px; background: radial-gradient(circle at 30% 25%, #68e0dc21, #4486b106); }
.login-access-symbol > svg { width: 44px; height: 44px; stroke: #a0e6e7; stroke-width: 1.2; stroke-linejoin: round; }
.login-access-symbol .access-wind { stroke: #6da9c6; }
.login-title-row h2 { display: block; margin: 0; padding: 0; border: 0; color: #edfaff; font-size: 27px; font-weight: 650; letter-spacing: .07em; line-height: 1.4; text-shadow: 0 0 22px #8de4eb18; }
.login-title-row h2::before { display: none; }
.login-title-row p { margin: 7px 0 0; color: #96aebf; font-size: 12px; line-height: 1.6; letter-spacing: .03em; }
.login-card form { display: grid; gap: 22px; }
.login-field { display: grid; gap: 10px; min-width: 0; }
.login-field label { display: flex; align-items: center; justify-content: space-between; margin: 0; color: #c8dfe8; font-size: 13px; line-height: 1.5; font-weight: 500; letter-spacing: .04em; }
.login-field label > span { color: #6f91a8; font: 9px/1.5 Consolas, monospace; letter-spacing: .16em; }
.login-input-wrap { position: relative; min-width: 0; }
.login-field input { box-sizing: border-box; display: block; width: 100%; min-height: 51px; padding: 12px 15px 12px 43px; border: 1px solid #749bb63d; border-radius: 5px; background: #05132399; color: #f1fafc; font-size: 15px; line-height: 1.5; letter-spacing: .02em; box-shadow: inset 0 2px 8px #0209144d, 0 1px #ceeeff06; transition: border-color .2s, box-shadow .2s, background .2s; }
.login-field input::placeholder { color: #6e8c9f; opacity: 1; font-size: 13px; }
.login-field input:focus { outline: none; border-color: #86dfdbb3; background: #071a2dcc; box-shadow: 0 0 0 3px #6de4da0d, inset 0 2px 8px #02091426; }
.login-input-icon { position: absolute; top: 16px; left: 14px; z-index: 1; width: 18px; height: 18px; fill: none; stroke: #78a3ba; stroke-width: 1.4; stroke-linecap: round; stroke-linejoin: round; pointer-events: none; transition: stroke .2s; }
.login-input-wrap:focus-within .login-input-icon { stroke: #a1f1e6; }
.login-password input { padding-inline-end: 47px; }
.login-password-toggle { position: absolute; top: 6px; right: 6px; display: grid; place-items: center; width: 37px; min-height: 39px; padding: 8px; margin: 0; border: 0; border-radius: 4px; color: #789bb1; background: transparent; box-shadow: none; text-shadow: none; }
.login-password-toggle svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 1.4; stroke-linecap: round; stroke-linejoin: round; }
.login-password-toggle:hover:not(:disabled) { color: #b6f4eb; background: #79cdd812; transform: none; filter: none; box-shadow: none; }
.login-error { margin: -5px 0; padding: 9px 11px; color: #ffd0cb; background: #de655b0d; border-left: 2px solid #e89086; font-size: 12px; line-height: 1.65; }
.login-submit { position: relative; display: flex; justify-content: center; align-items: center; gap: 12px; min-height: 51px; margin: 4px 0 0; padding: 12px 17px; border: 1px solid #c5fff16b; border-radius: 5px; color: #062f3b; background: linear-gradient(110deg, #9aece0, #65c9df); box-shadow: inset 0 1px #e1fff58c, 0 5px 20px #44bbca1c; text-shadow: none; font-size: 14px; font-weight: 750; letter-spacing: .1em; transition: background .2s, box-shadow .2s; }
.login-submit :deep(svg) { width: 18px; height: 18px; }
.login-submit:hover:not(:disabled) { transform: none; filter: none; background: linear-gradient(110deg, #b9fff0, #8ce2ef); box-shadow: inset 0 1px #fff9, 0 6px 25px #44bbca38; }
.login-submit:active:not(:disabled) { transform: none; background: linear-gradient(110deg, #7ad3c9, #57b4ce); }
.login-submit:disabled { opacity: .65; cursor: wait; }
.login-field input:disabled { opacity: .65; cursor: wait; }
.login-screen button:focus-visible { outline: 2px solid #a5f2e6; outline-offset: 3px; }
.login-button-spinner { width: 15px; height: 15px; border: 1.5px solid #174a5b40; border-top-color: #174a5b; border-radius: 50%; animation: login-spin .7s linear infinite; }
.login-card-footer { display: flex; justify-content: center; align-items: center; gap: 7px; margin-top: 22px; color: #7f9eaf; font-size: 11px; line-height: 1.6; }
.login-card-footer svg { width: 13px; height: 13px; fill: none; stroke: #80b3bc; stroke-width: 1.4; stroke-linecap: round; stroke-linejoin: round; }
.login-panel-caption { display: flex; align-items: center; justify-content: center; gap: 16px; margin: 23px 0 0; color: #8bacbf; font-size: 11px; line-height: 1.6; letter-spacing: .22em; }
.login-panel-caption > span { height: 1px; width: 30px; background: linear-gradient(90deg, transparent, #89c4d44d); }
.login-panel-caption > span:last-child { transform: scaleX(-1); }
.login-footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; width: calc(100% - 100px); margin: 0 auto; padding: 17px 0 22px; border-top: 1px solid #74a6bd1f; color: #648699; font-size: 10px; line-height: 1.6; letter-spacing: .08em; flex-shrink: 0; }
.login-footer > span:last-child { font-family: Consolas, monospace; font-size: 9px; letter-spacing: .14em; }
.scene-caption { color: #6f95a2; }
@keyframes login-spin { to { transform: rotate(360deg); } }
@keyframes masthead-arrive { from { opacity: 0; transform: translateY(-10px); } to { opacity: 1; transform: translateY(0); } }
@keyframes console-arrive { from { opacity: 0; transform: translateY(12px); } to { opacity: 1; transform: translateY(0); } }
@media (min-width: 1800px) {
  .login-content { grid-template-columns: minmax(0, 1fr) 450px; }
  .login-card { padding: 32px 41px 29px; }
  .login-card-topline { margin-bottom: 34px; }
  .login-title-row { margin-bottom: 36px; }
  .login-card form { gap: 27px; }
  .login-field input, .login-submit { min-height: 56px; }
  .login-input-icon { top: 19px; }
  .login-password-toggle { top: 9px; }
}
@media (max-width: 1100px) {
  .login-content { width: calc(100% - 72px); grid-template-columns: minmax(0, 1fr) 370px; column-gap: 30px; }
  .login-card { padding-inline: 27px; }
  .login-story h2 { font-size: 28px; }
  .login-story h2 > span { display: block; margin: 8px 0 0; }
  .story-capabilities { gap: 15px; }
  .story-capabilities > span + span { padding-left: 0; border: 0; }
  .story-index { font-size: 9px; letter-spacing: .1em; }
  .story-description { max-width: 18em; font-size: 12px; }
  .login-masthead, .login-footer { width: calc(100% - 72px); }
}
@media (max-height: 850px) {
  .login-masthead { padding-top: 22px; padding-bottom: 14px; }
  .masthead-emblem { width: 44px; height: 47px; }
  .masthead-brand h1 { font-size: 36px; }
  .masthead-identity > p { margin-top: 10px; font-size: 13px; }
  .login-content { min-height: 0; padding-top: 16px; padding-bottom: 16px; }
  .login-card { padding: 22px 28px 18px; }
  .login-card-topline { margin-bottom: 17px; padding-bottom: 10px; }
  .login-title-row { margin-bottom: 20px; }
  .login-access-symbol { width: 48px; height: 50px; }
  .login-card form { gap: 17px; }
  .login-field { gap: 8px; }
  .login-field input, .login-submit { min-height: 48px; }
  .login-input-icon { top: 15px; }
  .login-password-toggle { top: 5px; }
  .login-card-footer { margin-top: 18px; }
  .login-panel-caption { margin-top: 17px; }
  .login-footer { padding-top: 12px; padding-bottom: 15px; }
  .login-story { padding-bottom: 22px; }
}
@media (max-width: 760px) {
  .login-masthead { width: calc(100% - 36px); grid-template-columns: 1fr; gap: 0; padding: 25px 0 12px; }
  .masthead-rule { display: none; }
  .masthead-brand { gap: 12px; }
  .masthead-emblem { width: 39px; height: 43px; }
  .masthead-emblem :deep(svg) { width: 26px; height: 26px; }
  .masthead-brand h1 { font-size: 32px; }
  .masthead-identity > p { max-width: 29em; margin: 12px auto 0; font-size: 12px; letter-spacing: .04em; }
  .login-content { display: flex; flex-direction: column; justify-content: center; gap: 0; width: min(420px, calc(100% - 40px)); min-height: 0; padding: 24px 0 28px; }
  .login-story { display: none; }
  .login-panel { width: 100%; }
  .login-card { padding: 24px 26px 22px; background: linear-gradient(145deg, #163249e8, #0c2035ed 45%, #0c1e30f2) padding-box, linear-gradient(145deg, #a0e8ed80, #4e7e9b3b 38%, #263f5d52 65%, #5cb4c64d) border-box; }
  .login-title-row h2 { font-size: 25px; }
  .login-footer { justify-content: center; width: calc(100% - 40px); padding: 14px 0 18px; gap: 8px 16px; text-align: center; }
  .login-footer > span:last-child { display: none; }
  .login-vignette { background: linear-gradient(0deg, #040f20e0, #040f2030 50%, #040e1d91); }
}
@media (max-width: 360px) {
  .login-content { width: calc(100% - 28px); }
  .login-card { padding-inline: 20px; }
  .login-title-row { gap: 11px; }
  .login-title-row h2 { font-size: 23px; }
  .login-panel-caption { letter-spacing: .12em; }
}
@media (prefers-reduced-motion: reduce) {
  .login-masthead, .login-card, .login-button-spinner { animation: none; }
  .login-screen *, .login-screen *::before, .login-screen *::after { transition: none !important; }
}
</style>
