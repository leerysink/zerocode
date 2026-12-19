// @vitest-environment happy-dom
// ImportWizard（票 002）：只验组件接线——探测成功/失败的呈现分支、按钮按住的条件、
// 提交载荷的键名，以及「未导入的凭据要把用户指向环境变量」这条文案真的出现。
// 校验判据本体在 utils/importForm.test.js 与后端，这里不重复。
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  api: { probeImport: vi.fn(), probeImportConnections: vi.fn(), probeImportComponents: vi.fn() },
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


describe('外部直连：连接表单与两侧预检（票 010-E）', () => {
  async function externalReady() {
    mocks.api.probeImport.mockResolvedValue({ data: DRAFT })
    const w = mountWizard()
    await w.vm.upload({ name: 'x.zip' })
    await flushPromises()
    w.vm.form.name = '订单中心'
    w.vm.form.slug = 'order'
    w.vm.form.dbMode = 'external'
    await flushPromises()
    return w
  }

  function fill(w, devDb, prodDb) {
    w.vm.conns.dev = { ...w.vm.conns.dev, host: '10.0.0.5', port: '5432',
      database: devDb, user: 'ro', engine: 'postgres', container_host: 'host.docker.internal' }
    w.vm.conns.prod = { ...w.vm.conns.prod, host: '10.0.0.5', port: '5432',
      database: prodDb, user: 'rw', engine: 'postgres', container_host: 'host.docker.internal' }
    w.vm.passwords.dev = 'pw-dev'
    w.vm.passwords.prod = 'pw-prod'
  }

  it('选了平台托管就没有连接表单，载荷里也不带 dbs', async () => {
    const w = await externalReady()
    expect(w.find('.zc-import-conns').exists()).toBe(true)
    w.vm.form.dbMode = ''
    await flushPromises()
    expect(w.find('.zc-import-conns').exists()).toBe(false)
    const btn = w.findAll('.stub-btn').at(-1)
    await btn.trigger('click')
    const [payload] = w.emitted('confirmed')[0]
    expect(payload).not.toHaveProperty('dbs')
    expect(payload).not.toHaveProperty('db_passwords')
  })

  it('dev 与 prod 填成同一个库时按钮按住，并当场说出原因', async () => {
    const w = await externalReady()
    fill(w, 'orders', 'orders')
    await flushPromises()
    expect(w.vm.connProblems.join('；')).toContain('同一个库')
    const btn = w.findAll('.stub-btn').at(-1)
    expect(btn.attributes('disabled')).toBeDefined()
    await btn.trigger('click')
    expect(w.emitted('confirmed')).toBeUndefined()
    expect(w.find('.zc-import-conn-bad').text()).toContain('同一个库')
  })

  it('填对之后提交：dbs 进载荷、口令只走 db_passwords', async () => {
    const w = await externalReady()
    fill(w, 'orders_dev', 'orders_prod')
    await flushPromises()
    const btn = w.findAll('.stub-btn').at(-1)
    expect(btn.attributes('disabled')).toBeUndefined()
    await btn.trigger('click')
    const [payload] = w.emitted('confirmed')[0]
    expect(payload.db_mode).toBe('external')
    expect(payload.dbs.dev.database).toBe('orders_dev')
    expect(payload.dbs.prod.container_host).toBe('host.docker.internal')
    expect(JSON.stringify(payload.dbs)).not.toContain('pw-dev')   // app.json 里不能有口令
    expect(payload.db_passwords).toEqual({ dev: 'pw-dev', prod: 'pw-prod' })
  })

  it('预检分侧渲染：容器那一侧失败要看得见，不能被宿主的全绿盖掉', async () => {
    const w = await externalReady()
    fill(w, 'orders_dev', 'orders_prod')
    await flushPromises()
    mocks.api.probeImportConnections.mockResolvedValue({ data: {
      ok: false, message: 'dev 侧的库预检没通过（来源没放开，应用容器这一侧）',
      fix: '在 pg_hba.conf 放开容器出口地址；平台不会代你执行',
      host: { dev: { ok: true, layer: 'handshake' }, prod: { ok: true, layer: 'handshake' } },
      container: { dev: { ok: false, reason: 'source', layer: 'handshake', detail: 'no pg_hba' },
                   prod: { ok: true, layer: 'handshake' } },
    } })
    await w.vm.checkConnections()
    await flushPromises()
    const txt = w.find('.zc-import-preflight').text()
    expect(txt).toContain('来源没放开')
    expect(txt).toContain('应用容器')
    expect(txt).toContain('pg_hba')
    expect(w.findAll('.zc-import-preflight li').length).toBe(6)   // 摘要 + 修法 + 四侧
    // 预检不通过不拦提交：用户可能明知内网限制（拦下来等于逼他改拓扑）
    expect(w.findAll('.stub-btn').at(-1).attributes('disabled')).toBeUndefined()
  })

  it('预检请求本身失败时不留下半截报告', async () => {
    const w = await externalReady()
    fill(w, 'orders_dev', 'orders_prod')
    await flushPromises()
    mocks.api.probeImportConnections.mockRejectedValue({ response: { data: { detail: '缺 prod' } } })
    await w.vm.checkConnections()
    await flushPromises()
    expect(w.vm.report).toBeNull()
    expect(mocks.antd.message.error).toHaveBeenCalledWith('缺 prod')
  })

  it('关窗复位把连接表单与报告一起清掉（下次打开不许带着上一个应用的口令）', async () => {
    const w = await externalReady()
    fill(w, 'orders_dev', 'orders_prod')
    await flushPromises()
    mocks.api.probeImportConnections.mockResolvedValue({ data: { ok: true, message: '都通' } })
    await w.vm.checkConnections()
    await flushPromises()
    w.vm.close()
    expect(w.vm.passwords.dev).toBe('')
    expect(w.vm.conns.dev.host).toBe('')
    expect(w.vm.report).toBeNull()
    expect(w.vm.form.dbMode).toBe('')
  })
})

