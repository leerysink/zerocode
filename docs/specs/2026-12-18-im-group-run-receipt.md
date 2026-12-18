# IM 群内执行回执（开始回执 · 运行中拒绝 · 失败/取消收尾 · 两通路统一）

- 日期：2026-12-18
- 状态：定稿待实现
- 关联：ADR-0091（IM 渠道信任边界）、`docs/specs/2026-12-17-im-group-qa.md`
  （US-11「不发『已开始处理』回执」被本次推翻）、`docs/specs/2026-12-16-im-channel.md`
  （群内只发最终回答 / 运行中拒绝私聊提示的表述被本次修订）、`CONTEXT.md`「IM 渠道」「群绑定」
  （本轮敲定的「群内回执」口径已写入口径段）

## 1. 问题陈述

群内 @ 机器人触发执行（owner 任务通路 / 非 owner 只读问答通路）后，群里在结果出现前**没有任何可见反馈**：

- owner 任务通路：触发成功只**私聊** owner 一条「已开始处理：<摘要>」，群里要等最终回答落地才第一次
  有动静（`app/im/service.py` 任务通路）；运行中再 @ 只在私聊拒绝，群里看不到这条 @ 被拒；
  run 失败/取消只在私聊汇报，群里永远停在没有下文。
- 非 owner 只读问答通路：连私聊回执都没有（规格 2026-12-17 US-11 明确「不发『已开始处理』回执」）；
  只有完成后的回答或失败提示回群。

群成员的体验是「@ 完一片死寂 → 突然一条长回答，或者什么都没有」：不知道机器人有没有收到、在跑、
还是失败了，容易重复 @ 或误以为故障。本规格给群内执行补上可见的**群内回执**，把等待变成
「收到 → 处理中 → 回答 / 简短收尾」的有节奏过程。

## 2. 方案概述

1. **群内回执三件套**（全部走既有 `adapter.send_text(chat_id, text, chat_type="group",
   quote_msg_id=原 @ msg_id)`，引用原 @ 消息，**适配器零改动**）：
   - **开始回执**：触发成功（`deliver_user_message` 返回 `started`）后立刻回一句
     `GROUP_START_RECEIPT = "收到，正在处理中，请稍候…"`；两条通路同一句、不带应用名前缀。
   - **运行中拒绝提示**：会话运行中再 @，群内引用回统一一句
     `GROUP_RUNNING_REPLY = "当前仍在处理中，请稍后再 @。"`（owner 任务通路与问答通路统一，
     替换原 owner 私聊拒绝文案与问答「上一个问题还在回答，请稍后再问。」）。
   - **失败/取消收尾提示**：owner 任务通路 run 失败/取消时，群内引用回一句简短提示
     （失败 `TASK_FAILED_GROUP = "本次处理未能完成，请稍后再试。"`；取消
     `TASK_CANCELLED_GROUP = "本次处理已取消。"`，不贴内部错误/异常文本/取消原因）；
     问答通路沿用现有 `QA_FAILED_GROUP`。最终回答回群与私聊完整汇报/失败汇报**保持原样**。
2. **顺序保证**：开始回执必须先于最终回答/失败提示发出（极短 run 也不倒序）。落点：
   `_launch_and_watch` 增加可选开始回执参数，在 `hub.add_watcher(...)` 之后、`asyncio.create_task(
   _watch_run(...))` 之前 `await adapter.send_text(...)` 发送（发送异常 try/except 记日志、不阻断 run）；
   私聊通路不传，保持既有「已开始处理」私聊回执由调用方发送。
3. **仅 `started` 发开始回执**：未启动（`rejected`）不发起始回执，直接群内引用 `GROUP_RUNNING_REPLY`；
   确保不会出现「已发处理中、实际没跑」。单元级边界：`completed` 但最终 assistant 内容为空 →
   视为未产出回答，群内补对应失败提示（问答 `QA_FAILED_GROUP` / 任务 `TASK_FAILED_GROUP`），
   不让群停在「处理中」；私聊汇报不变。
