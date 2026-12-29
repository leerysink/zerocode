// @vitest-environment happy-dom
// FilePanel 工具条「打开文件夹」入口的行为契约：
//   位置在「刷新」右侧；auto 按访问地址分流；直开失败必须降级到内置文件管理器（不能只弹错误了之）。
//   内置那一路现在是新标签打开整页，所以这里桩掉 window.open，断言拼出来的地址。
// mock 掉 api 层与 antd message，专注验证分流本身。
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { h } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../api', () => ({
  // FilePanel 直接使用（整页化后本组件不再挂 WorkspaceExplorer，listDir 只是历史遗留桩）
  tree: vi.fn(), readFile: vi.fn(), saveFile: vi.fn(), getFileChanges: vi.fn(),
  listDir: vi.fn(), openFolder: vi.fn(),
  // chat / config store 会经 api 层拉数据
  listWorkspaces: vi.fn(), getMessages: vi.fn(), getSessionDetail: vi.fn(),
  listModels: vi.fn(), patchSessionModel: vi.fn(), getConfig: vi.fn(), putConfig: vi.fn(),
  wsUrl: vi.fn(() => 'ws://t'),
}))
vi.mock('ant-design-vue', () => ({
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

import { tree, openFolder, listDir, getConfig, readFile, saveFile, getFileChanges } from '../api'
import { message } from 'ant-design-vue'
import FilePanel from './FilePanel.vue'
import DiffBlock from './DiffBlock.vue'
import { useChatStore } from '../stores/chat'

// 只渲染默认插槽的桩：让工具条与按钮在 happy-dom 下真实存在（无编译器，故用 h 而非 template）
const slotDiv = (name) => ({
  name,
  render() {
    return h('div', { class: `stub-${name}` }, this.$slots.default ? this.$slots.default() : [])
  },
})
const ButtonStub = {
  name: 'a-button',
  render() {
    return h('button', { class: 'stub-btn', onClick: (e) => this.$emit('click', e) },
      this.$slots.default ? this.$slots.default() : [])
  },
}
const AlertStub = {
  name: 'a-alert',
  props: ['message'],
  render() {
    return h('div', { class: 'stub-a-alert' }, this.message)
  },
}
const SiderStub = {
  name: 'a-layout-sider',
  props: ['width', 'collapsed', 'collapsedWidth'],
  render() {
    return h('div', {
      class: 'stub-a-layout-sider',
      'data-width': String(this.width),
      'data-collapsed': String(this.collapsed),
    }, this.$slots.default ? this.$slots.default() : [])
  },
}
const MemoryPanelStub = {
  name: 'MemoryPanel',
  props: ['workspaceId'],
  render: () => h('div', { class: 'stub-memory' }),
}
// 渲染全部节点（含 children）并把节点对象交给 title 插槽：右键「引用 @」菜单靠它可观测
const TreeStub = {
  name: 'a-tree',
  props: ['treeData', 'expandedKeys'],
  emits: ['select', 'update:expandedKeys'],
  render() {
    const rows = []
    const walk = (nodes) => {
      for (const n of nodes || []) {
        rows.push(h('div', { class: 'stub-fp-tree-node', key: n.key, 'data-key': n.key }, [
          this.$slots.title ? this.$slots.title({ ...n }) : h('span', n.title),
        ]))
        if (n.children) walk(n.children)
      }
    }
    walk(this.treeData)
    return h('div', { class: 'stub-a-tree' }, rows)
  },
}
const STUBS = {
  'a-layout-sider': SiderStub,
  'a-tabs': slotDiv('a-tabs'),
  'a-tab-pane': slotDiv('a-tab-pane'),
  'a-button': ButtonStub,
  'a-spin': slotDiv('a-spin'),
  'a-empty': slotDiv('a-empty'),
  'a-tree': TreeStub,
  'a-alert': AlertStub,
  'a-textarea': slotDiv('a-textarea'),
  'a-modal': slotDiv('a-modal'),
  'a-table': slotDiv('a-table'),
  'a-breadcrumb': slotDiv('a-breadcrumb'),
  'a-tooltip': slotDiv('a-tooltip'),
  DiffBlock: true,
  MemoryPanel: MemoryPanelStub,
}

// mode 走真实链路：ensureLoaded 从 /api/config 取值，故桩上 fs.open_folder_mode
async function mountPanel(mode = 'auto', nodes = [], props = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  getConfig.mockResolvedValue({ data: { 'fs.open_folder_mode': mode } })
  tree.mockResolvedValue({ data: nodes })
  listDir.mockResolvedValue({ data: { path: '', parent: null, entries: [] } })
  const wrapper = mount(FilePanel, {
    props: { workspaceId: 7, ...props },
    global: { plugins: [pinia], stubs: STUBS },
  })
  await flushPromises()
  return wrapper
}

// 「文件」tab 工具条里的第二个按钮就是「打开文件夹」
async function clickOpen(wrapper) {
  await wrapper.findAll('.zc-fp-toolbar')[0].findAll('button')[1].trigger('click')
  await flushPromises()
}

// 新标签整页的可观測替身：ret 默认返回一个窗口对象（未被拦截）
function stubOpen(ret = {}) {
  const open = vi.fn(() => ret)
  vi.stubGlobal('open', open)
  return open
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('FilePanel 打开文件夹入口', () => {
  it('按钮就在「刷新」右侧', async () => {
    const wrapper = await mountPanel()
    const labels = wrapper.findAll('.zc-fp-toolbar')[0].findAll('button').map((b) => b.text().trim())
    expect(labels).toEqual(['刷新', '打开文件夹'])
  })

  it('auto + 本机访问：调起系统资源管理器，不碰 window.open', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    const open = stubOpen()
    openFolder.mockResolvedValue({ data: { ok: true, path: 'D:/ws' } })
    const wrapper = await mountPanel('auto')

    await clickOpen(wrapper)

    expect(openFolder).toHaveBeenCalledWith(7)
    expect(open).not.toHaveBeenCalled()
  })

  it('auto + 远端访问（局域网 / 远端桌面）：新标签打开整页，完全不请求直开', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    const open = stubOpen()
    const wrapper = await mountPanel('auto')

    await clickOpen(wrapper)

    expect(openFolder).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalledWith('/workspaces/7/files', 'zerocode-files-7')
  })

  it('直开失败：降级新标签打开整页并说明原因', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    const open = stubOpen()
    openFolder.mockRejectedValue({ response: { data: { detail: '打开文件夹失败：找不到 xdg-open' } } })
    const wrapper = await mountPanel('auto')

    await clickOpen(wrapper)

    expect(open).toHaveBeenCalledWith('/workspaces/7/files', 'zerocode-files-7')
    expect(message.info).toHaveBeenCalled()
  })

  it('系统参数强制 web：本机访问也用内置文件管理器整页', async () => {
    vi.stubGlobal('location', { hostname: 'localhost' })
    const open = stubOpen()
    const wrapper = await mountPanel('web')

    await clickOpen(wrapper)

    expect(openFolder).not.toHaveBeenCalled()
    expect(open).toHaveBeenCalledWith('/workspaces/7/files', 'zerocode-files-7')
  })

  it('系统参数强制 system：远端访问也照请求直开（人工覆盖优先于地址判定）', async () => {
    vi.stubGlobal('location', { hostname: '10.1.2.3' })
    openFolder.mockResolvedValue({ data: { ok: true } })
    const wrapper = await mountPanel('system')

    await clickOpen(wrapper)

    expect(openFolder).toHaveBeenCalledWith(7)
  })

  it('边界：地址带上工作区名，整页顶栏不必再请求一次才知道标题', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    const open = stubOpen()
    const wrapper = await mountPanel('auto')
    useChatStore().workspaces = [{ id: 7, name: '订单台账' }]

    await clickOpen(wrapper)

    const url = open.mock.calls[0][0]
    expect(url.startsWith('/workspaces/7/files?name=')).toBe(true)
    expect(decodeURIComponent(url.split('?name=')[1])).toBe('订单台账')
  })

  it('边界：新标签被浏览器拦截（open 返回 null）时给出可操作的提示，不静默失败', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    stubOpen(null)
    const wrapper = await mountPanel('auto')

    await clickOpen(wrapper)

    expect(message.warning).toHaveBeenCalled()
  })

  it('边界：没加载到工作区名时地址是干净的，不带 ?name=', async () => {
    vi.stubGlobal('location', { hostname: '192.168.1.20' })
    const open = stubOpen()
    const wrapper = await mountPanel('auto')

    await clickOpen(wrapper)

    expect(open.mock.calls[0][0]).toBe('/workspaces/7/files')
    expect(message.warning).not.toHaveBeenCalled()
  })
})

