// applyEvent 纯函数测试：传入普通对象即可（不依赖 pinia/WS）
// @vitest-environment happy-dom   （Ticket 009 的 WS 接线用例需要 window/location 与 pinia）
import { describe, it, expect, vi, beforeEach, afterEach, assert } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { applyEvent, useChatStore } from './chat'

vi.mock('../api', async (importOriginal) => ({
  ...(await importOriginal()),
  wsUrl: (p) => 'ws://t' + p,
  getMessages: vi.fn(),
  getSessionDetail: vi.fn(),
  patchSessionModel: vi.fn(),
  uploadAttachment: vi.fn(),
  fetchAttachmentBlob: vi.fn(),
}))

function mk() {
  return {
    messages: [], streamingContent: '', streamingThinking: '', todoList: [],
    streamingThinkingOpen: false,
    compacting: false, currentSessionId: 1,
    toolProgress: null,
    pendingEcho: '', pendingEchoId: '', pendingOutbox: {}, rejectedDraft: '',
    rejectedAttachments: [], running: false, visionSupported: false,
  }
}

describe('applyEvent 新事件', () => {
  it('reasoning_delta 累积', () => {
    const s = mk()
    applyEvent(s, { type: 'reasoning_delta', content: '想' })
    applyEvent(s, { type: 'reasoning_delta', content: '清楚' })
    expect(s.streamingThinking).toBe('想清楚')
  })
  it('message_done 附带 reasoning 并复位', () => {
    const s = mk()
    s.streamingThinking = '想'
    applyEvent(s, { type: 'message_done', content: '答' })
    expect(s.messages[0]).toEqual({ role: 'assistant', content: '答', reasoning: '想' })
    expect(s.streamingThinking).toBe('')
  })
  // 展开态跟着这条记录走：流式块在收口这一刻卸载，接不住它的话，正读着的人会被突然折叠（ADR-0065）。
  it('message_done 把手工展开的思考接给固化后的那条记录', () => {
    const s = mk()
    s.streamingThinking = '想'
    s.streamingThinkingOpen = true
    applyEvent(s, { type: 'message_done', content: '答' })
    expect(s.messages[0]).toEqual({
      role: 'assistant', content: '答', reasoning: '想', reasoning_open: true,
    })
    expect(s.streamingThinkingOpen).toBe(false)
  })
  // 这个键只活在实时记录上、不落库：未点开过就不留键，否则实时比历史多一键，同构断言叉开。
  it('没点开过的思考块不留 reasoning_open 键', () => {
    const s = mk()
    s.streamingThinking = '想'
    applyEvent(s, { type: 'message_done', content: '答' })
    expect('reasoning_open' in s.messages[0]).toBe(false)
  })
  // 工具轮也发收口之后，一次执行会有多条 assistant 消息：思考留痕必须各归各轮。
  it('多轮执行里思考留痕各归各轮，不串到下一轮', () => {
    const s = mk()
    applyEvent(s, { type: 'reasoning_delta', content: '先想想' })
    applyEvent(s, { type: 'token', delta: '让我看看' })
    applyEvent(s, { type: 'message_done', content: '让我看看' })
    applyEvent(s, { type: 'tool_call', name: 'read_file', args: {} })
    applyEvent(s, { type: 'tool_result', name: 'read_file', result: { ok: true } })
    applyEvent(s, { type: 'reasoning_delta', content: '再想想' })
    applyEvent(s, { type: 'token', delta: '好了' })
    applyEvent(s, { type: 'message_done', content: '好了' })
    expect(s.messages.filter(m => m.role === 'assistant')).toEqual([
      { role: 'assistant', content: '让我看看', reasoning: '先想想' },
      { role: 'assistant', content: '好了', reasoning: '再想想' },
    ])
  })
  it('todo_sync 覆盖清单', () => {
    const s = mk()
    const todos = [{ content: 'A', status: 'pending' }]
    applyEvent(s, { type: 'todo_sync', todos })
    expect(s.todoList).toEqual(todos)
  })
  it('compacting/compaction_done 状态与提示条', () => {
    const s = mk()
    applyEvent(s, { type: 'compacting' })
    expect(s.compacting).toBe(true)
    applyEvent(s, { type: 'compaction_done', summary: 'x', up_to_seq: 4 })
    expect(s.compacting).toBe(false)
    expect(s.messages[0].role).toBe('notice')
    expect(s.messages[0].content).toContain('最近的对话与图片仍可查看')
  })
  it('compacting 立刻在聊天流放「压缩中」标记，重复下发不叠加', () => {
    const s = mk()
    applyEvent(s, { type: 'compacting' })
    expect(s.messages.length).toBe(1)
    expect(s.messages[0]).toMatchObject({ role: 'notice', kind: 'compacting' })
    expect(s.messages[0].content).toContain('正在压缩上下文')
    applyEvent(s, { type: 'compacting' })
    expect(s.messages.length).toBe(1)
  })
  it('compaction_done 把标记原地定稿，不是再追一条', () => {
    const s = mk()
    applyEvent(s, { type: 'compacting' })
    applyEvent(s, { type: 'compaction_done', summary: 'x', up_to_seq: 4 })
    expect(s.messages.length).toBe(1)
    expect(s.messages[0]).toMatchObject({ role: 'notice', kind: 'compacted' })
    expect(s.messages[0].content).toContain('已压缩上下文')
    expect(s.messages[0].content).toContain('最近的对话与图片仍可查看')
  })
  it('错过 compacting（刷新期间压缩跑完）时 compaction_done 仍要留下一条', () => {
    const s = mk()
    applyEvent(s, { type: 'compaction_done', summary: 'x', up_to_seq: 4 })
    expect(s.messages.length).toBe(1)
    expect(s.messages[0].kind).toBe('compacted')
  })
  it('skip 的 notice 原地定稿为后端文案，不留压缩中', () => {
    const s = mk()
    applyEvent(s, { type: 'compacting' })
    applyEvent(s, { type: 'notice', text: '历史消息不足，暂无需压缩' })
    expect(s.messages.length).toBe(1)
    expect(s.messages[0].content).toBe('历史消息不足，暂无需压缩')
    expect(s.messages[0].kind).not.toBe('compacting')
    expect(s.compacting).toBe(false)
  })
  it('压缩失败（error 终态）摘掉未定稿标记，不留永远转圈', () => {
    const s = mk()
    applyEvent(s, { type: 'compacting' })
    applyEvent(s, { type: 'error', message: '压缩失败，已保留原文' })
    expect(s.messages.filter((m) => m.kind === 'compacting').length).toBe(0)
  })
  it('error/status 复位 thinking', () => {
    const s = mk()
    s.streamingThinking = 'x'
    applyEvent(s, { type: 'status', status: 'idle' })
    expect(s.streamingThinking).toBe('')
  })
  it('session_title 就地更新侧栏列表中当前会话的标题（不等重新拉取）', () => {
    const s = {
      ...mk(),
      currentSessionId: 5,
      currentWorkspaceId: 2,
      sessionsByWs: { 2: [{ id: 5, title: '新会话' }, { id: 6, title: '别的会话' }] },
    }
    applyEvent(s, { type: 'session_title', title: '待办清单应用' })
    expect(s.sessionsByWs[2][0].title).toBe('待办清单应用')
    expect(s.sessionsByWs[2][1].title).toBe('别的会话') // 只动当前会话
  })
  it('session_title 找不到对应条目时安全忽略（未加载的分组/已删会话）', () => {
    const s = { ...mk(), currentSessionId: 99, currentWorkspaceId: 2, sessionsByWs: {} }
    expect(() => applyEvent(s, { type: 'session_title', title: 'x' })).not.toThrow()
  })
})

