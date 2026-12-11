// @vitest-environment happy-dom
// 预览日志面板接线：REST 拉历史 + /ws/deploy/{id} 追实时（seq 去重）、状态跟手、复制与清空。
//
// WS 用假实现（FakeWS）驱动：组件只认 onopen/onmessage/onclose 三个回调，
// 测试据此模拟「服务端推了一帧」，不去碰真网络。
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const appLogs = vi.fn()
vi.mock('../api', () => ({
  appLogs: (...args) => appLogs(...args),
  deployWsUrl: (id) => `ws://t/ws/deploy/${id}`,
}))

import DeployLogPanel from './DeployLogPanel.vue'

class FakeWS {
  static instances = []
  constructor(url) {
    this.url = url
    this.closed = false
    FakeWS.instances.push(this)
  }
  close() { this.closed = true }
  emit(obj) { this.onmessage && this.onmessage({ data: JSON.stringify(obj) }) }
}

const lineRows = [
  { seq: 1, ts: '2026-09-20T22:27:58+08:00', source: 'platform', service: '平台',
    line: '[zerocode] ✓ 预览已就绪 http://localhost:8213' },
  { seq: 0, ts: '2026-09-20T22:27:59+08:00', source: 'container', service: 'backend',
    line: 'INFO:     Uvicorn running on http://0.0.0.0:8000' },
]

function stubs() {
  return {
    'a-space': { template: '<div><slot /></div>' },
    'a-tag': { template: '<span><slot /></span>', props: ['color'] },
    // a-button 用原生 button 桩：不声明 emits，@click 作为 attr 继承落到根元素，trigger 才等价真点击
    'a-button': { template: '<button><slot /></button>', props: ['size', 'loading'] },
    'a-checkbox': { template: '<label><slot /></label>', props: ['checked'],
                    emits: ['update:checked'] },
    // a-segmented 用可点击的桩：真组件靠 v-model:value，测试要的是「点了哪一段」这件事可观察
    'a-segmented': {
      props: ['value', 'options'], emits: ['update:value'],
      template: '<div class="zc-seg"><span v-for="o in options" :key="o.value" class="zc-seg-item"'
                + ' @click="$emit(\'update:value\', o.value)">{{ o.value }}</span></div>',
    },
    // a-select 用原生 select 桩：setValue 驱动的就是 v-model:value 那一跳
    'a-select': {
      props: ['value', 'options'], emits: ['update:value'],
      template: '<select class="zc-sel" :value="value"'
                + ' @change="$emit(\'update:value\', $event.target.value)">'
                + '<option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option>'
                + '</select>',
    },
  }
}

async function mountPanel(props = {}) {
  const w = mount(DeployLogPanel, {
    props: { appId: 5, appName: '陌如玉', active: true, ...props },
    global: { stubs: stubs() },
  })
  await flushPromises()
  return w
}

beforeEach(() => {
  FakeWS.instances = []
  appLogs.mockReset()
  appLogs.mockResolvedValue({ data: { lines: lineRows, note: '', status: 'running',
                                      url: 'http://localhost:8213', last_seq: 1 } })
  globalThis.WebSocket = FakeWS
  Object.defineProperty(globalThis.navigator, 'clipboard',
                        { value: { writeText: vi.fn().mockResolvedValue(undefined) },
                          configurable: true })
})

