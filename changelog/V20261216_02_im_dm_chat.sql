-- 日期：2026-12-16
-- 用途：IM 渠道票 004（规格 US-09/US-16）：绑定行记住该 IM 用户的私聊 chat_id，
--       汇报与短回执走同一 send_text(chat_id) 接缝，不必为各渠道另做 send_dm。
-- 幂等：ADD COLUMN IF NOT EXISTS。

ALTER TABLE im_user_binding ADD COLUMN IF NOT EXISTS dm_chat_id VARCHAR(200) NOT NULL DEFAULT '';