// Ticket 009：WS 认证收口的前端侧——close code 4401（未登录）跳登录页、4404（会话不可用）
// 不再重连；两者都不能落进既有指数退避重连循环（对认证拒绝无限重连只会刷屏）。
describe('WS onclose 认证分支（Ticket 009）', () => {
  class PropWS {
    static instances = []
    constructor(url) { this.url = url; this.readyState = 1; PropWS.instances.push(this) }
    send() {}
    close() {}
  }
  let savedLocation
  beforeEach(() => {
    setActivePinia(createPinia())
    PropWS.instances = []
    globalThis.WebSocket = PropWS
    vi.useFakeTimers()
    savedLocation = window.location
  })
  afterEach(() => { vi.useRealTimers(); Object.defineProperty(window, 'location', { value: savedLocation, writable: true, configurable: true }) })

  function stubLocation() {
    const assign = vi.fn()
    Object.defineProperty(window, 'location', { value: { assign }, writable: true, configurable: true })
    return assign
  }

  it('4401：跳登录页且不再重连', () => {
    const assign = stubLocation()
    const store = useChatStore()
    store.connect(5)
    expect(PropWS.instances.length).toBe(1)
    PropWS.instances.at(-1).onclose({ code: 4401 })
    vi.advanceTimersByTime(60000)
    expect(PropWS.instances.length).toBe(1)
    expect(assign).toHaveBeenCalledWith('/login')
  })

  it('4404：会话不可用（被删/越权），停止重连也不跳登录', () => {
    const assign = stubLocation()
    const store = useChatStore()
    store.connect(5)
    PropWS.instances.at(-1).onclose({ code: 4404 })
    vi.advanceTimersByTime(60000)
    expect(PropWS.instances.length).toBe(1)
    expect(assign).not.toHaveBeenCalled()
    expect(store.wsStatus).toBe('disconnected')
  })

  it('普通断线（无 44xx）仍按退避重连（既有行为不回退）', () => {
    const assign = stubLocation()
    const store = useChatStore()
    store.connect(5)
    PropWS.instances.at(-1).onclose({ code: 1006 })
    vi.advanceTimersByTime(60000)
    expect(PropWS.instances.length).toBeGreaterThan(1)
    expect(assign).not.toHaveBeenCalled()
  })
})

