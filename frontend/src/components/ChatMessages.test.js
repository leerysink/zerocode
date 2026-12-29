// @vitest-environment happy-dom
import { describe, it, expect, vi } from 'vitest'
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api', () => ({
  getMessages: vi.fn(), getSessionDetail: vi.fn(), listModels: vi.fn(),
  listWorkspaces: vi.fn(), patchSessionModel: vi.fn(), wsUrl: vi.fn(() => 'ws://t'),
}))

import ChatMessages from './ChatMessages.vue'
import ToolCallBlock from './ToolCallBlock.vue'
import DelegateCard from './DelegateCard.vue'
import AskUserCard from './AskUserCard.vue'
import BrowserFlowCard from './BrowserFlowCard.vue'
import WebFetchCard from './WebFetchCard.vue'
import WebDownloadCard from './WebDownloadCard.vue'
import RunPythonCard from './RunPythonCard.vue'
import ImportArtifactCard from './ImportArtifactCard.vue'
import TodoCard from './TodoCard.vue'
import { applyEvent, useChatStore } from '../stores/chat'
import { DECLINE_ANSWER } from '../stores/messageModel'

const ImageStub = {
  name: 'a-image',
  props: ['src', 'alt', 'width'],
  render() {
    return h('img', { class: 'stub-image', src: this.src, alt: this.alt })
  },
}
const GroupStub = {
  name: 'a-image-preview-group',
  render() {
    return h('div', { class: 'stub-image-group' }, this.$slots.default ? this.$slots.default() : [])
  },
}
// 按钮桩：把 disabled / loading 落到类名上，好断言确认卡「已受理」后不再让人连点
const ButtonStub = {
  name: 'a-button',
  props: ['disabled', 'loading'],
  render() {
    return h('button', {
      class: { 'is-loading': !!this.loading, 'is-disabled': !!this.disabled },
      disabled: !!this.disabled,
    }, this.$slots.default ? this.$slots.default() : [])
  },
}
const SpinStub = {
  name: 'a-spin',
  render() {
    return h('span', { class: 'stub-spin' })
  },
}

const STUBS = {
  'a-image': ImageStub, 'a-image-preview-group': GroupStub, 'a-button': ButtonStub,
  'a-spin': SpinStub,
  'router-link': {
    name: 'router-link', props: ['to'],
    render() { return h('a', { class: 'stub-link' }, this.$slots.default ? this.$slots.default() : []) },
  },
  MarkdownView: true, ToolCallBlock: true, AskUserCard: true,
  ThinkingBlock: true, TodoCard: true,
}

function mountMessages(messages) {
  return mountMessagesWith({ messages, hasSession: true })
}

function mountMessagesWith(props) {
  setActivePinia(createPinia())
  return mount(ChatMessages, {
    props,
    global: { stubs: STUBS },
  })
}

it('user 气泡在文字之前渲染附件图片', () => {
  const w = mountMessages([{
    role: 'user', content: '这是什么？',
    attachments: [
      { id: 1, filename: 'a.png', url: '/api/attachments/1' },
      { id: 2, filename: 'b.png', url: '/api/attachments/2' },
    ],
  }])
  const imgs = w.findAll('.zc-bubble-images img')
  expect(imgs.length).toBe(2)
  expect(imgs[0].attributes('src')).toBe('/api/attachments/1')
  expect(w.find('.zc-bubble-text').text()).toBe('这是什么？')
  // 图片容器在文字之前
  expect(w.find('.zc-bubble').html().indexOf('zc-bubble-images'))
    .toBeLessThan(w.find('.zc-bubble').html().indexOf('zc-bubble-text'))
})

it('纯图片消息不渲染空白文字行', () => {
  const w = mountMessages([{
    role: 'user', content: '',
    attachments: [{ id: 1, filename: 'a.png', url: '/api/attachments/1' }],
  }])
  expect(w.find('.zc-bubble-images').exists()).toBe(true)
  expect(w.find('.zc-bubble-text').exists()).toBe(false)
})

it('排队角标与图片共存', () => {
  const w = mountMessages([{
    role: 'user', content: '', queued: true,
    attachments: [{ id: 1, filename: 'a.png', url: '/api/attachments/1' }],
  }])
  expect(w.find('.zc-queued').exists()).toBe(true)
  expect(w.find('.zc-bubble-images').exists()).toBe(true)
})

it('文件附件渲染下载卡而不是图片预览', () => {
  const w = mountMessages([{
    role: 'user', content: '读这份文档',
    attachments: [
      { id: 1, filename: 'a.png', kind: 'image', url: '/api/attachments/1' },
      { id: 2, filename: '需求.docx', kind: 'file', size_bytes: 4096, url: '/api/attachments/2' },
    ],
  }])
  const file = w.find('.zc-bubble-file')
  expect(file.exists()).toBe(true)
  expect(file.attributes('href')).toBe('/api/attachments/2')
  expect(file.attributes('download')).toBe('需求.docx')
  expect(file.find('.zc-bubble-file-ext').text()).toBe('docx')
  expect(file.text()).toContain('4.0 KB')
  // 图片仍走预览组，文件不会被喂进 a-image
  expect(w.findAll('.zc-bubble-images img').length).toBe(1)
})

it('无扩展名的文件附件角标回落为「文件」', () => {
  const w = mountMessages([{
    role: 'user', content: '',
    attachments: [{ id: 3, filename: 'dump', kind: 'file', url: '/api/attachments/3' }],
  }])
  expect(w.find('.zc-bubble-file').exists()).toBe(true)
  expect(w.find('.zc-bubble-images').exists()).toBe(true)
  expect(w.find('.zc-bubble-file-ext').text()).toBe('文件')
})

// ---- 预览工具结果卡与重启确认卡（规格 2026-10-29-agent-preview-tools §8）----

