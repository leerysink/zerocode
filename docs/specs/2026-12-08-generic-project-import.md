# 通用程序接入（外部项目导入纳管，2026-12-08）

> **2026-12-09 口径变更（ADR-0083）**：导入应用改为**直连使用者已有的两个库**，平台不建库、
> 不建角色、不执行初始化 SQL。因此本文以下内容对导入应用**已作废**，按 ADR-0083 为准：
> US-14 / US-16（init SQL 做基线、反向生成 `schema.sql`）、共识表决策 2 与 10、
> 接缝表的「基线与反向生成」一行（`app/deploy/baseline.py` 已删除）、验收清单第 8 条的
> 「基线 append-only」、以及「一个 PG 单体项目能导入」里的平台托管档前提。
> 保留有效的部分是问题陈述、服务清单模型（ADR-0078）、不改导入项目文件（ADR-0079）、
> 能力边界（ADR-0082）与探测/渲染/预览那条主链。平台自建的五栈一行不改。

- 术语：CONTEXT「导入应用」「服务清单」「入口服务」「平台托管档 / 轻量档」「外部实例」「基线」「平台占位符」
- 前置共识：grill 访谈 2026-12-08（解读 → 20 条逐项对齐 → 共识确认）
- 关联 ADR：[0077](../adr/0077-import-db-tiered-by-engine.md)（库分层）、
  [0078](../adr/0078-generic-service-manifest-model.md)（服务清单与身份）、
  [0079](../adr/0079-platform-never-edits-imported-files.md)（不改导入文件）、
  [0080](../adr/0080-external-instance-boundaries.md)（外部实例边界）、
  [0081](../adr/0081-init-sql-baseline-and-reverse-schema.md)（基线与反向生成）、
  [0082](../adr/0082-imported-app-capability-boundary.md)（能力边界）、
  [0083](../adr/0083-imported-apps-attach-to-third-party-db.md)（改直连，与本文冲突处以此为准）

## 1. 问题陈述

平台今天只能纳管**自己生成的工程**。一条应用的身份被四处同时钉死：

- **栈与规模双向闸**：`app_service._check_scale_stack` 规定 `large` 只能是 Spring Boot 系、`small` 只能是
  三个小栈，任何新栈键在创建时就 400；`app_project.stack` / `scale` 两列都是 `NOT NULL`。
- **二元服务模型**：一个应用 = `frontend` + `backend` 两个目录、两个镜像 role（`compose.prod_roles`）、
  一对宿主端口（`ports.allocate_pair`，8210–8399 约 95 对）、一个网关入口（`gateway_routes` 的
  `{slug: prod_port}`）。
- **固定健康口径**：prod 探 `GET /` + `GET /api/health`，dev 探 `/`（联合健康栈再加后端路径）。
- **平台 PG 双轨**：平台建库建角色（`provision.provision_env`）、结构轨 `schema/schema.sql` 每次全量幂等
  fold（`sqlrunner/run.sh`）、数据轨 `sqlchange/` 三段 + 记账 + 篡改检测、发布前结构等价校验
  （`schemacheck.verify_dev_matches_files`）与破坏性闸门（`prod.compute_schema_diff` + `schemadiff`）、
  发布成功归档 `releases/<version>/schema.sql`。

结果：客户手上已有的项目进不来；进来之后也拿不到一键发布、网关域名与 AI 修改。

现有两条相邻能力都**不是**导入纳管：

- **仓库快照摄入**（ADR-0051）只把公开 Gitee 仓库的**文本正文**烘进 `frontend/public/source/`，
  8 MB / 400 文件预算，不纳管代码、不构建、不发布。
- **商店安装**（`app/store/install.py`）是「把现成工程落成实例」的唯一现有接缝
  （`create_app_project(materialize=...)`），但它的包是平台自己的不可变资产，带锚点与基线重放。

