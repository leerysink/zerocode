import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 纯前端栈没有后端，因此没有 proxy 段：任何 /api 请求都不存在可转发的 upstream。
export default defineConfig({
  plugins: [vue()],
  // 前端用例（run_check 的 frontend_test 档跑的就是这一层）：本栈只有前端，
  // 界面行为全靠这一层兜住，happy-dom 不需要后端也不起浏览器。
  test: { environment: 'happy-dom' },
  server: {
    host: '0.0.0.0',
    port: 5173,
  },
})
