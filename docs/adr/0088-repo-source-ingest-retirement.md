# 0088 仓库源码摄入下线：删除构建期快照通道，出站守卫留在原地

> **编号说明**：本篇原占 `0077`（2026-12-08 写），与 master 上**同日**合入的 ADR-0077「导入应用的数据库
> 按引擎分层」（提交 `966a332`，2026-12-08 17:12）撞号——两支各自按当时的最大号取号，谁都没错，
> 但只有本篇还没提交，所以改它成本最低。2026-12-10 整支改号 0077 → 0088，除本横幅外正文一字未改，
> 引用同步更新（0051 / 0054 的下线横幅、两份 spec、一份 plan、CONTEXT、两处代码注释、两个测试文件）。
> 取 0088 而不是 0083：`feature/generic-project-import` 那支已占 0083–0087，取 0088 后
> **截至 2026-12-10 无论哪一支先合回 master 都不撞**（此后若再有分支取号，仍要先看三支的最大号）。

- 状态：Accepted
- 日期：2026-12-08
- 取代：ADR-0051（整篇下线，不是局部改判）
- 关联：ADR-0053 / ADR-0054（对话期 `web_fetch` 与资源下载是另一条通道，本票零改动）、
  ADR-0056（沙箱出网过滤仍共用 `app/source/guard.py` 的 `is_internal_ip`）、
  `docs/specs/2026-09-26-user-skills.md` §5（守卫判据的来处）、
  CONTEXT「仓库源码摄入」术语节（随本票作废）

## 背景

ADR-0051 建的是「建应用时粘一个公开 Gitee 仓库地址，平台在构建期把文本抓成快照烘进产物，
站点从 `/source/` 读」。这条能力落地后一直挂在向导第三步，是可选字段。现在决定不要它了。

拍板的三条：连代码一起删干净、存量快照不动、文档同步改。

要写清的是删除的**边界**，因为这条通道当年是踩着共享件建起来的：SSRF 判据在 ADR-0051 决策 4
里从技能通道下沉成 `app/source/guard.py`，之后又被 ADR-0056 的沙箱出网过滤复用。
所以「取消仓库地址功能」不等于「删掉 `app/source/` 这个包」。

## 决策

1. **删除摄入与落盘全链**：`app/source/{ingest,hosting,materialize}.py` 三个模块整体删除；
   `POST /api/apps` 的 `source` 字段与 `SourceIn` 模型删除；`create_app_project` 的 `source` 参数
   与 `compose_with_source` 分支删除。`app_project.origin` 的取值由此只剩 `store:<release_id>`。
   落地：`app/api/apps.py`、`app/services/app_service.py`。
2. **前端入口一并撤**：向导第三步的「仓库地址」「子目录」两个表单项、`form.sourceUrl` /
   `form.sourceSubpath`、`frontend/src/utils/appSource.js` 全删。载荷组装不必留库——
   它唯一的调用点就是这个向导。
3. **`app/source/guard.py` 原地保留，包名也不改**：它现在是技能安装（`app/skills/installer.py`）
   与沙箱出网过滤（`app/agent/sandbox_egress.py`）共用的出站判据，与本次下线的通道无关。
   守卫的**行为一字未改**：SSRF 网段判定、URL 内嵌凭证拒收（终审 F1）、裸 `ValueError` 收口
   （终审 F2）、逐跳重定向预检、流式限量全部原样，`tests/test_source_guard.py` 仍钉着。
   改名会牵动五处 import 行（`installer.py` 两行、`sandbox_egress.py` 一行、两份测试各一行）与一份
   测试文件名，收益只是行文好看，不在本票范围。
4. **存量快照与历史行不清理**：已烘进应用工作区的 `frontend/public/source/` 是构建期落盘的静态文件，
   删功能不影响已发布站点继续读它；`origin = 'repo:gitee'` 的历史行也保留。不提供批量清理脚本——
   那是对用户工程的批量删除，风险与「取消一个入口」这个诉求不成比例。
5. **技能通道与对话期抓取不受影响**：`installer.parse_github_url` 仍是 GitHub-only 找 `SKILL.md`。
   ADR-0051 那篇「与技能通道那份『明确不做』不冲突」的辨析随 0051 一起成为历史，
   `docs/specs/2026-09-26-user-skills.md` §7 那条「非 GitHub 托管的仓库扫描不做」至今为真。

## 备选方案

- **只摘前端入口，后端能力留着**：恢复最便宜，但 `POST /api/apps` 仍收 `source`、
  仍会在建应用之前发几百次出网请求。一个界面上进不去、只能靠直接调 API 触发的出网面，
  正是安全评审最难发现的那类。被否决。
- **前端与 API 字段删、`app/source/` 三个模块留作库代码**：留下没有调用方的死代码，而它们的注释
  整片在讲一条已经不通的链路——后人会照死代码找活路径。被否决。
- **顺手把 `guard.py` 迁出 `app/source/`**：见决策 3，与本次下线无关，另票再做。

## 后果

- **向导少两个可选字段**：`docs/user-manual.md` 第三步表格与「仓库源码摄入」小节同步删除。
  ADR-0051、`docs/specs/2026-11-17-repo-source-ingest.md`、
  `docs/superpowers/plans/2026-11-17-repo-source-ingest.md` 三处只加下线横幅，
  正文作为建造记录保留、不改写。
- **`/source/**` 这条读路径不再由平台产出**：不改 vite/nginx 配置、不删静态托管——它本来就只是
  `public/` 目录直出的既有机制。存量应用继续可读，新应用不再有该目录。
- **`origin` 少一个取值**：列与迁移都不动，运维排查时历史行仍指得回这条通道。
- **建应用请求里不再有串行下载**：ADR-0051「后果」里那条「最多 400 次 raw 请求 / 120 秒墙钟预算」
  的已知代价随之消失。这是删除得到的收益，不需要为它设计替代。
- **真要恢复时得重立一票**：本票删的是实现，不是 ADR-0051 里那些边界裁定（构建期 vs 运行时、
  匿名 vs token、Gitee vs GitHub、快照 vs 同步）。恢复前先读 0051 再读本篇。
