// @vitest-environment happy-dom
// 账号治理台：管理员门禁、账号名册读数、封禁（带理由）与解封、本人不可封。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import Antd from 'ant-design-vue'
import { createPinia, setActivePinia } from 'pinia'
import AdminView from './AdminView.vue'
import { useAuthStore } from '../stores/auth'
import * as api from '../api'

global.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }

vi.mock('../api')

// 页头薄件里的 BackButton 顶层调 useRouter()：本测试不建真 router，给桩避免注入告警
const mocks = vi.hoisted(() => ({ router: { push: vi.fn() } }))
vi.mock('vue-router', () => ({ useRouter: () => mocks.router }))

const accounts = [
  { id: 1, nickname: '创始人', is_founder: true, created_at: '2026-11-23T02:00:00',
    banned_at: null, banned_reason: null, apps_used: 3, apps_limit: null, stacks_running: 1, stacks_limit: null },
  { id: 2, nickname: '小明', is_founder: false, created_at: '2026-11-23T03:00:00',
    banned_at: null, banned_reason: null, apps_used: 2, apps_limit: 10, stacks_running: 0, stacks_limit: 4 },
  { id: 3, nickname: '滥用者', is_founder: false, created_at: '2026-11-23T04:00:00',
    banned_at: '2026-11-23T05:00:00', banned_reason: '占满端口池',
    apps_used: 12, apps_limit: 10, stacks_running: 5, stacks_limit: 4 },
]

function mountView (user = { id: 1, is_founder: true }) {
  const pinia = createPinia()
  setActivePinia(pinia)
  useAuthStore().user = user
  return mount(AdminView, { global: { plugins: [Antd, pinia] }, attachTo: document.body })
}

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
  api.adminAccounts.mockResolvedValue({ data: accounts })
  api.adminBan.mockResolvedValue({ data: accounts[1] })
  api.adminUnban.mockResolvedValue({ data: accounts[1] })
  api.adminConfig.mockResolvedValue({ data: {} })
  api.adminInvites.mockResolvedValue({ data: [
    { id: 1, code_masked: '····a1b2', status: 'unused', created_at: '2026-11-23T06:00:00',
      used_at: null, used_by_nickname: null },
    { id: 2, code_masked: '····c3d4', status: 'used', created_at: '2026-11-23T06:10:00',
      used_at: '2026-11-23T07:00:00', used_by_nickname: '小明' },
  ] })
  api.adminIssueInvite.mockResolvedValue({ data: { id: 3, code: 'plain-new-code' } })
  api.adminRevokeInvite.mockResolvedValue({ data: { id: 1, status: 'revoked' } })
  api.adminPutConfig.mockResolvedValue({ data: { ok: true } })
  api.adminImChannels.mockResolvedValue({ data: { channels: [
    { channel: 'feishu', label: '飞书', enabled: false, client_id: '', secret_set: false },
    { channel: 'dingtalk', label: '钉钉', enabled: false, client_id: '', secret_set: false },
    { channel: 'wecom', label: '企业微信', enabled: false, client_id: '', secret_set: false },
  ] } })
  api.adminPutImChannel.mockResolvedValue({ data: {
    channel: 'feishu', label: '飞书', enabled: true, client_id: 'cli_1', secret_set: true } })
})

