# 应用测试用例能力：frontend_test 档、用例义务软催与测试账本

- 日期：2026-12-24
- 状态：定稿待实现
- 关联：ADR-0098（本规格的决策记录）、ADR-0095（收口前的可观测验证补催与 `backend_test` 自检档）、
  ADR-0046（`run_check` 只能选平台写死的 preset）、ADR-0097（分派硬闸与挂载同源）、
  `CONTEXT.md`「前端测试档」「测试账本」「测试徽章」「用例义务」

## 1. 问题陈述

应用侧的可观测验证在 ADR-0095 之后仍漏三处：

- **前端一条用例都跑不了**：`run_check` 的前端档只有 `vue-tsc --noEmit`（没装就降级 `vite build`），
  5 个栈的模板 `frontend/` 不带 vitest、不带任何 spec。界面类改动的验收面只剩 `preview_page` /
  `browser_step`「打开预览页看渲染」——与「只是简单的预览页面」的观感逐字对应。
- **提示词没把「改动面 → 对应用例」变成义务**：基础规则 12 只要求「至少一次真实信号」，
  `backend_compile` + `preview_logs` 也算数；软催条件是「写过任何文件而没有任何观测调用」——
  写 README 也催，改了业务逻辑跑一条 `db_query` 就不催。模型自然走便宜路径。
- **用例不是平台资产**：`run_check` 结果只回给模型（截断到 8000 字的一次性报告），不落库
  （`agent_tool_metric` 只有工具级 ok/耗时，无 app 外键、不保真用例结果）。界面上看不到
  这个应用有没有用例、最近跑没跑过、结果如何。

## 2. 方案概述

### 2.1 接缝（尽量复用，只新增一条持久化接缝）

| 接缝 | 位置 | 本次改动 |
|---|---|---|
| 预设自检执行器 | `app/agent/check_tools.py`（`PRESETS` / `_build` / `run_check_tool` / `build_check_prompt`） | 加第四档 `frontend_test`；测试档执行后旁路记账 |
| 工具声明 | `app/agent/registry.py`（`_RUN_CHECK`、`ToolSpec("run_check")`） | 描述与 schema enum 增 `frontend_test`（enum 与 `PRESETS` 同源） |
| 收口验证记账 | `app/agent/loop.py`（`_WRITE_TOOLS` / `_VERIFY_TOOLS` / `_verify_nudge` / 收口门） | 泛化「写过没验」改为按栈的用例义务判定 |
| 契约与规则文本 | `app/deploy/contract.py`（`_BACKEND_TEST_TEXT` / `_STATIC_TEST_TEXT`）、`app/agent/prompts.py` 规则 12 | 补前端测试档与用例义务条款 |
| 应用列表/详情响应 | `app/api/apps.py`（`list_all` / `list_shared` / `detail`）、`app/services/app_service.py` | 挂 `test_status`；新增历史查询端点 |
| 模板本体 | `app/templates/{vue3-fastapi,vue3-node,vue3-springboot,static}/frontend` | vitest 依赖 + `test` 脚本 + 一条样板 spec |
| **新**：测试账本 | `app/services/test_result_service.py` + `changelog/V20261224_01_app_test_result.sql` | 写入 / 查询 / 源码指纹与过期判定 |

### 2.2 `frontend_test` 档

- `PRESETS = ("frontend_typecheck", "backend_compile", "backend_test", "frontend_test")`。
- 新增 `_frontend_test(root)`：
  - `frontend/package.json` 不存在 → 拒跑；
  - `scripts.test` 缺失 → 拒跑，文案点名加 `"test": "vitest run"` 与 vitest devDependencies；
  - `frontend/src` 下没有匹配 `*.{test,spec}.{js,ts,jsx,tsx}` 的用例文件 → 拒跑（与 `backend_test`
    「宁停不空跑」同口径，点名补在哪）。
- 命令：`sh -c "npm install --no-audit --no-fund --loglevel=error && npm test"`，service `frontend`；
  **不连库 ⇒ 保持 `--no-deps`**（不像 `backend_test` 的 `with_deps`），超时沿用 `RUN_TIMEOUT`（900s）。
