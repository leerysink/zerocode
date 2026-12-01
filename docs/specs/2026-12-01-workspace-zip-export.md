# 工作区打包下载（workspace zip export，2026-12-01）

- 术语：CONTEXT.md「工作区打包下载」——指本能力，**不是**平台的「打包」（build-output / 应用发布包）
- 前置共识：grill 访谈 2026-12-01，决策表见 §4

## 1. 问题陈述

工作台（`/workspaces/:id/files`）是全平台唯一的文件浏览/编辑界面，但下载能力只有
「单文件、入口隐蔽」：仅当编辑区读取失败（二进制/超 200KB）时出现「下载文件」直链
（`WorkbenchEditor.vue` → `GET /api/fs/download`）。文件夹完全无法下载，整包带走
（备份、交接、离线查看）只能逐个文件点。

缺的是**批量导出通道**：勾选若干文件/目录 → 服务端打包 zip → 浏览器原生下载。

## 2. 方案概述

工作台侧栏顶部（「刷新」旁）新增「下载」按钮，点击展开浮层：可勾选文件树（父子联动）
+ 「已选 N 项」+「打包下载」。确认后前端拼 GET 直链
`/api/fs/zip?workspace_id=…&path=…&path=…` 交给浏览器原生下载（与单文件下载同一先例：
`<a href>` 直链，鉴权靠同源 cookie）。

服务端在 `app/api/files.py` 新增 `GET /api/fs/zip`：判权走既有 `_root_of`（读面，被共享者
放行）；逐路径 `resolve_in_workspace` + `deploy.guard.is_secret_read` 守卫；递归收集时
双保险排除忽略名单与 `deploy/` 保留区；`zipfile` 写临时文件（线程池执行，不阻塞事件循环），
`FileResponse` 回传并在 background 清理临时文件。

### 接缝（测试靶心）

- **后端最高接缝** = `GET /api/fs/zip`：测试与既有 `tests/test_files_api.py` 同形
  （`client.get(..., params=[("path", "a"), ("path", "b")])` 后直接读 zip 内容断言 arcname）。
- **打包核心** 抽模块级函数 `build_zip(root, rels, dest)`（`app/api/files.py`）：接收已判权的
  工作区根与相对路径列表，抛 `HTTPException` 表达 400/403/404；端点只做判权、取名、临时文件、
  响应包装。函数可被端点测试与将来的复用点直接调用。
- **前端接缝** = 纯函数 `compactSelection(paths)` / `zipUrl(workspaceId, paths)`
  （`frontend/src/utils/fsNav.js`，与 `downloadUrl` 同文件同风格）+ 独立组件
  `WorkbenchDownload.vue`（按钮+浮层+勾选树，`components/workbench/`），组件只收集勾选并
  `emit('download', url)`，跳转由宿主 `WorkspaceWorkbench.vue` 执行——组件测试不打桩
  `window.location`。

## 3. 用户故事

- **US-01 入口与浮层**：工作台侧栏工具条在「刷新」旁新增「下载」按钮；点击展开浮层。
  浮层打开时拉取 `GET /api/fs/tree` 渲染可勾选树（父子联动，`checkable`），带加载态；
  拉取失败在浮层内给错误与重试，不弹全局错误。浮层就地渲染在工具条下方（自制浮层，
  不 teleport），深浅主题经工作台 CSS 变量天然一致。
- **US-02 勾选联动与压缩**：勾目录 = 整目录；父子全勾时父项也在选中集。发送前用
  `compactSelection` 压缩：去重 + 被祖先覆盖的子路径丢弃（勾了 `frontend` 又勾
  `frontend/src` 只发 `frontend`）。「已选 N 项」按压缩后的项数计。树重拉后把已不存在的
  路径从勾选集剔除；切换工作区清空勾选集。
