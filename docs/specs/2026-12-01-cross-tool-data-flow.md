# 跨工具数据流：数据件与输入件通道（2026-12-01）

- 决策依据：本票由对话共识发起；[ADR-0066](../adr/0066-sandbox-workbench-shell-ooxml-artifact-import.md)
  决策 7（`import_artifact`，产物出沙箱）是本票的对称先例；[ADR-0056](../adr/0056-run-python-isolated-sandbox.md)
  （沙箱围栏）、ADR-0031/0037（sidecar 与 run 收口清理）、ADR-0046（红线）不改
- 术语：CONTEXT.md「聊天附件」「预览页检查（preview_page）」「浏览器会话」「Python 沙箱」
  「沙箱命令面（run_shell）」「现场产物」「交互元素句柄（ref）」；本票新增
  「数据件（data artifact）」「数据引用（data ref）」「输入件（input artifact）」
- 前序规格：[2026-11-23-sandbox-workbench.md](2026-11-23-sandbox-workbench.md)（本票是它的续票，
  不重复其已成立的部分）

## 1. 问题陈述

平台的每个能力各自是一个封闭隔间：浏览器能力产出截图，模型拿得到图片但拿不到字节；聊天附件存平台
数据区，模型看得到图但沙箱读不到；沙箱只能读工作区（只读）与本次 run 的 scratch。于是出现一类
反复发生、每次都要单独拍板的断点：

