# 导入应用连接外部中间件（外部组件登记与占位符泛化）

- 日期：2026-12-16
- 状态：Draft（待 to-tickets）
- 关联：ADR-0078（服务清单模型）、ADR-0079（平台绝不改导入包）、ADR-0083~0086（外部实例与凭据登记）、
  ADR-0082（能力边界）、`docs/specs/2026-12-08-generic-project-import.md`、
  CONTEXT「外部实例」「平台占位符」「服务清单」「外接配置中心」「外部组件」

## 1. 问题陈述

导入应用的清单已经能声明 N 个服务与 M 个基础设施容器，但**平台只会把数据库接到应用上**：
占位符表只有 DB 一族（`_zc_map`），自动注入只有 `SPRING_DATASOURCE_*` 与名为 `appredis` 的 Redis
两行（`auto_db_env`）。一个用了 RabbitMQ / Kafka / Elasticsearch / MongoDB 的第三方项目导入后，
应用按自己的默认值连 `localhost`，容器里 `localhost` 是它自己 → **起栈全绿、业务报错**。

更卡人的是**今天没有合法的手填入口**：

- 前端没有任何 infra / env 编辑面（`ImportWizard.vue` 只有服务表与外部库连接表单，全仓 `infra`
  在前端零命中）；
- `app.json` 在工作台、文件 API、AI 三处禁写（`app/api/files.py`、`app/agent/tools.py`、契约文案）。

所以现实中唯一的路径是**登服务器直接改 `apps/<slug>/app.json`**。这条路会把中间件口令以明文写进
工作区，而工作区是 AI 读得到、打包下载会带走的地方——这正是 ADR-0084 当年为数据库专门避开的形状
（`connection_problems` 甚至拒绝描述里出现任何带 `password`/`secret`/`url` 字样的键）。

值得做的理由：这是**机制缺失**而不是能力冲突。链路的形状（清单 → compose 渲染 → `deploy/.env` →
占位符展开）与两道安全网（未知占位符当场报错、未定义变量渲染期拦截）都已经存在，本规格做的是把
"只有数据库一族"泛化成"每个已声明组件一族"。

## 2. 方案概述

1. **外部组件（external component）**：与「外部实例」同形的一等登记对象——由使用者提供连接信息的
   已有中间件实例（RabbitMQ / Kafka / Elasticsearch / MongoDB），平台**不起**这些容器，只把地址
   与凭据供给应用。按 `(组件名, 环境)` 登记，连接描述进清单（白名单归一），口令进平台凭据库。
2. **占位符泛化**：`_zc_map` 对每个已声明组件产出 `${ZC_<NAME>_HOST|PORT|USER|PASSWORD|URL}`，
   dev/prod 各取自己那一侧的登记值。真值只在 `deploy/.env`。
3. **自动键名映射（平台写死）**：JVM 服务按 Spring Boot 标准键自动注入（见 US-07 的名单），
   清单里显式声明的同名键优先。非 JVM 服务不自动注入，人在清单 env 里用占位符自己写。
4. **声明入口**：应用页新增「外部组件」区（新建后可改），导入向导加同款可选区块做预填。
   契约里那句"请让用户在应用页的导入清单里改"随这条变成真路径。

### 接缝（测试靶心）

绝大多数新逻辑落在**两个纯函数接缝**里，compose 渲染与 `.env` 写入不该出现新分支：

