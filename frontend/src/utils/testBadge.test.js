// frontend/src/utils/testBadge.test.js
// 测试徽章（规格 2026-12-24 §2.6，ADR-0098）的四态判定：通过 / 失败 / 未跑 / 已过期。
// 判据必须是「最近一次」而不是「最好一次」——一轮红之后补跑绿了要能翻绿，反之也不能留旧绿。
import { describe, expect, it } from 'vitest'
import { testBadge, armStates } from './testBadge'

const arm = (over = {}) => ({
  passed: null, exit_code: null, tested_at: null, stale: false, ...over,
})

describe('testBadge', () => {
  it('导入应用与缺字段都不亮徽章', () => {
    expect(testBadge({ stack: 'imported', test_status: null })).toBe(null)
    expect(testBadge({ stack: 'vue3-fastapi' })).toBe(null)
  })

  it('两栈都没跑过时给「未跑」而不是失败', () => {
    const b = testBadge({
      stack: 'vue3-fastapi',
      test_status: { backend: arm(), frontend: arm() },
    })
    expect(b.parts.map((p) => p.state)).toEqual(['never', 'never'])
    expect(b.tone).toBe('neutral')
    expect(b.color).toBeUndefined()      // 没跑过不是坏事，不给红/绿任何暗示
    expect(b.text).toContain('测试')
    expect(b.title).toContain('后端：未跑')
    expect(b.title).toContain('前端：未跑')
  })

  it('通过/失败分别成态，颜色取最差一侧', () => {
    const b = testBadge({
      stack: 'vue3-fastapi',
      test_status: { backend: arm({ passed: true, exit_code: 0 }), frontend: arm({ passed: false, exit_code: 1 }) },
    })
    expect(b.parts.map((p) => p.state)).toEqual(['passed', 'failed'])
    expect(b.tone).toBe('error')
    expect(b.color).toBe('red')          // 一臂绿一臂红必须显红，不能被绿盖掉
    expect(b.text).toContain('后端✓')
    expect(b.text).toContain('前端✗')
  })

  it('已过期盖过上一次结果，但 hover 保留上次是什么', () => {
    const b = testBadge({
      stack: 'vue3-fastapi',
      test_status: { backend: arm({ passed: true, stale: true, tested_at: '2026-12-24T02:00:00+00:00' }), frontend: arm() },
    })
    expect(b.parts[0].state).toBe('stale')
    expect(b.tone).toBe('warning')
    expect(b.color).toBe('orange')
    expect(b.title).toContain('后端：已过期（上次通过')
  })

  it('无后端栈只列前端一臂', () => {
    const b = testBadge({
      stack: 'static',
      test_status: { backend: arm({ passed: true }), frontend: arm({ passed: true }) },
    })
    expect(b.parts.map((p) => p.key)).toEqual(['frontend'])
    expect(b.text).not.toContain('后端')
  })

  it('hover 时间按本地时区格式化，缺时间就不编', () => {
    const b = testBadge({
      stack: 'vue3-fastapi',
      test_status: { backend: arm({ passed: true, tested_at: '2026-12-24T02:00:00+00:00' }), frontend: arm() },
    })
    expect(b.parts[0].time).toMatch(/^\d{2}-\d{2} \d{2}:\d{2}$/)
    const noTime = testBadge({ stack: 'vue3-node', test_status: { backend: arm({ passed: true }), frontend: arm() } })
    expect(noTime.parts[0].time).toBe('')
  })

  it('armStates 给不出栈的行也不炸', () => {
    expect(armStates(null)).toEqual([])
    expect(armStates({ stack: 'vue3-fastapi' })).toEqual([])
  })
})
