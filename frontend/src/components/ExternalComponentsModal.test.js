// @vitest-environment happy-dom
// 应用页「外部组件」区（票 005）：读面恢复、口令只写不读、保存载荷、服务端问题清单、预检。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  api: {
    getAppComponents: vi.fn(),
    putAppComponents: vi.fn(),
    probeImportComponents: vi.fn(),
  },
  antd: { message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } },
}))
vi.mock('../api', () => mocks.api)
vi.mock('ant-design-vue', () => mocks.antd)

import ExternalComponentsModal from './ExternalComponentsModal.vue'

const ModalStub = {
  name: 'a-modal',
  props: ['open', 'title', 'width', 'centered', 'footer'],
  render() {
    if (!this.open) return null
    return h('div', { class: 'stub-modal' }, this.$slots.default?.())
  },
}

const APP = { id: 7, name: '测试应用' }

const LOADED = {
  comps: {
    mq: {
      dev: { engine: 'rabbitmq', host: '10.0.0.5', port: 5672, user: 'app',
        vhost: '/dev', container_host: 'mq-dev.internal' },
      prod: { engine: 'rabbitmq', host: '10.0.1.5', port: 5672, user: 'app',
        vhost: '/prod', container_host: 'mq-prod.internal' },
    },
  },
  credentials: { mq: { dev: true, prod: false } },
  warnings: [],
}

const LOADED_CUSTOM = {
  comps: {
    cache: {
      dev: { engine: 'ollama', host: '10.0.0.11', port: 11434, user: 'app',
        container_host: 'host.docker.internal' },
      prod: { engine: 'ollama', host: '10.0.1.11', port: 11434, user: 'app',
        container_host: 'host.docker.internal' },
    },
  },
  credentials: { cache: { dev: true, prod: false } },
  warnings: [],
}

function mountModal() {
  return mount(ExternalComponentsModal, {
    props: { app: APP, open: true },
    global: { stubs: { 'a-modal': ModalStub } },
  })
}

beforeEach(() => {
  mocks.api.getAppComponents.mockReset()
  mocks.api.putAppComponents.mockReset()
  mocks.api.probeImportComponents.mockReset()
  mocks.api.getAppComponents.mockResolvedValue({ data: LOADED })
})