describe('FilePanel 受控宽度与收起', () => {
  it('默认 300 展开；宽度与收起状态原样交给 sider，antd 自带 trigger 不再挂', async () => {
    const wrapper = await mountPanel()
    const sider = wrapper.find('.stub-a-layout-sider')
    expect(sider.attributes('data-width')).toBe('300')
    expect(sider.attributes('data-collapsed')).toBe('false')

    await wrapper.setProps({ width: 420, collapsed: true })
    expect(wrapper.find('.stub-a-layout-sider').attributes('data-width')).toBe('420')
    expect(wrapper.find('.stub-a-layout-sider').attributes('data-collapsed')).toBe('true')
  })
})

describe('FilePanel 只读预览与查看具体', () => {
  const NODES = [
    { name: 'src', path: 'src', type: 'dir', children: [{ name: 'a.md', path: 'src/a.md', type: 'file' }] },
    { name: 'broken.bin', path: 'broken.bin', type: 'file' },
  ]

  async function selectFile(wrapper, path) {
    await wrapper.vm.onSelect([path])
    await flushPromises()
  }

  it('选中可读文件只展示只读预览：没有编辑/保存/取消，也不调用 saveFile', async () => {
    readFile.mockResolvedValue({ data: { content: '# 标题' } })
    const wrapper = await mountPanel('auto', NODES)

    await selectFile(wrapper, 'src/a.md')

    expect(wrapper.find('.zc-fp-content').text()).toContain('# 标题')
    expect(wrapper.find('.zc-fp-editor').exists()).toBe(false)
    const labels = wrapper.findAll('button').map((b) => b.text().trim())
    expect(labels).not.toContain('编辑')
    expect(labels).not.toContain('保存')
    expect(labels).not.toContain('取消')
    expect(saveFile).not.toHaveBeenCalled()
    expect(readFile).toHaveBeenCalledWith(7, 'src/a.md')
  })

  it('选中可读文件出现「查看具体」，新标签地址带 name 与 file 且都编码', async () => {
    const open = stubOpen()
    readFile.mockResolvedValue({ data: { content: 'x' } })
    const wrapper = await mountPanel('auto', NODES)
    useChatStore().workspaces = [{ id: 7, name: '订单 台账' }]

    await selectFile(wrapper, 'src/a.md')
    expect(wrapper.find('.zc-fp-open-editor').text()).toBe('查看具体')
    await wrapper.find('.zc-fp-open-editor').trigger('click')

    expect(open).toHaveBeenCalledWith(
      '/workspaces/7/files?name=%E8%AE%A2%E5%8D%95%20%E5%8F%B0%E8%B4%A6&file=src%2Fa.md',
      'zerocode-files-7',
    )
    expect(message.warning).not.toHaveBeenCalled()
  })

  it('「查看具体」的新标签被拦截时给可操作提示，不静默失败', async () => {
    stubOpen(null)
    readFile.mockResolvedValue({ data: { content: 'x' } })
    const wrapper = await mountPanel('auto', NODES)

    await selectFile(wrapper, 'src/a.md')
    await wrapper.find('.zc-fp-open-editor').trigger('click')

    expect(message.warning).toHaveBeenCalled()
  })

  it('读取失败（二进制/超限）照旧展示 detail，且不出现「查看具体」', async () => {
    readFile.mockRejectedValue({ response: { data: { detail: '不支持读取的文件（二进制或超过200KB）' } } })
    const wrapper = await mountPanel('auto', NODES)

    await selectFile(wrapper, 'broken.bin')

    expect(wrapper.find('.stub-a-alert').text()).toContain('不支持读取的文件')
    expect(wrapper.find('.zc-fp-open-editor').exists()).toBe(false)
  })

  it('切工作区清空预览与「查看具体」', async () => {
    readFile.mockResolvedValue({ data: { content: '# 标题' } })
    const wrapper = await mountPanel('auto', NODES)
    await selectFile(wrapper, 'src/a.md')

    await wrapper.setProps({ workspaceId: 8 })
    await flushPromises()

    expect(wrapper.find('.zc-fp-preview').exists()).toBe(false)
    expect(wrapper.find('.zc-fp-open-editor').exists()).toBe(false)
  })
})

