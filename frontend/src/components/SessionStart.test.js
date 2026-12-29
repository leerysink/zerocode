// @vitest-environment happy-dom
// 会话起始页：已选会话但还没消息时的中栏。展示应用上下文与示例提问卡；
// 点击只把提问写入 store.draftRequest 交给 ChatInput 填入，不自动发送。
import { describe, it, expect, vi, afterEach } from 'vitest'
import { mount, enableAutoUnmount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api', () => ({
  listWorkspaces: vi.fn().mockResolvedValue({ data: [] }),
  getMessages: vi.fn(), getSessionDetail: vi.fn(), listModels: vi.fn(),
  patchSessionModel: vi.fn(), wsUrl: vi.fn(() => 'ws://test'),
  fetchAttachmentBlob: vi.fn(), uploadAttachment: vi.fn(),
}))

import SessionStart from './SessionStart.vue'
import { useChatStore } from '../stores/chat'

enableAutoUnmount(afterEach)

const APP = {
  id: 7, workspace_id: 1, name: '测试应用', stack: 'vue3-fastapi', scale: 'small',
  status_dev: 'running', status_prod: 'stopped', current_version: null,
}

function mountStart({
  apps = [APP],
  workspaces = [{ id: 1, name: '测试应用', role: 'owner' }],
  currentWorkspaceId = 1,
  currentSessionId = 15,
  currentSessionAccess = null,
} = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useChatStore()
  store.apps = apps
  store.workspaces = workspaces
  store.currentWorkspaceId = currentWorkspaceId
  store.currentSessionId = currentSessionId
  store.currentSessionAccess = currentSessionAccess
  const wrapper = mount(SessionStart, { global: { plugins: [pinia] } })
  return { wrapper, store }
}

describe('会话起始页：上下文', () => {
  it('展示应用首字图标、标题、副标题与应用上下文胶囊', () => {
    const { wrapper } = mountStart()

    expect(wrapper.find('.zc-start-badge').text()).toBe('测')
    expect(wrapper.find('.zc-start-title').text()).toBe('开始你的第一句话吧')
    expect(wrapper.find('.zc-start-sub').text()).toContain('测试应用')
    const ctx = wrapper.find('[data-test="start-context"]')
    expect(ctx.text()).toContain('测试应用')
    expect(ctx.text()).toContain('小型 · vue3-fastapi')
    expect(ctx.find('.zc-start-status').text()).toBe('预览中')
    expect(ctx.find('.zc-start-status').classes()).toContain('is-primary')
  })

  it('已发布应用的状态胶囊走成功色', () => {
    const { wrapper } = mountStart({
      apps: [{ ...APP, status_dev: 'stopped', current_version: 'v1' }],
    })
    expect(wrapper.find('.zc-start-status').text()).toBe('已发布')
    expect(wrapper.find('.zc-start-status').classes()).toContain('is-success')
  })

  it('找不到自有应用时退回工作区名，不渲染栈与状态胶囊', () => {
    const { wrapper } = mountStart({
      apps: [],
      workspaces: [{ id: 1, name: '旧工作区', role: 'owner' }],
    })
    expect(wrapper.find('.zc-start-title').text()).toBe('开始你的第一句话吧')
    expect(wrapper.find('[data-test="start-context"]').text()).toContain('旧工作区')
    expect(wrapper.find('.zc-start-status').exists()).toBe(false)
    expect(wrapper.find('.zc-start-badge').text()).toBe('旧')
  })

  it('既没有应用也没有工作区时仍显示通用起始页', () => {
    const { wrapper } = mountStart({ apps: [], workspaces: [], currentWorkspaceId: null })
    expect(wrapper.find('.zc-start-title').text()).toBe('开始你的第一句话吧')
    expect(wrapper.find('[data-test="start-context"]').exists()).toBe(false)
    expect(wrapper.find('.zc-start-badge .anticon').exists()).toBe(true)
  })
})

describe('会话起始页：示例提问卡', () => {
  it('展示 4 张示例提问卡与输入小提示', () => {
    const { wrapper } = mountStart()
    const cards = wrapper.findAll('.zc-start-card')
    expect(cards).toHaveLength(4)
    expect(cards.map((c) => c.find('.zc-start-card-title').text()))
      .toEqual(['先熟悉一下', '加个功能', '修修样式', '准备发布'])
    for (const card of cards) {
      expect(card.find('.zc-start-card-prompt').text().length).toBeGreaterThan(5)
    }
    const tips = wrapper.find('.zc-start-tips').text()
    expect(tips).toContain('@')
    expect(tips).toContain('粘贴图片')
    expect(tips).toContain('Enter 发送')
  })

  it('点击卡片只把对应提问写入 draftRequest，不产生消息', async () => {
    const { wrapper, store } = mountStart()
    const cards = wrapper.findAll('.zc-start-card')
    const prompt1 = cards[0].find('.zc-start-card-prompt').text()
    const prompt2 = cards[1].find('.zc-start-card-prompt').text()

    await cards[0].trigger('click')
    expect(store.draftRequest).toMatchObject({ text: prompt1 })
    expect(store.messages).toHaveLength(0)
    expect(store.running).toBe(false)

    // 再点另一张：换成新的请求对象（即使文本相同也会触发下一次消费）
    const first = store.draftRequest
    await cards[1].trigger('click')
    expect(store.draftRequest).toMatchObject({ text: prompt2 })
    expect(store.draftRequest).not.toBe(first)
  })
})

describe('会话起始页：只读旁观', () => {
  it('access=watch（被共享者看所有者会话）看到等待提示，不渲染示例提问卡与小提示', () => {
    const { wrapper } = mountStart({
      apps: [],
      workspaces: [{ id: 1, name: '测试应用', role: 'collaborator' }],
      currentSessionAccess: 'watch',
    })
    expect(wrapper.find('.zc-start-title').text()).toBe('等待所有者开始对话')
    expect(wrapper.find('.zc-start-sub').text()).toContain('只读旁观')
    expect(wrapper.find('.zc-start-card').exists()).toBe(false)
    expect(wrapper.find('.zc-start-tips').exists()).toBe(false)
    expect(wrapper.find('[data-test="start-context"]').text()).toContain('测试应用')
  })

  it('被共享者看自己的独立会话（access=full）：正常起始页与示例卡', () => {
    const { wrapper } = mountStart({
      apps: [],
      workspaces: [{ id: 1, name: '共享应用', role: 'collaborator' }],
      currentSessionAccess: 'full',
    })
    expect(wrapper.find('.zc-start-title').text()).toBe('开始你的第一句话吧')
    expect(wrapper.findAll('.zc-start-card')).toHaveLength(4)
  })
})
