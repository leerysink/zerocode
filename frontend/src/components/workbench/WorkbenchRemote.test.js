// @vitest-environment happy-dom
// 工作台「远端」区（ADR-0103 / 票 003）：未配置引导、保存显示、断开、自动推开关。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import Antd, { Modal } from 'ant-design-vue'

vi.mock('../../api', () => ({
  gitRemoteGet: vi.fn(),
  gitRemoteSave: vi.fn(),
  gitRemoteDelete: vi.fn(),
  gitRemoteStatus: vi.fn(),
  gitPush: vi.fn(),
  gitPull: vi.fn(),
  gitRemoteCreate: vi.fn(),
}))
vi.mock('ant-design-vue', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    Modal: { ...actual.Modal, confirm: vi.fn() },
    message: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  }
})

import {
  gitRemoteGet, gitRemoteSave, gitRemoteDelete, gitRemoteStatus, gitPush, gitPull,
  gitRemoteCreate,
} from '../../api'
import { message } from 'ant-design-vue'
import WorkbenchRemote from './WorkbenchRemote.vue'

const UNCONFIGURED = { ok: true, configured: false }
const CONFIGURED = {
  ok: true, configured: true, url: 'https://gitee.com/u/r.git', provider: 'gitee',
  auth_provider: 'gitee', auto_push: false, updated_at: 't',
}

