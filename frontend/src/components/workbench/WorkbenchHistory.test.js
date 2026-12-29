// @vitest-environment happy-dom
// 历史抽屉（票 006）：远端拉取成功后重读历史，并向上 emit rolled-back 让工作台刷新非脏页签。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import Antd from 'ant-design-vue'

vi.mock('../../api', () => ({
  gitLog: vi.fn(),
  gitDiff: vi.fn(),
  gitRevert: vi.fn(),
  gitRemoteGet: vi.fn(),
  gitRemoteSave: vi.fn(),
  gitRemoteDelete: vi.fn(),
  gitRemoteStatus: vi.fn(),
  gitPush: vi.fn(),
  gitPull: vi.fn(),
}))

import { gitLog, gitRemoteGet } from '../../api'
import WorkbenchHistory from './WorkbenchHistory.vue'
import WorkbenchRemote from './WorkbenchRemote.vue'

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
  gitLog.mockResolvedValue({ data: { commits: [], pending: false, blocked: [] } })
  gitRemoteGet.mockResolvedValue({ data: { configured: false } })
})

describe('WorkbenchHistory × 远端拉取', () => {
  it('抽屉顶部挂载远端区；拉取成功 → 重读历史并 emit rolled-back', async () => {
    const w = mount(WorkbenchHistory, {
      props: { workspaceId: 9 },
      global: { plugins: [Antd] },
      attachTo: document.body,
    })
    await w.find('.zc-wb-history-btn').trigger('click')
    await flushPromises()
    expect(gitLog).toHaveBeenCalledTimes(1)
    const remote = w.findComponent(WorkbenchRemote)
    expect(remote.exists()).toBe(true)
    remote.vm.$emit('pulled')
    await flushPromises()
    expect(gitLog).toHaveBeenCalledTimes(2)
    expect(w.emitted('rolled-back')).toBeTruthy()
  })
})
