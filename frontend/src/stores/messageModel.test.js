import { describe, it, expect } from 'vitest'
import { normalizeMessages, askQuestionsOf, askOutcomeOf, confirmStateOf, DECLINE_ANSWER, NOTICE_TEXT } from './messageModel'
import { applyEvent } from './chat'

// 历史行的真实形状（GET /sessions/{id}/messages 直接回 DB 行）：
// 一次工具调用的 args 不在 tool 行上，而在前一条 assistant 行的
// tool_args.tool_calls[i].function.arguments，且是 JSON 字符串。
function historyRows() {
  return [
    { id: 1, seq: 1, role: 'user', content: '看下文件', created_at: '2026-10-30T00:00:00Z' },
    {
      id: 2, seq: 2, role: 'assistant', content: '让我看看',
      tool_args: {
        tool_calls: [{
          id: 'c1', type: 'function',
          function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
        }],
      },
    },
    { id: 3, seq: 3, role: 'tool', tool_call_id: 'c1', tool_name: 'read_file', tool_result: { ok: true } },
    { id: 4, seq: 4, role: 'assistant', content: '好了' },
  ]
}

describe('normalizeMessages 历史行', () => {
  it('一次调用一条记录：args 从前一条 assistant 行按 tool_call_id 抽出，与 result 同体', () => {
    expect(normalizeMessages(historyRows())).toEqual([
      { role: 'user', content: '看下文件' },
      { role: 'assistant', content: '让我看看' },
      { role: 'tool', name: 'read_file', args: { path: 'a.txt' }, result: { ok: true } },
      { role: 'assistant', content: '好了' },
    ])
  })
})

// 思考块的展开意图（ADR-0065）只活在实时记录上：收口时盖上去，渲染层读它当历史块初值。
// 历史行永远没有这个键，刷新后一律折叠——所以透传必须「有才传」，不能补出 false。
describe('reasoning_open 透传', () => {
  it('实时记录带 true 时渲染记录也带 true', () => {
    const out = normalizeMessages([
      { role: 'assistant', content: '好了', reasoning: '想', reasoning_open: true },
    ])
    expect(out[0]).toEqual({ role: 'assistant', content: '好了', reasoning: '想', reasoning_open: true })
  })
  it('未展开的实时记录与历史行同样不含该键（同构形状不叉开）', () => {
    const live = normalizeMessages([{ role: 'assistant', content: '好了', reasoning: '想' }])
    const hist = normalizeMessages([{ id: 1, seq: 1, role: 'assistant', content: '好了', reasoning: '想' }])
    expect(live).toEqual(hist)
    expect('reasoning_open' in live[0]).toBe(false)
  })
})

// 同一次执行的实时事件流。注意：模型在工具轮里说的「让我看看」此刻还固化不下来
// （后端要等工具轮补发轮次收口，见 tickets/002），所以这里只比工具记录那一段。
function liveMessages() {
  const s = { messages: [], streamingContent: '', streamingThinking: '', toolProgress: null }
  applyEvent(s, { type: 'token', delta: '让我看看' })
  applyEvent(s, { type: 'tool_call', name: 'read_file', args: { path: 'a.txt' } })
  applyEvent(s, { type: 'tool_result', name: 'read_file', result: { ok: true } })
  return s.messages
}

describe('实时 ≡ 历史', () => {
  it('同一次执行，工具记录归一化后逐字相同', () => {
    const live = normalizeMessages(liveMessages()).filter((m) => m.role === 'tool')
    const hist = normalizeMessages(historyRows()).filter((m) => m.role === 'tool')
    expect(live).toEqual(hist)
  })
})

