<div align="center">

<img src="frontend/public/favicon.svg" width="60" height="58" alt="ZeroCode Logo" />

# ZeroCode

**团队级私有化 AI 软件交付平台**  
从一句话生成、既有工程纳管、IM 群协同，到多端预览、失败自动回退与独立实例分发

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-6a4bd8?style=flat-square" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/Data_%26_Code-100%25_本机自持-059669?style=flat-square" alt="100% 本机自持" />
  <img src="https://img.shields.io/badge/Runtime-Docker_Compose-0284c7?style=flat-square" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/IM_Channels-飞书_·_企微_·_钉钉-2563eb?style=flat-square" alt="飞书 · 企微 · 钉钉" />
  <img src="https://img.shields.io/badge/LLM-OpenAI_兼容多模型-475569?style=flat-square" alt="OpenAI 兼容多模型" />
</p>

<p>
  <a href="https://www.leerysink.com"><img src="https://img.shields.io/badge/%E5%AE%98%E6%96%B9%E7%BD%91%E7%AB%99%20%E2%86%97-4f46e5?style=for-the-badge" alt="官方网站" /></a>
  <a href="http://159.75.185.70:8100/"><img src="https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E6%BC%94%E7%A4%BA%E7%AB%99%20%E2%86%97-0284c7?style=for-the-badge" alt="在线演示站" /></a>
  <a href="https://www.bilibili.com/video/BV1Nkyxz1EYK/"><img src="https://img.shields.io/badge/90s_%E8%A7%86%E9%A2%91%E9%80%9F%E8%A7%88%20%E2%86%97-fb7299?style=for-the-badge&amp;logo=bilibili&amp;logoColor=white" alt="90s 视频速览" /></a>
  <a href="README-tech.md"><img src="https://img.shields.io/badge/%E6%8A%80%E6%9C%AF%E6%9E%B6%E6%9E%84%E4%B8%8E%E9%83%A8%E7%BD%B2%20%E2%86%92-0f766e?style=for-the-badge&amp;logo=docker&amp;logoColor=white" alt="技术架构与部署" /></a>
</p>

<p>
  <a href="#核心闭环"><img src="https://img.shields.io/badge/%E6%A0%B8%E5%BF%83%E9%97%AD%E7%8E%AF%20%E2%86%93-2563eb?style=for-the-badge" alt="核心闭环" /></a>
  <a href="#进阶场景"><img src="https://img.shields.io/badge/%E8%80%81%E9%A1%B9%E7%9B%AE%E7%BA%B3%E7%AE%A1%E4%B8%8E%20IM%20%E5%8D%8F%E5%90%8C%20%E2%86%93-2563eb?style=for-the-badge" alt="老项目纳管与 IM 协同" /></a>
  <a href="#快速上手"><img src="https://img.shields.io/badge/%E5%BF%AB%E9%80%9F%E4%B8%8A%E6%89%8B%20%E2%86%93-2563eb?style=for-the-badge" alt="快速上手" /></a>
</p>

</div>