describe('ExternalComponentsModal', () => {
  it('读面恢复组件，口令输入框永远为空，只显示已登记/未登记', async () => {
    const w = mountModal()
    await flushPromises()
    expect(mocks.api.getAppComponents).toHaveBeenCalledWith(7)
    expect(w.find('[data-test="host-dev"]').element.value).toBe('10.0.0.5')
    expect(w.find('[data-test="iso-dev"]').element.value).toBe('/dev')
    expect(w.find('[data-test="pw-dev"]').element.value).toBe('')
    expect(w.find('[data-test="cred-dev"]').text()).toContain('口令已登记')
    expect(w.find('[data-test="cred-prod"]').text()).toContain('口令未登记')
  })

  it('自定义引擎：登记 ollama 走完整保存链，载荷带标识与端口', async () => {
    mocks.api.getAppComponents.mockResolvedValue({
      data: { comps: {}, credentials: {}, warnings: [] },
    })
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="comp-add"]').trigger('click')
    await w.find('[data-test="comp-name"]').setValue('cache')
    await w.find('[data-test="comp-engine"]').setValue('custom')
    await w.find('[data-test="comp-engine-id"]').setValue('ollama')
    await w.find('[data-test="host-dev"]').setValue('10.0.0.11')
    await w.find('[data-test="port-dev"]').setValue('11434')
    await w.find('[data-test="host-prod"]').setValue('10.0.1.11')
    await w.find('[data-test="port-prod"]').setValue('11434')
    mocks.api.putAppComponents.mockResolvedValue({ data: LOADED_CUSTOM })
    await w.find('[data-test="comp-save"]').trigger('click')
    await flushPromises()
    expect(mocks.api.putAppComponents).toHaveBeenCalledTimes(1)
    const payload = mocks.api.putAppComponents.mock.calls[0][1]
    expect(payload.comps.cache.dev.engine).toBe('ollama')
    expect(payload.comps.cache.dev.port).toBe(11434)
    expect(payload.comp_passwords).toEqual({})
  })

  it('已保存的自定义引擎回显：下拉显示自定义、标识回填、无隔离字段框', async () => {
    mocks.api.getAppComponents.mockResolvedValue({ data: LOADED_CUSTOM })
    const w = mountModal()
    await flushPromises()
    expect(w.find('[data-test="comp-engine"]').element.value).toBe('custom')
    expect(w.find('[data-test="comp-engine-id"]').element.value).toBe('ollama')
    expect(w.find('[data-test="iso-dev"]').exists()).toBe(false)
    expect(w.find('[data-test="port-dev"]').element.value).toBe('11434')
  })

  it('自定义引擎：默认端口预填两侧，预填后仍可单侧改', async () => {
    mocks.api.getAppComponents.mockResolvedValue({
      data: { comps: {}, credentials: {}, warnings: [] },
    })
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="comp-add"]').trigger('click')
    await w.find('[data-test="comp-engine"]').setValue('custom')
    await w.find('[data-test="comp-default-port"]').setValue('11434')
    expect(w.find('[data-test="port-dev"]').element.value).toBe('11434')
    expect(w.find('[data-test="port-prod"]').element.value).toBe('11434')
    await w.find('[data-test="port-dev"]').setValue('11435')
    expect(w.find('[data-test="port-dev"]').element.value).toBe('11435')
    expect(w.find('[data-test="port-prod"]').element.value).toBe('11434')
  })

  it('本地不合法（缺名/缺地址）时保存不发请求，并列出问题', async () => {
    mocks.api.getAppComponents.mockResolvedValue({
      data: { comps: {}, credentials: {}, warnings: [] },
    })
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="comp-add"]').trigger('click')
    await w.find('[data-test="comp-save"]').trigger('click')
    expect(mocks.api.putAppComponents).not.toHaveBeenCalled()
    expect(w.find('[data-test="comp-problems"]').text()).toContain('每个外部组件都要有名字')
  })

  it('保存载荷：comps 不含口令，口令走 comp_passwords（留空=不改）', async () => {
    mocks.api.putAppComponents.mockResolvedValue({ data: LOADED })
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="pw-dev"]').setValue('new-secret')
    await w.find('[data-test="comp-save"]').trigger('click')
    await flushPromises()
    expect(mocks.api.putAppComponents).toHaveBeenCalledTimes(1)
    const [id, body] = mocks.api.putAppComponents.mock.calls[0]
    expect(id).toBe(7)
    expect(body.comps.mq.dev.host).toBe('10.0.0.5')
    expect(body.comps.mq.prod.vhost).toBe('/prod')
    expect(JSON.stringify(body.comps)).not.toContain('new-secret')
    expect(body.comp_passwords).toEqual({ mq: { dev: 'new-secret' } })
  })

  it('服务端 400 的问题清单展示出来（如同实例同 vhost）', async () => {
    mocks.api.putAppComponents.mockRejectedValue({
      response: { data: { detail: '外部组件还有未解决的问题：组件 mq 的 dev 与 prod 指向了同一实例的同一个 vhost' } },
    })
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="comp-save"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="comp-problems"]').text()).toContain('vhost')
  })

  it('预检调用预检端点并把分侧结果画出来', async () => {
    mocks.api.probeImportComponents.mockResolvedValue({
      data: {
        mq: {
          ok: false, message: '组件 mq 的 prod 侧预检没通过（应用容器到不了组件登记的那个地址，应用容器这一侧）',
          fix: '核对「容器视角地址」那一栏',
          host: { dev: { ok: true, layer: 'tcp' }, prod: { ok: true, layer: 'tcp' } },
          container: { dev: { ok: true, layer: 'tcp' },
            prod: { ok: false, layer: 'tcp', reason: 'container_address', detail: 'refused' } },
        },
      },
    })
    const w = mountModal()
    await flushPromises()
    await w.find('[data-test="comp-probe"]').trigger('click')
    await flushPromises()
    expect(mocks.api.probeImportComponents).toHaveBeenCalledTimes(1)
    const report = w.find('.zc-comp-report').text()
    expect(report).toContain('prod')
    expect(report).toContain('应用容器')
  })
})