describe('外部组件（可选，票 006）', () => {
  async function ready() {
    mocks.api.probeImport.mockResolvedValue({ data: DRAFT })
    const w = mountWizard()
    await w.vm.upload({ name: 'x.zip' })
    await flushPromises()
    w.vm.form.name = '订单中心'
    w.vm.form.slug = 'order'
    await flushPromises()
    return w
  }

  it('不填组件时提交载荷与今天逐字段相同（不带 comps / comp_passwords）', async () => {
    const w = await ready()
    await w.findAll('.stub-btn').at(-1).trigger('click')
    const [payload] = w.emitted('confirmed')[0]
    expect(payload).not.toHaveProperty('comps')
    expect(payload).not.toHaveProperty('comp_passwords')
  })

  it('加一个组件并提交：comps/comp_passwords 进载荷，口令不进 comps', async () => {
    const w = await ready()
    await w.find('[data-test="wiz-comp-add"]').trigger('click')
    await w.find('[data-test="wiz-comp-name"]').setValue('mq')
    await w.find('[data-test="wiz-host-dev"]').setValue('10.0.0.5')
    await w.find('[data-test="wiz-iso-dev"]').setValue('/dev')
    await w.find('[data-test="wiz-host-prod"]').setValue('10.0.1.5')
    await w.find('[data-test="wiz-iso-prod"]').setValue('/prod')
    await w.find('[data-test="wiz-pw-dev"]').setValue('secret')
    await flushPromises()
    await w.findAll('.stub-btn').at(-1).trigger('click')
    const [payload] = w.emitted('confirmed')[0]
    expect(payload.comps.mq.dev).toEqual({
      host: '10.0.0.5', port: 5672, vhost: '/dev',
      container_host: 'host.docker.internal', engine: 'rabbitmq',
    })
    expect(payload.comps.mq.prod.vhost).toBe('/prod')
    expect(JSON.stringify(payload.comps)).not.toContain('secret')
    expect(payload.comp_passwords).toEqual({ mq: { dev: 'secret' } })
  })

  it('自定义引擎：选「自定义」填标识提交，comps 带引擎标识与端口', async () => {
    const w = await ready()
    await w.find('[data-test="wiz-comp-add"]').trigger('click')
    await w.find('[data-test="wiz-comp-name"]').setValue('cache')
    await w.find('[data-test="wiz-comp-engine"]').setValue('custom')
    await w.find('[data-test="wiz-comp-engine-id"]').setValue('ollama')
    await w.find('[data-test="wiz-host-dev"]').setValue('10.0.0.11')
    await w.find('[data-test="wiz-host-prod"]').setValue('10.0.1.11')
    const ports = w.findAll('.zc-import-comp input[size="6"]')
    await ports.at(0).setValue('11434')
    await ports.at(1).setValue('11434')
    await flushPromises()
    await w.findAll('.stub-btn').at(-1).trigger('click')
    const [payload] = w.emitted('confirmed')[0]
    expect(payload.comps.cache.dev).toEqual({
      host: '10.0.0.11', port: 11434,
      container_host: 'host.docker.internal', engine: 'ollama',
    })
    expect(payload.comps.cache.prod.engine).toBe('ollama')
  })

  it('自定义引擎缺端口/未填标识时确认被按住并显示原因', async () => {
    const w = await ready()
    await w.find('[data-test="wiz-comp-add"]').trigger('click')
    await w.find('[data-test="wiz-comp-name"]').setValue('cache')
    await w.find('[data-test="wiz-comp-engine"]').setValue('custom')
    await w.find('[data-test="wiz-host-dev"]').setValue('10.0.0.11')
    await w.find('[data-test="wiz-host-prod"]').setValue('10.0.1.11')
    await flushPromises()
    const btn = w.findAll('.stub-btn').at(-1)
    expect(btn.attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="wiz-comp-bad"]').text()).toContain('没填引擎标识')
  })

  it('预检调用 probeImportComponents 并把结果画出来', async () => {
    mocks.api.probeImportComponents.mockResolvedValue({
      data: {
        mq: {
          ok: false, message: '组件 mq 的 prod 侧预检没通过',
          host: { dev: { ok: true, layer: 'tcp' } },
          container: { dev: { ok: true, layer: 'tcp' } },
        },
      },
    })
    const w = await ready()
    await w.find('[data-test="wiz-comp-add"]').trigger('click')
    await w.find('[data-test="wiz-comp-name"]').setValue('mq')
    await w.find('[data-test="wiz-host-dev"]').setValue('10.0.0.5')
    await w.find('[data-test="wiz-host-prod"]').setValue('10.0.1.5')
    await w.find('[data-test="wiz-comp-probe"]').trigger('click')
    await flushPromises()
    expect(mocks.api.probeImportComponents).toHaveBeenCalledTimes(1)
    const report = w.find('.zc-import-comps .zc-import-preflight').text()
    expect(report).toContain('mq')
  })

  it('组件不合法时「确认清单」按住并显示原因', async () => {
    const w = await ready()
    await w.find('[data-test="wiz-comp-add"]').trigger('click')
    await w.find('[data-test="wiz-comp-name"]').setValue('mq')
    await flushPromises()
    const btn = w.findAll('.stub-btn').at(-1)
    expect(btn.attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="wiz-comp-bad"]').text()).toContain('dev 侧缺少地址')
  })
})
