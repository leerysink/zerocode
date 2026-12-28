// @vitest-environment happy-dom
// Task 10：AppsView 发布接线（最小挂载断言）——M2 占位文案撤掉、发布/历史入口上卡、
// 栈闸门（可发布栈放行、名单外的栈置灰带说明；白名单与后端同源，漂移由
// tests/test_deploy_basics.py 钉住）。弹层内部行为在 PublishModal.test 覆盖。
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import TEMPLATE from './AppsView.vue?raw'

const mocks = vi.hoisted(() => ({
  api: {
    listApps: vi.fn(), createApp: vi.fn(), createImportedApp: vi.fn(), validateAppSlug: vi.fn(),
    devStart: vi.fn(), devStop: vi.fn(), devRestart: vi.fn(), devReset: vi.fn(), devStatus: vi.fn(),
    prodStart: vi.fn(), prodStop: vi.fn(), prodRestart: vi.fn(), prodStatus: vi.fn(),
    appUrls: vi.fn(), publishApp: vi.fn(), rollbackApp: vi.fn(),
    appRecords: vi.fn(), deleteRecord: vi.fn(), systemNics: vi.fn(), putConfig: vi.fn(),
    releaseToStore: vi.fn(), renameApp: vi.fn(), deleteApp: vi.fn(), openFolder: vi.fn(),
    storeAddShot: vi.fn(), storeUnlink: vi.fn(), storeUninstall: vi.fn(),
    storeLink: vi.fn(), storeUpgrade: vi.fn(), storeFork: vi.fn(),
    appMetricsCurrent: vi.fn(), appMobile: vi.fn(), uploadMobileApk: vi.fn(),
    appMetricsSummary: vi.fn(),
    listSharedApps: vi.fn(), listUsers: vi.fn(), getAppShare: vi.fn(),
    addAppShare: vi.fn(), removeAppShare: vi.fn(), leaveAppShare: vi.fn(), authMe: vi.fn(),
    createPublishRequest: vi.fn(), approvePublishRequest: vi.fn(),
    rejectPublishRequest: vi.fn(), withdrawPublishRequest: vi.fn(),
    wsUrl: vi.fn(() => 'ws://test'),
  },
  antd: { message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
    Modal: { confirm: vi.fn() } },
  // 系统参数桩：form 是可变对象，单条用例改 openFolderMode 就能验证三种裁决分支
  cfg: { ensureLoaded: vi.fn(async () => {}), form: { openFolderMode: 'auto' } },
}))
vi.mock('../api', () => mocks.api)
vi.mock('ant-design-vue', () => mocks.antd)
// AppsView 顶层调 useConfigStore()：无 pinia 会挂载即抛，这里给一个只读桩
vi.mock('../stores/config', () => ({ useConfigStore: () => mocks.cfg }))
// 上架弹窗的分类改读字典 store（ADR-0061 §4）：同 config 的给法，桩一个只读面，
// 分类清单沿用原来的 5 项，所以下面的选项断言不用动
vi.mock('../stores/categories', () => ({
  useCategoryStore: () => ({
    items: [],
    enabled: [],
    enabledKeys: ['效率工具', '数据管理', '内容展示', '演示样例', '其他'],
    labelOf: (k) => k || '其他',
    load: () => Promise.resolve(),
  }),
}))

import AppsView from './AppsView.vue'
import ImportWizard from '../components/ImportWizard.vue'

const APPS = [
  { id: 1, name: '甲', slug: 'aaa', stack: 'vue3-fastapi', scale: 'small', dev_port: 8301,
    prod_port: 8401, status_dev: 'stopped', status_prod: 'running', current_version: 'b20260920100000',
    preview_url: 'http://10.0.1.25:8301',
    workspace_id: 11 },
  { id: 2, name: '乙', slug: 'bbb', stack: 'static', scale: 'small', dev_port: 8302,
    prod_port: 8402, status_dev: 'stopped', status_prod: 'stopped', current_version: null,
    preview_url: 'http://10.0.1.25:8302',
    workspace_id: 12 },
  { id: 3, name: '丙', slug: 'ccc', stack: 'vue3-springboot', scale: 'large', dev_port: 8303,
    prod_port: 8403, status_dev: 'running', status_prod: 'stopped', current_version: null,
    preview_url: 'http://10.0.1.25:8303',
    workspace_id: 13 },
  // 闸门要验「置灰带说明」这条路径，样本必须是名单外、平台真没有的栈：static 与 vue3-node
  // 本期已进名单，再拿它们当「不支持发布」的样本，测的就不再是闸门而是过期名单。
  { id: 4, name: '丁', slug: 'ddd', stack: 'vue3-deno', scale: 'small', dev_port: 8304,
    prod_port: 8404, status_dev: 'stopped', status_prod: 'stopped', current_version: null,
    preview_url: 'http://10.0.1.25:8304',
    workspace_id: 14 },
]

const slot = (name) => ({
  name, props: ['disabled', 'title', 'type', 'size', 'href', 'target'],
  render() {
    const attrs = { class: `stub-${name}` }
    if (this.disabled) attrs.disabled = ''
    if (this.title) attrs.title = this.title
    if (this.href) attrs.href = this.href
    return h(name === 'a-button' ? 'button' : 'div', attrs, this.$slots.default?.())
  },
})
const STUBS = {
  'a-card': { name: 'a-card', render() {
    return h('div', { class: 'stub-card' }, [
      this.$slots.title?.(), this.$slots.extra?.(), this.$slots.default?.()]) } },
  'a-space': slot('a-space'),
  'a-button': slot('a-button'),
  'a-tag': slot('a-tag'),
  'a-badge': { name: 'a-badge', props: ['dot', 'title'], render() {
    return h('span', { class: 'stub-badge', 'data-dot': this.dot ? 'true' : 'false',
      title: this.title || undefined }, this.$slots.default?.()) } },
  'a-modal': { name: 'a-modal', props: ['open', 'width', 'title', 'centered', 'footer'],
    render() { return h('div', { class: 'stub-a-modal' }, [this.$slots.title?.(), this.$slots.default?.()]) } },
  'a-drawer': { name: 'a-drawer', props: ['open'], render() {
    return this.open ? h('div', { class: 'stub-drawer' }, this.$slots.default?.()) : null } },
  'a-spin': slot('a-spin'),
  'a-empty': slot('a-empty'),
  'a-steps': slot('a-steps'),
  'a-form': slot('a-form'),
  'a-form-item': slot('a-form-item'),
  'a-input': slot('a-input'),
  'a-select': slot('a-select'),
  'a-tooltip': slot('a-tooltip'),
  'a-dropdown': { name: 'a-dropdown', render() {
    return h('div', { class: 'stub-dropdown' }, [this.$slots.default?.(), this.$slots.overlay?.()]) } },
  // 分页条只 doubles 到 antd 那一层：它收到的 current/total/pageSize 与发出的翻页事件都是真的
  // 视图状态经 ZcPagination 透传过来的，而「控件本身怎么画页码」由 ZcPagination.test 负责。
  'a-pagination': {
    name: 'a-pagination',
    props: ['current', 'total', 'pageSize', 'pageSizeOptions', 'showSizeChanger', 'showTotal'],
    emits: ['update:current', 'update:pageSize'],
    setup(props, { emit }) {
      return () => h('div', {
        class: 'stub-pager', 'data-current': props.current, 'data-total': props.total,
        'data-size': props.pageSize, 'data-size-changer': props.showSizeChanger ? 'on' : 'off',
      }, [
        h('button', { class: 'stub-next', onClick: () => emit('update:current', props.current + 1) }, 'next'),
        h('span', { class: 'stub-total' }, props.showTotal ? props.showTotal(props.total) : ''),
      ])
    },
  },
  BackButton: { name: 'BackButton', render() { return h('button', { class: 'stub-back' }, '返回') } },
  PublishModal: { name: 'PublishModal', render() { return h('div', { class: 'stub-pub-modal' }) } },
  PublishHistory: { name: 'PublishHistory', render() { return h('div', { class: 'stub-pub-history' }) } },
  MetricsModal: { name: 'MetricsModal', props: ['app'],
    render() { return h('div', { class: 'stub-metrics-modal' }, String(this.app?.id ?? '')) } },
  MobileModal: { name: 'MobileModal', props: ['app', 'open'],
    render() { return h('div', { class: 'stub-mobile-modal' }, String(this.app?.id ?? '')) } },
}

// 仪表卡批量取数的默认桩：空 items（数据带走进「未采集」路径），单条用例传 summaryOf 覆盖。
const summaryOf = (items, win = '1h') => ({ data: { window: win, items } })

async function mountView(summary, apps = APPS) {
  mocks.api.listApps.mockResolvedValue({ data: apps })
  mocks.api.appMetricsSummary.mockResolvedValue(summary || summaryOf([]))
  const wrapper = mount(AppsView, { global: { stubs: STUBS } })
  await flushPromises()
  return wrapper
}
// execCommand 是浏览器 API，happy-dom 没实现，只能桩。桩里读真实 DOM：断言的是「复制那一刻页面上
// 那个临时节点承载的文本」，也就是降级路径真的把地址搬进了可被选中的节点，而不是桩自己记的参数。
function stubExecCommand(copiedText, impl = () => true) {
  const spy = vi.fn(() => {
    expect(document.querySelector('textarea')?.value).toBe(copiedText)
    return impl()
  })
  Object.defineProperty(document, 'execCommand', { value: spy, configurable: true })
  return spy
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.cfg.form.openFolderMode = 'auto'
  mocks.api.listSharedApps.mockResolvedValue({ data: [] })
  vi.spyOn(window, 'setInterval').mockReturnValue(0)
})

afterEach(() => {
  vi.unstubAllGlobals()
  delete document.execCommand
  document.body.innerHTML = ''
})

