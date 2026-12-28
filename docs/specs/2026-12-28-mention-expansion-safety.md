# @ 引用展开安全：原文追加不替换 + 无引号存在才认

- 日期：2026-12-28
- 关联：ADR-0101；`app/agent/mentions.py`、`app/agent/loop.py`；上游 spec `2026-12-28-file-panel-quick-mention.md`

## 问题陈述

用户把发布失败日志粘进聊天框求排障，日志里含 `'@/utils/request'`、`'@/utils/store'`、`'@dcloudio/uni-app'`。
后端的 `MENTION_RE` 把任何 `@非空白串` 当文件引用（只挡了 `@` 前是 `\w`/`.` 的邮箱），三条全被误判为引用；
三个路径解析失败后展开成三条 `[文件不可用: …]`。更致命的是 `context_content` 是**替换**语义（历史组装读
`COALESCE(context_content, content)`），`expand_mentions` 又只返回展开块不拼回原文——整条 314 字的报错日志
对模型静默消失，只收到 76 字的三个占位符。模型只能按 token 去仓库里找文件并反问“你想让我做什么”。UI 仍显示
原文，用户看不出模型其实没收到日志。

同一缺陷的另一半：正常引用也会丢正文——“帮我修一下 @a.txt 里的 bug”模型只看到 `<file path="a.txt">…</file>`，
周围那句话没了。

## 方案概述

两层同时修，集中在 `expand_mentions(root, text)` 这一个既有接缝上，调用方不新增接口：

1. **判定层收紧**：带引号 `@"路径"` 恒认定为引用；无引号 `@路径` 只在路径真实命中工作区文件/目录时才认定，
   否则原样当普通文本、不产生任何注入；无引号形式扩大尾标点清理集后再做存在性解析。
2. **注入层改追加**：`expand_mentions` 返回「原文 + `\n\n` + 展开块」（无有效引用时返回 `None`）；
   `context_content` 因此在写入时已含原文，读侧 `COALESCE(context_content, content)` 的既有口径
   （历史窗口、压缩摘要、字数估算）无需改动、自动同源。

主消息与 steering 插话两条入口都走 `expand_mentions`，按同一契约同步生效。

## 用户故事

1. 粘贴含 `'@/utils/request'`、`'@/utils/store'`、`'@dcloudio/uni-app'` 的构建日志发送：不产生任何有效引用，
   `context_content` 为 NULL，模型历史收到完整原文，无 `[文件不可用]` 占位。
2. 消息同时含误判候选与正常引用（如正文有 `'@/utils/request'` 且带 `@"a.txt"`）：`context_content` =
   原文 + `\n\n` + 展开块，原文逐字保留，展开块仅含 `a.txt` 的 `<file>` 块。
3. 正常引用“请看 @a.txt”且 `a.txt` 存在：展开照旧内联；模型收到的内容同时包含原句与 `<file path="a.txt">` 块。
4. 无引号 `@a.txt`（文件存在）、`@docs` 与 `@docs/`（目录存在）仍正常展开（文件内联/目录清单行为不变）。
5. 无引号引用不存在路径（`@nope.txt`）或越界绝对路径（`@/etc/passwd`）：不认定为引用，`expand_mentions`
   返回 `None`，模型只收到原文。
6. 带引号引用解析失败（`@"nope.txt"` 不存在、`@"/etc/passwd"` 越界）：仍注入 `[文件不可用: p]` 占位，
   且因追加语义原文一并保留。
7. 无引号尾标点在存在性解析前剥除：`（见 @a.txt）`、`@a.txt)`、`@a.txt'` 等命中存在的 `a.txt`；
   带引号形式路径原样不清理（`@"docs/"` 的尾斜杠保留）。
8. 多引用保序去重、`@` 前为单词字符/`.` 的邮箱不触发（既有行为回归保持）。
9. 插话（steering）里的 @ 引用与主消息同契约：模型收到「原文 + 展开块」，误判 token 不再吃掉原文。
10. 读侧不变量：历史窗口、压缩摘要（`rows_after`）、字数估算都继续经 `COALESCE(context_content, content)`，
    与写入时拼接的结果同源。

