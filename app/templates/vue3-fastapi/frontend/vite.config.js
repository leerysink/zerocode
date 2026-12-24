import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  // 前端用例（run_check 的 frontend_test 档跑的就是这一层）：happy-dom 给 DOM，
  // 不连后端也不起浏览器——接口一律在用例里 mock。
  test: { environment: 'happy-dom' },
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