describe('预览工具在消息流里的渲染', () => {
  it('preview_* 结果走 PreviewCard，不再落回通用折叠块', () => {
    const w = mountMessages([
      { role: 'tool', name: 'preview_restart',
        result: { ok: true, status: 'running', healthy: true, url: 'http://10.0.0.5:8213' } },
    ])
    expect(w.find('.zc-preview').exists()).toBe(true)
    expect(w.text()).toContain('预览已就绪')
    expect(w.find('.zc-preview-link').attributes('href')).toBe('http://10.0.0.5:8213')
  })

  it('非预览工具仍走 ToolCallBlock', () => {
    const w = mountMessages([{ role: 'tool', name: 'read_file', result: { ok: true } }])
    expect(w.find('.zc-preview').exists()).toBe(false)
  })

  it('delegate 调用渲染委派卡，不再落回通用折叠块', () => {
    const w = mountMessages([{
      role: 'tool', name: 'delegate',
      args: { tasks: [{ title: '调研 A', brief: 'a' }] },
      result: { ok: true, subruns: [
        { index: 0, title: '调研 A', status: 'completed', result: '结论', error: null, rounds_used: 1, tool_calls: 0 },
      ] },
    }])
    expect(w.findComponent(DelegateCard).exists()).toBe(true)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
    expect(w.text()).toContain('委派 1 个子任务')
    expect(w.text()).toContain('结论')
  })

  // 历史行里 args 不在 tool 行上，而在前一条 assistant 行的 tool_args.tool_calls 里（JSON 字符串）。
  // 归一化必须把它抽出来配到 tool 记录上，否则刷新后每个工具块都只剩「结果」、丢掉「参数」。
  it('历史行经归一化后，工具块同时拿到 args 与 result', () => {
    const w = mountMessages([
      {
        role: 'assistant', content: '让我看看',
        tool_args: {
          tool_calls: [{
            id: 'c1', type: 'function',
            function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
          }],
        },
      },
      { role: 'tool', tool_call_id: 'c1', tool_name: 'read_file', tool_result: { ok: true } },
    ])
    expect(w.findComponent(ToolCallBlock).props('msg')).toEqual({
      role: 'tool', name: 'read_file', args: { path: 'a.txt' }, result: { ok: true },
    })
  })

  it('实时流里一次调用只画一张预览卡（call 行不再长驻「进行中」）', () => {
    // 后端 loop.py 把 tool_call 与 tool_result 分两次下发 → store 里是两条 message。
    // 闸门放过「有结果」与「最后一条（仍在进行）」，所以这里只有 result 行画卡；
    // 去掉闸门会变成两张：call 行永久的「正在重启预览…／等待平台步骤…」+ 刷新后只剩一张
    const w = mountMessages([
      { role: 'tool', name: 'preview_restart', args: { wait_seconds: 240 } },
      { role: 'tool', name: 'preview_restart',
        result: { ok: true, status: 'running', healthy: true, url: 'http://10.0.0.5:8213' } },
    ])
    expect(w.findAll('.zc-preview').length).toBe(1)
    expect(w.text()).not.toContain('正在重启预览')
    expect(w.text()).not.toContain('等待平台步骤')
    expect(w.text()).toContain('预览已就绪')
  })

  it('进行中的预览卡拿得到进度，且有结果后不再拿', () => {
    setActivePinia(createPinia())
    const store = useChatStore()
    store.toolProgress = { name: 'preview_restart', line: '[zerocode] → 起栈中' }
    const w = mount(ChatMessages, {
      props: {
        messages: [{ role: 'tool', name: 'preview_restart', args: { wait_seconds: 240 } }],
        hasSession: true,
      },
      global: {
        stubs: {
          'a-image': ImageStub, 'a-image-preview-group': GroupStub, 'a-button': ButtonStub,
        'a-spin': SpinStub,
          MarkdownView: true, ToolCallBlock: true, AskUserCard: true,
          ThinkingBlock: true, TodoCard: true,
        },
      },
    })
    expect(w.text()).toContain('起栈中')
  })

  // liveProgress 的三道闸各钉一条：同名、无结果、最后一条。store.toolProgress 是单行、后写覆盖，
  // 并行跑两个预览工具时只剩最后一个名字——不按工具名匹配就会把别人那行挂到这张卡上。
  function mountWithProgress(messages, progress) {
    setActivePinia(createPinia())
    useChatStore().toolProgress = progress
    return mount(ChatMessages, {
      props: { messages, hasSession: true },
      global: {
        stubs: {
          'a-image': ImageStub, 'a-image-preview-group': GroupStub, 'a-button': ButtonStub,
        'a-spin': SpinStub,
          MarkdownView: true, ToolCallBlock: true, AskUserCard: true,
          ThinkingBlock: true, TodoCard: true,
        },
      },
    })
  }

  it('进度只挂在同名的预览卡上', () => {
    const w = mountWithProgress(
      [{ role: 'tool', name: 'preview_status', args: {} }],
      { name: 'preview_restart', line: '[zerocode] → 起栈中' },
    )
    expect(w.text()).toContain('正在读取预览状态')
    expect(w.text()).not.toContain('起栈中')
  })

  it('预览卡有结果后不再挂进度（终态收口，不留假在跑）', () => {
    const w = mountWithProgress(
      [{ role: 'tool', name: 'preview_restart',
         result: { ok: true, status: 'running', healthy: true, url: 'http://10.0.0.5:8213' } }],
      { name: 'preview_restart', line: '[zerocode] → 起栈中' },
    )
    expect(w.text()).toContain('预览已就绪')
    expect(w.text()).not.toContain('起栈中')
  })

  it('非最后一条、又没结果的 call 行不画预览卡（历史卡不复活进度）', () => {
    // I-1 的闸门让这一行落回通用折叠块——它与其它工具的 call 行同形，不再有「长驻进行中」的卡。
    // 有结果的行即便不是最后一条仍然画卡（终态要看得见），那条由上面的「有结果后不再挂进度」守着；
    // 于是 liveProgress 里的「最后一条」判断退化为纯防御：路由层已经保证不会画出不可能的形状
    const w = mountWithProgress(
      [{ role: 'tool', name: 'preview_restart', args: {} },
       { role: 'assistant', content: '已经起好了' }],
      { name: 'preview_restart', line: '[zerocode] → 起栈中' },
    )
    expect(w.findAll('.zc-preview').length).toBe(0)
    expect(w.text()).not.toContain('正在重启预览')
    expect(w.text()).not.toContain('起栈中')
  })

  it('历史消息（tool_name / tool_result，无 args）也能画出终态', () => {
    const w = mountMessages([
      { role: 'tool', tool_name: 'preview_logs',
        tool_result: { ok: true, status: 'error', lines: ['10:00:01 [平台] ✗ 迁移失败'],
                       truncated: false, note: '', redacted: 0 } },
    ])
    expect(w.find('.zc-preview').exists()).toBe(true)
    expect(w.text()).toContain('预览日志（1 行）')
  })

  it('重启确认卡：待答态由调用行上的标记驱动，标题与按钮换成重启口径，正文用 summary', () => {
    const w = mountMessages([
      {
        role: 'tool', name: 'preview_restart', args: { wait_seconds: 240 }, awaitingConfirm: true,
        confirmSummary: '应用「演示应用」的 dev 预览正在运行，重启会中断正在进行的调试。确定重启？',
      },
    ])
    expect(w.text()).toContain('重启预览')
    expect(w.text()).toContain('正在运行')
    expect(w.text()).toContain('确认重启')
    expect(w.find('.zc-confirm-args').exists()).toBe(false)   // 有 summary 就不甩 args JSON
    expect(w.find('.zc-preview').exists()).toBe(false)        // 待答时确认卡接管，不画「正在重启…」
  })

  it('待答重启确认卡拿到同名进度：点下去当场有反馈', () => {
    // 根因回归：确认卡在 v-else-if 链上排在预览卡之前，而 liveProgress 只喂预览/页面卡，
    // 于是 preview_restart 受理后最长 240s（agent.preview_wait_seconds）的执行期里界面一格
    // 都不动，按钮还保持着能再点的样子——用户读作「点了没反应」。
    const w = mountWithProgress(
      [{ role: 'tool', name: 'preview_restart', args: {}, awaitingConfirm: true,
         confirmSummary: 'dev 预览正在运行，确定重启？' }],
      { name: 'preview_restart', line: '[zerocode] → 起栈中' },
    )
    expect(w.find('.zc-confirm').exists()).toBe(true)
    expect(w.text()).toContain('起栈中')
    expect(w.text()).toContain('已受理')
    expect(w.find('.zc-confirm-actions button').classes()).toContain('is-loading')
  })

  it('确认卡没有进度时不装「已受理」（还没点上，按钮得继续可点）', () => {
    const w = mountWithProgress(
      [{ role: 'tool', name: 'preview_restart', args: {}, awaitingConfirm: true }],
      null,
    )
    expect(w.text()).toContain('确认重启')
    expect(w.text()).not.toContain('已受理')
    expect(w.find('.zc-confirm-actions button').classes()).not.toContain('is-loading')
  })

  it('进度只认同名那条：别的工具在跑不给这张确认卡装已受理', () => {
    const w = mountWithProgress(
      [{ role: 'tool', name: 'preview_restart', args: {}, awaitingConfirm: true }],
      { name: 'preview_status', line: '[zerocode] → 起栈中' },
    )
    expect(w.text()).not.toContain('已受理')
    expect(w.text()).not.toContain('起栈中')
  })

  it('写入确认卡文案一字不变（无 summary 时回落 args 摘要）', () => {
    const w = mountMessages([
      { role: 'tool', name: 'write_file', args: { path: 'a.txt', content: 'hi' }, awaitingConfirm: true },
    ])
    expect(w.text()).toContain('写入确认')
    expect(w.text()).toContain('确认写入')
    expect(w.find('.zc-confirm-args').text()).toContain('a.txt')
  })

  it('共享旁观：待答确认卡只展示内容与「等待所有者操作」，不给按钮（Ticket 008）', async () => {
    const w = mountMessages([
      { role: 'tool', name: 'write_file', args: { path: 'a.txt', content: 'hi' }, awaitingConfirm: true },
    ])
    const store = useChatStore()
    store.currentWorkspaceId = 7
    store.workspaces = [{ id: 7, name: '共享应用', role: 'collaborator' }]
    store.currentSessionAccess = 'watch'
    await nextTick()
    expect(w.find('.zc-confirm').exists()).toBe(true)
    expect(w.find('.zc-confirm-waiting').text()).toContain('等待所有者操作')
    expect(w.findAll('.zc-confirm-actions button')).toHaveLength(0)
  })

  it('被共享者自有会话（access=full）：待答确认卡照常有批准/拒绝按钮', async () => {
    const w = mountMessages([
      { role: 'tool', name: 'write_file', args: { path: 'a.txt', content: 'hi' }, awaitingConfirm: true },
    ])
    const store = useChatStore()
    store.currentWorkspaceId = 7
    store.workspaces = [{ id: 7, name: '共享应用', role: 'collaborator' }]
    store.currentSessionAccess = 'full'
    await nextTick()
    expect(w.find('.zc-confirm-waiting').exists()).toBe(false)
    expect(w.findAll('.zc-confirm-actions button')).toHaveLength(2)
  })

  it('所有者视角的待答确认卡照旧有批准/拒绝按钮', async () => {
    const w = mountMessages([
      { role: 'tool', name: 'write_file', args: { path: 'a.txt', content: 'hi' }, awaitingConfirm: true },
    ])
    const store = useChatStore()
    store.currentWorkspaceId = 7
    store.workspaces = [{ id: 7, name: '自有应用', role: 'owner' }]
    store.currentSessionAccess = 'full'
    await nextTick()
    expect(w.find('.zc-confirm-waiting').exists()).toBe(false)
    expect(w.findAll('.zc-confirm-actions button')).toHaveLength(2)
  })

  it('刷新后 hub 补发的标记能重建可交互的待答确认卡', () => {
    // 刷新/切会话回到会话时，store.messages 是历史行：待确认的那次调用还没有 tool 行
    // （工具行要等执行完才落库），卡片只能靠重连补发的 confirm_request 重建。
    setActivePinia(createPinia())
    const s = useChatStore()
    s.messages = [{
      role: 'assistant', content: '方案已确认',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'write_file', arguments: '{"path":"a.txt","content":"hi"}' },
        }],
      },
    }]
    applyEvent(s, { type: 'confirm_request', tool: 'write_file', args: { path: 'a.txt', content: 'hi' } })
    const w = mountMessages(s.messages)
    expect(w.text()).toContain('写入确认')
    expect(w.findAll('button')).toHaveLength(2)   // 确认写入 / 拒绝
    expect(w.find('.zc-confirm-args').text()).toContain('a.txt')
  })

  it('已答态确认卡由结果行的 confirm 字段推出，历史行同样能画', () => {
    const w = mountMessages([
      {
        role: 'assistant', content: '我来写',
        tool_args: {
          tool_calls: [{
            id: 'c1', type: 'function',
            function: { name: 'write_file', arguments: '{"path":"a.txt"}' },
          }],
        },
      },
      { role: 'tool', tool_call_id: 'c1', tool_name: 'write_file', tool_result: { ok: true, confirm: 'approved' } },
    ])
    expect(w.text()).toContain('已批准写入')
    expect(w.find('.zc-confirm-args').text()).toContain('a.txt')
    expect(w.findAll('button')).toHaveLength(0)   // 只读：没有按钮
  })

  it('拒绝与中断各留各的痕', () => {
    const denied = mountMessages([
      { role: 'tool', name: 'db_write', args: { statements: [] }, result: { ok: false, confirm: 'denied' } },
    ])
    expect(denied.text()).toContain('已拒绝')
    const cancelled = mountMessages([
      { role: 'tool', name: 'write_file', args: { path: 'a.txt' }, result: { cancelled: true, confirm: 'cancelled' } },
    ])
    expect(cancelled.text()).toContain('已中断')
  })

  it('中断补写的普通工具行没有 confirm 字段，不得画成确认卡', () => {
    const w = mountMessages([
      { role: 'tool', name: 'read_file', args: { path: 'a.txt' }, result: { cancelled: true } },
    ])
    expect(w.find('.zc-confirm').exists()).toBe(false)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(true)
  })

  it('预览工具批准后仍画预览卡（结果卡已能表达重启结局，不再叠一张确认卡）', () => {
    const w = mountMessages([
      {
        role: 'tool', name: 'preview_restart',
        result: { ok: true, status: 'running', healthy: true, url: 'http://10.0.0.5:8213', confirm: 'approved' },
      },
    ])
    expect(w.find('.zc-preview').exists()).toBe(true)
    expect(w.find('.zc-confirm').exists()).toBe(false)
  })
})

