# 规格：应用共享扩权——被共享者协作会话、写面与直发

日期：2026-12-29
上游决策：[ADR-0102](../adr/0102-sharing-collaborator-full-access-and-own-sessions.md)（同时取代 ADR-0049 决定 2 与整篇 ADR-0050）
术语：[CONTEXT.md](../../CONTEXT.md)「应用共享 / 独立会话 / 旁观 / 按发言者解析 / 共享管理 / 发布申请（已退役）」
取代范围：本文取代 `docs/specs/2026-11-16-app-sharing.md` 中 §2.2 权限矩阵、§2.3 发布审批、§2.4 只读旁观、§5.2 发布申请接口及冲突用户故事。

## 1. 问题陈述

共享当前落成「只读围观 + 审批后发布」（ADR-0049 / ADR-0050）：

- 被共享者能看应用信息、起停 dev 预览、旁观所有者会话、只读工程文件与 DB 只读查询、启停 prod；
  但会话写面（新建/改名/切模型/删会话）一律 `_require_owner` 403（`app/api/sessions.py`），
  WS 连入被共享者直接进 `_watch_only` 只收下行（`app/api/ws.py`）；工作台保存、DB 写、sqlchange
  apply、重建 dev、记忆面板、附件上传均仅所有者。
- 发布新版本只能「申请发布 → 所有者批准即执行」（ADR-0050）；回滚、上架商店/升级、小程序、
  移动端图标仍仅所有者。
- 共享工作区里的聊天页应用操作条整组不渲染（`ChatAppActions` 只从「我的应用」反查）；
  「打开工程目录」只给所有者。

实际使用中协作方无法自己开新会话让 Agent 改代码，也改不了工程文件、写不了库、不能自己发布，
每一步都要所有者代劳或点头，共享退化为只读围观。需求要把共享后的应用升级为可协作：
能新增会话、能预览、能发布应用（用户原话「发布预览和发布应用」中「发布预览」经澄清 =
补齐共享工作区聊天页的应用操作条）。

## 2. 方案概述

- **扩权为协作者，单角色统一权限**：被共享者除「删除应用（含商店卸载）、重命名、共享管理、
  重新打开工程目录、删除工作区」仍仅所有者外，与所有者同等：各聊各的独立会话、工作台编辑
  保存与源码回滚、DB 写/DDL、sqlchange apply、重建 dev 库、记忆面板与附件上传、预览、直接
  发布新版本、回滚、上架商店/商店升级/解绑、小程序、移动端图标、组件配置、IM 群绑定、
  prod 日志与部署 WS 帧。
- **独立会话按创建者归属**：`chat_session` 新增创建人列；被共享者新建的会话归创建者，
  其他被共享者不可见（404/列表不出现）；所有者始终可见并可续聊、删除；被共享者只对所有者
  会话维持只读旁观。撤销共享立即断开连接并取消该用户触发的运行中 run，会话与产物留在所有者侧。
- **取消发布审批**：被共享者直接「发布新版本」，复用所有者同一发布闸门与 PublishModal；
  `app_publish_request` 审批链退役，存量 pending 置 cancelled 留档，表与历史行不删。
- **按发言者解析**：每轮 run 的模型配置/额度、技能、embedding 按本轮发言账号解析；工作区记忆
  按工作区共享、所有参与者共用。应用身份（预览工具、DB 凭据等）仍按应用/工作区解析。
- **多人同时在线**：同一会话的全权参与者都收下行事件（hub 单 emit 槽扩为多播）；发言串行照旧
  （运行中再发为插话/排队），停止与待答卡谁先响应算谁的。

### 2.1 接缝（深模块）

判权与身份解析集中在既有接缝上，不新立第二套：

1. **工作区级判权**：沿用 `app_service.workspace_role` / `get_app_for_user` / `require_owner` 单点。
   `require_owner` 只留给仍仅所有者的动作；其余原 owner 门禁的端点降级为「可见即可」——
   不可见仍 404（`workspace_role`/`get_app_for_user` 返回 None 时），可见即可执行。
