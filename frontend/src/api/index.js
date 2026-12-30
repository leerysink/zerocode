// axios 实例与后端 REST 封装（与 app/api/*.py 路由一一对应）；WS 地址单独导出
import axios from 'axios'

const http = axios.create({ baseURL: '/api' })

// 会话失效统一拦截（Ticket 002 guard）：业务接口 401 → 登录页；
// auth 端点自身的 401（口令错/me 未登录）交给调用方自行处置，不跳转。
// 用 location 而非 import router，避免 api→router→store→api 循环依赖。
http.interceptors.response.use(
  (r) => r,
  (err) => {
    const url = err.config?.url || ''
    if (err.response?.status === 401 && !url.startsWith('/auth/')) {
      window.location.assign('/login')
    }
    return Promise.reject(err)
  },
)

// WS 地址构造：传从 /api 前缀起算的路径（/ws/chat/{id}、/ws/deploy/{id}…，T9 泛化）；
// 不在 /api 前缀下，dev 由 vite proxy 转发到 8100。
export function wsUrl(path) {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}${path}`
}

let workspacesInflight = null
export const listWorkspaces = () => {
  // 并发去重：ChatView 与 SideBar 挂载时同拉 /workspaces（同一份数据），共享在途请求
  if (!workspacesInflight) {
    workspacesInflight = http.get('/workspaces').finally(() => { workspacesInflight = null })
  }
  return workspacesInflight
}
export const createWorkspace = (data) => http.post('/workspaces', data) // {name?, root_path}
export const deleteWorkspace = (id) => http.delete(`/workspaces/${id}`)
export const browseDir = (path) => http.post('/fs/browse', { path }) // {path?}
export const listSessions = (workspaceId) =>
  http.get('/sessions', { params: { workspace_id: workspaceId } })
// 侧栏刷新一次拉全部应用的会话：{ [workspace_id]: [session…] }，不再逐应用发 N 个请求
export const listSessionsBatch = (workspaceIds) =>
  http.get('/sessions/batch', { params: { workspace_ids: workspaceIds.join(',') } })
export const createSession = (data) => http.post('/sessions', data) // {workspace_id, title?}
export const renameSession = (id, title) => http.patch(`/sessions/${id}`, { title })
export const deleteSession = (id) => http.delete(`/sessions/${id}`)
export const getMessages = (sessionId) => http.get(`/sessions/${sessionId}/messages`)
// 会话状态角标：账号级汇总「运行中 / 挂起类型 / 最近结果 + 结束时间」，侧栏 5s 轮询
export const getSessionLiveStatuses = () => http.get('/sessions/live-status')
export const getFileChanges = (sessionId) => http.get(`/sessions/${sessionId}/file-changes`)
// 单条变更的详情：列表接口只带 diff（侧栏一次拉几十条，不该把两份全文一起拖回来），
// 详情才带 before/after 全文，供变更详情页做逐行回验与折叠段原文。
export const getFileChange = (sessionId, changeId) =>
  http.get(`/sessions/${sessionId}/file-changes/${changeId}`)
export const getConfig = () => http.get('/config')
export const putConfig = (data) => http.put('/config', data)
export const pgStatus = () => http.get('/config/pg-status')
export const configMeta = () => http.get('/config/meta') // {user_prefixes}：账号级前缀真源在后端（ADR-0068）
export const testLLM = (data) => http.post('/config/test-llm', data) // {base_url, api_key, model}
export const tree = (workspaceId) => http.get('/fs/tree', { params: { workspace_id: workspaceId } })
export const readFile = (workspaceId, path) =>
  http.get('/files/read', { params: { workspace_id: workspaceId, path } })
export const saveFile = (data) => http.put('/files/save', data) // {workspace_id, path, content}
// 工作区版本线（ADR-0099）：读面被共享者可用，回滚仅所有者（后端 owner_only 判权）。
export const gitLog = (workspaceId, params = {}) =>
  http.get('/fs/git/log', { params: { workspace_id: workspaceId, ...params } })
export const gitDiff = (workspaceId, sha, path) =>
  http.get('/fs/git/diff', { params: { workspace_id: workspaceId, sha, ...(path ? { path } : {}) } })
export const gitRevert = (data) => http.post('/fs/git/revert', data) // {workspace_id, sha, path?}
// 版本线远端仓库（ADR-0103）：用户令牌按账号加密保存，接口永不回显明文
export const gitTokenList = () => http.get('/git/tokens')
export const gitTokenSave = (data) => http.put('/git/tokens', data) // {provider, token, instance?}
export const gitTokenDelete = (provider) => http.delete('/git/tokens', { params: { provider } })
export const gitRemoteGet = (workspaceId) =>
  http.get('/fs/git/remote', { params: { workspace_id: workspaceId } })
export const gitRemoteSave = (data) => http.put('/fs/git/remote', data) // {workspace_id, url?, auth_provider?, auto_push?}
export const gitRemoteDelete = (workspaceId) =>
  http.delete('/fs/git/remote', { params: { workspace_id: workspaceId } })
export const gitRemoteStatus = (workspaceId) =>
  http.post('/fs/git/remote/status', { workspace_id: workspaceId })
export const gitPush = (data) => http.post('/fs/git/push', data) // {workspace_id, confirm?}
export const gitPull = (data) => http.post('/fs/git/pull', data) // {workspace_id}
export const gitRemoteCreate = (data) => http.post('/fs/git/remote/create', data) // {workspace_id, provider, name, private}
// 内置「类桌面」文件管理器：单层列目录（相对 posix 路径，根为空串）与调起后端本机文件管理器。
// 下载不走 axios，直接拼 <a href>（见 utils/fsNav.downloadUrl）。
export const listDir = (workspaceId, path) =>
  http.get('/fs/ls', { params: { workspace_id: workspaceId, path: path || '' } })
export const openFolder = (workspaceId) => http.post('/fs/open-folder', { workspace_id: workspaceId })

// ---- 模型库与会话级模型（交互增强） ----
// kind（Ticket 005）：'chat' / 'embedding' 两类档案共用一套表；不传就是全部（设置页要分类型展示）。
// 对话模型下拉必须显式传 'chat'，否则向量档案会混进可选列表。
export const listModels = (kind) => http.get('/models', { params: kind ? { kind } : {} })
export const createModel = (data) => http.post('/models', data)
export const updateModel = (id, data) => http.put(`/models/${id}`, data)
export const deleteModel = (id) => http.delete(`/models/${id}`)
export const getSessionDetail = (id) => http.get(`/sessions/${id}`)
export const patchSessionModel = (id, modelConfigId) =>
  http.patch(`/sessions/${id}/model`, { model_config_id: modelConfigId })

// ---- 部署发布套件（应用管理） ----
// 并发去重：聊天页 SideBar 与 ChatAppActions 挂载时同时拉 /apps（后端要顺带算测试徽章
// 指纹），共享同一次在途请求；响应回来即失效，下一次调用照常重新拉。
let appsInflight = null
export const listApps = () => {
  if (!appsInflight) {
    appsInflight = http.get('/apps').finally(() => { appsInflight = null })
  }
  return appsInflight
}
// 共享（规格 2026-11-16 §5.1）：账号列表供选人；共享关系 CRUD 仅所有者，自退被共享者可用
export const listSharedApps = () => http.get('/apps/shared')
export const listUsers = () => http.get('/users')
export const getAppShare = (id) => http.get(`/apps/${id}/share`)
export const addAppShare = (id, userId) => http.post(`/apps/${id}/share`, { user_id: userId })
export const removeAppShare = (id, userId) => http.delete(`/apps/${id}/share/${userId}`)
export const leaveAppShare = (id) => http.post(`/apps/${id}/share/leave`)
// 单应用详情：两条 SELECT 的纯 DB 读，回体带 status_dev 与 preview_url。
// 聊天页预览状态的轮询目标——刻意不用 devStatus，那个接口每次都 `docker compose ps` 起子进程。
export const getApp = (id) => http.get(`/apps/${id}`)
export const createApp = (data) => http.post('/apps', data) // {name, slug, scale, stack}
// 导入两步入口的第一步：上传 zip 换清单草稿（不建应用、不占端口，失败即弃）。
// FormData 交给 axios 设 content-type 与 boundary——手写 boundary 是常见的坏做法。
export const probeImport = (file) => {
  const fd = new FormData()
  fd.append('file', file)
  return http.post('/apps/import/probe', fd)
}
// 导入创建：载荷是**用户确认后的清单**，键名与 zc-app/2 同一套（前端不再翻译一次）。
export const createImportedApp = (data) => http.post('/apps/import', data)
// 外部库连通性预检（票 010-E / ADR-0084）：**宿主侧与容器侧各探一次**，返回分好类的失败原因。
// 只读语义限于「不改应用与库的状态」——它会确保 docker 网络与探测镜像存在，故不叫 read-only。
export const probeImportConnections = (data) => http.post('/apps/import/probe-connections', data)
// 外部组件连通性预检（票 004）：每组件两侧各一次 TCP 级探测（一期不握手），按组件名返回报告。
export const probeImportComponents = (data) => http.post('/apps/import/probe-components', data)
// 应用页「外部组件」区（票 005）：读/写清单 comps；口令只写不读（响应永不回显口令）。
export const getAppComponents = (id) => http.get(`/apps/${id}/components`)
export const putAppComponents = (id, data) => http.put(`/apps/${id}/components`, data)
// 侧栏分组行的两个入口：改名只动显示名（slug 是目录/库/镜像名的锚点，不可改）；
// 删除只删平台记录，工程目录与应用数据库保留（M1 裁定），响应 kept 里带回保留位置。
export const renameApp = (id, name) => http.patch(`/apps/${id}`, { name })
export const deleteApp = (id) => http.delete(`/apps/${id}`)
export const validateAppSlug = (slug) => http.post('/apps/validate-slug', { slug })
export const devStart = (id) => http.post(`/apps/${id}/dev/start`)
export const devStop = (id) => http.post(`/apps/${id}/dev/stop`)
export const devRestart = (id) => http.post(`/apps/${id}/dev/restart`)
// 一键重建 dev 库：drop+provision+从 sqlchange 文件全量 fold（破坏性，202 受理，进度走 WS）
export const devReset = (id) => http.post(`/apps/${id}/dev/reset`)
export const devStatus = (id) => http.get(`/apps/${id}/dev/status`)
export const appLogs = (id, env, tail = 200, sinceSeq = 0, since, services) => {
  const params = { tail, since_seq: sinceSeq }
  if (since) params.since = since
  if (services) params.services = services
  return http.get(`/apps/${id}/logs/${env}`, { params })
}
export const sqlFiles = (id) => http.get(`/apps/${id}/sqlchange/files`)

// 部署事件流 /ws/deploy/{app_id}（dev 由 vite proxy 转发到 8100，与 wsUrl 同前缀规则）
// DeployLogPanel 用此专用函数；M2 的 useDeploy 走泛化 wsUrl('/ws/deploy/{id}')，两者并存。
export function deployWsUrl(appId) {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}/ws/deploy/${appId}`
}