数据库是这条路上最硬的一块：双轨的四根支柱全部是 PostgreSQL 专用实现，而且**两条语义在非 PG 引擎上
不成立**——`psql --single-transaction` 的单事务保证（MySQL / Oracle 的 DDL 隐式提交）与
`schema.sql` 的可重放 fold（MySQL 8 没有 `ADD COLUMN IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS`）。

## 2. 方案概述

新增「导入现有项目」通道：**zip 上传 → 自动探测生成服务清单草稿 → 用户确认 → 平台建库建栈 → 进入与自建
应用同一套预览、发布、网关域名、AI 修改**。

三层结构：

1. **导入通道**：上传 zip（守卫：体积 / 文件数 / 路径穿越 / 符号链接 / 忽略名单 / `deploy/` 保留区 /
   密钥文件）→ 解压到 `apps/<slug>/` → 探测 → 清单确认 → 建库（基线 + 反向生成 `schema.sql`）→
   写 `app.json`（`zc-app/2`）与 `deploy/`。任一步失败回滚平台侧产物。
2. **服务清单模型**（ADR-0078）：一个应用声明 N 个服务 + M 个基础设施容器；只有**入口服务**占宿主端口对
   并接受网关路由。compose（dev / prod）、镜像 role、健康探针、回滚、keep-N、记账全部按清单遍历。
3. **库分层**（ADR-0077）：PG 走**平台托管档**（全套双轨），非 PG 走**轻量档**（外部实例上建两库两角色、
   注入连接串、连通性预检，不跑迁移、不做结构闸门）。

### 接缝（测试靶心）

| 接缝 | 位置 | 形状 |
|---|---|---|
| **导入端点**（最高接缝） | `POST /api/apps/import`（新，`app/api/apps.py`） | multipart zip + 清单 JSON → 201 + app dict；与 `POST /api/apps` 同形。**失败零副作用**：探测与校验在分配端口、建目录、建库之前完成 |
| **清单解析与校验** | `app/deploy/manifest.py`（新） | `load_manifest(root) -> Manifest`、`validate(manifest) -> list[问题]`（纯函数，不写盘） |
| **compose 渲染** | `app/deploy/compose.py` 扩 `imported` 分支 | `render_dev_compose(manifest)` / `render_prod_compose(manifest)`；入参从「栈键 + 两个固定服务」变成「清单对象」 |
| **探测** | `app/importer/detect.py`（新） | `detect(root) -> ManifestDraft`（纯函数：输入目录，输出草稿 dict，不写盘） |
| **基线与反向生成** | `app/deploy/baseline.py`（新） | `run_baseline(app_dir, cred, sql_file)`、`generate_schema_sql(cred) -> str \| None`、`verify_generated(...)`（复用 `schemacheck`） |
| **库分层** | `app/deploy/provision.py` 扩库模式分派（判据取清单 `db_mode`） | `provision_env` / `drop_env` / 重建 dev 库按 `db_mode` 走两条路径；`drop_env` 对 `'external'` 一律跳过 |
| **AI 契约** | `app/deploy/contract.py::build_app_contract` | 按 `app.json` 的 `schema` 值分派：`zc-app/1` 走现有栈契约，`zc-app/2` 走导入版契约 |
| **前端** | `frontend/src/utils/importForm.js`（新）+ `frontend/src/components/ImportWizard.vue`（新，平铺是仓库约定） | 纯函数做校验与载荷组装；组件只收集与 `emit('submit', payload)`，不打桩网络 |

**优先复用已有接缝**：铺源仍走 `create_app_project(materialize=...)`（商店安装用的同一条缝），
端口分配、app.json 落盘、原子回滚全部复用；本票不新开第二条创建路径。

**包名为什么是 `app/importer/` 而不是 `app/import/`**：`import` 是 Python 关键字，
`from app.import import x` 直接是 SyntaxError——目录名建得出来，模块永远 import 不动。

## 3. 用户故事

### 导入通道

- **US-01** 用户在「导入现有项目」向导里填名称与标识、上传 zip、确认清单后创建导入应用；成功返回 201 与
  app dict，形态与 `POST /api/apps` 一致。