4. **私聊链路零改动**：owner 私聊「已开始处理」保留；已绑定私聊续聊的开始回执/排队/拒绝/汇报/
   确认提问回填、最终汇报只私聊、问答不私聊任何人全部不变。
5. **文档同步**：就地修订 `docs/specs/2026-12-17-im-group-qa.md` US-11、§2 第 5 条回报描述，
   `docs/specs/2026-12-16-im-channel.md` 相关句（US-14 附近、§4 决策 8/11 附近、§2 概述）加修订注记
   指向本规格；ADR-0091 决策 4「开始回执…私聊」补修订注记。纯可逆行为调整，不立 ADR、不加迁移、不加配置。

### 接缝（测试靶心）

| 接缝 | 现状 | 本规格怎么用 |
|---|---|---|
| `app/im/service.py` `handle_inbound` owner 群聊分支 | running 预检 → `_dm(GROUP_RUNNING_DM)`；started → 私聊「已开始处理」；rejected → 私聊「未能开始处理：…」 | running 预检/`rejected`/防御性 `queued` → 群内引用 `GROUP_RUNNING_REPLY`，不再走私聊拒绝/排队文案；started → `_launch_and_watch` 内发群内开始回执 + 保留私聊「已开始处理」 |
| `app/im/service.py` `_handle_group_qa` | started 无任何起始反馈；`status != started` / 运行中 → `QA_RUNNING_GROUP` 群内引用 | started → 开始回执（`_launch_and_watch` 内发）；运行中 / `status != started` → 群内引用 `GROUP_RUNNING_REPLY`；`QA_SESSION_FAILED_GROUP` 保持 |
| `app/im/service.py` `_launch_and_watch` | 返回 started 后由调用方各自发回执/不返回执 | 增加可选开始回执参数：`hub.add_watcher` 后、`create_task(_watch_run)` 前 `await send_text`（try/except 记日志不阻断）；保证先于最终回答 |
| `app/im/service.py` `_watch_run` owner 任务收口 | `outcome != completed` 只 `_dm(report)`；`completed` 且群内回答非空回群 | `reply_in_group` 时失败/取消补群内引用 `TASK_FAILED_GROUP` / `TASK_CANCELLED_GROUP`（try/except 记日志）；`completed` 且内容为空时群内补 `TASK_FAILED_GROUP`（问答同理 `QA_FAILED_GROUP`）；私聊 report 原样 |
| `app/im/service.py` 文案常量 | `QA_RUNNING_GROUP` / `GROUP_RUNNING_DM` 两套 | 新增 `GROUP_START_RECEIPT` / `GROUP_RUNNING_REPLY` / `TASK_FAILED_GROUP` / `TASK_CANCELLED_GROUP`；群聊两通路不再使用 `QA_RUNNING_GROUP` / `GROUP_RUNNING_DM`（删除或合并，不留死常量） |
| `app/im/service.py` `_handle_bound_dm` / `_dm` / `_compose_report` | 私聊续聊、回执、汇报 | 零改动 |
| `app/im/{feishu,dingtalk,wecom}.py` `send_text` | 群聊引用回复 + 私聊发送 | 零改动（复用既有 `send_text`） |
| `tests/test_im_group_dispatch.py` / `tests/test_im_group_qa.py` | 群内只断言 1 条最终回答 / 运行中拒绝断言私聊或旧文案 | 期望反转：群内 [开始回执, 回答]、运行中拒绝走群内统一文案、失败/取消群内提示；新增顺序/失败/取消/空回答用例 |
| `tests/test_im_dm_continue.py` / `tests/test_im_multi_app.py` | 私聊续聊与多应用私聊 | 零改动回归（必须保持绿） |

## 3. 用户故事

### 开始回执

