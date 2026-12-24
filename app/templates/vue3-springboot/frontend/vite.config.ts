import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import Components from 'unplugin-vue-components/vite'
import { AntDesignVueResolver } from 'unplugin-vue-components/resolvers'
import path from 'path'

export default defineConfig({
  plugins: [
    vue(),
    Components({
      resolvers: [
        AntDesignVueResolver({
          importStyle: false,
          resolveIcons: true,
        }),
      ],
    }),
  ],
  // 前端用例（run_check 的 frontend_test 档跑的就是这一层）：happy-dom 给 DOM，
  // 不连后端也不起浏览器——接口一律在用例里 mock。
  test: { environment: 'happy-dom' },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  server: {
    // 容器内监听：host 必须 0.0.0.0，端口固定 5173（宿主端口由平台 compose 映射）
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      // backend 是 compose 服务名；后端 context-path 已是 /api，故不写 rewrite
      // 上传件回读也走这一条（后端返回的 URL 自带 /api 前缀），无需 /uploads 特例
      '/api': {
        target: 'http://backend:8080',
        changeOrigin: true,
        // 每条 /api 请求在控制台留一行（stdout → 容器日志 → 平台日志面板的前端行）
        configure: (proxy) => {
          const started = new WeakMap<object, number>()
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
