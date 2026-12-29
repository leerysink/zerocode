// 工作区版本线（ADR-0099）的展示层纯函数。
// 后端 `/fs/git/log` 只回结构化字段（sha/origin/trailer/date），人话映射全收在这里，
// 组件里不写字面量分支——否则文案散成三处，改口径时要满仓库找。

export const ORIGIN_LABEL = {
  run: '对话收口',
  save: '手动保存',
  model: '模型存版',
  revert: '回滚',
  push: '推送前快照',
  pull: '拉取前快照',
  baseline: '基线',
  external: '本机提交',
}

export function originLabel(origin) {
  return ORIGIN_LABEL[origin] || ORIGIN_LABEL.external
}

function dayKey(d) {
  const x = d instanceof Date ? d : new Date(d)
  if (Number.isNaN(x.getTime())) return 'unknown'
  const p = (n) => String(n).padStart(2, '0')
  return `${x.getFullYear()}-${p(x.getMonth() + 1)}-${p(x.getDate())}`
}

function dayLabel(key, todayKey, yesterdayKey) {
  if (key === 'unknown') return '未知时间'
  if (key === todayKey) return '今天'
  if (key === yesterdayKey) return '昨天'
  return key
}

/** 按天分组（后端已按时间倒序返回，这里保持原序，只做切分与打标）。 */
export function groupCommits(rows, now = new Date()) {
  const todayKey = dayKey(now)
  const y = new Date(now.getTime())
  y.setDate(y.getDate() - 1)
  const yesterdayKey = dayKey(y)
  const groups = []
  const index = new Map()
  for (const row of rows || []) {
    const key = dayKey(row.date)
    if (!index.has(key)) {
      const g = { key, label: dayLabel(key, todayKey, yesterdayKey), items: [] }
      index.set(key, g)
      groups.push(g)
    }
    index.get(key).items.push(row)
  }
  return groups
}

/** 找一条消息对应的提交（对话流「回到本轮之前」用）；id 全程按字符串比，大整数不做数值转换。 */
export function commitForMessage(rows, messageId) {
  if (messageId === null || messageId === undefined || messageId === '') return null
  const want = String(messageId)
  return (rows || []).find((r) => r && r.message_id != null && String(r.message_id) === want) || null
}

/** 从一条提交的 patch 里取出受影响文件（单文件回滚的入口）。
 *
 * 只认 `diff --git a/<path> b/<path>` 头行：`parseDiff` 是按行着色用的，不产出路径，
 * 拿 `+++ b/x` 会在删除（`+++ /dev/null`）与改名上出错。
 */
export function changedFiles(diffText) {
  const seen = []
  for (const line of String(diffText || '').split('\n')) {
    const m = line.match(/^diff --git a\/.+ b\/(.+)$/)
    if (m) {
      const p = m[1].trim()
      if (p && p !== '/dev/null' && !seen.includes(p)) seen.push(p)
    }
  }
  return seen
}

/** 版本线自身的健康提示：落后（有未提交改动）与被拦文件。返回空串表示无告警。 */
export function historyNotice(data) {
  const d = data || {}
  const bits = []
  if (d.blocked && d.blocked.length) bits.push(`${d.blocked.length} 个疑似含凭据的文件未入版本线`)
  if (d.pending) bits.push('最近一次改动还没进版本线')
  return bits.join('；')
}