- 结果形状与 `backend_test` 一致：真跑过就 `ok=True, passed=(exit_code==0)`；拒跑与平台故障 `ok=False`。
- `build_check_prompt()` 的 `<app_checks>` 与 `_RUN_CHECK` 工具描述都列出第四档（含拒跑条件）。

### 2.3 模板前端用例样板（5 栈 `frontend/`）

- `frontend/package.json`：`scripts.test = "vitest run"`；devDependencies 加 `vitest`（钉 2.x，Node 20
  兼容，与 node 后端档同因）、`@vue/test-utils`、`happy-dom`；带 `package-lock.json` 的模板同步锁文件。
  4 个前端 `Dockerfile` 实测都是 `node:20-alpine`，故 vitest/happy-dom 一律取 Node 20 能装的版本，
  具体小版本以真容器 `npm install` + 跑通为准（fastapi 栈验收时确认，不在纸面钉死）。
- `frontend/vite.config.{js,ts}` 增加 `test: { environment: 'happy-dom' }`（vitest 直接读 vite 配置）。
- 每栈一条真组件样板（必须 `mount` + 真断言，不许空断言）：
  - fastapi / node：`App.spec.js` —— `vi.mock('axios')` 挡住首页 `/api/*`，mount 首页断言标题与一条基础交互；
  - static：`App.spec.js` —— 首页纯 localStorage，直接 mount 断言「添加一条记录后列表出现该项」；
  - springboot / 移动栈：`views/403/index.spec.ts` —— 本栈首页 `App.vue` 只有 `router-view`，
    拿它当样板只会得到空断言，故组件样板钉在 403 页（mount + `vi.mock('vue-router')` 断言跳转）；
    另附一条纯逻辑样板 `utils/menuPath.spec.ts`（菜单路径拼接红线，被 `vue-tsc` 覆盖）。
    模板体检要求**两条都在**：只剩逻辑那条就把「前端组件用例能否跑」重新变成未验；
  - 移动栈：模板层 = `vue3-springboot` + `uniapp-overlay`，样板跟随 springboot 层；
    `frontend/mobile/`（uni-app 工程）本轮不覆盖，契约注明。
- 各栈模板 README 补一行前端测试说明；新增依赖后首次 `frontend_test` 的 `npm install` 冷启动与
  `backend_test` 同量级。

### 2.4 用例义务软催

**判定输入**（只用本次 run 的成功写工具事实）：

- 路径提取：`write_file` / `edit_file` / `delete_file` / `revert_change` 取 `path`；`move_file` 取
  `old_path` 与 `new_path`；`ok is False` 的调用不计（与现行「写被拦不欠验证账」同口径）。
- 归类：
  - 后端行为文件 = `backend/` 下且不是后端用例文件；前端行为文件 = `frontend/src/` 下且不是前端用例文件；
  - 后端用例文件 = `backend/**/test_*.py` ∪ `backend/src/test/**` ∪ `backend/` 下
    `*.{test,spec}.{ts,js,mts,cts}`；
  - 前端用例文件 = `frontend/src/` 下 `*.{test,spec}.{js,ts,jsx,tsx}`；
  - `frontend/mobile/` 不属于前端行为面（不在 `frontend/src/` 下）⇒ 移动 uni-app 改动不产生义务。

**判定**（与现行补催同一个收口位置）：

- 前提门：`app` 存在、非 `read_only`、`app["stack"] != "imported"`。
- 对 `S ∈ {backend, frontend}` 记三件事：`changed[S]`（写过该栈行为文件）、`test_touched[S]`
  （写过该栈用例文件）、`tested_after_write[S]`（该栈测试档返回过 `ok=True`，且此后该栈没再写行为文件；
  被拒跑 `ok=False` 不算跑过）。
- 未满足 = 存在 `S`：`changed[S]` 且 `not (tested_after_write[S] or test_touched[S])`。
- 未满足且 `verify_retries < _VERIFY_NUDGE_RETRIES`（仍为 1）→ 注入一次按缺失栈动态生成的催词
  （点名该跑哪个 preset、该往哪个目录补用例），**保留「可观测验证」字样**作为既有测试的识别锚。
  催满即放行，不做硬闸。
