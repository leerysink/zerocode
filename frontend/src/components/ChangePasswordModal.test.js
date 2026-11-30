// @vitest-environment happy-dom
// 自助改密弹窗：三字段校验、只提交原口令/新口令、成功后关闭。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { h } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('../api', () => ({ authChangePassword: vi.fn() }))
vi.mock('ant-design-vue', () => ({ message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }))

import { authChangePassword } from '../api'
import { message } from 'ant-design-vue'
import ChangePasswordModal from './ChangePasswordModal.vue'

const PasswordInputStub = {
  name: 'a-input-password',
  props: ['value'],
  render() {
    return h('input', {
      value: this.value,
      onInput: (e) => this.$emit('update:value', e.target.value),
      ...this.$attrs,
    })
  },
}
const STUBS = {
  'a-modal': {
    name: 'a-modal',
    props: ['open', 'confirmLoading'],
    render() {
      if (!this.open) return null
      return h('div', { class: 'stub-modal' }, [
        ...(this.$slots.default ? this.$slots.default() : []),
        h('button', { class: 'stub-modal-ok', onClick: () => this.$emit('ok') }, 'ok'),
        h('button', { class: 'stub-modal-cancel', onClick: () => this.$emit('cancel') }, 'cancel'),
      ])
    },
  },
  'a-input-password': PasswordInputStub,
}

function mountModal() {
  return mount(ChangePasswordModal, {
    props: { open: true },
    global: { stubs: STUBS },
  })
}

async function fill(wrapper, { oldPw = 'owner-pw', newPw = 'new-pw', confirm = 'new-pw' } = {}) {
  await wrapper.find('[data-test="old-password"]').setValue(oldPw)
  await wrapper.find('[data-test="new-password"]').setValue(newPw)
  await wrapper.find('[data-test="confirm-password"]').setValue(confirm)
}

describe('ChangePasswordModal 自助改密', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('原口令与新口令齐全时提交，成功后关闭弹窗并提示其他设备下线', async () => {
    authChangePassword.mockResolvedValue({ data: { ok: true } })
    const wrapper = mountModal()
    await fill(wrapper)
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()

    expect(authChangePassword).toHaveBeenCalledWith({
      old_password: 'owner-pw',
      new_password: 'new-pw',
    })
    expect(message.success).toHaveBeenCalledWith('密码已修改，其他设备需重新登录')
    expect(wrapper.emitted('update:open')?.[0]).toEqual([false])
  })

  it('两次新口令不一致时不发请求', async () => {
    const wrapper = mountModal()
    await fill(wrapper, { newPw: 'new-pw', confirm: 'another' })
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()

    expect(authChangePassword).not.toHaveBeenCalled()
    expect(message.warning).toHaveBeenCalledWith('两次输入的新口令不一致')
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })

  it('有字段未填时不发请求', async () => {
    const wrapper = mountModal()
    await fill(wrapper, { confirm: '' })
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()

    expect(authChangePassword).not.toHaveBeenCalled()
    expect(message.warning).toHaveBeenCalledWith('请填写完整')
  })

  it('服务端拒绝时展示原因并保持弹窗打开', async () => {
    authChangePassword.mockRejectedValue({ response: { data: { detail: '原口令不正确' } } })
    const wrapper = mountModal()
    await fill(wrapper)
    await wrapper.find('.stub-modal-ok').trigger('click')
    await flushPromises()

    expect(message.error).toHaveBeenCalledWith('原口令不正确')
    expect(wrapper.emitted('update:open')).toBeUndefined()
  })
})