describe('chat store 图片发送（票 001/003/006）', () => {
  const att = { id: 1, filename: 'a.png', mime: 'image/png', size_bytes: 10, url: '/api/attachments/1' }

  function wsStore() {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.currentSessionId = 1
    s._ws = { readyState: 1, send: vi.fn() }
    return s
  }

  it('纯图片消息允许发送，上行带 attachment_ids 与 client_msg_id', () => {
    const s = wsStore()
    s.visionSupported = true
    assert.equal(s.send({ text: '', attachments: [att] }), true)
    assert.equal(s.messages[0].content, '')
    assert.deepEqual(s.messages[0].attachments, [att])
    const payload = JSON.parse(s._ws.send.mock.calls[0][0])
    assert.equal(payload.type, 'user_message')
    assert.deepEqual(payload.attachment_ids, [1])
    assert.ok(payload.client_msg_id)
  })

  it('非视觉模型带附件本地拦截，不产生气泡与 outbox', () => {
    const s = wsStore()
    s.visionSupported = false
    assert.equal(s.send({ text: '看图', attachments: [att] }), false)
    assert.equal(s.messages.length, 0)
    assert.match(s.hint, /不支持图片/)
    assert.deepEqual(Object.keys(s.pendingOutbox), [])
  })

  it('非视觉模型带文件附件仍可发送（ADR-0076 决策 6）', () => {
    const s = wsStore()
    s.visionSupported = false
    const doc = { id: 7, filename: '需求.docx', kind: 'file', mime: 'application/octet-stream', size_bytes: 4096, url: '/api/attachments/7' }
    assert.equal(s.send({ text: '读这个', attachments: [doc] }), true)
    assert.equal(s.messages.length, 1)
    const payload = JSON.parse(s._ws.send.mock.calls[0][0])
    assert.deepEqual(payload.attachment_ids, [7])
    assert.deepEqual(s.messages[0].attachments, [doc])
  })

  it('图片与文件混合时视觉门照样生效，文件不豁免图片', () => {
    const s = wsStore()
    s.visionSupported = false
    const doc = { id: 8, filename: 'a.docx', kind: 'file' }
    assert.equal(s.send({ text: '一起看', attachments: [att, doc] }), false)
    assert.equal(s.messages.length, 0)
    assert.deepEqual(Object.keys(s.pendingOutbox), [])
  })

  it('busy 带 client_msg_id 时回滚对应气泡并恢复文字与附件', () => {
    const s = wsStore()
    s.visionSupported = true
    s.send({ text: '看图', attachments: [att] })
    const cid = s.messages[0].client_msg_id
    applyEvent(s, { type: 'busy', message: '不行', client_msg_id: cid, running: false })
    assert.equal(s.messages.length, 0)
    assert.equal(s.rejectedDraft, '看图')
    assert.deepEqual(s.rejectedAttachments, [att])
    assert.equal(s.running, false)
  })

  it('切走会话后 busy 只清 outbox，不把旧草稿回填到新会话', () => {
    const s = wsStore()
    s.visionSupported = true
    s.send({ text: '看图', attachments: [att] })
    const cid = s.messages[0].client_msg_id
    s.currentSessionId = 2
    applyEvent(s, { type: 'busy', message: '不行', client_msg_id: cid, running: false })
    assert.equal(s.rejectedDraft, '')
    assert.deepEqual(s.rejectedAttachments, [])
    assert.deepEqual(s.pendingOutbox, {})
  })

  it('steering_done 按 client_msg_id 只摘对应气泡的角标', () => {
    const s = wsStore()
    s.running = true
    s.visionSupported = true
    s.send({ text: '一', attachments: [att] })
    s.send({ text: '二', attachments: [att] })
    const first = s.messages[0].client_msg_id
    applyEvent(s, { type: 'steering_done', content: '一', client_msg_id: first })
    assert.equal(s.messages[0].queued, false)
    assert.equal(s.messages[1].queued, true)
  })

  it('cancel 把排队气泡的文字与附件一起退回输入框', () => {
    const s = wsStore()
    s.running = true
    s.visionSupported = true
    s.send({ text: '一', attachments: [att] })
    s.send({ text: '二', attachments: [att] })
    s.cancel()
    assert.equal(s.rejectedDraft, '一\n\n二')
    assert.equal(s.rejectedAttachments.length, 2)
    assert.equal(s.messages.filter((m) => m.role === 'user').length, 0)
  })

  it('retry 重新下载并上传图片，再用新附件 ID 发送', async () => {
    const s = wsStore()
    s.visionSupported = true
    const old = { ...att, id: 9, url: '/api/attachments/9' }
    s.messages.push({ role: 'user', content: '看图', attachments: [old] })
    const { fetchAttachmentBlob, uploadAttachment } = await import('../api')
    fetchAttachmentBlob.mockResolvedValue({ data: new Blob(['x'], { type: 'image/png' }) })
    uploadAttachment.mockResolvedValue({
      data: { id: 10, filename: 'a.png', mime: 'image/png', size_bytes: 10, url: '/api/attachments/10' },
    })
    const spy = vi.spyOn(s, 'send').mockReturnValue(true)
    await s.retry()
    expect(fetchAttachmentBlob).toHaveBeenCalledWith('/api/attachments/9')
    expect(uploadAttachment).toHaveBeenCalled()
    expect(spy).toHaveBeenCalledWith({
      text: '看图',
      attachments: [{ id: 10, filename: 'a.png', mime: 'image/png', size_bytes: 10, url: '/api/attachments/10' }],
    })
  })

  it('openSession 写入 effective_model 并还原对象形态的 pending_steering', async () => {
    const { getMessages, getSessionDetail } = await import('../api')
    getMessages.mockResolvedValue({ data: [] })
    getSessionDetail.mockResolvedValue({ data: {
      todo_state: [], model_config_id: null,
      effective_model: { id: null, name: 'deepseek-chat', model: 'deepseek-chat', supports_vision: false, source: 'global' },
      pending_steering: [{ content: '看图', client_msg_id: 'c1', attachments: [att] }],
    } })
    setActivePinia(createPinia())
    const s = useChatStore()
    s.connect = vi.fn()
    // tool_progress 是临时事件：切会话/重开时不得把它带过去。openSession 的清理点里
    // 只有这一条此前没有断言（删掉 `this.toolProgress = null` 会全绿），所以在这里钉住
    s.toolProgress = { name: 'preview_restart', line: 'x' }
    await s.openSession(5, 2)
    expect(s.toolProgress).toBe(null)
    expect(s.effectiveModel.model).toBe('deepseek-chat')
    expect(s.visionSupported).toBe(false)
    expect(s.messages[0]).toMatchObject({ role: 'user', content: '看图', queued: true, attachments: [att] })
    expect(s.messages[0].client_msg_id).toBe('c1')
  })
})