- **US-03 触发器与文件名**：点「打包下载」→ `window.location.assign(zipUrl(...))` 原生下载，
  浮层随即关闭；同一次浮层里只触发一次（导出后需重开浮层再选，防连点重复下载）。下载文件名
  `工作区名-YYYYMMDD-HHmm.zip`（如 `点餐系统-20261201-1530.zip`，时间戳取服务器本地时区）；
  工作区名里
  `\ / : * ? " < > |` 与控制字符替换为 `_`，清洗后为空回退 `workspace-<id>`。
- **US-04 zip 内容**：勾选项按**工作区相对路径**（posix 分隔符）入包；目录递归全量收集
  （不受 `/fs/tree` 深度 8 / 每层 500 的显示截断影响——截断只决定「哪些路径可选作入口」，
  不决定选中目录的递归范围）；勾到的空目录在包内留目录条目（`xxx/`）。
- **US-05 排除口径（fail-closed 双保险）**：递归时跳过忽略名单目录
  （`workspace_ignore.IGNORE_DIRS` + `IGNORE_PATH_TAILS`）与 `deploy/**` 保留区；
  逐文件复检 `is_secret_read`。API 直连时：请求路径本身落在忽略名单（含其子路径）→ 404；
  `deploy/**` → 403（复用既有文案「deploy/ 由平台管理，凭据不可下载」）；越界/绝对路径
  → 400；不存在 → 404 且 detail 带路径。
- **US-06 缺失项不静默跳过**：任一路径校验失败整体拒绝（400/403/404），不产出缺文件的
  zip；用户刷新树重选。
- **US-07 权限**：所有者与被共享者（collaborator）都可导出，同「可浏览与下载」口径；
  `workspaceReadOnly` 不影响下载按钮。陌生人/不存在工作区 404（沿 `_root_of`）。
- **US-08 响应头**：`Content-Type: application/zip`、`Content-Disposition: attachment` +
  RFC 5987 中文名（沿 Starlette `filename=`）；**不做二次 gzip**——响应头带
  `Content-Encoding: identity`，Starlette 1.0 `GZipMiddleware` 见 Content-Encoding 已设即直通。
- **US-09 临时文件与清理**：`tempfile` 写包 → `FileResponse(background=删除)`；
  打包异常时临时文件当场清理并把异常映射为 4xx/500。`zipfile` 为同步 CPU/IO，端点经
  `run_in_threadpool` 执行，不阻塞事件循环。
- **US-10 空态与边界**：`path` 为空列表 → 422（FastAPI 缺省校验），前端 0 项时按钮禁用；
  空工作区树为空给禁用态；重复请求并发导出互不干扰（各自独立临时文件）。
- **US-11 API 接受整工作区**：`path=""` 解析为工作区根（沿 `resolve_in_workspace`），
  照常排除忽略名单与 `deploy/`；UI 不提供整根勾选入口（能力仅 API 面）。

## 4. 已定决策（拷问共识，不翻案）

| 决策点 | 结论 |
|---|---|
| 作用面 | 只做工作台整页；聊天右栏 FilePanel 不动 |
| 交互形态 | 「下载」按钮 → 下拉浮层：可勾选文件树 + 「打包下载（N）」 |
| 排除口径 | 跟随树可见性：忽略名单 + `deploy/` 不进包，后端 fail-closed 双保险 |
| zip 内路径 | 保留工作区相对路径（`frontend/src` → 包内 `frontend/src/...`） |
| 打包方式 | 服务端临时文件 + FileResponse，不限业务体积上限，发送后清理 |
| zip 命名 | `工作区名-YYYYMMDD-HHmm.zip` |
| 权限 | 所有者与被共享者都可导出（沿「可浏览与下载」） |
| 勾选树数据源 | `GET /api/fs/tree` 全树（既有深度 8 / 每层 500 截断即可选范围） |

规格综合时定的实现口径（非新访谈）：

- **空目录保留条目**；嵌套/重复选择前后端各压缩一次（前端 `compactSelection`，后端同判，
  防手拼请求产生重复 zip 条目）。