## 已定决策

- **落盘形态**：写入时拼接（A）——`add_message` 时 `context_content = 原文 + "\n\n" + 展开块`；读侧不动；
  存量旧消息不回填，仍按旧行为。
- **无引号认定**：存在才认（A）——`resolve_in_workspace` 成功且存在（文件或目录）才算引用；失败/越界/
  不存在一律普通文本。
- **带引号失效引用**：仍注入 `[文件不可用: p]` 占位（不存在、越界同此）。
- **尾标点清理**：扩大集合（A）——在现有 `，。；、）】:,.` 基础上补 `' " ) ] } > ; ! ?` 等常见尾随标点；
  带引号形式不清理。
- **拼接格式**：原文与展开块、展开块彼此之间统一用 `\n\n` 连接，无额外边界标签。
- **解析分层**：正则候选提取保持纯函数并保留「是否带引号」标记；「无引号必须存在」的过滤放在
  `expand_mentions`（那里有 `root`）。
- **范围**：主消息（`loop.py` `_inner`）与插话（`_drain_steering`）同改；前端、接口、DB schema 不动。
- **文档**：新增 ADR-0101；`CONTEXT.md` 增术语「@ 引用（file mention）」。

## 测试决策

- `tests/test_mentions.py`（单元接缝 `expand_mentions`）：
  - 旧用例调整：`@/etc/passwd`、`@nope.txt` 的占位断言改用带引号形式；新增无引号不存在/越界返回 `None`。
  - 新增：报错日志整段粘贴 → `expand_mentions` 返回 `None`（不落 `context_content`）。
  - 新增：带正常引用 + 误判 token → 返回值包含原文全部字符且含 `<file>` 块（原文逐字保留）。
  - 新增：带引号失效仍占位；无引号尾标点剥离命中（`@a.txt)` 等）；带引号不剥尾斜杠。
  - 回归保持：小文件内联 / 大文件占位 / 二进制占位 / 目录清单 / 引号路径 / 去重 / 邮箱不触发。
- `tests/test_agent_loop.py`（集成接缝）：
  - `test_mention_expanded_into_context` 补断言：模型收到的 user content 同时含原文“请看 @a.txt”与
    `<file path="a.txt">` 块；`content` 仍为原文，`context_content` 以原文开头并含展开块。
  - 新增回归：粘贴含 `@/utils/request'`、`@dcloudio/uni-app'` 的日志 → 模型收到完整原文、无 `文件不可用`。
  - 新增：steering 插话带误判日志不丢原文（或与主消息共用断言口径）。
- `tests/test_compaction.py`：读侧口径未变，`rows_after` 用例保持通过（无需改断言）。
- 完成标准：上述用例全绿；相关既有测试（`test_mentions` 全量、`test_agent_loop` 中 mention 相关、`test_compaction`）通过。

## 明确不做

- 不改前端（`utils/mentions.js`、`ChatInput.vue`、`FilePanel.vue` 的 `@"路径" ` 语法与行为不变）。
- 不改接口、不新增数据库列、不做存量消息回填。
- 不引入转义语法（如 `\@`）或「禁用 @」名单。
- 不对 C#/PowerShell 的 `@"逐字字符串"` 做特判——它会命中带引号引用并多一条 `[文件不可用]` 占位，
  原文因追加语义不丢，此残留噪音已接受。
- 不改 IM 群通路（不走 `expand_mentions`，不在本次范围）。

## 补充说明

- 已知残留风险：粘贴 C#/PowerShell 代码里的 `@"C:\temp"` 一类逐字字符串仍会触发带引号引用占位；
  原文保留，仅多一条占位噪音。
- `expand_mentions` 的调用点只有主消息与 steering 两处（`app/agent/loop.py`），返回契约由「展开块」
  改为「原文 + 展开块或 None」，调用点 `expanded or text_` 的写法可保持不变。
- 手册（`docs/manual/03-chat-development.md`、`05-data-debug.md`）描述的是带引号右键/补全语法与
  “缺失占位”，与新口径不冲突，不强制改字。