// ---- preview_page 检查卡（规格 2026-10-31）----

describe('preview_page 在消息流里的渲染', () => {
  const result = {
    ok: true,
    app: { slug: 'demo', stack: 'vue3-fastapi' },
    status: 'running',
    url: 'http://localhost:8241/orders',
    title: '订单管理',
    text: '订单列表\n共 3 条',
    text_truncated: false,
    console: [{ level: 'error', text: 'Uncaught TypeError: x' }],
    page_errors: [],
    failed_requests: [],
    screenshot: { url: '/api/browser/shots/7/a.png', width: 1280, height: 800, bytes: 100 },
    vision: { supported: true, text: '页面整体正常，订单表格已渲染。' },
    redacted: 2,
    truncated: false,
    checks_left: 5,
  }

  it('preview_page 走 PageInspectCard，显示文本/截图/视觉诊断', () => {
    const w = mountMessages([{ role: 'tool', name: 'preview_page', result }])
    expect(w.find('.zc-page').exists()).toBe(true)
    expect(w.find('.zc-preview').exists()).toBe(false)
    expect(w.text()).toContain('页面已打开（发现异常）')
    expect(w.text()).toContain('订单列表')
    expect(w.text()).toContain('页面整体正常')
    expect(w.find('.zc-page-link').attributes('href')).toBe('http://localhost:8241/orders')
    expect(w.find('.zc-page-shot img').attributes('src')).toBe('/api/browser/shots/7/a.png')
  })

  it('预览未运行显示状态与可行动提示', () => {
    const w = mountMessages([{
      role: 'tool', name: 'preview_page',
      result: { ok: false, status: 'stopped', url: 'http://localhost:8241',
                error: '预览未运行：先用 preview_restart 启动' },
    }])
    expect(w.text()).toContain('预览未就绪')
    expect(w.text()).toContain('preview_restart')
    expect(w.find('.zc-page-link').exists()).toBe(false)
  })

  it('实时流里 call 行与 result 行只画一张检查卡', () => {
    const w = mountMessages([
      { role: 'tool', name: 'preview_page', args: { path: '/orders' } },
      { role: 'tool', name: 'preview_page', result },
    ])
    expect(w.findAll('.zc-page').length).toBe(1)
    expect(w.text()).not.toContain('正在打开预览页')
  })
})