describe('AppsView 发布接线', () => {
  it('M2 占位文案已撤，正式版行展示 prod 状态与版本', async () => {
    const wrapper = await mountView()
    const text = wrapper.text()
    expect(text).not.toContain('正式发布：M2 即将上线')
    const cards = wrapper.findAll('.stub-card')
    expect(cards[0].text()).toContain('运行中')
    expect(cards[0].text()).toContain('b20260920100000')
  })

  it('卡片操作行：发布 / 发布历史 / 正式环境启停入口', async () => {
    const wrapper = await mountView()
    const text = wrapper.findAll('.stub-card')[0].text()
    expect(text).toContain('发布')
    expect(text).toContain('发布历史')
    expect(text).toContain('停止正式')   // running → 提供停止
    expect(wrapper.findAll('.stub-card')[1].text()).toContain('启动正式')
  })

  it('环境动作行压成一行：两段胶囊各带状态点，图标动作靠 aria-label 命名，竖线撤掉', async () => {
    const wrapper = await mountView()
    const card = wrapper.findAll('.stub-card')[0]
    const acts = card.find('.zc-acts')
    expect(acts.exists()).toBe(true)
    const dev = acts.find('.zc-env-dev')
    const prod = acts.find('.zc-env-prod')
    expect(dev.exists()).toBe(true)
    expect(prod.exists()).toBe(true)
    // 两段就是两个胶囊：分组靠胶囊外壳，不再靠中间那条竖线
    expect(acts.findAll('.zc-env-group').length).toBe(2)
    expect(acts.find('.zc-env-split').exists()).toBe(false)
    expect(dev.find('.zc-env-dot').exists()).toBe(true)
    expect(prod.find('.zc-env-dot').exists()).toBe(true)
    // 点不是装饰：颜色就是该环境的实时状态（夹具 dev 停 / prod 跑）
    expect(dev.find('.zc-env-dot').attributes('style')).toContain('background: var(--zc-neutral)')
    expect(prod.find('.zc-env-dot').attributes('style')).toContain('background: var(--zc-success)')
    // 胶囊里只写 dev / prod，中文全称退回 title（悬停说明），行宽才压得下来
    expect(dev.text()).toContain('dev')
    expect(dev.attributes('title')).toContain('测试环境')
    expect(prod.text()).toContain('prod')
    expect(prod.attributes('title')).toContain('生产环境')
    // 四个动作的文字仍在 DOM 上（视觉隐藏的气泡），但按钮本体是图标
    expect(dev.text()).toContain('启动预览')   // status_dev=stopped
    expect(dev.text()).toContain('重启')
    expect(dev.text()).not.toContain('发布')
    expect(prod.text()).toContain('发布')
    expect(prod.text()).toContain('停止正式')   // status_prod=running
    expect(prod.text()).not.toContain('预览')
    // 图标必须真渲染 + 每个图标按钮都得有可读名字（只有气泡文字时 accessible name 仍要显式给）
    for (const g of [dev, prod]) {
      const btns = g.findAll('.zc-env-btn')
      expect(btns.length).toBe(2)
      for (const b of btns) {
        expect(b.find('[role="img"]').exists()).toBe(true)
        expect(b.attributes('aria-label')).toBeTruthy()
      }
    }
  })

  it('胶囊里的图标按钮真接线：dev 启停走 devStart、重启走 devRestart、prod 启停走 prodStop', async () => {
    const wrapper = await mountView()
    const card = wrapper.findAll('.stub-card')[0]
    const [devToggle, devRestart] = card.findAll('.zc-env-dev .zc-env-btn')
    const prodToggle = card.findAll('.zc-env-prod .zc-env-btn')[1]
    await devToggle.trigger('click')       // 夹具 status_dev=stopped → 该启动
    await devRestart.trigger('click')
    await prodToggle.trigger('click')      // 夹具 status_prod=running → 该停止
    await flushPromises()
    expect(mocks.api.devStart).toHaveBeenCalledWith(1)
    expect(mocks.api.devRestart).toHaveBeenCalledWith(1)
    expect(mocks.api.prodStop).toHaveBeenCalledWith(1)
  })

  it('栈闸门：名单内栈（fastapi/static/springboot）放行，名单外栈置灰带说明', async () => {
    const wrapper = await mountView()
    const pubBtn = (i) => wrapper.findAll('.stub-card')[i].find('.zc-act-publish')
    // 大型栈（vue3-springboot）后端早已可发布，闸门曾因只认 fastapi 把这张按钮钉死一个迭代
    expect(pubBtn(2).attributes('disabled')).toBeUndefined()
    expect(pubBtn(0).attributes('disabled')).toBeUndefined()
    expect(pubBtn(1).attributes('disabled')).toBeUndefined()   // static 本期进名单
    const offListBtn = pubBtn(3)
    expect(offListBtn.attributes('disabled')).toBeDefined()
    expect(offListBtn.attributes('title')).toContain('暂不支持')
  })

  it('点发布打开进度弹层（PublishModal 挂载并收到 app）', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.stub-pub-modal').exists()).toBe(false)
    const btn = wrapper.findAll('.stub-card')[0].find('.zc-act-publish')
    await btn.trigger('click')
    expect(wrapper.find('.stub-pub-modal').exists()).toBe(true)
  })

  it('☰ 菜单「重建 dev」：弹确认框，确认后调 devReset（202 受理）', async () => {
    const wrapper = await mountView()
    const item = wrapper.findAll('.stub-card')[0].find('.zc-menu-reset')
    expect(item.exists()).toBe(true)
    await item.trigger('click')
    expect(mocks.antd.Modal.confirm).toHaveBeenCalledTimes(1)
    const opts = mocks.antd.Modal.confirm.mock.calls[0][0]
    await opts.onOk()
    expect(mocks.api.devReset).toHaveBeenCalledWith(1)
  })

  it('☰ 菜单「资源监控」：点击打开监控弹框（MetricsModal 挂载并收到当前应用）', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.stub-metrics-modal').exists()).toBe(false)
    const item = wrapper.findAll('.stub-card')[0].find('.zc-menu-metrics')
    expect(item.exists()).toBe(true)
    await item.trigger('click')
    const modal = wrapper.find('.stub-metrics-modal')
    expect(modal.exists()).toBe(true)
    expect(modal.text()).toBe('1')   // 传进去的是第一张卡片的应用 id
    // 标题区按 status_prod 着色的状态徽标（卡片[0] prod=running）
    const title = wrapper.find('.zc-metrics-title')
    expect(title.text()).toContain('甲')
    expect(title.text()).toContain('运行中')
  })
})

// ---------- 预览地址：由后端 preview_url 给（前端硬拼 localhost 时，远程部署下那个地址
// 指向的是访问者自己的机器，端口倒是对的——错的是宿主） ----------
describe('AppsView 预览地址', () => {
  let writeText
  beforeEach(() => {
    writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(window.navigator, 'clipboard',
      { value: { writeText }, configurable: true })
  })

  it('「复制预览地址」写的是后端的 preview_url', async () => {
    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-copy')[0].trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('http://10.0.1.25:8301')
  })

  it('边界：http + IP 访问时「复制预览地址」也走降级（与正式地址同一个出口）', async () => {
    Object.defineProperty(window.navigator, 'clipboard',
      { value: undefined, configurable: true })
    const exec = stubExecCommand('http://10.0.1.25:8301')
    const wrapper = await mountView()

    await wrapper.findAll('.zc-menu-copy')[0].trigger('click')
    await flushPromises()

    expect(exec).toHaveBeenCalledWith('copy')
    expect(mocks.antd.message.success).toHaveBeenCalledWith('已复制')
  })

  it('边界：预览抽屉里复制失败 → 地址摊在抽屉里，不跑到卡片上', async () => {
    Object.defineProperty(window.navigator, 'clipboard',
      { value: undefined, configurable: true })
    stubExecCommand('http://10.0.1.25:8301', () => false)
    mocks.api.devStatus.mockResolvedValue({ data: { status_dev: 'running', url: 'http://10.0.1.25:8301' } })
    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-preview')[0].trigger('click')
    await flushPromises()

    const drawer = wrapper.find('.stub-drawer')
    const copyBtn = drawer.findAll('.stub-a-button').find((b) => b.text().includes('复制地址'))
    await copyBtn.trigger('click')
    await flushPromises()

    expect(drawer.find('.zc-copy-manual').text()).toBe('http://10.0.1.25:8301')
    expect(wrapper.findAll('.stub-card')[0].find('.zc-copy-manual').exists()).toBe(false)
  })

  it('卡片「打开」链接指向 preview_url，而不是 localhost 拼端口', async () => {
    mocks.api.listApps.mockResolvedValue({ data: [{ ...APPS[0], status_dev: 'running' }] })
    const wrapper = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()
    const link = wrapper.findAll('.stub-card')[0].findAll('a')
      .find((x) => x.text().includes('打开'))
    expect(link.attributes('href')).toBe('http://10.0.1.25:8301')
  })
})

// ---------- M3-a 商店接线：角标 / 发布到商店入口（最小追加，不动既有布局） ----------
const STORE_APPS = [
  { id: 1, name: '甲', slug: 'aaa', stack: 'vue3-fastapi', scale: 'small', dev_port: 8301,
    prod_port: 8401, status_dev: 'stopped', status_prod: 'running', current_version: 'b1' },
  { id: 2, name: '乙', slug: 'bbb', stack: 'vue3-fastapi', scale: 'small', dev_port: 8302,
    prod_port: 8402, status_dev: 'stopped', status_prod: 'stopped', current_version: null },
  { id: 3, name: '丙i', slug: 'ccci', stack: 'vue3-fastapi', scale: 'small', dev_port: 8303,
    prod_port: 8403, status_dev: 'stopped', status_prod: 'running', current_version: 'b1',
    store: { release_slug: 'aaa', release_version: 'b1', release_title: '甲', channel: 'managed' } },
  { id: 4, name: '丁', slug: 'ddd', stack: 'vue3-springboot', scale: 'large', dev_port: 8304,
    prod_port: 8404, status_dev: 'stopped', status_prod: 'running', current_version: 'b1' },
]

// 上架弹窗需要真一点的桩：open 才渲染、带 ok 按钮、输入框回写 v-model:value
const STORE_STUBS = {
  ...STUBS,
  'a-modal': { name: 'a-modal', props: ['open'], render() {
    if (!this.open) return null
    return h('div', { class: 'stub-modal' }, [
      this.$slots.default?.(),
      h('button', { class: 'stub-modal-ok', onClick: () => this.$emit('ok') }, 'ok')]) } },
  'a-input': { name: 'a-input', props: ['value'], render() {
    return h('input', { class: 'stub-input', value: this.value,
      onInput: (e) => this.$emit('update:value', e.target.value) }) } },
  'a-textarea': { name: 'a-textarea', props: ['value'], render() {
    return h('textarea', { class: 'stub-textarea', value: this.value,
      onInput: (e) => this.$emit('update:value', e.target.value) }) } },
  'a-select': { name: 'a-select', props: ['value'], render() {
    return h('select', { class: 'stub-select', value: this.value,
      onChange: (e) => this.$emit('update:value', e.target.value) },
    this.$slots.default?.()) } },
  'a-select-option': { name: 'a-select-option', props: ['value'], render() {
    return h('option', { value: this.value }, this.$slots.default?.()) } },
}

