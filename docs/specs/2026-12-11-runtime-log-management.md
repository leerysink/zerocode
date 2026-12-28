# 运行日志纳管（dev/prod 双环境）— 规格说明

日期：2026-12-11 ｜ 决策出处：ADR-0089 ｜ 术语：CONTEXT「运行日志」「预览日志」「创始人」「被共享者」
状态：已对齐，待拆票

## 1. 问题陈述

平台有一条日志路，但它只通到 dev，而且**两个环境在抢同一个缓冲**。三处硬事实：

1. `app/deploy/engine.py:700` 把 compose 文件名写死成 `deploy/dev-compose.yml`，全仓没有 prod 对应
   函数；REST 端点叫 `GET /api/apps/{id}/dev/logs`，没有环境参数。这不是遗漏而是旧裁定——
   ADR-0026 把「prod 侧没有运行日志接口」记成刻意简化，手册 `user-manual.md:49` 的对照表、
   `:830` 的「**只有 dev 栈有日志**」、`ChatAppActions.vue:189-191` 那段注释都钉着这句话。
2. prod 的发布步骤行发的 WS 事件类型**字面就叫 `dev_log`**（`prod.py:69`），而 hub 的环形缓冲
   **只按 app_id 分槽**（`hub.py:46`），每应用 500 行。所以一次 prod 发布的几十行会把 dev 段的
   历史挤掉——用户说的"区分不出 dev 和 prod"不是命名问题，是真实的数据互踩。
3. 全仓六套 compose 模板与导入渲染器**都没有 `logging:` 块**（grep `logging` 在 `compose.py` /
   `compose_imported.py` 零命中）。容器 stdout 落在 docker 默认 json-file：无轮转、无上限，
   磁盘只是暂时没喊疼。

值得解决的理由：prod 是对外服务的正式环境，现在出问题只能拿到 `deploy_record.error` 那句
（`prod.py:873` 截 2000 字）和四项资源指标（`MetricsModal` 只有 cpu/memory/db_size/workspace_size）。
"当时那几秒打了什么"这个最基本的排障问题，平台答不出来。

## 2. 方案概述

把"一路日志"改成"一路日志 × 两个环境"，存储形态不变（现取，不落库）：

- **读侧**：`container_logs` 的 compose 文件名参数化 → REST 收成一个环境化端点 →
  面板顶部加 dev/prod 分段（沿用数据库页 `DbAdminView.vue:198` 那个 `a-segmented` 的先例）。
- **推侧**：WS 事件 `dev_log` → `runtime_log` 并带 env；hub 环形缓冲按 `(app_id, env)` 分槽。
  七处发射点逐个定环境归属（见 §7 清单），这是本次最容易漏的一半。
- **底线**：compose 渲染器烘 `max-size: 10m × max-file: 3` 轮转，存量应用下次 `up -d` 自然带上。
- **收口**：面板出口也过 `redact_sensitive`，与 Agent 工具同口径。判据不是"生产更敏感"，而是
  `deploy/**` 在文件面板本就读禁（`app/deploy/guard.py:28`）——只在 AI 出口遮断、人的出口放行，
  那条读禁就是纸面承诺。

## 3. 用户故事

每条都能独立验证。标 `[BE]` 后端判据、`[FE]` 前端判据、`[DOC]` 文档同步。

1. **[FE]** owner 点卡片「查看日志」，抽屉标题下出现 `dev | prod` 分段，默认停在 dev 段，
   正文与今天一致（平台步骤行与容器输出混排、各带服务标签）。
2. **[BE][FE]** 切到 prod 段，面板拉 prod 日志，显示 **prod 栈容器输出 + prod 步骤行**
   （发布七步、prod 启停）。空态文案必须说清原因而不是留一片白。
3. **[BE]** prod 栈没起、且从没发布过（`deploy/prod-compose.yml` 不存在）→ 请求照样 200，
   `note` 讲明原因，平台步骤行照常返回。沿用「栈没起也能打开」的既有裁定，不 404、不 500。
