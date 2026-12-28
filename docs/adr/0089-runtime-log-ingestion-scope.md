# 0089 运行日志纳管：只读容器 stdout、不落库、按环境分槽

> **编号说明**：取 0089。2026-12-11 实测 master 最大号 0088、`feature/generic-project-import`
> 工作树（`D:/project/zc-import`）最大号 0087，两支无论哪支先合回都不撞。

- 状态：Accepted
- 日期：2026-12-11
- 改判：ADR-0026 决策条里「prod 侧仍没有运行日志接口」那一条（**仅这一条**，其余裁定仍为真）
- 关联：CONTEXT「运行日志」「预览日志」术语节、`docs/specs/2026-10-28-chat-app-action-bar.md:216`
  「不做 prod 运行日志」、`docs/user-manual.md:49` 对照表与「日志抽屉」小节、
  `docs/specs/2026-09-28-app-metrics.md`（监控刻意只采 prod、日志本次做成双环境——方向相反是有意的）

## 背景

平台早就有一条日志路：卡片「查看日志」开 62% 抽屉，REST 拉历史再订阅 WS，容器侧走
`compose -f deploy/dev-compose.yml logs`。但它只通到 dev，而且三处硬事实让它既看不全也分不清：

1. `engine.container_logs` 把 compose 文件名写死成 `dev-compose.yml`，全仓没有 prod 对应函数；
   REST 端点叫 `/dev/logs`，没有 env 参数。ADR-0026 把「prod 没有运行日志」记成刻意的简化。
2. prod 的发布步骤行发的 WS 事件类型**字面就叫 `dev_log`**（`prod.py::_step`），而 hub 的环形缓冲
   **只按 app_id 分槽**、每应用 500 行。后果不是"分不清"这么温和——一次发布的几十行会把 dev 段
   的历史挤掉，两个环境在抢同一个缓冲。
3. 缓冲是内存 deque，平台重启即清；容器 stdout 落在 docker 默认的 json-file，**全仓六套 compose
   模板与导入渲染器都没有 `logging:` 块**（grep `logging` 零命中），也就是无轮转、无上限。

用户的表述是"执行日志看不到、区分不出 dev 和 prod，能不能纳管起来"。逐项对齐后确认要补的是
**观测面的环境维度与生命周期底线**，不是把日志做成可检索资产。

## 决策

1. **采集范围只到容器 stdout/stderr**。判据是模板侧 `logback-spring.xml` 在 `dev` 与 `!dev` 两个
   profile 里都挂了 `CONSOLE` appender，控制台本来就带全量运行日志，文件那一路只多一个 traceId
   列和按天滚动。盲区如实承认：导入工程若只写文件不写控制台，这路看不见（Node 模板没有 logger、
   fastapi 模板明写"采集的都是 stdout"，两类都是单路）。
2. **不落库**。可回溯范围等于**当前容器的生命周期**，磁盘底线由 compose `logging` 轮转给
   （`max-size: 10m` × `max-file: 3`，单容器约 30MB），而不是数据库保留期 + 清理任务。
   28 个应用的量级下这是够用的，且不引入写放大。
3. **prod 从"刻意没有"变成"有"，环境是同一面板的一个维度**。REST 收成
   `GET /api/apps/{id}/logs?env=dev|prod`，旧的 `/dev/logs` **直接删除、不留转发**；容器侧
   `container_logs` 的 compose 文件名参数化。
4. **事件与缓冲按环境隔离**。WS 事件 `dev_log` → `runtime_log` 并带 env，hub 环形缓冲按
   `(app_id, env)` 分槽、每槽各 500 行，前端去重键跟着带 env。这是破坏性协议变更，发射点
   （`engine._step` / `prod._step`）、两个前端消费点、Agent 工具与存量测试同批改齐。
5. **权限不对称**：prod 段只给 owner 与创始人，dev 段维持对被共享者开放（Ticket 003 的沙箱前提
   仍然成立）。共享者看到的是整段隐藏，不是置灰——置灰会承诺一个拿不到的东西。