async function mountStoreView() {
  mocks.api.listApps.mockResolvedValue({ data: STORE_APPS })
  const wrapper = mount(AppsView, { global: { stubs: STORE_STUBS } })
  await flushPromises()
  return wrapper
}

describe('AppsView 商店接线', () => {
  it('商店实例卡片带「来自商店」角标，普通应用没有', async () => {
    const wrapper = await mountStoreView()
    const cards = wrapper.findAll('.stub-card')
    expect(cards[2].text()).toContain('来自商店')
    expect(cards[0].text()).not.toContain('来自商店')
  })

  it('已定制（detached）实例角标显示「已定制」', async () => {
    mocks.api.listApps.mockResolvedValue({ data: STORE_APPS.map((a) =>
      a.id === 3 ? { ...a, store: { ...a.store, channel: 'detached' } } : a) })
    const wrapper = mount(AppsView, { global: { stubs: STORE_STUBS } })
    await flushPromises()
    expect(wrapper.findAll('.stub-card')[2].text()).toContain('已定制')
  })

  it('入口闸门：发布过的非商店应用 ☰ 菜单里有「发布到商店」；没发布过/商店实例没有', async () => {
    const wrapper = await mountStoreView()
    const has = (i) => wrapper.findAll('.stub-card')[i].find('.zc-menu-release').exists()
    expect(has(0)).toBe(true)
    expect(has(1)).toBe(false)   // current_version=null
    expect(has(2)).toBe(false)   // 商店实例不重复上架
    expect(has(3)).toBe(true)    // 大型栈（vue3-springboot）同样可上架
  })

  it('发布到商店：弹窗分类默认「其他」，改选后提交带上分类', async () => {
    mocks.api.releaseToStore.mockResolvedValue({ data: { id: 9 } })
    const wrapper = await mountStoreView()
    await wrapper.findAll('.stub-card')[0].find('.zc-menu-release').trigger('click')
    const modal = wrapper.find('.stub-modal')
    expect(modal.exists()).toBe(true)
    await modal.find('.stub-input').setValue('甲商店版')
    await modal.find('.stub-textarea').setValue('简介文本')
    expect(modal.find('.stub-select').element.value).toBe('其他')
    await modal.find('.stub-select').setValue('数据管理')
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()
    expect(mocks.api.releaseToStore).toHaveBeenCalledWith(1,
      { title: '甲商店版', summary: '简介文本', category: '数据管理' })
  })

  it('上架弹窗可选截图：上架成功后按返回 id 逐张上传', async () => {
    mocks.api.releaseToStore.mockResolvedValue({ data: { id: 9 } })
    mocks.api.storeAddShot.mockResolvedValue({ data: { screenshots: [] } })
    const wrapper = await mountStoreView()
    await wrapper.findAll('.stub-card')[0].find('.zc-menu-release').trigger('click')
    const modal = wrapper.find('.stub-modal')
    const f1 = new File([new Uint8Array([137, 80, 78, 71])], 'a.png', { type: 'image/png' })
    const f2 = new File([new Uint8Array([255, 216, 255])], 'b.jpg', { type: 'image/jpeg' })
    const input = modal.find('[data-test="rel-shots"]')
    Object.defineProperty(input.element, 'files', { value: [f1, f2], configurable: true })
    await input.trigger('change')
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()
    expect(mocks.api.storeAddShot).toHaveBeenCalledTimes(2)
    expect(mocks.api.storeAddShot).toHaveBeenCalledWith(9, f1)
    expect(mocks.api.storeAddShot).toHaveBeenCalledWith(9, f2)
  })

  it('商店实例 ☰ 有解绑/卸载，普通应用没有', async () => {
    const wrapper = await mountStoreView()
    const cards = wrapper.findAll('.stub-card')
    expect(cards[2].find('.zc-menu-unlink').exists()).toBe(true)
    expect(cards[2].find('.zc-menu-uninstall').exists()).toBe(true)
    expect(cards[0].find('.zc-menu-unlink').exists()).toBe(false)
    expect(cards[0].find('.zc-menu-uninstall').exists()).toBe(false)
  })

  it('解绑：danger 确认后调 storeUnlink', async () => {
    mocks.api.storeUnlink.mockResolvedValue({ data: { ok: true } })
    const wrapper = await mountStoreView()
    await wrapper.findAll('.stub-card')[2].find('.zc-menu-unlink').trigger('click')
    expect(mocks.antd.Modal.confirm).toHaveBeenCalled()
    const cfg = mocks.antd.Modal.confirm.mock.calls[0][0]
    expect(cfg.okType).toBe('danger')
    expect(cfg.content).toContain('保留')
    await cfg.onOk()
    expect(mocks.api.storeUnlink).toHaveBeenCalledWith(3)
  })

  it('卸载：确认文案列明四后果，确认后调 storeUninstall', async () => {
    mocks.api.storeUninstall.mockResolvedValue({ data: { ok: true, warnings: [] } })
    const wrapper = await mountStoreView()
    await wrapper.findAll('.stub-card')[2].find('.zc-menu-uninstall').trigger('click')
    const cfg = mocks.antd.Modal.confirm.mock.calls[0][0]
    expect(cfg.okType).toBe('danger')
    expect(cfg.content).toContain('数据库')
    expect(cfg.content).toContain('源码目录')
    expect(cfg.content).toContain('会话记录')
    expect(cfg.content).toContain('不可恢复')
    await cfg.onOk()
    expect(mocks.api.storeUninstall).toHaveBeenCalledWith(3)
  })

  it('升级：商店实例有入口，取 link 判可升级后确认调 storeUpgrade', async () => {
    mocks.api.storeLink.mockResolvedValue({ data: { upgradable: true, latest_release: { id: 9, version: 'b2' } } })
    mocks.api.storeUpgrade.mockResolvedValue({ data: { ok: true } })
    const wrapper = await mountStoreView()
    const btn = wrapper.findAll('.stub-card')[2].find('.zc-menu-upgrade')
    expect(btn.exists()).toBe(true)
    await btn.trigger('click')
    await flushPromises()
    expect(mocks.api.storeLink).toHaveBeenCalledWith(3)
    const cfg = mocks.antd.Modal.confirm.mock.calls[0][0]
    expect(cfg.content).toContain('几秒不可访问')
    await cfg.onOk()
    expect(mocks.api.storeUpgrade).toHaveBeenCalledWith(3, 9)
  })

  it('升级：已是最新不弹确认', async () => {
    mocks.api.storeLink.mockResolvedValue({ data: { upgradable: false, latest_release: null } })
    const wrapper = await mountStoreView()
    await wrapper.findAll('.stub-card')[2].find('.zc-menu-upgrade').trigger('click')
    await flushPromises()
    expect(mocks.antd.Modal.confirm).not.toHaveBeenCalled()
    expect(mocks.api.storeUpgrade).not.toHaveBeenCalled()
  })

  it('fork 问人：已定制实例点升级弹选择，丢弃定制调 storeFork reset', async () => {
    mocks.api.storeLink.mockResolvedValue({ data: { channel: 'detached', upgradable: false } })
    mocks.api.storeFork.mockResolvedValue({ data: { ok: true, channel: 'managed' } })
    const wrapper = await mountStoreView()
    await wrapper.findAll('.stub-card')[2].find('.zc-menu-upgrade').trigger('click')
    await flushPromises()
    const keep = wrapper.find('[data-test="fork-keep"]')
    const reset = wrapper.find('[data-test="fork-reset"]')
    expect(keep.exists()).toBe(true)
    expect(reset.exists()).toBe(true)
    await reset.trigger('click')
    await flushPromises()
    expect(mocks.api.storeFork).toHaveBeenCalledWith(3, 'reset_to_official')
  })
})

// ---------- 卡片动作分层（2026-11-13 改版）：工具条常驻平铺，☰ 只留破坏性动作 ----------
describe('AppsView 卡片折叠菜单', () => {
  it('☰ 收着共享管理与两个破坏性动作，其余动作不点开也在卡片上', async () => {
    const wrapper = await mountView()
    const card = wrapper.findAll('.stub-card')[0]
    const menu = card.find('.stub-dropdown')
    expect(menu.exists()).toBe(true)
    expect(menu.text()).toContain('共享管理')
    expect(menu.text()).toContain('重建 dev')
    expect(menu.text()).toContain('删除应用')
    // 曾经这些都在下拉里，点开才看得见——改版后它们常驻，菜单里不该再有
    expect(menu.text()).not.toContain('发布历史')
    expect(menu.text()).not.toContain('查看日志')
    for (const label of ['预览', '发布历史', '重命名', '打开工程目录', '复制预览地址', '查看日志', '资源监控'])
      expect(card.text()).toContain(label)
  })

  it('工具条含 DB 操作入口且 href 指向 /apps/:id/db（新标签打开）', async () => {
    const wrapper = await mountView()
    const dbLink = wrapper.findAll('.stub-card')[0].find('.zc-menu-db')
    expect(dbLink.exists()).toBe(true)
    expect(dbLink.attributes('href')).toBe('/apps/1/db')
    expect(dbLink.attributes('target')).toBe('_blank')
    expect(dbLink.text()).toContain('DB 操作')
  })

  it('工具条含「查看日志」入口且 href 指向 /apps/:id/logs（新标签打开整页）', async () => {
    const wrapper = await mountView()
    const logLink = wrapper.findAll('.stub-card')[0].find('.zc-menu-logs')
    expect(logLink.exists()).toBe(true)
    expect(logLink.element.tagName).toBe('A')
    expect(logLink.attributes('href')).toBe('/apps/1/logs')
    expect(logLink.attributes('target')).toBe('_blank')
    expect(logLink.text()).toContain('查看日志')
  })

  it('菜单点「删除应用」→ 弹确认框，确认后调 deleteApp', async () => {
    mocks.api.deleteApp.mockResolvedValue({ data: { kept: { root_path: 'apps/aaa' } } })
    mocks.api.listApps.mockResolvedValue({ data: APPS })
    const wrapper = mount(AppsView, { global: { stubs: STORE_STUBS } })
    await flushPromises()
    await wrapper.findAll('.zc-menu-del')[0].trigger('click')
    await flushPromises()
    expect(wrapper.find('.stub-modal').exists()).toBe(true)
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()
    expect(mocks.api.deleteApp).toHaveBeenCalledWith(1)
  })
})