describe('AdminView', () => {
  it('非管理员看不到治理台，也不发名册请求（视图层第一道门禁）', async () => {
    const w = mountView({ id: 9, is_founder: false })
    await flushPromises()
    expect(w.find('[data-test="admin-denied"]').exists()).toBe(true)
    expect(w.find('[data-test="admin-head"]').exists()).toBe(false)
    expect(api.adminAccounts).not.toHaveBeenCalled()
  })

  it('管理员进页面拉到名册，身份/状态按行渲染，被封原因可见', async () => {
    const w = mountView()
    await flushPromises()
    expect(api.adminAccounts).toHaveBeenCalledTimes(1)
    const text = w.text()
    expect(text).toContain('创始人')
    expect(text).toContain('小明')
    expect(text).toContain('占满端口池')
    expect(w.find('[data-test="page-stat-已封禁"]').text()).toContain('1')
    // 被封的那行出「解封」，正常的那行出「封禁」
    expect(w.find('[data-test="acct-ban-小明"]').exists()).toBe(true)
    expect(w.find('[data-test="acct-unban"]').exists()).toBe(true)
  })

  it('账号表与邀请码表各按 10 条分页，翻页互不影响且统计仍用全量', async () => {
    const manyAccounts = Array.from({ length: 13 }, (_, i) => ({
      ...accounts[i % accounts.length], id: i + 1, nickname: `账号${i + 1}`,
      banned_at: i === 12 ? '2026-11-23T05:00:00' : null,
    }))
    const manyInvites = Array.from({ length: 12 }, (_, i) => ({
      id: i + 1, code_masked: `····code${i + 1}`, status: 'unused',
      created_at: '2026-11-23T06:00:00', used_at: null, used_by_nickname: null,
    }))
    api.adminAccounts.mockResolvedValue({ data: manyAccounts })
    api.adminInvites.mockResolvedValue({ data: manyInvites })
    const w = mountView()
    await flushPromises()

    // 默认停在「账号」页签：名册表可见、邀请码表尚未挂载
    expect(w.find('[data-test="admin-accounts"]').findAll('tbody tr[data-row-key]')).toHaveLength(10)
    expect(w.find('[data-test="admin-accounts"]').text()).toContain('账号10')
    expect(w.find('[data-test="admin-accounts"]').text()).not.toContain('账号11')
    expect(w.find('[data-test="invite-table"]').exists()).toBe(false)
    expect(w.find('[data-test="page-stat-账号"]').text()).toContain('13')
    expect(w.find('[data-test="page-stat-已封禁"]').text()).toContain('1')

    await w.find('[data-test="account-pagination"] [title="2"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="admin-accounts"]').findAll('tbody tr[data-row-key]')).toHaveLength(3)
    expect(w.find('[data-test="admin-accounts"]').text()).toContain('账号13')
    expect(w.find('[data-test="account-pagination"] .ant-pagination-item-active').text()).toBe('2')

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '邀请码').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="invite-table"]').findAll('tbody tr[data-row-key]')).toHaveLength(10)
    expect(w.find('[data-test="invite-table"]').text()).toContain('····code10')
    expect(w.find('[data-test="invite-pagination"] .ant-pagination-item-active').text()).toBe('1')

    await w.find('[data-test="invite-pagination"] [title="2"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="invite-table"]').findAll('tbody tr[data-row-key]')).toHaveLength(2)
    expect(w.find('[data-test="invite-table"]').text()).toContain('····code12')
    expect(w.find('[data-test="invite-pagination"] .ant-pagination-item-active').text()).toBe('2')

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '账号').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="account-pagination"] .ant-pagination-item-active').text()).toBe('2')
  })

  it('本人那行只给禁用的「本人」，不给封禁按钮（自封 = 锁死平台）', async () => {
    const w = mountView()
    await flushPromises()
    expect(w.find('[data-test="acct-self"]').exists()).toBe(true)
    expect(w.find('[data-test="acct-ban-创始人"]').exists()).toBe(false)
  })

  it('封禁走确认框并带上理由，成功后重拉名册', async () => {
    const w = mountView()
    await flushPromises()
    api.adminAccounts.mockClear()

    await w.find('[data-test="acct-ban-小明"]').trigger('click')
    await flushPromises()
    // a-modal 传送到 body，VTU 的 w.find 够不着——沿用 StoreAdminView.test.js 的取法
    const modal = document.querySelector('.ant-modal-content')
    expect(modal.textContent).toContain('小明')
    expect(modal.textContent).toContain('所有设备立即下线')

    const reason = modal.querySelector('[data-test="ban-reason"]')
    reason.value = '连续占满端口池'
    reason.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()

    modal.querySelector('.ant-modal-footer .ant-btn-primary').click()
    await flushPromises()

    expect(api.adminBan).toHaveBeenCalledWith(2,
      { reason: '连续占满端口池', stop_stacks: false })
    expect(api.adminAccounts).toHaveBeenCalledTimes(1)
  })

  it('封禁默认不停栈；勾上才带 stop_stacks=true，并当场说明会中断什么', async () => {
    const w = mountView()
    await flushPromises()
    await w.find('[data-test="acct-ban-小明"]').trigger('click')
    await flushPromises()
    const modal = document.querySelector('.ant-modal-content')
    const box = modal.querySelector('[data-test="ban-stop-stacks"]')
    expect(box.checked).toBe(false)
    expect(modal.textContent).not.toContain('中断')   // 没勾就不该吓唬人

    box.click()
    await flushPromises()
    expect(document.querySelector('.ant-modal-content').textContent).toContain('中断')

    document.querySelector('.ant-modal-footer .ant-btn-primary').click()
    await flushPromises()
    expect(api.adminBan).toHaveBeenCalledWith(2, { reason: '', stop_stacks: true })
  })

  it('解封直调端点，不需要理由', async () => {
    const w = mountView()
    await flushPromises()
    await w.find('[data-test="acct-unban"]').trigger('click')
    await flushPromises()
    expect(api.adminUnban).toHaveBeenCalledWith(3)
  })

  it('平台默认：未改动时保存按钮禁用；只提交改动过的那一个键', async () => {
    api.adminConfig.mockResolvedValue({ data: {
      'quota.max_apps': 10, 'quota.max_running_stacks': 4,
      'llm.base_url': 'https://p.example/v1', 'llm.model': 'p-model', 'llm.api_key': 'sk-***' } })
    api.adminPutConfig.mockResolvedValue({ data: { ok: true } })
    const w = mountView()
    await flushPromises()
    await w.findAll('.ant-tabs-tab').find((t) => t.text().includes('平台默认')).trigger('click')
    await flushPromises()

    expect(w.find('[data-test="def-save"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="def-state"]').text()).toBe('已是最新')
    expect(w.find('[data-test="admin-defaults"]').text()).toContain('全平台共用')

    const model = w.find('[data-test="def-model"]')
    expect(model.element.value).toBe('p-model')
    await model.setValue('new-model')
    expect(w.find('[data-test="def-save"]').attributes('disabled')).toBeUndefined()
    expect(w.find('[data-test="def-state"]').text()).toBe('有未保存的改动')

    await w.find('[data-test="def-save"]').trigger('click')
    await flushPromises()
    // 只发 diff：全量提交会把没动的字段按当前读数写回去，等于顺手覆盖了别人的改动
    expect(api.adminPutConfig).toHaveBeenCalledWith({ 'llm.model': 'new-model' })
  })

  it('名册拉不到时不渲染成「谁都没被封」的假象', async () => {
    api.adminAccounts.mockRejectedValue(new Error('boom'))
    const w = mountView()
    await flushPromises()
    expect(w.find('[data-test="admin-head"]').exists()).toBe(true)
    // 收窄到名册表：邀请码区里合法地会出现「小明」（那是用者列），整页文本判不出名册是否空
    expect(w.find('[data-test="admin-accounts"]').text()).not.toContain('小明')
    expect(w.find('[data-test="page-stat-账号"]').text()).toContain('0')
  })

  it('用量与上限同排显示；管理员那行写「不限（管理员）」而不是一个假数字', async () => {
    api.adminAccounts.mockResolvedValue({ data: [
      { id: 1, nickname: '创始人', is_founder: true, created_at: '2026-11-23T02:00:00',
        banned_at: null, banned_reason: null,
        apps_used: 42, apps_limit: null, stacks_running: 9, stacks_limit: null },
      { id: 2, nickname: '小明', is_founder: false, created_at: '2026-11-23T03:00:00',
        banned_at: null, banned_reason: null,
        apps_used: 11, apps_limit: 10, stacks_running: 2, stacks_limit: 4 },
    ] })
    const w = mountView()
    await flushPromises()
    const cells = w.findAll('[data-test="acct-apps"]').map((c) => c.text())
    expect(cells).toContain('42 / 不限（管理员）')
    expect(cells).toContain('11 / 10')
    // 超额只标红，不禁任何操作：小明的封禁按钮仍在
    expect(w.find('[data-test="acct-ban-小明"]').exists()).toBe(true)
    expect(w.findAll('.zc-over').length).toBeGreaterThan(0)
  })

  it('额度弹层：留空提交 null（不限），填 0 提交 0（一个都不许）', async () => {
    const w = mountView()
    await flushPromises()
    await w.find('[data-test="acct-quota-小明"]').trigger('click')
    await flushPromises()
    const modal = document.querySelector('.ant-modal-content')
    expect(modal.textContent).toContain('不会')
    expect(modal.textContent).toContain('管理员自己不受')

    const stacks = modal.querySelector('[data-test="quota-max-stacks"]')
    stacks.value = '0'
    stacks.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()
    modal.querySelector('.ant-modal-footer .ant-btn-primary').click()
    await flushPromises()

    expect(api.adminPutQuota).toHaveBeenCalledWith(2,
      { max_apps: 10, max_running_stacks: 0 })
  })
})

