// @vitest-environment happy-dom
// ImportWizard（票 002）：只验组件接线——探测成功/失败的呈现分支、按钮按住的条件、
// 提交载荷的键名，以及「未导入的凭据要把用户指向环境变量」这条文案真的出现。
// 校验判据本体在 utils/importForm.test.js 与后端，这里不重复。
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  api: { probeImport: vi.fn() },
  antd: { message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } },
}))
vi.mock('../api', () => mocks.api)
vi.mock('ant-design-vue', () => mocks.antd)

import ImportWizard from './ImportWizard.vue'

const STUBS = {
  'a-modal': {
    name: 'a-modal', props: { open: { type: Boolean, default: false } },
    emits: ['update:open'],
    render() {
      if (!this.open) return null
      return h('div', { class: 'stub-modal' }, this.$slots.default?.())
    },
  },
  'a-steps': { name: 'a-steps', props: ['current', 'items'], render: () => h('div') },
  'a-form': { name: 'a-form', render() { return h('div', this.$slots.default?.()) } },
  'a-form-item': {
    name: 'a-form-item', props: ['label', 'help', 'required'],
    render() { return h('label', [this.label, this.$slots.default?.()]) },
  },
  'a-input': {
    name: 'a-input', props: { value: { type: String, default: '' } },
    emits: ['update:value'],
    render() {
      return h('input', { class: 'stub-input', value: this.value,
        onInput: (e) => this.$emit('update:value', e.target.value) })
    },
  },
  'a-button': {
    name: 'a-button', props: { disabled: { type: Boolean, default: false }, loading: { type: Boolean, default: false }, type: String },
    emits: ['click'],
    render() {
      return h('button', { class: 'stub-btn', disabled: this.disabled,
        onClick: (e) => this.$emit('click', e) }, this.$slots.default?.())
    },
  },
  'a-upload': {
    name: 'a-upload', props: ['accept'],
    render() { return h('div', { class: 'stub-upload' }, this.$slots.default?.()) },
  },
  'a-alert': {
    name: 'a-alert', props: ['type', 'message', 'description', 'showIcon'],
    render() {
      return h('div', { class: `stub-alert ${this.type}` }, `${this.message}|${this.description}`)
    },
  },
}

const DRAFT = {
  probe_id: 'tok1',
  files: 5, bytes: 20480,
  services: [
    { name: 'backend', context: 'backend', expose: false, container_port: 8000,
      dev_mode: 'mount', health: ['/api/health'], needs_confirm: ['command'] },
    { name: 'frontend', context: 'frontend', expose: true, container_port: 80,
      dev_mode: 'mount', health: ['/'], needs_confirm: [] },
  ],
  infra: [{ name: 'appredis', image: 'redis:7-alpine', needs_confirm: ['image'] }],
  sql: [{ path: 'db/init.sql', bytes: 4096 }],
  skipped: [
    { path: 'node_modules/left-pad/index.js', kind: 'artifact' },
    { path: '.env', kind: 'secret' },
    { path: 'app.json', kind: 'reserved' },
  ],
  notes: ['探测完成'],
}

function mountWizard() {
  return mount(ImportWizard, { props: { open: true }, global: { stubs: STUBS } })
}

beforeEach(() => { vi.clearAllMocks() })

describe('第一步：上传与探测', () => {
  it('未探测时只有上传区，没有草稿表', () => {
    const w = mountWizard()
    expect(w.find('.stub-upload').exists()).toBe(true)
    expect(w.find('.zc-import-table').exists()).toBe(false)
  })

  it('onPick 返回 false：拦住 a-upload 自带的 XHR', () => {
    const w = mountWizard()
    mocks.api.probeImport.mockResolvedValue({ data: DRAFT })
    expect(w.vm.onPick({ name: 'x.zip' })).toBe(false)
  })

  it('探测成功后进入第二步并渲染服务行，入口排最前', async () => {
    mocks.api.probeImport.mockResolvedValue({ data: DRAFT })
    const w = mountWizard()
    await w.vm.upload({ name: 'x.zip' })
    await flushPromises()
    expect(w.vm.step).toBe(1)
    const names = w.findAll('.zc-import-table tbody tr').map((r) => r.text())
    expect(names[0]).toContain('frontend')
    expect(names[0]).toContain('入口')
    expect(names[1]).toContain('backend')
    expect(names[2]).toContain('appredis')
  })

  it('后端给了中文原因就用它，不给才用兜底文案', async () => {
    mocks.api.probeImport.mockRejectedValue({ response: { data: { detail: '导入包含符号链接条目' } } })
    const w = mountWizard()
    await w.vm.upload({ name: 'x.zip' })
    await flushPromises()
    expect(mocks.antd.message.error).toHaveBeenCalledWith('导入包含符号链接条目')
    expect(w.vm.step).toBe(0)          // 失败不跳步，用户还能重传
  })

  it('网络层报错（没有 response）时不显示 undefined', async () => {
    mocks.api.probeImport.mockRejectedValue(new Error('boom'))
    const w = mountWizard()
    await w.vm.upload({ name: 'x.zip' })
    await flushPromises()
    expect(mocks.antd.message.error).toHaveBeenCalledWith('探测失败，请确认这是一个项目源码包')
  })
})

