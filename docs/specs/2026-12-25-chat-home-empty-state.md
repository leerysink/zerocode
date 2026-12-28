# 聊天页未选会话时的「创作首页」

- 日期：2026-12-25
- 状态：已实现（2026-12-25；前端全量 vitest 107 文件 1852 例、vite build、手册守卫与浅/深主题截图走查均通过）
- 关联：ADR-0059（克制对话流与几何 token）、ADR-0055（全局主题变量）、
  `frontend/src/views/ChatView.vue`、`frontend/src/components/ChatMessages.vue`、
  `frontend/src/components/SideBar.vue`、`docs/manual/01-platform-account.md`、`docs/manual/03-chat-development.md`

## 1. 问题陈述

聊天页没选中会话时，中栏只有居中两行文字（「把想法变成应用 / 在左侧新建会话，用一句话描述你要做的应用」），
大片空白既没有信息量也没有引导。参照 Qoder 首页（插画 + 标题 + 活动热力图卡片），把这块空态改成
**创作首页**：保留「把想法变成应用」的定位，补上可一眼读出「今年做了多少」的热力图和可直接继续的入口。

不新增后端接口：左栏 `SideBar.loadAll` 本来就会拉 `GET /apps` 与每个应用的 `GET /sessions`，首页直接消费
同一份数据（`store.apps` + `store.sessionsByWs`），不产生重复请求，也不引入第二份统计真源。

## 2. 页面结构与文案

中栏自上而下，内容居中，最大宽度 840px；整页可滚动，不遮挡输入区。

### 2.1 Hero

- 内联 SVG 插画：呼应登录页品牌标的三块圆角色块（蓝灰 / 灰绿 / 琥珀），走主题变量，浅深两套自适应；
  轻微上下浮动动画，`prefers-reduced-motion: reduce` 时关闭。
- 主标题：`把想法变成应用`（沿用现文案）。
- 副标题：`在 zerocode，用一句话描述你的应用`（`zerocode` 加粗取正文色）。

### 2.2 活动热力图卡片（`zc-panel`）

- 页签：`会话` / `应用`（`role="tablist"` / `role="tab"` + `aria-selected`），默认 `会话`。
  - `会话`：自有应用下、**当前自然年**内按本地日期统计的新建会话数。
  - `应用`：自有应用按本地日期统计的创建数。
- 卡片右上角摘要：
  - 会话页签：`今年共 N 个会话`
  - 应用页签：`今年创建 M 个应用 · 累计已发布 K 个`（`current_version` 非空算已发布）
- 热力图：当前自然年 1 月 1 日所在周（周一起）到 12 月 31 日所在周，7 行 × 最多 53 列；
  非本年格透明占位保对齐；颜色 5 档（空 `rgba(primary, .08)`，1~4 档用 `success` 主题绿按
  当日计数 / 当年峰值四等分）；每格 `title` 为 `YYYY-MM-DD · N 个会话/应用`。
  下方月份标签 `1月`…`12月` 对齐首日所在列。中栏过窄时热力图横向滚动。
- 卡片底栏：左侧说明（有数据时「每格代表一天，颜色越深表示当天的会话/应用越多」，无数据时给
  去左侧新建会话 / 去应用页创建的指引），右侧图例 `少 □□□□□ 多`。

### 2.3 最近会话与我的应用

- 有自有应用时两列并排（窄屏堆叠）：
  - **最近会话**：自有应用会话按 `updated_at` 倒序取 5 条，行 = 应用名胶囊 + 会话标题（省略）+ 相对时间；
    点击 `store.openSession(id, workspace_id)` 直接继续。无会话时给「在左侧点击「＋ 新会话」」提示。
  - **我的应用**：按 `updated_at` 倒序取 4 个，行 = 应用名 + 状态（正式运行中 / 已发布 / 预览中 /
    启动中… / 未发布），整行链接到 `/apps`；标题右侧「管理应用 →」。
- 没有任何自有应用时不出两列，只出单块引导：「还没有应用。先去「应用」页创建第一个应用，再回来开始
  你的第一段对话。」+ 「去新建应用 →」链接。

## 3. 接缝与实现

| 接缝 | 位置 | 改动 |
|---|---|---|
| 年度热力图 / 最近会话 / 应用状态投影 | **新** `frontend/src/utils/homeActivity.js` | 纯函数：`buildYearHeatmap`、`recentSessionsWithApp`、`appStatus`；日历布局、分档、排序全收在这里 |
| 创作首页组件 | **新** `frontend/src/components/ChatHome.vue` | 只做 store 读取与渲染；`HEAT_CELL/HEAT_GAP` 与网格几何由常量算出 |
| 空态接线 | `frontend/src/components/ChatMessages.vue` | `!hasSession` 分支由两行文字改为 `<ChatHome />`；`开始你的第一句话吧` 与加载态不动 |
| 首页数据源 | `frontend/src/stores/chat.js`、`SideBar.vue` | store 增 `apps: []`；`SideBar.loadAll` 拉完 `listApps` 后同步写入 `store.apps` |
| 手册 | `docs/manual/01-platform-account.md` | 更新「未选会话时空态」描述 |

## 4. 边界与非目标

- 只统计自有应用（与左栏「共享给我」分开，不把别人应用的活动算作我的）；共享应用仍只在左栏可见。
- 年份取本地自然年，时间戳按浏览器本地时区归日；跨年只显示当年。
- 热力图数据量：沿用左栏已加载的全量会话，不新增请求；应用很多时由左栏原有的逐应用拉取承担。
- 不新增后端接口、迁移或依赖；不引入图片资源；热力图用 CSS Grid，不引第三方图表库。
- 不改选中会话后的消息流、输入区与 `开始你的第一句话吧` 空态；不提供从首页直接建会话/发消息的新入口。

## 5. 验收

1. `homeActivity.test.js`：年度网格列数/对齐（周一为首列）、月标签列位、本地归日、分档随峰值缩放、
   空数据全 0 档、最近会话只含自有应用且按更新时间倒序截断、应用状态分档。
2. `ChatHome.test.js`：标题/副标题；摘要与热力图随页签切换；统计数与格子数来自 store；
   点击最近会话调用 `openSession(id, workspace_id)`；无应用/无会话两种空态；我的应用状态与 `/apps` 链接。
3. `SideBar.test.js`：`loadAll` 后 `store.apps` 与 `listApps` 结果一致（数据接线变异守卫）。
4. `ChatMessages.test.js`：`hasSession=false` 渲染创作首页（空态接线守卫）。
5. 全量 `vitest run --maxWorkers=4`、`npm run build`、手册静态守卫（`test_manual_text_fidelity.py` /
   `test_manual_assets.py`）通过；浅色与深色主题真机截图走查（有数据与无应用两种状态）。