// ---------- 「打开工程目录」入口：与右栏文件面板共享同一裁决点（ADR-0009），
// 内置文件管理器从弹框改成新标签整页（ADR-0011） ----------
function stubOpen(ret = {}) {
  const open = vi.fn(() => ret)
  vi.stubGlobal('open', open)
  return open
}

async function clickFolder(wrapper, index = 0) {
  await wrapper.findAll('.zc-menu-folder')[index].trigger('click')
  await flushPromises()
}

describe('AppsView 打开工程目录', () => {
  it('auto + 本机访问：调起系统资源管理器，不开新标签', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    const open = stubOpen()
    mocks.api.openFolder.mockResolvedValue({ data: { ok: true } })
    const wrapper = await mountView()

    await clickFolder(wrapper)

    expect(mocks.api.openFolder).toHaveBeenCalledWith(11)
    expect(open).not.toHaveBeenCalled()
  })

  it('auto + 远端访问：新标签打开整页，完全不请求直开', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    const open = stubOpen()
    const wrapper = await mountView()

    await clickFolder(wrapper)

    expect(mocks.api.openFolder).not.toHaveBeenCalled()
    expect(open.mock.calls[0][1]).toBe('zerocode-files-11')
    expect(decodeURIComponent(open.mock.calls[0][0])).toBe('/workspaces/11/files?name=甲')
  })

  it('直开失败：降级到新标签整页并说明原因', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    const open = stubOpen()
    mocks.api.openFolder.mockRejectedValue({ response: { data: { detail: '找不到 xdg-open' } } })
    const wrapper = await mountView()

    await clickFolder(wrapper)

    expect(open).toHaveBeenCalled()
    expect(mocks.antd.message.info).toHaveBeenCalled()
  })

  it('系统参数强制 web：本机访问也直接开整页', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    mocks.cfg.form.openFolderMode = 'web'
    const open = stubOpen()
    const wrapper = await mountView()

    await clickFolder(wrapper)

    expect(mocks.api.openFolder).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalled()
  })

  it('边界：新标签被浏览器拦截（open 返回 null）时给出提示，不静默失败', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    stubOpen(null)
    const wrapper = await mountView()

    await clickFolder(wrapper)

    expect(mocks.antd.message.warning).toHaveBeenCalled()
  })

  it('边界：应用没有 workspace_id（脏数据）时不开一个必然 404 的标签', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    const open = stubOpen()
    mocks.api.listApps.mockResolvedValue({ data: [{ ...APPS[0], workspace_id: null }] })
    const wrapper = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()

    await clickFolder(wrapper)

    expect(open).not.toHaveBeenCalled()
    expect(mocks.antd.message.warning).toHaveBeenCalled()
  })

  it('边界：连续双击只走一次直开请求（在途闸门）', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    let resolveOpen
    mocks.api.openFolder.mockReturnValue(new Promise((resolve) => { resolveOpen = resolve }))
    const wrapper = await mountView()

    await wrapper.findAll('.zc-menu-folder')[0].trigger('click')
    await wrapper.findAll('.zc-menu-folder')[0].trigger('click')
    resolveOpen({ data: { ok: true } })
    await flushPromises()

    expect(mocks.api.openFolder).toHaveBeenCalledTimes(1)
  })
})

// ---------- 卡片「正式地址」：域名的唯一事实来源是后端 app_urls（ADR-0016） ----------
// 前端补一个域名兜底看着无害，实际是两条故障：① 后端在 slug 缺位时**故意**回空串（不谎拼），
// 前端一兜就把这个刻意留白填成了假地址；② ensureUrls 静默吞异常，所以兜底恰好在「接口挂了」
// 时触发——用户点一下，剪贴板里是条死链，而它和真地址在界面上长得一模一样。
describe('AppsView 正式地址', () => {
  const prodLink = (wrapper, i = 0) => wrapper.findAll('.stub-card')[i].findAll('a')
    .find((x) => x.text().includes('正式地址'))

  let writeText
  beforeEach(() => {
    writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(window.navigator, 'clipboard',
      { value: { writeText }, configurable: true })
  })

  it('正常：后端回了 domain → 原样写剪贴板并提示已复制', async () => {
    mocks.api.appUrls.mockResolvedValue({ data: { domain: 'https://aaa.example.test' } })
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.api.appUrls).toHaveBeenCalledWith(1)
    expect(writeText).toHaveBeenCalledWith('https://aaa.example.test')
    expect(mocks.antd.message.success).toHaveBeenCalledWith('已复制')
  })

  it('边界：appUrls 抛错（ensureUrls 静默）→ 不写剪贴板，改为显式提示', async () => {
    mocks.api.appUrls.mockRejectedValue(new Error('boom'))
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(writeText).not.toHaveBeenCalled()
    expect(mocks.antd.message.success).not.toHaveBeenCalled()
    expect(mocks.antd.message.warning).toHaveBeenCalled()
  })

  it('边界：后端故意回空串 domain（slug 缺位）→ 前端不补一个域名顶上', async () => {
    mocks.api.appUrls.mockResolvedValue({ data: { domain: '' } })
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(writeText).not.toHaveBeenCalled()
    expect(mocks.antd.message.warning).toHaveBeenCalled()
  })

  it('边界：响应里没有 domain 字段（后端换契约/脏数据）→ 同样不写剪贴板', async () => {
    mocks.api.appUrls.mockResolvedValue({ data: {} })
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(writeText).not.toHaveBeenCalled()
    expect(mocks.antd.message.warning).toHaveBeenCalled()
  })

  it('边界：http + IP 访问控制台（navigator.clipboard 不存在）→ 降级 execCommand 仍能复制', async () => {
    // 非安全上下文（http://159.75.185.70:8100）里 navigator.clipboard 是 undefined，
    // 早先直接 .writeText 抛 TypeError、点了没反应；补 catch 后变成恒失败的「复制失败」。
    // 现在这条路要真的能复制成功（utils/clipboard.js 的降级）。
    Object.defineProperty(window.navigator, 'clipboard',
      { value: undefined, configurable: true })
    const exec = stubExecCommand('https://aaa.example.test')
    mocks.api.appUrls.mockResolvedValue({ data: { domain: 'https://aaa.example.test' } })
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(exec).toHaveBeenCalledWith('copy')
    expect(mocks.antd.message.success).toHaveBeenCalledWith('已复制')
    expect(mocks.antd.message.error).not.toHaveBeenCalled()
  })

  it('边界：剪贴板写入被拒（权限/窗口失焦）→ 降级成功后不谎报失败', async () => {
    writeText.mockRejectedValue(new Error('NotAllowedError'))
    const exec = stubExecCommand('https://aaa.example.test')
    mocks.api.appUrls.mockResolvedValue({ data: { domain: 'https://aaa.example.test' } })
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(exec).toHaveBeenCalledWith('copy')
    expect(mocks.antd.message.success).toHaveBeenCalledWith('已复制')
  })

  it('边界：两条路都不通 → 报错，并把完整地址就地显示成可选中文本', async () => {
    // 卡片上「正式地址」从头到尾没渲染过完整 URL（只有一个复制动作），所以 toast 里那句
    // 「请手动选择地址」在页面上根本没有对应物。兜底行就是把那个用户本来要拿到的东西摊开。
    Object.defineProperty(window.navigator, 'clipboard',
      { value: undefined, configurable: true })
    stubExecCommand('https://aaa.example.test', () => false)
    mocks.api.appUrls.mockResolvedValue({ data: { domain: 'https://aaa.example.test' } })
    const wrapper = await mountView()

    expect(wrapper.find('.zc-copy-manual').exists()).toBe(false)
    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.antd.message.error).toHaveBeenCalledWith('复制失败，请手动选择地址')
    expect(mocks.antd.message.success).not.toHaveBeenCalled()
    expect(wrapper.find('.zc-copy-manual').text()).toBe('https://aaa.example.test')
  })

  it('边界：兜底行只出现在失败的那张卡片上', async () => {
    Object.defineProperty(window.navigator, 'clipboard',
      { value: undefined, configurable: true })
    stubExecCommand('https://aaa.example.test', () => false)
    mocks.api.appUrls.mockResolvedValue({ data: { domain: 'https://aaa.example.test' } })
    const wrapper = await mountView()

    await prodLink(wrapper, 0).trigger('click')
    await flushPromises()

    const cards = wrapper.findAll('.stub-card')
    expect(cards[0].find('.zc-copy-manual').exists()).toBe(true)
    expect(cards[1].find('.zc-copy-manual').exists()).toBe(false)
  })

  it('取不到地址时不缓存空结果：下一次点击会重新问后端（可重试）', async () => {
    mocks.api.appUrls.mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce({ data: { domain: 'https://aaa.example.test' } })
    const wrapper = await mountView()

    await prodLink(wrapper).trigger('click')
    await flushPromises()
    await prodLink(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.api.appUrls).toHaveBeenCalledTimes(2)
    expect(writeText).toHaveBeenCalledWith('https://aaa.example.test')
  })
})

// ---------- 移动端入口：只对移动栈开 ☰ 项；弹框内容由 MobileModal.test 覆盖 ----------
const MOBILE_APPS = [
  { id: 4, name: '丁', slug: 'ddd', stack: 'vue3-springboot-mobile', scale: 'large', dev_port: 8304,
    prod_port: 8404, status_dev: 'running', status_prod: 'running', current_version: 'b1',
    preview_url: 'http://10.0.1.25:8304', workspace_id: 14 },
  { id: 5, name: '戊', slug: 'eee', stack: 'vue3-springboot', scale: 'large', dev_port: 8305,
    prod_port: 8405, status_dev: 'stopped', status_prod: 'stopped', current_version: null,
    preview_url: 'http://10.0.1.25:8305', workspace_id: 15 },
]

async function mountMobileView() {
  mocks.api.listApps.mockResolvedValue({ data: MOBILE_APPS })
  mocks.api.appMetricsSummary.mockResolvedValue(summaryOf([]))
  const wrapper = mount(AppsView, { global: { stubs: STUBS } })
  await flushPromises()
  return wrapper
}

