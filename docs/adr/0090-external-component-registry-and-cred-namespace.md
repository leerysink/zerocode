# 0090 外部组件登记与凭据命名空间：口令不进清单，隔离判据按引擎分档

- 状态：Accepted
- 日期：2026-12-16
- 关联：ADR-0078（服务清单）、ADR-0079（不改导入包、`deploy/` 平台唯一写入）、
  ADR-0083 / ADR-0084（外部实例与双命名空间登记）、ADR-0082（能力边界）、
  CONTEXT「外部组件」「平台占位符」「外接配置中心」、
  `docs/specs/2026-12-16-external-middleware-connections.md`
- 落地票：`.scratch/external-middleware-connections/tickets/002-外部组件模型-校验与创建端点.md`

## 背景

导入应用清单已经能声明 N 个服务与 M 个基础设施容器，但平台只会把**数据库**接到应用上：
占位符表只有 DB 一族，自动注入只有 `SPRING_DATASOURCE_*` 与名为 `appredis` 的 Redis。
一个用了 RabbitMQ / Kafka / Elasticsearch / MongoDB 的第三方项目导入后，应用按默认值连
`localhost`，容器里 `localhost` 是它自己——**起栈全绿、业务报错**。

而且今天没有合法的声明入口：前端没有任何 infra / env 编辑面，`app.json` 在工作台、文件 API、
AI 三处禁写；唯一路径是登服务器手改文件，而手改会把口令以明文写进工作区
（AI 读得到、打包下载会带走）——正是 ADR-0084 为数据库专门避开的形状。

范围口径（2026-12-16 对齐）：**连使用者已有的实例**，平台不起中间件容器；键名按 Spring
标准键写死，不从项目配置文件提取；Nacos / Apollo 配置中心不做（见 CONTEXT「外接配置中心」）。

## 决策

1. **清单新增 `comps` 字段**：`{组件名: {dev: {…}, prod: {…}}}`，与 `dbs` 同形。
   连接描述白名单 = `host / port / user / engine / container_host / container_port`
   加上该引擎自己的隔离单位字段（比库少 `database`——只有 mongodb 用它，经隔离单位字段引入）。
   一期认识的引擎（单点常量）：`rabbitmq / kafka / elasticsearch / mongodb`；
   组件名与既有节点（服务 / 基础设施容器）同族规则且不得撞名。
2. **口令形态的键拒绝，不是告警**：沿用 `externaldb.connection_problems` 的判据
   （`_SECRET_HINTS`，文案**不回显值**），抽成 `externaldb.conn_key_problems` 供库与组件共用。
   先按**原样**判一遍，再做白名单归一落盘（与 `dbs` 同一节奏：绕过校验直接构造清单的路径也兜得住）。
3. **凭据命名空间 `{kind}cred.<slug>.<env>`**（`app/deploy/creds.py` 单点）：
   `kind = "db"` 保持历史键 `dbcred.<slug>.<env>`（客户机存量行零迁移）；
   外部组件的 **`kind = 组件名`**（便于按组件回收，删除 / 回滚都是 `forget_cred(kind=…)`）。
   `read_cred / register_cred / forget_cred` 加带默认值的 `kind` 形参，存量调用点零改动。
4. **外显过滤必须认单点判据**：`config_service.get_all` 原来写死 `NOT LIKE 'dbcred.%'`，
   新前缀（`mqcred.*` 等）会绕过去；改成 `creds.is_cred_key(key)` 过滤。
   治理台 / 配置读取面的红线测试以**字面 key** 断言（不拿 `is_cred_key` 当期望值——
   同一判据既当实现又当断言会在变异时一起变，测试真空通过，实测抓过）。
5. **dev / prod 隔离判据按引擎分档**（理由与库的 `dev ≠ prod` 同源：同库时预览期写入直达生产
   且无报错；消息被生产消费者取走同样不可回放）：
   - `rabbitmq` → 比 `vhost`（缺省 `/`）；
   - `mongodb` → 比 `database`；
   - `kafka` → **没有可隔离的命名单位**，同实例（归一化 host + 缺省端口）即拒；
   - `elasticsearch` → **只告警不拦**（索引前缀不是连接属性，判不了就不假称拦得住），
     告警文本由 `components.component_warnings` 给出。
   实例比较归一同库：host 小写去尾点、端口缺省按引擎补默认。
6. **串联点**：`manifest.validate` 判组件名 / 撞名并调用 `components.component_problems`；
   `create_from_probe` 在副作用之前判原样 `comps`；`create_app_project` 登记凭据并把
   `(组件名, 环境)` 记进回滚清单；失败回滚与删除应用都只 `forget_cred(kind=…)`——
   平台不碰外部组件的任何资源（没有权限，也不该获得）。

## 备选方案

- **把外部组件塞进 `dbs` / 复用外部库登记**：语义不同（组件无 database 三元组、无迁移台账、
  无结构快照），硬并会让「库」的判据在组件上报假问题。否。
- **口令随清单 env 走 `deploy/.env`**：`app.json` 住在工作区，AI 读得到目录且打包下载会带走——
  ADR-0084 已经为此把库口令挪出清单，同一条红线不因组件而松。否。
- **ES 也硬拦同实例**：判据（索引前缀）不是连接属性，硬拦会制造「不同前缀却被拒」的假阳性，
  会逼用户把前缀写进连接描述里造假。告警即可。否。
- **kind 用固定字面（"comp"）而非组件名**：回收与按组件读都得多一层字典；组件名本身已有
  正则约束（`creds.cred_key` 校验 kind 是单一小写标识符段）。否。

## 后果

- `app.json` 的 `comps` 会原样落盘（无口令）；`Manifest.comps` 读取侧缺省 `{}`，
  未声明 `comps` 的存量应用（含 `hdm` / `hdmpg`）行为不变。
- 新增一类凭据时只需复用 `creds.cred_key` / `is_cred_key`；任何新的读取面若不经过
  `is_cred_key`，口令会外显——红线测试按前缀逐项验证。
- 凭据目录的键数量随组件数线性增加（每组件每环境一行 `app_config`）。
- 占位符泛化（`${ZC_<NAME>_…}`）与 Spring 标准键自动注入是票 003 的范围，本 ADR 不预设键名表。