- **US-01** owner 群内 @ 触发任务成功（`started`）：群内引用原 @ 回 `GROUP_START_RECEIPT`
  （「收到，正在处理中，请稍候…」），随后完成时最终回答照旧引用原 @ 回群、私聊「已开始处理」与
  完整汇报照旧私聊 owner。
- **US-02** 非 owner 群员（含未绑定客户）群内 @ 触发只读问答成功（`started`）：群内引用原 @ 回
  `GROUP_START_RECEIPT`，完成后最终回答照旧引用原 @ 回群；不私聊任何人。
- **US-03** 两条通路的开始回执文案、层级、引用对象完全一致：`chat_type="group"`、
  `quote_msg_id` 为原 @ 消息 `msg_id`（缺失时同现有引用消息一样不引用），文案不含应用名前缀。
- **US-04** 开始回执先于最终回答/失败提示发出：即使 run 立即完成（脚本化模型首轮即 `done`），
  群内消息顺序也是「开始回执 → 回答/收尾提示」，绝不倒序或缺失。
- **US-05** 仅 `started` 才发起始回执：触发被拒（会话运行中 / 压缩中 / 取消中 / 其他拒绝）不发起始回执，
  直接按 US-06/07 回群内拒绝提示；不能出现「处理中」后再无下文或先「处理中」再拒绝的两条消息。
- **US-06** 开始回执发送失败（适配器异常）：只记日志，不阻断 run 启动、不影响最终回答/私聊汇报。

### 运行中拒绝统一到群内

- **US-07** owner 在任务会话运行中群内再 @（含回「同意/拒绝」等词）：群内引用该条 @ 回
  `GROUP_RUNNING_REPLY`（「当前仍在处理中，请稍后再 @。」）；不私聊拒绝文案、不并入当前 run、
  不插话不排队、不起第二个 run。
- **US-08** 任何群员在问答会话运行中再 @：群内引用回同一句 `GROUP_RUNNING_REPLY`
  （替换原「上一个问题还在回答，请稍后再问。」）；不起第二个 run。
- **US-09** 群聊 owner 通路 `deliver_user_message` 返回 `rejected`（如压缩中/取消中）：
  群内引用回 `GROUP_RUNNING_REPLY`，不再私聊「未能开始处理：…」；`queued` 在群聊通路不可达，
  防御性保留时同样只按群内拒绝提示处理，不私聊排队文案。
- **US-10** 问答通路起会话失败（`ensure_qa_session` 异常）：维持现有 `QA_SESSION_FAILED_GROUP`
  群内引用提示不变（不属于运行中拒绝）。

### 失败 / 取消收尾

- **US-11** owner 群内任务 run 失败（`outcome` 非 `completed`/`cancelled`，含异常记为 error）：
  群内引用原 @ 回 `TASK_FAILED_GROUP`（不贴内部错误、堆栈、异常类名）；同时私聊完整汇报（含出错原因）
  仍照旧发给 owner。
- **US-12** owner 群内任务 run 取消：群内引用原 @ 回 `TASK_CANCELLED_GROUP`；私聊取消汇报照旧。
- **US-13** 群内任务 run `completed` 但最终 assistant 内容为空：群内引用 `TASK_FAILED_GROUP`
  （不让群停在「处理中」）；私聊汇报照旧。问答通路 `completed` 但回答为空同样补 `QA_FAILED_GROUP`。
- **US-14** 问答 run 失败/取消：维持现有 `QA_FAILED_GROUP` 群内引用提示；不私聊任何人、不贴内部错误。
- **US-15** 全部群内收尾提示发送异常只记日志，不影响私聊汇报与后续请求。

### 不变项与回归

- **US-16** 已绑定私聊续聊链路零变化：开始回执「已开始处理：<摘要>」、队列/拒绝文案、
  确认/提问私聊转发与回填、私聊完整汇报/失败汇报全部保持（`_handle_bound_dm` / `_dm` /
  `_compose_report` 不改）。
