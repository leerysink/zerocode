// @vitest-environment happy-dom
import { describe, it, expect, afterEach } from 'vitest'
import { h } from 'vue'
import { mount, enableAutoUnmount } from '@vue/test-utils'
import ProcessGroup from './ProcessGroup.vue'

enableAutoUnmount(afterEach)

const ITEMS = [
  { i: 2, m: { role: 'assistant', reasoning: '先想一下', content: '' } },
  { i: 3, m: { role: 'tool', name: 'list_dir', args: { path: '' } } },
  { i: 4, m: { role: 'tool', name: 'read_file', args: { path: 'a.txt' } } },
]
const ToolStub = {
  name: 'ToolCallBlock',
  props: ['msg', 'sessionId'],
  render() { return h('div', { class: 'stub-tool' }, this.msg.name) },
}
const STUBS = { ToolCallBlock: ToolStub }

const mountGroup = (props = {}) => mount(ProcessGroup, {
  props: { items: ITEMS, summary: '思考 · 2 个工具', live: false, sessionId: 9, ...props },
  global: { stubs: STUBS },
})

describe('ProcessGroup', () => {
  it('历史组默认折叠：摘要只给计数，点击展开后才显示原文', async () => {
    const w = mountGroup()
    const head = w.find('.zc-process-head')
    expect(head.text()).toBe('思考 · 2 个工具')
    expect(head.attributes('aria-expanded')).toBe('false')
    expect(w.find('.zc-process-body').attributes('style')).toContain('display: none')
    expect(w.findComponent({ name: 'ThinkingBlock' }).exists()).toBe(true)
    expect(w.findAll('.stub-tool').map((n) => n.text())).toEqual(['list_dir', 'read_file'])

    await head.trigger('click')
    expect(head.attributes('aria-expanded')).toBe('true')
    expect(w.find('.zc-process-body').attributes('style') || '').not.toContain('display: none')
  })

  it('运行中的最后一组默认展开；点击可收起；运行结束回到默认折叠', async () => {
    const w = mountGroup({ live: true })
    const head = w.find('.zc-process-head')
    expect(head.attributes('aria-expanded')).toBe('true')
    expect(w.find('.zc-process-body').attributes('style') || '').not.toContain('display: none')

    await head.trigger('click')
    expect(head.attributes('aria-expanded')).toBe('false')

    await w.setProps({ live: false })
    expect(head.attributes('aria-expanded')).toBe('false')
  })

  it('工具行带当前会话 id（内联 diff 跳转要用）', () => {
    const w = mountGroup()
    expect(w.findComponent(ToolStub).props('sessionId')).toBe(9)
  })

  it('思考行沿用 reasoning_open 作为单块初值', () => {
    const w = mountGroup({
      items: [{ i: 1, m: { role: 'assistant', reasoning: '想', content: '', reasoning_open: true } }],
      summary: '思考',
      live: true,
    })
    expect(w.findComponent({ name: 'ThinkingBlock' }).props('open')).toBe(true)
  })
})