// 预览工具（规格 2026-10-29-agent-preview-tools §8）：进度是临时事件，只活在 store 里
describe('tool_progress 与确认卡 summary', () => {
  it('tool_progress 写入 store.toolProgress，不进消息流', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_progress', name: 'preview_restart', line: '[zerocode] → 迁移中' })
    expect(s.toolProgress).toEqual({ name: 'preview_restart', line: '[zerocode] → 迁移中' })
    expect(s.messages.length).toBe(0)          // 临时事件不落消息流（刷新即消失）
  })

  it('同名 tool_result 到达时清空进度', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'preview_restart', args: {} })
    applyEvent(s, { type: 'tool_progress', name: 'preview_restart', line: 'x' })
    applyEvent(s, { type: 'tool_result', name: 'preview_restart', result: { ok: true } })
    expect(s.toolProgress).toBe(null)
    expect(s.messages.length).toBe(1)   // 调用与结果折叠成一条记录（见 messageModel.js）
  })

  it('别的工具的结果不误清当前进度', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_progress', name: 'preview_restart', line: 'x' })
    applyEvent(s, { type: 'tool_result', name: 'read_file', result: { ok: true } })
    expect(s.toolProgress.line).toBe('x')
  })

  it('message_done / status 终态 / error 都清空进度', () => {
    for (const ev of [{ type: 'message_done', content: '好了' },
                      { type: 'status', status: 'idle' },
                      { type: 'error', message: '炸了' }]) {
      const s = mk()
      applyEvent(s, { type: 'tool_progress', name: 'preview_restart', line: 'x' })
      applyEvent(s, ev)
      expect(s.toolProgress).toBe(null)
    }
  })

  it('status(running) 是重连快照，不清进度也不复位执行态', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_progress', name: 'preview_restart', line: 'x' })
    applyEvent(s, { type: 'status', status: 'running' })
    expect(s.toolProgress.line).toBe('x')
  })

  it('confirm_request 只给对应的调用行打标记，不再另立挂起态字段', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'write_file', args: { path: 'a.txt' } })
    applyEvent(s, { type: 'confirm_request', tool: 'write_file', args: { path: 'a.txt' } })
    expect(s.pendingConfirm).toBeUndefined()
    const row = s.messages.at(-1)
    expect(row.awaitingConfirm).toBe(true)
    expect(row.args).toEqual({ path: 'a.txt' })   // 卡片内容仍来自调用行，事件不覆盖它
  })

  it('confirm_request 带 summary 时存到调用行上（只服务待答态）', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'preview_restart', args: { wait_seconds: 240 } })
    applyEvent(s, {
      type: 'confirm_request', tool: 'preview_restart', args: { wait_seconds: 240 },
      summary: '应用「演示应用」的 dev 预览正在运行，重启会中断正在进行的调试。确定重启？',
    })
    expect(s.messages.at(-1).confirmSummary).toContain('正在运行')
  })

  it('同名工具调用过两次时，标记落在还没结果的那一次上', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'write_file', args: { path: 'a.txt' } })
    applyEvent(s, { type: 'tool_result', name: 'write_file', result: { ok: true } })
    applyEvent(s, { type: 'tool_call', name: 'write_file', args: { path: 'b.txt' } })
    applyEvent(s, { type: 'confirm_request', tool: 'write_file', args: { path: 'b.txt' } })
    const marked = s.messages.filter(m => m.awaitingConfirm)
    expect(marked).toHaveLength(1)
    expect(marked[0].args).toEqual({ path: 'b.txt' })
  })

  it('刷新后补发的标记没有可调用的行时，合成一条待答调用行', () => {
    // 历史里待确认的调用**没有** tool 行：工具行要等执行完才落库。hub 补发的标记若只往
    // 已有行上贴就会静默丢弃 —— 卡片消失、runner 的 future 永久挂起（既确认不了也停不掉）。
    const s = mk()
    s.messages = [{
      role: 'assistant', content: '方案已确认',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'write_file', arguments: '{"path":"a.txt"}' },
        }],
      },
    }]
    applyEvent(s, { type: 'confirm_request', tool: 'write_file', args: { path: 'a.txt' } })
    const row = s.messages.at(-1)
    expect(row.role).toBe('tool')
    expect(row.name).toBe('write_file')
    expect(row.args).toEqual({ path: 'a.txt' })
    expect(row.awaitingConfirm).toBe(true)
  })

  it('ask_user 事件：已有待答调用行时不重复建行', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'ask_user', args: { questions: [{ question: '选哪个' }] } })
    applyEvent(s, { type: 'ask_user', questions: [{ question: '选哪个', options: [{ label: 'A' }] }] })
    expect(s.messages.filter(m => m.name === 'ask_user')).toHaveLength(1)
  })

  it('刷新后补发的 ask_user 没有调用行可附着时，合成一条待答行', () => {
    // 与确认卡同一处缺口：ask_user 的工具行要等答案回来才落库，历史里没有它。
    const s = mk()
    s.messages = [{
      role: 'assistant', content: '先确认一下',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'ask_user', arguments: '{"questions":[{"question":"选哪个"}]}' },
        }],
      },
    }]
    applyEvent(s, { type: 'ask_user', questions: [{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }] })
    const row = s.messages.at(-1)
    expect(row.role).toBe('tool')
    expect(row.name).toBe('ask_user')
    expect(row.args.questions[0].question).toBe('选哪个')
  })

  it('interaction_expired 把待答确认卡收口成已中断并解锁输入', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'write_file', args: { path: 'a.txt' } })
    applyEvent(s, { type: 'confirm_request', tool: 'write_file', args: { path: 'a.txt' } })
    s.running = true
    applyEvent(s, { type: 'interaction_expired' })
    const row = s.messages.at(-1)
    expect(row.result).toEqual({ cancelled: true, confirm: 'cancelled' })
    expect(row.awaitingConfirm).toBeUndefined()
    expect(s.running).toBe(false)
  })

  it('interaction_expired 同样收口待答的提问卡，已答卡一律不碰', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'ask_user', args: { questions: [{ question: '第一题' }] } })
    applyEvent(s, { type: 'tool_result', name: 'ask_user', result: { answers: [{ answer: 'A' }] } })
    applyEvent(s, { type: 'tool_call', name: 'ask_user', args: { questions: [{ question: '选哪个' }] } })
    applyEvent(s, { type: 'interaction_expired' })
    const [answered, pending] = s.messages.filter(m => m.name === 'ask_user')
    expect(answered.result).toEqual({ answers: [{ answer: 'A' }] })   // 已答的原样留着
    expect(pending.result).toEqual({ cancelled: true })
  })

  it('interaction_expired 收口时执行态残留一起清掉（不能留一个转圈的思考块）', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'write_file', args: { path: 'a.txt' } })
    applyEvent(s, { type: 'confirm_request', tool: 'write_file', args: { path: 'a.txt' } })
    s.running = true
    s.streamingThinking = '半截思考'
    s.streamingThinkingOpen = true
    s.toolProgress = { name: 'write_file', line: '正在写' }
    s.compacting = true
    applyEvent(s, { type: 'interaction_expired' })
    // 这一帧就是本轮的终态：复位集合必须与 error / status(idle) 完全一致，
    // 少清一项（实测漏了 streamingThinking）页面就永远挂着「思考中…」。
    expect(s.streamingThinking).toBe('')
    expect(s.streamingThinkingOpen).toBe(false)
    expect(s.toolProgress).toBeNull()
    expect(s.compacting).toBe(false)
    expect(s.running).toBe(false)
  })

  it('确认上行失败（连接未就绪）要留下提示，不能零反馈', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s._ws = { readyState: 0, send: vi.fn() }
    s.confirm(true)
    expect(s._ws.send).not.toHaveBeenCalled()
    expect(s.hint).toContain('连接未就绪')
  })

  it('cancel 顺手清掉进度', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s._ws = { readyState: 1, send: vi.fn() }
    applyEvent(s, { type: 'tool_progress', name: 'preview_restart', line: 'x' })
    s.cancel()
    expect(s.toolProgress).toBe(null)
  })
})

