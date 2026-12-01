// @vitest-environment happy-dom
// 工作台「下载」浮层（spec 2026-12-01）：打开才拉全树、勾选计数、0 项禁用、打包 emit 直链。
// a-tree/a-button 桩掉（真勾选联动在浏览器手测），钉的是状态流转与 URL 拼装。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { h, nextTick } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'

const treeMock = vi.fn()
vi.mock('../../api', () => ({ tree: (...args) => treeMock(...args) }))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

import WorkbenchDownload from './WorkbenchDownload.vue'

const TREE_FIXTURE = [
  { name: 'docs', path: 'docs', type: 'dir', children: [
    { name: 'guide.md', path: 'docs/guide.md', type: 'file' },
  ] },
  { name: 'nginx.conf', path: 'nginx.conf', type: 'file' },
]

const ButtonStub = {
  name: 'a-button',
  emits: ['click'],
  render() {
    return h('button', { class: 'stub-btn', onClick: (e) => this.$emit('click', e) },
      this.$slots.default ? this.$slots.default() : [])
  },
}
const TreeStub = {
  name: 'a-tree',
  props: {
    treeData: { type: Array, default: () => [] },
    checkedKeys: { type: Array, default: () => [] },
  },
  emits: ['check'],
  render() {
    return h('div', { class: 'stub-a-tree' }, JSON.stringify(this.treeData))
  },
}
const slotDiv = (name) => ({
  name,
  render() {
    return h('div', { class: `stub-${name}` }, this.$slots.default ? this.$slots.default() : [])
  },
})
const STUBS = {
  'a-button': ButtonStub,
  'a-tree': TreeStub,
  'a-spin': slotDiv('a-spin'),
  'a-empty': slotDiv('a-empty'),
}

const mountDl = () => mount(WorkbenchDownload, {
  props: { workspaceId: 7 },
  global: { stubs: STUBS },
})

beforeEach(() => {
  treeMock.mockReset()
  treeMock.mockResolvedValue({ data: TREE_FIXTURE })
})

describe('WorkbenchDownload', () => {
  it('点「下载」才拉全树；节点 key 统一正斜杠后渲染进浮层', async () => {
    const w = mountDl()
    expect(treeMock).not.toHaveBeenCalled()

    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()

    expect(treeMock).toHaveBeenCalledWith(7)
    expect(w.find('.stub-a-tree').text()).toContain('docs/guide.md')
  })

  it('勾选计数、0 项禁用；点「打包下载」emit 直链并收起浮层', async () => {
    const w = mountDl()
    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()

    expect(w.find('.zc-wbd-export').attributes('disabled')).toBeDefined()
    expect(w.find('.zc-wbd-count').text()).toContain('已选 0 项')

    w.findComponent({ name: 'a-tree' }).vm.$emit('check', ['docs', 'nginx.conf'], { halfCheckedKeys: [] })
    await nextTick()
    expect(w.find('.zc-wbd-count').text()).toContain('已选 2 项')
    expect(w.find('.zc-wbd-export').attributes('disabled')).toBeUndefined()

    await w.find('.zc-wbd-export').trigger('click')
    expect(w.emitted('download')[0])
      .toEqual(['/api/fs/zip?workspace_id=7&path=docs&path=nginx.conf'])
    expect(w.find('.zc-wbd-panel').exists()).toBe(false)
  })

  it('拉树失败在浮层内报错并可重试，不弹全局错误', async () => {
    treeMock.mockRejectedValueOnce({ response: { data: { detail: '目录加载失败' } } })
    const w = mountDl()
    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()

    expect(w.find('.zc-wbd-err').text()).toContain('目录加载失败')

    await w.find('.zc-wbd-retry').trigger('click')
    await flushPromises()
    expect(w.find('.stub-a-tree').exists()).toBe(true)
  })

  it('再点「下载」按钮收起浮层（toggle）', async () => {
    const w = mountDl()
    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()
    expect(w.find('.zc-wbd-panel').exists()).toBe(true)

    await w.find('.zc-wbd-trigger').trigger('click')
    expect(w.find('.zc-wbd-panel').exists()).toBe(false)
  })

  it('重拉树后已消失的节点从勾选集剔除，不让陈旧路径计入导出', async () => {
    const w = mountDl()
    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()
    w.findComponent({ name: 'a-tree' }).vm.$emit('check', ['docs', 'nginx.conf'], { halfCheckedKeys: [] })
    await nextTick()
    expect(w.find('.zc-wbd-count').text()).toContain('已选 2 项')

    // 关闭期间 nginx.conf 被删：重开重拉树，勾选集只保留仍存在的路径
    treeMock.mockResolvedValueOnce({ data: [TREE_FIXTURE[0]] })
    await w.find('.zc-wbd-trigger').trigger('click') // 收起
    await w.find('.zc-wbd-trigger').trigger('click') // 重开触发重拉
    await flushPromises()

    expect(w.find('.zc-wbd-count').text()).toContain('已选 1 项')
    await w.find('.zc-wbd-export').trigger('click')
    expect(w.emitted('download')[0]).toEqual(['/api/fs/zip?workspace_id=7&path=docs'])
  })

  it('切换工作区后勾选集清空、浮层关闭', async () => {
    const w = mountDl()
    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()
    w.findComponent({ name: 'a-tree' }).vm.$emit('check', ['docs'], { halfCheckedKeys: [] })
    await nextTick()

    await w.setProps({ workspaceId: 9 })
    await w.find('.zc-wbd-trigger').trigger('click')
    await flushPromises()

    expect(treeMock).toHaveBeenLastCalledWith(9)
    expect(w.find('.zc-wbd-count').text()).toContain('已选 0 项')
  })
})
