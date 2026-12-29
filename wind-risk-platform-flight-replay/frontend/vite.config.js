import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createPlatformSession } from './scripts/platformSession.mjs'

const session = createPlatformSession()
const apiProxy = {
  ...(process.env.FRAME_PLANNER_PORT ? {
    '^/api/route/plan-frame$': {
      target: `http://127.0.0.1:${process.env.FRAME_PLANNER_PORT}`, timeout: 65000, proxyTimeout: 65000, ...session.proxy,
    },
  } : {}),
  '/api': {
    target: `http://127.0.0.1:${process.env.BACKEND_PORT || 8001}`,
    ws: true, timeout: 7260000, proxyTimeout: 7260000, ...session.proxy,
  },
}

export default defineConfig({
  plugins: [vue(), session.plugin],
  build: {
    rollupOptions: {
      output: {
        // Keep vendor transforms small. This also avoids esbuild's large-input
        // temporary-file transport, which is restricted on some Windows hosts.
        manualChunks(id) {
          const path = id.replaceAll('\\', '/')
          if (path.includes('/node_modules/element-plus/es/components/')) {
            const component = path.split('/element-plus/es/components/')[1].split('/')[0]
            if (/^(date-picker|time-picker)/.test(component)) return 'ui-date-time'
            return component === 'table' ? 'ui-table' : 'ui-common'
          }
          if (path.includes('/node_modules/echarts/')) return 'charts'
          if (path.includes('/node_modules/zrender/')) return 'chart-renderer'
          if (path.includes('/node_modules/@vue/') || path.includes('/node_modules/vue/')) return 'vue'
        },
      },
    },
  },
  preview: {
    host: '0.0.0.0', port: Number(process.env.FRONTEND_PORT || 5174), strictPort: true,
    allowedHosts: ['.trycloudflare.com', 'www.yfzh.kdns.fr', 'yfzh.kdns.fr'],
    proxy: apiProxy,
  },
  server: {
    allowedHosts: ['.trycloudflare.com', 'www.yfzh.kdns.fr', 'yfzh.kdns.fr'],
    watch: { ignored: ['**/*.LICENSE.md', '**/public/licenses/**'] },
    port: Number(process.env.FRONTEND_PORT || 5174),
    strictPort: true,
    proxy: apiProxy,
  },
})