// ---- 交互浏览器三件套的步骤流卡（规格 2026-11-02 §9、US-22 / US-23）----

describe('browser_open / browser_step / browser_close 在消息流里的渲染', () => {
  // 进度闸门（liveProgress）读 store.toolProgress，所以要真挂载 + 真 pinia；
  // 与上面预览那组的 mountWithProgress 同形，只是这份不 stub BrowserFlowCard。
  function mountWithProgress(messages, progress) {
    setActivePinia(createPinia())
    useChatStore().toolProgress = progress
    return mount(ChatMessages, {
      props: { messages, hasSession: true },
      global: {
        stubs: {
          'a-image': ImageStub, 'a-image-preview-group': GroupStub, 'a-button': ButtonStub,
          'a-spin': SpinStub,
          MarkdownView: true, ToolCallBlock: true, AskUserCard: true,
          ThinkingBlock: true, TodoCard: true,
        },
      },
    })
  }

  it('三个交互浏览器工具都路由到 BrowserFlowCard', () => {
    for (const n of ['browser_open', 'browser_step', 'browser_close']) {
      const w = mountMessages([{ role: 'tool', name: n, result: { ok: true } }])
      expect(w.findComponent(BrowserFlowCard).exists()).toBe(true)
      expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
      expect(w.find('.zc-preview').exists()).toBe(false)
    }
  })

  it('名单漂了才落回通用折叠块（漏改的后果是降级，不是静默出错）', () => {
    const w = mountMessages([{ role: 'tool', name: 'browser_hop', result: { ok: true } }])
    expect(w.findComponent(BrowserFlowCard).exists()).toBe(false)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(true)
  })

  it('实时流里 call 行与 result 行只画一张步骤卡（沿用既有去重闸）', () => {
    const w = mountMessages([
      { role: 'tool', name: 'browser_step', args: { action: 'click', target: 'e7' } },
      { role: 'tool', name: 'browser_step',
        result: { ok: true, passed: false, note: '页面文本未包含「胜利」', action: 'click', target: 'e7' } },
    ])
    expect(w.findAllComponents(BrowserFlowCard)).toHaveLength(1)
    expect(w.text()).not.toContain('正在执行浏览器步骤')
    expect(w.text()).toContain('断言没过')
  })

  it('非最后一条、又没结果的 call 行不画卡（历史卡不复活进度）', () => {
    const w = mountWithProgress(
      [{ role: 'tool', name: 'browser_open', args: {} },
       { role: 'assistant', content: '会话已经开好了' }],
      { name: 'browser_open', line: '[browser] 正在导航' },
    )
    expect(w.findAllComponents(BrowserFlowCard)).toHaveLength(0)
    expect(w.text()).not.toContain('正在打开浏览器会话')
    expect(w.text()).not.toContain('正在导航')
  })

  it('进行中的步骤卡拿得到进度，且有结果后不再拿', () => {
    const live = mountWithProgress([{ role: 'tool', name: 'browser_step', args: {} }],
      { name: 'browser_step', line: '[browser] 正在等断言轮询' })
    expect(live.text()).toContain('正在等断言轮询')
    const done = mountWithProgress(
      [{ role: 'tool', name: 'browser_step', result: { ok: true, action: 'click', target: 'e1' } }],
      { name: 'browser_step', line: '[browser] 正在等断言轮询' })
    expect(done.text()).not.toContain('正在等断言轮询')
    expect(done.text()).toContain('这一步走完了')
  })

  it('历史行形状（tool_name / tool_result）刷新后仍画终态卡（US-23）', () => {
    const w = mountMessages([
      { role: 'tool', tool_name: 'browser_close',
        tool_result: { ok: true, steps_total: 3, steps_failed: 1, steps_action_failed: 1,
                       report: [{ seq: 1, action: 'click', target: 'e3', ok: false, passed: null,
                                  error: '元素不可点击，可能被遮挡' }],
                       hint: '以下断言未通过：2；另有 1 步动作未成功（见 report 的 ok:false 项）' } },
    ])
    expect(w.findComponent(BrowserFlowCard).exists()).toBe(true)
    expect(w.text()).toContain('另有 1 步动作未成功')
    expect(w.text()).toContain('元素不可点击，可能被遮挡')
  })

  it('不抢 preview_page 与 preview_* 的卡（三张卡各走各的名单）', () => {
    const page = mountMessages([{
      role: 'tool', name: 'preview_page',
      result: { ok: true, title: '订单', text: 'x', console: [], page_errors: [], failed_requests: [] },
    }])
    expect(page.findComponent(BrowserFlowCard).exists()).toBe(false)
    expect(page.find('.zc-page').exists()).toBe(true)
  })
})

// ---- 公网工具（ADR-0053）：web_* 走步骤流卡，web_fetch 走联网读取卡 ----

