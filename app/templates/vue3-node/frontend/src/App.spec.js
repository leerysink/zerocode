// 组件用例样板（run_check 的 frontend_test 档跑的就是这一层）：挂首页、mock 接口、断言业务行为。
// 接口一律 mock——组件用例不连后端（真库上的行为由 backend_test 档兜）。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import Antd from 'ant-design-vue'
import axios from 'axios'
import App from './App.vue'

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }))

const mountApp = () => mount(App, { global: { plugins: [Antd] } })

beforeEach(() => {
  vi.clearAllMocks()
  axios.get.mockImplementation((url) => {
    if (url === '/api/health') return Promise.resolve({ data: { db: true } })
    if (url === '/api/notes') return Promise.resolve({ data: [{ title: '示例笔记' }] })
    return Promise.reject(new Error(`unexpected GET ${url}`))
  })
  axios.post.mockResolvedValue({ data: { id: 1 } })
})

describe('首页', () => {
  it('启动后拉健康与笔记列表并渲染', async () => {
    const w = mountApp()
    await flushPromises()
    expect(axios.get).toHaveBeenCalledWith('/api/health')
    expect(axios.get).toHaveBeenCalledWith('/api/notes')
    expect(w.text()).toContain('后端正常，数据库已连接')
    expect(w.text()).toContain('示例笔记')
  })

  it('添加：空输入不发请求，非空发 POST 并清空输入框', async () => {
    const w = mountApp()
    await flushPromises()
    const input = w.find('input')
    await input.setValue('   ')
    await w.find('button').trigger('click')
    expect(axios.post).not.toHaveBeenCalled()

    await input.setValue('记一条')
    await w.find('button').trigger('click')
    await flushPromises()
    expect(axios.post).toHaveBeenCalledWith('/api/notes', { title: '记一条' })
    expect(input.element.value).toBe('')
  })
})