// 核心验收物（spec 用户故事 18）：同一次带问答的执行，实时事件流与落库后的历史行
// 归一化后必须逐条 deep-equal。这条断言锁住的是「两种来源共用一个渲染模型」，
// 底层怎么改都行，只要它还绿，刷新前后就不会叉开。
describe('实时 ≡ 历史（完整问答执行）', () => {
  const ASK_ARGS = { questions: [{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }] }
  const ANSWER = { answers: [{ options: ['B'] }] }

  function liveFromEvents() {
    const s = { messages: [], streamingContent: '', streamingThinking: '', toolProgress: null }
    // send() 的乐观气泡：带 client_msg_id 与空 attachments，归一化时两者都该被投影掉
    s.messages.push({ role: 'user', content: '帮我改一下', attachments: [], client_msg_id: 'm1' })
    for (const ev of [
      { type: 'token', delta: '让我先确认一件事' },
      { type: 'message_done', content: '让我先确认一件事' }, // 轮次收口排在 tool_call 之前
      { type: 'tool_call', name: 'ask_user', args: ASK_ARGS },
      { type: 'ask_user', questions: ASK_ARGS.questions }, // 前端不消费：题目由调用行承载
      { type: 'tool_result', name: 'ask_user', result: ANSWER },
      { type: 'token', delta: '好了' },
      { type: 'message_done', content: '好了' },
    ]) applyEvent(s, ev)
    return s.messages
  }

  function historyFromDb() {
    return [
      { id: 1, seq: 1, role: 'user', content: '帮我改一下', attachments: [], created_at: 't1' },
      {
        id: 2, seq: 2, role: 'assistant', content: '让我先确认一件事', reasoning: null,
        tool_args: {
          tool_calls: [{
            id: 'c1', type: 'function',
            function: { name: 'ask_user', arguments: JSON.stringify(ASK_ARGS) },
          }],
        },
      },
      { id: 3, seq: 3, role: 'tool', tool_call_id: 'c1', tool_name: 'ask_user', tool_result: ANSWER },
      { id: 4, seq: 4, role: 'assistant', content: '好了', reasoning: null },
    ]
  }

  it('归一化后逐条 deep-equal', () => {
    expect(normalizeMessages(liveFromEvents())).toEqual(normalizeMessages(historyFromDb()))
  })

  it('问答留痕在两种来源里都是同一条只读卡记录', () => {
    for (const src of [liveFromEvents(), historyFromDb()]) {
      const ask = normalizeMessages(src).find((m) => m.name === 'ask_user')
      expect(ask).toEqual({
        role: 'tool', name: 'ask_user', args: ASK_ARGS,
        questions: ASK_ARGS.questions, result: ANSWER,
      })
    }
  })
})

// 「自行决定」的固定答复即协议：模型在工具结果里读到它就停止追问。历史行里存的就是这段
// 文案，所以已答态只能靠它识别——常量必须单点定义，declineAsk 上行与识别共用同一份。
describe('askOutcomeOf 已答信息', () => {
  it('没有结果行＝待答', () => {
    expect(askOutcomeOf(null)).toEqual({ state: 'pending', answers: [], reason: '' })
    expect(askOutcomeOf(undefined).state).toBe('pending')
  })
  it('选项答案＝已答', () => {
    expect(askOutcomeOf({ answers: [{ options: ['B'] }] })).toEqual({
      state: 'answered', answers: [{ options: ['B'] }], reason: '',
    })
  })
  it('中断标记＝已中断，带原因', () => {
    expect(askOutcomeOf({ cancelled: true, reason: '提问超时' }).state).toBe('cancelled')
    expect(askOutcomeOf({ cancelled: true }).reason).toBe('')
  })
  it('「自行决定」的固定答复单独成一态，与普通手输回答区分', () => {
    expect(askOutcomeOf({ answers: [{ answer: DECLINE_ANSWER }] }).state).toBe('declined')
    expect(askOutcomeOf({ answers: [{ answer: '我自己写一句' }] }).state).toBe('answered')
  })
})