// ---- 部署发布套件 M2（发布/回滚/prod 生命周期/发布历史/访问地址） ----
export const publishApp = (id, force = false, confirmDestructive = false) =>
  http.post(`/apps/${id}/publish`, { force, confirmDestructive })
export const scaffoldBackfill = (id) => http.post(`/apps/${id}/sqlchange/scaffold-backfill`)
export const rollbackApp = (id, version) => http.post(`/apps/${id}/rollback`, { version })
export const prodStart = (id) => http.post(`/apps/${id}/prod/start`)
export const prodStop = (id) => http.post(`/apps/${id}/prod/stop`)
export const prodRestart = (id) => http.post(`/apps/${id}/prod/restart`)
export const prodStatus = (id) => http.get(`/apps/${id}/prod/status`)
export const appRecords = (id, limit = 50) => http.get(`/apps/${id}/records`, { params: { limit } })
export const deleteRecord = (id, rid) => http.delete(`/apps/${id}/records/${rid}`)
export const appUrls = (id) => http.get(`/apps/${id}/urls`)
// 移动端分发（规格 2026-11-03 US-15~US-19 + 规格 2026-11-05 / ADR-0042）：H5 地址只读投影；
// APK 由平台在发布成功后自动构建，弹框只触发手动重建与图标覆盖。
export const appMobile = (id) => http.get(`/apps/${id}/mobile`)
export const rebuildMobileApk = (id) => http.post(`/apps/${id}/mobile/apk/rebuild`)
export const uploadMobileIcon = (id, file) => {
  const fd = new FormData()
  fd.append('file', file)
  return http.put(`/apps/${id}/mobile/icon`, fd)
}
export const resetMobileIcon = (id) => http.delete(`/apps/${id}/mobile/icon`)
// 小程序预览码（规格 2026-11-09 US-16）：POST 只入队，图片走鉴权 GET（同源 <img> 自带 cookie）。
export const reuploadMiniprogram = (id) => http.post(`/apps/${id}/mobile/miniprogram/upload`)
export const requestMiniprogramPreview = (id) => http.post(`/apps/${id}/mobile/miniprogram/preview`)
export const miniprogramPreviewUrl = (id, stamp) =>
  `/api/apps/${id}/mobile/miniprogram/preview${stamp ? `?v=${encodeURIComponent(stamp)}` : ''}`