- 旧的泛化条件（写过任何文件 + 无任何观测调用）被本判定**替换**：只写文档/README 不再触发；
  只跑 `db_query` / `preview_page` 而没跑测试档、没补用例，也不再视为满足。

**文本同步**：`prompts.py` 规则 12 改为按栈（后端 `backend_test`、前端 `frontend_test`）+
「改了行为就要有对应用例」+ 补不了就在最终答复写明未验原因；`contract.py` 的
`_BACKEND_TEST_TEXT` 追加前端用例义务段（含 `frontend/mobile/` 不在覆盖内的例外），
`_STATIC_TEST_TEXT` 改为 `frontend_typecheck` + `frontend_test` 双档与补基建指引；
导入工程契约文字保持「`run_check` 预设不覆盖导入工程」。

### 2.5 测试账本

迁移 `changelog/V20261224_01_app_test_result.sql`（只建表，不写 DELETE/DROP——出包审计一律拒包）：

```sql
CREATE TABLE IF NOT EXISTS app_test_result (
    id BIGSERIAL PRIMARY KEY,
    app_id BIGINT NOT NULL REFERENCES app_project(id) ON DELETE CASCADE,
    preset VARCHAR(30) NOT NULL,
    passed BOOLEAN NOT NULL,
    exit_code INT,
    duration_seconds DOUBLE PRECISION,
    tested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    fingerprint VARCHAR(64) NOT NULL DEFAULT '',
    output_tail TEXT
);
CREATE INDEX IF NOT EXISTS ix_app_test_result_app_preset
    ON app_test_result (app_id, preset, tested_at DESC);
```

- **写**：`run_check_tool` 在 `backend_test` / `frontend_test` 真执行完成后旁路写一行（`passed`、
  `exit_code`、`duration_seconds`、`tested_at`、`fingerprint`、`output_tail` 沿用 `OUTPUT_CHARS` 截断）；
  拒跑与平台故障不写；写失败只记日志、不改变工具结果（同 `tool_metric_service` 的旁路纪律）。
- **源码指纹（单一出处）**：`source_fingerprint(root)` —— 递归 `backend/` 与 `frontend/`，跳过的目录
  含 `node_modules`/`target`/`dist`/`build`/`__pycache__`/`venv`/`coverage`/`htmlcov` 与**所有隐藏目录**
  （`.git`/`.venv`/`.pytest_cache`/`.vite`/`.mypy_cache`…），跳过的文件含 `.pyc`/`.pyo`/`.tsbuildinfo`/
  `.log` 与 `.coverage`/`coverage.xml`/`junit.xml`/`.eslintcache`；按 POSIX 相对路径排序累积
  `relpath\0size\0sha256(content)\n`，返回 sha256 hex。
  `stale = 行内指纹 != 当前指纹`（保守口径：改测试文件/配置也算过期）。
  **隐藏目录规则来自真容器验收**：`backend_test` 跑完会在挂载的 `backend/` 里留下 `.pytest_cache`，
  被算进指纹会让另一臂刚落的账立刻假过期；`frontend_test` 的 `npm install` 会在 `frontend/` 写出
  `package-lock.json`（自检的副产品），因指纹在**运行后**取（本身就是运行后记账），两臂收敛一致。
- **读 API**：
  - `GET /api/apps`、`GET /api/apps/shared`、`GET /api/apps/{app_id}` 每个应用对象新增 `test_status`：
    `{"backend": {"passed": true, "exit_code": 0, "tested_at": "<iso>", "stale": false},
      "frontend": {"passed": null, "exit_code": null, "tested_at": null, "stale": false}}`；
    `passed=null` = 未跑；`imported` 栈应用整个 `test_status` 为 `null`。
  - 当前指纹只对「账本有行」的应用计算；读侧按**树签名**（文件数/总字节/最新 mtime/路径集）判等，
    签名未变就复用上次哈希，变了立刻重算——卡片 5s 轮询不反复扫盘，也不存在「改了代码但时间窗内
    徽章还说没过期」的假新鲜（实现期修订：原拟 10s TTL 缓存与「改动立刻可见」冲突，改按签名）。
  - 历史：`GET /api/apps/{app_id}/test-results?preset=&limit=`，权限与详情同入口（owner / 被共享者）；
    `preset` 可省、非法值按 400 族拒绝；`limit` 默认 20、上限 100；新→旧返回
    `{"items": [{preset, passed, exit_code, duration_seconds, tested_at, output_tail}]}`。