- **US-02** zip 守卫分两类，共同不变式是**都不静默丢弃**：
  - **拒收整包**（安全）：绝对路径、`..` 段、Windows 盘符、符号链接条目、总体积或文件数超限。
    这类东西一旦落地就是事故，不是噪声。
  - **跳过并报告**（产物、凭据、平台保留名）：复用 `app/workspace_ignore.py` 的 `IGNORE_DIRS`
    （`.git` / `node_modules` / `__pycache__` / `dist` / `.venv` / `build`，**不另抄一份名单**），
    再加 `target` / `.idea` / `.vscode` / `.next` / `.nuxt` / `coverage` / `__MACOSX`；
    `.env` 与私钥类；以及顶层 `app.json` / `deploy/` / `releases/`（平台保留名）。
    报告里单列文件名与原因——`.env` 不导入意味着凭据要走清单的环境变量重填，
    静默丢掉等于交付一个跑不起来的应用；而为清理 `node_modules` 或改一个 `deploy/` 目录名
    就拒收整包，是把成本推给用户。
    `.env.example` / `.sample` / `.template` 是给人看的模板，**不算凭据**，照常导入。
- **US-03** 自动探测生成清单草稿：扫 `Dockerfile` / `pom.xml` / `package.json` / `requirements.txt` /
  `go.mod` / 启动脚本，推断服务划分、构建方式、容器端口、健康路径、环境变量与 dev 跑法。
- **US-04** 清单确认：用户可改草稿的任何字段；探测不到或不确定的字段显式标为**待确认**，不允许留空提交。
- **US-05** 导入失败零副作用：探测与校验在分配端口、建目录、建库之前完成；失败时平台侧产物全部回滚，
  外部实例上的库按 ADR-0080 保留。
- **US-06** 清单校验在**起栈与发布前各跑一次**；不合法时给出可执行的中文错误（指出哪个服务的哪个字段）。

### 服务清单与运行

- **US-07** 一个应用可声明 N 个服务，每个服务有自己的源码目录、构建方式、启动命令、容器端口、健康路径、
  环境变量与 dev 跑法。
- **US-08** 一个应用可声明 M 个基础设施容器（Redis / Nacos / MQ 等），声明镜像、命令、卷与环境变量；
  它们不对外发布端口。
- **US-09** 入口服务唯一：只有它占宿主端口对（prod 偶 / dev 奇）并接受网关 `{slug}.{域名}` 路由，其余服务
  走容器网络；清单里出现多个入口服务即校验失败。
- **US-10** dev 跑法按服务声明：探测到开发启动命令（`package.json` 的 `dev`、`mvn spring-boot:run`、
  `uvicorn --reload`）就挂卷跑（改代码即时生效）；没探测到就构建镜像跑（与 prod 同一个镜像）。
- **US-11** 健康判定按清单：入口服务声明健康路径（可多路径、可声明 `tcp`），缺省 `/`；发布体检与 dev
  就绪等待**共用同一份判据**（不允许两处各写一份）。

### 数据库

- **US-12** PG 项目走平台托管档：平台建 `<slug>_dev` / `<slug>_prod` 两库两角色，凭据落
  `dbcred.<slug>.<env>` 与 `deploy/.env`；双轨全套生效（fold、三段数据轨、等价校验、破坏性闸门、快照归档）。
- **US-13** 非 PG 项目走轻量档：用户提供外部实例地址与管理员凭据，平台在其上建两库两角色、注入连接串，
  并在导入时做**连通性预检**；失败给出可执行原因（地址错 / 凭据错 / 防火墙 / 白名单 / 容器网络不可达）。
- **US-14** init SQL 做基线（PG 档）：一次性执行建库，并把该文件**原样**记入数据轨（append-only、记账、
  不可修改）；不要求幂等，不参与 fold。