- **US-17** 群聊 owner「新会话/新任务」指令行为不变（滚动任务会话 + 私聊提示、不触发 run、不发起始回执）；
  非 owner 发该指令按普通提问处理不变。
- **US-18** 未绑定群 / 非 @ 群消息 / 纯图片空文字 / 私聊绑定码等既有分支零变化；
  确认/提问消息仍只在私聊出现，群里不出现「需要确认」/提问内容。
- **US-19** 文档就地修订：`docs/specs/2026-12-17-im-group-qa.md` 的 US-11、§2 回报描述改为
  「两通路统一群内开始回执」；`docs/specs/2026-12-16-im-channel.md` 相关句、
  `docs/adr/0091-im-channel-trust-boundary.md` 决策 4 后果句加修订注记指向本规格；
  `CONTEXT.md`「IM 渠道」「群绑定」段落口径与本规格一致（本轮已写入，措辞随实现校订）。

## 4. 已定决策

1. **两条通路都覆盖**（用户拍板）：owner 任务通路与非 owner 只读问答通路统一群内执行反馈。
2. **独立起始回执**（用户拍板）：触发成功即引用原 @ 发一条独立短消息，最终回答是后续另一条；
   不做单条消息原地编辑/撤回（需三渠道适配器新增更新/撤回能力，本次不做）。
3. **仅起步一条确认**（用户拍板）：等待期间不做超时心跳、进度、中间步骤提示。
4. **运行中再 @ 统一群内提示**（用户拍板）：owner 与问答同一句 `GROUP_RUNNING_REPLY` 群内引用回复；
   owner 不再只私聊提示、不双发。
5. **失败/取消也在群内收尾**（用户拍板）：owner 任务失败/取消群内引用一句简短提示（不贴内部错误），
   私聊完整汇报保留；问答失败提示沿用现有文案。
6. **文案统一一句**（用户拍板）：开始回执「收到，正在处理中，请稍候…」，两条通路一致、群内不带
   `【应用：<应用名>】` 前缀（一群只绑一个应用）。
7. **owner 私聊「已开始处理」保留**（用户拍板）：群内回执面向所有人，私聊回执/汇报仍是 owner 专属。
8. **回执先于结果**：开始回执在 watcher 收口任务启动前发送，天然保证顺序（落点 `_launch_and_watch`）。

**我替用户拍板的默认项（可否决）：**
- 运行中拒绝统一文案定为「当前仍在处理中，请稍后再 @。」（替换原问答文案与 owner 私聊拒绝文案）。
- 失败/取消群内文案固定为「本次处理未能完成，请稍后再试。」/「本次处理已取消。」；
  问答失败沿用「这个问题暂时无法回答，请稍后再试。」。
- `completed` 但最终回答为空时，群内补对应失败提示（不让群停在「处理中」）。
- 群聊通路的拒绝（含 `rejected` 与防御性 `queued`）只回群内统一提示，不再向 owner 私聊拒绝/排队文案。
- 开始回执与群内各提示的发送异常一律 try/except 记日志、不阻断 run 与私聊汇报。

## 5. 测试决策

### 红线测试（不可逆后果的钉子）

- **顺序红线**：脚本化模型首轮即 `done` 的问答与 owner 任务，`adapter.sent` 中群内消息严格为
  `[GROUP_START_RECEIPT(quote=原 @), 最终回答(quote=原 @)]` 顺序；把开始回执挪到 watcher 之后或删掉 → 红。
- **双通路群内形态**：owner 任务 happy path 群内恰好 2 条（开始回执 + 最终回答，均 `chat_type="group"`、
  `quote_msg_id` 为原 @）；问答 happy path 群内恰好 2 条且私聊零发送；开始回执文本逐字等于常量。