6. **面板出口也过 `redact_sensitive`，两段一致**。判据不是"生产更敏感"，而是 `deploy/**` 在文件
   面板是读禁的（`app/deploy/guard.py::is_secret_read`，终审 M-3）：只在 AI 出口遮断、人的出口
   放行，那条读禁就成了纸面承诺。命中行标注遮断处数，与 Agent 工具同口径。
7. **回溯读法加时间窗**：`MAX_TAIL` 1000 → 5000，REST 支持 `since`（docker 原生 `--since`，
   现取模式下不花额外索引成本）。面板加**服务筛选**，仅当该栈服务数 > 1 时出现——导入栈常见
   三个以上服务，backend 的堆栈不该被 vite 热更新噪音淹掉。
8. **入口**：卡片保留一个「查看日志」（进面板默认 dev 段）；聊天页在「预览日志」之外新增
   「生产日志」直达 prod 段。ADR-0026 那句"指过去是骗人"的前提到此消失。
   > **2026-12-28 改判**：聊天页「更多」收回「生产日志」单项（与面板内环境分段重复），只留
   > 「预览日志」一条入口；日志入口同时从页内抽屉改为新标签整页 `/apps/:id/logs`（prod 失败
   > 提示带 `?env=prod` 直达 prod 段）。面板分段、权限与隐藏规则不变；正文保留为建造记录，不改写。

## 备选方案

- **落库持久化 + 保留期**：能撑过 `compose down` 与平台重启，代价是一张高频写表、双轨 changelog
  迁移、清理任务，以及和应用磁盘配额口径重新对表。当前诉求（看清 prod 现场）不需要它，被否决。
- **额外采集文件日志**：要往模板注入 `LOG_PATH`、给 prod 挂卷、和商店包/工作区的 `backend/logs`
  排除名单打架，而动的是导入工程那一路就等于改用户资产。收益只是多一个 traceId 列，被否决。
- **接集中式栈（Loki/Vector）**：多组件、多端口、多一份出网面。这是"日志平台"，不是"看到日志"。
- **单槽只打 env 标签**：改动最小，但"发布一次回来 dev 历史空了"这个真bug原样留着，被否决。
- **两个独立入口/两套接口**（预览日志 + 生产日志各一条）：命名即隔离，误看错环境的风险低，
  代价是两条接口两套 UI 长期平行。选了分段，见决策 3。

## 后果

- **「prod 停栈/发布换容器后查不到旧日志」是已接受的约束，不是待修缺陷**。真要有历史，另立一票
  补落库，且要先回答保留期与配额归谁。
- **平台重启仍丢步骤行**：本次只把一槽拆成两槽，缓冲的存储介质没动。
- **9 份 compose golden 全部重拍**（`tests/golden/{dev,prod}-compose.*.yml`）加
  `test_compose_render.py` / `test_compose_imported.py`。重拍前必须清掉镜像源环境变量，
  否则基线带着注入、逐字节比对全红（见既有排障记录）。
- **轮转只进渲染器，不进用户工程文件**：存量应用在下一次 `up -d`（起 dev 或发布 prod）随容器
  重建自然带上；不写 `apps/<slug>/deploy/*.yml` 之外的东西，也不碰导入包。
- **dev 面板的行为会变**：以前给的是原文，现在给遮断后的行；已有断言原文内容的测试要跟着改，
  这属于改判而非回归。
- **文档必改清单**：`docs/user-manual.md:49` 对照表、同文件「日志抽屉」小节里
  「**只有 dev 栈有日志**」那句、`docs/specs/2026-10-28-chat-app-action-bar.md:216`、
  ADR-0026 就地标注（正文作为建造记录保留、不改写）、`ChatAppActions.vue` 那段注释、
  `frontend/src/utils/deployLog.js:5` 那句"dev 栈长跑几天也不会把浏览器拖死"的上限注释。