function mountRemote(props = {}) {
  return mount(WorkbenchRemote, {
    props: { workspaceId: 7, ...props },
    global: { plugins: [Antd] },
    attachTo: document.body,
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  message.success.mockClear?.()
  document.body.innerHTML = ''
  gitRemoteGet.mockResolvedValue({ data: UNCONFIGURED })
  gitRemoteStatus.mockResolvedValue({ data: {
    ok: true, known: true, ahead: 0, behind: 0, branch: 'master', remote_has_branch: true,
  } })
})

describe('WorkbenchRemote', () => {
  it('未配置：只显示引导与配置按钮，不出现写动作', async () => {
    const w = mountRemote()
    await flushPromises()
    expect(w.find('[data-test="wb-remote-config-btn"]').exists()).toBe(true)
    expect(w.text()).toContain('未配置远端')
    expect(w.find('[data-test="wb-remote-autopush"]').exists()).toBe(false)
    expect(w.find('[data-test="wb-remote-form"]').exists()).toBe(false)
  })

  it('配置远端：提交 workspace_id + url + auth_provider，成功后显示地址与自动推开关', async () => {
    gitRemoteSave.mockResolvedValue({ data: CONFIGURED })
    const w = mountRemote()
    await flushPromises()
    await w.find('[data-test="wb-remote-config-btn"]').trigger('click')
    expect(w.find('[data-test="wb-remote-form"]').exists()).toBe(true)
    await w.find('[data-test="wb-remote-url-input"]').setValue('https://gitee.com/u/r.git')
    await w.find('[data-test="wb-remote-save"]').trigger('click')
    await flushPromises()
    expect(gitRemoteSave).toHaveBeenCalledWith({
      workspace_id: 7, url: 'https://gitee.com/u/r.git', auth_provider: 'gitee',
    })
    expect(w.find('[data-test="wb-remote-url"]').text()).toContain('gitee.com/u/r.git')
    expect(w.find('[data-test="wb-remote-autopush"]').exists()).toBe(true)
    expect(w.find('[data-test="wb-remote-form"]').exists()).toBe(false)
  })

  it('保存失败：显示后端 detail，不切已配置态', async () => {
    gitRemoteSave.mockRejectedValue({ response: { data: { detail: '远端地址必须是 https:// 开头' } } })
    const w = mountRemote()
    await flushPromises()
    await w.find('[data-test="wb-remote-config-btn"]').trigger('click')
    await w.find('[data-test="wb-remote-url-input"]').setValue('http://x/y')
    await w.find('[data-test="wb-remote-save"]').trigger('click')
    await flushPromises()
    expect(message.error).toHaveBeenCalledWith('远端地址必须是 https:// 开头')
    expect(w.find('[data-test="wb-remote-url"]').exists()).toBe(false)
  })

  it('已配置：自动推开关调 PUT auto_push；断开经确认后删配置', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    gitRemoteSave.mockResolvedValue({ data: { ...CONFIGURED, auto_push: true } })
    gitRemoteDelete.mockResolvedValue({ data: { ok: true } })
    const w = mountRemote()
    await flushPromises()
    const sw = w.find('[data-test="wb-remote-autopush"]')
    await sw.trigger('click')
    await flushPromises()
    expect(gitRemoteSave).toHaveBeenCalledWith({ workspace_id: 7, auto_push: true })

    await w.find('[data-test="wb-remote-disconnect"]').trigger('click')
    expect(Modal.confirm).toHaveBeenCalledTimes(1)
    const opts = Modal.confirm.mock.calls[0][0]
    expect(opts.content).toContain('不会删除远端仓库')
    await opts.onOk()
    await flushPromises()
    expect(gitRemoteDelete).toHaveBeenCalledWith(7)
    expect(w.find('[data-test="wb-remote-config-btn"]').exists()).toBe(true)
  })

  it('只读：渲染状态但不给配置/断开/修改入口', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    const w = mountRemote({ readOnly: true })
    await flushPromises()
    expect(w.find('[data-test="wb-remote-url"]').exists()).toBe(true)
    expect(w.find('[data-test="wb-remote-edit"]').exists()).toBe(true)
    expect(w.find('[data-test="wb-remote-edit"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="wb-remote-disconnect"]').attributes('disabled')).toBeDefined()
  })

  it('未配置只读：没有配置按钮', async () => {
    const w = mountRemote({ readOnly: true })
    await flushPromises()
    expect(w.find('[data-test="wb-remote-config-btn"]').exists()).toBe(false)
  })

  it('已配置：展示同步状态；推送成功后刷新状态', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    gitRemoteStatus.mockResolvedValueOnce({ data: {
      ok: true, known: true, ahead: 1, behind: 0, branch: 'master', remote_has_branch: true,
    } })
    gitPush.mockResolvedValue({ data: { ok: true, pushed: true, sha: 'abc1234', branch: 'master' } })
    gitRemoteStatus.mockResolvedValueOnce({ data: {
      ok: true, known: true, ahead: 0, behind: 0, branch: 'master', remote_has_branch: true,
    } })
    const w = mountRemote()
    await flushPromises()
    expect(w.find('[data-test="wb-remote-status"]').text()).toBe('领先 1')
    await w.find('[data-test="wb-remote-push"]').trigger('click')
    await flushPromises()
    expect(gitPush).toHaveBeenCalledWith({ workspace_id: 7, confirm: false })
    expect(message.success).toHaveBeenCalledWith('已推送到远端')
    expect(w.find('[data-test="wb-remote-status"]').text()).toBe('已同步')
  })

  it('推前扫描命中：弹二次确认，确认后带 confirm 重试', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    gitPush.mockResolvedValueOnce({ data: {
      ok: false, code: 'needs_confirm', blocked: ['cfg.py'], detail: '疑似凭据',
    } })
    gitPush.mockResolvedValueOnce({ data: { ok: true, pushed: true, sha: 'abc1234', branch: 'master' } })
    const w = mountRemote()
    await flushPromises()
    await w.find('[data-test="wb-remote-push"]').trigger('click')
    await flushPromises()
    expect(Modal.confirm).toHaveBeenCalledTimes(1)
    const opts = Modal.confirm.mock.calls[0][0]
    expect(opts.content).toContain('cfg.py')
    await opts.onOk()
    await flushPromises()
    expect(gitPush).toHaveBeenLastCalledWith({ workspace_id: 7, confirm: true })
  })

  it('推送失败：按后端 detail / code 缺省给可读文案', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    gitPush.mockResolvedValueOnce({ data: { ok: false, code: 'no_token', detail: '' } })
    const w = mountRemote()
    await flushPromises()
    await w.find('[data-test="wb-remote-push"]').trigger('click')
    await flushPromises()
    expect(message.error).toHaveBeenCalledWith('请先在「设置 → Git 托管」配置对应平台的访问令牌')
  })

  it('拉取成功：提示提交数并 emit pulled', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    gitPull.mockResolvedValue({ data: { ok: true, pulled: true, commits: 2, sha: 'abc1234', branch: 'master' } })
    const w = mountRemote()
    await flushPromises()
    await w.find('[data-test="wb-remote-pull"]').trigger('click')
    await flushPromises()
    expect(gitPull).toHaveBeenCalledWith({ workspace_id: 7 })
    expect(message.success).toHaveBeenCalledWith('已拉取 2 个提交')
    expect(w.emitted('pulled')).toBeTruthy()
  })

  it('拉取被拒（分叉）：显示领先 / 落后数', async () => {
    gitRemoteGet.mockResolvedValue({ data: CONFIGURED })
    gitPull.mockResolvedValue({ data: { ok: false, code: 'diverged', ahead: 1, behind: 2, detail: '' } })
    const w = mountRemote()
    await flushPromises()
    await w.find('[data-test="wb-remote-pull"]').trigger('click')
    await flushPromises()
    expect(message.error).toHaveBeenCalledWith('本地与远端已分叉（领先 1 · 落后 2），需人工处理，不会自动合并')
  })

  it('代建仓：预填派生仓库名、默认私有，成功后切已配置态', async () => {
    gitRemoteCreate.mockResolvedValue({ data: { ...CONFIGURED, url: 'https://gitee.com/u/my-app.git' } })
    const w = mountRemote({ defaultRepoName: 'My App' })
    await flushPromises()
    await w.find('[data-test="wb-remote-create-btn"]').trigger('click')
    expect(w.find('[data-test="wb-remote-create-name"]').element.value).toBe('my-app')
    await w.find('[data-test="wb-remote-create-save"]').trigger('click')
    await flushPromises()
    expect(gitRemoteCreate).toHaveBeenCalledWith({
      workspace_id: 7, provider: 'gitee', name: 'my-app', private: true,
    })
    expect(w.find('[data-test="wb-remote-url"]').text()).toContain('my-app.git')
  })

  it('代建仓：勾选公开 → private false；失败报错且不落已配置态', async () => {
    gitRemoteCreate.mockRejectedValue({ response: { data: { detail: '仓库名可能已存在或不合规' } } })
    const w = mountRemote({ defaultRepoName: 'My App' })
    await flushPromises()
    await w.find('[data-test="wb-remote-create-btn"]').trigger('click')
    await w.find('[data-test="wb-remote-create-public"]').setValue(true)
    await w.find('[data-test="wb-remote-create-save"]').trigger('click')
    await flushPromises()
    expect(gitRemoteCreate).toHaveBeenCalledWith({
      workspace_id: 7, provider: 'gitee', name: 'my-app', private: false,
    })
    expect(message.error).toHaveBeenCalledWith('仓库名可能已存在或不合规')
    expect(w.find('[data-test="wb-remote-url"]').exists()).toBe(false)
  })

  it('代建仓平台下拉含 GitLab，选 GitLab 提交 provider=gitlab', async () => {
    gitRemoteCreate.mockResolvedValue({ data: {
      ok: true, configured: true, url: 'https://gitlab.corp.example/team/my-app.git',
      provider: 'gitlab', auth_provider: 'gitlab', auto_push: false, updated_at: 't',
    } })
    const w = mountRemote({ defaultRepoName: 'My App' })
    await flushPromises()
    await w.find('[data-test="wb-remote-create-btn"]').trigger('click')
    const sel = w.findComponent({ name: 'ASelect' })
    expect(sel.exists()).toBe(true)
    await sel.find('.ant-select-selector').trigger('mousedown')
    await flushPromises()
    const labels = Array.from(document.querySelectorAll('.ant-select-item-option-content'))
      .map((el) => el.textContent.trim())
    expect(labels).toContain('GitLab')
    await sel.vm.$emit('update:value', 'gitlab')
    await flushPromises()
    await w.find('[data-test="wb-remote-create-save"]').trigger('click')
    await flushPromises()
    expect(gitRemoteCreate).toHaveBeenCalledWith({
      workspace_id: 7, provider: 'gitlab', name: 'my-app', private: true,
    })
  })

  it('GitLab 远端：展示 GitLab 平台标签；绑定表单提示自动识别且单选仍只有 Gitee/GitHub', async () => {
    gitRemoteGet.mockResolvedValueOnce({ data: {
      ok: true, configured: true, url: 'https://gitlab.corp.example/team/app.git',
      provider: 'gitlab', auth_provider: 'gitlab', auto_push: false, updated_at: 't',
    } })
    const w = mountRemote()
    await flushPromises()
    expect(w.text()).toContain('GitLab')
    expect(w.find('[data-test="wb-remote-auth-tag"]').exists()).toBe(false)

    gitRemoteGet.mockResolvedValueOnce({ data: UNCONFIGURED })
    const w2 = mountRemote()
    await flushPromises()
    await w2.find('[data-test="wb-remote-config-btn"]').trigger('click')
    expect(w2.text()).toContain('GitLab 主机按其已存实例地址自动识别')
    expect(w2.find('[data-test="wb-remote-auth"]').text()).not.toContain('GitLab')
  })

  it('加载失败显示错误与重试', async () => {
    gitRemoteGet.mockRejectedValueOnce({ response: { data: { detail: '工作区不存在' } } })
    const w = mountRemote()
    await flushPromises()
    expect(w.text()).toContain('工作区不存在')
    gitRemoteGet.mockResolvedValueOnce({ data: UNCONFIGURED })
    await w.find('.zc-wb-remote-err a').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="wb-remote-config-btn"]').exists()).toBe(true)
  })
})