describe('AppsView 移动端入口', () => {
  it('移动栈卡片有「移动端」菜单项，普通大型栈没有', async () => {
    const wrapper = await mountMobileView()
    const cards = wrapper.findAll('.stub-card')
    expect(cards[0].find('.zc-menu-mobile').exists()).toBe(true)
    expect(cards[0].find('.zc-menu-mobile').text()).toContain('移动端')
    expect(cards[1].find('.zc-menu-mobile').exists()).toBe(false)
  })

  it('点「移动端」挂上弹框并收到当前应用', async () => {
    const wrapper = await mountMobileView()
    expect(wrapper.find('.stub-mobile-modal').exists()).toBe(false)
    await wrapper.findAll('.zc-menu-mobile')[0].trigger('click')
    const modal = wrapper.find('.stub-mobile-modal')
    expect(modal.exists()).toBe(true)
    expect(modal.text()).toBe('4')
  })
})

// ---------- 仪表卡：一次批量取数 + 真实读数 + hover 工具条（2026-11-13 改版） ----------
// 选批量接口而不是每卡各取一次的唯一动机就是下面第一条；读数一律走共享格式化，
// 「未采集」必须画成文案而不是 0——后端刻意不为停炉栈写 0 假点，前端也不能把它画成零。
const item = (over = {}) => ({
  app_id: 1, prod_status: 'running',
  cpu: { value: 12.5, ts: 't' }, memory: { value: 1234567, ts: 't' },
  db_size: { value: 2048, ts: 't' }, workspace_size: { value: 5 * 1024 ** 3, ts: 't' },
  series: { cpu: [{ ts: 'a', value: 1 }, { ts: 'b', value: 2 }, { ts: 'c', value: 3 }],
            memory: [{ ts: 'a', value: 4 }, { ts: 'b', value: 5 }, { ts: 'c', value: 6 }] },
  ...over,
})

describe('AppsView 仪表卡', () => {
  it('整页只发一次批量 summary 请求，而不是每张卡各取一次', async () => {
    await mountView()
    expect(mocks.api.appMetricsSummary).toHaveBeenCalledTimes(1)
  })

  it('读数走共享格式化：CPU 百分比、内存/DB/工作区字节', async () => {
    const wrapper = await mountView(summaryOf([item()]))
    const card = wrapper.findAll('.stub-card')[0]
    expect(card.find('.zc-gauge-value').text()).toBe('12.5 %')
    expect(card.find('.zc-metric-mem').text()).toBe('1.2 MB')
    expect(card.find('.zc-metric-db').text()).toBe('2.0 KB')
    expect(card.find('.zc-metric-ws').text()).toBe('5.0 GB')
  })

  it('停炉与未采样画文案不画零（0.0 % 会被读成「真的很闲」）', async () => {
    const wrapper = await mountView(summaryOf([item({
      prod_status: 'stopped', cpu: null, memory: null, workspace_size: null,
      series: { cpu: [], memory: [] },
    })]))
    const card = wrapper.findAll('.stub-card')[0]
    expect(card.find('.zc-gauge-value').text()).toBe('停炉未采集')
    expect(card.text()).not.toContain('0.0 %')
    expect(card.find('.zc-metric-mem').text()).toBe('停炉未采集')
    // 存储类与运行态无关：后端照回真实占用，前端照显
    expect(card.find('.zc-metric-db').text()).toBe('2.0 KB')
    expect(card.find('.zc-metric-ws').text()).toBe('未采集')
  })

  it('曲线按采样点画折线；一个点都没有时不画 path（贴底假直线比空白更坏）', async () => {
    const wrapper = await mountView(summaryOf([item()]))
    const card = wrapper.findAll('.stub-card')[0]
    const paths = card.findAll('.zc-spark-cpu path')
    expect(paths).toHaveLength(1)
    expect(paths[0].attributes('d')).toContain('L')

    const none = await mountView(summaryOf([item({ series: { cpu: [], memory: [] } })]))
    expect(none.findAll('.stub-card')[0].find('.zc-spark-cpu path').exists()).toBe(false)
    expect(none.findAll('.stub-card')[0].find('.zc-spark-cpu').text()).toContain('无采样')
  })

  it('窗口标签用后端回的 window，前端不自己写死一个口径', async () => {
    const wrapper = await mountView(summaryOf([item()], '24h'))
    expect(wrapper.findAll('.stub-card')[0].text()).toContain('近 24h')
  })

  it('工具条默认常驻：没有图钉开关，也没有 is-pinned 这类状态类', async () => {
    const wrapper = await mountView()
    const card = wrapper.findAll('.stub-card')[0]
    expect(card.find('.zc-tb-pin').exists()).toBe(false)
    expect(card.find('.zc-toolbar').classes()).not.toContain('is-pinned')
  })

  it('八个低频动作常驻卡片 DOM（不点开也在），☰ 收着共享管理与两个破坏性动作', async () => {
    const wrapper = await mountView()
    const card = wrapper.findAll('.stub-card')[0]
    for (const k of ['preview', 'history', 'metrics', 'copy', 'folder', 'logs', 'rename', 'db']) {
      expect(card.find(`.zc-tb-item.zc-menu-${k}`).exists()).toBe(true)
    }
    // 每个动作都得带图标——纯文字隐藏标签 + 无图标 = 一排空白方块
    const items = card.findAll('.zc-tb-item')
    expect(items.length).toBeGreaterThanOrEqual(8)
    for (const it of items) expect(it.find('[role="img"]').exists()).toBe(true)
    const menu = card.findAll('.zc-app-menu-item')
    expect(menu).toHaveLength(4)
    expect(card.find('.zc-menu-share').exists()).toBe(true)
    // IM 群绑定（规格 2026-12-16）：☰ 里的一个低频配置入口
    expect(card.find('.zc-menu-im-groups').exists()).toBe(true)
    expect(card.find('.zc-menu-reset').exists()).toBe(true)
    expect(card.find('.zc-menu-del').exists()).toBe(true)
  })
})

// ---------- 页头总控区（ADR-0048 D 方案）：渐变条幅 + 应用数徽标 + prod 状态分桶 + 平均 CPU ----------
describe('AppsView 页头总控区', () => {
  const statOf = (hero) => Object.fromEntries(hero.findAll('.zc-stat')
    .map((c) => [c.find('.zc-stat-label').text(), c.find('.zc-stat-value').text()]))
  const sum = (s, keys) => keys.reduce((n, k) => n + Number(s[k]), 0)

  it('标题旁挂应用总数，统计按 prod 状态分桶且四桶之和等于总数', async () => {
    const wrapper = await mountView()   // 夹具 4 个：prod running×1 / stopped×3
    const hero = wrapper.find('.zc-hero')
    expect(hero.exists()).toBe(true)
    expect(hero.find('.zc-hero-count').text()).toBe('4')
    const s = statOf(hero)
    expect(s['应用']).toBe('4')
    expect(s['运行中']).toBe('1')
    expect(s['已停止']).toBe('3')
    expect(s['进行中']).toBe('0')
    expect(s['异常']).toBe('0')
    expect(sum(s, ['运行中', '已停止', '进行中', '异常'])).toBe(Number(s['应用']))
  })

  it('进行中把 starting/publishing 也算进去，别让一个正在发布的状态掉出分桶', async () => {
    mocks.api.listApps.mockResolvedValue({
      data: [APPS[0], { ...APPS[1], status_prod: 'publishing' }, { ...APPS[2], status_prod: 'starting' }],
    })
    mocks.api.appMetricsSummary.mockResolvedValue(summaryOf([]))
    const wrapper = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()
    const s = statOf(wrapper.find('.zc-hero'))
    expect(s['进行中']).toBe('2')
    expect(s['已停止']).toBe('0')
    expect(sum(s, ['运行中', '已停止', '进行中', '异常'])).toBe(Number(s['应用']))
  })

  it('异常桶同时收 unhealthy 与 error，体检未通过的应用不能从四桶里漏掉', async () => {
    mocks.api.listApps.mockResolvedValue({
      data: [APPS[0], { ...APPS[1], status_prod: 'unhealthy' }, { ...APPS[2], status_prod: 'error' }],
    })
    mocks.api.appMetricsSummary.mockResolvedValue(summaryOf([]))
    const wrapper = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()
    const s = statOf(wrapper.find('.zc-hero'))
    expect(s['异常']).toBe('2')
    expect(s['已停止']).toBe('0')
    expect(sum(s, ['运行中', '已停止', '进行中', '异常'])).toBe(Number(s['应用']))
  })

  it('平均 CPU 只把采到值的活应用计入平均', async () => {
    const wrapper = await mountView(summaryOf([item(), item({ app_id: 2, cpu: { value: 32.5, ts: 't' } })]))
    expect(statOf(wrapper.find('.zc-hero'))['平均 CPU']).toBe('22.5 %')
  })

  it('一个 CPU 读数都没采到时报 —，不报 0.0 %（0 会被读成「很闲」）', async () => {
    const wrapper = await mountView(summaryOf([
      item({ cpu: null, prod_status: 'stopped' }),
      item({ app_id: 2, cpu: null, prod_status: 'stopped' }),
    ]))
    expect(statOf(wrapper.find('.zc-hero'))['平均 CPU']).toBe('—')
  })

  it('空列表页头不撒谎：总数 0、各桶 0、CPU 为 —', async () => {
    mocks.api.listApps.mockResolvedValue({ data: [] })
    mocks.api.appMetricsSummary.mockResolvedValue(summaryOf([]))
    const wrapper = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()
    const hero = wrapper.find('.zc-hero')
    expect(hero.find('.zc-hero-count').text()).toBe('0')
    const s = statOf(hero)
    expect(s['应用']).toBe('0')
    expect(s['运行中']).toBe('0')
    expect(s['平均 CPU']).toBe('—')
  })
})

// ---------- 应用共享（规格 2026-11-16）：共享给我独立区块 + 共享管理弹框 ----------
const SHARED_APPS = [
  { id: 91, name: '共享甲', slug: 'shara', stack: 'vue3-fastapi', scale: 'small',
    dev_port: 8391, prod_port: 8491, status_dev: 'running', status_prod: 'stopped',
    current_version: 'b20260920100000', preview_url: 'http://10.0.1.25:8391',
    workspace_id: 91, owner_nickname: '老王', role: 'collaborator',
    pending_publish: false, publish_request: null },
]

