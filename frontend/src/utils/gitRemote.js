// 版本线远端仓库（ADR-0103）的展示层纯函数：provider / 令牌标签、状态、失败文案与确认文案。
// 组件只管取数与渲染，人话映射收在这里（与 utils/gitHistory.js 同一分层），改口径只改一处。

export const PROVIDER_LABELS = { gitee: 'Gitee', github: 'GitHub', gitlab: 'GitLab', custom: '其它 HTTPS 主机' }

export function providerLabel(provider) {
  return PROVIDER_LABELS[provider] || PROVIDER_LABELS.custom
}

export function tokenProviderLabel(provider) {
  if (provider === 'github') return 'GitHub 令牌'
  if (provider === 'gitlab') return 'GitLab 令牌'
  return 'Gitee 令牌'
}

/** 已配置且是自定义主机时展示「令牌：Gitee/GitHub 令牌」；gitee/github 主机本身即令牌归属，不重复显示。 */
export function authLabel(cfg) {
  if (!cfg || cfg.provider !== 'custom') return ''
  return `令牌：${tokenProviderLabel(cfg.auth_provider)}`
}

/** 展示用远端地址：去掉协议前缀，过长时中间截断。 */
export function compactUrl(url) {
  const raw = String(url || '')
  if (!raw) return ''
  const noScheme = raw.replace(/^https:\/\//i, '')
  if (noScheme.length <= 48) return noScheme
  return `${noScheme.slice(0, 30)}…${noScheme.slice(-14)}`
}

/** 同步状态一行话：已同步 / 领先·落后 / 尚未推送 / 未知（含原因）。 */
export function formatSyncStatus(st) {
  if (!st) return ''
  if (st.known === false) {
    const known = {
      no_token: '未配置令牌，无法查询远端状态',
      not_configured: '未配置远端',
      no_repo: '尚未建立版本线',
      no_branch: '无法确定当前分支',
    }
    return `状态未知：${known[st.code] || st.detail || '暂不可用'}`
  }
  if (st.remote_has_branch === false) {
    return st.ahead > 0 ? `尚未推送到远端（领先 ${st.ahead}）` : '远端还没有分支'
  }
  if (st.ahead === 0 && st.behind === 0) return '已同步'
  const seg = []
  if (st.ahead > 0) seg.push(`领先 ${st.ahead}`)
  if (st.behind > 0) seg.push(`落后 ${st.behind}`)
  return seg.join(' · ')
}

const FAIL_TEXT = {
  no_token: '请先在「设置 → Git 托管」配置对应平台的访问令牌',
  not_configured: '请先配置远端仓库',
  non_fast_forward: '远端有本地没有的提交：请先拉取，或到托管平台处理（不会强推）',
  auth: '远端鉴权失败：令牌无效、过期或没有该仓库权限',
  not_found: '远端仓库不存在，或当前令牌无权访问',
  network: '连不上远端：请检查网络或仓库地址',
  key_invalid: '服务端密钥配置无效，请联系管理员检查 ZEROCODE_GIT_TOKEN_KEY',
  needs_confirm: '历史中存在疑似凭据，需要确认后才能推送',
  dirty: '工作区有被拦下的改动，请先处理后重试',
  no_repo: '尚未建立版本线',
  no_branch: '无法确定当前分支',
}

/** 推送 / 拉取 / 令牌等失败的一句话：后端 detail 优先，缺省按 code 兜底。 */
export function failText(code, detail) {
  return detail || FAIL_TEXT[code] || '操作失败'
}

export function pushFailText(code, detail) {
  return failText(code, detail)
}

/** 推前扫描命中时的二次确认正文：列路径（截断），绝不展示命中原文。 */
export function scanConfirmText(blocked) {
  const all = Array.isArray(blocked) ? blocked : []
  const shown = all.slice(0, 8)
  const tail = all.length > shown.length ? ` 等 ${all.length} 个` : ''
  return `历史中发现疑似含凭据的文件：${shown.join('、')}${tail}。推送会把它们外发到远端，仍要推送吗？`
}


/** 拉取被拒的一句话：分叉 / 本地领先带上领先·落后数，其余按 failText 兜底。 */
export function pullFailText(code, detail, data = {}) {
  if (code === 'diverged') {
    return `本地与远端已分叉（领先 ${data.ahead ?? 0} · 落后 ${data.behind ?? 0}），需人工处理，不会自动合并`
  }
  if (code === 'ahead') {
    return `本地有未推送的提交（领先 ${data.ahead ?? 0}），请先推送`
  }
  return failText(code, detail)
}

/** 由应用 / 工作区名派生一个合法仓库名（2~100 位，字母数字开头，只含字母数字._-）。 */
export function deriveRepoName(appName) {
  const raw = String(appName || '').trim().toLowerCase()
  let name = raw
    .replace(/[^a-z0-9._-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^[-_.]+|[-_.]+$/g, '')
  if (name.length > 80) name = name.slice(0, 80).replace(/[-_.]+$/g, '')
  if (name.length < 2 || !/^[a-z0-9]/.test(name)) return 'app-repo'
  return name
}

/** 自动推确认卡正文（ADR-0103）：只给地址，不展示令牌等信息。 */
export function autoPushConfirmText(offer) {
  return `该应用开启了「每轮收口自动推」：把本轮提交推送到 ${compactUrl(offer?.url || '')}？`
}
