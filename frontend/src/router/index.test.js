// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
vi.mock('../stores/auth', () => ({ useAuthStore: () => ({ loaded: true, user: { id: 1 }, fetchMe: vi.fn() }) }))
import { appLogsPath, fileChangePath, memoryDetailPath, workspaceFilesPath } from '../utils/openFolder'
import router from './index'

describe('router', () => {
  it('注册了应用 DB 操作台路由', () => {
    const hit = router.options.routes.find((r) => r.path === '/apps/:id/db')
    expect(hit).toBeTruthy()
    expect(hit.name).toBe('app-db')
  })

  it('注册了应用运行日志整页路由', () => {
    const hit = router.options.routes.find((r) => r.name === 'app-logs')
    expect(hit).toBeTruthy()
    expect(hit.path).toBe('/apps/:id/logs')
  })

  it('运行日志入口地址与路由表对得上（prod 段带 env 查询）', () => {
    const hit = router.options.routes.find((r) => r.name === 'app-logs')
    expect(hit.path.replace(':id', '12')).toBe(appLogsPath(12))
    expect(appLogsPath(12, 'prod')).toBe('/apps/12/logs?env=prod')
  })

  it('注册了工作区文件管理器整页路由', () => {
    const hit = router.options.routes.find((r) => r.name === 'workspace-files')
    expect(hit).toBeTruthy()
    expect(hit.path).toBe('/workspaces/:id/files')
  })

  it('入口拼接的地址与路由表对得上（两处各写一份时改一边不会静默断链）', () => {
    const hit = router.options.routes.find((r) => r.name === 'workspace-files')
    expect(hit.path.replace(':id', '123')).toBe(workspaceFilesPath(123))
  })

  it('注册了变更记录详情整页路由', () => {
    const hit = router.options.routes.find((r) => r.name === 'session-file-change')
    expect(hit).toBeTruthy()
    expect(hit.path).toBe('/sessions/:sessionId/changes/:changeId')
  })

  it('变更详情的入口地址与路由表对得上', () => {
    const hit = router.options.routes.find((r) => r.name === 'session-file-change')
    expect(hit.path.replace(':sessionId', '12').replace(':changeId', '345')).toBe(fileChangePath(12, 345))
  })

  it('注册了记忆详情整页路由', () => {
    const hit = router.options.routes.find((r) => r.name === 'workspace-memory-detail')
    expect(hit).toBeTruthy()
    expect(hit.path).toBe('/workspaces/:id/memory/:memoryId')
  })

  it('记忆详情的入口地址与路由表对得上', () => {
    const hit = router.options.routes.find((r) => r.name === 'workspace-memory-detail')
    expect(hit.path.replace(':id', '933').replace(':memoryId', '12')).toBe(memoryDetailPath(933, 12))
  })

  it('技能是一级页：路由挂在 /skills，不再嵌在设置下', () => {
    const hit = router.options.routes.find((r) => r.name === 'skills')
    expect(hit).toBeTruthy()
    // 嵌在 /settings 下时窄栏「设置」会跟着一起高亮：router-link-active 是父路径包含匹配
    expect(hit.path).toBe('/skills')
  })

  it('注册了商店管理整页路由（创始人门禁在视图与后端）', () => {
    const hit = router.options.routes.find((r) => r.name === 'store-admin')
    expect(hit).toBeTruthy()
    expect(hit.path).toBe('/store-admin')
  })
})