const OWN_USERS = [
  { id: 1, nickname: 'owner', is_founder: true },
  { id: 7, nickname: '老王', is_founder: false },
]

describe('AppsView 共享给我与共享管理', () => {
  it('共享给我为空时整块不渲染，页头统计只算自有应用', async () => {
    const wrapper = await mountView()
    expect(mocks.api.listSharedApps).toHaveBeenCalled()
    expect(wrapper.find('.zc-shared').exists()).toBe(false)
    expect(wrapper.find('.zc-hero-count').text()).toBe(String(APPS.length))
  })

  it('共享区块标注所有者昵称；卡片 ☰ 只留「退出共享」，且不计入页头统计', async () => {
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()

    const block = wrapper.find('.zc-shared')
    expect(block.exists()).toBe(true)
    expect(block.text()).toContain('共享给我')
    expect(block.text()).toContain('所有者：老王')

    const card = block.find('.stub-card')
    expect(card.text()).toContain('共享甲')
    expect(card.text()).toContain('b20260920100000')
    // S13：协作方唯一的菜单动作是退出共享；删除/重命名/重建/共享管理都不在
    expect(card.find('.zc-card-menu-btn').exists()).toBe(true)
    expect(card.find('.zc-menu-leave').text()).toContain('退出共享')
    for (const k of ['rename', 'reset', 'del', 'release', 'share']) {
      expect(card.find(`.zc-menu-${k}`).exists()).toBe(false)
    }
    expect(card.find('.zc-act-publish').exists()).toBe(false)
    expect(card.text()).not.toContain('删除应用')

    // 页头统计与「我的应用」徽标只算自有应用：共享块单卡不影响 4
    expect(wrapper.find('.zc-hero-count').text()).toBe(String(APPS.length))
    expect(wrapper.findAll('.zc-grid')).toHaveLength(2)   // 自有网格 + 共享网格
  })

  it('共享卡工具条按权限裁剪：只留预览/地址/观测/历史/工程/DB，不放破坏性动作', async () => {
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()
    const card = wrapper.find('.zc-shared .stub-card')

    for (const k of ['preview', 'copy', 'metrics', 'history', 'logs', 'files', 'db']) {
      expect(card.find(`.zc-tb-item.zc-menu-${k}`).exists()).toBe(true)
    }
    // 共享卡的「查看日志」同样是新标签整页链接，落点默认 dev 段（面板自己按角色决定能否切 prod）
    const logLink = card.find('.zc-menu-logs')
    expect(logLink.element.tagName).toBe('A')
    expect(logLink.attributes('href')).toBe('/apps/91/logs')
    expect(logLink.attributes('target')).toBe('_blank')
    // 每个动作都得带图标（纯文字标签 + 无图标 = 一排空白方块）
    for (const it of card.findAll('.zc-tb-item')) expect(it.find('[role="img"]').exists()).toBe(true)
    // S9：协作方没有「打开工程目录」系统入口，工程文件只走网页工作台
    expect(card.find('.zc-menu-folder').exists()).toBe(false)
    expect(card.text()).not.toContain('打开工程目录')
    // 重命名 / 重建 dev / 发布 / 上架商店 / 共享管理都不在协作方卡上
    expect(card.find('.zc-menu-rename').exists()).toBe(false)
    expect(card.find('.zc-menu-reset').exists()).toBe(false)
    expect(card.find('.zc-act-publish').exists()).toBe(false)
    expect(card.find('.zc-menu-release').exists()).toBe(false)
    // dev/prod 胶囊都保留：协作方自己能把预览与生产拉起来（004）；发布按钮仍不在
    expect(card.find('.zc-env-dev').exists()).toBe(true)
    expect(card.find('.zc-env-prod').exists()).toBe(true)
  })

  it('共享卡「工程文件」直接开只读工作台整页，不调系统直开端点', async () => {
    const open = stubOpen()
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()

    await wrapper.find('.zc-shared .zc-menu-files').trigger('click')
    await flushPromises()

    expect(mocks.api.openFolder).not.toHaveBeenCalled()
    expect(open.mock.calls[0][1]).toBe('zerocode-files-91')
    expect(decodeURIComponent(open.mock.calls[0][0])).toBe('/workspaces/91/files?name=共享甲')
  })

  it('共享卡「退出共享」先确认再调 leaveAppShare，成功后重新拉列表', async () => {
    mocks.api.leaveAppShare.mockResolvedValue({ data: { ok: true } })
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()

    await wrapper.find('.zc-shared .zc-menu-leave').trigger('click')
    expect(mocks.api.leaveAppShare).not.toHaveBeenCalled()
    expect(mocks.antd.Modal.confirm).toHaveBeenCalledTimes(1)
    const opts = mocks.antd.Modal.confirm.mock.calls[0][0]
    expect(opts.title).toContain('共享甲')
    expect(opts.okType).toBe('danger')

    mocks.api.listSharedApps.mockResolvedValue({ data: [] })
    await opts.onOk()
    await flushPromises()

    expect(mocks.api.leaveAppShare).toHaveBeenCalledWith(91)
    expect(wrapper.find('.zc-shared').exists()).toBe(false)
  })

  it('共享卡 dev 启停/重启直连后端（按钮文案随状态切换）', async () => {
    mocks.api.devStart.mockResolvedValue({ data: { ok: true } })
    mocks.api.devStop.mockResolvedValue({ data: { ok: true } })
    mocks.api.devRestart.mockResolvedValue({ data: { ok: true } })
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()

    const dev = wrapper.find('.zc-shared .zc-env-dev')
    const [toggle, restart] = dev.findAll('.zc-env-btn')
    expect(toggle.attributes('aria-label')).toBe('停止预览')   // status_dev=running
    await toggle.trigger('click')
    expect(mocks.api.devStop).toHaveBeenCalledWith(91)
    await restart.trigger('click')
    expect(mocks.api.devRestart).toHaveBeenCalledWith(91)
  })

  it('共享卡 prod 启停直连后端（Ticket 004），发布按钮不在协作方卡上', async () => {
    mocks.api.prodStart.mockResolvedValue({ data: { ok: true } })
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()

    const prod = wrapper.find('.zc-shared .zc-env-prod')
    // 胶囊里第一个按钮现在是「申请发布」，启停始终是最后一个
    const toggle = prod.findAll('.zc-env-btn').at(-1)
    expect(toggle.attributes('aria-label')).toBe('启动正式')   // status_prod=stopped
    await toggle.trigger('click')
    expect(mocks.api.prodStart).toHaveBeenCalledWith(91)
    expect(prod.find('.zc-act-publish').exists()).toBe(false)
  })

  it('页头统计严格只算自有：共享应用的运行桶与 CPU 都不进页头', async () => {
    mocks.api.listSharedApps.mockResolvedValue({
      data: [{ ...SHARED_APPS[0], status_prod: 'running' }],
    })
    const wrapper = await mountView(summaryOf([
      item(), item({ app_id: 91, prod_status: 'running', cpu: { value: 90, ts: 't' } }),
    ]))
    const s = Object.fromEntries(wrapper.find('.zc-hero').findAll('.zc-stat')
      .map((c) => [c.find('.zc-stat-label').text(), c.find('.zc-stat-value').text()]))
    expect(s['运行中']).toBe('1')          // 夹具里只有自有 1 个在跑；共享的 running 不算
    expect(s['平均 CPU']).toBe('12.5 %')   // 只含自有读数，不被共享应用的 90% 拉高
  })

  it('共享管理弹框：打开即拉成员与账号列表（剔除自己），成员可移除', async () => {
    mocks.api.getAppShare.mockResolvedValue({ data: {
      members: [{ user_id: 7, nickname: '老王', created_at: '2026-11-16T08:00:00+00:00' }],
      pending_request: null } })
    mocks.api.listUsers.mockResolvedValue({ data: OWN_USERS })
    mocks.api.authMe.mockResolvedValue({ data: { id: 1 } })
    mocks.api.removeAppShare.mockResolvedValue({ data: { ok: true } })

    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-share')[0].trigger('click')
    await flushPromises()

    expect(mocks.api.getAppShare).toHaveBeenCalledWith(1)
    expect(wrapper.vm.shareM.users.map((u) => u.id)).toEqual([7])   // 自己不进候选
    const member = wrapper.find('.zc-share-member')
    expect(member.text()).toContain('老王')

    await member.find('.stub-a-button').trigger('click')
    await flushPromises()
    expect(mocks.api.removeAppShare).toHaveBeenCalledWith(1, 7)
  })

  it('共享管理弹框：选人后点「共享」调 addAppShare 并刷新成员列表', async () => {
    let members = []
    mocks.api.getAppShare.mockImplementation(async () => ({ data: { members, pending_request: null } }))
    mocks.api.listUsers.mockResolvedValue({ data: OWN_USERS })
    mocks.api.authMe.mockResolvedValue({ data: { id: 1 } })
    mocks.api.addAppShare.mockImplementation(async () => {
      members = [{ user_id: 7, nickname: '老王', created_at: '2026-11-16T08:00:00+00:00' }]
      return { data: members[0] }
    })

    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-share')[0].trigger('click')
    await flushPromises()

    wrapper.vm.shareM.pick = 7
    await wrapper.vm.$nextTick()
    await wrapper.find('.zc-share-add .stub-a-button').trigger('click')
    await flushPromises()

    expect(mocks.api.addAppShare).toHaveBeenCalledWith(1, 7)
    expect(wrapper.find('.zc-share-member').text()).toContain('老王')
  })
})

// ---------- 发布申请与审批（Ticket 009，ADR-0050）：被共享者申请 → 所有者批准即执行 ----------
const PENDING_REQ = { id: 55, status: 'pending', reason: null,
                      created_at: '2026-11-16T08:00:00+00:00' }
const pendingShare = (over = {}) => ({
  data: [{ ...SHARED_APPS[0], pending_publish: true, publish_request: PENDING_REQ, ...over }],
})