> **免安装在线体验**：直达 **[公共演示站](http://159.75.185.70:8100/)**（账号 `tsadmin` / 口令 `tsadmin`；共享环境请勿删除存量应用与会话，数据定期重置）。想先花一分半钟建立整体印象，可看 **[B 站功能速览（01:29）](https://www.bilibili.com/video/BV1Nkyxz1EYK/)**，后续演示持续更新在 **[UP 主空间](https://space.bilibili.com/597875241)**。

<div align="center">
  <img src="docs/images/interface-map.png" width="98%" alt="ZeroCode 三栏控制台全景" />
  <p><sub><b>三栏一体控制台</b>：左侧管理多应用会话 · 中间由 Agent 完成编码、数据库断言与浏览器真机验收 · 右侧实时查看文件树、Diff 变更与工作区记忆</sub></p>
</div>

---

## 为什么选择 ZeroCode

成熟的 AI 编程工具擅长把代码写出来，但环境供给、数据库迁移、预览联调、发布回滚与多租户分发仍卡在交付最后一公里。

ZeroCode 把 Agent 装进一套**完全运行在你自己服务器上**的软件交付流水线：业务成员可通过对话直接交付可用系统，研发团队可导入存量多服务工程并在 IM 群内协同演进。整套平台唯一出网的动作是调用你配置的模型 API，生成产物均为标准前后端源码，无专有 DSL 锁定，随时打包带走。

| 交付环节 | 纯编码 Agent / 传统低代码 | ZeroCode 全链路交付 |
| :--- | :--- | :--- |
| **工程起点** | 仅从零生成代码片段，或锁死黑盒低代码配置 | **五档标准工程模板 + 上传 ZIP 纳管既有项目**，产物均为可独立维护的标准源码 |
| **需求与写盘** | 模糊需求直接盲写，易误改本地工作区 | **首轮澄清门禁**（带推荐项选择题）+ **逐文件 Diff 确认落盘** + 单路径随时回滚 |
| **环境与数据库** | 手工配端口、建库、跑迁移脚本 | 每应用独立 `dev` 预览栈与 `prod` 正式栈，自动分配端口池与三段增量数据轨 |
| **自检与多端预览** | 靠人工起服务盯终端报错 | 内置编译检查 + **浏览器 Sidecar 真机巡检**；PC 抽屉、手机 H5、安卓 APK、小程序同台交付 |
| **发布与容灾** | 线上发挂需人工紧急排障恢复 | **七步自动化发布流水线**，构建、迁移或健康探针任一异常**自动回退**，多版本秒级回滚 |
| **团队协同与治理** | 个人单机工具，难以在客户群或团队内闭环 | **飞书 / 企微 / 钉钉群 `@` 指派与只读答疑** + **应用商店独立实例供给** + **邀请码与配额治理** |

---

## 核心闭环

### 1. 对话式开发：先对齐分叉，再受控落盘

选中目标应用即可提需求，支持粘贴原型图与报错截图（视觉模型看图改页）、`@` 引用工作区文件及执行中插话。动手改代码前，Agent 会先把需求歧义收敛为带推荐项与取舍说明的选择题；执行期可派生独立上下文的**子 run** 分治复杂任务，所有文件新增、修改、删除均经确认落盘并留存完整 Diff，支持按路径一键回滚。

<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/clarify.png" width="96%" alt="需求澄清门禁：带推荐项的选择题" />
      <br />
      <sub><b>首轮澄清门禁</b>：开工前把业务分叉摊成带推荐标签的选择题</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/chat.png" width="96%" alt="任务清单拆解与增量数据轨同步推进" />
      <br />
      <sub><b>任务清单与双轨演进</b>：拆解步骤，同步推进业务代码与 SQL 数据轨</sub>
    </td>
  </tr>
</table>

### 2. 双环境隔离与多端交付：PC · H5 · APK · 小程序

每个应用拥有独立代码目录、独立数据库与自动分配的端口对，一张应用卡片同时管控 **预览环境（`dev`）** 与 **生产环境（`prod`）**，预览期任意调试均不触碰线上数据：

- **PC 端实时内嵌预览**：右侧抽屉直接运行真实前后端服务，支持一键重启、新窗口全屏操作与分服务实时日志追踪。
- **移动端 H5 与安卓壳 APK**：移动栈分别为预览与正式环境生成手机扫码二维码；发布成功后自动打出加载正式环境的远程 URL 壳 APK（支持替换自定义图标，后续改页面免重装出包）。
- **微信小程序通道**：绑定 AppID 与上传密钥后，在同弹框内直接完成小程序开发版编译、上传与预览码生成。

<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/preview.png" width="98%" alt="右侧内嵌预览抽屉实时运行应用" />
      <br />
      <sub><b>内嵌实时预览</b>：抽屉内直接交互验收，支持刷新、复制地址与新窗口打开</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/mobile.png" width="98%" alt="移动端弹框：H5 二维码、APK 打包下载与小程序上传" />
      <br />
      <sub><b>移动端一屏分发</b>：正式 H5 二维码、安卓 APK 下载码与小程序上传同框管理</sub>
    </td>
  </tr>
</table>

### 3. 七步一键发布：失败自动回退，历史版本秒级回滚

点击「发布」即自动串行执行 **发布前检查 → 镜像构建 → 数据库供给 → 数据库迁移 → 正式栈启动 → 联合体检 → 发布记账**，通过后动态刷新中央 OpenResty 网关路由（支持通配域名 HTTPS 与无域名 IP 直连无缝切换）：

- **零半成品上线**：构建、迁移或健康探针任一环节报错，正式环境立即保持或切回上一健康版本，绝不暴露「地址能开但页面报错」的中间态。
- **免重构秒级回滚**：按 `keep-5` 保留历史版本镜像与结构快照，发布历史页点击回滚即刻切回旧版，无需重跑构建。

<div align="center">
  <img src="docs/images/release-pipeline.png" width="96%" alt="ZeroCode 七步发布流水线与失败自动回退机制" />
</div>

### 4. 应用共享与应用商店：一次开发，全团队独立实例复用

- **工作区共享**：将应用按权限共享给团队协作成员，直接在线预览或查看工程演进。
- **商店独立供给**：发布版本一键提审上架；管理员（创始人）在运营台审批通过后，平台自动为申请人供给**完全独立的实例**（独立代码工作区 + 独立数据库 + 独立访问地址），各团队数据物理隔离。
- **克隆库预演升级**：上游应用发布新版时，平台先在真实数据的克隆库上预演增量迁移脚本，校验通过后才变更正式库。

---

## 进阶场景

### 1. 既有工程导入：纳管存量多服务项目与外部中间件

不仅能从零生成应用，还能将团队手头已有的单体、前后端分离或 Spring Cloud 工程打包上传（ZIP），在不篡改原项目代码的前提下接入预览、AI 修改与七步发布流水线：

<div align="center">
  <img src="docs/images/import-arch.svg" width="98%" alt="既有工程导入纳管与外部库及中间件安全直连" />
</div>

- **多服务清单（`zc-app/2`）**：单个应用可声明 N 个业务服务与 M 个基础设施容器，仅唯一**入口服务**占用宿主端口对并接入网关与健康探针；`app.json` 清单对 AI 只读，确保服务拓扑与端口边界只由人掌控。
- **外部数据库与组件安全直连**：导入应用直连使用者既有数据库（最小权限账号，平台不代建删库表，执行宿主与容器双侧连通性预检），并支持登记已有 **RabbitMQ / Kafka / Elasticsearch / MongoDB**。
- **占位符注入与防串流硬闸**：通过 `${ZC_DB_*}`、`${ZC_<组件>_*}` 占位符及 Spring 标准环境变量按环境注入真值，口令只落平台凭据库与 `deploy/.env`（对 AI 禁读）；**硬校验拦截 `dev` 与 `prod` 指向同一数据库或同一中间件隔离域**，杜绝预览调试误消费生产消息。

### 2. IM 渠道协同：在飞书 · 企微 · 钉钉群内直接驱动 Agent

内置统一长连接渠道适配层（后端进程内运行，零额外容器；飞书支持含外部客户的对外共享群，企业微信与钉钉支持内部群），消灭「群里收反馈 → 人肉搬去控制台改」的断层：

<div align="center">
  <img src="docs/images/im-collab.svg" width="98%" alt="IM 渠道双轨协同架构：Owner 指派开发与非 Owner 只读问答" />
</div>

- **Owner 群内 `@` 指派，私聊确认闭环**：应用所有者在绑定群内 `@` 机器人即可派发开发任务，自动携带被引用消息与最近群聊上下文；运行期的写盘确认、澄清追问与内部验收证据**全部走指派人私聊闭环**，群内仅引用原消息贴回整洁的最终结论，正式发布仍由人在控制台拍板。
- **群成员与客户只读问答**：非 Owner 群成员或未绑定的外部客户在群内 `@` 机器人时，自动分流至**独立只读问答会话**，仅挂载代码与库结构只读工具白名单答疑，零写盘与命令执行风险，且与开发任务会话并行不阻塞。

---

## 工程底座

| 能力域 | 核心机制 | 解决的实际问题 |
| :--- | :--- | :--- |
| **浏览器真机巡检** | 独立 Browser Sidecar 容器驱动无头浏览器 | Agent 改完代码可自行打开预览页登录、点击 DOM、截图核验页面渲染与接口报错 |
| **隔离 Python 沙箱** | 一次性无特权容器（工作区只读、遮蔽 `deploy/`、容器网络层公网过滤） | 安全执行数据处理脚本与沙箱命令，原生支持 `.docx` / `.xlsx` / `.pptx` 办公文档读写 |
| **预设编译自检** | 平台白名单容器化检查（`run_check`） | 按栈自动跑前端类型检查与后端编译，不向模型暴露宿主机通用 Shell |
| **账户级技能库** | 兼容 Anthropic `SKILL.md` 开放标准 | 支持直链安装、GitHub 仓库扫描与 AI 一句话生成技能，把团队规范注入 Agent 上下文 |
| **工作区语义记忆** | PostgreSQL `pgvector` 向量召回 + 一键上下文压缩 | 自动沉淀并跨会话召回项目约定与踩坑记录，超长研发会话不爆上下文窗口 |
| **在线代码工作台** | 内置 Monaco Editor 整页工作台 | 浏览器内直接浏览工程树、在线编辑保存、检测并发写冲突，支持整工作区一键导出 ZIP |
| **DB 查询控制台** | 内置 CodeMirror 6 多页签 SQL 控制台 | 随时切换 `dev` / `prod` 环境查表看结构，支持语句拆分、逐条串行遇错即停与页签持久化 |
| **可观测与运行日志** | 容器资源采样 + 多服务时间窗日志整页 | 应用卡片直出 CPU、内存、数据库与工作区磁盘走势；测试与生产日志分轨回溯与实时订阅 |
| **账号与配额治理** | 首号自举管理员 + 一次性邀请码 + 双维配额闸门 | 首个注册账号自动成为管理员（创始人）并关闭开放注册；支持按普通账号卡控应用创建上限与运行容器栈上限 |

<details>
<summary><b>📸 展开查看平台进阶界面实拍（应用双环境卡片 · 资源监控 · DB 查询控制台 · 发布历史）</b></summary>
<br />
<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/apps.png" width="96%" alt="应用卡片：dev/prod 双环境控制与实时资源波形" />
      <br />
      <sub><b>应用双环境卡片</b>：一张卡统管 dev / prod 启停、发布与实时资源读数</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/monitor.png" width="96%" alt="应用资源监控：CPU、内存、数据库与工作区磁盘 24h 趋势" />
      <br />
      <sub><b>24h 资源监控</b>：按应用聚合 CPU、内存、数据库磁盘与工作区占用趋势</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/db-query.png" width="96%" alt="内置 DB 查询控制台：多表结构浏览与 SQL 执行结果" />
      <br />
      <sub><b>DB 查询控制台</b>：多页签 SQL 编辑、格式化、dev/prod 切换与结果集预览</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src="docs/images/release-history.png" width="96%" alt="发布历史：逐版本耗时状态记录与一键回滚" />
      <br />
      <sub><b>发布历史与回滚</b>：逐版本记录构建耗时与日志，支持秒级回滚到任意健康版本</sub>
    </td>
  </tr>
</table>
</details>

---

## 快速上手

### 支持的应用技术栈

| 档位 | 技术栈选型 | 适用场景 |
| :--- | :--- | :--- |
| **小型应用（三档任选）** | `Vue 3 + FastAPI + PostgreSQL`（主推）<br/>`Vue 3 + Express 5 + TypeScript + pg-promise`<br/>`Vue 3 纯前端静态页`（无后端无库） | 内部工具、数据台账、轻量后台、活动展示落地页 |
| **大型业务系统** | `Vue 3 + Spring Boot 3 + PostgreSQL + Redis 7` | 内置完整 RBAC 角色菜单权限、JWT 认证与缓存底座的中大型企业后台 |
| **多端移动应用** | `大型栈底座 + uni-app H5 + 安卓远程壳 APK + 微信小程序` | 需要 PC 管理后台与手机端扫码、APP 安装包、小程序协同作业的业务系统 |
| **既有工程导入** | `imported`（`zc-app/2` 多服务清单 + 外部数据库 + RabbitMQ / Kafka / ES / MongoDB） | 纳管存量单体、前后端分离或 Spring Cloud 项目，复用预览、AI 演进与发布回滚 |

### 两条部署路线

先拉取源码（主仓位于 Gitee，GitHub 为同步镜像）：

```bash
git clone https://gitee.com/leerys/zerocode.git && cd zerocode
```

**路线 A · 本机源码直跑**（适合本地试用或二次开发，需安装 Docker、Node 20.19+/22.12+、Python 3.11+）：

```powershell
# 1. 启动平台 PostgreSQL 16 + pgvector 容器（约定容器名 zerocode-pg16、宿主端口 5433）
docker run -d --name zerocode-pg16 -v zerocode-pgdata-v2:/var/lib/postgresql/data `
  -e POSTGRES_USER=zerocode -e POSTGRES_PASSWORD=zerocode123 -e POSTGRES_DB=zerocode `
  -p 5433:5432 pgvector/pgvector:pg16

# 2. Windows 一键拉起前后端开发环境（macOS / Linux 等价四条命令见 README-tech.md）
.\dev.bat
```

**路线 B · 出包一键部署服务器**（适合团队正式交付，目标机支持 Linux 或带 WSL2 的 Windows，缺 Docker 脚本自动安装）：

```bash
# 1. 在开发机打出完整离线结构交付包 build-output/
./build-output.bat

# 2. 将 build-output/ 传至目标服务器，执行交互式问答一键部署（Windows 目标机双击包内 deploy.bat）
cd build-output && bash deploy.sh
```

> **首次启动必做**：浏览器打开控制台后，**第一个注册的账号自动成为管理员（创始人）**并关闭公开自助注册（后续成员凭管理员在「治理 → 邀请码」签发的一次性邀请码注册）；随后前往 **「设置 → 模型库」** 填入至少一套 OpenAI 兼容模型凭据并设为默认即可开始对话。完整六层架构、网关 HTTPS 配置与排障细节请查阅 **[技术与部署说明（README-tech.md）](README-tech.md)**。

---

## 文档导航

| 阅读目标 | 推荐入口 |
| :--- | :--- |
| 六层系统架构、七步发布内部机制、双路线详细部署、镜像源与网关配置 | **[技术与部署说明（README-tech.md）](README-tech.md)** |
| 控制台全界面操作说明（分八册，含控件清单）、权限影响与常见问题 | **[用户操作手册（docs/user-manual.md）](docs/user-manual.md)** |
| 服务器部署九步问答详解、HTTPS 证书、升级护栏与排障表 | 出包产物内的 `build-output/README-deploy.md` |
| 平台二次开发接口一览、环境变量、测试分层与分支同步约定 | **[开发者指南（docs/developer-guide.md）](docs/developer-guide.md)** |
| 领域统一术语表与架构决策记录（ADR） | **[CONTEXT.md](CONTEXT.md)** · **[docs/adr/](docs/adr/)** |

## 开源协议

本项目基于 **[Apache License 2.0](LICENSE)** 开源。

---

<div align="center">

**ZeroCode — 把 AI 写代码变成可预览、可回退、可协同的软件交付流水线**

[官方网站](https://www.leerysink.com) · [Gitee 主仓](https://gitee.com/leerys/zerocode.git) · [GitHub 镜像](https://github.com/leerysink/zerocode) · [B 站视频空间](https://space.bilibili.com/597875241)

</div>