describe('DeployLogPanel', () => {
  it('打开即拉历史并渲染两路来源的行', async () => {
    const w = await mountPanel()
    expect(appLogs).toHaveBeenCalledTimes(1)
    expect(appLogs).toHaveBeenCalledWith(5, 'dev', 300, 0, undefined, undefined)
    const rows = w.findAll('.zc-dlog-line')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('[zerocode] ✓ 预览已就绪')
    expect(rows[0].classes()).toContain('ok')       // 成功行绿色
    expect(rows[1].classes()).toContain('out')      // 容器输出走中性色
  })

  it('WS 的 runtime_log 逐行上屏，重复 seq 不双份', async () => {
    const w = await mountPanel()
    const sock = FakeWS.instances[0]
    expect(sock.url).toBe('ws://t/ws/deploy/5')
    sock.onopen()
    await flushPromises()                                      // 状态翻转要等一次渲染
    expect(w.text()).toContain('实时')

    sock.emit({ type: 'runtime_log', env: 'dev', seq: 2, line: '[zerocode] ▶ 停止预览（dev）' })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line')).toHaveLength(3)

    sock.emit({ type: 'runtime_log', env: 'dev', seq: 1, line: '[zerocode] ✓ 预览已就绪 http://localhost:8213' })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line')).toHaveLength(3)    // REST 历史里已有 seq=1 → 丢弃

    sock.emit({ type: 'ping' })
    sock.emit({ type: 'hello', app_id: 5 })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line')).toHaveLength(3)    // 非日志帧不进面板
  })

  it('dev_status 只改状态标签，migrate_result 补一行中文摘要', async () => {
    const w = await mountPanel()
    const sock = FakeWS.instances[0]
    sock.emit({ type: 'dev_status', status: 'starting' })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line')).toHaveLength(2)
    expect(w.text()).toContain('启动中…')

    sock.emit({ type: 'migrate_result', env: 'dev', ok: false, log: 'FAIL V1.sql' })
    await flushPromises()
    const last = w.findAll('.zc-dlog-line').at(-1)
    expect(last.text()).toContain('✗ 迁移失败（dev）')
    expect(last.classes()).toContain('err')
  })

  it('dev_reset_result 补一行重建结果摘要（成功 ok / 失败 err）', async () => {
    const w = await mountPanel()
    const sock = FakeWS.instances[0]
    sock.emit({ type: 'dev_reset_result', env: 'dev', ok: true, code: 0 })
    await flushPromises()
    const last = w.findAll('.zc-dlog-line').at(-1)
    expect(last.text()).toContain('✓ dev 库重建完成（dev）')
    expect(last.classes()).toContain('ok')
    sock.emit({ type: 'dev_reset_result', env: 'dev', ok: false, code: -1 })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line').at(-1).text()).toContain('✗ dev 库重建失败（dev）')
  })

  it('note 与失败原因照面：Docker 没开也能看到平台步骤行', async () => {
    appLogs.mockResolvedValue({ data: { lines: [lineRows[0]],
                                        note: '容器日志暂不可用：Docker 未启动或不可用',
                                        status_dev: 'stopped', last_seq: 1 } })
    const w = await mountPanel()
    expect(w.find('.zc-dlog-note').text()).toContain('Docker 未启动')
    expect(w.findAll('.zc-dlog-line')).toHaveLength(1)
  })

  it('复制全部导出纯文本；清空视图只清屏不丢服务端历史', async () => {
    const w = await mountPanel()
    await w.findAll('button')[1].trigger('click')
    expect(globalThis.navigator.clipboard.writeText).toHaveBeenCalledTimes(1)
    const text = globalThis.navigator.clipboard.writeText.mock.calls[0][0]
    expect(text).toContain('| [zerocode] ✓ 预览已就绪')
    expect(text.split('\n')).toHaveLength(2)

    await w.findAll('button')[2].trigger('click')
    expect(w.findAll('.zc-dlog-line')).toHaveLength(0)
    expect(w.text()).toContain('暂无日志')
  })

  it('边界：http + IP 访问控制台（navigator.clipboard 不存在）→ 复制全部降级仍能成', async () => {
    // 面板原先裸调 navigator.clipboard，用 http://<服务器 IP>:8100 看日志时每次点都是「复制失败」，
    // 而 execCommand 这条路在 http 下是通的（utils/clipboard.js 的降级）。
    Object.defineProperty(globalThis.navigator, 'clipboard', { value: undefined, configurable: true })
    const exec = vi.fn(() => {
      expect(document.querySelector('textarea').value).toContain('| [zerocode] ✓ 预览已就绪')
      return true
    })
    Object.defineProperty(document, 'execCommand', { value: exec, configurable: true })
    try {
      const w = await mountPanel()
      await w.findAll('button')[1].trigger('click')
      await flushPromises()
      expect(exec).toHaveBeenCalledWith('copy')
      expect(w.text()).toContain('已复制')
      expect(w.find('.zc-dlog-note').exists()).toBe(false)
    } finally {
      delete document.execCommand
    }
  })

  it('边界：两条路都不通 → note 教用户手选，不谎称已复制', async () => {
    Object.defineProperty(globalThis.navigator, 'clipboard', { value: undefined, configurable: true })
    Object.defineProperty(document, 'execCommand', { value: vi.fn(() => false), configurable: true })
    try {
      const w = await mountPanel()
      await w.findAll('button')[1].trigger('click')
      await flushPromises()
      expect(w.text()).not.toContain('已复制')
      expect(w.find('.zc-dlog-note').text()).toContain('手动选中')
    } finally {
      delete document.execCommand
    }
  })

  it('关闭抽屉即断开 WS；重新打开会再拉一次并续上', async () => {
    const w = await mountPanel()
    const first = FakeWS.instances[0]
    await w.setProps({ active: false })
    expect(first.closed).toBe(true)
    expect(w.vm.live).toBe(false)

    await w.setProps({ active: true })
    await flushPromises()
    expect(appLogs).toHaveBeenCalledTimes(2)
    expect(FakeWS.instances).toHaveLength(2)
    w.unmount()
    expect(FakeWS.instances[1].closed).toBe(true)
  })

  it('认证拒绝（4401）：不重连，引导去登录页（Ticket 009）', async () => {
    const assign = vi.fn()
    const saved = window.location
    Object.defineProperty(window, 'location', { value: { assign }, writable: true, configurable: true })
    try {
      await mountPanel()
      const sock = FakeWS.instances[0]
      sock.onclose({ code: 4401 })
      expect(assign).toHaveBeenCalledWith('/login')
      // 原重连排在 500ms 后：等过那个窗口，确认没有新连接被 scheduled
      await new Promise((r) => setTimeout(r, 1100))
      expect(FakeWS.instances.length).toBe(1)
    } finally {
      Object.defineProperty(window, 'location', { value: saved, writable: true, configurable: true })
    }
  })

  it('拉取失败不白屏：错误进 note', async () => {
    appLogs.mockRejectedValue({ response: { data: { detail: '应用不存在' } } })
    const w = await mountPanel()
    expect(w.find('.zc-dlog-note').text()).toBe('应用不存在')
  })
})