2. **会话级判权（新）**：新增单一入口 `app_service.session_access(sf, session_id, user_id)
   -> "full" | "watch" | None`。`full` = 所有者或会话创建者；`watch` = 被共享者看所有者会话
   （含历史 NULL 创建人与 IM 会话）；其他被共享者的会话与不可见会话一律 `None`（404）。
   会话/消息/变更/附件/截图 REST 与 `/ws/chat/{session_id}` 全部走它，不再各自拼 SQL。
3. **发言身份**：`deliver_user_message` / `run_session_task` / `config_getter_for` /
   `resolve_model` / `AgentRunner` 增加发言账号参数；WS 传当前连接 actor，IM 传工作区所有者
   （IM 保持现状）。技能（`user_skill`）与 embedding 同账号解析；记忆存储仍挂 workspace。
4. **hub 多播**：`ChatHub` 的单 emit 槽改为按会话登记的连接集合（每条连接带 session_id /
   workspace_id / user_id / close 元数据，覆盖全权参与者与旁观者）；`emit_event` 向集合全部扇出；
   撤销共享按 (workspace_id, user_id) 关闭该用户全部连接并取消其发言的 run。
5. **前端会话权限**：会话列表与详情由服务端下发 `access`（`full` / `watch`）；ChatView、
   ChatMessages、SessionStart、SideBar 的会话级裁剪只看它，不再用 `currentWorkspaceRole`。
   工作区级裁剪（打开工程目录、删除工作区等）仍看 `workspaceRole`。
6. **发布链复用**：被共享者直发复用 `POST /api/apps/{id}/publish` 与 `_publish_gates`、
   PublishModal 与部署 WS；不新建平行发布路径。

### 2.2 数据与接口契约

- **迁移**：新 changelog 文件幂等新增 `chat_session.created_by BIGINT REFERENCES actor(id)`
  （可空；不 backfill，历史会话与 IM 会话保持 NULL = 所有者会话），建议索引
  `(workspace_id, created_by)`。同文件一条 `UPDATE app_publish_request SET status='cancelled'
  WHERE status='pending'`（存量待审作废；禁 DELETE/TRUNCATE/DROP 以过出包审计）。表保留不删。
- **建会话**：`POST /api/sessions` 对所有者与被共享者开放，`created_by = 当前账号 id`。
- **会话可见性**：
  - 所有者：工作区内全部会话（`full`）。
  - 被共享者：`created_by = 自己` 的会话（`full`）∪ 所有者会话（`created_by IS NULL OR
    created_by = workspace.owner_user_id`，`watch`）；其他被共享者创建的会话列表不出现、
    直取 404。
  - 陌生人：400/404 口径不变（不可见即 404）。
- **会话接口**：
  - `GET /api/sessions`（按 workspace）与 `GET /api/sessions/batch`：按上述可见性过滤，每行带
    `access`（`full`|`watch`）与 `created_by`（整数或 null）；`GET /api/sessions/{id}` 详情同样带
    `access`。
  - `PATCH /{id}`（改名）、`PATCH /{id}/model`（切模型）、`DELETE /{id}`（删会话）：要求
    `access == full`；`watch` → 403（看会话只读），`None` → 404。
  - 消息/变更记录/截图读取：`access ∈ {full, watch}` 放行。
  - 附件：读取 `access ∈ {full, watch}`；上传 `access == full`（旁观会话不能上传）。
  - `GET /api/sessions/live-status`：按可见性集合同口径过滤（被共享者看不到其他被共享者的会话）。
  - 删除会话时附件目录清理要覆盖**所有上传者**目录（`users/{uid}/chat_uploads/{session_id}`
    多个 uid 均清，不能只清删除者自己的）。
- **WS `/ws/chat/{session_id}`**：`full` → 全权参与者（发言/停止/压缩/待答/确认）；`watch` →
  只读旁观（沿用现有只读语气，上行回「共享旁观为只读」）；`None` → 4404。全权参与者可多条并存，
  连入补发（status/subrun/挂起卡）只发给新连入连接，不向其他在线连接重复广播。
- **按发言者解析**：模型配置解析顺序 = 会话绑定且在发言者名下的 `model_config` →
  发言者的默认 chat 档案 → 发言者视角的全局 `llm.*`；技能清单与技能母本根、记忆 embedding
  的读写/召回均按发言账号解析；IM 路径发言身份 = 工作区所有者（行为不变）。
