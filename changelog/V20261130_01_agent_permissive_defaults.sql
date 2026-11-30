-- 日期：2026-11-30
-- 用途：平台默认配置对齐演示站线上值 —— 旧默认偏保守，放宽为「0=不限」。
-- 影响：app_config 六个键（agent.max_tool_rounds / agent.preview_max_restarts /
--       agent.preview_confirm_running / agent.browser_max_per_run /
--       agent.browser_max_steps_per_run / agent.web_max_fetches_per_run）
-- 幂等：新增键 ON CONFLICT DO NOTHING；改值的 UPDATE 带值守卫（仅当仍是旧默认 30 时才放宽），
--       在存量库上可安全重放（ADR-0014 全量轨）。
--
-- 取值口径：与演示站 2026-11-30 的 app_config 平台行（owner NULL）逐键一致。六个 0/false
-- 都有明确定义，不是「留空」：max_tool_rounds=0 不限轮数、browser_max_per_run 与
-- browser_max_steps_per_run=0 不限只读检查/交互步数、web_max_fetches_per_run=0 不限抓取次数、
-- preview_max_restarts=0 不限重启次数、preview_confirm_running=false 表示运行中的预览也直接重启。
-- 缺行时回落代码默认值的键（preview_max_restarts 的 3、browser_max_per_run 的 6、
-- browser_max_steps_per_run 的 12、web_max_fetches_per_run 的 20、preview_confirm_running 的 true）
-- 也在这里显式播种：新装库的设置页与演示站逐键一致，而不是「看起来缺一项」。
-- 仲裁目标不写（ON CONFLICT DO NOTHING 无目标）：app_config 的唯一约束已由 V20260925_02
-- 换成 (owner_user_id, key)，带列目标的形态在全量重放轨上找不到约束。

INSERT INTO app_config (key, value) VALUES
    ('agent.preview_max_restarts', '0'),
    ('agent.preview_confirm_running', 'false'),
    ('agent.browser_max_per_run', '0'),
    ('agent.browser_max_steps_per_run', '0'),
    ('agent.web_max_fetches_per_run', '0')
ON CONFLICT DO NOTHING;

-- 仅当仍是 V20260917_01 播种的旧默认 30 时才放宽为不限；被人工调过的库保持原值。
UPDATE app_config SET value = '0' WHERE key = 'agent.max_tool_rounds' AND value::text = '30';