describe('FilePanel 变更记录的查看具体入口', () => {
  const CHANGES = [
    { id: 345, path: 'src/a.md', action: 'edit', diff: '--- a/src/a.md\n+++ b/src/a.md\n' },
    { id: 346, path: 'src/b.md', action: 'create', diff: '--- a/src/b.md\n+++ b/src/b.md\n' },
  ]

  async function openChanges() {
    getFileChanges.mockResolvedValue({ data: CHANGES })
    const wrapper = await mountPanel('web')
    useChatStore().currentSessionId = 12
    await wrapper.vm.onTabClick('changes')
    await flushPromises()
    return wrapper
  }

  it('每条变更把会话 id 与记录 id 交给 DiffBlock，「查看具体」才知道要打开哪一条', async () => {
    const wrapper = await openChanges()
    const blocks = wrapper.findAllComponents(DiffBlock)

    expect(blocks).toHaveLength(2)
    expect(blocks[0].props('changeId')).toBe(345)
    expect(blocks[0].props('sessionId')).toBe(12)
    expect(blocks[1].props('changeId')).toBe(346)
  })
})

describe('FilePanel 共享权限（ADR-0102）', () => {
  it('被共享者（canOpenFolder=false）：隐藏「打开文件夹」，记忆页签仍可见，文件树可用', async () => {
    const wrapper = await mountPanel('auto', [], { readOnly: false, canOpenFolder: false })
    const labels = wrapper.findAll('.zc-fp-toolbar')[0].findAll('button').map((b) => b.text().trim())
    expect(labels).toEqual(['刷新'])
    expect(wrapper.find('.stub-memory').exists()).toBe(true)
    expect(tree).toHaveBeenCalledWith(7)
  })

  it('所有者：两个入口都在，记忆页签照常渲染', async () => {
    const wrapper = await mountPanel('auto')
    const labels = wrapper.findAll('.zc-fp-toolbar')[0].findAll('button').map((b) => b.text().trim())
    expect(labels).toEqual(['刷新', '打开文件夹'])
    expect(wrapper.find('.stub-memory').exists()).toBe(true)
  })
})

