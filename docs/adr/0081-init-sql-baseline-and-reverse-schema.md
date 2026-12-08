# 0081 导入的初始化 SQL 做基线，结构真相由库反向生成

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