// 小程序凭据（规格 2026-11-09 / ADR-0045）：密钥只上行；任何读取接口都只回脱敏 AppID。
export const bindMiniprogram = (id, appid, file) => {
  const fd = new FormData()
  fd.append('appid', appid)
  fd.append('file', file)
  return http.put(`/apps/${id}/mobile/miniprogram/credentials`, fd)
}
export const unbindMiniprogram = (id) => http.delete(`/apps/${id}/mobile/miniprogram/credentials`)
// 应用资源监控（Ticket 001）：当前实时值（本期 workspace_size + prod_status）。
export const appMetricsCurrent = (id) => http.get(`/apps/${id}/metrics/current`)
// 历史曲线（Ticket 002）：window 取 1h/24h/7d/30d，返回各 kind 时序。
export const appMetricsHistory = (id, window) => http.get(`/apps/${id}/metrics/history`, { params: { window } })
// 应用页仪表卡批量取数：一次回当前账号所有可见应用的最近点 + 近 window 曲线（整页一个请求）。
export const appMetricsSummary = () => http.get('/apps/metrics/summary')
export const systemNics = () => http.get('/system/nics')

// ---- 应用商店 M3-a（上架 / 申请审批）----
// Ticket 008 身份合流：identify/storeMe 已退役，身份一律走 /api/auth/me（authMe）。
export const storeReleases = (params) => http.get('/store/releases', { params })
export const storeAdminReleases = (params) => http.get('/store/admin/releases', { params })
export const storeWithdraw = (id) => http.post(`/store/releases/${id}/withdraw`)
export const storeRepublish = (id) => http.post(`/store/releases/${id}/republish`)
// 运营编辑（ADR-0061 §1）：仅创始人，字段面固定 title/summary/category
export const storeUpdateRelease = (id, body) => http.patch(`/store/releases/${id}`, body)
// 硬删（ADR-0061 §3）：只对无引用行开放，有引用后端回 409 与计数
export const storePurgeRelease = (id) => http.delete(`/store/releases/${id}`)
export const storeApplications = (box = 'mine') => http.get('/store/applications', { params: { box } })
export const storeMyReleases = () => http.get('/store/applications', { params: { box: 'review' } })
export const storeApply = (releaseId, wantName) =>
  http.post('/store/applications', { release_id: releaseId, want_name: wantName })