describe('FilePanel 右键引用 @（规格 2026-12-28）', () => {
  const NODES = [
    { name: 'src', path: 'src', type: 'dir', children: [{ name: 'a.md', path: 'src/a.md', type: 'file' }] },
    { name: 'b.txt', path: 'b.txt', type: 'file' },
  ]

  it('右键文件弹出「引用 @」，点击后把路径交给 chat store 并关闭菜单', async () => {
    const wrapper = await mountPanel('auto', NODES)
    const node = () => wrapper.find('.zc-fp-node[data-path="src/a.md"]')
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(false)

    await node().trigger('contextmenu')
    expect(wrapper.find('.zc-fp-node-menu-item').text()).toBe('引用 @')
    await wrapper.find('.zc-fp-node-menu-item').trigger('click')
    await flushPromises()

    expect(useChatStore().mentionRequest).toEqual({ path: 'src/a.md' })
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(false)
  })

  it('连续右键两个文件分别写入对应路径', async () => {
    const wrapper = await mountPanel('auto', NODES)
    await wrapper.find('.zc-fp-node[data-path="src/a.md"]').trigger('contextmenu')
    await wrapper.find('.zc-fp-node-menu-item').trigger('click')
    expect(useChatStore().mentionRequest).toEqual({ path: 'src/a.md' })
    useChatStore().mentionRequest = null

    await wrapper.find('.zc-fp-node[data-path="b.txt"]').trigger('contextmenu')
    await wrapper.find('.zc-fp-node-menu-item').trigger('click')
    expect(useChatStore().mentionRequest).toEqual({ path: 'b.txt' })
  })

  it('右键目录同样弹「引用 @」，点击写入目录路径', async () => {
    const wrapper = await mountPanel('auto', NODES)
    await wrapper.find('.zc-fp-node[data-path="src"]').trigger('contextmenu')
    expect(wrapper.find('.zc-fp-node-menu-item').text()).toBe('引用 @')
    await wrapper.find('.zc-fp-node-menu-item').trigger('click')
    await flushPromises()
    expect(useChatStore().mentionRequest).toEqual({ path: 'src' })
  })

  it('共享只读旁观（无输入框）：右键不出菜单', async () => {
    const wrapper = await mountPanel('auto', NODES, { readOnly: true })
    await wrapper.find('.zc-fp-node[data-path="b.txt"]').trigger('contextmenu')
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(false)
  })

  it('Esc 与点击菜单外关闭菜单且不写入引用', async () => {
    const wrapper = await mountPanel('auto', NODES)
    await wrapper.find('.zc-fp-node[data-path="b.txt"]').trigger('contextmenu')
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(true)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(false)

    await wrapper.find('.zc-fp-node[data-path="b.txt"]').trigger('contextmenu')
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(true)
    document.body.click()
    await wrapper.vm.$nextTick()
    expect(wrapper.find('.zc-fp-node-menu').exists()).toBe(false)
    expect(useChatStore().mentionRequest).toBe(null)
  })
})