describe('AdminView 邀请码（ADR-0069）', () => {
  it('邀请码：列表只出掩码，明文只在签发弹层里露面一次', async () => {
    const w = mountView()
    await flushPromises()
    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '邀请码').trigger('click')
    await flushPromises()
    const panel = w.find('[data-test="admin-invites"]')
    expect(panel.text()).toContain('····a1b2')
    expect(panel.text()).toContain('未使用')
    expect(panel.text()).toContain('小明')
    expect(panel.text()).not.toContain('plain-new-code')

    await w.find('[data-test="invite-issue"]').trigger('click')
    await flushPromises()
    expect(api.adminIssueInvite).toHaveBeenCalledTimes(1)
    // a-modal 传送到 body：取 .ant-modal-content（对齐 StoreAdminView.test.js 的口径）
    const reveal = [...document.querySelectorAll('.ant-modal-content')]
      .find((m) => m.textContent.includes('只在这里出现一次'))
    expect(reveal).toBeTruthy()
    expect(reveal.querySelector('[data-test="invite-plain"]').value).toBe('plain-new-code')
  })

  it('签发新邀请码后回到第一页，刚签发的码立即可见', async () => {
    const older = Array.from({ length: 11 }, (_, i) => ({
      id: i + 1, code_masked: `····old${i + 1}`, status: 'unused',
      created_at: '2026-11-23T06:00:00', used_at: null, used_by_nickname: null,
    }))
    const newest = { id: 12, code_masked: '····new1', status: 'unused',
      created_at: '2026-11-24T06:00:00', used_at: null, used_by_nickname: null }
    api.adminInvites.mockResolvedValueOnce({ data: older }).mockResolvedValueOnce({ data: [newest, ...older] })
    const w = mountView()
    await flushPromises()
    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '邀请码').trigger('click')
    await flushPromises()
    await w.find('[data-test="invite-pagination"] [title="2"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="invite-table"]').text()).toContain('····old11')

    await w.find('[data-test="invite-issue"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="invite-pagination"] .ant-pagination-item-active').text()).toBe('1')
    expect(w.find('[data-test="invite-table"]').text()).toContain('····new1')
  })

  it('邀请码：只有未使用的行给作废按钮，作废后重拉列表', async () => {
    const w = mountView()
    await flushPromises()
    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '邀请码').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="invite-revoke-1"]').exists()).toBe(true)
    expect(w.find('[data-test="invite-revoke-2"]').exists()).toBe(false)

    api.adminInvites.mockClear()
    await w.find('[data-test="invite-revoke-1"]').trigger('click')
    await flushPromises()
    expect(api.adminRevokeInvite).toHaveBeenCalledWith(1)
    expect(api.adminInvites).toHaveBeenCalledTimes(1)
  })

  it('非管理员不发邀请码请求（治理面三重读口一起被视图挡住）', async () => {
    const w = mountView({ id: 9, is_founder: false })
    await flushPromises()
    expect(api.adminInvites).not.toHaveBeenCalled()
    expect(api.adminConfig).not.toHaveBeenCalled()
    expect(api.adminImChannels).not.toHaveBeenCalled()
  })

  it('IM 渠道：三行渲染、secret 只写不读，保存只发改动（secret 留空不发）', async () => {
    const w = mountView()
    await flushPromises()
    await w.findAll('.ant-tabs-tab').find((t) => t.text().includes('IM 渠道')).trigger('click')
    await flushPromises()
    expect(w.find('[data-test="admin-im-channels"]').exists()).toBe(true)
    expect(w.find('[data-test="im-row-feishu"]').exists()).toBe(true)
    expect(w.find('[data-test="im-row-dingtalk"]').exists()).toBe(true)
    expect(w.find('[data-test="im-row-wecom"]').exists()).toBe(true)
    // secret 输入框初始为空（不回显已有凭据），只有状态文字说明
    expect(w.find('[data-test="im-secret-feishu"]').element.value).toBe('')
    expect(w.find('[data-test="im-secret-state-feishu"]').text()).toBe('凭据未设置')
    // 未改动时保存置灰：三行都不可点
    expect(w.find('[data-test="im-save-feishu"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="im-save-dingtalk"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="im-save-wecom"]').attributes('disabled')).toBeDefined()

    await w.find('[data-test="im-client-feishu"]').setValue('cli_1')
    expect(w.find('[data-test="im-save-feishu"]').attributes('disabled')).toBeUndefined()
    expect(w.find('[data-test="im-save-dingtalk"]').attributes('disabled')).toBeDefined()
    await w.find('[data-test="im-enabled-feishu"]').trigger('click')
    await w.find('[data-test="im-save-feishu"]').trigger('click')
    await flushPromises()
    expect(api.adminPutImChannel).toHaveBeenCalledWith('feishu', { enabled: true, client_id: 'cli_1' })
    expect(w.find('[data-test="im-secret-state-feishu"]').text()).toBe('凭据已设置')
    // 保存成功后快照刷新：回到未改动态
    expect(w.find('[data-test="im-save-feishu"]').attributes('disabled')).toBeDefined()
  })

  it('IM 渠道：只填 secret 也算改动，清空后回到未改动态', async () => {
    const w = mountView()
    await flushPromises()
    await w.findAll('.ant-tabs-tab').find((t) => t.text().includes('IM 渠道')).trigger('click')
    await flushPromises()
    const save = () => w.find('[data-test="im-save-feishu"]')
    expect(save().attributes('disabled')).toBeDefined()
    await w.find('[data-test="im-secret-feishu"]').setValue('sec_1')
    expect(save().attributes('disabled')).toBeUndefined()
    await w.find('[data-test="im-secret-feishu"]').setValue('')
    expect(save().attributes('disabled')).toBeDefined()
  })

  it('页头刷新按当前页签重拉数据，不跨页签误刷', async () => {
    const w = mountView()
    await flushPromises()
    const calls = () => ({
      accounts: api.adminAccounts.mock.calls.length,
      invites: api.adminInvites.mock.calls.length,
      im: api.adminImChannels.mock.calls.length,
      config: api.adminConfig.mock.calls.length,
    })
    expect(calls()).toEqual({ accounts: 1, invites: 1, im: 1, config: 1 })

    await w.find('[data-test="admin-refresh"]').trigger('click')
    await flushPromises()
    expect(calls()).toEqual({ accounts: 2, invites: 1, im: 1, config: 1 })

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === 'IM 渠道').trigger('click')
    await flushPromises()
    await w.find('[data-test="admin-refresh"]').trigger('click')
    await flushPromises()
    expect(calls()).toEqual({ accounts: 2, invites: 1, im: 2, config: 1 })

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '邀请码').trigger('click')
    await flushPromises()
    await w.find('[data-test="admin-refresh"]').trigger('click')
    await flushPromises()
    expect(calls()).toEqual({ accounts: 2, invites: 2, im: 2, config: 1 })

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '平台默认').trigger('click')
    await flushPromises()
    await w.find('[data-test="admin-refresh"]').trigger('click')
    await flushPromises()
    expect(calls()).toEqual({ accounts: 2, invites: 2, im: 2, config: 2 })
  })

  it('账号 / 邀请码 / IM 渠道 / 平台默认是四个平级 tabs，默认停在账号且名册不随之常驻', async () => {
    const w = mountView()
    await flushPromises()
    expect(w.findAll('.ant-tabs-tab').map((t) => t.text())).toEqual(['账号', '邀请码', 'IM 渠道', '平台默认'])
    expect(w.find('.ant-tabs-tab-active').text()).toBe('账号')
    expect(w.find('[data-test="admin-accounts"]').exists()).toBe(true)
    expect(w.find('[data-test="admin-invites"]').exists()).toBe(false)
    expect(w.find('[data-test="admin-im-channels"]').exists()).toBe(false)
    expect(w.find('[data-test="admin-defaults"]').exists()).toBe(false)

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '邀请码').trigger('click')
    await flushPromises()
    expect(w.find('.ant-tabs-tab-active').text()).toBe('邀请码')
    expect(w.find('[data-test="admin-invites"]').exists()).toBe(true)
    // 名册只在「账号」页签里渲染：留在 DOM 的已访问 pane 是隐藏态，不抢内容区
    expect(w.find('[data-test="admin-accounts"]').isVisible()).toBe(false)

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === 'IM 渠道').trigger('click')
    await flushPromises()
    expect(w.find('.ant-tabs-tab-active').text()).toBe('IM 渠道')
    expect(w.find('[data-test="admin-im-channels"]').isVisible()).toBe(true)
    expect(w.find('[data-test="admin-accounts"]').isVisible()).toBe(false)

    await w.findAll('.ant-tabs-tab').find((t) => t.text() === '平台默认').trigger('click')
    await flushPromises()
    expect(w.find('.ant-tabs-tab-active').text()).toBe('平台默认')
    expect(w.find('[data-test="admin-defaults"]').exists()).toBe(true)
    expect(w.find('[data-test="admin-accounts"]').isVisible()).toBe(false)
  })
})