describe('第二步：草稿确认', () => {
  async function ready(props = {}) {
    mocks.api.probeImport.mockResolvedValue({ data: DRAFT })
    const w = mountWizard()
    await w.vm.upload({ name: 'x.zip' })
    await flushPromises()
    w.vm.form.name = props.name ?? '订单中心'
    w.vm.form.slug = props.slug ?? 'order'
    await flushPromises()
    return w
  }

  it('标识非法时「确认清单」按住不给后端送一次必然 400', async () => {
    const w = await ready({ slug: 'Bad_Slug' })
    const btn = w.findAll('.stub-btn').at(-1)
    expect(btn.attributes('disabled')).toBeDefined()
    await btn.trigger('click')
    expect(w.emitted('confirmed')).toBeUndefined()
  })

  it('合法草稿提交的载荷是清单键名，且不含 needs_confirm', async () => {
    const w = await ready()
    const btn = w.findAll('.stub-btn').at(-1)
    expect(btn.attributes('disabled')).toBeUndefined()
    await btn.trigger('click')
    // emitted 返回「参数数组的数组」：一次 emit 一个参数时要再下钻一层
    const [payload] = w.emitted('confirmed')[0]
    expect(payload.probe_id).toBe('tok1')
    expect(payload.services.map((s) => s.name).sort()).toEqual(['backend', 'frontend'])
    expect(payload.services[0]).not.toHaveProperty('needs_confirm')
    expect(payload.services[0]).toHaveProperty('container_port')
    // 反向半边（ADR-0083）：向导不再往提交载荷里带任何 SQL 选择
    expect(payload).not.toHaveProperty('sql_file')
    expect(payload).not.toHaveProperty('sql')
  })

  it('包里的 .sql 只报「有哪些」，不许承诺「选一个去执行」', async () => {
    const w = await ready()
    const line = w.find('.zc-import-sql').text()
    expect(line).toContain('1 个 .sql')
    expect(line).toContain('不会自动执行')
    expect(line).not.toContain('初始化 SQL')
    expect(line).not.toContain('下一步')
  })

  it('未导入的凭据要把用户指向环境变量——只说「已跳过」等于交付一个连不上库的应用', async () => {
    const w = await ready()
    const secret = w.find('.zc-import-skip.secret').text()
    expect(secret).toContain('.env')
    expect(secret).toContain('环境变量')
  })

  it('平台保留名单独成条，不与构建产物混在一起', async () => {
    const w = await ready()
    expect(w.find('.zc-import-skipped').text()).toContain('app.json')
  })

  it('待确认读数把服务与基础设施的项数合在一起', async () => {
    const w = await ready()
    // 两个类名都要点号：`.stub-alert warning` 里的 warning 无点是**标签**选择器，永远选不中
    const warn = w.findAll('.stub-alert.warning').map((a) => a.text()).join()
    expect(warn).toContain('2 处探测结果需要确认')   // backend.command + appredis.image
  })

  it('重新上传回到第一步但不清掉已填的名称与标识', async () => {
    const w = await ready({ name: '留名', slug: 'keep' })
    w.findAll('.stub-btn')[0].element.click()
    await flushPromises()
    expect(w.vm.step).toBe(0)
    expect(w.vm.form.name).toBe('留名')
    expect(w.vm.form.slug).toBe('keep')
  })

  it('关闭时复位，下一次打开不会带着上一次的草稿', async () => {
    const w = await ready()
    w.vm.close()
    expect(w.emitted('update:open').at(-1)).toEqual([false])
    expect(w.vm.draft).toBeNull()
    expect(w.vm.step).toBe(0)
  })
})
