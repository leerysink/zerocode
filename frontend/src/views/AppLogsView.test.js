// @vitest-environment happy-dom
// 运行日志整页（新标签 /apps/:id/logs）：地址 → 面板接线，面板内部行为在 DeployLogPanel.test.js。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  api: { getApp: vi.fn() },
  route: { params: { id: '7' }, query: {} },
}))
vi.mock('../api', () => mocks.api)
vi.mock('vue-router', () => ({ useRoute: () => mocks.route }))

import AppLogsView from './AppLogsView.vue'

const PanelStub = {
  name: 'DeployLogPanel',
  props: ['appId', 'appName', 'active', 'env'],
  render() {
    return h('div', {
      class: 'stub-logs',
      'data-app-id': String(this.appId),
      'data-active': String(this.active),
      'data-env': String(this.env),
    })
  },
}

const mountView = () =>
  mount(AppLogsView, { global: { stubs: { DeployLogPanel: PanelStub } } })

beforeEach(() => {
  mocks.route.params = { id: '7' }
  mocks.route.query = {}
  mocks.api.getApp.mockReset().mockResolvedValue({ data: { id: 7, name: '甲应用' } })
})

describe('AppLogsView', () => {
  it('按地址里的应用 id 挂日志面板，默认落 dev 段', async () => {
    const w = mountView()
    await flushPromises()
    const panel = w.find('.stub-logs')
    expect(panel.exists()).toBe(true)
    expect(panel.attributes('data-app-id')).toBe('7')
    expect(panel.attributes('data-active')).toBe('true')
    expect(panel.attributes('data-env')).toBe('dev')
    expect(w.find('.zc-logs-head').text()).toContain('甲应用')
  })

  it('?env=prod 直达 prod 段（prod 启停失败提示里的「查看日志」）', async () => {
    mocks.route.query = { env: 'prod' }
    const w = mountView()
    await flushPromises()
    expect(w.find('.stub-logs').attributes('data-env')).toBe('prod')
  })

  it('非法 env 落回 dev 段，不把面板打到未知环境', async () => {
    for (const env of ['staging', '', 'PROD', undefined, null]) {
      mocks.route.query = { env }
      const w = mountView()
      await flushPromises()
      expect(w.find('.stub-logs').attributes('data-env')).toBe('dev')
    }
  })

  it('重复 env 参数取第一个（手改地址 ?env=prod&env=dev）', async () => {
    mocks.route.query = { env: ['prod', 'dev'] }
    const w = mountView()
    await flushPromises()
    expect(w.find('.stub-logs').attributes('data-env')).toBe('prod')
  })

  it('应用名拉不到时标题退回应用 id，面板照常挂载', async () => {
    mocks.api.getApp.mockRejectedValue(new Error('boom'))
    const w = mountView()
    await flushPromises()
    expect(w.find('.zc-logs-head').text()).toContain('7')
    expect(w.find('.stub-logs').exists()).toBe(true)
  })
})