describe('压缩期间的发言拦截', () => {
  it('手动压缩（会话没在跑）本地拦下，文本留在输入框', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.compacting = true
    expect(s.send({ text: '先说一句' })).toBe(false)
    expect(s.hint).toContain('上下文压缩中')
    expect(s.rejectedDraft).toBe('先说一句')
  })
  it('自动压缩发生在执行中：不该本地拦话，交给后端插话队列', () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.compacting = true
    s.running = true
    s._ws = { readyState: 1, send: vi.fn() }
    expect(s.send({ text: '插一句' })).toBe(true)
    expect(s.hint).not.toContain('上下文压缩中')
    expect(s._ws.send).toHaveBeenCalledTimes(1)
  })
})

// 规格 2026-11-09：打开大会话要秒开——并行请求、消息先到先显、切走清空、切回读缓存。
describe('openSession 装载顺序、切换瞬态与缓存', () => {
  function deferred() {
    let resolve
    let reject
    const p = new Promise((res, rej) => { resolve = res; reject = rej })
    return { p, resolve, reject }
  }

  async function freshStore() {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.connect = vi.fn()
    const { getMessages, getSessionDetail } = await import('../api')
    return { s, getMessages, getSessionDetail }
  }

  beforeEach(async () => {
    const { getMessages, getSessionDetail } = await import('../api')
    getMessages.mockReset()
    getSessionDetail.mockReset()
    getSessionDetail.mockResolvedValue({ data: { todo_state: [], pending_steering: [] } })
  })

  it('两个请求并行发出，消息先到先渲染，详情后到只回填', async () => {
    const { s, getMessages, getSessionDetail } = await freshStore()
    const msg = deferred()
    const det = deferred()
    getMessages.mockReturnValue(msg.p)
    getSessionDetail.mockReturnValue(det.p)
    const done = s.openSession(5, 2)
    // 详情不等消息返回就发出：串行是线上等待翻倍的主因
    expect(getMessages).toHaveBeenCalledWith(5)
    expect(getSessionDetail).toHaveBeenCalledWith(5)
    expect(s.messages).toEqual([])
    msg.resolve({ data: [{ role: 'user', content: '历史' }] })
    await vi.waitFor(() => expect(s.messages).toHaveLength(1))
    // WS 只在历史装入之后才连：hub 补发的待答卡不能先到、又被历史替换掉
    expect(s.connect).toHaveBeenCalledWith(5)
    expect(s.currentModelId).toBe(null) // 详情还没到，不阻塞渲染
    det.resolve({
      data: {
        todo_state: [{ content: 'A' }],
        model_config_id: 7,
        effective_model: { model: 'm', supports_vision: true },
        pending_steering: [],
      },
    })
    await done
    expect(s.todoList).toHaveLength(1)
    expect(s.currentModelId).toBe(7)
    expect(s.visionSupported).toBe(true)
  })

  it('未缓存会话：点下立即清空旧会话内容并标记加载中', async () => {
    const { s, getMessages } = await freshStore()
    s.currentSessionId = 1
    s.messages = [{ role: 'user', content: '旧会话' }]
    const pending = deferred()
    getMessages.mockReturnValue(pending.p)
    const done = s.openSession(2)
    expect(s.messages).toEqual([])          // 不再显示上一个会话的内容
    expect(s.loadingSession).toBe(true)
    expect(s.currentSessionId).toBe(2)      // 侧栏高亮立即切换
    pending.resolve({ data: [] })
    await done
    expect(s.loadingSession).toBe(false)
  })

  it('消息请求失败：不抛异常、给出可重试提示、不连接 WS', async () => {
    const { s, getMessages } = await freshStore()
    getMessages.mockRejectedValue(new Error('boom'))
    await s.openSession(9)
    expect(s.messages).toEqual([])
    expect(s.loadingSession).toBe(false)
    expect(s.hint).toMatch(/加载失败/)
    expect(s.connect).not.toHaveBeenCalled()
  })

  it('切会话时先断旧连接再等历史：等待窗口里旧流事件写不进新会话', async () => {
    const { s, getMessages } = await freshStore()
    const close = vi.fn()
    s.currentSessionId = 1
    s.messages = [{ role: 'user', content: '旧会话' }]
    s._ws = { readyState: 1, close, onmessage: () => {}, onclose: () => {} }
    const pending = deferred()
    getMessages.mockReturnValue(pending.p)
    const done = s.openSession(2)
    // 历史还在路上（公网这段就是几百毫秒）：旧连接此刻必须已经断开
    expect(close).toHaveBeenCalled()
    expect(s._ws).toBeNull()
    pending.resolve({ data: [] })
    await done
  })

  it('消息请求失败时断掉旧会话的连接：旧流事件不能写进这个空会话', async () => {
    const { s, getMessages } = await freshStore()
    const close = vi.fn()
    s._ws = { readyState: 1, close, onmessage: () => {}, onclose: () => {} }
    getMessages.mockRejectedValue(new Error('boom'))
    await s.openSession(9)
    expect(close).toHaveBeenCalled()
    expect(s._ws).toBeNull()
    expect(s.wsStatus).toBe('disconnected')
  })

  it('切走再切回同一会话：立即显示缓存，后台刷新后原地替换', async () => {
    const { s, getMessages } = await freshStore()
    getMessages.mockResolvedValueOnce({ data: [{ role: 'user', content: 'A' }] })
    await s.openSession(1)
    getMessages.mockResolvedValueOnce({ data: [{ role: 'user', content: 'B' }] })
    await s.openSession(2)
    const refresh = deferred()
    getMessages.mockReturnValueOnce(refresh.p)
    const back = s.openSession(1)
    // 缓存命中：不等网络就把内容摆出来，也不再显示加载态
    expect(s.messages.map((m) => m.content)).toEqual(['A'])
    expect(s.loadingSession).toBe(false)
    refresh.resolve({ data: [{ role: 'user', content: 'A2' }] })
    await back
    expect(s.messages.map((m) => m.content)).toEqual(['A2'])
  })

  it('消息失败但已有缓存时，保留缓存内容并提示刷新失败', async () => {
    const { s, getMessages } = await freshStore()
    getMessages.mockResolvedValueOnce({ data: [{ role: 'user', content: 'A' }] })
    await s.openSession(1)
    getMessages.mockResolvedValueOnce({ data: [] })
    await s.openSession(2)
    getMessages.mockRejectedValueOnce(new Error('boom'))
    await s.openSession(1)
    expect(s.messages.map((m) => m.content)).toEqual(['A'])
    expect(s.hint).toMatch(/加载失败/)
  })

  it('缓存最多保留 5 个会话，超出淘汰最久未使用', async () => {
    const { s, getMessages } = await freshStore()
    getMessages.mockImplementation((id) => Promise.resolve({ data: [{ role: 'user', content: `s${id}` }] }))
    for (let id = 1; id <= 6; id++) await s.openSession(id)
    expect(Object.keys(s.sessionCache)).toHaveLength(5)
    expect(s.sessionCache[1]).toBeUndefined()  // 最早的被淘汰
    expect(s.cacheOrder).toEqual([2, 3, 4, 5, 6])
  })

  it('删除会话清掉其缓存', async () => {
    const { s, getMessages } = await freshStore()
    getMessages.mockResolvedValue({ data: [{ role: 'user', content: 'A' }] })
    await s.openSession(3)
    s.forgetSession(3)
    expect(s.sessionCache[3]).toBeUndefined()
    expect(s.cacheOrder).not.toContain(3)
  })

  it('慢响应后到时既不覆盖当前会话，也不写缓存', async () => {
    const { s, getMessages } = await freshStore()
    const slow = deferred()
    const fast = deferred()
    getMessages.mockReturnValueOnce(slow.p).mockReturnValueOnce(fast.p)
    const pSlow = s.openSession(5)
    const pFast = s.openSession(6)
    fast.resolve({ data: [{ role: 'user', content: 'B' }] })
    await pFast
    slow.resolve({ data: [{ role: 'user', content: 'A' }] })
    await pSlow
    expect(s.currentSessionId).toBe(6)
    expect(s.messages.map((m) => m.content)).toEqual(['B'])
    expect(s.sessionCache[5]).toBeUndefined()
  })
})

