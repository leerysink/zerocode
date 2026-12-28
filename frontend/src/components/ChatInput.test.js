// @vitest-environment happy-dom
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

// chat store 会从 '../api' 取一批命名导出：mock 工厂必须把它们都补上，
// 否则 vitest 在解析 store 模块时直接报「No export defined on mock」。
vi.mock('../api', () => ({
  tree: vi.fn().mockResolvedValue({ data: [] }),
  listModels: vi.fn().mockResolvedValue({ data: [] }),
  getMessages: vi.fn(),
  getSessionDetail: vi.fn(),
  listWorkspaces: vi.fn(),
  patchSessionModel: vi.fn(),
  fetchAttachmentBlob: vi.fn(),
  uploadAttachment: vi.fn(),
  wsUrl: vi.fn(() => 'ws://t'),
}))

// vi.hoisted 先于 import 执行，此时拿不到 Vue 的 ref/computed：
// 先占位一个空对象，再在 mock 工厂里（模块加载时）填充真实响应式引用。
const attState = vi.hoisted(() => ({}))
vi.mock('../composables/useImageAttachments', async () => {
  const { ref, computed } = await import('vue')
  attState.items = ref([])
  attState.error = ref('')
  attState.addFiles = vi.fn()
  attState.remove = vi.fn()
  attState.retry = vi.fn()
  attState.clear = vi.fn()
  attState.mergeRejected = vi.fn()
  return {
    useImageAttachments: () => ({
      items: attState.items,
      error: attState.error,
      count: computed(() => attState.items.value.length),
      imageCount: computed(() => attState.items.value.filter((i) => i.kind !== 'file').length),
      fileCount: computed(() => attState.items.value.filter((i) => i.kind === 'file').length),
      uploading: computed(() => attState.items.value.some((i) => i.status === 'uploading')),
      hasFailed: computed(() => attState.items.value.some((i) => i.status === 'failed')),
      addFiles: attState.addFiles,
      remove: attState.remove,
      retry: attState.retry,
      clear: attState.clear,
      readyItems: () => attState.items.value.filter((i) => i.status === 'ready'),
      mergeRejected: attState.mergeRejected,
    }),
  }
})

import ChatInput from './ChatInput.vue'
import { useChatStore } from '../stores/chat'

const ButtonStub = {
  name: 'a-button',
  props: ['disabled', 'loading'],
  render() {
    return h('button', {
      class: ['stub-btn', { 'is-disabled': !!this.disabled }],
      disabled: !!this.disabled,
      onClick: (e) => this.$emit('click', e),
    }, this.$slots.default ? this.$slots.default() : [])
  },
}
const TextareaStub = {
  name: 'a-textarea',
  props: ['value'],
  emits: ['update:value'],
  render() {
    return h('textarea', {
      value: this.value,
      onInput: (e) => this.$emit('update:value', e.target.value),
    })
  },
}

