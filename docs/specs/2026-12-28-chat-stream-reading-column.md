# 聊天流阅读列、过程组折叠与消息排版

- 日期：2026-12-28
- 状态：已实现（2026-12-28；全量前端测试、`vite build`、手册守卫与浅/深主题真机截图走查通过）
- 关联：ADR-0059（克制对话流；本文落地其「阅读列 / 过程组 / 正文优先」口径）、
  `docs/specs/2026-11-19-chat-stream-restrained-visual-language.md`、
  `frontend/src/components/ChatMessages.vue`、`frontend/src/components/ProcessGroup.vue`、
  `frontend/src/styles/markdown.less`、`frontend/src/components/TodoBar.vue`、`CONTEXT.md`「过程组」

## 1. 问题陈述

有消息的会话在宽屏上被拉成整屏长文：正文宽度随中栏涨到 1200px+，H2 与正文同为 15px 无层级，
助手消息与用户气泡无身份区分；连续的工具调用行（`🔧 list_dir` 等）与「查看思考」条平铺撑满一屏；
底部任务清单条满宽而输入卡居中，列宽互不对齐。

## 2. 方案

- **阅读列**：中栏消息流收进 `.zc-stream`（`max-width: 864px` 居中，与输入卡同宽）；
  `ChatHome` / `SessionStart` / 加载态不在列内，保持各自居中。
- **助手身份与层级**：每条助手消息左侧加 26px 品牌星形头像（主题色块渐变 + 琥珀色星），
  正文在 `.zc-assistant`（`flex:1; min-width:0`）；用户气泡圆角/内距微调；流式思考与流式正文同构。
- **Markdown 排版**（`markdown.less` 的 `.md`，共享给技能/记忆详情）：h1 20 / h2 16（带底边线）/
  h3 15 / h4 14、`margin-top:20px`、首子元素去顶距；段落/列表放宽到 10px/4px；行内 code 加弱边框；
  pre 圆角卡片；引用块主色左边线 + 淡底；表格表头底色与 6px 内距；链接下划线弱化。
- **过程组折叠**（`stores/processGroupModel.js` + `ProcessGroup.vue`）：
  - 入组：仅思考的 assistant 行（`!content && reasoning`）与落回 `ToolCallBlock` 的普通工具行；
  - 不入组且断开：user / assistant 正文 / notice / error / 提问卡 / 确认卡 / 任务卡 / 委派卡 /
    预览 / 走查 / 抓取 / 下载 / 执行 / 产物卡（判定复用 ChatMessages 既有卡片路由函数，同源）；
  - 摘要：`思考 · N 个工具` / `思考` / `N 个工具`，不显示耗时；
  - 折叠态：历史组默认折叠，运行中最后一组默认展开（`store.running`），可点开逐条看原有
    `ThinkingBlock` / `ToolCallBlock`；`live` 变化时复位手动折叠状态；
  - `data-prompt-index` 锚点与 `node.offsetTop` 量测不受静态 `.zc-stream` 包装影响。
- **宽度对齐**：`TodoBar` 改为 `max-width: 864px` 居中，与输入卡同宽。

## 3. 验收

- `processGroupModel.test.js`：摘要三分支、分组边界与顺序、原始 view 下标透传、唯一 key。
- `ProcessGroup.test.js`：历史折叠/点击展开、live 默认展开与收束复位、思考块与工具块透传。
- `ChatMessages.test.js`：分组接线（摘要、正文/结果卡/提问卡/任务卡在组外、运行中最后一组展开）；
  既有卡片路由、渐进渲染、提问导航条、思考展开态用例全部保持绿。
- 全量 `vitest run --maxWorkers=4`、`npm run build`、手册静态守卫通过；宽屏（1920×1080）浅/深主题
  真实会话截图走查（`session-light.png` / `session-dark-*.png` / `session-top.png`）。