- **记忆 API**：`/api/workspaces/{id}/memory` 归属闸由「仅工作区所有者」改为
  `workspace_role != None`（所有者与被共享者均可读写；陌生人仍 404；创始人 bypass 不变）。
- **无 approval 字段**：`GET /api/apps` 去掉 `pending_publish`；`GET /api/apps/shared` 去掉
  `publish_request` / `pending_publish`；`/publish-requests*` 路由整体删除（请求落 404/405：未命中 API 路由，非 GET 由 SPA mount 回 405）。

## 3. 权限矩阵（新）

| 能力 | 所有者 | 被共享者 |
| --- | --- | --- |
| 应用列表 / 详情 / 地址投影 / 指标 / 审计 | 自己的全部 | 共享给自己的（共享给我区块） |
| 新建/改名/删除自己的独立会话、切模型、压缩、停止、附件上传 | ✓ | ✓（自有会话）；所有者会话只读旁观 |
| 工作台编辑保存 / 源码回滚 / 文件浏览下载 | ✓ | ✓ |
| DB 表结构、数据浏览、SQL 执行（含写/DDL/批量） | ✓ | ✓（写操作照常写审计，actor=本人） |
| sqlchange apply / scaffold-backfill / 重建 dev 库 | ✓ | ✓ |
| 工作区记忆面板与详情（含读写） | ✓ | ✓ |
| dev / prod 启停、重启、日志（dev+prod）与部署 WS 全量帧 | ✓ | ✓ |
| 发布新版本 | 直接发布 | 直接发布（同一套 `_publish_gates`） |
| 回滚 / 删除发布记录 | ✓ | ✓ |
| 上架商店 / 商店升级 / 商店 fork / 解绑 / 查看绑定 | ✓ | ✓ |
| 移动端：地址/APK 重打/图标覆盖与重置/小程序凭据·预览码·上传 | ✓ | ✓ |
| 外部组件配置读写 / IM 群绑定增删查 | ✓ | ✓ |
| 共享管理（成员列表、增删成员） | ✓ | ✗（只有退出共享） |
| 重命名应用 / 删除应用（含商店卸载 `DELETE /api/store/link/{app_id}`） | ✓ | ✗（403） |
| 删除工作区 `DELETE /api/workspaces/{id}` | ✓ | ✗（403） |
| 打开工程目录 `POST /api/fs/open-folder` | ✓ | ✗（403；前端不对被共享者渲染入口） |
| 撤销共享 / 主动退出 | ✓ | ✓（主动退出） |

## 4. 用户故事

### A. 会话与聊天

- **US-01 被共享者新建会话**：左栏「共享给我」分组组头出现 `＋`（与自有分组同形，点击
  `stop` 不触折叠）；点击后 `POST /api/sessions` 成功建会话并打开；`created_by` = 当前账号；
  聊天页输入区渲染，发送消息可驱动 Agent 运行；新会话出现在创建者与所有者的列表里，
  其他被共享者看不到。
- **US-02 会话可见性与访问字段**：被共享者的左栏与 `GET /api/sessions` 只出现「自己的会话
  （`access=full`）+ 所有者会话（`access=watch`）」，不出现其他被共享者的会话；直取他人会话
  的详情/消息/变更/附件/截图/WS → 404（WS 为 4404）；所有者看到工作区全部会话且均为
  `full`（含每个被共享者创建的）；列表（含 `/batch`）与详情响应带 `access` 与 `created_by`。
- **US-03 会话操作权**：被共享者对自己的会话可改名、切模型（只能绑自己的模型档案）、
  删除、压缩、停止、上传附件；对所有者会话只读旁观：写端点 403、WS 上行被拒（「共享旁观
  为只读」）、输入区不渲染。所有者对所有会话全权（含续聊被共享者会话与删除）。
- **US-04 多人同时在线**：所有者与创建者同时连接同一会话时，两边都持续收到全部下行事件；
  任一方发言按既有串行规则生效（运行中再发 = 插话/排队，照旧）；任一方点「停止」即触发
  `hub.cancel`，双方都收到终态 status；待答卡/确认卡双方都可见，任一方先响应生效，另一方
  不产生第二份答案/确认（挂起已清且不在跑时收到 `interaction_expired` 收口）；连入补发
  （status/subrun/挂起卡）只发给新连入连接，不向其他在线连接重复广播。