// 提问卡改由 ask_user 调用行驱动后，拿到的是**模型原始 args**（后端 _normalize_questions
// 规整过的那份只走 ask_user 事件，不落调用行）。整形只负责显示用的形状容错，
// 不做后端的校验——多题拒绝是后端的事，前端不重复一遍。
describe('askQuestionsOf 提问载荷整形', () => {
  it('新协议 questions 原样通过（选项已是对象）', () => {
    const args = { questions: [{ question: '选哪个', options: [{ label: 'A', recommended: true }], multi_select: false }] }
    expect(askQuestionsOf(args)).toEqual(args.questions)
  })
  it('字符串选项包装成 {label}', () => {
    expect(askQuestionsOf({ questions: [{ question: '选哪个', options: ['A', 'B'] }] }))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }])
  })
  it('旧顶层单题参数包装成单元素列表', () => {
    expect(askQuestionsOf({ question: '选哪个', options: ['A'] }))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }] }])
  })
  it('options 被模型双重编码成 JSON 字符串时解回来', () => {
    // 调用行里存的是模型原始参数；实时流的 options 由后端规整过，两边都解一次才不破「实时 ≡ 历史」
    const raw = JSON.stringify([{ label: '甲' }, '乙'])
    expect(askQuestionsOf({ question: '选哪个', options: raw }))
      .toEqual([{ question: '选哪个', options: [{ label: '甲' }, { label: '乙' }] }])
  })
  it('options 字符串的数组后拖着兄弟键时，截出数组本体解回来（实跑形状）', () => {
    // 2026-12-24 实跑：模型想把 recommended 挂在数组外面，写成
    // '\n[{"label":"甲"},{"label":"乙"}], "recommended": true}]\n' ——严格 JSON.parse 报错，
    // 旧实现回落空选项，整张提问卡静默退化成纯输入框（与后端 _options_of 同口径）。
    const raw = '\n[{"label":"甲","description":"A"},{"label":"乙"}], "recommended": true}]\n'
    expect(askQuestionsOf({ question: '选哪个', options: raw }))
      .toEqual([{ question: '选哪个', options: [{ label: '甲', description: 'A' }, { label: '乙' }] }])
  })
  it('截取数组时跳过 label 里的 ] 与转义引号，不提前截断', () => {
    const raw = '\n[{"label":"方案 A] 含\\"引号\\""},{"label":"乙"}], "recommended": true}'
    expect(askQuestionsOf({ question: '选哪个', options: raw }))
      .toEqual([{ question: '选哪个', options: [{ label: '方案 A] 含"引号"' }, { label: '乙' }] }])
  })
  it('options 字符串的数组不完整（截断）时按无选项处理，不抛错', () => {
    expect(askQuestionsOf({ question: '选哪个', options: '[{"label":"甲"},{"label":' }))
      .toEqual([{ question: '选哪个' }])
  })
  it('解不出合法 JSON 的 options 按无选项处理（落回自由回答，不画假选项）', () => {
    expect(askQuestionsOf({ question: '选哪个', options: '不是 JSON' }))
      .toEqual([{ question: '选哪个' }])
  })
  it('选项漏了 label 时用 description 顶上，空标/非对象选项直接丢掉', () => {
    // 实跑撞到：模型把选项正文写进 description、label 整个没给。label 又是单选 radio 的
    // value，全是 undefined 时与「未选」的组值相等，AntD 会把每个选项都画成已选且点不动。
    const opts = [{ description: ' 就按三层做 ' }, { label: '只做两层' }, { label: '  ' }, 42]
    expect(askQuestionsOf({ question: '选哪个', options: opts }))
      .toEqual([{ question: '选哪个', options: [{ label: '就按三层做' }, { label: '只做两层' }] }])
  })
  it('questions 被模型二次编码成 JSON 字符串时解回来（与后端 _normalize_questions 同口径）', () => {
    const raw = JSON.stringify([{ question: '选哪个', options: ['A', 'B'] }])
    expect(askQuestionsOf({ questions: raw }))
      .toEqual([{ question: '选哪个', options: [{ label: 'A' }, { label: 'B' }] }])
  })
  it('questions 是坏 JSON 字符串时按无题处理，不抛错', () => {
    expect(askQuestionsOf({ questions: '[{"question":' })).toEqual([])
  })
  it('模型按 Claude 风格在 questions 字符串里写驼峰 multiSelect 时也认（线上实跑形状）', () => {
    // 2026-12-28 线上实撞：questions 是 JSON 字符串、多选标记写成 multiSelect: true，
    // 只认 snake_case 会让多选题静默退化成单选（与后端 _normalize_question 同口径）。
    const raw = JSON.stringify([{
      header: '重点取舍',
      question: '选哪些',
      multiSelect: true,
      options: [{ label: '甲', description: 'A' }, { label: '乙' }],
    }])
    expect(askQuestionsOf({ questions: raw })).toEqual([{
      question: '选哪些',
      options: [{ label: '甲', description: 'A' }, { label: '乙' }],
      multi_select: true,
    }])
  })
  it('顶层旧参数的驼峰 multiSelect 同样认', () => {
    expect(askQuestionsOf({ question: '选哪些', options: ['甲'], multiSelect: true }))
      .toEqual([{ question: '选哪些', options: [{ label: '甲' }], multi_select: true }])
  })
  it('没有题目就返回空列表（卡片不渲染，落回折叠块）', () => {
    expect(askQuestionsOf({})).toEqual([])
    expect(askQuestionsOf(null)).toEqual([])
    expect(askQuestionsOf({ questions: [] })).toEqual([])
  })
})

