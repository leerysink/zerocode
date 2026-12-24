# 澄清门禁豁免沙箱执行工具：触发集收窄到真正写盘的动作

ADR-0032 把澄清门禁从指令层升级为代码门禁，判据落在「动手改文件前」。实现里这道闸的触发集
不是按「是否写盘」定义，而是搭了确认档的便车：`loop._dispatch` 对 `confirm == CONFIRM_WRITE`
的工具在弹确认卡**之前**先过门禁（门禁挡在确认之前，避免用户吃了确认卡却发现没写）。
`run_python`/`run_shell` 因为要弹「执行确认」被钉在同一档，于是被连带拦下——尽管它们的沙箱
工作区只读挂载、`--network none`、无库凭据，本身不写任何文件。实际摩擦场景：用户丢一份
设计文档附件让 Agent 解析对照，Agent 第一步 `run_python` 读 docx 就被门禁挡回，白白多一个
「先收口再干活」的往返，而且收口文案说的「改文件前」与用户看到的「执行被拦」语义错位。

决定：**门禁触发集与确认档解耦**。`ToolSpec` 新增 `clarify_gate: bool = True` 字段，
`run_python`/`run_shell` 显式置 `False`；`loop` 的门禁判定改为 `confirm==CONFIRM_WRITE 且
clarify_gate`。豁免只免门禁、**不免写入确认卡**——沙箱执行前用户仍看得见要跑什么代码。
写盘类工具（`write_file`/`edit_file`/`delete_file`/`move_file`/`revert_change`/
`import_artifact`/`web_download`）保持默认受门禁。`clarify.WRITE_TOOLS` 死常量删除，
触发集权威移到注册表。

理由是爆炸半径可控：沙箱放行的只是「读 + 计算」，与 ADR-0032 原文「只读工具不受门禁影响，
否则模型无法在门禁内完成澄清」的本意一致——`run_python` 语义上就是接了个解释器的只读工具。
产物要落工作区必须走 `import_artifact`，它仍是 `CONFIRM_WRITE` 且受门禁，「收口前不可落盘」
这条硬边界没有被削弱。门禁语义从「未对齐别动手」收窄为「未对齐别写盘」，手册与 CONTEXT
里「第一次写文件动作前」的口径自此与代码一致（此前是实现比文案严）。

## 备选方案

- **把 `qa_run_python` 挂进主 run 当替代通道**：否决。它没有 confirm 档，等于同时绕过门禁与
  写入确认，模型会学会「run_python 被拦就换它」，门禁名存实亡；其预算（5 次/60s/32MB）与
  「产物不落盘」口径是按 IM 群只读问答钉的（ADR-0094），与主 run 不同形，还会撞
  「执行能力不进只读面」的红线。
- **所有 CONFIRM_WRITE 档一律不拦、门禁改挂到 handler 内部**：否决。触发集散回各 handler，
  回到「加一个写工具要记得到处补门禁」的老路；注册表单点声明才能被红线测试钉住。
- **保持现状、让模型先 clarify_done(already_clear) 再跑沙箱**：这是今天能走通的路，但把
  「读附件分析」也强制纳入收口仪式，与门禁自己宣称的「改文件前」不符；一次误拦的引导成本
  高于放行只读执行的风险。
- **给沙箱单独加「只读执行」新工具**：否决。与豁免位等价但多一个工具面，前端分组、llm 名单、
  QA/子 run 白名单都要连带动。

## 后果

- 门禁开启的会话里，收口前可以 `run_python`/`run_shell` 读附件、跑分析；`write_file` 等
  写盘动作与 `import_artifact` 产物落盘仍被拦。确认卡行为不变（`agent.write_confirm` 控制）。
- 触发集权威在注册表 `clarify_gate` 字段：将来新增执行类/写盘类工具要显式表态，漏声明默认
  受门禁（fail-closed 方向）。红线钉子：`test_agent_registry.py` 钉两件套豁免位与写盘名单
  受门禁、`test_agent_loop.py` 钉豁免行为与确认卡保留（已做变异验证：去掉 loop 的
  `spec.clarify_gate` 条件即红）。
- 顺带补齐的既有缺口（本 ADR 一并修）：主 run 与子 run 的分派入口此前不校验「工具已挂载」，
  未挂载工具被点名 tool_call 仍可执行（QA 只读侧 ADR-0094 已有白名单闸，主 run/子 run 是反向
  同形）。现 `ToolContext` 加 `mounted_tools`（由 `build_*_tools` 产出同源派生），`_dispatch`
  非只读分支与 `subrun._execute` 各在入口拦下未挂载工具，返回 `blocked_by: not_mounted`。
  判据与 schema 同源，杜绝「模型看不见却调得动」：`scope=qa` 执行器、关掉开关的 `clarify_done`、
  无 app 工作区下的应用级工具，以及子 run 里点名的写盘工具，一律不落 handler。
  红线钉子：`test_agent_loop.py` 三条主 run 拦截 + `test_agent_subruns.py` 子 run 写盘拦截
  （均已做变异验证：摘闸即红，子 run 摘闸可见 `write_file` 真落盘）。
