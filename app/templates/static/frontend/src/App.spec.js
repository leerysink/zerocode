// 组件用例样板（run_check 的 frontend_test 档跑的就是这一层）：本栈没有后端，
// 数据落 localStorage——断言「加了就出现 / 换个实例还在 / 删了也没了」这些真行为。
import { beforeEach, describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import Antd from 'ant-design-vue'
import App from './App.vue'

const KEY = '{{SLUG}}.notes'
const mountApp = () => mount(App, { global: { plugins: [Antd] } })

beforeEach(() => localStorage.clear())

describe('首页（纯前端）', () => {
  it('添加一条：列表出现、写进 localStorage', async () => {
    const w = mountApp()
    await w.find('input').setValue('买牛奶')
    await w.find('button').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('买牛奶')
    expect(JSON.parse(localStorage.getItem(KEY))).toHaveLength(1)
  })

  it('重新挂载时从 localStorage 读回', async () => {
    localStorage.setItem(KEY, JSON.stringify([{ title: '旧数据', at: '2026-01-01' }]))
    const w = mountApp()
    await flushPromises()
    expect(w.text()).toContain('旧数据')
  })

  it('空输入不落库', async () => {
    const w = mountApp()
    await w.find('input').setValue('   ')
    await w.find('button').trigger('click')
    expect(localStorage.getItem(KEY)).toBeNull()
  })
})