4. **[BE][FE]** 被共享者打开同一抽屉：**只见 dev 段**，分段控件整体隐藏（不是置灰——置灰等于
   承诺一个拿不到的东西）。
5. **[BE]** 被共享者直接请求 `GET /api/apps/{id}/logs/prod` → **403** 带中文说明，不返回任何行。
6. **[BE]** 非法 env（`logs/test`、`logs/`）→ **400**，与 `db_admin_service.validate_env` 同形状。
7. **[BE]** 日志行含凭据（DSN、`password=`、JWT 之类）→ 面板显示 `<redacted:kind>` 占位，
   本段标注遮断处数；**dev 段同样生效**（这条会改变 dev 面板既有行为）。
8. **[BE]** prod 发布期间连发 600 行步骤，dev 段那 500 行历史**不受影响**；反向亦然。
   这条是 §1.2 那个互踩 bug 的回归钉子。
9. **[FE]** 实时态下面板停在 dev 段，收到 `env=prod` 的 `runtime_log` 帧 → 丢弃不混入；
   切到 prod 段后能收到 prod 新行。
10. **[FE]** REST 历史与 WS 实时重叠区间不重复显示（分槽后 seq 去重仍成立）。
11. **[BE][FE]** 时间窗：面板提供「最近 5 分钟 / 30 分钟 / 1 小时」快捷，REST 收到 `since` 后
    容器侧走 `docker compose logs --since`；`tail` 上限从 1000 抬到 **5000**，超限仍夹住不外泄。
    前端驻留上限 `MAX_LINES`（`deployLog.js:5`，现 2000）**同步抬到 5000**——不抬的话后端给 5000
    行、面板裁到 2000，等于把这次多买的能力在前端截掉。
12. **[FE]** 服务筛选：该栈服务数 > 1 时出现服务选择控件，能只看 backend；单服务栈不出现该控件。
13. **[BE]** 新渲染的 dev/prod compose 六个模板 + 导入渲染器都带
    `logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}`。
14. **[BE]** 导入应用（`stack=imported`，任意服务清单）同样带轮转，多服务每个都带。
15. **[FE]** 聊天页「更多」菜单出现「生产日志」，点开同一抽屉并落在 prod 段；
    「预览日志」保留且仍落 dev 段。
    > **2026-12-28 改判**：「生产日志」单项已收回（与面板环境分段重复），只留「预览日志」；日志
    > 入口从抽屉改为新标签整页 `/apps/:id/logs`（卡片与聊天页同改，prod 失败直达 `?env=prod`）。
16. **[BE]** Agent 的 `preview_logs` 工具行为语义不变（仍只读 dev），但走新的收集器；
    工具与面板**共用同一份归并结果**，不出现两套口径。
17. **[FE][DOC]** prod 启停失败时不再"只报结论"：失败提示旁给出可点入口直达 prod 段。
    ADR-0026 那句"指过去是骗人"的前提到此消失。
18. **[DOC]** 平台重启后步骤行缓冲清空这个既有约束照旧（内存态不变），文档与 note 文案
    **不得**暗示能跨重启回溯。

## 4. 已定决策

拷问阶段逐条拍板，不再翻案（理由见 ADR-0089）：

| # | 决策 |
|---|---|
| D1 | 采集范围只到容器 stdout/stderr，不采 SpringBoot 的 `logs/*.log` |
| D2 | 不落库；可回溯范围 = 当前容器生命周期 |
| D3 | 一个抽屉 + dev/prod 分段，术语统一为「运行日志」 |
| D4 | hub 环形缓冲按 `(app_id, env)` 分槽，事件 `runtime_log` 带 env |
| D5 | prod 段仅 owner + 创始人；dev 段维持对共享者开放（Ticket 003 沙箱前提仍成立） |
| D6 | 面板出口过 `redact_sensitive`，两段一致 |
| D7 | 服务筛选，仅多服务栈出现 |
| D8 | `max-size: 10m × max-file: 3` 写死在渲染器，不做成可调项 |
| D9 | 加时间窗 + `MAX_TAIL` 5000 |
| D10 | 卡片一个入口，聊天页两项 |
| D11 | 破坏性变更一次性改齐，`/dev/logs` 删净不留转发 |