// ---------- 委派卡（ADR-0052 / 规格 2026-11-18-agent-subruns）：subrun_* 归并 ----------
// 契约：子 run 事件按 index 并入**同一条** delegate 调用记录（不另起消息行）；
// 步骤 = 调用 + 结果折叠成一条（与主流程同一约定）；停止时没有 done 的行收口为 cancelled。
describe('subrun_* 事件归并进 delegate 调用记录', () => {
  const ARGS = { tasks: [
    { title: '调研 A', brief: '看 A' },
    { title: '调研 B', brief: '看 B' },
  ] }
  const RECEIPT = { ok: true, subruns: [
    { index: 0, title: '调研 A', status: 'completed', result: 'A 完成', error: null, rounds_used: 2, tool_calls: 1 },
    { index: 1, title: '调研 B', status: 'completed', result: 'B 完成', error: null, rounds_used: 2, tool_calls: 1 },
  ] }

  function delegateEvents() {
    return [
      { type: 'tool_call', name: 'delegate', args: ARGS },
      { type: 'subrun_start', index: 1, title: '调研 B' },   // 乱序到达：index 1 先开始
      { type: 'subrun_start', index: 0, title: '调研 A' },
      { type: 'subrun_text', index: 0, content: '先读 A' },
      { type: 'subrun_tool_call', index: 0, name: 'read_file', args: { path: 'a.txt' } },
      { type: 'subrun_tool_result', index: 0, name: 'read_file', result: { ok: true } },
      { type: 'subrun_text', index: 0, content: 'A 完成' },
      { type: 'subrun_done', index: 0, status: 'completed' },
      { type: 'subrun_tool_call', index: 1, name: 'search', args: { q: 'b' } },
      { type: 'subrun_tool_result', index: 1, name: 'search', result: { hits: [] } },
      { type: 'subrun_text', index: 1, content: 'B 完成' },
      { type: 'subrun_done', index: 1, status: 'completed' },
      { type: 'tool_result', name: 'delegate', result: RECEIPT },  // done 之后整批回执才回来
    ]
  }

  it('批量完成：同一行内按 index 排序、步骤折叠、文本留痕、回执摘要', () => {
    const s = mk()
    for (const ev of delegateEvents()) applyEvent(s, ev)
    expect(s.messages).toHaveLength(1)
    expect(s.messages[0]).toEqual({
      role: 'tool', name: 'delegate', args: ARGS, result: RECEIPT,
      subruns: [
        { index: 0, title: '调研 A', status: 'completed', result: 'A 完成',
          texts: ['先读 A', 'A 完成'],
          steps: [{ name: 'read_file', args: { path: 'a.txt' }, result: { ok: true } }] },
        { index: 1, title: '调研 B', status: 'completed', result: 'B 完成',
          texts: ['B 完成'],
          steps: [{ name: 'search', args: { q: 'b' }, result: { hits: [] } }] },
      ],
    })
  })

  it('步骤结果先于调用到达（乱序）时不会被吞掉', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'delegate', args: ARGS })
    applyEvent(s, { type: 'subrun_start', index: 0, title: '调研 A' })
    applyEvent(s, { type: 'subrun_tool_result', index: 0, name: 'search', result: { ok: true } })
    applyEvent(s, { type: 'subrun_tool_call', index: 0, name: 'search', args: { q: 'x' } })
    expect(s.messages[0].subruns[0].steps).toEqual([
      { name: 'search', result: { ok: true } },
      { name: 'search', args: { q: 'x' } },
    ])
  })

  it('停止级联：没有 done 的行收口为已中断，进度清掉；先完成的保持完成', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'delegate', args: ARGS })
    applyEvent(s, { type: 'subrun_start', index: 0, title: '调研 A' })
    applyEvent(s, { type: 'subrun_tool_call', index: 0, name: 'preview_status', args: {} })
    applyEvent(s, { type: 'subrun_progress', index: 0, name: 'preview_status', line: '等待构建' })
    applyEvent(s, { type: 'subrun_start', index: 1, title: '调研 B' })
    applyEvent(s, { type: 'subrun_text', index: 1, content: 'B 已答完' })
    applyEvent(s, { type: 'subrun_done', index: 1, status: 'completed' })
    applyEvent(s, { type: 'tool_result', name: 'delegate', result: { cancelled: true } })
    const subs = s.messages[0].subruns
    expect(subs[0].status).toBe('cancelled')
    expect('progress' in subs[0]).toBe(false)
    expect(subs[0].steps).toEqual([{ name: 'preview_status', args: {} }])
    // 停止时整批回执丢失：先完成的子任务回执摘要取最后一段文本
    expect(subs[1]).toEqual({
      index: 1, title: '调研 B', status: 'completed', result: 'B 已答完', texts: ['B 已答完'],
    })
  })

  it('subrun_progress 写进对应子任务行，同工具的步骤结果到达即清', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'delegate', args: ARGS })
    applyEvent(s, { type: 'subrun_start', index: 0, title: '调研 A' })
    applyEvent(s, { type: 'subrun_progress', index: 0, name: 'preview_status', line: '等构建' })
    expect(s.messages[0].subruns[0].progress).toEqual({ name: 'preview_status', line: '等构建' })
    applyEvent(s, { type: 'subrun_tool_result', index: 0, name: 'read_file', result: { ok: true } })
    expect(s.messages[0].subruns[0].progress.line).toBe('等构建') // 别的工具不误清
    applyEvent(s, { type: 'subrun_tool_result', index: 0, name: 'preview_status', result: { ok: true } })
    expect('progress' in s.messages[0].subruns[0]).toBe(false)
  })

  it('没有打开的 delegate 调用记录时事件安全忽略（不凭空造行）', () => {
    const s = mk()
    expect(() => applyEvent(s, { type: 'subrun_start', index: 0, title: 'x' })).not.toThrow()
    expect(s.messages).toHaveLength(0)
  })

  it('委派校验失败（零派发）只留错误回执，不补 subruns 键', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'delegate', args: { tasks: [] } })
    applyEvent(s, { type: 'tool_result', name: 'delegate', result: { ok: false, error: '至少 1 个任务' } })
    expect(s.messages[0]).toEqual({
      role: 'tool', name: 'delegate', args: { tasks: [] }, result: { ok: false, error: '至少 1 个任务' },
    })
    expect('subruns' in s.messages[0]).toBe(false)
  })
})

