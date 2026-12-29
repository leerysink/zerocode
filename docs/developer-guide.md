# 造坞开发者指南

本文面向平台自身的开发/维护人员，收录项目结构、接口、环境变量、测试与分支约定等施工细节。
面向客户的产品介绍请看仓库根 [README.md](../README.md)。

## 项目结构

```
app/
  main.py              FastAPI 入口：挂路由 + 静态托管 frontend/dist + SPA 回退 + 启动迁移与 watchdog
  config.py            环境变量与默认连接串（唯一取值处）
  db.py                SQLAlchemy / asyncpg 引擎与会话
  agent/               LLM 循环 loop.py、工具 tools.py、提示词 prompts.py、@ 引用 mentions.py、
                       模型解析 model_resolver.py、上下文压缩（见 services/compaction_service.py）
  api/                 路由层：sessions / ws / apps / dev_logs / deploy_ws / files / workspaces / models / config_api
  deploy/              部署套件：compose.py 渲染、engine.py 执行、provision.py 建库、ports.py 端口分配、
                       sqlrun.py 迁移、manifest.py 服务清单、externaldb.py 外部直连判据、
                       mysqlrun.py MySQL 执行器、contract.py 契约、guard.py 校验、hub.py 事件广播与日志环形缓冲、
                       scaffold.py 脚手架、settings.py 配置、slugs.py 标识校验
  importer/            导入现有项目：probe.py 收 zip 并探测（零副作用在前）、detect.py 按框架推断清单草稿、
                       zipguard.py 包守卫、create.py 铺源建应用
                       （包名不能叫 `app/import/`——`import` 是 Python 关键字，模块永远 import 不动）
  services/            业务服务：app_service（建应用含端口分配与失败回滚）/ message / config / compaction
  templates/
    vue3-fastapi/      小型应用技术栈模板（自带 sqlchange 规范 README）
    vue3-springboot/   大型应用技术栈模板（Vue3 + Spring Boot 3，含 RBAC 权限体系）
  store/               应用商店：包上架、申请审批、独立实例供给与升级
frontend/              Vue 3 单页应用（views：ChatView / AppsView / StoreView / SettingsView）
  src/components/      聊天与部署组件：ChatMessages、ToolCallBlock、ThinkingBlock、DiffBlock、
                       AskUserCard、TodoBar/TodoCard、FilePanel、WorkspaceExplorer、
                       DeployLogPanel（日志抽屉）、SideBar、NewSessionModal、MarkdownView …
  src/stores/          Pinia：chat.js、config.js
  src/utils/           纯逻辑层（可单测）：deployLog.js、diff.js、fsNav.js、mentions.js、tree.js、appForm.js …
gateway/               中央 OpenResty 网关：通配域名 HTTPS 终止 + routes.json 动态路由
  lua/                 按 mtime 刷新路由缓存的 lua 脚本
  certs/               自签通配证书（gitignore 排除，不入库）
apps/                  AI 生成的应用工作区（每台机器各自生成，已 gitignore，不入库；
                       每个工作区自带 git 版本线，见 ADR-0099）
changelog/             平台自身 DDL/DML，V<YYYYMMDD>_<序号>_<说明>.sql，启动时自动迁移
docs/superpowers/
  plans/               施工计划
  specs/               设计规格（部署套件、应用商店、通配网关、SpringBoot 栈等）
tests/                 后端 pytest，与 `app/` 分层对应
```

## 完整启动步骤

1. **启动 PostgreSQL 容器**（首次需 `docker run`，之后 `docker start zerocode-pg16`）：

   ```powershell
   docker run -d --name zerocode-pg16 `
     -v zerocode-pgdata-v2:/var/lib/postgresql/data `
     -e POSTGRES_USER=zerocode -e POSTGRES_PASSWORD=zerocode123 -e POSTGRES_DB=zerocode `
     -p 5433:5432 pgvector/pgvector:pg16
   ```

   > `-v` 不可省：不留命名卷时数据进的是匿名卷，`docker rm` 后旧库直接消失。
   > 本仓库当前真实使用的卷是 `zerocode-pgdata-v2`（pgvector 迁移后的新卷），
   > `zerocode-pgdata` 是迁移前的 alpine 旧卷，仅作回滚点保留。
   >
   > 镜像必须是 `pgvector/pgvector:pg16`（不是 `postgres:16-alpine`）：工作区记忆的语义
   > 检索靠 `CREATE EXTENSION vector`，原生 alpine 镜像不带该扩展。已有的 alpine 容器不能
   > 直接复用数据目录（musl/glibc 不兼容），需 `pg_dumpall` 导出后导入新卷。
   >
   > 无需手动 `--network zcnet`：已发布应用靠 DNS 别名 `zerocode-pg16:5432` 连库，
   > 首次发布时 `app/deploy/provision.py::ensure_zcnet()` 会建网并把本容器接进去（幂等）。

2. **安装后端依赖**：

   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```

