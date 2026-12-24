// 单元用例样板（run_check 的 frontend_test 档跑的就是这一层）：不挂组件也能把纯逻辑钉死。
// 菜单路径拼接是侧边栏与路由守卫共用的口径——两处拼得不一样就是「点得进去但被判越权」。
import { describe, expect, it } from 'vitest'
import type { MenuItem } from '@/store/user'
import { buildMenuFullPath, collectMenuPaths } from './menuPath'

const item = (id: number, parentId: number, path: string): MenuItem => ({
  id, parentId, path, menuName: `m${id}`, menuType: 'C', component: '', permission: '',
  icon: '', sort: 0, visible: 1,
})

describe('buildMenuFullPath', () => {
  it('子菜单拼上父级路径', () => {
    const menus = [item(1, 0, '/system'), item(2, 1, 'user')]
    expect(buildMenuFullPath(menus).get(2)).toBe('/system/user')
    expect(collectMenuPaths(menus)).toEqual(['/system', '/system/user'])
  })

  it('绝对路径原样保留，不重复拼父级', () => {
    const menus = [item(1, 0, '/system'), item(3, 1, '/dashboard')]
    expect(buildMenuFullPath(menus).get(3)).toBe('/dashboard')
  })

  it('脏数据里 parentId 成环时不死循环', () => {
    const menus = [item(1, 2, 'a'), item(2, 1, 'b')]
    expect(() => buildMenuFullPath(menus)).not.toThrow()
  })
})
