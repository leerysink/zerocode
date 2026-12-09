# 0081 导入的初始化 SQL 做基线，结构真相由库反向生成

> 决策 1（init SQL 执行一次做基线）已被 [ADR-0083](0083-imported-apps-attach-to-third-party-db.md)
> 撤掉：导入应用直连使用者已有的库，平台不执行导入包里的任何 SQL。实现侧的
> `app/deploy/baseline.py`、`after_provision` 钩子与 `sql_file` 链路随之删除（票 010-A）。
> 决策 2 与 3 早已被文末「实现更正」推翻。本文保留作决策过程记录，读时以两处更正为准。

- 状态：Accepted
- 日期：2026-12-08
- 关联：ADR-0077（PG 档全套双轨）、ADR-0040（数据轨三段）、CONTEXT「基线」「平台托管档 / 轻量档」

## 背景

PG 档导入应用要立刻进入双轨：结构轨 `schema/schema.sql`（每次全量幂等 fold、AI 写查询的权威依据）、
数据轨 `sqlchange/`（append-only、记账、篡改检测）。但导入项目给的是一份**初始化 SQL**，它通常既不是
幂等可重放 DDL（可能含 `DROP TABLE`、`CREATE TABLE` 无 `IF NOT EXISTS`），也混着数据。

四条约定的路：要求 init SQL 本身幂等（真实项目很少长这样，拒收等于把 PG 项目挡在门外）、留空
`schema.sql` 让 AI 首次改结构时自建（在那之前 AI 会猜表/列）、自动拆 DDL 与数据（拆错就是静默结构
漂移）、从库反向生成。

## 决策

1. **init SQL 执行一次做基线**，并把该文件原样记入数据轨（append-only、记账、不可修改）。
   它是基线不是结构轨——不参与 fold，不要求幂等。
2. **结构真相由库反向生成**：建完库后 `pg_dump --schema-only` → 转成平台约定的幂等可重放 DDL 子集
   → 写入 `schema/schema.sql`。
3. **生成后立即验证**：在临时库（`<slug>_verify`）从零 fold + 结构等价校验。不通过就**留空并告警**，
   退化为「AI 首次改结构时自建」——转换器不允许在没验证的情况下产出 `schema.sql`。
4. **init SQL 缺失时建空库**，`schema.sql` 由 dump 生成（可能为空），后续建表走双轨。
5. **非 PG 轻量档不做反向生成**（没有 `schema.sql`，也没有 fold），AI 靠只读 `db_query` 获知结构。

## 备选方案

- **要求 init SQL 幂等可重放，否则拒收**：零转换风险，但真实项目的 init SQL 很少长这样，等于把 PG
  导入项目挡在门外。否。
- **`schema.sql` 留空，AI 首次改结构时自建**：零转换风险，但契约已经写明「写后端查询前先读
  `schema/schema.sql` 取权威结构，勿猜表/列/索引」——留空就是让 AI 在一段时间里猜。否。
- **自动拆 DDL / 数据**（DDL 进 `schema.sql`、数据进 `sqlchange/`）：一步到位，但拆分要判断哪些语句
  是结构哪些是数据，拆错就是静默漂移，而漂移要等到发布闸门才暴露。否。
- **不做验证，生成即用**：省一次临时库往返，但转换器的 bug 会直接变成线上结构漂移。否——验证是这条
  方案的安全网，不是可选项。

## 后果

- **新增一个组件**：`pg_dump` 输出 → 幂等可重放 DDL 的生成器。它要处理的形态包括无 `IF NOT EXISTS`
  的 `CREATE TABLE`、独立的 `ALTER TABLE ... ADD CONSTRAINT`、无 `IF NOT EXISTS` 的 `CREATE INDEX`、
  `SET` / `OWNER TO` / `GRANT` / `COMMENT ON` / psql 元命令的剥离。`schemacheck.normalize_dump`
  已有「剥 PG 专属行、按 `;` 切块排序」的经验可借，但它是**为比对规范化**，不是**为重放生成**，两者不能
  复用同一份实现。
- **验证失败是可见降级而不是失败**：导入仍然成功，`schema.sql` 留空，告警里给出原因。AI 契约在
  `schema.sql` 缺失时必须换一套表述（不许照抄「读 schema.sql 取权威结构」）。
- **基线文件永不可改**：它是 append-only 数据轨的一员。AI 若要「修基线」，只能追加新的 D 文件。
- **首次导入后立刻有一版可比的基线**：发布归档的 `releases/<version>/schema.sql` 从第一版起就有内容，
  破坏性闸门因此从第二次发布起就生效。

## 实现更正（票 006b，2026-12-09）

**本 ADR 的决策 2 与决策 3 已被实现推翻**：导入应用**不生成 `schema/schema.sql`**。
决策 1（init SQL 做基线、记入数据轨、append-only）照原样落地。

推翻的原因是本 ADR 自己的两个决策放在一起会自相矛盾，实现时才发现：

1. `sqlrunner/run.sh` 的顺序固定为**先全量 fold `schema/schema.sql`，再跑数据轨文件**。
2. 基线是外部项目的原样 SQL，里面的 `CREATE TABLE foo (...)` 不带 `IF NOT EXISTS`。
3. 于是发布前的 scratch 校验里：`schema.sql` 先建出 `foo` → 基线再建一次 → 报错。
   `verify_dev_matches_files` 判 `ok=False` → **阻断发布**，而红的原因是我们自己生成的
   那份文件，不是用户写错的任何一行。

本 ADR 原本指望「生成后立即在临时库重放校验，不通过则留空告警」来兜底，但那条兜底在这里
**每次都触发**——等于所有导入应用的 `schema.sql` 永远留空，那份生成器只是白写。

改成的做法（提交 `0d68186`）：结构真相不落脚本文件。本版结构取 **dev 活库的 `pg_dump`**，
上一版取发布时归档的同种 dump，两端同源再比。效果是：

- 破坏性闸门照常工作（删表、删列、改类型仍被拦）；
- 结构等价校验不受影响（`schema.sql` 不存在 → fold 跳过 → scratch = 基线 = dev）；
- 多一条刻意保住的性质：**dev 结构为空时跳过而不是误拦**——dev 还没起过预览时 dump 是空的，
  直接比就成了「所有表都被删了」，会拦住一次什么都没改的发布。

AI 侧「怎么知道表结构」由票 008 的导入版契约解决：指向 `db_schema` / `db_query` 读活库，
比读一份可能过期的文件更准。

> 若将来确实需要 `schema/schema.sql`（例如要让导入应用也能被商店重放），前提是把基线里的
> DDL 与数据**拆开**：DDL 归结构轨（幂等化），数据归 `sqlchange/`。那是另一张票的工作量，
> 且要先解决「改写用户 SQL」的可靠性判据。
