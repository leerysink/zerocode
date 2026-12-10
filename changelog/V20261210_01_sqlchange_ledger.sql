-- 日期：2026-12-10
-- 用途：外部直连应用的迁移台账搬到平台库（ADR-0083 决策 4）。往客户库里塞一张平台自己的表，
--       等于静默改人家的 schema——客户的 DBA 只会看到一张没人认领的 sqlchange_history，
--       而它的存在与否还取决于我们哪天改了执行器。这条从「建议」变成「必须」。
-- 影响：新表 app_sqlchange_ledger，按 (app_id, env, filename) 记账。
--       **只服务外部直连应用**：平台自建的五栈与托管档导入应用仍读各自应用库里的
--       sqlchange_history（那条路径一行不改，读取侧按清单的 db_mode 分派）。
-- 幂等：CREATE TABLE / CREATE INDEX 均带 IF NOT EXISTS，重放无副作用（ADR-0014 全量轨）。
--       app_id 外键 ON DELETE CASCADE：删应用即清台账，与 deploy_record 同一条口径。
--

CREATE TABLE IF NOT EXISTS app_sqlchange_ledger (
    id          BIGSERIAL PRIMARY KEY,
    app_id      BIGINT NOT NULL REFERENCES app_project(id) ON DELETE CASCADE,
    env         VARCHAR(8) NOT NULL,
    filename    VARCHAR(200) NOT NULL,
    checksum    VARCHAR(32),
    success     BOOLEAN NOT NULL,
    error       TEXT,
    duration_ms INT,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 唯一约束不是防重复插入的保险丝，它就是「同一个应用的同一环境里，一个文件只有一条台账」
-- 这条语义本身；执行器的重跑判定与篡改检测都按它查。
CREATE UNIQUE INDEX IF NOT EXISTS ux_sqlchange_ledger_target
    ON app_sqlchange_ledger (app_id, env, filename);

-- 台账列表页按环境取最近 N 条（REST 的 sqlchange/records），没有这个索引就是全表扫。
CREATE INDEX IF NOT EXISTS ix_sqlchange_ledger_recent
    ON app_sqlchange_ledger (app_id, env, applied_at DESC);