3. **安装前端依赖**（新克隆没有 node_modules，构建前必须先装）：

   ```powershell
   npm install --prefix frontend
   ```

4. **构建前端并启动**（均在仓库根）：

   ```powershell
   .\build.bat   # 进入 frontend 执行 npm run build，产物在 frontend/dist
   .\start.bat   # 优先用 .venv\Scripts\python.exe 启动 uvicorn app.main:app --host 127.0.0.1 --port 8100
   ```

5. **开发模式（推荐日常改代码用）**：运行 `.\dev.bat` —— 尝试启动 PG 容器 → 补装依赖 →
   新窗口起后端 `:8100`、当前窗口起 Vite dev `:8082`（代理 `/api`、`/ws`）。改前后端代码即时生效。
   故意不加 `--reload`：部署套件会往 `apps/` 写生成文件，热重载会被自己触发刷屏。

6. **配置 LLM**：打开 <http://127.0.0.1:8100> → 配置页，填入 `llm.base_url`、`llm.api_key`、`llm.model`（OpenAI 兼容接口，如 DeepSeek）。

## 接口一览

| 前缀 / 端点 | 用途 | 说明 |
| --- | --- | --- |
| `/api/config` | 平台配置 | `GET`/`PUT` 读写配置，`GET /pg-status` 探库，`POST /test-llm` 试调模型 |
| `/api/models` | 多模型凭据 | `GET`/`POST` 列表与新增，`PUT`/`DELETE /{model_id}` 改删 |
| `/api/workspaces`、`/api/fs/*` | 工作区与本机文件 | 建/列/删工作区；`/fs/browse`、`/fs/tree`、`/fs/ls`、`/fs/download`、`/fs/open-folder` |
| `/api/sessions` | 会话与消息 | 会话 CRUD、`PATCH /{id}/model` 换模型、`GET /{id}/messages`、`GET /{id}/file-changes` |
| `/api/files/read`、`/api/files/save` | 文件读写 | 供编辑器/预览使用 |
| `/api/apps` | 应用与 dev 预览 | 应用 CRUD、`POST /validate-slug`、`POST /{id}/dev/start|stop|restart`（202 异步）、`GET /{id}/dev/status`、`GET /{id}/logs/{env}`（env ∈ dev/prod）、`POST /{id}/sqlchange/apply`、`GET /{id}/sqlchange/records|files` |
| `WS /ws/chat/{session_id}` | 聊天主通道 | 流式回复、工具调用事件、写文件确认、执行中插话 |
| `WS /ws/deploy/{app_id}` | 部署事件流 | 状态变更与 `dev_log` 实时行；只搬运，不解释业务语义 |

## 技术栈明细

- **后端**：Python 3.11+、FastAPI ≥ 0.115、SQLAlchemy ≥ 2.0.30、asyncpg、Pydantic 2、OpenAI SDK（OpenAI 兼容接口）、uvicorn。见 `requirements.txt`。
- **前端**：Vue 3.5 + Ant Design Vue 4.2 + Pinia + Vue Router + Less，构建 Vite 8，单测 Vitest 5（happy-dom）。
- **数据库**：PostgreSQL 16（容器 `zerocode-pg16`，宿主端口 `5433`）。平台表结构走 `changelog/`，应用库由 `app/deploy/provision.py` 按应用供给独立 dev 库。
- **容器**：Docker Compose 承载生成应用的 dev/prod 运行，端口对由 `app/deploy/ports.py` 分配并落库为 UNIQUE 约束兜底。
- **网关**：独立 OpenResty 容器（`gateway/`）终止 TLS，按 `routes.json` 动态路由到各应用 prod 端口，仅 `status_prod=='running'` 的应用进路由。
- **生成应用栈**：小型 `vue3-fastapi`；大型 `vue3-springboot`（Spring Boot 3 + Vue 3，含 RBAC 权限体系、JWT 认证、Redis 登录态缓存，健康检查 `/api/health`）。

## 导入应用的 MySQL 迁移：执行边界与红线

只讲**导入应用选「直连已有的两个库」+ 引擎 MySQL** 这一条路。判据的来龙去脉在 ADR-0083（直连）、
ADR-0084（连接登记与两个命名空间）、ADR-0085（台账搬平台库）、ADR-0086（结构快照）、
ADR-0087（MySQL 驱动与判断层）。改这块之前先读 ADR-0087 的那张边界表，别凭印象补「幂等」。

代码落点：`app/deploy/mysqlrun.py`（分段状态机、`parse_guard` / `guard_query` / `plan_statements`、
`run_file`、`fetch_structure`）；编排 `app/deploy/sqlrun.py::run_external_sqlchange` →
`_run_external_mysql`。

