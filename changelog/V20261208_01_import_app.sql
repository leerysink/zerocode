-- changelog/V20261208_01_import_app.sql
-- 日期：2026-12-08  用途：通用程序接入 M1 —— 导入应用身份（db_mode 列）  影响：app_project
-- 幂等：IF NOT EXISTS 守卫，可在存量库安全重放。
-- db_mode：NULL = 存量应用或平台托管档（PG），'external' = 库在用户提供的外部实例上（ADR-0077/0080）。
-- 为什么可空：存量行不回填，NULL 就是「平台托管 PG」的既有语义，不制造第三种状态。
-- 删除路径按它分派（'external' 永不在用户实例上 DROP），所以这张列是安全边界的一部分。

ALTER TABLE app_project ADD COLUMN IF NOT EXISTS db_mode VARCHAR(20);
