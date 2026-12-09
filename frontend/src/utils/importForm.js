// 导入向导的前端规则（与 app/importer 同口径）。
// 校验本体在后端（清单是平台资产，不能只在前端判），这里只负责两件事：
// 早一点把问题说给人看，以及在草稿没填好时把「创建」按钮按住不给后端送一次必然 400 的请求。

export const RE_SLUG = /^[a-z][a-z0-9]{1,39}$/

/** 导入的外部应用：它与自建应用不同权（ADR-0082），入口置灰的判据统一走这里。
 * 真闸门在后端（app/store/release.py 的闸门 0b 与 mobile 的 is_mobile），这里只是呈现。 */
export const isImported = (app) => app?.stack === 'imported'

const SKIPPED_KINDS = ['artifact', 'secret', 'reserved']

/** 探测报告里的跳过项按处置原因分组：三类都要给用户看，但解释的话不一样。 */
export function skippedGroups(skipped = []) {
  const out = Object.fromEntries(SKIPPED_KINDS.map((k) => [k, []]))
  for (const s of skipped || []) {
    const kind = SKIPPED_KINDS.includes(s?.kind) ? s.kind : 'artifact'
    out[kind].push(s)
  }
  return out
}

/** 卡片上的栈标签。
 *
 * 导入应用的 `scale` 与 `stack` 两个字段都是 `'imported'`，照存量写法拼出来是
 * 「imported · imported」——重复且没有信息量。这里换成中文来源标记，
 * 让人一眼看出这张卡不是脚手架生成的（规格 US-30）。
 */
export function cardStackTag(app) {
  if (isImported(app)) return '导入的外部项目'
  const scale = app?.scale === 'large' ? '大型' : '小型'
  const stack = app?.stack || ''
  return stack ? `${scale} · ${stack}` : scale
}

/** 探测草稿的表格行：服务在前、基础设施在后，入口服务排在最前（它是用户唯一要记住的地址）。 */
export function draftRows(draft) {
  const svc = (draft?.services || []).map((s) => ({
    key: `svc:${s.name}`,
    kind: 'service',
    name: s.name,
    context: s.context,
    port: s.container_port ?? '',
    devMode: s.dev_mode || 'build',
    health: (s.health || []).join(' , ') || '（未声明，缺省 /）',
    entry: !!s.expose,
    needsConfirm: s.needs_confirm || [],
  }))
  const infra = (draft?.infra || []).map((i) => ({
    key: `infra:${i.name}`,
    kind: 'infra',
    name: i.name,
    context: i.image || '',
    port: '',
    devMode: '—',
    health: '—',
    entry: false,
    needsConfirm: i.needs_confirm || [],
  }))
  const byName = (a, b) => a.name.localeCompare(b.name)
  return [...svc.filter((r) => r.entry), ...svc.filter((r) => !r.entry).sort(byName),
    ...infra.sort(byName)]
}

/** 待确认字段总数：向导里给用户一个「还有 N 处要你过目」的读数，而不是散在各行的角标。 */
export function confirmCount(draft) {
  return [...(draft?.services || []), ...(draft?.infra || [])]
    .reduce((n, s) => n + ((s.needs_confirm || []).length), 0)
}

/**
 * 草稿 + 表单 → 问题清单（空数组 = 可以提交）。
 * 后端还会再判一次（端口占用、上下文越界等），这里只拦前端看得出来的那些。
 */
export function validateDraft(draft, form = {}) {
  const problems = []
  const name = (form.name || '').trim()
  if (!name) problems.push('请填写应用名称')
  if (!RE_SLUG.test(form.slug || '')) {
    problems.push('应用标识需以小写字母开头，仅含小写字母/数字，2-40 位')
  }
  const services = draft?.services || []
  if (!services.length) problems.push('没有探测到任何服务，请先补全清单')
  const exposed = services.filter((s) => s.expose)
  if (exposed.length === 0 && services.length) problems.push('必须指定一个对外入口服务')
  if (exposed.length > 1) {
    problems.push(`入口服务只能有一个，当前 ${exposed.length} 个：${exposed.map((s) => s.name).join('、')}`)
  }
  const names = services.map((s) => s.name)
  const dup = names.filter((n, i) => names.indexOf(n) !== i)
  if (dup.length) problems.push(`服务名重复：${[...new Set(dup)].join('、')}`)
  for (const s of services) {
    if (!s.name) problems.push('存在没有名称的服务')
    if (!s.context) problems.push(`服务 ${s.name || '?'} 没有源码目录`)
  }
  return problems
}

/** 提交载荷：清单原样带上（键名与 zc-app/2 一致），后端不再做键名翻译。 */
export function createPayload({ probeId, name, slug, dbMode, draft }) {
  return {
    probe_id: probeId,
    name: (name || '').trim(),
    slug,
    db_mode: dbMode || null,
    services: (draft?.services || []).map(({ needs_confirm, ...rest }) => rest),
    infra: (draft?.infra || []).map(({ needs_confirm, ...rest }) => rest),
    sql: draft?.sql || [],
  }
}

export function formatBytes(n) {
  if (!Number.isFinite(n) || n <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1 }
  // 整数量不带小数（"5 MB" 比 "5.0 MB" 好读），只有非整才保留一位
  return `${Number.isInteger(v) ? v : v.toFixed(1)} ${units[i]}`
}