describe('AppsView 发布申请与审批', () => {
  it('共享卡 prod 段的「发布」位置是「申请发布」：点击调 createPublishRequest', async () => {
    mocks.api.createPublishRequest.mockResolvedValue({ data: PENDING_REQ })
    mocks.api.listSharedApps.mockResolvedValue({ data: SHARED_APPS })
    const wrapper = await mountView()

    const apply = wrapper.find('.zc-shared .zc-act-apply')
    expect(apply.exists()).toBe(true)
    expect(apply.text()).toContain('申请发布')
    expect(apply.attributes('aria-label')).toBe('申请发布')
    await apply.trigger('click')
    await flushPromises()
    expect(mocks.api.createPublishRequest).toHaveBeenCalledWith(91)
  })

  it('栈闸门同样收窄协作方：名单外栈的「申请发布」置灰', async () => {
    mocks.api.listSharedApps.mockResolvedValue({
      data: [{ ...SHARED_APPS[0], stack: 'vue3-deno' }],
    })
    const wrapper = await mountView()
    expect(wrapper.find('.zc-shared .zc-act-apply').attributes('disabled')).toBeDefined()
  })

  it('发布中（publishing）时「申请发布」置灰，理由在 title 上', async () => {
    mocks.api.listSharedApps.mockResolvedValue({
      data: [{ ...SHARED_APPS[0], status_prod: 'publishing' }],
    })
    const wrapper = await mountView()
    const apply = wrapper.find('.zc-shared .zc-act-apply')
    expect(apply.attributes('disabled')).toBeDefined()
    expect(apply.attributes('title')).toContain('发布中')
  })

  it('待审批：按钮置灰写「待审批」，旁边给撤回入口，点击调 withdrawPublishRequest', async () => {
    mocks.api.withdrawPublishRequest.mockResolvedValue({ data: { ok: true } })
    mocks.api.listSharedApps.mockResolvedValue(pendingShare())
    const wrapper = await mountView()

    const prod = wrapper.find('.zc-shared .zc-env-prod')
    expect(prod.find('.zc-act-apply').exists()).toBe(false)
    const waiting = prod.findAll('.zc-env-btn').find((b) => b.attributes('aria-label') === '待审批')
    expect(waiting.attributes('disabled')).toBeDefined()
    expect(waiting.text()).toContain('待审批')
    await prod.find('.zc-act-withdraw').trigger('click')
    await flushPromises()
    expect(mocks.api.withdrawPublishRequest).toHaveBeenCalledWith(91, 55)
  })

  it('驳回：理由常驻卡片，按钮变「重新申请」', async () => {
    mocks.api.listSharedApps.mockResolvedValue({
      data: [{ ...SHARED_APPS[0], publish_request: {
        id: 56, status: 'rejected', reason: '版本说明太潦草',
        created_at: '2026-11-16T08:00:00+00:00' } }],
    })
    const wrapper = await mountView()
    const card = wrapper.find('.zc-shared .stub-card')

    expect(card.find('.zc-reject-reason').text()).toContain('版本说明太潦草')
    const apply = card.find('.zc-act-apply')
    expect(apply.text()).toContain('重新申请')
    expect(apply.attributes('aria-label')).toBe('重新申请发布')
  })

  it('所有者卡片：pending_publish 时 ☰ 上挂红点，没有待审的卡片不挂', async () => {
    mocks.api.listApps.mockResolvedValue({
      data: [{ ...APPS[0], pending_publish: true }, APPS[1], APPS[2], APPS[3]],
    })
    mocks.api.appMetricsSummary.mockResolvedValue(summaryOf([]))
    const wrapper = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()

    const badges = wrapper.findAll('.stub-badge')
    expect(badges).toHaveLength(APPS.length)
    expect(badges[0].attributes('data-dot')).toBe('true')
    expect(badges[0].attributes('title')).toContain('待审批')
    expect(badges[1].attributes('data-dot')).toBe('false')
  })

  it('共享管理弹框待审区块：申请人 + 时间，批准调 approvePublishRequest(appId, rid)', async () => {
    let pending = { ...PENDING_REQ, requester_id: 7, requester_nickname: '老王' }
    mocks.api.getAppShare.mockImplementation(async () => ({ data: { members: [], pending_request: pending } }))
    mocks.api.listUsers.mockResolvedValue({ data: OWN_USERS })
    mocks.api.authMe.mockResolvedValue({ data: { id: 1 } })
    mocks.api.approvePublishRequest.mockImplementation(async () => {
      pending = null
      return { data: { ok: true } }
    })

    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-share')[0].trigger('click')
    await flushPromises()

    const block = wrapper.find('.zc-share-pending')
    expect(block.exists()).toBe(true)
    expect(block.text()).toContain('老王')
    expect(block.text()).toContain('申请发布新版本')

    await block.findAll('.stub-a-button').find((b) => b.text().includes('批准')).trigger('click')
    await flushPromises()
    expect(mocks.api.approvePublishRequest).toHaveBeenCalledWith(1, 55, false)
    expect(wrapper.find('.zc-share-pending').exists()).toBe(false)   // 刷新后区块消失
  })

  it('待审区块驳回：理由为空置灰，填了理由才调 rejectPublishRequest(appId, rid, reason)', async () => {
    let pending = { ...PENDING_REQ, requester_id: 7, requester_nickname: '老王' }
    mocks.api.getAppShare.mockImplementation(async () => ({ data: { members: [], pending_request: pending } }))
    mocks.api.listUsers.mockResolvedValue({ data: OWN_USERS })
    mocks.api.authMe.mockResolvedValue({ data: { id: 1 } })
    mocks.api.rejectPublishRequest.mockImplementation(async () => {
      pending = null
      return { data: { ok: true } }
    })

    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-share')[0].trigger('click')
    await flushPromises()

    const block = wrapper.find('.zc-share-pending')
    const rejectBtn = block.findAll('.stub-a-button').find((b) => b.text().includes('驳回'))
    expect(rejectBtn.attributes('disabled')).toBeDefined()

    wrapper.vm.shareM.rejectReason = '版本说明太潦草'
    await wrapper.vm.$nextTick()
    expect(rejectBtn.attributes('disabled')).toBeUndefined()
    await rejectBtn.trigger('click')
    await flushPromises()
    expect(mocks.api.rejectPublishRequest).toHaveBeenCalledWith(1, 55, '版本说明太潦草')
  })

  it('批准撞上 chat_active（409）：弹确认框，确认后带 force 重试', async () => {
    mocks.api.getAppShare.mockResolvedValue({ data: {
      members: [], pending_request: { ...PENDING_REQ, requester_id: 7, requester_nickname: '老王' } } })
    mocks.api.listUsers.mockResolvedValue({ data: OWN_USERS })
    mocks.api.authMe.mockResolvedValue({ data: { id: 1 } })
    mocks.api.approvePublishRequest
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: {
        code: 'chat_active', message: 'AI 正在修改代码，稍后再发布' } } } })
      .mockResolvedValueOnce({ data: { ok: true } })

    const wrapper = await mountView()
    await wrapper.findAll('.zc-menu-share')[0].trigger('click')
    await flushPromises()

    await wrapper.find('.zc-share-pending').findAll('.stub-a-button')
      .find((b) => b.text().includes('批准')).trigger('click')
    await flushPromises()

    expect(mocks.antd.Modal.confirm).toHaveBeenCalledTimes(1)
    const opts = mocks.antd.Modal.confirm.mock.calls[0][0]
    expect(opts.content).toContain('AI 正在修改代码')
    await opts.onOk()
    await flushPromises()
    expect(mocks.api.approvePublishRequest).toHaveBeenLastCalledWith(1, 55, true)
  })
})

// ---------- 新建向导提交接线 ----------
// 纯函数测试只钉得住「判定」，钉不住「调用点」：v-model 名字打错、参数顺序颠倒、输入框挂错步骤、
// 重置对象漏字段——四种都让功能静默失效而 util 测试全绿。ADR-0088 删掉「仓库地址」「子目录」后，
// 这三条接手原接线用例的职责（载荷形状、重置），并额外钉住两个字段确实不在第三步上了。
describe('AppsView 向导提交接线', () => {
  async function clickBtn(wrapper, label) {
    const btn = wrapper.findAll('.stub-a-button').find((b) => b.text().includes(label))
    expect(btn, `找不到按钮 ${label}`).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
  }
  async function openWizardToStep3(wrapper) {
    await clickBtn(wrapper, '新建应用')                 // a-modal 桩 open 后才渲染内容
    const step1 = wrapper.findAll('input')              // 应用名称 / 应用标识
    await step1[0].setValue('来料登记')
    await step1[1].setValue('lailiao')
    await clickBtn(wrapper, '下一步')                   // nextFrom1 校验 name/slug
    await clickBtn(wrapper, '下一步')                   // nextFrom2：small 档栈合法，不动 form
  }

  it('走完三步 → createApp 只收 name/slug/scale/stack', async () => {
    mocks.api.listApps.mockResolvedValue({ data: STORE_APPS })
    mocks.api.createApp.mockResolvedValue({ data: { id: 1, slug: 'lailiao' } })
    const wrapper = mount(AppsView, { global: { stubs: STORE_STUBS } })
    await flushPromises()
    await openWizardToStep3(wrapper)
    await clickBtn(wrapper, '创建应用')
    expect(mocks.api.createApp).toHaveBeenCalledTimes(1)
    // toStrictEqual 而非 toEqual：多一个 `source` 键（或任何别的键）在这里就得红
    expect(mocks.api.createApp.mock.calls[0][0]).toStrictEqual({
      name: '来料登记', slug: 'lailiao', scale: 'small', stack: 'vue3-fastapi',
    })
  })

  it('第三步只剩「技术栈」一项：仓库地址与子目录已下线（ADR-0088）', async () => {
    mocks.api.listApps.mockResolvedValue({ data: STORE_APPS })
    const wrapper = mount(AppsView, { global: { stubs: STORE_STUBS } })
    await flushPromises()
    await openWizardToStep3(wrapper)
    const labels = wrapper.findAll('.stub-a-form-item')
      .map((i) => i.attributes('label')).filter(Boolean)
    expect(labels).toEqual(['技术栈'])
  })

  it('创建成功后重置 → 重开向导第一步两个输入框是空的', async () => {
    mocks.api.listApps.mockResolvedValue({ data: STORE_APPS })
    mocks.api.createApp.mockResolvedValue({ data: { id: 1, slug: 'lailiao' } })
    const wrapper = mount(AppsView, { global: { stubs: STORE_STUBS } })
    await flushPromises()
    await openWizardToStep3(wrapper)
    await clickBtn(wrapper, '创建应用')
    await clickBtn(wrapper, '新建应用')                 // 重开：current 已回到第一步
    const step1 = wrapper.findAll('input')
    expect(step1[0].element.value).toBe('')
    expect(step1[1].element.value).toBe('')
  })
})

