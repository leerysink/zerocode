// @vitest-environment happy-dom
// 应用页「IM 群绑定」弹框（规格 2026-12-16 US-08/US-23）：列表恢复、添加载荷、删除。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { Comment, Text, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  api: {
    listImGroups: vi.fn(),
    addImGroup: vi.fn(),
    deleteImGroup: vi.fn(),
  },
  antd: { message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } },
}))
vi.mock('../api', () => mocks.api)
vi.mock('ant-design-vue', () => mocks.antd)

import ImGroupsModal from './ImGroupsModal.vue'

const ModalStub = {
  name: 'a-modal',
  props: ['open', 'title', 'width', 'centered', 'footer'],
  render() {
    if (!this.open) return null
    return h('div', { class: 'stub-modal' }, this.$slots.default?.())
  },
}

const TableStub = {
  name: 'a-table',
  props: ['dataSource', 'columns', 'loading', 'pagination', 'rowKey', 'size'],
  render() {
    const rows = (this.dataSource || []).map((record) => {
      const cells = (this.columns || []).map((col) => {
        let content = null
        if (this.$slots.bodyCell) {
          const vnodes = this.$slots.bodyCell({ column: col, record })
          const list = (Array.isArray(vnodes) ? vnodes : [vnodes]).flat()
          const meaningful = list.filter((n) => n && n.type !== Comment
            && !(n.type === Text && !String(n.children || '').trim()))
          if (meaningful.length) content = vnodes
        }
        return h('span', content ?? String(record[col.dataIndex] ?? ''))
      })
      return h('div', { class: 'stub-row' }, cells)
    })
    return h('div', { class: 'stub-table' }, rows)
  },
}

const InputStub = {
  name: 'a-input',
  props: ['value', 'placeholder'],
  emits: ['update:value'],
  render() {
    return h('input', {
      value: this.value,
      onInput: (e) => this.$emit('update:value', e.target.value),
    })
  },
}

const SelectStub = {
  name: 'a-select',
  props: ['value', 'options'],
  render() { return h('div', { class: 'stub-select' }, this.value) },
}

const ButtonStub = {
  name: 'a-button',
  props: ['loading', 'danger'],
  emits: ['click'],
  render() {
    return h('button', { onClick: (e) => this.$emit('click', e) }, this.$slots.default?.())
  },
}

const APP = { id: 7, name: '测试应用' }

function mountModal() {
  return mount(ImGroupsModal, {
    props: { app: APP, open: true },
    global: {
      stubs: {
        'a-modal': ModalStub,
        'a-table': TableStub,
        'a-input': InputStub,
        'a-select': SelectStub,
        'a-button': ButtonStub,
      },
    },
  })
}

beforeEach(() => {
  mocks.api.listImGroups.mockReset()
  mocks.api.addImGroup.mockReset()
  mocks.api.deleteImGroup.mockReset()
  mocks.api.listImGroups.mockResolvedValue({ data: { bindings: [
    { id: 1, channel: 'feishu', chat_id: 'oc_group1' },
  ] } })
  mocks.api.addImGroup.mockResolvedValue({ data: { id: 2, channel: 'feishu', chat_id: 'oc_group2' } })
  mocks.api.deleteImGroup.mockResolvedValue({ data: { ok: true } })
})

describe('ImGroupsModal', () => {
  it('打开时读取并展示群绑定列表（渠道中文化）', async () => {
    const w = mountModal()
    await flushPromises()
    expect(mocks.api.listImGroups).toHaveBeenCalledWith(7)
    const text = w.find('[data-test="im-groups-modal"]').text()
    expect(text).toContain('飞书')
    expect(text).toContain('oc_group1')
  })

  it('填群 ID 点添加 → 调 addImGroup 并重拉列表；空群 ID 不提交', async () => {
    const w = mountModal()
    await flushPromises()
    const input = w.find('[data-test="im-group-chat"]')
    await input.setValue('oc_group2')
    await w.find('[data-test="im-group-add"]').trigger('click')
    await flushPromises()
    expect(mocks.api.addImGroup).toHaveBeenCalledWith(7, { channel: 'feishu', chat_id: 'oc_group2' })
    expect(mocks.api.listImGroups).toHaveBeenCalledTimes(2)
    // 空群 ID：只提示，不调接口
    mocks.api.addImGroup.mockClear()
    await w.find('[data-test="im-group-add"]').trigger('click')
    await flushPromises()
    expect(mocks.api.addImGroup).not.toHaveBeenCalled()
  })

  it('点删除 → 调 deleteImGroup 并重拉列表', async () => {
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="im-group-del-1"]').trigger('click')
    await flushPromises()
    expect(mocks.api.deleteImGroup).toHaveBeenCalledWith(7, 1)
    expect(mocks.api.listImGroups).toHaveBeenCalledTimes(2)
  })
})
