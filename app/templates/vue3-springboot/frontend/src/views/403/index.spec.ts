// 组件用例样板（run_check 的 frontend_test 档跑的就是这一层）：真挂载 + 真交互。
// 本栈首页是 router 布局（`App.vue` 只有 `router-view`），拿它当样板只会得到一个空断言；
// 403 页既有渲染文案又有一次跳转，是「挂载 + mock 依赖 + 断言行为」的最小完整形状。
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import Antd from 'ant-design-vue'
import Forbidden from './index.vue'

const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

describe('403 页', () => {
  it('说明文案要告诉用户去找谁开权限', () => {
    const w = mount(Forbidden, { global: { plugins: [Antd] } })
    expect(w.text()).toContain('403')
    expect(w.text()).toContain('角色管理')
  })

  it('点「返回首页」走 /dashboard', async () => {
    const w = mount(Forbidden, { global: { plugins: [Antd] } })
    await w.get('button').trigger('click')
    expect(push).toHaveBeenCalledWith('/dashboard')
  })
})
