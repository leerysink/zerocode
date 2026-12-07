# 聊天附件放开类型：图片附件 / 文件附件（chat file attachment）规格说明

- 日期：2026-12-07
- 决策依据：[ADR-0076](../adr/0076-chat-attachment-any-type-file-artifact.md)
- 术语真源：[CONTEXT.md](../../CONTEXT.md) 的「聊天附件」「图片附件 / 文件附件」「回显口径」「数据件 / 数据引用 / 输入件」「办公文档」
- 承接：[2026-10-29-chat-image-input.md](2026-10-29-chat-image-input.md)（本规格改写其类型白名单与合计预算口径）、
  [2026-12-01-cross-tool-data-flow.md](2026-12-01-cross-tool-data-flow.md)（输入件上限由常量改分档）

## 1. 问题陈述

聊天入口只收 PNG / JPEG / WebP / GIF，闸同时钉在四处：前端 `ACCEPTED_IMAGE_MIMES`（[frontend/src/utils/imageAttachments.js:9](../../frontend/src/utils/imageAttachments.js#L9)）、
`<input accept>`（[frontend/src/components/ChatInput.vue:258](../../frontend/src/components/ChatInput.vue#L258)）、
上传接口的 `content-type.startswith("image/")` 与魔数嗅探（[app/api/attachments.py:37](../../app/api/attachments.py#L37)、[同文件:60](../../app/api/attachments.py#L60)）、
服务层 `ALLOWED_IMAGE_MIMES`（[app/services/attachment_service.py:20](../../app/services/attachment_service.py#L20)）。

而沙箱侧早已到位：ADR-0066 把 python-docx / openpyxl / python-pptx / pandas 预装进镜像，ADR-0075 开了
`upload:<附件ID>` → `inputs` 物化通道（[app/services/artifact_service.py:37](../../app/services/artifact_service.py#L37)）。
**能力已就位，入口只收了图片。** 用户手上一份 docx 需求文档或导出的 HTML 报告，当前唯一出路是先写进工作区
（污染文件树与 `source_hash`、还要过写确认），或者把正文复制粘贴进聊天。

第二个问题必须同批处理：附件与平台控制台同源，读取接口对 owner 与 `collaborator` 都开放
（[app/services/app_service.py:446](../../app/services/app_service.py#L446)），全仓库没有任何 CSP 头，而
[app/api/attachments.py:90-97](../../app/api/attachments.py#L90-L97) 按库中 `mime` 做 `inline` 回显。一旦允许
`text/html` 原样回显，就是跨用户的同域存储型 XSS。

## 2. 方案概述

1. **上传层零类型判定**：任何格式都收。魔数嗅探从「拒绝的闸」降级为「分档的判据」。
2. **两档附件**：魔数命中四种图片签名者＝**图片附件**，其余一律＝**文件附件**。分档结果落库成
   `message_attachment.kind`（`image` / `file`），是全链路唯一的分档真源——前端渲染、模型上下文、
   回显、输入件上限都读它，不允许各自再判一遍。
3. **文件附件不进模型上下文**：只在用户消息尾部登记一行「文件 ×m + `upload:<ID>`」，由模型自己经
   `run_python` / `run_shell` 的 `inputs` 物化后解析。平台不代解析。
4. **回显分档**：图片附件保持真实 MIME `inline`；文件附件一律 `octet-stream` + `attachment`（强制下载）。
5. **预算分档**：图片档数字一律不动；文件档单开（单件 ≤20MB、≤4 件、不占图片的内联与合计预算）。
6. **视觉门禁只管图片附件**：纯文件附件消息对非视觉模型可发。

改动只跨**两个既有接缝**，不新建接缝：
- 后端接缝＝「上传 → 绑定 → 送给模型的 messages」这条链（沿用 `test_attachments_api.py` /
  `test_agent_image_history.py` 的靶心）；
- 前端接缝＝`utils/imageAttachments.js` 的纯决策函数 + `ChatInput` / `ChatMessages` 的渲染分档。

## 3. 用户故事

### A. 上传入口与校验

- **US-01**：用户在选择器里能挑任意类型的文件（不再只有四种图片）。`<input type="file">` 去掉 `accept`
  限定并保留 `multiple`。
- **US-02**：用户把 docx / xlsx / pptx / html / zip / 无扩展名文件拖进输入框，都能进入待发区，不出现
  「不支持的文件类型」。
- **US-03**：前端只对「候选图片」走压缩链。判据是客户端 `file.type` 命中四种图片 MIME 之一；命中即沿用
  现有压缩参数（长边 2048、目标 1.5MB、质量阶梯），未命中则**原样字节上传、不猜、不解码**。
- **US-04**：图片附件的前置校验与文案不变（最多 4 张、源图 ≤20MB、压缩后 ≤5MB、合计 ≤10MB）。
- **US-05**：文件附件受独立闸：单件 ≤20MB、单条 ≤4 件。超限提示分别说「文件」而不是「图片」。
- **US-06**：0 字节文件被拒，提示「文件内容为空」（去掉「图片」字样）。
- **US-07**：文件名消毒沿用 `safe_filename`（剥路径、去控制字符、截 120）。有扩展名的文件**保留原扩展名**
  入库，模型与前端都靠它辨认格式；无从得知时文件附件兜底名为 `file`（不带扩展名）、图片附件兜底
  `image<嗅探扩展名>`。
- **US-08**：粘贴行为不变——剪贴板里的图片仍走原路径。文件不承诺剪贴板读取。
- **US-09**：上传不再受 `Content-Type` 拒绝。[app/api/attachments.py:36-38](../../app/api/attachments.py#L36-L38)
  的 `image/` 前缀检查删除；分档一律以魔数为准，客户端声明的 `Content-Type` 不参与任何判定。

### B. 分档与落库

- **US-10**：`message_attachment` 新增 `kind` 列（`image` / `file`），由服务端在上传时按魔数写定，之后
  任何环节不得重判或改写。
- **US-11**：`mime` 列语义收紧为「平台判定」：图片附件存嗅探出的 `image/*`；文件附件恒存
  `application/octet-stream`，**不落客户端声明值**。
- **US-12**：存量行全部是图片，迁移用 `NOT NULL DEFAULT 'image'`，免回填、无需数据脚本。
- **US-13**：预上传的暂存体积按档分开统计。`staged_bytes`（[app/services/attachment_service.py:113](../../app/services/attachment_service.py#L113)）
  现在把所有未绑定附件求和后与图片的 10MB 比——不改会让一个 20MB 文件把该会话的图片通道全部堵死。
  改为按 `kind` 分别统计并各自比对本档预算。
- **US-14**：`load_bindable` 的拒绝项按档改写：数量分档计（图片 ≤4、文件 ≤4）、单件按档限
  （5MB / 20MB）、合计 10MB 只约束图片；`mime not in ALLOWED_IMAGE_MIMES` 这条拒绝删除。
- **US-15**：上传接口的流式大小闸先按较大档（20MB）收下，收完再嗅探定档；定档为图片且 >5MB 时回 413
  并说明「单张图片不能超过 5MB」。这是刻意的顺序，写进注释免得后人当 bug 修。

### C. 发送与模型上下文

- **US-16**：混合消息在模型上下文里走**双桶**。图片桶一字不改（`image_url` part、`[图片缺失：名]`、
  内联预算挤占、`upload:` 引用行）；文件桶新开一句追加在同一消息尾部：
  `[文件 ×m：a.docx, b.html]；数据引用（可作 run_python/run_shell 的 inputs）：upload:12（a.docx），upload:13（b.html）`。
- **US-17**：**纯文件附件、无文字**的消息，content 仍是**字符串**，不得因为带附件就转成多模态 parts 数组
  ——否则非视觉模型会吃到非法形状。只有含图片附件时才走数组。
- **US-18**：文件桶永不退化。图片被内联预算挤成占位时，文件桶照旧列全（它不吃 token）。
- **US-19**：一条消息同时带图片和文件时，两桶各自成立，顺序固定为「文字 → 图片 parts → 图片引用行 → 文件桶行」，
  实时流与刷新后历史同构（沿用既有不变式）。
- **US-20**：视觉门禁只管图片附件。服务端两处（新 run 预校验 [app/api/ws.py:290](../../app/api/ws.py#L290) 与
  插话分支 [app/api/ws.py:250](../../app/api/ws.py#L250)）改为「仅当本条 `attachment_ids` 中含图片附件时」
  才要求 `supports_vision`。纯文件消息在非视觉模型下可正常发送。
- **US-21**：基础提示词规则 10 从「只讲图片」扩成两档：图片附件＝消息里的 `image_url`；文件附件＝
  不占工作区路径、平台不代解析、需经 `run_python` / `run_shell` 的 `inputs` 物化后自行解析，并点名
  办公三件对应 python-docx / openpyxl / python-pptx。两处一起改：
  [app/agent/prompts.py:46-49](../../app/agent/prompts.py#L46-L49) 与 `inputs` 参数描述
  （[app/agent/registry.py:312](../../app/agent/registry.py#L312)）。不做成技能——平台默认能力不能住在用户能删掉的地方。

### D. 沙箱输入件

- **US-22**：文件附件的数据引用与图片附件同形（`upload:<附件ID>`），沿用 ADR-0075 的「只定位、不构成授权」
  与按会话归属判定；不新增第二种引用前缀。
- **US-23**：输入件物化上限**按档取值**：图片 5MB、文件 20MB
  （[app/services/artifact_service.py:57](../../app/services/artifact_service.py#L57) 现在用单一常量
  `MAX_ATTACHMENT_BYTES` 卡所有附件，20MB 的 pptx 会在解析这一步被卡死）。超限回模型可读原因。
- **US-24**：沙箱围栏零变化——挂载、egress、`import_artifact`、一次性容器、scratch 收口清理一律不动。
  旧行 `kind` 缺失时按图片口径处理（迁移默认值已保证不会出现）。

### E. 回显与安全

- **US-25**：`GET /api/attachments/{id}` 按 `kind` 分档回显：图片＝真实 MIME + `inline`（不变）；
  文件＝`application/octet-stream` + `Content-Disposition: attachment; filename*=UTF-8''<消毒后名>`。
  保留 `nosniff`，缓存头不变。
- **US-26**：分档即事实，回显不再二次判类型——不查扩展名、不看客户端声明，避免「库里是 image、响应想当
  file」这类漂移。
- **US-27**：一条红线测试钉住安全语义：上传一段含 `<script>` 的 HTML 作为附件，读取响应必须以
  `attachment` 开头且 `Content-Type` 为 `application/octet-stream`；同一测试断言图片仍是 `inline`。
  目的是防止将来有人「顺手」把回显改回按真实 MIME。

### F. 前端呈现

- **US-28**：待发区与气泡统一成「附件条」，按后端返回的 `kind` 分档渲染：图片＝现有 56px 缩略图；
  文件＝文件卡（扩展名角标 + 完整文件名 + 大小 + 下载）。
- **US-29**：文件卡的下载用同源 `<a :href="a.url" :download="a.filename">`，不新增接口——后端已回
  `attachment`，浏览器直接落盘。
- **US-30**：计数徽标拆两套（图片 `n/4`、文件 `n/4`）；两档各自计满不影响另一档。
- **US-31**：`!visionSupported` 的输入框拦截与黄色告警只对图片附件生效（[frontend/src/stores/chat.js:633](../../frontend/src/stores/chat.js#L633)、
  [frontend/src/components/ChatInput.vue:37](../../frontend/src/components/ChatInput.vue#L37)）。
- **US-32**：历史气泡里非图片附件不再喂 `<a-image>` 预览（[frontend/src/components/ChatMessages.vue:256](../../frontend/src/components/ChatMessages.vue#L256)），
  改走文件卡。
- **US-33**：发送失败重试（`retryLastMessage`，[frontend/src/stores/chat.js:733](../../frontend/src/stores/chat.js#L733)）对两档都成立：
  重新拉 blob 再上传，后端会按魔数重新定档。提示文案改「附件重新上传失败」。

### G. 连带口径

- **US-34**：首条消息自动命名按档取前缀：图片件＝「图片：文件名」（不变），文件件＝「文件：文件名」。
  现在前缀写死在 [app/services/session_title_service.py:34](../../app/services/session_title_service.py#L34)。
- **US-35**：所有面向用户的「图片」字样按档改写：前端校验提示、后端 400/413 文案、
  `MAX_ATTACHMENTS_PER_MESSAGE` 相关提示。数据库列名、既有函数名不为此重命名。
- **US-36**：文档三处同步：本规格 + ADR-0076 已落；[docs/user-manual.md](../user-manual.md) 的聊天附件一节
  改写为两档口径；旧规格 [2026-10-29-chat-image-input.md](2026-10-29-chat-image-input.md) 的类型白名单处
  加一行指向本规格的修订说明（不改其正文结论）。
- **US-37**（审查补录）：压缩摘要器喂给模型的历史行同样按档标注——`[图片 ×n：…]` 与 `[文件 ×m：…]`
  分开，且自动压缩阈值的图片等价字符（`IMAGE_CHAR_EQUIVALENT`）**只按图片附件计**。
  否则摘要会声称读过文档，而一个 20MB 的 pptx 还会按 4000 字符虚增图片预算。
  同样地，摘要器提示词里的「文件名不等于内容」要同时覆盖两种档。

## 4. 已定决策

| # | 决策 | 否决的备选 |
|---|---|---|
| 1 | 任意类型全收，零类型判定 | 枚举白名单（图片+办公三件+文本类）；html 无魔数会让「类型以魔数为准」断档 |
| 2 | 魔数只分档、不拒绝 | 扩展名优先+魔数兜底（后缀可伪，冲突时谁赢需再加规则） |
| 3 | 仅图片 inline，其余强制下载 | 文本类按 `text/plain` 内联；全类型 inline + CSP sandbox；附件独立域 |
| 4 | 文件附件只给数据引用，模型主动解 | 文本类自动内联；全类型平台代解析（每传一起容器、token 不可控、违背「不静默降级解析」） |
| 5 | 图片档数字全不动，文件档单开 20MB / 4 件 | 统一放宽；只改文案；文件不设体积上限 |
| 6 | 单入口，缩略图 / 文件卡自动分档 | 「图片」+「文件」两个按钮；图标占位；文件卡内嵌预览 |
| 7 | 引导烘进基础 prompt + 工具描述 | 只改引用标注行；再加一段完整套路；做成技能 |
| 8 | `kind` 列 + 输入件上限按档取值 | 输入件统一 20MB（图片 ≤5MB 会从硬保证退化成推论） |
| 9 | 保留空文件拒绝，不建类型黑名单 | 可执行/安装类黑名单（挡不住真实信任跨越，只破坏「不设限」口径） |
| 10 | `mime` 列只存平台判定值 | 存客户端声明（不可信输入直接进回显面） |

## 5. 测试决策

**后端（pytest，本仓必须串行——共享 `zerocode_test` 库并发 TRUNCATE 会死锁）**

- 主接缝＝HTTP 上传 + 「绑定后送给模型的 messages」，不新增私有函数级测试面。
- `tests/test_attachments_api.py`：新增分档（html/docx → `kind=file`、`mime=octet-stream`）、0 字节拒、
  文件 20MB 闸、图片 5MB 闸后置、`staged_bytes` 分档互不阻塞。
- **US-27 红线**（同上文件）：含脚本的 HTML 附件读取响应必须 `attachment` + `octet-stream`，图片必须 `inline`。
  这是本规格唯一的安全断言，写成独立用例便于将来定位。
- `tests/test_attachment_service.py`：`load_bindable` 分档数量/大小/合计；`ALLOWED_IMAGE_MIMES` 拒绝路径移除。
- `tests/test_agent_image_history.py`：双桶形状——纯文件消息 content 是字符串（US-17）、混合消息段序固定
  （US-19）、文件桶不退化（US-18）。
- `tests/test_artifact_service.py`：20MB 文件可物化、图片仍受 5MB、超限错因可读。
- `tests/test_ws.py`：非视觉模型 + 纯文件消息可发送（US-20）；含图片附件仍被拦。注意本仓已知坑：
  `AgentRunner` 加 kwarg 会静默挂死 WS 测试，Spy 签名要同步。
- 迁移：`changelog/V20261207_01_chat_attachment_kind.sql` 需重放安全（`ADD COLUMN IF NOT EXISTS`）。
  `build-output/init.sql` 由 `scripts/build_output.py` 的 `synth_init_sql` 合成，**不手改**。

**前端（vitest，全量用 `--maxWorkers=4`）**

- `frontend/src/utils/imageAttachments.test.js`：候选图片判定、文件档校验分支、计数分档、非图片不走压缩。
- `frontend/src/composables/useImageAttachments.test.js`：两档并发上传、失败与重试、切会话中止。
- `ChatInput.test.js` / `ChatMessages.test.js`：缩略图 vs 文件卡分档、双计数、非视觉模型下文件消息可发。
- `chat.test.js`：本地视觉门禁只拦图片附件；`retryLastMessage` 对文件成立。
- 本仓已知坑：VTU 二次 mount、共享监听器需 autoUnmount、happy-dom 的 CSS/text 限制、桩 props 要类型化 Boolean。

**「完成」的判据**

1. 后端相关用例（attachment / artifact / agent_image_history / ws）与前端相关用例全绿；
2. 真机验收三件：拖入一个带插图的 pptx → agent 起沙箱读出正文要点；拖入一个 html → 气泡是文件卡、
   点开落盘且**不执行脚本**；切到非视觉模型 → 纯 docx 消息能发出去；
3. `docs/user-manual.md` 与旧规格修订说明已改。

## 6. 明确不做

- **不代解析**：不起容器抽文本、不做「发送时预解析」、不给 docx 生成预览页。
- **不碰沙箱围栏**：挂载、egress 网段表、`import_artifact`、一次性容器、scratch 生命周期一律不动。
- **不做独立附件域 / CDN**：同源 + 强制下载已封住本票引入的 XSS 面，域隔离留作将来变体。
- **不新增 `app_config` 配额键**：附件上限沿用写死常量（与现状一致，不混进平台默认配置体系）。
- **不改工作区 `@"path"` 引用链**：那是另一条既有通道（提示词规则 7 的 `<file>` 内联），本票不扩不缩。
- **不做剪贴板文件读取**：粘贴仍只对图片。
- **不动图片压缩参数**：长边 2048、目标 1.5MB、质量阶梯、20MB 源图闸全部保持。
- **不做 `.doc` / `.xls` / `.ppt` 转换**：零判定会让它们上传成功，但沙箱解析必然失败——
  「明确拒绝并引导另存为 OOXML 新格式」从此是**解析层的说法**，不是上传层的闸。
- **不做 PDF 预览与渲染**：PDF 只作为不透明文件附件存在。
- **不改归属与授权模型**：上传仍仅 owner，读取仍 owner + `collaborator`，引用仍按会话判定。
- **不做附件跨会话复用、永久归档、配额统计页**。

## 7. 补充说明

- **安全变更必须与放开类型同批落地**。若分两次提交，中间态里存在一个可利用的同域存储型 XSS
  （owner 上传带脚本的 HTML、被共享者点开）。这是本规格不允许拆成「先放开、后续再补安全」的原因。
- **前后端分档判据是刻意不对称的**：前端用 `file.type` 猜「要不要压缩」，后端用魔数定「是哪一档」。
  极端情况下（伪装 MIME）前端压了一张后端认定为文件的字节流，表现为「卡片是文件卡、体积是压缩后的」——
  无功能损害，接受该代价，换取不做浏览器端魔数读取的复杂度。
- **磁盘占用面扩大是明确接受的**：单条消息最多 4 个 20MB 文件，清理机制沿用（未绑定 24h、删会话清目录）。
  文件附件不占模型 token，只占数据区。
- **`inputs` 体量已实测（2026-12-07，探针 `.scratch/chat-file-attachment/measure_inputs.py`）**：
  真正的约束不是容器限额，而是既有的 `SCRATCH_BYTES_CAP = 100MB`（`app/agent/python_tools.py:39`）。
  5 × 20MB = 100MB 物化 + 一次容器执行 **1.9s、exit 0**，容器内字节与库里 `size_bytes` 逐字节相符；
  10 × 20MB = 200MB 在物化前就被总量闸拒掉（3.6s 返回，scratch 零写入），错因是模型可自修的
  「输入件总量超出 scratch 配额，请减少输入件」。因此**不需要收紧文件单件 20MB 上限**——
  一条消息的额度（4 × 20MB = 80MB）恒在配额之内，只有跨多条消息累计才会撞闸。
  容器的 `--memory 1g / --cpus 1 / --pids-limit 256` 是脚本执行限额，与 scratch 占用无关。
- **不改列名与函数名**：`MAX_ATTACHMENT_BYTES`、`sniff_image_mime`、`ALLOWED_IMAGE_MIMES` 等既有标识符保留
  （前者语义变窄、后者降级为分档表），避免一次功能改动带上全库改名噪声。新增常量建议 `MAX_FILE_BYTES`、
  `MAX_FILES_PER_MESSAGE`、`KIND_IMAGE` / `KIND_FILE`。
- **`for_llm` 现在对每个附件都构造 `data_url`**（[app/services/attachment_service.py:199-205](../../app/services/attachment_service.py#L199-L205)）。
  放开类型后必须按 `kind` 跳过文件附件——把 20MB 的 pptx 转成 base64 塞进 `for_llm` 返回值既无意义又会
  放大内存与带宽，这是本票最容易漏的一处。
- 本规格是垂直切片友好的：B（迁移+定档）→ E（回显安全）→ C/D（上下文与沙箱）→ A/F（前端与预算文案）
  → G（连带口径与文档），每片都能独立验收。