// 确认卡的同构：待答态靠事件打在调用行上的标记（重连时 hub 补发同一份），已答态完全靠
// 结果行里的 confirm 字段。所以结果到达后实时记录必须与历史行逐字相同——标记不能残留，
// 否则实时记录比历史多两个键（标记不落库），同构断言就此叉开。
describe('实时 ≡ 历史（带确认的写入执行）', () => {
  const WRITE_ARGS = { path: 'a.txt', content: 'hi' }
  const RESULT = { ok: true, confirm: 'approved' }

  function liveFromEvents() {
    const s = { messages: [], streamingContent: '', streamingThinking: '', toolProgress: null }
    s.messages.push({ role: 'user', content: '写个文件', attachments: [], client_msg_id: 'm1' })
    for (const ev of [
      { type: 'token', delta: '我来写' },
      { type: 'message_done', content: '我来写' },
      { type: 'tool_call', name: 'write_file', args: WRITE_ARGS },
      { type: 'confirm_request', tool: 'write_file', args: WRITE_ARGS },
      { type: 'tool_result', name: 'write_file', result: RESULT },
      { type: 'token', delta: '写好了' },
      { type: 'message_done', content: '写好了' },
    ]) applyEvent(s, ev)
    return s.messages
  }

  function historyFromDb() {
    return [
      { id: 1, seq: 1, role: 'user', content: '写个文件', attachments: [], created_at: 't1' },
      {
        id: 2, seq: 2, role: 'assistant', content: '我来写', reasoning: null,
        tool_args: {
          tool_calls: [{
            id: 'c1', type: 'function',
            function: { name: 'write_file', arguments: JSON.stringify(WRITE_ARGS) },
          }],
        },
      },
      { id: 3, seq: 3, role: 'tool', tool_call_id: 'c1', tool_name: 'write_file', tool_result: RESULT },
      { id: 4, seq: 4, role: 'assistant', content: '写好了', reasoning: null },
    ]
  }

  it('归一化后逐条 deep-equal（确认标记不残留在实时记录上）', () => {
    expect(normalizeMessages(liveFromEvents())).toEqual(normalizeMessages(historyFromDb()))
  })

  it('已答态确认卡的状态只从结果行推出，两种来源同判', () => {
    for (const src of [liveFromEvents(), historyFromDb()]) {
      const row = normalizeMessages(src).find((m) => m.name === 'write_file')
      expect(confirmStateOf(row)).toBe('approved')
    }
  })

  it('待答态只认标记：没有结果行、也没有标记的调用行不是确认卡', () => {
    const bare = normalizeMessages([{ role: 'tool', name: 'write_file', args: WRITE_ARGS }])
    expect(confirmStateOf(bare[0])).toBe(null)
    const marked = normalizeMessages([
      { role: 'tool', name: 'write_file', args: WRITE_ARGS, awaitingConfirm: true },
    ])
    expect(confirmStateOf(marked[0])).toBe('pending')
  })
})

// 实时流里 tool_call 先建行，ask_user 事件随后才到；后者带的是后端规整过的题目。
// 早期实现「已有行就不动」，规整数据被丢掉，坏参数行于是永远画不出卡片。
describe('ask_user 事件用规整题目覆盖调用行', () => {
  const CANONICAL = [{ question: '选哪个', options: [{ label: 'A' }] }]

  it('实时：覆盖已开行的参数，不新增重复行', () => {
    const s = { messages: [], streamingContent: '', streamingThinking: '', toolProgress: null }
    applyEvent(s, { type: 'tool_call', name: 'ask_user', args: { questions: '[{"question":"旧"}]' } })
    applyEvent(s, { type: 'ask_user', questions: CANONICAL })
    expect(s.messages).toHaveLength(1)
    expect(s.messages[0].args).toEqual({ questions: CANONICAL })
  })
})

