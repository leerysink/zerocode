-- changelog/V20261224_01_app_test_result.sql
-- 日期：2026-12-24  用途：测试账本（规格 2026-12-24 §2.5，ADR-0098）——每次测试档运行留一行  影响：app_test_result
-- 只建表：测试档由 run_check 旁路写入，读取面是应用列表/详情的 test_status 与历史端点。

CREATE TABLE IF NOT EXISTS app_test_result (
    id               BIGSERIAL PRIMARY KEY,
    app_id           BIGINT NOT NULL REFERENCES app_project(id) ON DELETE CASCADE,
    preset           VARCHAR(30) NOT NULL,
    passed           BOOLEAN NOT NULL,
    exit_code        INT,
    duration_seconds DOUBLE PRECISION,
    tested_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    fingerprint      VARCHAR(64) NOT NULL DEFAULT '',
    output_tail      TEXT
);

CREATE INDEX IF NOT EXISTS ix_app_test_result_app_preset
    ON app_test_result (app_id, preset, tested_at DESC);