function mountInput() {
  setActivePinia(createPinia())
  return mount(ChatInput, {
    props: { running: false },
    global: {
      stubs: {
        'a-button': ButtonStub, 'a-textarea': TextareaStub,
        'a-select': true, 'a-select-option': true, 'a-spin': true,
        ChatAppActions: true, 'chat-app-actions': true,
      },
    },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  attState.items.value = []
  attState.error.value = ''
})

it('粘贴图片调用 addFiles', async () => {
  const w = mountInput()
  const f = new File(['x'], 'a.png', { type: 'image/png' })
  await w.find('.zc-input').trigger('paste', {
    clipboardData: { files: [f], types: ['Files'] },
  })
  expect(attState.addFiles).toHaveBeenCalledWith([f])
})

it('纯文字粘贴不拦截图片入口', async () => {
  const w = mountInput()
  await w.find('.zc-input').trigger('paste', {
    clipboardData: { files: [], types: ['text/plain'] },
  })
  expect(attState.addFiles).not.toHaveBeenCalled()
})

it('上传中或非视觉模型带附件时发送按钮禁用', async () => {
  const w = mountInput()
  attState.items.value = [{ key: 'a', status: 'uploading' }]
  await nextTick()
  expect(w.find('.zc-send-btn').attributes('disabled')).toBeDefined()

  attState.items.value = [{ key: 'b', status: 'ready', id: 1, url: '/api/attachments/1' }]
  await nextTick()
  expect(w.find('.zc-send-btn').attributes('disabled')).toBeDefined()
  expect(w.text()).toContain('当前模型不支持图片输入')
})

it('文件附件不受视觉门禁限制，且渲染文件卡', async () => {
  const w = mountInput()
  useChatStore().visionSupported = false
  attState.items.value = [{
    key: 'f', status: 'ready', id: 9, kind: 'file',
    filename: '需求.docx', size_bytes: 2048, url: '/api/attachments/9',
  }]
  await nextTick()
  expect(w.find('.zc-send-btn').attributes('disabled')).toBeUndefined()
  expect(w.text()).not.toContain('当前模型不支持图片输入')
  expect(w.find('.zc-attach-item.is-file').exists()).toBe(true)
  expect(w.find('.zc-file-ext').text()).toBe('docx')
  expect(w.find('.zc-file-name').text()).toBe('需求.docx')
  expect(w.find('.zc-attach-count').text()).toContain('图片 0/4')
  expect(w.find('.zc-attach-count').text()).toContain('文件 1/4')
})

it('图片附件在非视觉模型下仍被拦（分档不互相豁免）', async () => {
  const w = mountInput()
  useChatStore().visionSupported = false
  attState.items.value = [{ key: 'i', status: 'ready', id: 8, kind: 'image', url: '/api/attachments/8' }]
  await nextTick()
  expect(w.find('.zc-send-btn').attributes('disabled')).toBeDefined()
  expect(w.find('.zc-attach-item').classes()).toContain('is-image')
})

it('两档都计满才禁用回形针按钮', async () => {
  const w = mountInput()
  attState.items.value = [
    ...Array.from({ length: 4 }, (_, i) => ({ key: `i${i}`, status: 'ready', kind: 'image', id: i })),
    ...Array.from({ length: 3 }, (_, i) => ({ key: `f${i}`, status: 'ready', kind: 'file', id: 100 + i })),
  ]
  await nextTick()
  expect(w.find('.zc-attach-btn').classes()).not.toContain('is-disabled')
  attState.items.value = [
    ...Array.from({ length: 4 }, (_, i) => ({ key: `i${i}`, status: 'ready', kind: 'image', id: i })),
    ...Array.from({ length: 4 }, (_, i) => ({ key: `f${i}`, status: 'ready', kind: 'file', id: 100 + i })),
  ]
  await nextTick()
  expect(w.find('.zc-attach-btn').classes()).toContain('is-disabled')
})

it('发送成功清空文字与附件，失败保留', async () => {
  const w = mountInput()
  const store = useChatStore()
  store.visionSupported = true
  attState.items.value = [{ key: 'b', status: 'ready', id: 1, url: '/api/attachments/1' }]
  await w.find('textarea').setValue('看图')
  const send = vi.spyOn(store, 'send').mockReturnValue(true)
  await w.find('.zc-send-btn').trigger('click')
  expect(send).toHaveBeenCalledWith({
    text: '看图',
    attachments: [{ key: 'b', status: 'ready', id: 1, url: '/api/attachments/1' }],
  })
  expect(w.find('textarea').element.value).toBe('')
  expect(attState.clear).toHaveBeenCalled()

  await w.find('textarea').setValue('再看')
  send.mockReturnValue(false)
  await w.find('.zc-send-btn').trigger('click')
  expect(w.find('textarea').element.value).toBe('再看')
})

it('切换会话清空附件、保留文字', async () => {
  const w = mountInput()
  await w.find('textarea').setValue('保留我')
  useChatStore().currentSessionId = 9
  await nextTick()
  expect(attState.clear).toHaveBeenCalled()
  expect(w.find('textarea').element.value).toBe('保留我')
})

it('起始页示例提问填入输入框，不自动发送', async () => {
  const w = mountInput()
  const store = useChatStore()
  store.fillDraft('帮我梳理项目结构')
  await nextTick()
  await nextTick()
  expect(w.find('textarea').element.value).toBe('帮我梳理项目结构')
  expect(store.draftRequest).toBe(null)
  expect(store.messages).toHaveLength(0)
  expect(store.running).toBe(false)
})

it('已有草稿时示例提问追加在下一行，不覆盖输入', async () => {
  const w = mountInput()
  const store = useChatStore()
  await w.find('textarea').setValue('我已经写了开头')
  store.fillDraft('再补一句')
  await nextTick()
  await nextTick()
  expect(w.find('textarea').element.value).toBe('我已经写了开头\n再补一句')
})

it('mentionRequest 把右键引用追加到空草稿并清空请求', async () => {
  const w = mountInput()
  const store = useChatStore()
  store.referenceFile('src/a.ts')
  await nextTick()
  await nextTick()
  expect(w.find('textarea').element.value).toBe('@"src/a.ts" ')
  expect(store.mentionRequest).toBe(null)
})

it('mentionRequest 在已有草稿末尾以空格分隔追加，连续引用按序', async () => {
  const w = mountInput()
  const store = useChatStore()
  await w.find('textarea').setValue('帮我看下')
  store.referenceFile('src/a.ts')
  await nextTick()
  await nextTick()
  expect(w.find('textarea').element.value).toBe('帮我看下 @"src/a.ts" ')
  store.referenceFile('docs/b.md')
  await nextTick()
  await nextTick()
  expect(w.find('textarea').element.value).toBe('帮我看下 @"src/a.ts" @"docs/b.md" ')
})