| 接缝 | 现状 | 本规格怎么用 |
|---|---|---|
| `app/deploy/compose_imported._zc_map` | 占位符解析单点，只有 DB 族 | 泛化为每组件一族；**不新建第二处解析点** |
| `app/deploy/compose_imported.env_lines` | .env 落盘单点 | 自动注入的键必须同时进这里（既有注释即判据） |
| `app/deploy/externaldb.connection_problems` | 连接描述校验单点（含口令键拒绝、不回显值） | 组件版复用同一判据，别抄一份校验 |
| `app/deploy/manifest.validate` | 清单闸（服务名、依赖引用、入口唯一） | 组件字段过同一道闸，共用 `known` 名单防撞名 |
| `app/deploy/engine.manifest_problems` | 起栈/发布前的第二次校验（`engine.py` / `prod.py` 两处） | 组件字段自动经过；**禁止放进停止链路** |
| `app/deploy/provision.read_cred/register_cred/forget_cred` | key 写死 `dbcred.<slug>.<env>` | 加带默认值的 `kind` 形参；库的 key 不改名（零迁移） |
| `app/services/config_service`（`NOT LIKE 'dbcred.%'`）+ `app/api/auth.py` 的归属注释 | 凭据前缀的外显过滤 | 前缀名单收成单点常量，两处都读它 |
| `POST /api/apps/import` / `/import/probe-connections` | 真实端到端形状 | 预检与创建用例走这两个端点，不绕服务层手拼 |

## 3. 用户故事

### 数据模型与校验

- **US-01** 清单新增 `comps` 字段（与 `dbs` 同形）：`{组件名: {dev: {…}, prod: {…}}}`。连接描述按
  白名单键归一后才落盘，白名单为 `host / port / container_host / container_port / engine / user`
  加上各组件的隔离单位字段（见 US-12）。
- **US-02** `comps` 里出现任何口令形态的键（命中 `_SECRET_HINTS`）一律**拒绝**并指名"口令只进平台
  凭据库"，文案不回显值——沿用 `connection_problems` 的既有判据与理由（只拦字面 `password` 等于没拦）。
- **US-03** 组件名过与服务名同族的字符规则，且不得与既有服务 / 基础设施容器撞名。
- **US-04** 平台认识的组件名单是单点常量，一期为 `rabbitmq / kafka / elasticsearch / mongodb`；
  不认识的引擎/组件名在清单校验阶段就报错并列出可用值，不带进 `docker compose up`。

### 占位符与注入

- **US-05** 每个已声明组件产出 `${ZC_<NAME>_HOST|PORT|USER|PASSWORD|URL}` 一族占位符；`HOST` 取
  **容器视角**地址（与库同理，同一地址串在平台侧与容器侧会给出相反答案），URL 按组件方言拼
  （`amqp://` / `http://` / `mongodb://`；Kafka 无 URL 语义，`_URL` 对它是 bootstrap 列表）。
- **US-06** 清单里写了不认识的 `${ZC_*}` 继续报"不认识的平台占位符"，且可用列表要包含新族。
- **US-07** 平台写死的自动键名（JVM 服务，均按 Spring Boot 文档核对过）：
  - `rabbitmq` → `SPRING_RABBITMQ_HOST / PORT / USERNAME / PASSWORD`（`spring.rabbitmq.*` 的 relaxed binding）
  - `kafka` → `SPRING_KAFKA_BOOTSTRAPSERVERS`（`spring.kafka.bootstrap-servers`，**去连字符**是
    Boot 文档给的环境变量形态；`host:port` 逗号列表，单节点即一项）
  - `elasticsearch` → Boot 3：`SPRING_ELASTICSEARCH_URIS`（+ 声明了 user 才注
    `SPRING_ELASTICSEARCH_USERNAME / PASSWORD`）；Boot 2.x：`SPRING_ELASTICSEARCH_REST_URIS`
    （+ `..._REST_USERNAME / PASSWORD`）。**两套都注**——Spring 忽略不认识的属性，省掉版本探测
  - `mongodb` → `SPRING_DATA_MONGODB_URI`（2.x / 3.x 同名）
  清单里显式声明的同名键**优先**（声明优先是「用户说了算」的唯一口径）。
- **US-08** 自动注入的每个键都必须同时进 `env_lines`，否则 compose 把它静默展成空串。
  用例要断"渲染出的 compose 里每个 `${}` 引用都有出处"，不只断 .env 有这行。