分派点要分开说，两侧不对称：

- **执行侧是单点**：`externaldb.migrate_context()` 自己判 `db_mode`，三处入口（起预览、发布、
  REST `POST /{app_id}/sqlchange/apply`）都从它拿 `PlatformLedger` 或 None，调用点不重复判
  （010-B 的审查轮漏的就是第三个入口）。注意那个 apply 端点**当前没有界面入口**——
  `frontend/src/api/index.js` 里没有对应函数，面板要等一张单独的票。
- **读取侧不是单点**：`sqlrun.ledger_state()` 收的是 `external: bool`（`sqlrun.py:458`），
  这个布尔在三个调用点各写各的——`api/apps.py:888` 与 `:916` 用
  `_db_mode_of(sf, app) == externaldb.DB_MODE_EXTERNAL`，`agent/diag_tools.py:89` 用
  `externaldb.is_external(m)`。语义相同、拼法两种，正是 `externaldb.py` 里那段「同一条规则写两遍
  早晚漂移」注释所防的东西。收成单点归票 015-B，**别在这份指南里把它说成已经收口了**。

硬性红线，违反即为错：

- 平台**永不**为导入应用建库 / 删库 / 代跑 `GRANT`；台账只写平台库的 `app_sqlchange_ledger`
  （`changelog/V20261210_01_sqlchange_ledger.sql`），一个字都不进客户的库。
- 同库判定比三元组 `(host, port, database)`（归一化后比），dev == prod 是**硬拒**不是提示。
- 口令永不进 `app.json`（AI 读得到）：登记只走 `dbcred.<slug>.<env>`，键名按 `CONN_KEYS` 白名单收。
  顺序是**先校验原始键名（`connection_problems`）再归一落盘（`conn_from_raw`）**——反过来就把
  白名单外的键静默丢掉了：口令带进了 `app.json` 却一条报错都不产生。
- 不改 `zerocode-sqlrunner:2` 的镜像 tag，也不改 `app/deploy/sqlrunner/run.sh`：那个 tag 写死在 v1 的
  compose 模板里，动它就撞「平台自建五栈的 compose 渲染与产物逐字节不变」这条回归红线（ADR-0085 决策 2）。

与 PostgreSQL 那条路**不一样**的三处，都是刻意的：

| 事项 | PG（存量 + 直连） | MySQL（票 011） |
| --- | --- | --- |
| 执行位置 | 一次性容器里的 `psql`（**容器视角**地址） | 平台进程 + `aiomysql`（**宿主视角**地址，ADR-0087 决策 2/5） |
| 容器侧预检能到哪 | 握手级（`psql SELECT 1`） | 端口级（`nc -z`）——runner 镜像没有 MySQL 客户端，判据在 `externaldb.CONTAINER_HANDSHAKE_ENGINES` |
| 幂等从哪来 | `psql --single-transaction` + 文件级台账 | **只有「重试可达」**：跑该文件之前把待判对象按对象去重查一遍 `information_schema`，再逐句决定跑还是跳过，加上同一份文件级台账 |

判断层覆盖到哪些形态、覆盖不到的怎么表现，2026-12-10 在真 MySQL 8 上逐形态实测过：

| 语句形态 | `parse_guard` | 部分失败后重试 |
| --- | --- | --- |
| `CREATE TABLE t (...)` | 判 `information_schema.tables` | 跳过已建，继续推进 |
| `ALTER TABLE t ADD COLUMN c ...`（单子句） | 判 `information_schema.columns` | 跳过已加，继续推进 |
| `CREATE INDEX i ON t (...)` | 判 `information_schema.statistics` | 跳过已建，继续推进 |
| `ALTER TABLE ... ADD a, ADD b`（多个可识别子句） | `{"kind":"multi"}`，**不判** | 原样重放 → 实测撞 `1060 Duplicate column name` |
| `CHANGE COLUMN` / `ADD INDEX`(子句) / `RENAME TABLE` | 不判（返回 None） | 原样重放 → 实测 `1054 Unknown column` / `1061 Duplicate key name` / `1050 Table already exists` |
| `DROP ...` | **永不判** | 原样重放：实测 `ALTER TABLE t DROP COLUMN c` 撞 `1091 Can't DROP 'c'`。删不掉要报错，不许变静默跳过 |
| DML | 不判 | 作者负责幂等（契约要求），文件级台账保证「每环境一次」 |

