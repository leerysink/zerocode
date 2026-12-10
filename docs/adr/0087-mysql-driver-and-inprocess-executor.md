# 0087 MySQL 接入：驱动、执行位置与幂等的真实来源

- 状态：Accepted
- 日期：2026-12-10
- 关联：ADR-0077（每加一个引擎 = 一个驱动 + 一份 `information_schema` 方言；单事务与可重放
  fold 在 MySQL 上不成立）、[ADR-0083](0083-imported-apps-attach-to-third-party-db.md)（决策 7：
  幂等由数据轨「每文件一次 + 记账 + 篡改检测」承担）、
  [ADR-0085](0085-sqlchange-ledger-in-platform-db.md)（台账在平台库）、
  [ADR-0086](0086-external-structure-snapshot-and-drift-note.md)（结构快照与漂移告警）
- 落地票：`.scratch/generic-project-import/tickets/010-direct-connect.md` 的 011

## 背景

ADR-0077 早就承认「任意数据库」是线性成本：每加一个引擎要一个驱动加一份方言。票 011 就是
MySQL 那一笔。它难的不是连上去，而是两件事：

1. **MySQL 没有幂等语法**。8.0 没有 `ADD COLUMN IF NOT EXISTS`，也没有
   `CREATE INDEX IF NOT EXISTS`（那是 MariaDB 的）。所以「把 SQL 写成幂等的」这条路在
   MySQL 上根本不存在。
2. **MySQL 的 DDL 隐式提交**。PG 那条路有 `psql --single-transaction` 兜着——一个文件要么
   全成要么全滚。MySQL 没有：一个文件跑到一半失败，前半的结构变更**已经落库**，而台账记的是
   失败。如果执行器把整个文件原样再送一遍，重试就会撞 `Table 'x' already exists`，
   于是那个文件**永远卡住**，应用的发布也永远卡住。

## 决策

1. **幂等的真实来源是「重试可达」，不是「SQL 幂等」**。执行器逐句查
   `information_schema`（tables / columns / statistics）再决定执行还是跳过：
   已建好的表跳过、已加过的列跳过，没做完的接着做。
   这条不是把 `IF NOT EXISTS` 搬到平台侧——它解决的是**部分失败之后还能往前推进**。
2. **MySQL 迁移由平台进程执行，不起容器**。理由三条各自成立：
   迁移容器那个镜像（`postgres:16-alpine`）里没有 MySQL 客户端；要塞进去就得改 `run.sh`
   或换镜像，而 `zerocode-sqlrunner:2` 写死在 v1 的 compose 模板里，动它撞「五栈逐字节不变」
   的红线（同 ADR-0085 决策 2）；而 ADR-0077 已经说明容器化执行器给 MySQL 带来的是
   **更少**保证（没有文件级事务）。
   代价是连库地址用**宿主视角**那一栏，而不是 PG 那条路用的容器视角——见决策 5。
3. **一个引擎只装一个驱动**：`aiomysql`（纯 Python）。不选 `asyncmy`——它是 Cython 扩展，
   离线交付要按平台找预编译轮子，而内网无网环境装不上就是硬失败（ADR-0072 那条通道）。
   预检握手与迁移执行共用同一个驱动，不出现「一个引擎两套依赖、两种报错文本」。
   **但 `aiomysql` 单独不够**：MySQL 8 的默认认证是 `caching_sha2_password`，aiomysql 走这条
   认证时需要 `cryptography`，否则连一台标准 MySQL 8 都握不上手。这条是真栈第一次运行逼出来的
   （单测与端口级探测都看不见它），所以 `requirements.txt` 里是 **`aiomysql` + `cryptography` 两行**，
   离线交付必须能在镜像源里取到后者。

## 实现中真栈纠正的两处判据

这两条是单测写完、实现写完仍然错的，都由 `.scratch/import_mysql_e2e.py` 对真 MySQL 8 跑出来：

- **MySQL 那条路原来遍历目录里的所有文件，把语句级的存在性判断当成了文件级记账的替代**。
  后果是同一个已记账文件里的裸 `INSERT` 每次执行都再跑一遍（实测撞 1062 / 1136）。
  语句判断解决的是「部分失败之后能重试」，**「同一环境一个文件只执行一次」仍归平台台账管**——
  两条不是同一件事，MySQL 不能因为自己会判断就绕开台账。修法是把编排层算好的 `pending`
  传进去，与 PG 走同一份计划（回归测试见 `test_mysql_path_honours_the_file_level_ledger`）。