- **US-15** 结构真相反向生成（PG 档）：`pg_dump --schema-only` → 转成幂等可重放 DDL → 写入
  `schema/schema.sql`；生成后立即在 `<slug>_verify` 临时库从零 fold + 结构等价校验；**不通过则留空并告警**，
  导入仍然成功。
- **US-16** init SQL 缺失时建空库，`schema.sql` 由 dump 生成（可能为空），后续建表走双轨。
- **US-17** 轻量档不跑迁移、不做结构闸门；发布结果与体检文案如实标注「本应用库结构不由平台管理」，
  不伪装成「校验通过」。
- **US-18** 轻量档下 AI 靠只读 `db_query` 连外部实例获知结构（表 / 列 / 主键 / 查数据），用应用角色凭据；
  平台不长期持有实例级凭据。
- **US-19** 外部实例边界：删除应用与导入失败**永不在外部实例上 DROP**，只删平台侧产物并给出清理提示
  （库名、角色名、所在实例）；管理员凭据导入后即弃。
- **US-20** 重建 dev 库：PG 档照旧；外部实例需用户**重填管理员凭据**，高危确认后 DROP 并重建
  `<slug>_dev`（不动 `<slug>_prod`）。

### 发布

- **US-21** 发布七步对导入应用照走（preflight / build / provision / migrate / deploy / health / record），
  其中 migrate 步与两道结构闸门按库分层启用或跳过。
- **US-22** 平台绝不修改导入项目的文件：preflight 对导入应用**不产出任何 `fix` 项**（不补 `nginx.conf`、
  不补 Dockerfile 的 `COPY nginx.conf`、不注入镜像源 `ARG`/`ENV`、不改 `package.json` 的 build 脚本）。
- **US-23** 发布失败自动回退：按清单的服务清单遍历镜像 tag；体检不过回退上一版本；**数据库永不回滚**。
- **US-24** keep-N 镜像清理、发布记账（`images` / `sqlApplied`）、删除应用时的栈清理都按清单的服务清单遍历，
  不是写死 `frontend` / `backend` 两个 role。

### AI 修改

- **US-25** 导入版契约注入：服务清单在哪、每个服务的构建 / 启动 / 健康路径、环境变量占位符、
  双轨纪律（PG 档）或「结构变更由人线下执行」（轻量档）、不改清单与 `deploy/`。`schema.sql` 缺失时
  契约换一套表述（不许照抄「读 `schema.sql` 取权威结构」）。
- **US-26** 清单对 AI 只读：AI 可改业务源码与 SQL；加服务、改端口、改健康路径要人改清单；AI 试图写清单时
  写工具拒绝并说明原因。
- **US-27** 导入应用复用现有 Agent 工具面（读 / 写文件确认 / 预览 / 日志 / `db_query` / `db_schema` /
  `sqlchange_status` / `release_preflight`），**不新增工具**。

### 能力边界与治理

- **US-28** 导入应用开放：预览 / 发布 / 启停 / 网关域名 / AI 修改 / 工作台文件浏览与编辑 / 打包下载 /
  只读分享；计入 `quota.max_apps` 与 `quota.max_running_stacks`。
- **US-29** 导入应用禁止：上架商店（含试用与升级）、移动端 APK 壳、小程序上传与分发；入口置灰并给原因，
  **判据在服务层**（前端置灰只是呈现）。
- **US-30** 应用卡片与详情页显示来源标记（`origin='import:zip'`），用户能一眼分清哪些应用能上商店。
- **US-31** 导入是一次性动作：不提供「重新导入覆盖」（它会覆盖 AI 已做的改动）；要更新就删应用重导，
  或人在工作台改文件。

## 4. 已定决策

