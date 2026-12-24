// frontend/src/utils/testBadge.js
// 测试徽章（规格 2026-12-24 §2.6，ADR-0098）的四态判定与文案。
// 判据只有一个来源：`test_status` 里每臂的「最近一次」+ 指纹过期位，前端不再自己比时间。

const LABEL = { backend: '后端', frontend: '前端' }
const GLYPH = { passed: '✓', failed: '✗', never: '—', stale: '⏱' }
const TONE = { passed: 'success', failed: 'error', never: 'neutral', stale: 'warning' }
// a-tag 只吃颜色名（与卡片上「已定制」那颗同款用法），语义档留给调用方自己映射
const COLOR = { passed: 'green', failed: 'red', stale: 'orange', never: undefined }
// 一颗 tag 只能有一种颜色：按严重度取最差的一臂（红不许被绿盖掉，过期也不许被通过盖掉）。
const SEVERITY = ['failed', 'stale', 'passed', 'never']
const NO_BACKEND = new Set(['static'])

const pad = (n) => String(n).padStart(2, '0')

function fmtTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function stateOf(st) {
  if (!st || st.passed === null || st.passed === undefined) return 'never'
  if (st.stale) return 'stale'
  return st.passed ? 'passed' : 'failed'
}

function describeArm(key, st) {
  const state = stateOf(st)
  const time = fmtTime(st && st.tested_at)
  const zh = { passed: '通过', failed: '失败', never: '未跑', stale: '已过期' }[state]
  let detail = `${LABEL[key]}：${zh}`
  if (state === 'stale') {
    const last = st.passed ? '通过' : '失败'
    detail = `${LABEL[key]}：已过期（上次${last}${time ? ` · ${time}` : ''}）`
  } else if (time) {
    detail = `${detail} · ${time}`
  }
  return { key, state, glyph: GLYPH[state], label: zh, time, detail }
}

export function armStates(app) {
  const ts = app && app.test_status
  if (!ts) return []                                  // 导入应用（null）与缺字段：不亮徽章
  const arms = NO_BACKEND.has(app.stack) ? ['frontend'] : ['backend', 'frontend']
  return arms.map((k) => describeArm(k, ts[k]))
}

export function testBadge(app) {
  const parts = armStates(app)
  if (!parts.length) return null
  const tone = SEVERITY.map((s) => parts.find((p) => p.state === s))
    .find(Boolean)
  return {
    text: `测试 ${parts.map((p) => `${LABEL[p.key]}${p.glyph}`).join(' ')}`,
    tone: TONE[tone.state],
    color: COLOR[tone.state],
    title: parts.map((p) => p.detail).join('\n'),
    parts,
  }
}