export const storeApprove = (id) => http.post(`/store/applications/${id}/approve`, { approve: true })
export const storeReject = (id, reason) =>
  http.post(`/store/applications/${id}/reject`, { approve: false, reason })
export const storeCancel = (id) => http.post(`/store/applications/${id}/cancel`)
export const releaseToStore = (appId, data) => http.post(`/apps/${appId}/release`, data)
export const storeLink = (appId) => http.get(`/store/link/${appId}`)
export const storeUnlink = (appId) => http.post(`/store/link/${appId}/unlink`)
export const storeUninstall = (appId) => http.delete(`/store/link/${appId}`)
export const storeUpgrade = (appId, toReleaseId) =>
  http.post(`/apps/${appId}/store/upgrade`, { to_release_id: toReleaseId })
export const storeFork = (appId, choice) => http.post(`/apps/${appId}/store/fork`, { choice })
export const storeAddShot = (releaseId, file) => {
  const fd = new FormData()
  fd.append('file', file)
  return http.post(`/store/releases/${releaseId}/screenshots`, fd)
}
export const storeDelShot = (releaseId, index) =>
  http.delete(`/store/releases/${releaseId}/screenshots/${index}`)
// 分类字典（ADR-0061 §4）：key 是中文，进路径前必须编码
export const storeCategories = () => http.get('/store/categories')
export const storeCreateCategory = (body) => http.post('/store/categories', body)
export const storePatchCategory = (key, body) =>
  http.patch(`/store/categories/${encodeURIComponent(key)}`, body)