- **运行中拒绝红线**：任务/问答会话 running 时再 @ → 群内恰好 1 条 `GROUP_RUNNING_REPLY` 引用该条 @、
  无 run 启动、无插话入队、无 DM 拒绝文案；原「上一个问题还在回答，请稍后再问」与
  「当前任务仍在执行，本条未加入当前任务」不再出现。
- **失败/取消收尾红线**：owner 任务 error → 群内 `[GROUP_START_RECEIPT, TASK_FAILED_GROUP]`
  且不含异常类名/Traceback/内部文本，私聊汇报仍到；取消 → 群内
  `[GROUP_START_RECEIPT, TASK_CANCELLED_GROUP]`，私聊取消汇报仍到；问答 error → 群内
  `[GROUP_START_RECEIPT, QA_FAILED_GROUP]`，私聊零发送。
- **非 started 不发起始回执**：`deliver_user_message` 打桩返回 `rejected` → 群内只有 1 条
  `GROUP_RUNNING_REPLY`、无开始回执、无 DM 拒绝。
- **空回答兜底**：`completed` 且最终 assistant 为空 → 群内 `[GROUP_START_RECEIPT, 失败提示]`，
  不静默停在「处理中」。
- **私聊零泄漏**：群内所有提示不含「需要确认」/提问内容/应用名前缀；私聊续聊既有断言全绿。

### 接缝级测试

- `tests/test_im_group_dispatch.py` 期望反转：`test_dispatch_happy_path` 群内 2 条（顺序/引用/文案）；
  `test_confirm_sent_to_dm_and_dm_reply_resolves` 运行中 @ 改断言群内拒绝（不再断言私聊拒绝）；
  `test_ask_user_sent_to_dm_and_dm_reply_resolves` 群内条数随回执调整；
  `test_group_mention_while_running_rejected_without_steering` 改断言群内拒绝 + 无 DM 拒绝；
  其余会话滚动/新会话指令用例确认不产生开始回执。
- `tests/test_im_group_qa.py` 期望反转：`test_qa_member_question_readonly_run_reply_and_isolation`
  群内 2 条；`test_qa_injected_write_tool_rejected_and_clarify_off` 群内含开始回执 + 回答；
  `test_qa_single_flight_and_parallel_with_task_session` 运行中拒绝改断言 `GROUP_RUNNING_REPLY`
  引用 `om_q2`；`test_qa_error_replies_short_group_hint` 群内 2 条且失败提示引用 `om_err`；
  `test_qa_member_commands_and_empty_text` 确认非触发不发开始回执。
- 新增用例：开始回执与结果顺序（立即完成）、owner 任务 error 群内提示、owner 任务取消群内提示、
  `deliver_user_message` 打桩 `rejected` → 仅运行中提示、`completed` 空内容 → 失败提示、
  适配器 `send_text` 抛异常时开始回执失败不阻断 run/私聊汇报。
- 私聊回归：`tests/test_im_dm_continue.py` / `tests/test_im_multi_app.py` / `tests/test_im_channel_base.py`
  零改动全绿。

### 「完成」长什么样

- 定向批次（串行）：`tests/test_im_group_dispatch.py`、`tests/test_im_group_qa.py`、
  `tests/test_im_dm_continue.py`、`tests/test_im_multi_app.py`、`tests/test_im_channel_base.py` 全绿。
- 后端全量 pytest 串行全绿（本仓 pytest 必须串行）。
- 无前端改动（无需 `vite build`）、无迁移脚本、无新配置项。
- 真机验收：三渠道适配器零改动，本次仅单测/FakeAdapter 级验证；未做真机实测就如实标注未实测。

## 6. 明确不做