// ---------- 中途刷新补卡（Ticket 004）：subrun_snapshot ----------
// 批量执行中连入时 hub 补发当前批次的任务与每行状态；delegate 的 tool 行还没落库，
// 历史里没有可贴的调用行，所以没有打开中的记录就**合成**一条（同 confirm_request）。
// 步骤不进快照——已落库的行先于事件写库，连入时抓到的历史一定包含全部已发出的步骤。
describe('subrun_snapshot 中途刷新补卡', () => {
  const ARGS = { tasks: [{ title: '调研 A', brief: 'a' }, { title: '调研 B', brief: 'b' }] }

  it('没有打开记录时合成 delegate 行，并从历史子 run 行还原步骤', () => {
    const s = mk()
    s.messages = [
      {
        role: 'assistant', content: '我来委派',
        tool_args: { tool_calls: [{
          id: 'cd', type: 'function',
          function: { name: 'delegate', arguments: JSON.stringify(ARGS) },
        }] },
      },
      {
        role: 'assistant', content: '先读', parent_tool_call_id: 'cd', subrun_index: 0,
        tool_args: { tool_calls: [{
          id: 's0', type: 'function',
          function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
        }] },
      },
      { role: 'tool', tool_call_id: 's0', tool_name: 'read_file',
        tool_result: { ok: true }, parent_tool_call_id: 'cd', subrun_index: 0 },
    ]
    applyEvent(s, {
      type: 'subrun_snapshot',
      tasks: [{ title: '调研 A' }, { title: '调研 B' }],
      subruns: [
        { index: 0, title: '调研 A', status: 'running' },
        { index: 1, title: '调研 B', status: 'completed' },
      ],
    })
    const rec = s.messages.at(-1)
    expect(rec).toMatchObject({ role: 'tool', name: 'delegate' })
    expect(rec.subruns).toEqual([
      { index: 0, title: '调研 A', status: 'running', texts: ['先读'],
        steps: [{ name: 'read_file', args: { path: 'a.txt' }, result: { ok: true } }] },
      { index: 1, title: '调研 B', status: 'completed' },
    ])
    // 后续事件继续归并到同一条合成记录
    applyEvent(s, { type: 'subrun_tool_call', index: 0, name: 'search', args: { q: 'b' } })
    expect(rec.subruns[0].steps.at(-1)).toEqual({ name: 'search', args: { q: 'b' } })
  })

  it('已有打开中的记录时只合并状态，不另起一行也不抹掉实时文本', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'delegate', args: ARGS })
    applyEvent(s, { type: 'subrun_start', index: 0, title: '调研 A' })
    applyEvent(s, { type: 'subrun_text', index: 0, content: '进行中' })
    applyEvent(s, {
      type: 'subrun_snapshot',
      tasks: [{ title: '调研 A' }, { title: '调研 B' }],
      subruns: [
        { index: 0, title: '调研 A', status: 'completed' },
        { index: 1, title: '调研 B', status: 'running' },
      ],
    })
    expect(s.messages).toHaveLength(1)
    expect(s.messages[0].subruns.map((r) => r.status)).toEqual(['completed', 'running'])
    expect(s.messages[0].subruns[0].texts).toEqual(['进行中'])
  })

  it('快照不会把已收口的行降回运行中', () => {
    const s = mk()
    applyEvent(s, { type: 'tool_call', name: 'delegate', args: ARGS })
    applyEvent(s, { type: 'subrun_start', index: 0, title: '调研 A' })
    applyEvent(s, { type: 'subrun_done', index: 0, status: 'completed' })
    applyEvent(s, {
      type: 'subrun_snapshot', tasks: [{ title: '调研 A' }],
      subruns: [{ index: 0, title: '调研 A', status: 'running' }],
    })
    expect(s.messages[0].subruns[0].status).toBe('completed')
  })

  it('历史里已收口的旧批次子 run 行不会被并进当前快照', () => {
    const s = mk()
    s.messages = [
      // 旧批次：已有 delegate tool 行（收口过），normalize 会自行重建
      { role: 'tool', tool_call_id: 'old', tool_name: 'delegate', result: { ok: true, subruns: [] } },
      {
        role: 'assistant', content: '旧的', parent_tool_call_id: 'old', subrun_index: 0,
        tool_args: { tool_calls: [{
          id: 'so', type: 'function',
          function: { name: 'search', arguments: '{"q":"old"}' },
        }] },
      },
      // 当前批次：还没有 delegate tool 行
      {
        role: 'assistant', content: '新的', parent_tool_call_id: 'new', subrun_index: 0,
        tool_args: { tool_calls: [{
          id: 'sn', type: 'function',
          function: { name: 'read_file', arguments: '{"path":"b.txt"}' },
        }] },
      },
    ]
    applyEvent(s, {
      type: 'subrun_snapshot', tasks: [{ title: '调研 A' }],
      subruns: [{ index: 0, title: '调研 A', status: 'running' }],
    })
    const rec = s.messages.at(-1)
    expect(rec.subruns[0].steps).toEqual([{ name: 'read_file', args: { path: 'b.txt' } }])
  })
})