export const storeDeleteCategory = (key) =>
  http.delete(`/store/categories/${encodeURIComponent(key)}`)

// ---- 登录体系（Ticket 002 / ADR-0003：actor 即登录用户）----
export const authRegister = (data) => http.post('/auth/register', data) // {nickname, password}
export const authLogin = (data) => http.post('/auth/login', data)
export const authLogout = () => http.post('/auth/logout')
export const authMe = () => http.get('/auth/me')
export const authChangePassword = (data) => http.post('/auth/password', data) // {old_password, new_password}
export const registrationMode = () => http.get('/auth/registration-mode') // {require_invite}：未登录可读（ADR-0069）

// ---- 账号治理台（规格 2026-11-23 / ADR-0067~0070，仅管理员）----
export const adminAccounts = () => http.get('/admin/accounts')
export const adminBan = (id, data) => http.post(`/admin/accounts/${id}/ban`, data) // {reason, stop_stacks?}
export const adminUnban = (id) => http.post(`/admin/accounts/${id}/unban`)
export const adminInvites = () => http.get('/admin/invites')
export const adminIssueInvite = () => http.post('/admin/invites', {}) // 响应里的 code 是它唯一一次以明文露面
export const adminRevokeInvite = (id) => http.post(`/admin/invites/${id}/revoke`)
export const adminConfig = () => http.get('/admin/config')
export const adminPutConfig = (data) => http.put('/admin/config', data) // 恒写 owner NULL 平台行
export const adminImChannels = () => http.get('/admin/im-channels') // IM 渠道配置（凭据只写不读）
export const adminPutImChannel = (channel, data) => http.put(`/admin/im-channels/${channel}`, data) // {enabled, client_id, secret?}
export const imBindings = () => http.get('/im/bindings') // 当前账号的各渠道绑定状态
export const imGenerateBindCode = () => http.post('/im/bind-code') // 一次性绑定码（TTL 10 分钟）
export const listImGroups = (appId) => http.get(`/apps/${appId}/im-groups`)
export const addImGroup = (appId, data) => http.post(`/apps/${appId}/im-groups`, data) // {channel, chat_id}
export const deleteImGroup = (appId, bindingId) => http.delete(`/apps/${appId}/im-groups/${bindingId}`)
export const adminPutQuota = (id, data) => http.put(`/admin/accounts/${id}/quota`, data) // {max_apps, max_running_stacks}，null=不限