- **缺失项整体拒绝**，不做「跳过并在响应头声明」——无静默缺失的 zip。
- **可达性 vs 递归**：树截断只限制可选入口；选中目录后的递归无深度上限（否则勾个深目录
  会静默丢深文件）。忽略名单与 `deploy/` 是唯一递归排除项。
- **符号链接**：递归中逐项 `resolve()`，逃出工作区根的子项跳过（fail-closed，含 Windows
  junction）；包内不出现工作区外内容。
- **不改 `main.py` 的 GZipMiddleware**：zip 直通靠响应头 identity，中间件代码零改动。
- **树 key 归一为 posix**：`/fs/tree` 在 Windows 出反斜杠路径（`str(Path)`），前端建 key 时
  统一 `\` → `/`，避免 URL 参数与 arcname 分隔符不一致。
- **导出磁盘现状**：不管工作台未保存的脏页签。

## 5. 测试决策

| 接缝 | 测试 | 覆盖 |
|---|---|---|
| `build_zip` / `/api/fs/zip` | `tests/test_files_api.py` 扩展 | US-04/05/06/07/08/09/10/11：目录递归+独立文件 arcname；空目录条目；嵌套选择去重；忽略名单与 `deploy/` 排除（含"树里看得见但深于 8 层"的文件仍入包）；直连忽略名单 404 / deploy 403 / 越界 400 / 缺失 404；中文与特殊字符工作区名的 Content-Disposition（RFC 5987）；`Accept-Encoding: gzip` 下响应头仍为 identity；临时文件在响应后删除 |
| 访问矩阵 | `tests/test_app_access.py::_workspace_rows` 增行 | US-07：`/api/fs/zip` owner 200 / collaborator 200 / stranger 404 |
| 纯函数 | `frontend/src/utils/fsNav.test.js` 扩展 | US-02/03：`compactSelection`（嵌套/重复/空）；`zipUrl` 重复 `path` 参数与中文编码 |
| 组件 | 新建 `frontend/src/components/workbench/WorkbenchDownload.test.js` | US-01/02/10：桩 `../api` 的 tree → 打开浮层渲染树、勾选计数、0 项禁用、点打包 `emit('download')` 带正确 URL |

完成定义：pytest 全量**串行**绿（共享测试库并发会死锁）＋ vitest `--maxWorkers=4` 绿 ＋
浏览器实测：工作台勾 1 目录 + 1 文件 → 下载 zip 解压核对路径与排除项。

手工矩阵：中文工作区名；文件名含空格/中文/特殊字符；含 `uploads` 大文件的包；
共享只读账号导出；空工作区按钮禁用；深于 8 层的目录勾选后深文件入包。

## 6. 明确不做

- 聊天右栏 FilePanel 的勾选导出
- 打包进度条、取消打包、断点续传、服务端任务化/下载令牌
- 单文件下载的新 UI 入口（编辑区错误态已有；树内不加菜单）
- `.gitignore` 解析（只认平台忽略名单）；忽略名单可配置
- zip 加密/分卷/压缩级别配置；单包体积上限（沿「磁盘占用不设防」既有取舍）
- 导出审计/历史记录；勾选状态跨会话持久化
- 导出工作台未保存草稿

## 7. 补充说明

- **GZip 中间件**：`main.py` 注释「全仓无 SSE/StreamingResponse」在本票后依然成立
  （FileResponse 非 StreamingResponse；且 identity 头直通，不触发流式压缩缓冲）。
- **`/fs/tree` 平台截断**（depth 8 / 每层 500）是可勾选范围的天然上限；导出整包想覆盖
  全部内容时应在树里勾顶层目录（递归不受截断限制，见 §4）。
- **临时目录**在系统 temp（`tempfile.gettempdir()`），打包机磁盘占用峰值 ≈ 包体积；
  与 web_download（ADR-0054）「磁盘占用不设防」同口径。
- **URL 长度**：每个勾选项一个 `path` 参数；选目录即一项，实际远低于浏览器 URL 上限。
- **术语与边界**：本能力叫「工作区打包下载」，与部署节「打包」（build-output）严禁互称
  （CONTEXT.md 已钉）。