### 2.6 测试徽章（AppsView）

- 卡片标题栏（栈标签之后）新增一颗测试 tag，仅非 `imported` 应用显示；前后端分列，static 栈只有前端。
- 四态文案：通过 / 失败 / 未跑 / 已过期（`stale=true` 显示「已过期」并在 hover 保留上次结果）。
- hover 逐栈一行：`后端：通过 · 12-24 10:20`、`前端：已过期（上次通过 · 12-24 10:20）`、`未跑`。
- 颜色沿用现有 tag 语义（通过 success/green、失败 error/red、未跑 neutral（a-tag 默认色）、
  过期 warning/orange）。
- 「共享给我」列表卡片同形渲染（`list_shared` 同样带 `test_status`）。不新增页面、弹框或触发按钮。

## 3. 用户故事

**A. 前端测试档与模板**

1. US-01：`run_check(preset=frontend_test)` 在 `frontend` 一次性容器里执行 `npm install … && npm test`，
   带 `--no-deps`、超时 900s，结果结构与 `backend_test` 同形。
2. US-02：5 个栈都能用 `frontend_test`；移动栈的 `frontend/mobile/` 不在覆盖内。
3. US-03：缺 `frontend/package.json` / 缺 `scripts.test` / `frontend/src` 无 `*.{test,spec}.*` 时拒跑
   （`ok=False`，一个容器都不起），文案点名缺什么、怎么补。
4. US-04：新建的 5 栈脚手架自带 vitest 2.x + `@vue/test-utils` + happy-dom、`"test": "vitest run"`、
   vitest environment `happy-dom`、一条能跑过的**真组件** spec 样板（须 `mount` + 真断言；
   TS 栈为 `views/403/index.spec.ts`，并另附 `utils/menuPath.spec.ts` 纯逻辑样板，见 §2.3）。
5. US-05：`run_check` 的 schema enum 列出四档且与 `check_tools.PRESETS` 同源；工具描述与
   `<app_checks>` 都说明 `frontend_test` 及其拒跑条件。
6. US-06：模板体检测试断言上述依赖/脚本/样板存在（`test_small_stacks_template.py`、
   `test_springboot_template.py`、`test_mobile_template.py` 同步更新）。
7. US-07：两档测试都是「只报告不闸门」——用例红是 `ok=True, passed=False`；`frontend_typecheck` /
   `backend_compile` 行为零变化。

**B. 用例义务软催**

8. US-08：本轮只写过 `frontend/src/App.vue` 就收尾、没跑 `frontend_test`、没动前端用例 → 注入一次催词，
   点名「前端」、`run_check(preset=frontend_test)` 与 `frontend/src` 下的 `*.spec.js`。
9. US-09：同形场景写的是 `backend/app/main.py` → 点名「后端」与 `backend_test`。
10. US-10：满足二选一即不催——本轮该栈测试档返回过 `ok=True`（含 `passed=False`），或该栈用例文件有增改；
    另一档测试不算数（按栈独立）。
11. US-11：先跑 `backend_test` 再改后端行为文件 → 那次结果作废，仍然催。
12. US-12：只写文档/README、只改 `frontend/mobile/`、非应用工作区、`read_only` 问答 run、`imported` 栈
    → 一律不催。
13. US-13：催满 1 次仍坚持收尾 → 放行（不硬拦）；最终答复须写明用了哪种验证、还有什么没验到
    （提示词约束，不是代码校验）。

**C. 测试账本与徽章**

14. US-14：`backend_test` / `frontend_test` 真执行后各落一行账本；拒跑与平台故障不落；写库失败不影响
    `run_check` 返回。
