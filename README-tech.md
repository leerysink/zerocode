# ZeroCode 技术与部署说明

本文收录 ZeroCode 的系统架构、发布流水线机制、技术栈选型、本地源码运行、出包一键部署、项目结构与仓库镜像同步。  
面向产品功能与上手体验的介绍请看 **[README.md](README.md)**；面向平台二次开发与维护的接口、环境变量与测试约定请看 **[开发者指南](docs/developer-guide.md)**。

[ 系统架构 ](#系统架构) · [ 发布流水线 ](#发布流水线) · [ 技术栈 ](#技术栈) · [ 部署与出包 ](#部署与出包) · [ 项目结构一览 ](#项目结构一览) · [ 仓库与镜像 ](#仓库与镜像)

---

## 系统架构

![ZeroCode 系统架构：从对话生成到发布回退的六层结构](docs/images/architecture.png)

六个层次，一台机器全跑通：

| 层次 | 它负责什么 |
| --- | --- |
| **使用者入口** | 平台控制台（Vue 3 单页：聊天 / 应用 / 工作台 / 商店 / 技能 / 治理 / 设置）＋ 中央 OpenResty 网关（通配域名 HTTPS，按 `routes.json` 动态路由）＋ IM 渠道机器人（飞书 / 企微 / 钉钉长连接） |
| **平台服务层** | FastAPI 的 API 路由与 WS 通道、部署套件 `deploy`、工程导入 `importer`、IM 桥接 `im`、应用商店 `store` 与账号配额治理 |
| **AI 引擎层** | Agent 循环与**写盘确认**、子 run 委派、工具集与上下文（`ask_user` 选择题、`@` 引用、粘图、浏览器 Sidecar 真机巡检、隔离 Python 沙箱）、账户级 `SKILL.md` 技能库与 pgvector 工作区记忆 |
| **生成与纳管产物层** | 每个应用独立成套：代码工作区 `apps/{slug}`（自建五档模板栈或 `zc-app/2` 导入多服务清单）+ `dev` 预览栈 + `prod` 正式栈，端口与数据库各自隔离 |
| **运行时与基础设施** | PostgreSQL 16 + pgvector（平台库与自建应用分库）、Docker / Compose / `zcnet` 内部网、大型栈私有 Redis 7、Browser Sidecar 与一次性沙箱容器 |
| **外部依赖** | 大模型服务、导入应用直连的外部数据库与中间件（RabbitMQ / Kafka / ES / MongoDB）、apt / PyPI / npm 镜像源、域名与证书——全部可替换、可私有化 |

**唯一出机器的动作**，是把上下文交给模型 API；生成的代码与数据都留在本地。产物是标准工程，随时能用熟悉的编辑器打开、纳入你自己的版本管理。

> 端口与命名都是约定值：平台后端 `:8100`、前端 dev `:8082`、平台库宿主 `:5433`、应用端口池 `8210-8399`、连库别名 `zerocode-pg16:5432`。上面那张图逐条取自仓库源码，可编辑源在 [docs/diagrams/](docs/diagrams/)。

---

## 发布流水线

![发布流水线七步与失败自动回退](docs/images/release-pipeline.png)

预览满意后点「发布」，剩下七步不用碰终端：**发布前检查 → 镜像构建 → 数据库供给 → 数据库迁移 → 正式栈启动 → 联合体检 → 发布记账**。进度条逐步点亮，跑完直接给出可访问地址，局域网内同事即可打开。

任何一步失败，都不会打断同事正在用的那个版本：

- **自动回退** —— `build` / `migrate` / `health` 任一处抛错，正式栈立刻指回上一个通过体检的版本，不会出现「地址在、页面挂了」的中间态。
- **失败留痕** —— 失败步骤连同日志进发布历史；网关路由只收 `running` 的栈，地址不会指向一个没体检过的版本。
- **一键回滚** —— 发布历史逐版本列着时间、状态与耗时，点回滚即切回该版本，**不需要重新走一遍构建**；版本镜像与结构快照按 `keep-5` 保留。

### 网关、预览主机与移动端配置要点

- **通配域名网关与直连回退**：配好中央 OpenResty 网关后，正式应用可走 `https://{应用名}.域名` 直达；域名还没备案时把 `ZEROCODE_SSL_ENABLE` 设为 `false`，地址退回 `http://<IP>:<端口>` 直连，网关不用拆。
- **手机联调本机预览**：`dev` 与 `prod` 是两套互不影响、各自一份库和端口的栈。手机要连本机预览时，把 `ZEROCODE_PREVIEW_HOST` 配成宿主 IP，同网手机即可打开。
- **微信小程序通道**：绑 AppID 与上传密钥、配好 request 合法域名与上传 IP 白名单后，平台负责编译、上传开发版和出预览码；提审与发布仍回微信后台做。

---

## 技术栈

| 层次 | 选型 |
| --- | --- |
| 生成的应用 · 小型 | 三档任选：Vue 3 + FastAPI + PostgreSQL（主推）、Vue 3 + Express 5 + TypeScript + pg-promise、纯前端静态页（Vue 3，无后端无库） |
| 生成的应用 · 大型 | Vue 3 + Spring Boot 3（含 RBAC 权限体系、JWT 认证、Redis 登录态） |
| 生成的应用 · 移动端 | 在同一套大型底座上多生成一份 uni-app 工程，出 H5；平台另打一个加载正式 H5 的安卓壳 APK，并支持微信小程序开发版编译上传与预览码 |
| 导入的应用 · 多服务 | `imported`（`zc-app/2` 服务清单：N 服务 + M 基础设施容器；直连外部数据库实例及 RabbitMQ / Kafka / Elasticsearch / MongoDB 外部组件） |
| 平台后端 | Python 3.11+、FastAPI、SQLAlchemy、asyncpg、Pydantic 2（内建飞书 / 企微 / 钉钉 IM 长连接桥接） |
| 平台前端 | Vue 3.5、Ant Design Vue、Pinia、Vue Router、Vite、Monaco Editor（工作台）、CodeMirror 6（DB 控制台） |
| 运行、巡检与交付 | Docker Compose（应用 dev/prod 容器）+ 中央 OpenResty 网关 + Browser Sidecar（真机巡检）+ 一次性隔离 Python 沙箱（含 `.docx`/`.xlsx`/`.pptx`） |
| AI 接入 | OpenAI 兼容多模型凭据（按会话切换）+ Anthropic `SKILL.md` 技能标准 + pgvector 语义记忆 |

> 生成的是**标准工程代码**，不是黑盒——可以直接用熟悉的编辑器打开、纳入你自己的版本管理。

---

## 部署与出包

先把代码拉下来（主仓在 Gitee，GitHub 那份是镜像）：

```bash
git clone https://gitee.com/leerys/zerocode.git
cd zerocode
```

两条路线，按你要什么选：

| 你想要的 | 走 | 需要的工具 |
| --- | --- | --- |
| 本机马上跑起来自己用，或改平台代码 | **路线 A** 源码直跑 | Docker、Node 20.19+ / 22.12+、Python 3.11+ |
| 装到一台服务器或同事的机器上正式交付 | **路线 B** 出包 → 一键部署 | 打包机：Node + Python（**不需要 Docker**）；目标机：Linux，或带 WSL2 的 Windows——Docker 缺了脚本自己装 |

### 路线 A · 源码本机跑通

**1）起平台数据库**（pgvector 镜像，宿主端口 5433；`-v` 必带，否则数据落在匿名卷里，下次 `docker rm` 就没了）：

```powershell
docker run -d --name zerocode-pg16 `
  -v zerocode-pgdata-v2:/var/lib/postgresql/data `
  -e POSTGRES_USER=zerocode -e POSTGRES_PASSWORD=zerocode123 -e POSTGRES_DB=zerocode `
  -p 5433:5432 pgvector/pgvector:pg16
```

容器名与端口是约定值，不是随便起的：已发布的应用靠 DNS 别名 `zerocode-pg16:5432` 连库。

**2）一键拉起开发环境**（Windows，仓库根）：

```powershell
.\dev.bat
```

它依次尝试启动 PG 容器 → 建 `.venv` 并装后端依赖 → `npm install --prefix frontend` → 新窗口起后端 `:8100`、当前窗口起 Vite `:8082`，并自动打开浏览器。改前后端代码即时生效。故意不带 `--reload`：部署套件会往 `apps/` 写生成文件，热重载会被自己触发到刷屏。

**3）macOS / Linux 的等价手工四条**（仓库里的 `.bat` 入口只在 Windows 可用）：

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
npm install --prefix frontend
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8100 &   # 后端
npm run dev --prefix frontend                                             # 前端 http://127.0.0.1:8082
```

**4）只对外开一个端口**（不要 Vite，构建产物由后端直接托管）：

```powershell
.\build.bat    # 进 frontend 执行 npm run build，产物 frontend/dist
.\start.bat    # uvicorn app.main:app --host 127.0.0.1 --port 8100
```

**5）配模型**：打开 <http://127.0.0.1:8082>（或 `:8100`）→ 注册账号 → 「设置 → 模型库」填一套 OpenAI 兼容凭据（Base URL / 模型名 / API Key）并设为默认。

> **没配模型就先聊天，会一直报连接错误**——回落链取不到凭据时它会直接去连官方端点然后超时，这不是网络问题。
>
> 端口约定：平台后端 `8100`、前端 dev `8082`、平台库宿主 `5433`；每个应用的 dev / prod 端口由平台从 `8210-8399` 自动分配。

### 路线 B · 出包，一键部署到别的机器

**1）打包**（在开发机跑仓库根的 `build-output.bat`，双击或命令行都行）：

```powershell
.\build-output.bat                        # 只出平台，不带预置应用
.\build-output.bat --slugs test1,sqlc002  # 连这两个应用一起带过去
.\build-output.bat --gateway-domain demo.example.com    # 通配域名网关
.\build-output.bat --apt-mirror mirrors.aliyun.com --pypi-mirror https://mirrors.aliyun.com/pypi/simple --npm-registry https://registry.npmmirror.com
```

它先构建前端，再把 `build-output/` 整目录组装出来：`docker-compose.yml`、后端与浏览器 sidecar 的 Dockerfile、由 `changelog/` 全量合成的 `init.sql`、四份部署脚本（`deploy.sh` / `deploy_lib.sh` / `deploy.ps1` / `deploy.bat`）和一份 `README-deploy.md`。所有闸门（重放安全、幂等、端口冲突、凭据扫描）全过才换包；任何一道不过，上一次的包原样不动。

**2）传到目标机**：整个 `build-output/` 目录搬过去（`scp`、共享盘、先压成 zip 再解都行）。

**3）跑部署**——Linux 目标机一条命令：

```bash
cd build-output
bash deploy.sh
```

Windows 目标机：双击包根的 `deploy.bat`，或在 PowerShell 里 `powershell -ExecutionPolicy Bypass -File .\deploy.ps1`。它只负责把 WSL2 与发行版弄成可用状态、把包推进发行版，然后在发行版里跑**同一份** `deploy.sh`——部署判定一条都不留在 Windows 侧。

脚本全程问答式、没有命令行参数，按顺序收：这次是新增还是升级、部署根（默认 `/opt/zerocode`）、库账号与口令、控制台端口、预览展示地址、三个镜像源、要不要起中央网关。缺 Docker 会装（可选配 registry 加速），端口被占会点名占用者是容器还是宿主进程再问你怎么腾，升级时只镜像 `backend/` `browser/` `frontend/` 三棵、现场产物一个不碰。答过的非敏感项落盘在部署根的 `.deploy-answers`，下次一路回车复用。

**4）验收**：跑完打印控制台地址 `http://<服务器IP>:8100`、预览地址基座与端口段。**第一个注册的账号自动成为管理员（创始人）**并接管包里的预置应用；随后到「设置 → 模型库」换成你自己的模型凭据。

> ⚠️ 升级后要放新人进来，得先以那个管理员账号登录左栏「治理」→「邀请码」签一枚码发过去——**注册入口在第一个账号落地后就关闭了**（ADR-0069），不带码的注册会被拒。存量账号照常登录，不受影响。
>
> 九步问答的细节、中央网关 HTTPS 与证书、预置应用「先预览再发布」的固定顺序、升级护栏（哪八项现场产物绝不碰）与整张排障表，都在包内 `build-output/README-deploy.md`。
>
> 境内机器直连 Docker Hub / PyPI / npm 拉不动时：出包时给 `--apt-mirror` / `--pypi-mirror` / `--npm-registry`，或在部署问答里现场改——同一份源会同时管住平台自己和它起出来的每一个应用栈。域名还没备案时把 `ZEROCODE_SSL_ENABLE` 答成 `false`，应用地址会退回 `http://<IP>:<端口>` 直连，网关不用拆。

> 接口一览、环境变量、测试与分支约定等施工细节，见 [开发者指南](docs/developer-guide.md)。

---

## 项目结构一览

```
app/         平台后端（FastAPI：agent 引擎 / api 路由 / deploy 部署套件 / importer 工程导入 / im 渠道协同 / skills 技能库 / store 应用商店）
frontend/    平台前端（Vue 3 单页：聊天 / 应用 / 工作台 / DB 控制台 / 商店 / 技能 / 治理 / 设置）
gateway/     中央 OpenResty 网关（通配域名 HTTPS + 动态路由）
browser/     浏览器真机巡检 Sidecar 容器镜像与服务
sandbox/     Agent 隔离 Python / 命令执行与办公文档沙箱镜像
docs/        用户手册、开发者指南、设计规格、架构图可编辑源与配图
apps/        生成或导入的应用工作区（本机运行期目录，不入库）
changelog/   平台自身数据库迁移脚本（启动时自动执行）
tests/       后端测试，与 app/ 分层对应
```

---

## 仓库与镜像

| 位置 | 地址 | 角色 |
| --- | --- | --- |
| Gitee | <https://gitee.com/leerys/zerocode.git> | **主仓**，日常提交、分支与 Issue 都在这里 |
| GitHub | <https://github.com/leerysink/zerocode> | 完整历史镜像 |

两边分支一一对应，只有一处命名差异：主仓的默认分支 `master` 对应 GitHub 的 `main`（GitHub 建仓时的默认分支名习惯），`feature/*` 分支同名。

GitHub 侧请只当作镜像读，**不要直接在 GitHub 上提交**——一旦它多出主仓没有的提交，主仓的 `master` 就不再能快进推上去，得先手工把那段提交回收进主仓才能继续同步。日常同步用显式 refspec：

```bash
git remote add github git@github.com:leerysink/zerocode.git   # 只需一次
git push github master:refs/heads/main                        # 每次主仓更新后
```

镜像只反映**已提交**的内容，本机未提交的改动不会跟过去。

---

## 相关文档

| 你要的是 | 去哪儿看 |
| --- | --- |
| 产品介绍、在线体验与核心能力 | [README.md](README.md) |
| 界面怎么操作、每个按钮点了会怎样 | [用户操作手册](docs/user-manual.md) |
| 部署九步问答、网关 HTTPS、升级护栏、排障表 | 出包后的 `build-output/README-deploy.md` |
| 项目结构、接口一览、环境变量、测试与分支约定 | [开发者指南](docs/developer-guide.md) |
| 两张架构图的可编辑源与导出方式 | [docs/diagrams/](docs/diagrams/) |
| 术语定义与架构决策的来龙去脉 | [CONTEXT.md](CONTEXT.md) 与 [docs/adr/](docs/adr/) |