| # | 决策 | 后果 / 依据 |
|---|---|---|
| 1 | 修改边界：AI 对话改代码 + 平台发布 | 需要导入版契约；dev 预览必须能快速迭代（US-10） |
| 2 | 库由平台托管两库 + init SQL 做基线 | dev/prod 并行保留（ADR-0077） |
| 3 | 引擎分层：PG 全套双轨 / 非 PG 轻量档 | 单事务与可重放 fold 在非 PG 不成立，如实声明 |
| 4 | 非 PG 实例由用户提供，平台在其上建两库两角色 | 平台要装该引擎客户端库；容器网络要能到外部实例 |
| 5 | 通用服务清单：N 服务 + M 基础设施，对外一个入口 | compose / 回滚 / keep-N / 记账 / 健康 / 删除全部按清单遍历（ADR-0078） |
| 6 | 导入载体：zip 上传 | 体积 / 文件数 / 路径穿越 / 符号链接 / 忽略名单 / 密钥文件守卫 |
| 7 | 清单来源：自动探测草稿 + 用户确认 | 探测准确率是体验关键；误探测要能手工纠正且不丢已填内容 |
| 8 | dev 跑法按服务声明：能挂卷就挂卷，否则构建镜像 | 两条 dev 路径都要测 |
| 9 | 健康判定：清单声明（可多路径、可 `tcp`），缺省 `/` | 发布回退与 dev 就绪共用一份判据 |
| 10 | init SQL：执行做基线 + 从库反向生成 `schema.sql` + 立即验证 | 新增 dump → 幂等 DDL 生成器；验证是安全网（ADR-0081） |
| 11 | 环境变量：清单声明 + 平台占位符，值存平台库 + `deploy/.env` | 不改应用代码就能切 dev/prod |
| 12 | 发布闸门：PG 保留等价校验 + 破坏性闸门；轻量档全跳 | 轻量档的「发布成功」含义变窄，文案要如实 |
| 13 | 平台绝不修改导入项目的文件 | 三处存量回填对导入应用整体跳过（ADR-0079） |
| 14 | 删除应用与导入失败：永不在外部实例上 DROP | 只删平台侧产物 + 清理提示（ADR-0080） |
| 15 | AI 契约：清单只读，AI 改业务代码与 SQL | 加服务 / 改端口要人改清单 |
| 16 | 能力边界：部署与修改全开，禁商店与移动端 | 判据在服务层（ADR-0082） |
| 17 | 身份：`stack='imported'` + `origin='import:zip'` + 清单字段 `db_mode`（表列随票 010 连同消费方一起加） | 按 stack 分派的七处新增 `imported` 分支 |
| 18 | 轻量档 AI 靠只读 `db_query` 连外部实例获知结构 | 每引擎一个驱动 + 一份 `information_schema` 方言 |
| 19 | 外部实例管理员凭据不长期存，重建 dev 库时重填 | 平台不长期持有高权限凭据（ADR-0080） |
| 20 | 外部实例允许「重建 dev 库」（用户显式高危动作） | #14 的唯一例外，需高危确认 |

**访谈中由我拍板、可否决的几条**：

- **清单形态**：扩展 `app.json` 为 `zc-app/2`，`zc-app/1` 存量零改动。单清单避免漂移
  （`load_app_json` / `_compose_meta` / compose 渲染 / 契约准入闸读的是同一份）。
- **端口**：只有入口服务占宿主端口对，其余服务走容器网络——网关单入口 + 端口段只有约 95 对。
- **导入是一次性动作**：不提供「重新导入覆盖」。
- **配额**：导入应用同样计入 `quota.max_apps` 与 `quota.max_running_stacks`（它就是一行 `app_project`）。
- **init SQL 缺失**：建空库，`schema.sql` 由 dump 生成（可能为空）。
- **导入向导**：独立多步向导（上传 → 探测 / 确认清单 → 数据库 → 名称与标识），不是在现有三步向导里加一格。

## 5. 测试决策

### 红线测试（不可逆后果的钉子）

1. **外部实例永不 DROP**：清单 `db_mode='external'` 时，删除应用与导入失败回滚都**不得**调用 `drop_env`。
   用变异测试钉住——把分派去掉，测试必须红（纯函数有测试 ≠ 被调用）。