## 5. 测试决策

**主接缝（打这里，别打下层）**：`app/deploy/logs.py` 的收集器（改名后
`collect_runtime_logs(sf, app, hub, env, *, tail, since_seq, since, container_timeout)`）。
REST 面板与 Agent 工具都汇到它，一条用例同时钉住两个出口。现有 `tests/test_dev_logs.py:311,333,345`
已经在这一层，**沿用并加 env 维度**，不新开测试文件风格。

其余接缝，按"改动半径从小到大"：

- **`app/deploy/hub.py`**（纯内存，零 mock）：分槽后 `publish`/`tail_logs` 的隔离性——
  US-08 的直接判据。既有用例在 `tests/test_engine.py`（15 处命中）。
- **HTTP 层 `app/api/runtime_logs.py`**：env 白名单 400、共享者 403、tail 夹取、note 降级。
  用 conftest 的既有 client 夹具（注意它是**注册后的 owner** 身份，测 403 要另起被共享者与被共享
  关系，真匿名得自建裸 client）。
- **compose 渲染 golden**：`tests/golden/{dev,prod}-compose.{fastapi,mobile,node,springboot,static}.yml`
  共 9 份全部重拍 + `tests/test_compose_render.py`、`tests/test_compose_imported.py`。
  **重拍前必须清掉镜像源环境变量**，否则基线带着注入、逐字节比对全红（既有坑）。
- **前端纯逻辑 `frontend/src/utils/deployLog.js`**：`rowFromEvent(ev, env)` 的环境过滤是本层唯一
  新行为，`deployLog.test.js` 加用例即可。`appendRows` 的去重键**不动**（见 §7.4，面板单环境，
  跨环境帧在上游已被丢弃）——这是刻意的小半径选择。
- **组件 `DeployLogPanel.test.js`**：分段切换触发对应 env 的拉取、服务控件按服务数出现、
  遮断提示渲染、空态 note。
- **红线清单**：`ChatAppActions.test.js:400` 断言了菜单项名单，新增「生产日志」必须同步；
  `apps.py` 系、`preview_tools`、`metrics`、`agent_loop` 四个文件也引用 `dev_log`，会连带变红。

**完成长这样**：① 相关后端用例串行跑绿（禁并发，共享 `zerocode_test` 库会 TRUNCATE 死锁）；
② 前端 `vitest --maxWorkers=4` 全绿 + `npm run build` 通过；③ 9 份 golden 与渲染结果逐字节一致；
④ 真机双段实测（本机有 docker、28 个应用工作区，拿 `hdm` 或导入应用验 dev↔prod）——
**这一条等下令再做**。

## 6. 明确不做

- 不采应用自写的文件日志（logback `logs/*.log`、prod 容器可写层那一路）。
- 不落库、不做保留期、不做清理任务、不动 `deploy_record`。
- 不接 Loki/Vector 一类的集中式采集。
- 不做日志导出/下载、ANSI 真解析、虚拟列表（面板 1000→5000 行仍 `v-for` 直出，
  若实测卡手再另票）。
- 不为旧端点 `/dev/logs` 或旧事件 `dev_log` 留任何兼容转发。
- 不给被共享者开 prod 段的"只读版"。
- 不碰平台自身日志（FastAPI 的 `logging.basicConfig`）——那是运维面，不是本票对象。
- 不解决"平台重启后内存步骤行丢失"（只把一槽拆两槽，介质不变）。
- 不改 `build_log` 事件与发布弹框那条链（`useDeploy.js` 的 `TAIL_MAX=300` 原样）。

