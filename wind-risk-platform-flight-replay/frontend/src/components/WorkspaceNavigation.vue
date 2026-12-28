<script setup>
import { ref } from 'vue'
import FlightReferences from './FlightReferences.vue'
import WorkspaceIcon from './WorkspaceIcon.vue'

defineProps({ active: String, saving: Boolean, settingsOpen: Boolean, signingOut: Boolean })
const emit = defineEmits(['select', 'settings', 'reset', 'sign-out'])
const navigation = ref()
const tabs = [
  { id: 'weather', label: '风场预测可视化', short: '风场' },
  { id: 'specified', label: '指定时间规划航线', short: '指定时间' },
  { id: 'recommended', label: '推荐最佳起飞时间', short: '推荐起飞' },
  { id: 'history', label: '历史航线回放', short: '历史航线' },
]

function navigate(event, index) {
  const total = tabs.length
  const targets = { Home: 0, End: total - 1, ArrowLeft: (index + total - 1) % total, ArrowRight: (index + 1) % total }
  const target = targets[event.key]
  if (!Number.isInteger(target)) return
  event.preventDefault()
  const tab = tabs[target]
  emit('select', tab.id)
  navigation.value.querySelector(`#control-tab-${tab.id}`)?.focus()
}
</script>

<template>
  <header class="workspace-header">
    <div class="workspace-brand">
      <span class="workspace-brand-mark"><WorkspaceIcon name="flight" /></span>
      <div class="workspace-brand-copy">
        <h1>御风智航</h1>
        <p class="workspace-brand-description">面向低空无人机通航决策的风场预报平台</p>
        <p class="workspace-brand-compact">低空风场预报与通航决策</p>
      </div>
    </div>

    <nav ref="navigation" class="workspace-navigation" role="tablist" aria-label="平台功能">
      <button v-for="(tab, index) in tabs" :id="`control-tab-${tab.id}`" :key="tab.id" type="button" role="tab"
        :aria-label="tab.label" :aria-selected="active === tab.id" :aria-controls="`control-tabpanel-${tab.id}`"
        :tabindex="active === tab.id ? 0 : -1" :disabled="saving" :title="tab.label"
        @click="emit('select', tab.id)" @keydown="navigate($event, index)">
        <WorkspaceIcon :name="tab.id" />
        <span class="workspace-tab-label">{{ tab.label }}</span>
        <span class="workspace-tab-short" aria-hidden="true">{{ tab.short }}</span>
        <span class="workspace-tab-signal" aria-hidden="true"></span>
      </button>
    </nav>

    <div class="workspace-header-actions">
      <div class="workspace-node-status"><slot /></div>
      <button type="button" class="workspace-tool" aria-label="恢复默认布局" title="恢复默认布局" @click="emit('reset')">
        <WorkspaceIcon name="layout" />
      </button>
      <button type="button" class="workspace-tool" aria-label="参数配置" title="参数配置"
        aria-haspopup="dialog" :aria-expanded="settingsOpen" :disabled="saving" @click="emit('settings')">
        <WorkspaceIcon name="settings" />
      </button>
      <FlightReferences />
      <button type="button" class="workspace-tool workspace-logout" aria-label="退出登录" title="退出登录"
        :disabled="signingOut || saving" @click="emit('sign-out')">
        <WorkspaceIcon name="logout" /><span>{{ signingOut ? '退出中' : '退出' }}</span>
      </button>
    </div>

  </header>
</template>