// ---------- 委派卡（ADR-0052 / 规格 2026-11-18-agent-subruns）：子 run 行归并 ----------
// 子 run 行（parent_tool_call_id 非空）不进顶部消息流：按 subrun_index 归组，assistant 行的
// tool_calls 与 tool 行按 tool_call_id 配成步骤，挂到按 callId 认领的 delegate 调用记录上。
// 停止时整批回执丢失——已完成的行由「最后一条纯文本 assistant 行」还原，其余记已中断。
describe('委派卡历史重建', () => {
  const ARGS = { tasks: [
    { title: '调研 A', brief: '看 A' },
    { title: '调研 B', brief: '看 B' },
  ] }
  const RECEIPT = { ok: true, subruns: [
    { index: 0, title: '调研 A', status: 'completed', result: 'A 完成', error: null, rounds_used: 2, tool_calls: 1 },
    { index: 1, title: '调研 B', status: 'completed', result: 'B 完成', error: null, rounds_used: 2, tool_calls: 1 },
  ] }

  function historyRows() {
    return [
      { id: 1, seq: 1, role: 'user', content: '并行调研', created_at: 't1' },
      {
        id: 2, seq: 2, role: 'assistant', content: '我来委派', reasoning: null,
        tool_args: { tool_calls: [{
          id: 'cd', type: 'function',
          function: { name: 'delegate', arguments: JSON.stringify(ARGS) },
        }] },
      },
      // 子 run 0：中间文本 + 一次工具调用 + 收尾答案
      {
        id: 3, seq: 3, role: 'assistant', content: '先读 A', reasoning: null,
        parent_tool_call_id: 'cd', subrun_index: 0,
        tool_args: { tool_calls: [{
          id: 's0', type: 'function',
          function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
        }] },
      },
      { id: 4, seq: 4, role: 'tool', tool_call_id: 's0', tool_name: 'read_file',
        tool_result: { ok: true }, parent_tool_call_id: 'cd', subrun_index: 0 },
      { id: 5, seq: 5, role: 'assistant', content: 'A 完成', reasoning: null,
        parent_tool_call_id: 'cd', subrun_index: 0 },
      // 子 run 1：工具轮无文本，收尾答案
      {
        id: 6, seq: 6, role: 'assistant', content: null, reasoning: null,
        parent_tool_call_id: 'cd', subrun_index: 1,
        tool_args: { tool_calls: [{
          id: 's1', type: 'function',
          function: { name: 'search', arguments: '{"q":"b"}' },
        }] },
      },
      { id: 7, seq: 7, role: 'tool', tool_call_id: 's1', tool_name: 'search',
        tool_result: { hits: [] }, parent_tool_call_id: 'cd', subrun_index: 1 },
      { id: 8, seq: 8, role: 'assistant', content: 'B 完成', reasoning: null,
        parent_tool_call_id: 'cd', subrun_index: 1 },
      // 回执行在整批落定后才写：seq 天然在子 run 行之后，按 tool_call_id 认领不受顺序影响
      { id: 9, seq: 9, role: 'tool', tool_call_id: 'cd', tool_name: 'delegate', tool_result: RECEIPT },
    ]
  }

  it('子 run 行不着顶：并入 delegate 记录、按 index 排序、步骤同体', () => {
    const out = normalizeMessages(historyRows())
    expect(out.map((m) => m.role)).toEqual(['user', 'assistant', 'tool'])
    const d = out[2]
    expect(d.name).toBe('delegate')
    expect(d.args).toEqual(ARGS)
    expect(d.result).toEqual(RECEIPT)
    expect(d.subruns).toEqual([
      { index: 0, title: '调研 A', status: 'completed', result: 'A 完成',
        texts: ['先读 A', 'A 完成'],
        steps: [{ name: 'read_file', args: { path: 'a.txt' }, result: { ok: true } }] },
      { index: 1, title: '调研 B', status: 'completed', result: 'B 完成',
        texts: ['B 完成'],
        steps: [{ name: 'search', args: { q: 'b' }, result: { hits: [] } }] },
    ])
  })

  function liveFromEvents() {
    const s = { messages: [], streamingContent: '', streamingThinking: '', toolProgress: null }
    s.messages.push({ role: 'user', content: '并行调研', attachments: [], client_msg_id: 'm1' })
    for (const ev of [
      { type: 'token', delta: '我来委派' },
      { type: 'message_done', content: '我来委派' },
      { type: 'tool_call', name: 'delegate', args: ARGS },
      { type: 'subrun_start', index: 1, title: '调研 B' },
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
      { type: 'tool_result', name: 'delegate', result: RECEIPT },
    ]) applyEvent(s, ev)
    return s.messages
  }

  it('实时 ≡ 历史（整批完成）：两条路径归一化后逐字段相等', () => {
    expect(normalizeMessages(liveFromEvents())).toEqual(normalizeMessages(historyRows()))
  })

  it('实时 ≡ 历史（中途停止）：已完成的行还原回执摘要，其余行已中断', () => {
    const cancelledReceipt = { cancelled: true }
    const live = (() => {
      const s = { messages: [], streamingContent: '', streamingThinking: '', toolProgress: null }
      for (const ev of [
        { type: 'token', delta: '我来委派' },
        { type: 'message_done', content: '我来委派' },
        { type: 'tool_call', name: 'delegate', args: ARGS },
        { type: 'subrun_start', index: 0, title: '调研 A' },
        { type: 'subrun_text', index: 0, content: '先读' },
        { type: 'subrun_tool_call', index: 0, name: 'read_file', args: { path: 'a.txt' } },
        { type: 'subrun_start', index: 1, title: '调研 B' },
        { type: 'subrun_text', index: 1, content: 'B 已答完' },
        { type: 'subrun_done', index: 1, status: 'completed' },
        { type: 'tool_result', name: 'delegate', result: cancelledReceipt },
      ]) applyEvent(s, ev)
      return s.messages
    })()
    // 停止时的历史：没有整批回执，子 run 0 只有一条带工具调用的 assistant 行（工具行没写）
    const history = [
      {
        id: 2, seq: 2, role: 'assistant', content: '我来委派', reasoning: null,
        tool_args: { tool_calls: [{
          id: 'cd', type: 'function',
          function: { name: 'delegate', arguments: JSON.stringify(ARGS) },
        }] },
      },
      {
        id: 3, seq: 3, role: 'assistant', content: '先读', reasoning: null,
        parent_tool_call_id: 'cd', subrun_index: 0,
        tool_args: { tool_calls: [{
          id: 's0', type: 'function',
          function: { name: 'read_file', arguments: '{"path":"a.txt"}' },
        }] },
      },
      { id: 4, seq: 4, role: 'assistant', content: 'B 已答完', reasoning: null,
        parent_tool_call_id: 'cd', subrun_index: 1 },
      { id: 9, seq: 9, role: 'tool', tool_call_id: 'cd', tool_name: 'delegate',
        tool_result: cancelledReceipt },
    ]
    const hist = normalizeMessages(history)
    expect(normalizeMessages(live)).toEqual(hist)
    expect(hist[1].subruns).toEqual([
      { index: 0, title: '调研 A', status: 'cancelled', texts: ['先读'],
        steps: [{ name: 'read_file', args: { path: 'a.txt' } }] },
      { index: 1, title: '调研 B', status: 'completed', result: 'B 已答完', texts: ['B 已答完'] },
    ])
  })
})