describe('web_open / web_step / web_close / web_fetch 在消息流里的渲染', () => {
  it('三个公网走查工具都路由到 BrowserFlowCard', () => {
    for (const n of ['web_open', 'web_step', 'web_close']) {
      const w = mountMessages([{ role: 'tool', name: n, result: { ok: true } }])
      expect(w.findComponent(BrowserFlowCard).exists()).toBe(true)
      expect(w.findComponent(WebFetchCard).exists()).toBe(false)
      expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
    }
  })

  it('web_fetch 路由到 WebFetchCard，不落进步骤流卡或通用折叠块', () => {
    const w = mountMessages([{ role: 'tool', name: 'web_fetch',
      result: { ok: true, url: 'https://example.com/', status: 200, text: '正文', links: [] } }])
    expect(w.findComponent(WebFetchCard).exists()).toBe(true)
    expect(w.findComponent(BrowserFlowCard).exists()).toBe(false)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
  })

  it('web_fetch 的历史行（tool_name / tool_result）刷新后仍画联网读取卡', () => {
    const w = mountMessages([{ role: 'tool', tool_name: 'web_fetch',
      tool_result: { ok: true, url: 'https://example.com/docs', text: '示例正文' } }])
    expect(w.findComponent(WebFetchCard).exists()).toBe(true)
    expect(w.text()).toContain('示例正文')
  })

  it('web_fetch 读取中（无结果）画实时态，不画成折叠块', () => {
    const w = mountMessages([{ role: 'tool', name: 'web_fetch', args: { url: 'https://example.com/' } }])
    expect(w.findComponent(WebFetchCard).exists()).toBe(true)
    expect(w.text()).toContain('正在读取网页')
  })
})

// ---- 资源下载（ADR-0054）：web_download 走自己的落盘回执卡 ----

describe('web_download 在消息流里的渲染', () => {
  it('路由到 WebDownloadCard，不落进读取卡或通用折叠块', () => {
    const w = mountMessages([{ role: 'tool', name: 'web_download',
      args: { url: 'https://example.com/a.png', path: 'frontend/public/images/a.png' },
      result: { ok: true, url: 'https://example.com/a.png', path: 'frontend/public/images/a.png',
                bytes: 2048, status: 200, content_type: 'image/png', existed: false } }])
    expect(w.findComponent(WebDownloadCard).exists()).toBe(true)
    expect(w.findComponent(WebFetchCard).exists()).toBe(false)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
    expect(w.text()).toContain('frontend/public/images/a.png')
  })

  it('历史行（tool_name / tool_result）刷新后仍画下载卡', () => {
    const w = mountMessages([{ role: 'tool', tool_name: 'web_download',
      tool_result: { ok: true, path: 'a.png', bytes: 9 } }])
    expect(w.findComponent(WebDownloadCard).exists()).toBe(true)
    expect(w.text()).toContain('a.png')
  })

  it('下载中（无结果）画实时态，不画成折叠块', () => {
    const w = mountMessages([{ role: 'tool', name: 'web_download',
      args: { url: 'https://example.com/a.png', path: 'a.png' } }])
    expect(w.findComponent(WebDownloadCard).exists()).toBe(true)
    expect(w.text()).toContain('正在下载资源')
  })

  it('失败画原因，覆盖成功画覆盖留痕', () => {
    const w = mountMessages([{ role: 'tool', name: 'web_download',
      result: { ok: false, error: '下载失败：HTTP 404' } }])
    expect(w.text()).toContain('404')
    const w2 = mountMessages([{ role: 'tool', name: 'web_download',
      result: { ok: true, path: 'a.png', bytes: 9, existed: true } }])
    expect(w2.text()).toContain('覆盖')
  })

  it('待答确认卡用下载文案，参数摘要带 url 与 path', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.messages = [{
      role: 'assistant', content: '我来下载',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'web_download',
                      arguments: '{"url":"https://example.com/a.png","path":"a.png"}' },
        }],
      },
    }]
    applyEvent(s, { type: 'confirm_request', tool: 'web_download',
                    args: { url: 'https://example.com/a.png', path: 'a.png' } })
    const w = mountMessages(s.messages)
    expect(w.text()).toContain('下载确认')
    expect(w.find('.zc-confirm-args').text()).toContain('a.png')
  })
})

// ---- Python 沙箱（ADR-0056）：run_python 走自己的执行回执卡 ----

describe('run_python 在消息流里的渲染', () => {
  it('路由到 RunPythonCard，不落进通用折叠块', () => {
    const w = mountMessages([{ role: 'tool', name: 'run_python',
      args: { code: 'print(1+1)' },
      result: { ok: true, exit_code: 0, duration_seconds: 0.3, output: '2' } }])
    expect(w.findComponent(RunPythonCard).exists()).toBe(true)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
    expect(w.text()).toContain('2')
  })

  it('历史行（tool_name / tool_result）刷新后仍画执行卡', () => {
    const w = mountMessages([{ role: 'tool', tool_name: 'run_python',
      tool_result: { ok: true, exit_code: 0, output: 'hello' } }])
    expect(w.findComponent(RunPythonCard).exists()).toBe(true)
    expect(w.text()).toContain('hello')
  })

  it('执行中（无结果）画实时态，不画成折叠块', () => {
    const w = mountMessages([{ role: 'tool', name: 'run_python', args: { code: 'print(1)' } }])
    expect(w.findComponent(RunPythonCard).exists()).toBe(true)
    expect(w.text()).toContain('正在执行 Python 脚本')
  })

  it('平台失败画原因，脚本非零退出画退出码', () => {
    const w = mountMessages([{ role: 'tool', name: 'run_python',
      result: { ok: false, error: 'docker 不可用' } }])
    expect(w.text()).toContain('docker 不可用')
    const w2 = mountMessages([{ role: 'tool', name: 'run_python',
      result: { ok: true, exit_code: 1, output: 'ValueError: boom' } }])
    expect(w2.text()).toContain('退出码 1')
    expect(w2.text()).toContain('ValueError')
  })

  it('产物清单渲染名字与体积，二进制标注未回全文', () => {
    const w = mountMessages([{ role: 'tool', name: 'run_python',
      result: { ok: true, exit_code: 0, output: '', artifacts: [
        { name: 'out.csv', bytes: 8, content: 'a,b' },
        { name: 'chart.png', bytes: 100 } ] } }])
    const arts = w.find('[data-test="python-artifacts"]')
    expect(arts.exists()).toBe(true)
    expect(arts.text()).toContain('out.csv')
    expect(arts.text()).toContain('chart.png')
    expect(arts.text()).toContain('未回全文')
  })

  it('待答确认卡用执行文案，参数摘要带 code', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.messages = [{
      role: 'assistant', content: '我来跑脚本',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'run_python', arguments: '{"code":"print(1+1)"}' },
        }],
      },
    }]
    applyEvent(s, { type: 'confirm_request', tool: 'run_python',
      args: { code: 'print(1+1)', inputs: [{ ref: 'upload:12', path: '图.png' }] } })
    const w = mountMessages(s.messages)
    expect(w.text()).toContain('执行确认')
    expect(w.find('.zc-confirm-args').text()).toContain('print(1+1)')
    // 规格 2026-12-01 US-25：确认卡也要看得到输入件（引用/目标名，非宿主路径）
    expect(w.find('.zc-confirm-args').text()).toContain('upload:12')
    expect(w.find('.zc-confirm-args').text()).toContain('图.png')
  })
})

