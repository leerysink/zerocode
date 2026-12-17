-- 日期：2026-12-17
-- 用途：IM 群内只读问答（规格 docs/specs/2026-12-17-im-group-qa.md US-04）。
--       群绑定行记住每群的独立问答会话；与任务专用会话 session_id 互不占用。
-- 幂等：ADD COLUMN IF NOT EXISTS，重放无副作用（ADR-0014 全量轨）。

ALTER TABLE im_group_binding
    ADD COLUMN IF NOT EXISTS qa_session_id BIGINT REFERENCES chat_session(id) ON DELETE SET NULL;