- **`HANDSHAKE_ENGINES` 不能同时决定「平台进程能否握手」和「容器里该跑 psql 还是 nc」**。
  加上 mysql 之后，容器侧探测会对着一台 MySQL 执行 `psql`，报出来的是「容器到不到达库」，
  真相是「那个镜像里没有 MySQL 客户端」——正好制造出双探本要防止的误诊。
  因此拆成 `CONTAINER_HANDSHAKE_ENGINES = ("postgres",)`，摘要也改成按**实际探到的层级**说话
  （宿主侧握手通过、容器侧只到端口级，是 MySQL 当前真实的观测边界，不写成「两侧都连通」）。
4. **台账、跳过判定、篡改检测与 PG 完全共用一份**：MySQL 路返回同样的 `OK <rel>` /
   `FAIL <rel>` 标记，写同一张 `app_sqlchange_ledger`。出现第二份记账语义是迟早的事，
   不是不可能的事——所以从接口上就不给它留位置。
5. **容器侧预检对 MySQL 只能到端口级**，这条限制明说而不是掩盖：runner 镜像没有 MySQL 客户端，
   起一个 MySQL 镜像专为探测会把离线交付包的清单再撑大一项。因此 MySQL 的「口令 / 来源」
   两类判据来自**宿主侧握手**与**真实执行时的报错**，而容器侧只回答「这个地址在容器网里通不通」。
6. **结构快照按引擎取**：MySQL 用 `information_schema` 行渲染成 `CREATE TABLE 表 (列 类型 ...)`
   文本，喂给同一个 `schemadiff.parse_schema`。渲染时刻意丢掉引擎、字符集、注释与 AUTO_INCREMENT
   那些字段——它们在 dev/prod 之间天然易变，留着就会制造假漂移。两端同源那条不变式来自票 006b。
7. **`DROP` 一类语句永不加存在性判断**。删不掉是真问题，判断会把它变成静默跳过——
   那是把闸门换成橡皮图章。同理 DML 不判断：它的幂等是文件作者的责任，台账保证「每文件一次」
   已经足够。

## 判断层的准确边界（不是「MySQL 迁移从此幂等」）

判断层覆盖得到多少，必须写清楚多少——否则 ADR 会变成一张让人误以为安全的承诺书。
审查轮逐条实测后，边界如下：

| 语句形态 | 是否判断 | 部分失败后重试 |
|---|---|---|
| `CREATE TABLE t (...)`（无 IF NOT EXISTS） | 判 `information_schema.tables` | 可推进 |
| `ALTER TABLE t ADD COLUMN c ...`（单子句） | 判 `information_schema.columns` | 可推进 |
| `CREATE INDEX i ON t (...)`（单子句） | 判 `information_schema.statistics` | 可推进 |
| `ALTER TABLE ... ADD a, ADD b`（多子句） | **不判**（`{"kind":"multi"}`），照原样执行 | 撞 1060 大声失败 |
| `ADD INDEX` / `ADD CONSTRAINT` / `CHANGE COLUMN` / `RENAME TABLE` / `DROP ...` | 不判 | 撞 1050/1091 大声失败 |
| DML（`INSERT`/`UPDATE`） | 不判 | 由作者写幂等（`INSERT IGNORE` / `ON DUPLICATE KEY`）|

> **实测复核（2026-12-10，写用户文档那一轮）**：上表逐形态在真 MySQL 8 上重跑过（构造「前半已落库、
> 后半失败」后**未改动**重试），结论与表一致，错误码落定为 `1060`（多子句 ALTER）/ `1054`
> （`CHANGE COLUMN`）/ `1061`（`ADD INDEX` 子句）/ `1050`（`RENAME TABLE`——两种夹具都得到同一码：
> MySQL 先报目标表占用，而不是源表缺失的 1146）/ `1091`（`DROP COLUMN`）。据此更正本文两处措辞：
> (1) 决策 1 的「逐句查」实际是**进入执行循环之前按对象去重一次查齐**（`mysqlrun.fetch_exists`），
> 所以同一个文件里把同一对象建两遍，第二遍不会被跳过——判断层服务的是「跨重试推进」，不是文件内去重；
> (2) `{"kind":"multi"}` 的条件是**可识别子句数 ≠ 1**（`mysqlrun.py:271`），因此
> `ALTER TABLE ... CONVERT TO CHARACTER SET` 这类零子句的单操作也落进 multi 那一格。

三条刻意的取舍：

- **多子句 ALTER 绝不判断**。只按第一个子句决定整句跑不跑，会出现「`a` 已存在 → 整句跳过 →
  `b` 永远加不上」，而台账记 success——那是**静默丢结构**，比一次红着的 1060 坏得多。
  正确写法是一句一个变更（数据轨契约本来就这么要求）。