2. **平台不改导入文件**：preflight 对 `imported` 不产出任何 `fix` 项；且一次完整发布前后，导入应用目录
   （排除 `deploy/`、`app.json`、`schema/`、`sqlchange/`、`releases/`、`README.md` 的发布块）的文件哈希必须一致。
3. **反向生成必须验证**：`generate_schema_sql` 的产物先过临时库 fold + 结构等价校验才落盘；
   验证失败时 `schema/schema.sql` **不存在**（不是空文件）。
4. **清单对 AI 只读**：写工具对清单路径必须拒绝，并给出「加服务 / 改端口要人改清单」的原因。
5. **商店与移动端在服务层拒**：把前端置灰去掉，服务层仍必须对 `imported` 返回拒绝。
6. **入口服务唯一**：清单里两个入口服务 → 校验失败；端口只分配一对。
7. **健康判据单份**：发布体检与 dev 就绪取同一个函数（现有 `_dev_probe_paths` 的教训：两处各写一份必然漂移）。
8. **基线 append-only**：已记账的基线文件被修改 → 迁移容器以退出码 3 拒（篡改检测），导入路径不得绕过。

### 「完成」长什么样

- 一个真实的**多服务 Spring Cloud** zip 能导入、预览、发布、拿到 `{slug}.{域名}`；AI 改一处业务代码后重新
  发布成功。
- 一个 **MySQL** 项目能导入（轻量档）、预览、发布；发布文案如实标注「本应用库结构不由平台管理」。
- 一个 **PG 单体**项目能导入；**第二次**发布时破坏性闸门生效（说明 `releases/<version>/schema.sql` 基线成立）。
- 删除一个外部实例的导入应用：外部实例上两库仍在，平台给出库名 / 角色名 / 实例的清理提示。

### 回归面（`zc-app/1` 路径必须零改动）

现有五栈的 compose 渲染（dev / prod）、`prod_roles`、回滚体检、keep-N 清理、发布记账、健康探针、
删除清理、契约注入、`_check_scale_stack` 的双向闸——全部保持原行为。导入应用走 `imported` 分支，
不得反过来改动存量分支的判据。

## 6. 明确不做

- **不做其他导入载体**：私有 Git 仓库 token、GitHub / GitLab、submodule 展开（ADR-0051 的边界原样保留）；
  本机目录登记不做（与「导入后归平台管」的边界冲突）。
- **不做「重新导入覆盖」**。
- **不做 MySQL→PG 的 DDL 转换器**（静默转错比拒收更贵）。
- **不承诺「任意数据库零改动」**：每加一个引擎 = 一个驱动 + 一份 `information_schema` 方言 +
  建库 / 角色语句变体。规格按「新增一个引擎的清单」列出。
  > **实现补记（2026-12-10）**：这份清单本节没写出来，已落到
  > [`docs/developer-guide.md`](../developer-guide.md) 的「导入应用的 MySQL 迁移：执行边界与红线」一节；
  > 更细的 18 处触点盘点在票 015（交接目录里的非提交物）。该票同时记下本轮实测发现的读取面缺口：
  > 外部 MySQL 应用的操作台与 `db_query` / `db_schema` 仍按平台引擎的 dialect 派生连接，未接引擎。
- **不做导入应用上商店**（含试用与升级）、**不做导入应用的移动端 APK 壳与小程序分发**。
- **不做用户自带 `docker-compose.yml`**（镜像 tag、健康、回滚、keep-N 都要从 compose 反解）。
- **不做平台修改导入项目文件**：镜像源注入对导入应用不生效，内网构建慢是已知代价。
- **不做 AI 改服务清单**（加服务 / 改端口 / 改健康路径要人改）。
- **不做外部实例的运维**：高可用、备份、监控、扩缩容都归用户。
- **不做外部实例上 prod 库的 DROP**（任何路径都不做）。
- **不做非 PG 的结构轨与迁移**：轻量档没有 `schema.sql`、没有 `sqlchange/`。
- **不做导入向导里的「先预览再决定是否导入」**：先导入再预览。
- **不接只有一个生产库的第三方项目**（ADR-0083）：直连模式要求使用者**已经有 dev 与 prod 两个库**，
  平台不建库也不拷贝。将来若要做「从 prod 拷一份出来当 dev」，那是新能力，不是本规格漏了一项——
  写在这里就是为了将来不被当成缺陷报上来。
