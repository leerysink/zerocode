// @vitest-environment happy-dom
// 创作首页：未选会话的中栏替代页。数据全部来自 chat store（apps + sessionsByWs），不发请求。
import { describe, it, expect, vi, afterEach } from 'vitest'
import { h } from 'vue'
import { mount, enableAutoUnmount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api', () => ({
  listWorkspaces: vi.fn().mockResolvedValue({ data: [] }),
  getMessages: vi.fn(), getSessionDetail: vi.fn(), listModels: vi.fn(),
  patchSessionModel: vi.fn(), wsUrl: vi.fn(() => 'ws://test'),
  fetchAttachmentBlob: vi.fn(), uploadAttachment: vi.fn(),
}))

import ChatHome from './ChatHome.vue'
import { useChatStore } from '../stores/chat'

enableAutoUnmount(afterEach)

const RouterLinkStub = {
  name: 'router-link',
  props: ['to'],
  render() {
    return h('a', { class: 'stub-link', href: this.to, 'data-to': this.to },
      this.$slots.default ? this.$slots.default() : [])
  },
}
const STUBS = { 'router-link': RouterLinkStub }

const year = new Date().getFullYear()
const stamp = (m, d) => `${year}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}T10:00:00`

const APPS = [
  {
    id: 1, workspace_id: 10, name: '来料登记', created_at: stamp(1, 10), updated_at: stamp(11, 21),
    current_version: 'v1', status_dev: 'stopped', status_prod: 'stopped',
  },
  {
    id: 2, workspace_id: 20, name: '客户看板', created_at: stamp(3, 5), updated_at: stamp(10, 1),
    current_version: null, status_dev: 'running', status_prod: 'stopped',
  },
]
const SESSIONS = {
  10: [
    { id: 101, workspace_id: 10, title: '修导入', created_at: stamp(2, 10), updated_at: stamp(11, 20) },
    { id: 102, workspace_id: 10, title: '加导出', created_at: stamp(2, 10), updated_at: stamp(11, 21) },
  ],
  20: [
    { id: 201, workspace_id: 20, title: '画图表', created_at: stamp(4, 1), updated_at: stamp(11, 19) },
  ],
}
// 共享应用里的会话不属于首页统计（不在 store.apps / 自有会话里）
const SHARED_SESSIONS = {
  30: [{ id: 999, workspace_id: 30, title: '别人的会话', created_at: stamp(2, 1), updated_at: stamp(11, 25) }],
}

function mountHome({ apps = [], sessionsByWs = {} } = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useChatStore()
  store.apps = apps
  store.sessionsByWs = { ...sessionsByWs }
  const wrapper = mount(ChatHome, { global: { plugins: [pinia], stubs: STUBS } })
  return { wrapper, store }
}