- **US-09** 非 JVM 服务不吃自动键；平台也不猜 Node/Python 项目的键名。人可以在清单 env 里写
  `RABBITMQ_URL=${ZC_MQ_HOST}` 这类声明，占位符照常解析。
- **US-10** 某侧登记缺失（只有 dev 没有 prod）时：那一侧的占位符解析**当场报错并指名组件与环境**，
  不许回落成空串或另一侧的值。

### 登记、隔离判据与凭据

- **US-11** 凭据登记复用 `register_cred(..., kind=...)`：库仍是 `dbcred.<slug>.<env>`（**key 不改名，
  存量客户机零迁移**），组件是 `<kind>cred.<slug>.<env>`。
- **US-12** 凭据前缀名单收成单点常量，被三处消费：凭据读写、`config_service` 的外显过滤、治理台归属
  判定。新增一类凭据只改这一处。
- **US-13** 组件登记带一个「隔离单位」，dev/prod 指向**同一实例且同一隔离单位**时硬校验拦：
  `rabbitmq` → vhost；`mongodb` → database；`kafka` → 无隔离概念，故两侧 bootstrap 相同即拦；
  `elasticsearch` → 只做告警（index 前缀不是连接属性，拦不住也不该假称拦得住）。
  理由与库的同库判据同源：预览期消息被生产消费者取走、或测试文档写进线上索引，**都不报错且不可回放**。
- **US-14** 连通性预检复用 `probe_all` / `probe_host_side` / `probe_container_side`，两侧各一次；
  非 PG 引擎只有端口级判据时**界面文案不许承诺四类原因都能分判**（ADR-0084 同款限制）。
- **US-15** 删除应用只回收凭据登记，绝不对外部组件执行任何 DROP / DELETE / 关 channel / 删 topic——
  平台没有那个权限，也不该获得。
- **US-16** 登记了连接但口令缺失 → 该组件的 `PASSWORD` 占位符解析失败并指名，不渲染成空。

### 界面

- **US-17** 应用页有「外部组件」区：查看与编辑已声明组件、两侧地址、隔离单位、口令（只写不读），
  并触发两侧预检。**这是本规格存在的主要理由之一**——没有它，人只能登服务器改文件。
- **US-18** 导入向导的外部库区块旁增加「外部组件（可选）」区，可加可删可全跳；口令只进提交载荷，
  不进清单也不回填界面。
- **US-19** 预检结果分 dev / prod 两侧展示，沿用现有 `probe-connections` 的报告形状。
- **US-20** 任何界面与响应体都不外显口令；地址可以外显（它不是秘密，且是排障必需）。

### AI 契约

- **US-21** 导入应用的契约文本增加「已声明的外部组件与可用占位符」一节，措辞与库那节同级：连接串由
  平台注入，代码不得硬编码地址或口令。`app.json` 继续对 AI **只读**。
- **US-22** 契约里"要加服务、改变量请让用户在应用页的导入清单里改"这句，随 US-17 落地成为真路径；
  若 US-17 未同期交付，则**先把这句改掉**（指一个不存在的界面比不指更坏）。

### 回归面

- **US-23** 未声明 `comps` 的存量应用（含 `apps/hdm`、`apps/hdmpg` 两个真实导入应用，清单里
  `services` 两个、`infra` 一个、无 `comps` 键）读取侧按空处理，渲染产物逐字节不变。
- **US-24** 五个模板栈（`zc-app/1`）的 dev/prod compose 产物逐字节不变——这是既有红线，本票不得越界。

## 4. 已定决策

1. **连使用者已有的实例，平台不起中间件容器。** 起容器要连带四件没交付的事：镜像不进离线交付包
   （ADR-0072 决策 1 明写模板镜像不进包）、命名卷策略未定义、Kafka 的 `advertised.listeners`、
   每种组件自己的健康判据。