- **US-05 按发言者解析**：被共享者发言时用其自己的模型配置/默认模型/技能清单/embedding；
  所有者续聊协作者会话时用所有者自己的；会话绑定的 `model_config` 仅在其所属账号发言时生效，
  其他发言者回落自己的默认；无个人档案按既有回落（默认 → 全局 `llm.*`；embedding 无档案则
  该次向量为 NULL / 召回降级关键词）。IM 路径发言身份 = 工作区所有者（行为不变）。
- **US-06 工作区记忆共享**：被共享者可见可写右栏「记忆」页签与
  `/api/workspaces/{id}/memory`（列表/新增/更新/删除），与所有者共用同一套工作区记忆；
  Agent 的写入与召回对所有参与者生效；陌生人仍 404。
- **US-07 撤销共享**：所有者移除成员或被共享者退出后，该用户在此应用的全部 WS 连接
  （全权与旁观）立即收到 `share_revoked` 并以 4404 关闭；该用户在此工作区触发的运行中 run
  被取消（末态为取消）；其会话与文件产物留在所有者侧且所有者可续聊；重新共享后其历史
  独立会话恢复可见（授权行删除不动会话/文件/发布记录）。
- **US-08 历史与 IM 会话**：`created_by IS NULL` 的历史会话与 IM 会话（owner 私聊/群任务/
  群问答）视为所有者会话——所有者 `full`，被共享者 `watch`；IM 群内只读问答规则不变。

### B. 写面与观测

- **US-09 工作台与文件**：被共享者可在工作台编辑保存文件（`PUT /api/files/save` 成功并进
  版本线）、执行源码回滚（`POST /api/fs/git/revert` 成功）；`deploy/` 与 `app.json` 平台
  保护、`deploy/` 凭据围栏不因共享放宽；`POST /api/fs/open-folder` 对被共享者仍 403，
  前端不渲染入口。
- **US-10 DB 写**：被共享者可执行任意 SQL 与批量（含 INSERT/UPDATE/DDL），原「仅 SELECT」
  限制移除；每次写仍写 `db_operation_log`，`actor_user_id` = 当前账号；陌生人仍 404。
- **US-11 迁移与 dev 重置**：被共享者可 `POST /api/apps/{id}/sqlchange/apply`、
  `POST /api/apps/{id}/sqlchange/scaffold-backfill`、`POST /api/apps/{id}/dev/reset`
  （202 受理，进度走既有日志/WS），与所有者同表现。
- **US-12 分发与管理面**：被共享者可操作移动端图标上传/重置、APK 重打、小程序绑定/解绑/
  预览码/上传、外部组件配置 PUT、IM 群绑定增删查、发布回滚、删除发布记录、上架商店、
  商店升级/fork/解绑/查看绑定，以及读取 prod 运行日志与订阅部署 WS 的 prod 帧
  （`logs` 响应 `envs` 返回 `["dev","prod"]`）。
- **US-13 仍仅所有者**：重命名应用、删除应用（含商店卸载 `DELETE /api/store/link/{app_id}`）、
  删除工作区、共享管理（列/加/移除成员）、打开工程目录 → 被共享者 403，陌生人 404；
  共享卡片 ☰ 仍只有「退出共享」，无共享管理/重命名/删除入口。

### C. 发布

- **US-14 直接发布**：被共享者从共享卡片 prod 环境胶囊、聊天页应用操作条或更多菜单点
  「发布」→ 打开 PublishModal → `POST /api/apps/{id}/publish` 返回 202；发布闸门
  （任务互斥、publishing 并发闸、chat_active 强制确认、同步预检、破坏性结构变更确认）与
  所有者发布完全同源；回滚同样可用。
- **US-15 审批链退役**：`/api/apps/{id}/publish-requests*` 全部下线（请求 404/405）；
  `GET /api/apps` 与 `GET /api/apps/shared` 不再返回 `publish_request` / `pending_publish`；
  共享管理弹框只剩成员管理（无待审申请、批准、驳回区块）；所有者卡片右上角待审红点消失；
  卡片上「申请发布/待审批/撤回申请/重新申请/驳回理由」UI 全部删除；存量 pending 申请由迁移
  置 `cancelled` 留档。
