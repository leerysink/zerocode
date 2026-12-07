-- 日期：2026-12-07
-- 用途：聊天附件分档落库 —— 类型不再按白名单拒绝，「图片附件 / 文件附件」需要库里
--       有一个不可重判的落点（ADR-0076 决策 2）。
-- 影响：message_attachment 新增 kind 列（image / file）。
-- 幂等：ADD COLUMN IF NOT EXISTS + NOT NULL DEFAULT 'image'。存量行全部是图片，
--       默认值即正确，无需回填 UPDATE；重放安全（ADR-0014 全量轨）。
--

ALTER TABLE message_attachment
  ADD COLUMN IF NOT EXISTS kind VARCHAR(8) NOT NULL DEFAULT 'image';