- **本版不给非 PG 引擎的握手级连通性判据**（ADR-0084 决策 6）：MySQL 的驱动与
  `information_schema` 判断层随票 011 到位，在那之前外部 MySQL 只探到端口级，
  「口令错」与「来源没放开」分不出来。界面文案不许提前承诺四类原因都能判。

## 7. 补充说明

### 风险与待实测（按成本升序）

1. **服务清单改造是最大一块**：compose 渲染（dev / prod）、`prod_roles`、回滚体检、keep-N 清理、
   发布记账、健康探针、删除清理——今天都假设「两个 role、一对端口、两条固定路径」。
2. **反向生成器的形态清单**：无 `IF NOT EXISTS` 的 `CREATE TABLE`、独立的
   `ALTER TABLE ... ADD CONSTRAINT`、无 `IF NOT EXISTS` 的 `CREATE INDEX`、`SET` / `OWNER TO` /
   `GRANT` / `COMMENT ON` / psql 元命令的剥离。`schemacheck.normalize_dump` 是**为比对规范化**，
   **不能**复用为**为重放生成**——两者目标不同。
3. **外部实例连通性**：应用容器在 `default` / `zcnet` 网络上，要能到达用户外部实例（防火墙 / 白名单 /
   内网地址）。导入时的连通性预检必须给出可执行的错误文案。
4. **探测准确率**：误探测要能手工纠正且不丢已填内容；清单校验在起栈与发布前各跑一次。
5. **基础设施容器的体积与卷策略**：端口段不受影响（只有入口服务占端口），但镜像与磁盘会涨。
6. **非 PG 驱动安装面**：驱动进 `requirements.txt` 与平台镜像，要确认与 ADR-0072 的镜像清单不冲突
   （那 5 个是**平台安装全路径**镜像，驱动属构建期依赖）。

### 分期建议（供 to-tickets 参考）

- **一期**：zip 导入 + 服务清单模型（先支持「前端 + 后端」两服务的特例，但**模型按清单写**）+ PG 平台
  托管档 + 基线 / 反向生成 + 发布 + AI 契约 + 能力边界 + 来源标记。
- **二期**：轻量档（外部实例）与多服务 / 基础设施容器的完整形态（Spring Cloud）。
- **三期**：更多引擎的驱动与方言。

理由：一期就能验证「导入 → 预览 → 发布 → AI 改」主链路；**服务清单模型必须一期就按清单写**，
否则二期要重做那六处遍历点。

### 需要触碰的既有文件（定位用，非拆票）

`app/services/app_service.py`（旁路 `_check_scale_stack`、新创建入口）、`app/deploy/compose.py`
（`imported` 分支 + 按清单渲染）、`app/deploy/prod.py`（preflight 分派、按清单遍历 role）、
`app/deploy/engine.py`（健康判据分派）、`app/deploy/provision.py`（库模式分派）、
`app/deploy/contract.py`（按 `schema` 值分派）、`app/deploy/schemacheck.py`（复用等价校验）、
`app/api/apps.py`（新端点）、`changelog/`（票 010 才加 `db_mode` 列；`stack` 宽度 40 已够）、
`frontend/src/views/AppsView.vue` 与新组件（导入向导、来源标记）。
新增模块：`app/deploy/manifest.py`、`app/deploy/baseline.py`、`app/importer/detect.py`、
`app/importer/zipguard.py`、`frontend/src/utils/importForm.js`、`frontend/src/components/ImportWizard.vue`。