- **US-16 聊天页应用操作条**：在共享工作区选中有应用的会话时，`ChatAppActions` 正常渲染
  （与自有应用同形：启动/重启预览、打开预览、打开生产、更多菜单的数据库操作、重建 dev 库、
  发布新版本、发布记录、资源监控、移动端、预览日志），每个动作按新权限可用；发布后的
  进度弹窗/轮询能收到 prod 事件（依赖 US-12 的 WS）。

### D. 前端呈现

- **US-17 会话页按 access 渲染**：`access=full` → 正常 ChatInput（发送/停止/压缩/切模型/
  附件/引用 @）与正常 SessionStart 示例卡；`access=watch` → 沿用现有只读旁观条
  「共享旁观 · 只读（等待所有者操作）」、只读待答卡、SessionStart 显示「等待所有者开始对话」。
- **US-18 左栏**：共享分组组头有 `＋` 新建会话；会话行删除图标仅在 `access=full` 时渲染
  （所有者看全部都可删；被共享者只删自己的）；会话列表按服务端过滤结果渲染。
- **US-19 应用页共享卡片**：动作与新权限一致（prod 胶囊直接「发布」、发布到商店/升级入口、
  工作台可编辑、DB 可写、移动端全功能、发布历史可回滚/删记录）；共享卡片 ☰ 仍仅「退出共享」；
  页头统计仍只算自有应用。
- **US-20 其他前端只读裁剪**：DbAdminView 去掉「共享只读」横幅与禁写；MobileModal 去掉
  被共享者只读提示并显示全部操作；PublishHistory 对被共享者显示回滚/删记录；
  WorkspaceFilesView/WorkspaceWorkbench 对被共享者不再只读（仅隐藏「打开工程目录」）；
  FilePanel 对被共享者显示记忆页签与引用 `@` 菜单（旁观会话隐藏引用 `@`），
  「打开文件夹」仍仅所有者。

## 5. 已定决策

grill 已拍板（ADR-0102）：

1. **会话形态**：各聊各的独立会话——被共享者在共享工作区新建自己的会话，Agent 照常改共享工程文件。
2. **归属与可见性**：会话归创建者；其他被共享者不可见；所有者始终可见、可续聊、可删除。
   被共享者对自有会话全权，对所有者会话维持旁观只读。
3. **写面**：全部开放——工作台编辑保存与源码回滚、DB 写/DDL、sqlchange apply、重建 dev 库、
   记忆面板、附件上传。
4. **发布**：取消审批，被共享者直接发布新版本；存量待审申请作废留档。
5. **权限边界**：仅删除应用（含商店卸载）、重命名、共享管理、打开工程目录仍仅所有者；
   回滚、上架商店/商店升级/fork/解绑、小程序、移动端图标、组件配置、IM 群绑定等开放。
6. **权限模型**：仍单角色统一权限，不按人勾选、不分档。
7. **模型/技能/记忆**：模型配置与额度、技能、embedding 按本轮发言者解析；工作区记忆共用。
8. **「发布预览」**：补齐共享工作区聊天页的应用操作条（预览/发布等）。
9. **多人同时在线**：都收下行事件（单 emit 槽扩为多播）；发言串行照旧，停止与待答卡先响应者生效。
10. **撤销共享**：立即断开（`share_revoked` + 4404）并取消正在运行的 run；会话与产物留在所有者侧。

实现口径（共识汇总中已列明可否决，本规格采用）：

- `created_by IS NULL` 的历史会话与 IM 会话视为所有者会话。
- 非所有者访问他人独立会话按 404 隐藏存在性。
- 应用身份（预览工具、DB 凭据等）仍按应用/工作区解析，仅模型/技能/embedding 按发言者。
- 附件目录清理覆盖所有参与者的上传目录。
- `app_publish_request` 表与历史行留档不删，不写 DELETE/DROP（出包审计）。
- 商店解绑（unlink）开放；商店卸载（uninstall）与删除应用同档仅所有者。

## 6. 测试决策

### 6.1 后端接缝与用例