describe('压缩留痕的文案单点', () => {
  it('历史投影行只有 kind、没有正文时，按 kind 补出文案', () => {
    const [m] = normalizeMessages([{ id: null, seq: 2, role: 'notice', kind: 'compacted', content: null }])
    expect(m.content).toBe(NOTICE_TEXT.compacted)
  })
  it('后端自带正文的提示条（skip 文案）不被覆盖', () => {
    const [m] = normalizeMessages([{ role: 'notice', content: '历史消息不足，暂无需压缩' }])
    expect(m.content).toBe('历史消息不足，暂无需压缩')
  })
})

describe('变更详情的记录 id 随归一化留下', () => {
  it('聊天流里那条内联 diff 的跳转入口只认这个 id（渲染走归一化后的记录，漏传就等于没有入口）', () => {
    const [m] = normalizeMessages([{
      role: 'tool', name: 'write_file', diff: '--- a/a.txt', diff_path: 'a.txt',
      diff_action: 'create', diff_change_id: 345,
    }])
    expect(m.diff).toBe('--- a/a.txt')
    expect(m.diff_change_id).toBe(345)
  })

  it('边界：没有 id（不落库的调用点）时不编造，跳转入口自然不出现', () => {
    const [m] = normalizeMessages([{ role: 'tool', name: 'write_file', diff: '--- a/a.txt', diff_change_id: null }])
    expect('diff_change_id' in m).toBe(false)
  })
})

describe('assistantIdOf（票 009 回到本轮之前）', () => {
  it('历史行与实时 message_done 都带 id，但记录本体形状不变（同构红线）', async () => {
    const { assistantIdOf } = await import('./messageModel')
    const hist = normalizeMessages([{ id: 42, role: 'assistant', content: '好了' }])[0]
    const live = normalizeMessages([{ id: 42, role: 'assistant', content: '好了' }])[0]
    expect(assistantIdOf(hist)).toBe(42)
    expect(assistantIdOf(live)).toBe(42)
    expect(Object.keys(hist).sort()).toEqual(['content', 'role'])
    const plain = normalizeMessages([{ role: 'assistant', content: '好了' }])[0]
    expect(assistantIdOf(plain)).toBeNull()
  })
})