describe('环境分段（票 002）', () => {
  it('服务端给了两个环境才渲染分段，点 prod 按 prod 重新拉', async () => {
    appLogs.mockResolvedValue({ data: { lines: [], note: '', status: 'running', url: '',
                                        last_seq: 0, envs: ['dev', 'prod'] } })
    const w = await mountPanel()
    const items = w.findAll('.zc-dlog-env .zc-seg-item')
    expect(items).toHaveLength(2)
    await items[1].trigger('click')
    await flushPromises()
    expect(appLogs).toHaveBeenLastCalledWith(5, 'prod', 300, 0, undefined, undefined)
  })

  it('只给了 dev（被共享者）时段不出现，也就点不到 prod', async () => {
    appLogs.mockResolvedValue({ data: { lines: [], note: '', status: 'running', url: '',
                                        last_seq: 0, envs: ['dev'] } })
    const w = await mountPanel()
    expect(w.find('.zc-dlog-env').exists()).toBe(false)
  })

  it('切到 prod 段：dev 的帧不进视图，prod_status 才改状态', async () => {
    appLogs.mockResolvedValue({ data: { lines: [], note: '', status: 'stopped', url: '',
                                        last_seq: 0, envs: ['dev', 'prod'] } })
    const w = await mountPanel()
    await w.findAll('.zc-dlog-env .zc-seg-item')[1].trigger('click')
    await flushPromises()
    const sock = FakeWS.instances[0]
    sock.onopen()
    await flushPromises()
    sock.emit({ type: 'runtime_log', env: 'dev', seq: 7, line: '[zerocode] ✓ 预览已就绪' })
    sock.emit({ type: 'prod_status', status: 'running' })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line')).toHaveLength(0)     // 另一环境的帧被丢弃
    expect(w.text()).toContain('运行中')                     // 本环境的 status 事件生效
  })

  it('dev 段收 dev 行、对 prod 侧事件免疫', async () => {
    appLogs.mockResolvedValue({ data: { lines: lineRows, note: '', status: 'stopped', url: '',
                                        last_seq: 1, envs: ['dev'] } })
    const w = await mountPanel()
    const sock = FakeWS.instances[0]
    sock.onopen()
    await flushPromises()
    sock.emit({ type: 'runtime_log', env: 'prod', seq: 9, line: '[zerocode] ▶ 发布新版本' })
    sock.emit({ type: 'prod_status', status: 'running' })
    await flushPromises()
    expect(w.findAll('.zc-dlog-line')).toHaveLength(2)     // 只剩历史两行
    expect(w.text()).toContain('已停止')                     // prod_status 没改当前段的状态
  })
})

describe('出口遮断（票 004）', () => {
  it('遮断处数从服务端透出（人和 AI 读同一份）', async () => {
    appLogs.mockResolvedValue({ data: { lines: lineRows, note: '', status: 'running', url: '',
                                        last_seq: 1, envs: ['dev'], redacted: 2 } })
    const w = await mountPanel()
    expect(w.text()).toContain('本段已遮断 2 处')
  })

  it('0 处时不挂这块提示，免得每屏都挂一句废话', async () => {
    const w = await mountPanel()                            // beforeEach 的桩没有 redacted
    expect(w.text()).not.toContain('已遮断')
  })
})

describe('时间窗（票 005）', () => {
  it('选 30 分钟就带 since=30m 重新拉（相对量原样透传）', async () => {
    appLogs.mockResolvedValue({ data: { lines: [], note: '', status: 'running', url: '',
                                        last_seq: 0, envs: ['dev'] } })
    const w = await mountPanel()
    const item = w.findAll('.zc-seg-item').find((i) => i.text() === '30m')
    expect(item, '时间窗选项没渲染出来').toBeTruthy()
    await item.trigger('click')
    await flushPromises()
    expect(appLogs).toHaveBeenLastCalledWith(5, 'dev', 300, 0, '30m', undefined)
  })
})

describe('服务筛选（票 006）', () => {
  it('多服务栈出现筛选，选中 backend 后按 services 重新拉', async () => {
    appLogs.mockResolvedValue({ data: { lines: [], note: '', status: 'running', url: '',
                                        last_seq: 0, envs: ['dev'],
                                        services: ['backend', 'frontend'] } })
    const w = await mountPanel()
    const sel = w.find('.zc-sel')
    expect(sel.exists()).toBe(true)
    await sel.setValue('backend')
    await flushPromises()
    expect(appLogs).toHaveBeenLastCalledWith(5, 'dev', 300, 0, undefined, 'backend')
  })

  it('单服务栈不出现筛选（省一个永远只有一项的下拉）', async () => {
    appLogs.mockResolvedValue({ data: { lines: [], note: '', status: 'running', url: '',
                                        last_seq: 0, envs: ['dev'], services: ['frontend'] } })
    const w = await mountPanel()
    expect(w.find('.zc-sel').exists()).toBe(false)
  })
})