15. US-15：账本每行带运行时的 `source_fingerprint`；之后改动该应用 `backend/` 或 `frontend/` 任一文件，
    读出的 `stale` 为 true；未改动为 false。
16. US-16：`GET /api/apps`、`/api/apps/shared`、`/api/apps/{id}` 的每个非导入应用带 `test_status`
    （两栈各 `passed` / `exit_code` / `tested_at` / `stale`；未跑为 `null`）；导入应用为 `null`。
17. US-17：`GET /api/apps/{id}/test-results` 新→旧返回历史，支持 `preset` 过滤与 `limit`（默认 20、
    上限 100），非法 `preset` 被拒；权限与 `GET /api/apps/{id}` 一致。
18. US-18：卡片标题栏测试 tag 四态正确，hover 逐栈显示时间与过期提示；static 栈只显示前端；
    `imported` 应用不显示；共享列表卡片同形。
19. US-19：删除应用后其账本行随 `ON DELETE CASCADE` 一并清掉。
20. US-20：账本只读——没有手动「运行测试」端点或按钮，触发仍只由 Agent 在对话里发起。

**D. 文案与文档**

21. US-21：`prompts.py` 规则 12、`build_check_prompt()`、`_RUN_CHECK` 描述三处都携带新口径。
22. US-22：契约 `_BACKEND_TEST_TEXT` / `_STATIC_TEST_TEXT` 含前端测试档、用例义务与移动例外；
    导入工程条款不变。
23. US-23：`CONTEXT.md` 四条术语与 `ADR-0098` 已落（本批完成）；`docs/user-manual.md:554` 的
    `run_check` 行现仍写「preset 只有两个」（`backend_test` 落地时漏改），本轮更新为四档并写明
    测试档会先重放迁移、结果仍只是报告。

## 4. 已定决策

拷问逐题敲定（1–10）＋ 控制方拍板默认（11，可推翻）：

1. 范围：前端用例跑起来 + 用例义务写进规则 + 用例成平台资产；**不做**存量应用回填。
2. 前端载体：vitest 组件测试；不上 Playwright / E2E 档。
3. 义务强度：可判定软催（升级版），催一次放行；不是收口硬闸、不进发布闸门。
4. 判定口径：按栈判定；满足 = 本轮跑过该栈测试档 **或** 该栈用例文件有增改。
5. 资产形态：只读账本 + 徽章，无手动触发。
6. 徽章时效：源码指纹 + 过期标记。
7. 账本粒度：只记两个测试档，前后端分列。
8. 界面位置：标题栏 tag + hover，历史只走 API。
9. 栈覆盖：5 栈 `frontend/` 全覆盖；`frontend/mobile/` 不覆盖。
10. 验收门槛：`frontend_test` 真容器验 fastapi 一栈 + 账本/徽章浏览器走查；springboot/node 两条未验
    `backend_test` 档另列后续票。
11. 默认：vitest 钉 2.x；`frontend_test` 保持 `--no-deps` / 900s；软催仍 1 次；表名 `app_test_result`、
    服务名 `test_result_service.py`；指纹覆盖 `backend/` 与 `frontend/` 两棵树；读指纹按树签名缓存
    （实现期由「10s TTL」改为签名判等，见 §2.5）。

## 5. 测试决策