// ---- 沙箱命令面（ADR-0066）：run_shell 与 run_python 共用一张卡，按名字换措辞 ----

describe('run_shell 在消息流里的渲染', () => {
  it('路由到 RunPythonCard，展示命令行原文与输出', () => {
    const w = mountMessages([{ role: 'tool', name: 'run_shell',
      args: { command: 'ls -la /workspace' },
      result: { ok: true, exit_code: 0, duration_seconds: 0.2, output: 'total 0' } }])
    expect(w.findComponent(RunPythonCard).exists()).toBe(true)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
    expect(w.text()).toContain('ls -la /workspace')
    expect(w.text()).toContain('total 0')
  })

  it('历史行（tool_name / tool_result）刷新后仍画执行卡', () => {
    const w = mountMessages([{ role: 'tool', tool_name: 'run_shell',
      tool_result: { ok: true, exit_code: 0, output: 'hello' } }])
    expect(w.findComponent(RunPythonCard).exists()).toBe(true)
    expect(w.text()).toContain('hello')
  })

  it('执行中（无结果）画实时态命令措辞', () => {
    const w = mountMessages([{ role: 'tool', name: 'run_shell', args: { command: 'ls' } }])
    expect(w.text()).toContain('正在执行命令')
  })

  it('待答确认卡用执行文案，参数摘要带命令行', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.messages = [{
      role: 'assistant', content: '我来看目录',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'run_shell', arguments: '{"command":"ls -la /workspace"}' },
        }],
      },
    }]
    applyEvent(s, { type: 'confirm_request', tool: 'run_shell', args: { command: 'ls -la /workspace' } })
    const w = mountMessages(s.messages)
    expect(w.text()).toContain('执行确认')
    expect(w.find('.zc-confirm-args').text()).toContain('ls -la /workspace')
  })
})

// ---- 产物导入（ADR-0066 决策 7）：落盘回执 + 不可回滚提示 ----

describe('import_artifact 在消息流里的渲染', () => {
  it('路由到 ImportArtifactCard，展示落盘路径与不可回滚提示', () => {
    const w = mountMessages([{ role: 'tool', name: 'import_artifact',
      args: { name: '报告.docx', path: 'out/报告.docx' },
      result: { ok: true, path: 'out/报告.docx', bytes: 20480,
        notice: '二进制产物未存原文，不可回滚；如需撤销请用 delete_file' } }])
    expect(w.findComponent(ImportArtifactCard).exists()).toBe(true)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
    expect(w.text()).toContain('out/报告.docx')
    expect(w.text()).toContain('不可回滚')
  })

  it('历史行（tool_name / tool_result）刷新后仍画同一张卡', () => {
    const w = mountMessages([{ role: 'tool', tool_name: 'import_artifact',
      tool_result: { ok: true, path: 'out/表.xlsx', bytes: 1024, notice: '不可回滚' } }])
    expect(w.findComponent(ImportArtifactCard).exists()).toBe(true)
    expect(w.text()).toContain('out/表.xlsx')
  })

  it('导入中（无结果）画实时态', () => {
    const w = mountMessages([{ role: 'tool', name: 'import_artifact',
      args: { name: '报告.docx', path: 'out/报告.docx' } }])
    expect(w.findComponent(ImportArtifactCard).exists()).toBe(true)
    expect(w.text()).toContain('正在导入')
  })
})

// ---- 提问卡进消息流（spec 2026-10-30 用户故事 1/5）----
// 卡片由 ask_user 调用行驱动：无结果行 = 待答可交互。不再依赖挂起态字段，
// 所以刷新/切会话/断线重连后，待答的题从历史行原样重建。

// 已答态要验真实渲染（高亮/灰显/无输入无按钮），所以这个挂载口不 stub AskUserCard
function mountWithRealAsk(messages) {
  setActivePinia(createPinia())
  return mount(ChatMessages, {
    props: { messages, hasSession: true },
    global: {
      stubs: {
        'a-image': ImageStub, 'a-image-preview-group': GroupStub, 'a-button': ButtonStub,
        'a-spin': SpinStub,
        MarkdownView: true, ToolCallBlock: true, ThinkingBlock: true, TodoCard: true,
      },
    },
  })
}

