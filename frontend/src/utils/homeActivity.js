// 创作首页的纯数据投影：年度热力图（会话 / 应用）、最近会话与应用状态。
// 数据全部来自左栏已加载的 store.apps / store.sessionsByWs，不额外发请求。
// 网格几何常量同时给组件定尺寸：格子大小与间距一处定义，月标签列位按同一组常量算。

export const HEAT_CELL = 11
export const HEAT_GAP = 3
export const HEAT_LEVELS = 4

const pad2 = (n) => String(n).padStart(2, '0')

// 浏览器本地日期 YYYY-MM-DD；不能用 toISOString（UTC 会跨日）
export function localDayKey(value) {
  const d = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(d.getTime())) return ''
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

// 周一=0 … 周日=6（周一起列，与国内日历习惯一致）
const mondayOffset = (d) => (d.getDay() + 6) % 7

// 把时间戳数组铺成指定自然年的热力图。
// cells 按「列优先」（先周次后星期几）排列，与 CSS grid-auto-flow: column 对齐；
// 非本年格保留占位（inYear=false）只为对齐列，不计数也不着色。
export function buildYearHeatmap(stamps = [], year = new Date().getFullYear()) {
  const counts = new Map()
  for (const s of stamps) {
    const key = localDayKey(s)
    if (!key) continue
    counts.set(key, (counts.get(key) || 0) + 1)
  }

  const jan1 = new Date(year, 0, 1)
  const dec31 = new Date(year, 11, 31)
  const startOffset = 1 - mondayOffset(jan1) // 可跨到上一年 12 月
  const endOffset = 31 + (6 - mondayOffset(dec31)) // 可跨到下一年 1 月
  const weeks = Math.round((Date.UTC(year, 11, endOffset) - Date.UTC(year, 0, startOffset)) / 86400000 + 1) / 7

  const cells = []
  let max = 0
  let total = 0
  for (let w = 0; w < weeks; w++) {
    for (let d = 0; d < 7; d++) {
      const cur = new Date(year, 0, startOffset + w * 7 + d)
      const inYear = cur.getFullYear() === year
      const key = localDayKey(cur)
      const count = inYear ? (counts.get(key) || 0) : 0
      if (inYear) {
        total += count
        if (count > max) max = count
      }
      cells.push({ key, date: key, count, inYear, level: 0 })
    }
  }
  if (max > 0) {
    for (const cell of cells) {
      if (cell.inYear && cell.count > 0) {
        cell.level = Math.max(1, Math.min(HEAT_LEVELS, Math.ceil((cell.count / max) * HEAT_LEVELS)))
      }
    }
  }

  const monthLabels = Array.from({ length: 12 }, (_, m) => {
    const daysFromStart = (Date.UTC(year, m, 1) - Date.UTC(year, 0, startOffset)) / 86400000
    return { label: `${m + 1}月`, col: Math.floor(daysFromStart / 7) }
  })

  return { year, weeks, cells, monthLabels, total, max }
}

const stampOf = (s) => {
  const t = new Date(s.updated_at || s.created_at || 0).getTime()
  return Number.isFinite(t) ? t : 0
}

// 自有应用的会话拉平后按更新时间倒序（同刻按 id 倒序），只留最近 limit 条；带应用名供展示。
export function recentSessionsWithApp(apps = [], sessionsByWs = {}, limit = 5) {
  const rows = []
  for (const app of apps) {
    const list = sessionsByWs?.[app.workspace_id] || []
    for (const s of list) rows.push({ ...s, app_name: app.name })
  }
  rows.sort((a, b) => (stampOf(b) - stampOf(a)) || ((b.id || 0) - (a.id || 0)))
  return rows.slice(0, limit)
}

// 应用卡片状态：正式在跑 > 已发布 > 预览在跑 > 启动中 > 未发布（与 AppsView 的状态口径一致）。
export function appStatus(app = {}) {
  if (app.status_prod === 'running') return { text: '正式运行中', tone: 'success' }
  if (app.current_version) return { text: '已发布', tone: 'success' }
  if (app.status_dev === 'running') return { text: '预览中', tone: 'primary' }
  if (app.status_dev === 'starting') return { text: '启动中…', tone: 'primary' }
  return { text: '未发布', tone: 'neutral' }
}
