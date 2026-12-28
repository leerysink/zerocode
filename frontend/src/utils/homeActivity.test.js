import { describe, it, expect } from 'vitest'
import { buildYearHeatmap, recentSessionsWithApp, appStatus } from './homeActivity'

// 2026：1 月 1 日是周四 → 网格从 2025-12-29（周一）起；12 月 31 日是周四 → 到 2027-01-03 止，共 53 列
describe('buildYearHeatmap', () => {
  it('按周一起列的 7 行网格铺满自然年，非本年格只占位不计数', () => {
    const h = buildYearHeatmap([
      '2026-01-01T10:00:00',
      '2026-01-01T23:30:00',
      '2026-01-02T09:00:00',
      '2026-01-03T09:00:00',
      '2026-12-31T12:00:00',
      '2025-12-31T12:00:00', // 去年：只落在占位格里，不进总数
    ], 2026)

    expect(h.weeks).toBe(53)
    expect(h.cells).toHaveLength(53 * 7)
    expect(h.cells[0]).toMatchObject({ date: '2025-12-29', inYear: false, count: 0, level: 0 })
    // 1 月 1 日是首列第 4 行（周四）
    expect(h.cells[3]).toMatchObject({ date: '2026-01-01', inYear: true, count: 2 })
    expect(h.cells.find((c) => c.date === '2025-12-31')).toMatchObject({ inYear: false, count: 0 })
    expect(h.total).toBe(5)
    expect(h.max).toBe(2)
  })

  it('分档随当年峰值四等分：峰值 4 档、其余按比例向上取整', () => {
    const h = buildYearHeatmap([
      '2026-03-02T09:00:00', '2026-03-02T10:00:00', '2026-03-02T11:00:00', '2026-03-02T12:00:00',
      '2026-03-03T09:00:00',
      '2026-03-04T09:00:00', '2026-03-04T10:00:00',
    ], 2026)

    const levelOf = (d) => h.cells.find((c) => c.date === d).level
    expect(levelOf('2026-03-02')).toBe(4)
    expect(levelOf('2026-03-03')).toBe(1) // ceil(1/4*4)=1
    expect(levelOf('2026-03-04')).toBe(2) // ceil(2/4*4)=2
    expect(levelOf('2026-01-01')).toBe(0)
  })

  it('月份标签按每月 1 日所在列定位（1 月首列、2 月第 5 列、12 月第 49 列）', () => {
    const h = buildYearHeatmap([], 2026)
    expect(h.monthLabels.map((m) => m.label)).toEqual([
      '1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月',
    ])
    expect(h.monthLabels[0].col).toBe(0)
    expect(h.monthLabels[1].col).toBe(4)
    expect(h.monthLabels[11].col).toBe(48)
  })

  it('空数据：全 0 档、总数与峰值为 0', () => {
    const h = buildYearHeatmap([], 2026)
    expect(h.total).toBe(0)
    expect(h.max).toBe(0)
    expect(h.cells.every((c) => c.level === 0)).toBe(true)
    expect(h.cells.filter((c) => c.inYear)).toHaveLength(365)
  })

  it('按本地日期归日，非法时间戳忽略', () => {
    const h = buildYearHeatmap(['2026-06-15T00:30:00', '2026-06-15T23:30:00', 'not-a-date'], 2026)
    const cell = h.cells.find((c) => c.date === '2026-06-15')
    expect(cell.count).toBe(2)
    expect(h.total).toBe(2)
  })
})

describe('recentSessionsWithApp', () => {
  const apps = [
    { id: 1, workspace_id: 10, name: '来料登记' },
    { id: 2, workspace_id: 20, name: '客户看板' },
  ]
  const sessionsByWs = {
    10: [
      { id: 101, title: '加导出', updated_at: '2026-12-20T10:00:00' },
      { id: 102, title: '修导入', updated_at: '2026-12-24T09:00:00' },
    ],
    20: [
      { id: 201, title: '画图表', updated_at: '2026-12-23T09:00:00' },
    ],
    30: [
      { id: 999, title: '别人的会话', updated_at: '2026-12-25T09:00:00' },
    ],
  }

  it('只取自有应用的会话，按更新时间倒序并带上应用名', () => {
    const rows = recentSessionsWithApp(apps, sessionsByWs)
    expect(rows.map((r) => r.id)).toEqual([102, 201, 101])
    expect(rows.map((r) => r.app_name)).toEqual(['来料登记', '客户看板', '来料登记'])
    expect(rows.some((r) => r.id === 999)).toBe(false)
  })

  it('按 limit 截断', () => {
    expect(recentSessionsWithApp(apps, sessionsByWs, 2).map((r) => r.id)).toEqual([102, 201])
  })

  it('同一时刻按 id 倒序，缺失时间戳不抛错', () => {
    const rows = recentSessionsWithApp(
      [{ id: 1, workspace_id: 10, name: 'A' }],
      {
        10: [
          { id: 1, title: '旧', updated_at: '2026-12-20T10:00:00' },
          { id: 3, title: '同刻大', updated_at: '2026-12-20T10:00:00' },
          { id: 2, title: '同刻小', updated_at: '2026-12-20T10:00:00' },
          { id: 4, title: '没时间' },
        ],
      },
    )
    expect(rows.map((r) => r.id)).toEqual([3, 2, 1, 4])
  })
})

describe('appStatus', () => {
  it.each([
    [{ status_prod: 'running', current_version: 'v1' }, '正式运行中', 'success'],
    [{ current_version: 'v1', status_dev: 'running' }, '已发布', 'success'],
    [{ status_dev: 'running' }, '预览中', 'primary'],
    [{ status_dev: 'starting' }, '启动中…', 'primary'],
    [{ status_dev: 'stopped' }, '未发布', 'neutral'],
    [{}, '未发布', 'neutral'],
  ])('应用状态 %j → %s', (app, text, tone) => {
    expect(appStatus(app)).toMatchObject({ text, tone })
  })
})