1. **权限矩阵** `tests/test_app_sharing.py`：
   - `FENCED` 缩到仍仅所有者：`PATCH /apps/{id}`、`DELETE /apps/{id}`、共享管理三端点、
     `POST /fs/open-folder`、`DELETE /workspaces/{id}`、`DELETE /store/link/{app_id}`
     （保持「被共享者 403、陌生人 404」）；`share/leave` 保持仅被共享者正向用例。
   - 原 `FENCED` 移出的端点补正向断言（被共享者 2xx）：`publish`、`rollback`、`dev/reset`、
     `sqlchange/apply`、`scaffold-backfill`、`records/{rid}` DELETE、`release`、`mobile/icon`、
     小程序四端点、`logs/prod`、部署 WS prod 帧。
   - 删除 `test_publish_request_*`（申请/驳回/批准/撤回/单 pending）；换成「被共享者直接
     `POST /publish` 202」「`/publish-requests*` 404/405」「列表无 `publish_request`/`pending_publish`」。
   - `test_collaborator_reads_chat_history_but_cannot_write` 改为两面：对所有者会话仍写 403
     （watch），对自己的新会话可写（full，含改名/切模型/删除/附件上传）。
2. **会话级判权单点** `tests/test_sessions.py` 或新 `tests/test_session_access.py`：
   - 角色 × 端点矩阵：所有者 / 创建者 / 其他被共享者 / 陌生人 × 详情·messages·file-changes·
     附件读·截图 / PATCH 改名·model·DELETE / POST 附件 / 建会话。
   - 过滤：`GET /api/sessions`、`/batch`、`/live-status` 对被共享者只返回自己 + 所有者会话，
     带 `access` 与 `created_by`；对所有者返回全部。
   - 删除会话清理多个上传者（多 uid）的附件目录。
3. **WS 与多播** `tests/test_ws.py`（或共享协作新用例 + `hub` 单测）：
   - 被共享者在自有会话的连接为全权：`user_message`、`cancel`、`ask_submit`、`confirm`
     正常生效，不再回「共享旁观为只读」；在所有者会话上仍旁观只读（上行被拒、只收下行）。
   - 多连接并存：所有者与创建者同会话都收到事件、互不覆盖；先答者生效，后到者在挂起已清且
     不在跑时收 `interaction_expired`；连入补发只发新连接；任一全权方 `cancel` 双方收到终态。
   - 撤销共享：全权与旁观连接都收 `share_revoked` 并 4404；被撤销用户触发的 running run 被
     cancel（`hub.cancel`/末态 cancelled）；他人 run 不受影响；会话留在所有者侧。
4. **按发言者解析** `tests/test_session_run.py`、`tests/test_agent_loop.py`、
   `tests/test_agent_subruns.py`（模型解析相关单测）：
   - `config_getter_for` / `resolve_model` 用发言账号：会话绑定档案仅在所属账号发言时生效，
     否则回落发言者默认/全局；技能注入与母本根按发言者；子 run 沿用同一发言者；
     IM 路径（不传发言者）回落工作区所有者。
   - 记忆 embedding 读写/召回按发言账号解析（替身断言传入 uid）；无档案降级不变。
5. **端点翻转**：
   - `tests/test_files_api.py`：被共享者 save/revert 成功；open-folder 仍 403；保护路径不变。
   - `tests/test_db_admin.py`：被共享者写/DDL/批量成功且审计 actor=本人；删「共享只读」断言。
   - `tests/test_memory_api.py`：被共享者 CRUD 成功，陌生人 404。
   - runtime logs / deploy ws（`tests/test_dev_logs.py` 与 `test_app_sharing.py` 内）：
     被共享者 `logs/prod` 200、`envs=["dev","prod"]`、WS 收 prod 帧。
   - store 相关：上架/升级/fork/解绑被共享者可用，卸载仍 403。
   - 迁移：新 changelog 幂等、无 DELETE/DROP、存量 pending 置 cancelled。
6. **前端**（Vitest）：
   - `ChatView.test.js`、`SessionStart.test.js`、`ChatMessages.test.js`：按 `access` 渲染
     full/watch 两态；被共享者自有会话不再只读。
   - `SideBar.test.js`：共享分组 `＋` 新建会话；删除图标仅 `full`；列表来自服务端过滤。
   - `AppsView.test.js`：共享卡片直接「发布」、无申请/待审/驳回 UI；共享管理弹框无审批区块；
     发布到商店/升级入口出现在共享卡片；页头统计不含共享应用。
   - `ChatAppActions.test.js`：共享工作区可解析 app 并渲染操作条，发布/重建 dev/日志等可用。
   - `MobileModal.test.js`、`PublishHistory.test.js`、`WorkspaceFilesView.test.js`、
     `WorkspaceWorkbench.test.js`、`FilePanel.test.js`、`DbAdminView.test.js`：移除被共享者
     只读断言、补已开放正向断言；保留「打开工程目录仅所有者」。