describe('ChatHome 头部与活动热力图', () => {
  it('渲染品牌插画、主标题与副标题', () => {
    const { wrapper } = mountHome()
    expect(wrapper.find('.zc-home-art svg').exists()).toBe(true)
    expect(wrapper.find('.zc-home-title').text()).toBe('把想法变成应用')
    expect(wrapper.find('.zc-home-sub').text()).toBe('在 zerocode，用一句话描述你的应用')
  })

  it('默认「会话」页签：摘要与会话热力图格子按当年会话计数', () => {
    const { wrapper } = mountHome({ apps: APPS, sessionsByWs: { ...SESSIONS, ...SHARED_SESSIONS } })

    expect(wrapper.find('[data-test="home-summary"]').text()).toBe('今年共 3 个会话')
    // 2-10 同一天两条；4-01 一条；共享会话不参与
    const hot = wrapper.find(`[title="${year}-02-10 · 2 个会话"]`)
    expect(hot.exists()).toBe(true)
    expect(hot.classes()).toContain('is-l4')
    const one = wrapper.find(`[title="${year}-04-01 · 1 个会话"]`)
    expect(one.exists()).toBe(true)
    expect(one.classes()).toContain('is-l2')
    expect(wrapper.find(`[title="${year}-11-25 · 1 个会话"]`).exists()).toBe(false)
    expect(wrapper.find('.zc-home-cell').exists()).toBe(true)
    // 网格按 7 行铺满整年（至少 52 列）
    expect(wrapper.findAll('.zc-home-heat .zc-home-cell').length % 7).toBe(0)
    expect(wrapper.findAll('.zc-home-heat .zc-home-cell').length).toBeGreaterThanOrEqual(52 * 7)
    expect(wrapper.find('[data-test="home-hint"]').text()).toContain('当天新建的会话越多')
  })

  it('切到「应用」页签：摘要、格子与说明换成当年创建应用', async () => {
    const { wrapper } = mountHome({ apps: APPS, sessionsByWs: SESSIONS })

    await wrapper.find('[data-test="home-tab-apps"]').trigger('click')

    expect(wrapper.find('[data-test="home-tab-apps"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.find('[data-test="home-summary"]').text()).toBe('今年创建 2 个应用 · 累计已发布 1 个')
    expect(wrapper.find(`[title="${year}-01-10 · 1 个应用"]`).exists()).toBe(true)
    expect(wrapper.find(`[title="${year}-03-05 · 1 个应用"]`).exists()).toBe(true)
    expect(wrapper.find('[data-test="home-hint"]').text()).toContain('当天创建的应用越多')

    await wrapper.find('[data-test="home-tab-sessions"]').trigger('click')
    expect(wrapper.find('[data-test="home-summary"]').text()).toBe('今年共 3 个会话')
  })

  it('月份标签 1月…12月', () => {
    const { wrapper } = mountHome()
    const labels = wrapper.findAll('.zc-home-month').map((n) => n.text())
    expect(labels).toEqual(['1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月'])
  })
})

describe('最近会话与我的应用', () => {
  it('最近会话按更新时间倒序，点击直接打开对应会话与工作区', async () => {
    const { wrapper, store } = mountHome({ apps: APPS, sessionsByWs: { ...SESSIONS, ...SHARED_SESSIONS } })
    const spy = vi.spyOn(store, 'openSession').mockResolvedValue(undefined)

    const rows = wrapper.findAll('.zc-home-session')
    expect(rows.map((r) => r.find('.zc-home-session-title').text())).toEqual(['加导出', '修导入', '画图表'])
    expect(rows[0].find('.zc-home-session-app').text()).toBe('来料登记')
    // 共享会话不进首页最近列表
    expect(wrapper.text()).not.toContain('别人的会话')

    await rows[0].trigger('click')
    expect(spy).toHaveBeenCalledWith(102, 10)
  })

  it('最近会话最多 5 条', () => {
    const many = Array.from({ length: 8 }, (_, i) => ({
      id: 500 + i, workspace_id: 10, title: `会话${i}`,
      created_at: stamp(1, 1), updated_at: stamp(5, 1 + i),
    }))
    const { wrapper } = mountHome({
      apps: [{ id: 1, workspace_id: 10, name: '来料登记', created_at: stamp(1, 1), updated_at: stamp(1, 1) }],
      sessionsByWs: { 10: many },
    })
    expect(wrapper.findAll('.zc-home-session')).toHaveLength(5)
    expect(wrapper.findAll('.zc-home-session-title')[0].text()).toBe('会话7')
  })

  it('我的应用：按更新时间倒序，展示状态胶囊并链接到 /apps', () => {
    const { wrapper } = mountHome({ apps: APPS, sessionsByWs: SESSIONS })

    const rows = wrapper.findAll('.zc-home-app')
    expect(rows.map((r) => r.find('.zc-home-app-name').text())).toEqual(['来料登记', '客户看板'])
    expect(rows[0].find('.zc-home-app-status').text()).toBe('已发布')
    expect(rows[0].attributes('href')).toBe('/apps')
    expect(rows[1].find('.zc-home-app-status').text()).toBe('预览中')
    expect(rows[1].find('.zc-home-app-status').classes()).toContain('is-primary')
    expect(wrapper.find('.zc-home-more').attributes('data-to')).toBe('/apps')
  })

  it('有应用但没有会话：最近会话给左侧新建提示，我的应用照常显示', () => {
    const { wrapper } = mountHome({
      apps: [{ id: 1, workspace_id: 10, name: '来料登记', created_at: stamp(1, 1), updated_at: stamp(1, 1) }],
    })
    expect(wrapper.findAll('.zc-home-session')).toHaveLength(0)
    expect(wrapper.find('[data-test="home-recent"]').text()).toContain('＋ 新会话')
    expect(wrapper.findAll('.zc-home-app')).toHaveLength(1)
  })
})

describe('空状态', () => {
  it('没有自有应用：不出两列，给去应用页新建的引导', () => {
    const { wrapper } = mountHome({ sessionsByWs: SHARED_SESSIONS })

    expect(wrapper.find('[data-test="home-recent"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="home-apps"]').exists()).toBe(false)
    const start = wrapper.find('[data-test="home-no-apps"]')
    expect(start.exists()).toBe(true)
    expect(start.text()).toContain('还没有应用')
    expect(start.find('a').attributes('data-to')).toBe('/apps')
  })

  it('今年无会话：摘要为 0，底栏提示去左侧新建', () => {
    const { wrapper } = mountHome()
    expect(wrapper.find('[data-test="home-summary"]').text()).toBe('今年共 0 个会话')
    expect(wrapper.find('[data-test="home-hint"]').text()).toContain('今年还没有会话')
  })

  it('应用页签今年无新增：摘要 0 个，底栏提示去应用页创建', async () => {
    const { wrapper } = mountHome({
      // 应用创建于去年：当年热力图为 0，但应用本身计数与状态仍保留
      apps: [{ id: 1, workspace_id: 10, name: '老应用', created_at: `${year - 1}-06-01T10:00:00`, updated_at: stamp(1, 2), current_version: 'v1' }],
    })
    await wrapper.find('[data-test="home-tab-apps"]').trigger('click')
    expect(wrapper.find('[data-test="home-summary"]').text()).toBe('今年创建 0 个应用 · 累计已发布 1 个')
    expect(wrapper.find('[data-test="home-hint"]').text()).toContain('今年还没有创建应用')
  })
})
