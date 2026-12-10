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

/**
 * 提交载荷：清单原样带上（键名与 zc-app/2 一致），后端不再做键名翻译。
 * 外部直连时带上 `dbs`（连接描述，**不含口令**）与 `db_passwords`（口令单独走一个键，
 * 后端只把它写进平台凭据库，绝不落进 app.json——那份文件在工作区里，AI 读得到）。
 */
export function createPayload({ probeId, name, slug, dbMode, draft, conns, passwords }) {
  const payload = {
    probe_id: probeId,
    name: (name || '').trim(),
    slug,
    db_mode: dbMode || null,
    services: (draft?.services || []).map(({ needs_confirm, ...rest }) => rest),
    infra: (draft?.infra || []).map(({ needs_confirm, ...rest }) => rest),
  }
  if (dbMode === 'external') {
    const { dbs, db_passwords: pw } = connectionPayload(conns, passwords)
    payload.dbs = dbs
    payload.db_passwords = pw
  }
  return payload
}

// ==================== 外部直连：连接登记与预检（票 010-E / ADR-0084）====================

export const DB_MODES = [
  { value: '', label: '平台托管数据库（PostgreSQL）' },
  { value: 'external', label: '直连已有的两个库（dev / prod）' },
]

// 与后端 externaldb.DEFAULT_CONTAINER_HOST 同值：容器视角地址的预填。
// 它只是**预填**，不是保证——Linux 上 host.docker.internal 默认解析不出来，
// 那个差异由容器侧预检报出来（ADR-0084 决策 1）。
export const DEFAULT_CONTAINER_HOST = 'host.docker.internal'

export const DB_ENGINES = [
  { value: 'postgres', label: 'PostgreSQL', port: 5432 },
  { value: 'mysql', label: 'MySQL', port: 3306 },
]

const CONN_FIELDS = ['host', 'port', 'database', 'user', 'engine', 'container_host', 'container_port']

/** 一张空表单。预填容器视角，是因为绝大多数场景库里那台机器就在宿主机上。 */
export function emptyConn() {
  return {
    host: '', port: '', database: '', user: '', engine: 'postgres',
    container_host: DEFAULT_CONTAINER_HOST, container_port: '',
  }
}

function defaultPort(engine) {
  return (DB_ENGINES.find((e) => e.value === engine) || {}).port || 5432
}

/** 同库判定的三元组键。判据必须与后端 `externaldb.normalize_target` 一致， */
export function targetKey(conn) {
  const c = conn || {}
  const host = String(c.host || '').trim().toLowerCase().replace(/\.+$/, '')
  const port = Number(c.port) || defaultPort(c.engine)
  return `${host}|${port}|${String(c.database || '').trim()}`
}

/** 否则前端放行、后端拦下，用户看到的是「填对了为什么还报错」。 */
export function sameTarget(dev, prod) {
  if (!dev || !prod) return false
  return !!String(dev.host || '').trim() && targetKey(dev) === targetKey(prod)
}

/** 连接表单的前端即时校验（空数组 = 可以提交）。后端仍会再判一次（清单可被人改）。 */
export function connectionProblems(conns = {}, passwords = {}) {
  const problems = []
  const dev = conns.dev
  const prod = conns.prod
  for (const env of ['dev', 'prod']) {
    const c = conns[env] || {}
    for (const f of ['host', 'database', 'user']) {
      if (!String(c[f] || '').trim()) problems.push(`${env} 库缺少${CONN_LABELS[f]}`)
    }
    if (c.port && !Number.isInteger(Number(c.port))) {
      problems.push(`${env} 库的端口要是数字`)
    }
    if (!String(passwords[env] || '')) problems.push(`${env} 库缺少口令`)
  }
  // 这条是全流程里唯一会造成不可逆数据损失的判据（ADR-0083 决策 3）：
  // 同库时预览期的建表、测试数据与 AI 试错直接打到生产数据上，而且不会报错。
  // 所以它在表单上就报出来，不等后端。
  if (sameTarget(dev, prod)) {
    problems.push('dev 与 prod 指向了同一个库，必须填两个不同的库')
  }
  return problems
}

const CONN_LABELS = {
  host: '地址', port: '端口', database: '库名', user: '账号',
  container_host: '容器视角地址', container_port: '容器视角端口',
}

/** 表单 → 后端载荷。口令单独走 `db_passwords`；空串字段一律丢掉（后端按缺省补）。 */
export function connectionPayload(conns = {}, passwords = {}) {
  const dbs = {}
  for (const env of ['dev', 'prod']) {
    const src = conns[env] || {}
    const out = {}
    for (const f of CONN_FIELDS) {
      const v = src[f]
      if (v !== undefined && v !== null && String(v).trim() !== '') out[f] = String(v).trim()
    }
    if (!out.engine) out.engine = 'postgres'
    dbs[env] = out
  }
  return { dbs, db_passwords: { dev: passwords.dev || '', prod: passwords.prod || '' } }
}

/**
 * 预检报告 → 可渲染的行。
 * 必须分侧显示：用户看到红的第一反应是「平台坏了」，不说清是平台进程那一侧还是
 * 应用容器那一侧，判据就白做了（ADR-0084 决策 4）。
 */
export function preflightLines(report) {
  if (!report) return []
  const rows = [{ kind: 'summary', ok: !!report.ok, text: report.message || '' }]
  if (report.fix) rows.push({ kind: 'fix', ok: false, text: report.fix })
  for (const side of ['host', 'container']) {
    for (const env of ['dev', 'prod']) {
      const r = (report[side] || {})[env]
      if (!r) continue
      rows.push({
        kind: 'probe', side, env, ok: !!r.ok,
        label: side === 'host' ? '平台进程' : '应用容器',
        text: r.ok ? `${r.layer === 'handshake' ? '握手成功' : '端口可达'}`
          : `${r.reason || 'unknown'}：${(r.detail || '').slice(0, 160)}`,
      })
    }
  }
  return rows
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