- **不认识的形态宁可拒绝也不许静默跳过**。判断层的收益只到「常见 DDL 可重试」为止；
  剩下的靠文件级台账 + 大声失败兜住。把它宣传成「MySQL 迁移幂等了」是不实的。
- **`mysqldump` 的可执行注释 `/*!50041 ... */` 直接拒绝执行**（抛 `UnsupportedScript`）。
  MySQL 会执行里面的内容，而任何把它当注释丢掉的处理都会让触发器/存储过程静默失踪、
  台账照样记 success。与其猜，不如让人把它展开成普通 SQL 再导入。
  优化器 hint `/*+ ... */` 按代码保留，不丢。

## 备选方案

- **让作者自己写幂等 SQL**（PG 那条路的常规做法）：零实现成本。否——MySQL 没有那些语法，
  这条路不存在。
- **给 MySQL 新建一个 runner 镜像**：与 PG 对称、仍在容器里执行。否——离线交付多一个镜像，
  且容器给 MySQL 带不来任何额外保证（决策 2）。
- **整文件重放**：实现最简单。否——就是背景里那条「永久卡死」的路径。
- **用 `pymysql` 同步驱动 + `asyncio.to_thread`**：生态更熟。否——与现有异步栈（SQLAlchemy
  async + asyncpg）多一层胶水，且平台里会出现两种连接形态。
- **不做非 PG，遇到 MySQL 就拒收**：零成本。否——MySQL 项目在客户侧太常见，与「通用程序接入」
  的初衷相左（ADR-0077 已把这列为退化档，只在驱动装不上时才用）。

## 审查轮（只读代理审 `5d27dc2`）修掉的静默丢失

三条都属于同一类：**判断层自己成了静默丢结构的源头**。单测全绿，因为它们错在接缝之间。

1. **多子句 ALTER 只按第一个子句判断** → `ADD COLUMN a, ADD COLUMN b` 在 a 已存在时整句跳过，
   `b` 永远加不上且台账记 success。改为多子句一律不判（见「判断层的准确边界」）。
2. **未闭合块注释与 mysqldump 可执行注释被当注释丢掉** → `/* oops\nSELECT 1;` 与
   `/*!50003 TRIGGER ...*/;` 都产出「零条语句」，ok=True、什么都没做。
   改为：未闭合整段交出去让后端报错（与前端 `sqlSplit.js` 同规则——此前两份实现在这条上
   行为相反，而所谓「靠同名测试对齐」并不成立，JS 侧的用例名全是中文，没有一条同名）；
   可执行注释抛 `UnsupportedScript` 明确拒绝。
3. **`run_file` 抛出的异常逃出循环** → `record_ledger` 永不执行，本批已 applied 的文件没有台账，
   下次全量重放、裸 INSERT 翻倍。改为异常也走记账（含此前已完成的行）。

另外三条一致性与安全边界：`connection_problems` 的 engine 没归一大小写，导致
`"MySQL"` 在校验/执行/取结构三处得到三种答案；`guard_query` 用 `LOWER(table_name)` 比表名，在
`lower_case_table_names=0` 的实例上会把 `log` 当成 `Log` 已存在而跳过建表，改为表名精确匹配、
列名与索引名仍大小写不敏感；删掉一条永远走不到的 `UNIQUE` 死分支与一个未被引用的 `guard_key`。

交付面补了护栏测试 `test_requirements_declare_mysql_driver_and_auth`：这两行依赖缺失只在
**内网无网的新装环境**暴露（开发机早就装过），所以把它钉成测试而不是留在注释里。

## 后果

- `requirements.txt` 多一个 `aiomysql`。平台镜像构建期会装它（构建机走已配置的 PyPI 镜像），
  **离线交付环境必须能在镜像源里找到这个包**，否则平台起不来——这是「加一个引擎」的真实代价，
  要写进交付文档而不是只写在代码注释里。
- 迁移执行的连接由平台进程持有：MySQL 那条路不再有「容器网络隔离」这层附带属性，
  执行失败时的地址排查口径与 PG 不同（宿主能不能通，就是执行能不能通）。
- 分段语义与前端 `frontend/src/utils/sqlSplit.js` 是**两份实现**（跨语言无法复用）。
  两边同名测试用例是唯一防线：改了切分规则必须同步改另一份，否则控制台里能跑的文件
  会在迁移里被切坏。
- 部分失败之后台账记 `success=false`，重试时会**跳过已存在、补做未完成**——
  这依赖文件本身的语句边界清晰。带 `DELIMITER` 的存储过程按块整体执行，不做存在性判断
  （信息模式里判断过程/触发器的成本与收益不成比例，且重复创建会明确报错）。
