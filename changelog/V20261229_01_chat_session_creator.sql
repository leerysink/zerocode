-- 日期：2026-12-29
-- 用途：应用共享扩权（ADR-0102）：会话归属创建者，支撑被共享者独立会话
-- 影响：chat_session
-- 历史会话与 IM 会话保持 created_by NULL（视为所有者会话），不回填。

ALTER TABLE chat_session ADD COLUMN IF NOT EXISTS created_by BIGINT REFERENCES actor(id);
CREATE INDEX IF NOT EXISTS ix_chat_session_workspace_created ON chat_session (workspace_id, created_by);