## 7. 补充说明

### 7.1 七处 `dev_log` 发射点的 env 归属（漏一处就静默错环境）

| 位置 | 归属 | 依据 |
|---|---|---|
| `app/deploy/engine.py:224` `_step` | `dev` | dev 引擎（start/stop/restart/reset） |
| `app/deploy/engine.py:392` start_dev 内 `on_log` | `dev` | 同上 |
| `app/deploy/prod.py:69` `_step` | `prod` | prod 栈与发布链 |
| `app/api/apps.py:763` `_run_sqlchange` | `dev` | 读 `cred "dev"`、`migrate_context(env="dev")` |
| `app/api/apps.py:804` `_reset_dev` | `dev` | 只动 dev 库 |
| `app/store/install.py:107` `on_log` | **按循环变量** | `for env, cred in (("dev",…),("prod",…))`；build/prod_start 段归 `prod` |
| `app/store/upgrade.py:106` `on_log` | `prod` | 全程 prod 影子库与 prod 切换 |

消费侧还有一处必须同改：`app/agent/preview_tools.py:283`（聊天进度只转发平台步骤行）。

### 7.2 install 的闭包晚绑定陷阱

`install.py:107` 的 `on_log` 是单个闭包、不带 env。按循环归属要写成默认参绑定
（`def on_log(line, _env=env)`），直接引用循环变量会让 dev 迁移那批行落到 prod 槽里，
而且测试不易发现——写这一条时要有用例钉住"dev 迁移行出现在 dev 段"。

### 7.3 env 白名单放哪

`("dev","prod")` 目前在仓里已有两份事实源：`db_admin_service.ENV_WHITELIST:17` 与
`engine.STACK_PROJECT_RE:722` 的 `(dev|prod)`。本票在 `app/deploy/logs.py` 导出第三份并让 API 层复用，
**不与 db_admin 合并**：那份还牵动 `provision.drop_env` 等写侧语义，为一个元组把 DB 控制台的
依赖引进部署层不值。注释里点名这两处既有名单，改环境取值时三处一起看。

### 7.4 前端去重键为何不动

面板同一时刻只展示一个环境，跨环境帧在 `rowFromEvent` 就被丢弃，所以 `appendRows` 里
「按 seq 去重」依然成立（seq 是 hub 全局单调，分槽不改变编号机制）。**这修正了拷问收尾时
我列的"去重键改成 (env, seq)"那条**——那是更动的做法，不是更对的做法。

### 7.5 既有导入锚与待改注释

- `app/api/dev_logs.py:19` 的 `__all__ = ["router", "MAX_TAIL"]`，注释写明 MAX_TAIL 是
  `tests/test_dev_logs.py:16` 的导入锚；模块改名后这条 import 要跟着走。
- `frontend/src/utils/deployLog.js:5` 那句「面板上限：dev 栈长跑几天也不会把浏览器拖死」的
  前提已随 D9 变化，注释要重写。
- `app/api/metrics.py:4` 的注释引用「沿用 dev_logs 的隔离纪律」——模块改名后这句指向要更新，
  否则留下一个不存在的模块名。

### 7.6 文档交接口清单（实现那一票一并改，勿提前）

`user-manual.md:49` 对照表、`user-manual.md` 「日志抽屉」小节（含「只有 dev 栈有日志」那句与
工具条描述）、`docs/specs/2026-10-28-chat-app-action-bar.md:216`、`docs/adr/0026-*.md:24-25`
就地标注（正文作为建造记录保留、不改写）、`ChatAppActions.vue:189-191` 注释、CONTEXT.md
「预览日志」条目落地后的措辞。

### 7.7 ADR 取号

`0089`：2026-12-11 实测 master 最大 0088、`feature/generic-project-import` 工作树最大 0087。
