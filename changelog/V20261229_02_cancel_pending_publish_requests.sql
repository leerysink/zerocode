-- 日期：2026-12-29
-- 用途：应用共享扩权（ADR-0102）：发布审批链退役，存量待审发布申请作废留档
-- 影响：app_publish_request（不删表、不删历史行；只把 pending 置 cancelled）

UPDATE app_publish_request SET status='cancelled' WHERE status='pending';