| 接缝 | 测试位置 | 钉住的判据 |
|---|---|---|
| `execute_tool(ctx, "run_check", …)` | `tests/test_agent_check_tools.py` | `frontend_test` 选路/命令/三类拒跑/`--no-deps`；enum 与 `PRESETS` 同源；`<app_checks>` 文本；模板带前端测试基建 |
| `run_check_tool` 记账旁路 | 同上 | 真执行落行、拒跑与故障不落、记账抛错不改变返回 |
| `AgentRunner.run` 收口门 | `tests/test_agent_loop.py` | US-08 ~ US-13 矩阵（按栈、写后作废、用例增量满足、排除面）；判别性变异钉：先测后写作废、`passed=False` 也算跑过、催词点名栈中文；更新既有 5 条 verify 用例（`tests/test_agent_loop.py:2525` 起）与 `_platform_nudges` 锚 |
| 契约文本 | `tests/test_contract.py` | 前端条款、static 双档、移动例外、导入条款不变 |
| 规则文本 | `tests/test_prompts.py` | 规则 12 含 `frontend_test` 与用例义务 |
| 账本服务 + 迁移 | `tests/test_test_ledger.py`（新） | record/latest/history（含默认 20 / 上限 100 区分性断言）、`ON DELETE CASCADE`、指纹稳定性（同内容同值 / 改一字节变值 / POSIX 相对路径 / 忽略隐藏缓存目录生效）、stale 判定 |
| 应用 API | `tests/test_test_ledger.py` 的 API 段（实施修订：原定 `test_apps_api.py`，账本接口与其测试同文件更内聚；未动 `test_apps_api.py`） | `test_status` 四态、`imported` 为 `null`、共享列表同形、被共享者可读历史、历史端点权限/过滤/limit/非法 preset |
| 模板本体 | `tests/test_small_stacks_template.py`、`test_springboot_template.py`、`test_mobile_template.py`、`test_agent_check_tools.py`（5 栈 preset↔模板对账） | 前端 package.json 依赖版本与 `test` 脚本、vite 配置 test 环境、样板 spec 存在且至少一条是真挂载（`mount(`）样板、占位符已渲染 |
| 卡片 UI | `frontend/src/views/AppsView.test.js` | 四态 tag 文案/颜色、hover 逐栈文案、static 只前端、imported 不显、共享列表同形 |

**完成长这样**：上表全绿 + 前端全量 vitest 绿 + 后端全量 pytest 绿 + `frontend build` 绿，并有一次
真容器验收记录（fastapi 栈新建应用：跑通 `frontend_test` → 账本出现行 → 卡片 tag 显示「通过」→
改一个 `frontend/src` 文件后 tag 转「已过期」），走查截图归档。

**回归注意**：`PRESETS` 扩一档后所有钉「三档」字面的断言要复核；IM 私聊夹具剧本（写文件→答完两轮）
受新判定影响需按矩阵复核；既有「`db_query`/`preview_page` 即算验过」的假设按新口径改写。

## 6. 明确不做

- Playwright / 浏览器 E2E 用例、前端覆盖率统计。
- 批量给 `apps/` 下存量应用回填测试基建（模板只惠及新建；契约仍要求改到时就地补齐）。
- 导入应用（`imported` 栈）的测试档、账本行与徽章。
- 移动栈 `frontend/mobile/`（uni-app）的用例与 runner。
- 账本手动触发按钮、独立历史页面/弹框、逐条用例明细解析（junit xml / vitest json）。
- 用例义务硬闸，以及在 `release_preflight` / `publish` 增加测试闸门。
- 把 `frontend_typecheck` / `backend_compile` 纳入账本或义务判定。
- 把 `springboot mvn test`、`node npm test` 两条未真机验过的 `backend_test` 作为本轮收口门槛。

## 7. 补充说明

- 「本轮」= 同一 run（沿用 ADR-0095 记账口径）：先验后写会把该栈的验证作废，跨 run 不累积。
- 催词保留「可观测验证」字样，否则要同步改 `tests/test_agent_loop.py::_platform_nudges` 的识别锚。
- 指纹是保守口径：改测试文件、改配置同样让徽章过期；`frontend/mobile/` 改动也会让前端徽章过期
  （接受，不为此开例外）。
- `test_status` 的当前指纹只对账本有行的应用计算；读侧按树签名缓存（未变不重哈希，变了立刻重算）。
- `run_check` 仍受分派硬闸约束（ADR-0097）：新增 preset 不新增工具名，挂载与 schema 同源不变。
- 已接受的代价：每个新建应用首次 `frontend_test` 要装 vitest 依赖（分钟级冷启动）；软催仍会放行
  没补用例的收尾（要硬闸需另立决策）。
- 后续票（不在本轮）：springboot / node 两条 `backend_test` 的真容器验证；导入应用的验证口径。