describe('提问卡在消息流里', () => {
  it('ask_user 调用行（无结果）渲染成待答提问卡，不再落回折叠块', () => {
    const w = mountMessages([
      { role: 'tool', name: 'ask_user', args: { questions: [{ question: '选哪个', options: [{ label: 'A' }] }] } },
    ])
    expect(w.findComponent(AskUserCard).props('questions'))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }] }])
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
  })

  it('历史行形状（args 在前一条 assistant 行上）同样画出待答卡', () => {
    const w = mountMessages([
      {
        role: 'assistant', content: '让我先确认一件事',
        tool_args: {
          tool_calls: [{
            id: 'c1', type: 'function',
            function: { name: 'ask_user', arguments: '{"questions":[{"question":"选哪个","options":[{"label":"A"}]}]}' },
          }],
        },
      },
      { role: 'tool', tool_call_id: 'c1', tool_name: 'ask_user' },
    ])
    expect(w.findComponent(AskUserCard).props('questions'))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }] }])
  })

  it('刷新后重连补发的问题能重建待答提问卡（历史里没有未执行工具的 tool 行）', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.messages = [{
      role: 'assistant', content: '让我先确认一件事',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'ask_user', arguments: '{"questions":[{"question":"选哪个"}]}' },
        }],
      },
    }]
    applyEvent(s, { type: 'ask_user', questions: [{ question: '选哪个', options: [{ label: 'A' }] }] })
    const w = mountMessages(s.messages)
    expect(w.findComponent(AskUserCard).props('questions'))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }] }])
  })

  it('模型给的字符串选项也能画出来（调用行存的是原始 args，没经后端规整）', () => {
    const w = mountMessages([
      { role: 'tool', name: 'ask_user', args: { question: '选哪个', options: ['A', 'B'] } },
    ])
    expect(w.findComponent(AskUserCard).props('questions'))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }])
  })

  it('选项漏 label 的历史行也用 description 顶上，卡片不会全员已选', () => {
    const w = mountMessages([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '选哪个', options: [{ description: '按三层做' }] }] },
      },
    ])
    expect(w.findComponent(AskUserCard).props('questions'))
      .toEqual([{ question: '选哪个', options: [{ label: '按三层做' }] }])
  })

  it('questions 被二次编码成 JSON 字符串时仍画出提问卡', () => {
    const w = mountMessages([
      { role: 'tool', name: 'ask_user', args: { questions: '[{"question":"选哪个","options":["A"]}]' } },
    ])
    expect(w.findComponent(AskUserCard).props('questions'))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }] }])
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
  })

  it('结果行到达后不再落回折叠 JSON 块，而是转成只读卡', () => {
    const w = mountMessages([
      { role: 'tool', name: 'ask_user', args: { questions: [{ question: '选哪个' }] }, result: { answers: [{ options: ['A'] }] } },
    ])
    expect(w.findComponent(AskUserCard).exists()).toBe(true)
    expect(w.findComponent(ToolCallBlock).exists()).toBe(false)
  })

  it('同一次执行里两次提问，两张卡各自独立按序渲染', () => {
    const w = mountMessages([
      { role: 'tool', name: 'ask_user', args: { questions: [{ question: '第一题' }] }, result: { answers: [{ options: ['A'] }] } },
      { role: 'tool', name: 'ask_user', args: { questions: [{ question: '第二题' }] } },
    ])
    const cards = w.findAllComponents(AskUserCard)
    expect(cards).toHaveLength(2)
    expect(cards[0].props('questions')).toEqual([{ question: '第一题' }])
    expect(cards[1].props('questions')).toEqual([{ question: '第二题' }])
  })

  it('已答态：选中项高亮带对勾、未选项灰显、输入框与按钮全部摘除', () => {
    const w = mountWithRealAsk([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '选哪个', options: [{ label: '方案A' }, { label: '方案B' }] }] },
        result: { answers: [{ options: ['方案B'] }] },
      },
    ])
    expect(w.find('.zc-ask').classes()).toContain('is-answered')
    expect(w.find('.zc-ask-state').text()).toBe('已回答')
    expect(w.find('.zc-ask-question').text()).toBe('选哪个')
    const opts = w.findAll('.zc-opt')
    expect(opts).toHaveLength(2)
    expect(opts[0].classes()).toContain('is-dim')
    expect(opts[1].classes()).toContain('is-picked')
    expect(opts[1].text()).toContain('✓')
    // 只读：没有输入框，也没有任何按钮
    expect(w.find('textarea').exists()).toBe(false)
    expect(w.findAll('button')).toHaveLength(0)
  })

  it('已答态：手输回答原文附在选项区下方，未选中的选项仍灰显留痕', () => {
    const w = mountWithRealAsk([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '叫什么名字', options: [{ label: '小蓝' }] }] },
        result: { answers: [{ answer: '就叫阿青' }] },
      },
    ])
    expect(w.find('.zc-ask-free-answer').text()).toBe('就叫阿青')
    expect(w.findAll('.zc-opt')[0].classes()).toContain('is-dim')
  })

  it('已答态：多选题同时高亮多个选中项', () => {
    const w = mountWithRealAsk([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '要哪些', multi_select: true, options: [{ label: 'A' }, { label: 'B' }, { label: 'C' }] }] },
        result: { answers: [{ options: ['A', 'C'] }] },
      },
    ])
    expect(w.findAll('.zc-opt').map(o => o.classes().includes('is-picked'))).toEqual([true, false, true])
  })

  it('已中断态：显示「已中断」与原因，全选项灰显且不可交互', () => {
    const w = mountWithRealAsk([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '选哪个', options: [{ label: 'A' }] }] },
        result: { cancelled: true, reason: '提问超时' },
      },
    ])
    expect(w.find('.zc-ask-state').text()).toContain('已中断')
    expect(w.find('.zc-ask-state').text()).toContain('提问超时')
    expect(w.findAll('.zc-opt.is-picked')).toHaveLength(0)
    expect(w.find('textarea').exists()).toBe(false)
    expect(w.findAll('button')).toHaveLength(0)
  })

  it('「自行决定」的已答态单独标注，与普通手输回答区分', () => {
    const w = mountWithRealAsk([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '选哪个', options: [{ label: 'A' }] }] },
        result: { answers: [{ answer: DECLINE_ANSWER }] },
      },
    ])
    expect(w.find('.zc-ask-state').text()).toBe('自行决定')
    expect(w.find('textarea').exists()).toBe(false)
    expect(w.findAll('button')).toHaveLength(0)
  })

  // 同构不变式的组件层形态：同一次问答，实时形状与历史形状必须渲染出逐字相同的卡片
  it('历史行形状的已答卡与实时形状渲染逐字相同', () => {
    const live = mountWithRealAsk([
      {
        role: 'tool', name: 'ask_user',
        args: { questions: [{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }] },
        result: { answers: [{ options: ['B'] }] },
      },
    ])
    const hist = mountWithRealAsk([
      {
        role: 'assistant', content: '先确认一下',
        tool_args: {
          tool_calls: [{
            id: 'c1', type: 'function',
            function: { name: 'ask_user', arguments: '{"questions":[{"question":"选哪个","options":[{"label":"A"},{"label":"B"}]}]}' },
          }],
        },
      },
      { role: 'tool', tool_call_id: 'c1', tool_name: 'ask_user', tool_result: { answers: [{ options: ['B'] }] } },
    ])
    expect(hist.find('.zc-ask').html()).toBe(live.find('.zc-ask').html())
  })
})

it('压缩提示条：进行中带转圈，定稿与历史投影都只留灰字', () => {
  const live = mountMessages([{ role: 'notice', kind: 'compacting', content: '正在压缩上下文…' }])
  expect(live.find('.zc-notice-spin').exists()).toBe(true)
  expect(live.text()).toContain('正在压缩上下文')

  const settled = mountMessages([{ role: 'notice', kind: 'compacted', content: '已压缩上下文：摘要已替换' }])
  expect(settled.find('.zc-notice-spin').exists()).toBe(false)

  // 历史投影行只带 kind（后端不硬编码文案），文案由 normalizeMessages 按 kind 补出
  const projected = mountMessages([{ id: null, seq: 2, role: 'notice', kind: 'compacted', content: null }])
  expect(projected.find('.zc-notice-spin').exists()).toBe(false)
  expect(projected.text()).toContain('已压缩上下文')
})

it('工具调用块拿到当前会话 id（聊天流里的内联 diff 靠它跳变更详情整页）', async () => {
  const w = mountMessages([
    { role: 'tool', name: 'write_file', result: { ok: true }, diff: '--- a/a.txt', diff_change_id: 345 },
  ])
  useChatStore().currentSessionId = 12
  // mountMessages 自己建 pinia，会话 id 只能在挂载后写；写完要等一次重渲染才落到 props 上
  await nextTick()

  expect(w.findComponent(ToolCallBlock).props('sessionId')).toBe(12)
})