**具体案例（本票的起票点）**：让平台生成一份 docx 报告并在其中嵌入页面截图——内容能生成，
图不能进。模型手里有图（content part 的 `image_url`），沙箱手里没有字节；截图虽然已落盘到
`data/browser_shots/<会话ID>/`（[browser_shot_service.py:26](../../app/services/browser_shot_service.py#L26)），
但 `run_python` 的触达面里没有它。聊天附件同理：存 `data/users/{uid}/chat_uploads/{sid}/`
（[attachment_service.py:60](../../app/services/attachment_service.py#L60)），只喂模型上下文，
不进沙箱。

**模式化**：这不是一次性的功能缺口，而是"能力 A 的数据要进能力 B"的结构性问题。平台已有三个
半成品——浏览器截图（落盘 + 会话鉴权 + 配额）、聊天附件（落盘 + DB 行）、`import_artifact`
（产物出沙箱的唯一通道）——但缺少统一的"数据引用"与"入沙箱物化"。每遇一个新的跨工具需求，
要么放弃，要么临时开一条专道（挂目录、放网络、塞工作区），而专道的数量随能力组合平方增长，
安全审查同理。**我们要在第一次就走对形态，避免下一次又被引诱去放宽围栏。**

## 2. 方案概述

原则一句话：**数据流不是通信流。平台是唯一搬运工，模型只拿不透明引用。**

- **数据件（data artifact）**：平台登记的数据对象（截图、聊天附件……），有来源类型、归属会话/用户、
  大小与生命周期；模型永远看不到宿主路径，只拿**数据引用**。
- **数据引用（data ref）**：不透明字符串，形如 `shot:<文件名>` / `upload:<附件ID>`。引用只用于
  **定位**，不构成授权——越权由平台按当前会话+当前用户判定（引用可猜测 ≠ 可访问）。
- **输入件（input artifact）**：`run_python` / `run_shell` 新增 `inputs` 参数（`[{ref, path?}]`）。
  平台在 `docker run` **之前**把引用解析成字节，拷进本次 run 的 scratch 子目录 `/scratch/inputs/<path>`；
  容器内脚本按普通文件读取（如 `python-docx` 的 `add_picture`）。
- **来源接入**：浏览器工具（`preview_page` 快检、`browser_step` 现场图）的结果里新增引用字段；
  聊天附件的模型侧表示里携带引用。存储格式与清理机制**一概不动**。
- **产物方向不变**：生成物仍走 `/scratch` → `import_artifact` 落工作区（
  [python_tools.py:282](../../app/agent/python_tools.py#L282)），本票不碰它。

典型链路：`preview_page`（得 `shot:` 引用）→ `run_python(inputs=[{ref:"shot:..."}])` 读
`/scratch/inputs/<图>` 嵌进 docx → 产物落 `/scratch` → `import_artifact` → 工作区可见可下载。

**不变式（本票的红线）**：`_sandbox_argv` 的挂载与网络一行不改（
[python_tools.py:138](../../app/agent/python_tools.py#L138)）；`import_artifact` 语义不变；
出口过滤不变；输入件只在本会话本用户内有效；无 inputs 时两个工具行为与现状逐字一致。

阶段划分：**P0 = 最小闭环**（两种来源 → `inputs` 物化 → 既有产物通道）；**P1 = 收敛**
（`artifact_service` 单点、工具注册表输入/输出声明、回归矩阵制度化）。

### 接缝（测试靶心）

| 关注点 | 复用的既有接缝 |
|---|---|
| 工具调度 | `execute_tool(ctx, name, args)` 不变，不新建 dispatch 缝 |
| 引用授权与解析 | 新增 `artifact_service.resolve(ctx, ref)` 单点：类型白名单、会话/用户归属、单件上限、读字节 |
| 物化 | `_run_sandbox`（[python_tools.py:175](../../app/agent/python_tools.py#L175)）在 `engine.docker` 前统一拷贝，`run_python`/`run_shell` 共用，防两份围栏分叉 |
| scratch 生命周期 | `_run_scratch` / `cleanup_run_scratch`（[python_tools.py:71](../../app/agent/python_tools.py#L71)、
[:87](../../app/agent/python_tools.py#L87)）+ 启动孤儿清扫，输入件副本随之生死 |
| 截图来源 | `shots.save` 返回值与两个工具的 `screenshot` 结果字段（[browser_tools.py:274](../../app/agent/browser_tools.py#L274)、
[browser_session_tools.py:747](../../app/agent/browser_session_tools.py#L747)），只加字段 |
| 附件来源 | `message_attachment` 行与会话归属（[attachment_service.py:60](../../app/services/attachment_service.py#L60)、
[:202](../../app/services/attachment_service.py#L202)），只加引用标注 |
| 沙箱围栏 | `_sandbox_argv` 与 `sandbox_egress` 原样，由既有红线测试钉住 |
| 产物落盘 | `import_artifact` + `resolve_in_workspace` + `is_protected` 原样 |

## 3. 用户故事

### 数据引用

- **US-01 快检截图带引用**：`preview_page` 结果的 `screenshot` 里新增数据引用字段（形如
  `shot:<文件名>`，与既有 `url` 并存）；结果里**不出现**数据区宿主路径。
- **US-02 走查现场图带引用**：`browser_step` 自动补图与显式 `screenshot: true` 走同一条补图路
  （`_capture_shot`），结果同样带引用；两处引用形状一致。
- **US-03 聊天附件带引用**：模型侧附件表示（`image_url` part 之外的标注位）携带
  `upload:<附件ID>`；标注不携带存储路径，不影响图片 part 的既有顺序与渲染。
- **US-04 引用不透明**：模型只能原样回传引用；平台按"类型前缀 + 合法载荷"白名单解析，
  不把引用当路径拼接。模型自造的前缀/载荷（含 `/`、`..`、盘符、URL）一律按非法引用拒绝。
- **US-05 引用不构成授权**：解析时按 `ctx` 的当前会话 + 当前用户校验归属；跨会话、跨用户的
  引用即使在磁盘上存在文件也拒（防 IDOR：可猜测 ≠ 可访问）。
- **US-06 失效引用可读报错**：引用不存在、已被会话配额淘汰、随会话清理 → `ToolError` 带可读
  原因（如「该截图已随会话配额淘汰，请重新截图」），不是裸 `FileNotFoundError`。

### 输入件物化

- **US-07 `run_python` 接 `inputs`**：入参新增 `inputs` 数组（`[{ref, path?}]`，可缺省）。
  缺省时 argv、挂载、行为与现状逐字一致；非法形状（非数组、缺 `ref`、超条数）→ `ToolError`。
- **US-08 `run_shell` 同一契约**：同参数、同物化实现、同错误语义——两个工具的围栏共用一处，
  不允许只在一个工具上实现。
- **US-09 先物化后启动**：所有输入件副本在 `engine.docker run` 之前写入
  `/scratch/inputs/<path>`；容器启动时文件已存在且可读（测试用 docker 桩在 run 时刻断言磁盘）。
- **US-10 目标路径规则**：`path` 缺省取来源文件名（先净化：只留 basename，剥离分隔符与怪异字符）；
  显式 `path` 必须是相对路径、各段非空、不得绝对、不得含 `..`；同一 run 内重复目标
  （净化后同名）→ 拒。目录按需创建，仍只落在 `/scratch/inputs/` 之下。
- **US-11 单件上限**：按来源类型执行既有上限（截图 5MB；聊天附件沿用 5MB/张与既有格式白名单）；
  超限 → 启动前 `ToolError`，不拷贝半个文件。
- **US-12 总量配额**：输入件总字节计入 scratch 的 100MB 配额；超限在启动前拒绝并给可读原因，
  不留给容器跑到一半才失败。
- **US-13 快照语义**：引用在 run 开始时解析一次；源随后被淘汰/删除/改写不影响本次副本。
  平台**不挂载**来源目录、不做实时同步——要新版本就再跑一次。
- **US-14 随 run 收口清理**：输入件副本随 scratch 在正常结束/取消/报错三条出口删除；
  进程崩溃留下的残目录归既有孤儿清扫（`zc-pysandbox-*` 前缀）管。副本**不进 artifacts
  产物清单**（输入是喂进去的数据，不是本次产出；ADR-0075 决策 3）。
- **US-15 端到端图文 docx**：`preview_page` 或 `browser_step` 出图 → `run_python(inputs=...)`
  用 `python-docx` 的 `add_picture("/scratch/inputs/<图>")` 嵌图 → 产物写 `/scratch` →
  `import_artifact` 落工作区 → 文件树可见、`/fs/download` 可下载。

### 围栏与安全

- **US-16 沙箱 argv 零变化**：挂载仍只有工作区只读（+`deploy/` 遮蔽）与 scratch；不新增宿主
  目录挂载、不新增 `-v`、不加 cap；既有 argv 不变式测试保持绿并扩一条"输入件不改变 argv"。
- **US-17 只认数据引用**：`inputs` 里的绝对路径、`..` 穿越、URL、内联字节/`content` 字段一律拒。
  **输入件通道不得成为绕过工作区围栏的任意文件读取通道**（与 `import_artifact` 拒宿主绝对路径
  同一条理由，本票最关键的安全断言）。
- **US-18 产物方向不动**：`import_artifact` 仍只收本次 scratch 内相对名，不能引用数据引用；
  既有入参围栏矩阵测试原样通过。
- **US-19 出口过滤不动**：沙箱仍仅公网；本票不触碰 `sandbox_egress` 的网段表与规则。
- **US-20 模型可见出口不泄路径**：工具结果、执行卡、提示词里只有引用与文件名，不出现
  `data/...` 宿主路径。
- **US-21 无新增确认闸**：把本会话（本人）的数据读进沙箱不属于新的信任跨越（沙箱已是执行区，
  模型已能看到这些数据）；不新增 `CONFIRM_WRITE` 之外的门。接受的风险记录在 ADR（见 §7）。

### 注册表 / 提示词 / 前端

- **US-22 schema 最小扩**：仅 `run_python` / `run_shell` 的 schema 增 `inputs`（条数上限 10、
  单条 `path` ≤256 字符）；其余工具 schema 零变化。
- **US-23 红线测试修订**：forbidden props 断言对两个沙箱工具豁免 `inputs`（与 `code` 同等待遇）；
  forbidden 工具名单与其余工具禁用 props 不动。
- **US-24 提示词**：`build_python_prompt` 增输入件用法（引用从哪来、落在 `/scratch/inputs/`、
  只可引用本会话数据）与 docx 嵌图链路；不改动网络/围栏相关表述。
- **US-25 前端**：执行卡/确认卡展示输入件名（不展示宿主路径），实时态/已答态/刷新后历史三态一致；
  **不新增卡片类型**。
- **US-26 注册表钉住**：两工具的分组、`confirm` 档、`scope`、`pass_confirmed` 均不变；
  既有同名同序钉法原样通过。

### 收敛与治理（P1）

- **US-27 `artifact_service` 单点**：引用解析、归属鉴权、类型/大小上限、读字节的唯一实现；
  截图与附件两个来源适配器都走它；**存储目录与文件格式不变**（不迁移、不建新表）。
- **US-28 注册表声明输入/输出**：工具元数据可声明"吃哪些数据件类型、产哪些"；新能力默认按声明
  组合接入。本期先落两个沙箱工具 + 两种来源，其余工具只留字段不改造。
- **US-29 审计**：每次物化记一条日志（会话、用户、来源类型、字节数、条数），**不记内容**；
  便于事后追溯"什么数据进过沙箱"。
- **US-30 回归矩阵**：跨会话/跨用户引用、路径穿越、绝对路径、URL、内联字节、超单件、超总量、
  失效引用、重复目标、未知前缀 + argv 不变式 + `import_artifact` 原红线，全部固化为测试。

## 4. 已定决策（对话共识，不翻案）

| 决策点 | 结论 |
|---|---|
| 本质 | **数据流不是通信流**：跨能力需求先缩成"一份数据快照"，再谈载体 |
| 搬运工 | 平台唯一；工具之间不直连、沙箱不访问浏览器 sidecar、不开宿主网络 |
| 引用形状 | 不透明字符串：`shot:<文件名>`、`upload:<附件ID>`；模型原样回传，不解析 |
| 引用与授权 | 引用只定位；授权按当前会话 + 当前用户判定；可猜测 ≠ 可访问 |
| 物化位置 | `/scratch/inputs/<path>`；`docker run` 之前由平台拷贝 |
| 挂载与网络 | **零变化**：不新增宿主挂载、不动 egress、不动 `_sandbox_argv` |
| 来源范围 | 本期仅浏览器截图（快检 + 走查）与聊天附件；工作区文件不需要（已可直接读）；新来源须登记 |
| 作用域 | 本会话 + 本用户；无跨会话共享、无公共资产 |
| 语义 | 快照（run 开始解析一次），非挂载、非流式、非实时 |
| 配额 | 既有单件上限 + 输入件总量计入 scratch 100MB |
| 生命周期 | 副本随 scratch 收口删除；原件随既有会话清理/配额淘汰 |
| 确认 | 不新增确认闸（沿 US-21 的论证） |
| 错误语义 | 引用/参数问题 → `ToolError`（模型可修）；平台读取故障 → `ok:false` 平台故障 |
| 兼容 | 无 `inputs` 时两工具行为与现状逐字一致 |
| 阶段 | P0 最小闭环（US-01..26）；P1 收敛与治理（US-27..30） |

技术兜底默认值（实现期可调，非访谈结论）：`inputs` ≤10 条、单条 `path` ≤256 字符、
物化目录固定 `/scratch/inputs/`。

## 5. 测试决策

docker 一律替身桩（沿 `tests/test_python_tools.py` 既有桩法），真容器走手工矩阵。

| 接缝 | 测试 | 覆盖 |
|---|---|---|
| `artifact_service.resolve` | 新增 `tests/test_artifact_service.py` | US-04..06、US-11、US-27：引用矩阵、归属鉴权、前缀白名单、上限 |
| `execute_tool(ctx, "run_python"/"run_shell", args)` | `tests/test_python_tools.py`（扩） | US-07..14：桩内断言 run 时刻 `/scratch/inputs/` 已有文件；路径净化矩阵；配额；清理；argv 不变式 |
| 截图引用接入 | `tests/test_web_tools.py`、`tests/test_browser_session_tools.py`（扩） | US-01..02：两种截图结果带引用、形状一致、无宿主路径 |
| 附件引用接入 | 消息/loop 注入测试（扩） | US-03：模型侧表示带 `upload:` 引用、不影响图片 part 顺序 |
| 红线 | `tests/test_preview_tools.py`、`tests/test_python_tools.py` | US-16、US-23：props 豁免仅两工具、挂载快照不变、`import_artifact` 围栏原样 |
| 出口过滤 | `tests/test_sandbox_egress.py`（不动） | US-19：本票零触碰的回归 |
| 前端 | `ChatMessages` / 执行卡既有测试（扩） | US-25：输入件名展示、三态一致 |
| 端到端 | 手工矩阵（真容器） | US-15：截图 → docx 嵌图 → `import_artifact` → 文件树下载 |

手工矩阵（真容器，逐项留证）：`preview_page` 得引用 → `run_python(inputs)` 读到
`/scratch/inputs/` → docx 嵌图成功 → `import_artifact` 落盘 → `/fs/download` 可下载；
`browser_step` 现场图同链路；`upload:` 引用同链路；跨会话引用被拒（文件在但会话不匹配）；
`../` 与绝对路径被拒；超 5MB 图被拒；失效引用报可读错；无 `inputs` 的老脚本行为不变。

**完成定义**：pytest 全量**串行**绿（共享 `zerocode_test` 库并发会死锁）＋ vitest
`--maxWorkers=4` 绿 ＋ 手工矩阵逐项过 ＋ 典型链路实测一遍。

**最容易实现成假绿的三处**（审查重点）：

1. **物化接线只测纯函数**：`resolve` 有测试 ≠ `_run_sandbox` 真在 `docker run` 之前拷了文件。
   按变异测试钉接线：注释掉拷贝步骤，测试必须红。
2. **只查存在、不查归属**：跨会话引用能读到——用两个会话的夹具，文件存在但归属不匹配必须拒。
3. **把 `inputs` 实现成新挂载**：argv 悄悄多一个 `-v` 或把来源目录挂进容器——argv 快照
   不变式必须把它钉红。

## 6. 明确不做

- 网络放行、宿主目录挂载、`docker.sock`、特权/`CAP_SYS_ADMIN`——围栏一行不动
- 通用数据总线一次做全：本期只两种来源（截图/附件）与一个消费者（沙箱）；模型上下文、
  工作区落盘、商店截图等统一接入留后续按类型登记
- 跨会话/跨用户/公共资产共享、引用转授权
- 流式或挂载式实时访问（长时浏览器会话仍走既有工具面，不让沙箱直连 sidecar）
- `inputs` 收内联字节/`content`、URL 拉取、宿主绝对路径
- 新工具名或新确认卡（`inputs` 只是两个既有工具的新参数）
- 缩略图/压缩/格式转换管线；>5MB 图片；视频/音频作为输入件
- 数据件的新持久化机制（沿用截图目录与 `message_attachment` 的既有存储与清理）
- `import_artifact` 语义变更（仍 scratch-only、仍不可回滚）
- 子 run 收录（沙箱工具本就不在 `SUBRUN_TOOL_NAMES`，ADR-0052 不变）

## 7. 补充说明

- **与 ADR-0066 决策 7 对称**：产物出沙箱走 `import_artifact`，输入进沙箱走 `inputs`；
  两端同一条哲学——只认平台登记的相对名/引用，不收宿主路径与内容直传。本票应配一条新 ADR
  记录"数据件 + 数据引用 + 输入件物化"的总决策，ADR-0066 决策 7 是它的先例。
- **接受的风险，要写进 ADR**：输入件进入一个有公网出口的沙箱，等于本会话用户数据的
  **全保真外发通道**（截图/附件 → 脚本 → 公网）。增量论证：这些数据模型本来就能看到
  （`image_url` / 页面文本），差别只是保真度与自动化程度；作用域仍是"本用户本会话 → 平台沙箱"，
  没有新增跨信任域。若未来接入模型看不到的敏感件（如未展示的附件），必须重新评估确认闸。
- **术语冲突提醒**：CONTEXT.md 里「句柄」已指浏览器交互元素 ref，「现场产物」已指部署根运行期
  路径，`import_artifact` 的「产物」也另有含义。讨论本功能时必须写全名——「数据引用」
  「输入件」「数据件」，不裸写「句柄」或「artifact」。
- **失效节奏**：截图按单会话 20 张/50MB 淘汰最旧（[browser_shot_service.py:14](../../app/services/browser_shot_service.py#L14)），
  附件按上传/发送生命周期清理。引用按 run 开始时刻解析，长链路（先走查、后多处生成文档）建议在
  生成文档的那次 `run_python` 里一次性 `inputs` 全带，别跨多次 run 引用。
- **打包/部署零变化**：不新增镜像、不新增容器、不新增宿主前置；交付自检探针不用动。
- **前端零新卡**：执行卡里展示输入件名即可；确认卡文案沿既有执行确认族。
- **与浏览器 sidecar 的边界**：sidecar 仍只被后端调用，沙箱与 sidecar 永不互通——这正是本方案
  要维持的边界，也是"模型与沙箱不通信"的正确解法：由平台在中间搬运字节。