2. **键名由平台按 Spring 标准键写死，不从项目配置文件提取。** 后者会让"探测结果"进入渲染产物，
   同版重发的 compose 可能变，而 compose 产物是要逐字节比对的。
3. **口令不进清单**，走凭据库 + `deploy/.env`；清单里出现口令形态的键**拒绝**（跟仓内既有先例，
   不是告警——上一轮我说"只告警"，仓里已有更强的做法，跟随仓）。
4. **不做配置中心集成（Nacos / Apollo），连"只把应用连到那台已有配置中心"也不做。** 理由与边界见
   CONTEXT「外接配置中心」：远程配置默认盖过环境变量，注入会静默失效；配置内容里的地址与口令不在
   导入包里，平台读不到。
5. **多服务清单模型与 `depends_on` 保留**，但 cloud 形状（Spring Cloud 集群、注册中心接进客户流量）
   **停止后续投入**，不删码也不改对外文档措辞。
6. **存量库凭据 key 不改名**：新增 `kind` 形参而不是搬命名空间，客户机上已登记的行零迁移。
7. **AI 不参与代填**：本期的机制不需要模型，模型只带来不可复现的渲染输入。

## 5. 测试决策

### 红线测试（不可逆后果的钉子）

- **凭据外显**：治理台/配置读取面的断言要按**前缀名单**参数化跑一遍，含新增的 `*cred.` 前缀。
  变异检查：从名单里删一项 → 断言必须红（否则这条守卫是真空通过，正是既有那条
  `NOT LIKE 'dbcred.%'` 只挡一个前缀的形状）。
- **同实例同隔离单位必须拦**（US-13）：三种判据各一条正例 + 一条"不同 vhost 合法"的反例，
  防止把判据写成恒真。
- **缺登记不许回落**（US-10 / US-16）：断言报的是"哪个组件哪一侧"，只断异常类型抓不到回落成空串。
- **自动注入同时进 .env**（US-08）：断"compose 里每个变量引用都有出处"，而不是只数 .env 的行数。
- **清单里的口令键被拒**（US-02）：用非 `password` 的键名（如 `amqp_url` 带凭据）作样本，
  否则只测字面 `password` 等于没测。

### 「完成」长什么样

- 定向批次 + 后端全量（本仓 pytest 必须串行，见工作区既有约定）；前端全量 `vitest --maxWorkers=4`；
  改过前端必须 `vite build` 重建 dist，否则 `build_output` 用例假红。
- **真栈验收**：`.scratch` 脚本直调服务层，造一个"前端 + 后端 + 外部 RabbitMQ"的导入应用，
  两侧预检通过 → 预览 → 后端容器里对登记的 MQ 做一次**协议级握手**（Redis 那次的同类做法：
  一条断言同时证明容器名 DNS、跨容器 TCP、口令可用）。本机没有 RabbitMQ 靶子时，
  **必须记录"消息级实测未做"而不是当它已验**。

### 回归面

- golden 重生前**先清镜像源相关环境变量**（既有坑），否则逐字节比对全红、换机器又绿。
- `hdm` / `hdmpg` 两个存量应用：升级前后各渲一次，产物 diff 为空。

## 6. 明确不做

- **配置中心**（Nacos / Apollo）的任何集成：不接管配置内容，也不提供"连到已有那台"的登记面。
- **平台新起中间件容器**：不引入 RabbitMQ / Kafka / Nacos 镜像，不管它们的卷、健康与升级。
- **从项目配置文件自动提取键名**（含读 `application.yml` 找非标准键）与 **AI 代填**。
- **非 JVM 项目的自动键名映射**。
- **中间件 Web 控制台对外发布**（只有入口服务占宿主端口对，RabbitMQ 15672 一类不进网关路由）。
- **重新导入覆盖**、导入应用上商店与移动端（沿用 ADR-0082）。
- **Spring Cloud 集群接进客户现有流量**（"只订阅不注册"那条已随配置中心一起作废，不再单独实现）。

