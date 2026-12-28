-- changelog/V20261228_01_chat_session_workspace_idx.sql
-- 日期：2026-12-28  用途：侧栏按工作区拉会话/计数缺索引，会话累积后每次刷新全表扫描  影响：chat_session
-- 只加索引，无数据变更；CREATE INDEX IF NOT EXISTS 可安全重放。

CREATE INDEX IF NOT EXISTS ix_chat_session_ws_updated
    ON chat_session (workspace_id, updated_at DESC);