两个容易读错的点：`{"kind":"multi"}` 的判据是**可识别子句数 ≠ 1**（`mysqlrun.py:271`），所以
`ALTER TABLE t CONVERT TO CHARACTER SET utf8mb4` 这种**零**个 ADD/DROP/CHANGE 子句的单操作也落进
multi——行为仍是「不判、原样执行」，但按「多子句」理解会误读那一格。另一条是查齐的时机：
`fetch_exists` 在**进入执行循环之前**按对象去重查一遍，所以同一个文件里把同一对象建两遍，
第二遍不会被跳过——判断层服务的是「跨重试推进」，不是「文件内去重」。

两条施工纪律：

1. **`mysqldump` 的可执行注释 `/*!50041 ... */` 一律抛 `UnsupportedScript` 拒绝执行**，不许当注释丢掉。
   MySQL 会执行里面的内容，丢掉就是触发器 / 存储过程静默失踪而台账记 success。优化器 hint
   `/*+ ... */` 相反，按代码保留。未闭合块注释整段交出去让后端报错（与「丢掉」是两种命运）。
2. **对外表述只说「重试可达」，不说「已支持幂等」**。多子句 ALTER 之类的形态是**大声失败**，
   用户文档（`docs/manual/02-apps-import.md` 第 3 章「导入应用直连外部库时，MySQL 的两条限制」与
   `docs/manual/08-governance-settings.md` 第 3 章常见问题）与界面文案都按这个口径写；把它写成承诺书，第一次撞上 1060 的工单就会来打脸。

依赖与离线交付：`requirements.txt` 里是 **`aiomysql` + `cryptography` 两行**，后者不是可选项——
MySQL 8 默认认证 `caching_sha2_password` 缺它连不上任何一台标准 MySQL 8（真栈第一次跑就撞在这），
而 aiomysql 并不传递依赖它。这两行缺失在开发机上看不出来，只在**内网无网的新装环境**暴露，
所以钉成了护栏测试 `tests/test_build_output.py::test_requirements_declare_mysql_driver_and_auth`；
交付文档要写明镜像源必须能取到它们。分段语义与 `frontend/src/utils/sqlSplit.js` 是**两份实现**
（跨语言无法复用），改切分规则必须同步改另一份。

## 环境变量

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `ZEROCODE_DATABASE_URL` | `postgresql+asyncpg://zerocode:zerocode123@localhost:5433/zerocode` | 平台库连接串 |
| `ZEROCODE_TEST_DATABASE_URL` | `postgresql+asyncpg://zerocode:zerocode123@localhost:5433/zerocode_test` | pytest 测试库；多分支并行施工时建议各用独立库 |
| `ZEROCODE_HOST` | `127.0.0.1` | uvicorn 监听地址 |
| `ZEROCODE_PORT` | `8100` | uvicorn 监听端口 |

取值集中在 `app/config.py`，其余代码不重复读环境变量。

## 测试

```powershell
# 后端（需 zerocode-pg16 容器在跑，测试库 zerocode_test）
.venv\Scripts\python.exe -m pytest tests -v

# 前端
cd frontend; npx vitest run
```

`pytest.ini` 已设 `asyncio_mode = auto`、`testpaths = tests`。

## 分支与远程约定

```
origin  https://gitee.com/leerys/zerocode.git

本地 main                     ──跟踪──▶  origin/master        （远端主干名为 master）
```

- 本地主干分支叫 `main`、远端主干叫 `master`，推送用 refspec：`git push --set-upstream origin main:master` 建好跟踪后，在 `main` 上直接 `git push`。
- M2/M3 等在途里程碑使用 linked worktree（如 `D:\project\zc-m2`），与主工作区共享 `.git`，改动只落对应工作树。

## 约定

- 端口：后端 `8100`，前端 Vite dev `8082`，PG 宿主 `5433`；数据库可用环境变量 `ZEROCODE_DATABASE_URL` 覆盖。
- DDL/DML 一律走 `changelog/V<YYYYMMDD>_<序号>_<说明>.sql`，应用启动时自动迁移。
- 测试：`.venv\Scripts\python.exe -m pytest tests -v`（测试库 `zerocode_test`）；前端 `npx vitest run`（在 `frontend/` 下）。
- `apps/` 与 `frontend/dist/` 是生成物，已在 `.gitignore`，不入库；但 `apps/<slug>` 内部各有自己的
  `.git` 版本线（平台自动提交，ADR-0099），宿主上可直接 `git log` 查看；远端仓库（ADR-0103）
  用「历史」抽屉顶部「远端」区绑定或代建后推送 / 仅快进拉取，配置与凭据只住平台库、不写 `.git/config`。
- 提交只显式列文件（`git add <路径>`），不用 `git add -A`；提交前确认目标文件 `git diff HEAD` 为空，避免把无关的在途改动混进同一个提交。

## 领域术语

平台网关、应用域名（`{slug}.zerocode.com`）、routes.json、自签通配证书、miss、控制台等术语定义见仓库根 [CONTEXT.md](../CONTEXT.md)。