- 单条消息原地编辑更新为最终回答、或完成后撤回开始回执（需适配器新增更新/撤回能力）。
- 等待期超时心跳、进度/中间步骤提示、run 事件流转发到群。
- 群内 typing 状态/表情回执等非文字信号。
- 已绑定私聊续聊/私聊回执/私聊汇报的任何行为改动。
- 群内回执带 `【应用：<应用名>】` 标识。
- 确认/提问进入群内、owner 完整完成汇报进入群内（维持只私聊）。
- 新增配置项、数据库迁移、新适配器接口、ADR。
- 非 owner 触发写操作/任务通路的任何放开（不变，仍只有 owner）。

## 7. 补充说明

### 与既有文档的冲突与修订位置

1. `docs/specs/2026-12-17-im-group-qa.md` US-11 原写明「不发『已开始处理』回执」、§2 回报条
   「不私聊任何人，不发『已开始处理』回执」——本次推翻为「问答通路也发群内开始回执（不私聊）」，
   需就地修订并指向本规格。
2. `docs/specs/2026-12-16-im-channel.md` 多处「群里只发最终回答」「运行中 @ 拒绝并私聊提示」
   （§2 概述、US-07/US-10 附近、§4 决策 3/8/11 附近）需加修订注记指向本规格。
3. `docs/adr/0091-im-channel-trust-boundary.md` 决策 4 后果句「开始回执、失败/取消通知仍一律走私聊」
   需补修订注记（开始回执同时回群、失败/取消也有群内简短提示；完整汇报仍只私聊）。
4. `CONTEXT.md`「IM 渠道」「群绑定」已写入群内回执口径（2026-12-18）。

### 风险与已接受的取舍

1. **群里消息变多**：每次群内 @ 触发成功多一条开始回执，失败/取消多一条收尾；已确认接受，
   换取等待期可见性；不做心跳避免进一步噪音。
2. **开始回执同步 await 一次 `send_text`** 在启动 watcher 任务之前，触发处理路径略增一次网络往返；
   换取严格顺序保证；发送失败只记日志不阻断。
3. **群内可见失败的代价**：客户可见「本次处理未能完成/已取消」这类提示（不含内部原因）；
   完整原因仍只在私聊 owner。
4. **无原地更新**：群里会先后看到「处理中」与最终回答两条独立消息；跨渠道行为一致、零适配器改动，
   换取实现与真机验证成本最低。
5. **文案常量集中**：`GROUP_START_RECEIPT` / `GROUP_RUNNING_REPLY` / `TASK_FAILED_GROUP` /
   `TASK_CANCELLED_GROUP` 与既有 `QA_FAILED_GROUP` 集中在 `app/im/service.py`，测试逐字断言，
   避免散落硬编码。

### 需要触碰的既有文件（定位用，非拆票）

`app/im/service.py`（常量、owner 群聊分支、`_handle_group_qa`、`_launch_and_watch`、`_watch_run`）、
`tests/test_im_group_dispatch.py`、`tests/test_im_group_qa.py`（期望反转与新增用例）、
`docs/specs/2026-12-17-im-group-qa.md`、`docs/specs/2026-12-16-im-channel.md`、
`docs/adr/0091-im-channel-trust-boundary.md`。
（`CONTEXT.md` 已更新；`app/im/{feishu,dingtalk,wecom}.py`、`_handle_bound_dm`、`_dm`、
`_compose_report`、迁移、前端零改动。）

### 分期建议（供 to-tickets）

| 票 | 内容 | 阻塞 |
|---|---|---|
| 001 | `service.py` 常量 + `_launch_and_watch` 开始回执发送/顺序保证 + owner/问答两通路 started 接线 + running 预检/`rejected` 改群内统一提示 | — |
| 002 | `_watch_run` 失败/取消/空回答群内收尾提示（owner 任务通路）+ 发送异常兜底 | 001 |
| 003 | 既有测试期望反转 + 新增红线用例（顺序、非 started、拒绝、失败/取消/空回答、异常不阻断、私聊回归） | 001, 002 |
| 004 | 文档就地修订（问答规格 US-11、主规格、ADR-0091 注记） | 003 |
