import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

// 路由表：/login 登录注册（public）；/ 对话页；/settings 设置页；/store 应用商店；/workspaces/:id/files 内置文件管理器（视图均懒加载，按需分包）
const routes = [
  {
    path: '/login',
    name: 'login',
    component: () => import('../views/LoginView.vue'),
    meta: { public: true },
  },
  {
    path: '/',
    name: 'chat',
    component: () => import('../views/ChatView.vue'),
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('../views/SettingsView.vue'),
  },
  {
    path: '/skills',
    name: 'skills',
    component: () => import('../views/SkillsView.vue'),
  },
  {
    path: '/apps',
    name: 'apps',
    component: () => import('../views/AppsView.vue'),
  },
  {
    path: '/apps/:id/db',
    name: 'app-db',
    component: () => import('../views/DbAdminView.vue'),
  },
  {
    // 地址由 utils/openFolder.js 的 appLogsPath 拼，与路由表的一致性由 router/index.test.js 钉住
    path: '/apps/:id/logs',
    name: 'app-logs',
    component: () => import('../views/AppLogsView.vue'),
  },
  {
    // 地址由 utils/openFolder.js 的 workspaceFilesPath 拼，两处一致性由 router/index.test.js 钉住
    path: '/workspaces/:id/files',
    name: 'workspace-files',
    component: () => import('../views/WorkspaceFilesView.vue'),
  },
  {
    // 变更记录详情整页；地址同样收在 utils/openFolder.js 的 fileChangePath，与路由表钉成一条
    path: '/sessions/:sessionId/changes/:changeId',
    name: 'session-file-change',
    component: () => import('../views/FileChangeDetailView.vue'),
  },
  {
    // 记忆详情整页；地址收在 utils/openFolder.js 的 memoryDetailPath，与路由表对拍
    path: '/workspaces/:id/memory/:memoryId',
    name: 'workspace-memory-detail',
    component: () => import('../views/MemoryDetailView.vue'),
  },
  {
    path: '/store',
    name: 'store',
    component: () => import('../views/StoreView.vue'),
  },
  {
    // 商店管理（创始人）：上架生命周期/审批队列/分类总览；门禁在视图与后端双层
    path: '/store-admin',
    name: 'store-admin',
    component: () => import('../views/StoreAdminView.vue'),
  },
  {
    // 账号治理台（管理员）：封禁/解封、配额、邀请码、平台默认；门禁同样双层
    // （视图判 is_founder，app/api/admin.py 逐端点 require_admin）。
    path: '/admin',
    name: 'admin',
    component: () => import('../views/AdminView.vue'),
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

// 全局登录守卫（Ticket 002）：首次导航先查 me；未登录一律导向 /login，已登录不进 /login。
// pinia 在 main.js 先于 router 安装，守卫运行时 store 已可用。
router.beforeEach(async (to) => {
  if (to.meta.public) return true
  const auth = useAuthStore()
  if (!auth.loaded) await auth.fetchMe()
  if (!auth.user) return { path: '/login', query: to.fullPath === '/' ? {} : { next: to.fullPath } }
  return true
})

export default router