// ---------- Ticket 010：撤销/退出收口 ----------
describe('share_revoked（撤销/退出旁观）', () => {
  it('置位撤销标记并解锁执行态（连接随后由 4404 静默收掉）', () => {
    const s = mk()
    s.running = true
    s.compacting = true
    applyEvent(s, { type: 'share_revoked' })
    expect(s.shareRevoked).toBe(true)
    expect(s.running).toBe(false)
    expect(s.compacting).toBe(false)
  })

  it('openSession 清掉上一次的撤销标记：同一页里再被撤销仍能触发', async () => {
    setActivePinia(createPinia())
    const s = useChatStore()
    s.connect = vi.fn()
    const { getMessages, getSessionDetail } = await import('../api')
    getMessages.mockResolvedValue({ data: [] })
    getSessionDetail.mockResolvedValue({ data: null })
    s.shareRevoked = true
    await s.openSession(9)
    expect(s.shareRevoked).toBe(false)
  })
})

describe('git_autopush_offer（ADR-0103）', () => {
  it('applyEvent 置 store.gitAutoPushOffer 且不动其他状态', () => {
    const s = mk()
    const ev = {
      type: 'git_autopush_offer', workspace_id: 5,
      url: 'https://gitee.com/u/r.git', sha: 'abc1234',
    }
    applyEvent(s, ev)
    expect(s.gitAutoPushOffer).toEqual(ev)
    expect(s.running).toBe(false)
    expect(s.messages).toEqual([])
  })

  it('clearGitAutoPushOffer action 清空确认载荷', () => {
    setActivePinia(createPinia())
    const store = useChatStore()
    store.gitAutoPushOffer = { type: 'git_autopush_offer', workspace_id: 5 }
    store.clearGitAutoPushOffer()
    expect(store.gitAutoPushOffer).toBe(null)
  })
})
