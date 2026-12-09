# 0078 导入应用用通用服务清单：一个应用 = N 个服务 + M 个基础设施容器

- 状态：Accepted
- 日期：2026-12-08
- 关联：ADR-0039（移动栈「基底 + 覆盖层」，本票是它的推广形态）、ADR-0077（库分层）、
  CONTEXT「服务清单」「入口服务」「导入应用」

## 背景

平台今天假设「一个应用 = frontend + backend 两个服务」：一对宿主端口（prod 偶 / dev 奇）、
`prod_roles` 恰好两个镜像 role、prod 健康判定写死 `GET /` + `GET /api/health`、回滚体检与 keep-N 清理
按这两个 role 遍历。Spring Cloud 的典型形态是「注册中心 + 配置中心 + 网关 + N 个业务服务 + 中间件」，
只有网关对外——它不会撑爆端口段（服务间走容器网络），但会撞三件事：服务数量不定、中间件容器要能声明
（现在只有 `appredis` 一个先例）、健康路径不统一。

`app_project.stack` 是 `NOT NULL VARCHAR(40)`，`scale` 是 `NOT NULL`，而
`app_service._check_scale_stack` 双向闸死「large ⇒ Spring Boot 系、small ⇒ 三个小栈」，任何新栈键
都会在创建时 400。

## 决策

1. **服务清单模型**：`app.json` 升级为 `zc-app/2`（`zc-app/1` 存量不变），声明 N 个服务 + M 个基础设施
   容器。每个服务有自己的源码目录、构建方式、启动命令、容器端口、健康路径、环境变量与 dev 跑法
   （探测到开发命令就挂卷跑，否则构建镜像跑）。
2. **对外仍只一个入口**：只有**入口服务**占宿主端口对并接受网关 `{slug}.{域名}` 路由，其余服务走容器
   网络。单体、前后端分离、Spring Cloud 都是这个模型的特例。
3. **导入应用的身份**：`stack='imported'`、`origin='import:zip'`，库模式记在清单的 `db_mode` 字段上
   （NULL = 存量应用或平台托管档，`'external'` = 外部实例）。创建走独立入口，绕过 `_check_scale_stack`；
   按 stack 分派的七处（compose 渲染、`prod_roles`、健康/构建超时、数据轨判定、契约、`PUBLISHABLE_STACKS`）
   新增 `imported` 分支，改为读清单。
4. **清单由平台生成、用户确认、对 AI 只读**：zip 上传后自动探测（Dockerfile / `pom.xml` /
   `package.json` / `requirements.txt` / 启动脚本）生成草稿，用户在向导里确认或修正；AI 可改业务源码与
   SQL，加服务、改端口要人改清单。
5. **清单是单一事实源**：`deploy/`（compose + `.env`）由平台按清单渲染，不允许用户自带
   `docker-compose.yml`——否则镜像 tag、健康探针、回滚、keep-N 都要从 compose 文件里反解。

## 备选方案

- **Spring Cloud 专用档**（识别 Maven modules，自动补 Nacos / Eureka 容器）：导入更自动，但绑定
  Spring Cloud 细节，Go / Python 多服务项目用不上，等于为一种框架做一套子系统。否。
- **只支持单可部署单元**（多模块 Maven 只跑一个 jar）：改动最小，但真 Spring Cloud 集群跑不起来，
  「能不能支持 Spring Cloud」的答案就成了「不能」。否。
- **一期沿用二元模型、多服务留二期**：主链路能先跑通，但 compose 渲染、回滚、keep-N、记账、健康、
  删除清理六处都要在二期重做一遍，且导入应用从第一天起就缺模型。否——模型一次做对，特例自然成立。
- **用户自带 `docker-compose.yml`**：最灵活，平台失去对镜像 tag / 健康 / 回滚 / keep-N 的控制。否。
- **双清单（`app.json` + 独立 `import.json`）**：存量代码零改动，但两份清单必然漂移
  （`load_app_json` / `_compose_meta` / compose 渲染 / 契约准入闸读的是同一份）。否。

## 后果

- **改造面集中在六处遍历点**：compose 渲染（dev/prod）、`prod_roles`、回滚体检、keep-N 清理、
  发布记账、健康探针。它们今天都假设「两个 role、一对端口、两条固定路径」。
- **`zc-app/1` 与 `zc-app/2` 并存**：契约注入的准入闸按 `schema` 值分派，存量应用一行不改；
  反过来，`zc-app/2` 的字段不许被 `zc-app/1` 的渲染器读到（否则会在缺字段时静默取默认值）。
- **端口段压力不变**：服务清单不增加宿主端口占用（只有入口服务占一对），约 95 对的上限不受影响；
  但基础设施容器（Redis / Nacos / MQ）会占容器网络与磁盘，需要在规格里给出体积与卷策略。
- **探测准确率成为体验关键**：误探测必须能手工纠正且不丢已填内容，清单校验要在起栈与发布前各跑一次。
- **导入是一次性动作**：不提供「重新导入覆盖」——它会覆盖 AI 已做的改动。要更新就删应用重导，
  或人在工作台改文件。