## 7. 补充说明

### 风险与待实测（按成本升序）

1. **Elasticsearch 的键名在 Boot 2.x / 3.x 不同（已查文档核实）**：2.2.7 参考文档是
   `spring.elasticsearch.rest.uris / username / password`，3.x 是 `spring.elasticsearch.uris /
   username / password`。US-07 选**两套环境变量都注**（Spring 忽略不认识的键，省掉版本探测）；
   这是**我的提议，可否决**——否决则改为按 `pom.xml` 的 Boot 主版本分档，或明确"只支持 Boot 3"。
2. **Kafka 环境变量形态待实测**：Boot 文档给的是去连字符的 `SPRING_KAFKA_BOOTSTRAPSERVERS`；
   带下划线的 `SPRING_KAFKA_BOOTSTRAP_SERVERS` 是否同样绑定**未经实测**。实现时在真 Boot 2 / 3
   上各验一次，别照直觉写。
3. **RocketMQ 不在一期名单**：`rocketmq-spring` 走 `@ConfigurationProperties(prefix="rocketmq")`，
   按 relaxed binding 应当可注，但未实测，先不进名单。
4. **ES / Mongo 的 URL 形态**（`https://` 与凭据内联）在有认证与 TLS 的客户实例上未实测。
5. **容器到客户内网地址的可达性**是环境事实，不是平台能力：预检报"端口不通"时用户需要知道
   这通常意味着部署机不在那个网段。文案要这么说，别写成平台连不上。

### 分期建议（供 to-tickets）

> **to-tickets 已按垂直切片重拆**：实际票在 `.scratch/external-middleware-connections/tickets/`
> （001~008，gitignored），编号与下表不同；下表是规格阶段的水平分期草案，保留作范围参考。

| 票 | 内容 | 阻塞 |
|---|---|---|
| 016 | `comps` 字段 + 校验 + 隔离单位硬判据（纯函数接缝） | — |
| 017 | 凭据命名空间单点化（`kind` 形参 + 前缀名单 + 外显过滤 + 红线测试） | — |
| 018 | `_zc_map` 泛化 + 缺登记 fail-closed | 016, 017 |
| 019 | 自动键名映射进 `auto_db_env` 同族位置 + `env_lines` 收口 | 018 |
| 020 | 两侧预检按组件分派（复用 `probe_all`），文案不超限 | 016, 017 |
| 021 | 应用页「外部组件」区 + api 端点 | 018 |
| 022 | 导入向导「外部组件（可选）」区 | 021 |
| 023 | 契约文案（组件清单 + 可用占位符；或先改掉那句假路径） | 021 |
| 024 | golden 回归 + 真栈 e2e 脚本与验收记录 | 016~020 |

### 需要触碰的既有文件（定位用，非拆票）

`app/deploy/manifest.py`、`app/deploy/compose_imported.py`、`app/deploy/externaldb.py`、
`app/deploy/provision.py`、`app/deploy/engine.py`、`app/deploy/contract.py`、
`app/services/config_service.py`、`app/api/apps.py`、`app/api/auth.py`、
`app/importer/create.py`、`app/services/app_service.py`、
`frontend/src/components/ImportWizard.vue`、`frontend/src/views/AppsView.vue`、
`frontend/src/api/index.js`、`frontend/src/components/`（新组件平铺，本仓无 `components/apps/`）、
`tests/test_compose_imported.py`、`tests/test_import_external_*.py`、
`tests/test_account_governance_platform_default.py`、`tests/golden/`。

### 待补文档

- **ADR-0090**：外部组件登记与凭据命名空间（含决策 3/6 与 §7 第 1 条的拍板结果）。
- 本规格**不改** spec §224 与 ADR-0078 的措辞（按"只停后续投入"的选择）。