describe('AppsView hero 几何与面卡口径（整页层级统一）', () => {
  const style = TEMPLATE.match(/<style scoped>([\s\S]*?)<\/style>/)?.[1] ?? ''
  const hero = style.match(/\.zc-hero\s*\{([^}]*)\}/)?.[1] ?? ''
  const chip = style.match(/\.zc-hero \.zc-back\s*\{([^}]*)\}/)?.[1] ?? ''

  it('hero 圆角与留白走 token：与其他页的面卡同一档几何', () => {
    expect(hero).toContain('border-radius: var(--zc-radius-card)')
    expect(hero).toMatch(/padding:\s*var\(--zc-space-4\)/)
    expect(hero).not.toMatch(/padding:[^;]*[0-9]+px/)
    expect(hero).not.toMatch(/border-radius:\s*[0-9]+px/)
  })

  it('渐变底保留：应用页仍留一档强调，不并进中性面卡（ADR-0048 D）', () => {
    expect(hero).toContain('linear-gradient')
  })

  it('hero 里的返回胶囊几何同样走 token', () => {
    expect(chip).toContain('border: 1px solid var(--zc-border)')
    expect(chip).toContain('border-radius: var(--zc-radius-pill)')
    expect(chip).not.toMatch(/padding:[^;]*[0-9]+px/)
  })
})

// ---------- 列表分页（ADR-0071）：每页 6 张卡，统计口径仍是全量 ----------
const appFixture = (n, from = 1) => Array.from({ length: n }, (_, i) => ({
  id: from + i, name: `应用${from + i}`, slug: `pg${from + i}`, stack: 'vue3-fastapi', scale: 'small',
  dev_port: 8300 + from + i, prod_port: 8400 + from + i, status_dev: 'stopped', status_prod: 'stopped',
  current_version: null, preview_url: `http://10.0.1.25:${8300 + from + i}`, workspace_id: from + i,
}))

describe('AppsView 列表分页', () => {
  // 每页条数是本机一份全局偏好，用例之间必须各起各的
  beforeEach(() => { window.localStorage.clear() })

  async function mountMany(own, shared = 0) {
    mocks.api.listApps.mockResolvedValue({ data: appFixture(own) })
    mocks.api.listSharedApps.mockResolvedValue({ data: appFixture(shared, 201) })
    mocks.api.appMetricsSummary.mockResolvedValue(summaryOf([]))
    const w = mount(AppsView, { global: { stubs: STUBS } })
    await flushPromises()
    return w
  }
  const names = (nodes) => nodes.map((c) => c.find('.zc-card-name').text())

  it('我的应用每页只出 6 张卡，分页条标的是全量 13', async () => {
    const w = await mountMany(13)
    expect(names(w.findAll('.zc-grid')[0].findAll('.stub-card')))
      .toEqual(['应用1', '应用2', '应用3', '应用4', '应用5', '应用6'])
    const bar = w.findAll('.zc-pager')[0]
    expect(bar.find('.stub-pager').attributes('data-total')).toBe('13')
    expect(bar.find('.stub-pager').attributes('data-size')).toBe('6')
    expect(bar.find('.stub-pager').attributes('data-size-changer')).toBe('on')
    expect(bar.find('.stub-total').text()).toBe('共 13 条')
  })

  it('页头统计与「我的应用」计数用全量，不跟着页码缩水', async () => {
    const w = await mountMany(13)
    expect(w.find('.zc-hero-count').text()).toBe('13')
    expect(w.findAll('.zc-stat-value')[0].text()).toBe('13')
  })

  it('翻到第 2 页换下一批，末页只剩余量', async () => {
    const w = await mountMany(13)
    await w.findAll('.zc-pager')[0].find('.stub-next').trigger('click')
    expect(names(w.findAll('.zc-grid')[0].findAll('.stub-card')))
      .toEqual(['应用7', '应用8', '应用9', '应用10', '应用11', '应用12'])
    await w.findAll('.zc-pager')[0].find('.stub-next').trigger('click')
    expect(names(w.findAll('.zc-grid')[0].findAll('.stub-card'))).toEqual(['应用13'])
    expect(w.findAll('.zc-pager')[0].find('.stub-pager').attributes('data-current')).toBe('3')
  })

  it('「共享给我」自己一条分页，不跟着自有列表翻页', async () => {
    const w = await mountMany(13, 9)
    await w.findAll('.zc-pager')[0].find('.stub-next').trigger('click')
    expect(names(w.find('.zc-shared').findAll('.stub-card')))
      .toEqual(['应用201', '应用202', '应用203', '应用204', '应用205', '应用206'])
    expect(w.findAll('.zc-pager')[1].find('.stub-pager').attributes('data-current')).toBe('1')
    expect(w.findAll('.zc-pager')[1].find('.stub-pager').attributes('data-total')).toBe('9')
  })

  it('共享块标题上的计数是全量条数，分页只影响眼下这几张卡', async () => {
    const w = await mountMany(1, 9)
    expect(w.find('.zc-shared-count').text()).toBe('9')
    await w.findAll('.zc-pager')[1].find('.stub-next').trigger('click')
    expect(names(w.find('.zc-shared').findAll('.stub-card')))
      .toEqual(['应用207', '应用208', '应用209'])
    expect(w.find('.zc-shared-count').text()).toBe('9')
  })
  it('商店入口的判据排除导入应用（真闸门在 app/store/release.py 的闸门 0b）', () => {
    // 断言判据而不是断言某个 DOM 位置：菜单项要不要展开、在哪个弹层里，都是布局的事；
    // 会漂的是「排除条件有没有跟着 predicate 走」，这条钉的就是它。
    const line = TEMPLATE.split('\n').find((l) => l.includes('const canReleaseToStore'))
    expect(line).toBeTruthy()
    expect(line).toContain('!isImported(a)')
  })
})

describe('导入现有项目入口（票 003）', () => {
  // 挂真实子组件而不是桩：要验的就是父↦子这条接线（v-if 的挂载时机、载荷原样转发、
  // 失败时向导留着），换成桩这些全退化成「组件存在吗」。
  const entry = (w) => w.findAll('button').find((b) => b.text().includes('导入现有项目'))

  it('入口按钮在卡面工具条上，且向导只在点开后挂载', async () => {
    const w = await mountView()
    expect(w.findComponent(ImportWizard).exists()).toBe(false)
    await entry(w).trigger('click')
    expect(w.findComponent(ImportWizard).exists()).toBe(true)
  })

  it('确认清单的载荷原样送后端，成功后关向导并刷新列表', async () => {
    const w = await mountView()
    await entry(w).trigger('click')
    mocks.api.createImportedApp.mockResolvedValue({ data: { id: 9, name: '订单中心' } })
    const payload = { probe_id: 't1', name: '订单中心', slug: 'order', services: [], infra: [] }
    w.findComponent(ImportWizard).vm.$emit('confirmed', payload)
    await flushPromises()
    expect(mocks.api.createImportedApp).toHaveBeenCalledWith(payload)
    expect(w.findComponent(ImportWizard).exists()).toBe(false)
    // 列表要重取：新卡片不刷新就看不见，用户会以为没建成又点一次
    expect(mocks.api.listApps.mock.calls.length).toBeGreaterThan(1)
  })

  it('后端给了中文原因就用它，且失败时向导留着让人改一格再提交', async () => {
    const w = await mountView()
    await entry(w).trigger('click')
    mocks.api.createImportedApp.mockRejectedValue({
      response: { data: { detail: '导入清单还有未解决的问题：入口服务必须恰好一个' } },
    })
    w.findComponent(ImportWizard).vm.$emit('confirmed', { probe_id: 't', name: 'n', slug: 's' })
    await flushPromises()
    expect(mocks.antd.message.error).toHaveBeenCalledWith(expect.stringContaining('入口服务'))
    expect(w.findComponent(ImportWizard).exists()).toBe(true)
  })
})

// 测试徽章（规格 2026-12-24 §2.6，ADR-0098）：卡片只渲染，判定全在 utils/testBadge。
// 这里钉的是「接线」——四态文案上卡、hover 带明细、导入应用不亮。四态本身由 testBadge.test.js 覆盖。
describe('AppsView 测试徽章', () => {
  const arm = (over = {}) => ({ passed: null, exit_code: null, tested_at: null, stale: false, ...over })
  const withStatus = (over) => [{
    id: 1, name: '甲', slug: 'aaa', stack: 'vue3-fastapi', scale: 'small', dev_port: 8301,
    prod_port: 8401, status_dev: 'stopped', status_prod: 'running', current_version: null,
    preview_url: 'http://10.0.1.25:8301', workspace_id: 11, ...over,
  }]

  const tags = (w) => w.findAll('.stub-a-tag').filter((t) => t.text().startsWith('测试'))

  it('跑过测试档时卡片标题栏亮出前后端两臂', async () => {
    const w = await mountView(null, withStatus({
      test_status: { backend: arm({ passed: true, exit_code: 0 }), frontend: arm({ passed: false, exit_code: 1 }) },
    }))
    const badge = tags(w)[0]
    expect(badge.text()).toContain('后端✓')
    expect(badge.text()).toContain('前端✗')
    expect(badge.attributes('color')).toBe('red')
  })

  it('hover 逐栈给出状态与时间，过期说明保留上次结果', async () => {
    const w = await mountView(null, withStatus({
      test_status: {
        backend: arm({ passed: true, stale: true, tested_at: '2026-12-24T02:00:00+00:00' }),
        frontend: arm(),
      },
    }))
    const title = tags(w)[0].attributes('title')
    expect(title).toContain('后端：已过期（上次通过')
    expect(title).toContain('前端：未跑')
  })

  it('导入应用没有 test_status，不亮徽章', async () => {
    const w = await mountView(null, withStatus({ stack: 'imported', origin: 'imported', test_status: null }))
    expect(tags(w)).toHaveLength(0)
  })

  it('共享列表卡片同形渲染', async () => {
    // 默认自有列表 APPS 全都没有 test_status（不亮徽章），所以页面上出现徽章就只可能来自共享卡
    mocks.api.listSharedApps.mockResolvedValue({ data: withStatus({
      name: '共享甲', test_status: { backend: arm({ passed: true }), frontend: arm() },
    }) })
    const w = await mountView()
    expect(w.text()).toContain('测试 后端✓')
  })
})
