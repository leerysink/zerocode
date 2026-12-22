import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://backend:8000',
        changeOrigin: true,
        // 每条 /api 请求在控制台留一行（stdout → 容器日志 → 平台日志面板的前端行）
        configure: (proxy) => {
          const started = new WeakMap()
          proxy.on('proxyReq', (_proxyReq, _req, res) => started.set(res, Date.now()))
          proxy.on('proxyRes', (proxyRes, req, res) => {
            const cost = Date.now() - (started.get(res) ?? Date.now())
            console.log(`[vite-proxy] ${req.method} ${req.url} -> ${proxyRes.statusCode} (${cost}ms)`)
          })
        },
      },
    },
  },
})
