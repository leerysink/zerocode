-- 日期：2026-12-16
-- 用途：IM 渠道（规格 docs/specs/2026-12-16-im-channel.md §2 / US-01）。
--       渠道配置、身份绑定、群绑定、绑定码四张表一次落齐：迁移是线性历史，应用过的文件不再改。
-- 凭据：imcred.<channel>.prod 走既有凭据命名空间（app/deploy/creds.py，kind=im），不在本表。
-- 幂等：CREATE TABLE / CREATE INDEX 均带 IF NOT EXISTS，重放无副作用（ADR-0014 全量轨）。

CREATE TABLE IF NOT EXISTS im_channel (
    channel    VARCHAR(16) PRIMARY KEY,              -- feishu | dingtalk | wecom
    enabled    BOOLEAN NOT NULL DEFAULT false,
    client_id  TEXT NOT NULL DEFAULT '',             -- 飞书 app_id / 钉钉 client_id / 企微 bot_id
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS im_user_binding (
    id              BIGSERIAL PRIMARY KEY,
    channel         VARCHAR(16) NOT NULL,
    im_user_id      VARCHAR(200) NOT NULL,
    actor_id        BIGINT NOT NULL REFERENCES actor(id) ON DELETE CASCADE,
    last_session_id BIGINT REFERENCES chat_session(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel, im_user_id),
    UNIQUE (actor_id, channel)
);

CREATE TABLE IF NOT EXISTS im_group_binding (
    id         BIGSERIAL PRIMARY KEY,
    channel    VARCHAR(16) NOT NULL,
    chat_id    VARCHAR(200) NOT NULL,
    app_id     BIGINT NOT NULL REFERENCES app_project(id) ON DELETE CASCADE,
    session_id BIGINT REFERENCES chat_session(id) ON DELETE SET NULL,
    created_by BIGINT REFERENCES actor(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel, chat_id)
);
CREATE INDEX IF NOT EXISTS ix_im_group_binding_app ON im_group_binding (app_id);

CREATE TABLE IF NOT EXISTS im_bind_code (
    code       VARCHAR(32) PRIMARY KEY,
    actor_id   BIGINT NOT NULL REFERENCES actor(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_im_bind_code_actor ON im_bind_code (actor_id);