// 规格 2026-11-09：大会话首屏先铺最近 80 条，其余空闲补齐（无「加载更早」按钮）
describe('过程组折叠（相邻思考与普通工具行）', () => {
  const mixed = [
    { role: 'user', content: '做一下' },
    { role: 'assistant', content: '', reasoning: '先看看' },
    { role: 'tool', name: 'read_file', result: { ok: true } },
    { role: 'tool', name: 'list_dir', result: { ok: true } },
    { role: 'assistant', content: '看完了，开始改。' },
    { role: 'tool', name: 'preview_restart', result: { ok: true, status: 'running', healthy: true, url: 'http://10.0.0.5:8213' } },
    { role: 'tool', name: 'write_file', result: { ok: true } },
  ]

  it('相邻思考与普通工具折成过程组，正文与结果卡保持单条并断开分组', () => {
    const w = mountMessages(mixed)
    const groups = w.findAll('.zc-process')
    expect(groups.map((g) => g.find('.zc-process-head').text())).toEqual(['思考 · 2 个工具', '1 个工具'])
    // 结果卡照常单条可见，不落进过程组；正文也不在组里
    expect(w.find('.zc-preview').exists()).toBe(true)
    expect(groups.some((g) => g.find('.zc-preview').exists())).toBe(false)
    expect(groups.some((g) => g.text().includes('看完了，开始改。'))).toBe(false)
    expect(w.findAll('.zc-msg.is-user')).toHaveLength(1)
    expect(w.findAll('.zc-msg.is-assistant')).toHaveLength(1)
  })

  it('交互卡（提问卡）不被折进过程组', () => {
    const w = mountMessages([
      { role: 'tool', name: 'read_file', result: { ok: true } },
      { role: 'tool', name: 'ask_user', args: { questions: [{ question: '选哪个', options: [{ label: 'A' }] }] } },
      { role: 'tool', name: 'read_file', result: { ok: true } },
    ])
    const groups = w.findAll('.zc-process')
    expect(groups).toHaveLength(2)
    expect(groups[0].text()).not.toContain('ask_user')
    expect(w.findComponent(AskUserCard).exists()).toBe(true)
  })

  it('任务卡（todo_write）不被折进过程组', () => {
    const w = mountMessages([
      { role: 'tool', name: 'todo_write', args: { todos: [{ content: '任务 A', status: 'pending' }] } },
      { role: 'tool', name: 'read_file', result: { ok: true } },
    ])
    expect(w.findAll('.zc-process')).toHaveLength(1)
    expect(w.findComponent(TodoCard).exists()).toBe(true)
  })

  it('运行中最后一组默认展开，历史组默认折叠', async () => {
    const w = mountMessages(mixed)
    const expanded = () => w.findAll('.zc-process-head').map((h) => h.attributes('aria-expanded'))
    expect(expanded()).toEqual(['false', 'false'])

    useChatStore().running = true
    await nextTick()
    expect(expanded()).toEqual(['false', 'true'])
  })
})

describe('大会话渐进渲染', () => {
  const seq = (n) => Array.from({ length: n }, (_, i) => ({ role: 'user', content: `m${i}` }))

  it('超过 80 条时首帧只渲染最近 80 条，顺序与结尾正确', () => {
    const w = mountMessages(seq(200))
    const rows = w.findAll('.zc-msg')
    expect(rows.length).toBe(80)
    expect(rows[0].text()).toBe('m120')
    expect(rows.at(-1).text()).toBe('m199')
  })

  it('空闲帧分批补齐，最终全部出现且顺序不变', async () => {
    const w = mountMessages(seq(200))
    await vi.waitFor(() => expect(w.findAll('.zc-msg').length).toBe(200), { timeout: 3000 })
    const rows = w.findAll('.zc-msg')
    expect(rows[0].text()).toBe('m0')
    expect(rows[199].text()).toBe('m199')
  })

  it('不超过 80 条时一次性渲染，行为与现状一致', async () => {
    const w = mountMessages(seq(40))
    await nextTick()
    expect(w.findAll('.zc-msg').length).toBe(40)
  })

  it('前插补齐时 scrollTop 按新增高度补偿，视线不跳', async () => {
    // happy-dom 没有布局：按已渲染行数折算高度，才量得到补偿这一步
    const ROW = 100
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get() { return (this.querySelectorAll ? this.querySelectorAll('.zc-msg').length : 0) * ROW },
    })
    try {
      const w = mountMessages(seq(200))
      const el = w.find('.zc-chat').element
      await nextTick()
      expect(el.scrollTop).toBe(80 * ROW) // 挂载即贴底
      await vi.waitFor(() => expect(w.findAll('.zc-msg').length).toBe(200), { timeout: 3000 })
      // 内容从 80 行长到 200 行，scrollTop 同步补回 120 行的高度：仍停在底部
      expect(el.scrollTop).toBe(200 * ROW)
    } finally {
      delete HTMLElement.prototype.scrollHeight
    }
  })
})

it('加载态：未缓存会话历史未到时显示加载提示，不显示「开始你的第一句话吧」', () => {
  const w = mountMessagesWith({ messages: [], hasSession: true, loading: true })
  expect(w.find('.stub-spin').exists()).toBe(true)
  expect(w.text()).toContain('正在加载会话')
  expect(w.text()).not.toContain('开始你的第一句话吧')
})

it('未选会话时渲染创作首页（空态接线）', () => {
  const w = mountMessagesWith({ messages: [], hasSession: false })
  expect(w.find('[data-test="chat-home"]').exists()).toBe(true)
  expect(w.find('.zc-home-title').text()).toBe('把想法变成应用')
  expect(w.find('[data-test="home-activity"]').exists()).toBe(true)
})

it('缓存命中时不显示加载态（内容已在）', () => {
  const w = mountMessagesWith({
    messages: [{ role: 'user', content: '缓存内容' }], hasSession: true, loading: false,
  })
  expect(w.find('.stub-spin').exists()).toBe(false)
  expect(w.text()).toContain('缓存内容')
})

it('已选会话但还没消息时渲染会话起始页（示例提问卡）', () => {
  const w = mountMessagesWith({ messages: [], hasSession: true, loading: false })
  expect(w.find('[data-test="session-start"]').exists()).toBe(true)
  expect(w.text()).toContain('开始你的第一句话吧')
  expect(w.findAll('.zc-start-card')).toHaveLength(4)
})

// 思考块的接线（ADR-0065）。折叠本身由 ThinkingBlock 自己的测试钉，这里只钉「父层接不接得住」：
// 用真组件而不是桩——桩在漏接线时照样绿。
describe('思考块展开态接线', () => {
  const mountThink = (props) => {
    setActivePinia(createPinia())
    return mount(ChatMessages, {
      props: { hasSession: true, ...props },
      global: { stubs: { ...STUBS, ThinkingBlock: false } },
    })
  }
  const collapsed = (w) => (w.find('.zc-think-body').attributes('style') || '').includes('display: none')

  it('流式思考默认折叠，点开才把展开态写回 store', async () => {
    const w = mountThink({ streamingThinking: '先想想' })
    expect(collapsed(w)).toBe(true)
    await w.find('.zc-think-head').trigger('click')
    expect(collapsed(w)).toBe(false)
    expect(useChatStore().streamingThinkingOpen).toBe(true)
  })

  it('收口那一刻还开着的话，固化后的历史块接着是展开的', () => {
    const w = mountThink({
      messages: [{ role: 'assistant', content: '好了', reasoning: '想', reasoning_open: true }],
    })
    expect(collapsed(w)).toBe(false)
  })

  it('没点开过的历史块折叠，头部给「查看思考」', () => {
    const w = mountThink({ messages: [{ role: 'assistant', content: '好了', reasoning: '想' }] })
    expect(collapsed(w)).toBe(true)
    expect(w.find('.zc-think-head').text()).toContain('查看思考')
  })
})