// ---- 账户级技能库（Ticket 001~003 / ADR-0004）----
export const listSkills = () => http.get('/skills')
export const installSkill = (data) => http.post('/skills/install', data) // {url, subpath?} 直装 或 {token} 快照安装；多命中返 {candidates}
export const previewSkill = (data) => http.post('/skills/preview', data) // {url, subpath?}；返 {token,name,description,files,skill_md} 或 {candidates}
export const patchSkill = (id, data) => http.patch(`/skills/${id}`, data) // {enabled}
export const deleteSkill = (id) => http.delete(`/skills/${id}`)
export const generateSkill = (data) => http.post('/skills/generate', data) // {prompt}；返草稿 {name, description, content, warnings}
export const adoptSkill = (data) => http.post('/skills/adopt', data) // {content, prompt?}；name 由服务端从正文重新解析
export const skillFiles = (id) => http.get(`/skills/${id}/files`) // {files:[{path,size,kind}]}
export const skillFileContent = (id, path) => http.get(`/skills/${id}/files/content`, { params: { path } })
export const skillFileRawUrl = (id, path) => `/api/skills/${id}/files/raw?path=${encodeURIComponent(path)}`
export const previewFileContent = (token, path) => http.get(`/skills/preview/${token}/content`, { params: { path } })
export const previewFileRawUrl = (token, path) => `/api/skills/preview/${token}/raw?path=${encodeURIComponent(path)}`

// ---- 应用 DB 操作台（设计 2026-09-28）----
export const dbTables = (id, env) => http.get(`/apps/${id}/db/${env}/tables`)
export const dbTableSchema = (id, env, table) =>
  http.get(`/apps/${id}/db/${env}/tables/${encodeURIComponent(table)}/schema`)
export const dbTableData = (id, env, table, params = {}) =>
  http.get(`/apps/${id}/db/${env}/tables/${encodeURIComponent(table)}/data`, { params })
export const dbSqlExec = (id, env, sql) => http.post(`/apps/${id}/db/${env}/sql`, { sql })
// 批量执行（Ticket 002）：同一连接内按序逐条跑，服务端逐条留痕，返回 results 与入参一一对应
export const dbSqlBatch = (id, env, statements) =>
  http.post(`/apps/${id}/db/${env}/sql/batch`, { statements })
export const dbAudit = (id, params = {}) => http.get(`/apps/${id}/db/audit`, { params })

// ---- 工作区记忆（Ticket 007）----
// id 一律按字符串处理，不得 Number() 转换 19 位大整数（JS 精度截断会改错行）。
// 列表返回 `res` 整对象（不是 `res.data`）：截断信号在响应头里（`x-memory-truncated` /
// `x-memory-limit`），返回体维持裸数组。axios 读时头名是小写。
export const listMemories = (workspaceId, limit) =>
  http.get(`/workspaces/${workspaceId}/memory`, { params: limit != null ? { limit } : {} })
export const createMemory = (workspaceId, data) =>
  http.post(`/workspaces/${workspaceId}/memory`, data) // {type, content, title?, enabled?}
export const updateMemory = (workspaceId, memoryId, data) =>
  http.patch(`/workspaces/${workspaceId}/memory/${memoryId}`, data) // {type?, content?, title?, enabled?}
export const deleteMemory = (workspaceId, memoryId) =>
  http.delete(`/workspaces/${workspaceId}/memory/${memoryId}`)

// ---- 聊天图片附件 ----
export const uploadAttachment = (sessionId, blob, filename, signal) =>
  http.post(`/sessions/${sessionId}/attachments`, blob, {
    params: { filename },
    // 后端以魔数定档、不信任这里（保留原类型只为传输完整）
    headers: { 'Content-Type': blob.type || 'application/octet-stream' },
    signal,
  })
export const fetchAttachmentBlob = (url) =>
  http.get(url, { responseType: 'blob', baseURL: '' }) // url 已是 /api/... 全路径