### 6.2 完成定义

- 旧契约测试按新权限矩阵改写（仅删除审批链相关用例），新增会话级判权矩阵、多播 WS、发言者
  解析、撤销取消等用例。
- 后端全量 `pytest`（串行）与前端 `vitest run --maxWorkers=4` 全绿；前端 build 通过。
- 浏览器走查（至少一条金路径）：被共享者新建会话并驱动 Agent 改文件 → 所有者看到同一会话并
  续聊 → 被共享者直接发布成功 → 撤销共享后连接断开、运行中 run 被取消。

## 7. 明确不做

- **多人共聊同一会话**：每人独立会话、他人会话不可见；只有所有者能续聊协作者会话。
- **消息级发送人归属/展示**：`message` / `file_change` 不加 author 列、不展示昵称头像；
  谁发言/谁停止只体现在连接与执行归属上。
- **按人勾选权限 / 可协作与只读两档 / 共享转授**：仍单角色统一权限。
- **「发布到预览环境/预览版本」新流程**：用户原话「发布预览」已澄清为补齐聊天页工具栏。
- **审批历史 UI / 通知中心**：发布审批已退役，历史行只留库不展示。
- **放开删除应用、重命名、共享管理、打开工程目录、删除工作区、商店卸载**。
- **IM 群内只读问答规则与工具面（ADR-0094）**、商店安装申请/审批流（`release_application`）不动。
- **历史会话 `created_by` 回填**：不 backfill；NULL 即所有者会话。

## 8. 补充说明

- **安全边界不变**：`deploy/` 凭据围栏（`app/deploy/guard.is_secret_read` / `is_protected`）、
  账号级模型密钥隔离（模型档案只被所属账号解析，API key 不下发前端）、发布闸门
  （`_publish_gates`：任务互斥 → publishing 并发闸 → chat_active 确认 → 同步预检 → 破坏性
  结构变更确认）、DB 操作审计（`db_operation_log.actor_user_id` = 当前操作账号）继续生效。
- **附件目录**：存储路径 `users/{uid}/chat_uploads/{session_id}/{file}`。多人续聊同一会话时
  上传物按上传者分散在多个 uid 目录；删除会话必须按 `message_attachment.storage_path` 收集
  全部 uid 一并清理（现 `remove_session_dir(uid, session_id)` 只清删除者自己，需改）。
- **embedding 混用**：工作区记忆共用一张表与一列 vector；各参与者若配置不同 embedding 模型，
  行向量与查询向量可能不同源（维度仍受既有 provider 约束），召回质量取决于各自配置；
  无档案按既有降级（写入 NULL / 召回关键词）。已接受。
- **记忆归属闸**：`memory_service.require_workspace` 的归属判定改为工作区可见性
  （`workspace_role != None`，创始人 bypass 保持）；判权仍挂 router 级依赖，不散到 handler。
- **列表查询**：会话列表/批量/实时状态用一条 SQL 按 `created_by`/工作区所有者派生可见性与
  `access`，不逐行调 `session_access` 造成 N+1。
- **前端角色字段**：`currentWorkspaceRole` 继续用于工作区级动作（打开工程目录隐藏、
  删除工作区等）；会话级一律看服务端下发的 `access`，详情未返回前沿用现有加载顺序，
  返回后以服务端为准。
- **旧规格注记**：`docs/specs/2026-11-16-app-sharing.md` 顶部加「已被本规格取代」注记，
  冲突条款以本规格 + ADR-0102 为准。
- **文档同步**：实现后同步 `docs/manual/01-platform-account.md`、`03-chat-development.md`、
  `07-collab.md` 中权限矩阵 / 发布链 / 旁观 / 共享卡动作说明，以及相关配图注记。
- **测试环境约定**：后端全量 pytest 需串行并确认宿主预览栈状态；前端全量 vitest 用
  `--maxWorkers=4`。




