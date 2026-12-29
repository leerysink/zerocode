import pytest
from sqlalchemy import text

@pytest.mark.asyncio
async def test_migrations_create_tables_and_seed(test_engine):
    async with test_engine.begin() as conn:
        for t in ["workspace", "chat_session", "message", "file_change", "app_config", "schema_migration"]:
            r = await conn.execute(text("SELECT to_regclass(:t)"), {"t": t})
            assert r.scalar() is not None, t
        cnt = (await conn.execute(text("SELECT count(*) FROM app_config"))).scalar()
        assert cnt >= 7

@pytest.mark.asyncio
async def test_migrations_idempotent(test_engine):
    from app.db import run_migrations
    applied2 = await run_migrations(test_engine)
    assert applied2 == []

# ---------- V20260917_02：交互增强表结构 ----------

async def test_interaction_migration_schema(test_engine):
    from sqlalchemy import text
    async with test_engine.connect() as conn:
        tables = (await conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public'"))).scalars().all()
        cols = (await conn.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_name IN ('chat_session', 'message')"))).all()
    assert "model_config" in tables and "compaction" in tables
    s_cols = {c[1] for c in cols if c[0] == "chat_session"}
    assert {"model_config_id", "todo_state"} <= s_cols
    m_cols = {c[1] for c in cols if c[0] == "message"}
    assert {"context_content", "reasoning"} <= m_cols

# ---------- V20261008_01：工作区记忆表结构（ticket 002） ----------

async def test_workspace_memory_migration_schema(test_engine):
    """建表 + 关键列可空性 + 查询索引 + pgvector 扩展就位（本票只建 embedding 列不写值）。"""
    async with test_engine.connect() as conn:
        t = (await conn.execute(text("SELECT to_regclass('workspace_memory')"))).scalar()
        cols = (await conn.execute(text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name='workspace_memory'"))).all()
        idx = (await conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename='workspace_memory'"))).scalars().all()
        ext = (await conn.execute(text(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"))).scalars().all()
    assert t is not None
    by_name = {c[0]: c for c in cols}
    assert {"id", "workspace_id", "type", "title", "content", "embedding",
            "enabled", "created_at", "updated_at"} <= set(by_name)
    assert by_name["content"][2] == "NO" and by_name["workspace_id"][2] == "NO"
    assert by_name["title"][2] == "YES" and by_name["embedding"][2] == "YES"
    assert len(ext) == 1  # vector 扩展存在，embedding 列的 vector 类型才建得起来
    assert "ix_ws_memory_ws_enabled" in idx


async def test_workspace_memory_migration_replayable(test_engine):
    """幂等守卫：表/索引已存在时手工重放迁移语句不报错（存量库升级路径）。"""
    from app.db import split_statements
    from pathlib import Path
    stmts = split_statements(
        Path("changelog/V20261008_01_workspace_memory.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 3  # 扩展 + 建表 + 建索引，切分不含 $$ 块或分号字面量
    async with test_engine.begin() as conn:
        for st in stmts:
            await conn.execute(text(st))
        n = (await conn.execute(text("SELECT count(*) FROM workspace_memory"))).scalar()
    assert n == 0

# ---------- V20261008_02：向量召回就位（ticket 005） ----------

async def _embedding_shape(test_engine):
    """一次把 kind 列、默认位索引、embedding 定维、向量索引的元数据取全，用例只判断言。"""
    async with test_engine.connect() as conn:
        m_cols = (await conn.execute(text(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name='model_config'"))).all()
        emb_type = (await conn.execute(text(
            "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "WHERE a.attrelid='workspace_memory'::regclass AND a.attname='embedding'"))).scalar()
        m_idx = (await conn.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename='model_config'"))).all()
        w_idx = (await conn.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename='workspace_memory'"))).all()
    return m_cols, emb_type, m_idx, w_idx


async def test_memory_embedding_migration_schema(test_engine):
    """kind 列就位 + 默认位唯一索引按 kind 重建 + embedding 定维 1024 + HNSW  cosine 索引。"""
    from app.agent import embeddings as emb
    m_cols, emb_type, m_idx, w_idx = await _embedding_shape(test_engine)
    kind = {c[0]: c for c in m_cols}["kind"]
    assert kind[1] == "character varying" and kind[2] == "NO"
    assert "'chat'" in (kind[3] or "")  # 存量行迁移后全部落在 chat，主链路零变化
    names = {r[0] for r in m_idx}
    assert "ux_model_default_per_owner" not in names, "旧索引不删就会拦死「默认 chat + 默认 embedding」"
    assert "ux_model_default_per_owner_kind" in names
    per_kind = [r[1] for r in m_idx if r[0] == "ux_model_default_per_owner_kind"][0]
    assert "owner_user_id, kind" in per_kind and "WHERE is_default" in per_kind
    assert emb_type == f"vector({emb.EMBEDDING_DIM})", "列维度与运行期常量必须成对修改"
    vec_idx = {r[0]: r[1] for r in w_idx}["ix_ws_memory_embedding"]
    assert "USING hnsw" in vec_idx and "vector_cosine_ops" in vec_idx


async def test_memory_embedding_migration_replayable(test_engine):
    """幂等守卫：手工重放全部语句不报错（存量库升级路径），语句切分不含 $$ 块。"""
    from app.db import split_statements
    from pathlib import Path
    stmts = split_statements(
        Path("changelog/V20261008_02_memory_embedding.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 5  # 加列 + 删旧索引 + 建新索引 + 定维 + 建向量索引
    async with test_engine.begin() as conn:
        for st in stmts:
            await conn.execute(text(st))


async def test_memory_embedding_migration_reappliesThroughRunMigrations(test_engine):
    """真正的重放口径：清掉版本行后跑 `run_migrations`，等价于「同一个库上重启一次程序」。

    只手工重放语句是不够的：`run_migrations` 会按文件名排序整批重跑，
    这条才能证明本文件插在中间时不会把后面的版本一起带倒。
    """
    from app.db import run_migrations
    target = "V20261008_02_memory_embedding.sql"
    async with test_engine.begin() as conn:
        await conn.execute(text("DELETE FROM schema_migration WHERE filename=:f"), {"f": target})
    applied = await run_migrations(test_engine)
    assert applied == [target]  # 只有被清掉的那一条被重新应用，其余版本不受牵连


async def test_memory_embeddingMigrationKeepsLegacyRowsAsChat(test_engine):
    """边界（存量兼容）：不给 kind 的老 INSERT 必须落成 'chat'，
    否则迁移后既有档案会被 kind='chat' 过滤整体漏掉，对话直接退回全局配置。"""
    async with test_engine.begin() as conn:
        kind = (await conn.execute(text(
            "INSERT INTO model_config (name, base_url, api_key, model, is_default) "
            "VALUES ('legacy', 'http://l/v1', 'k', 'l-m', FALSE) RETURNING kind"))).scalar()
    assert kind == "chat"


async def test_memory_embeddingMigrationPerKindDefaultsCoexist(test_engine):
    """边界（唯一索引重建的目的）：同 owner 的默认 chat + 默认 embedding 能并存，
    同 kind 的第二个默认仍被 DB 拦下——应用层清位漏了也不脏库。"""
    from sqlalchemy.exc import IntegrityError
    async with test_engine.begin() as conn:
        uid = (await conn.execute(text(
            "INSERT INTO actor (nickname) VALUES ('kind-owner') RETURNING id"))).scalar()
        for name, k in (("c", "chat"), ("e", "embedding")):
            await conn.execute(text(
                "INSERT INTO model_config (name, base_url, api_key, model, is_default, owner_user_id, kind) "
                "VALUES (:n, 'http://x/v1', 'k', :m, TRUE, :o, :k)"),
                {"n": name, "m": name + "-m", "o": uid, "k": k})
        n = (await conn.execute(text(
            "SELECT count(*) FROM model_config WHERE owner_user_id=:o AND is_default"),
            {"o": uid})).scalar()
    assert n == 2
    with pytest.raises(IntegrityError):
        async with test_engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO model_config (name, base_url, api_key, model, is_default, owner_user_id, kind) "
                "VALUES ('c2', 'http://c2/v1', 'k', 'c2-m', TRUE, :o, 'chat')"), {"o": uid})


async def test_memoryEmbeddingColumnRejectsWrongDimension(test_engine, tmp_path):
    """边界（定维的代价）：非 1024 维必须被列类型当场挡下，
    而不是静默入库后在下一次 <=> 检索时才炸（那时已经查不出是哪条脏数据）。"""
    from sqlalchemy.exc import DBAPIError
    async with test_engine.begin() as conn:
        ws = (await conn.execute(text(
            "INSERT INTO workspace (name, root_path) VALUES ('dim', :p) RETURNING id"),
            {"p": str(tmp_path / "dim")})).scalar()
    with pytest.raises(DBAPIError):
        async with test_engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO workspace_memory (workspace_id, type, content, embedding) "
                "VALUES (:w, 'fact', 'x', CAST(:v AS vector))"),
                {"w": ws, "v": "[1,2,3]"})

# ---------- V20261029_01：聊天图片附件 ----------

async def test_chat_image_migration_schema(test_engine):
    async with test_engine.connect() as conn:
        cols = (await conn.execute(text(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name='model_config'"))).all()
        t = (await conn.execute(text("SELECT to_regclass('message_attachment')"))).scalar()
        a_cols = (await conn.execute(text(
            "SELECT column_name, is_nullable FROM information_schema.columns "
            "WHERE table_name='message_attachment'"))).all()
        idx = (await conn.execute(text(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE tablename='message_attachment'"))).all()
    vision = {c[0]: c for c in cols}["supports_vision"]
    assert vision[1] == "boolean" and vision[2] == "NO"
    assert "false" in (vision[3] or "").lower()
    assert t is not None
    by_name = {c[0]: c[1] for c in a_cols}
    assert by_name["message_id"] == "YES"
    assert by_name["session_id"] == "NO"
    names = {r[0]: r[1] for r in idx}
    assert "idx_message_attachment_message" in names
    assert "idx_message_attachment_session" in names
    assert "idx_message_attachment_orphan" in names
    assert "WHERE (message_id IS NULL)" in names["idx_message_attachment_orphan"]


async def test_chat_image_migration_config_seed(test_engine):
    async with test_engine.connect() as conn:
        value = (await conn.execute(text(
            "SELECT value FROM app_config WHERE key='llm.supports_vision' "
            "AND owner_user_id IS NULL"))).scalar()
    assert value is False


async def test_chat_image_migration_replayable(test_engine):
    from app.db import split_statements
    from pathlib import Path
    stmts = split_statements(
        Path("changelog/V20261029_01_chat_image_attachment.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 6  # 加列 + 建表 + 三索引 + 种子
    async with test_engine.begin() as conn:
        for st in stmts:
            await conn.execute(text(st))


async def test_chat_image_migration_reappliesThroughRunMigrations(test_engine):
    from app.db import run_migrations
    target = "V20261029_01_chat_image_attachment.sql"
    async with test_engine.begin() as conn:
        await conn.execute(text("DELETE FROM schema_migration WHERE filename=:f"), {"f": target})
    applied = await run_migrations(test_engine)
    assert applied == [target]


# ---------- V20261030_01：多设备并发会话（actor_session） ----------

async def test_actor_session_migration_schema(test_engine):
    """会话表就位 + 每账号上限默认 10 + 旧凭据列退役（可空、不再唯一）。"""
    async with test_engine.connect() as conn:
        t = (await conn.execute(text("SELECT to_regclass('actor_session')"))).scalar()
        s_cols = (await conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name='actor_session'"))).scalars().all()
        idx = (await conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename='actor_session'"))).scalars().all()
        a_cols = (await conn.execute(text(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name='actor'"))).all()
        uniq_token = (await conn.execute(text(
            "SELECT count(*) FROM pg_indexes WHERE tablename='actor' AND indexdef ILIKE '%unique%' "
            "AND indexdef ILIKE '%token%'"))).scalar()
    assert t is not None
    assert {"id", "actor_id", "token", "created_at", "last_seen_at"} <= set(s_cols)
    assert "idx_actor_session_actor_last_seen" in idx
    by_name = {c[0]: c for c in a_cols}
    assert by_name["max_sessions"][1] == "NO" and by_name["max_sessions"][2] == "10"
    assert by_name["token"][1] == "YES", "退役列放开 NOT NULL，注册不再写它"
    assert uniq_token == 0, "旧列的唯一约束必须解除，否则同名会话凭据无处可发"


async def test_actor_session_migration_replayable(test_engine):
    """全量重放轨守卫：存量库升级后重跑本文件不报错（新注册行 token 为 NULL，靠 WHERE 跳过）。"""
    from app.db import split_statements
    from pathlib import Path
    stmts = split_statements(
        Path("changelog/V20261030_01_actor_session.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 6  # 建表 + 建索引 + 加列 + 搬存量凭据 + 放开两约束
    async with test_engine.begin() as conn:
        await conn.execute(text(
            "INSERT INTO actor (nickname) VALUES ('replay-no-token')"))
        for st in stmts:
            await conn.execute(text(st))


# ---------- V20261105_01：Android WebView 壳构建状态（ADR-0042） ----------

async def test_mobile_apk_migration_schema(test_engine):
    async with test_engine.connect() as conn:
        t = (await conn.execute(text("SELECT to_regclass('app_mobile_apk')"))).scalar()
        cols = (await conn.execute(text(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name='app_mobile_apk'"))).all()
    assert t is not None
    by_name = {c[0]: c for c in cols}
    assert {"app_id", "status", "error", "shell_version", "params_hash",
            "requested_at", "built_at", "apk_size", "updated_at"} <= set(by_name)
    assert by_name["status"][2] == "'idle'::character varying"
    assert by_name["shell_version"][2] == "0"


async def test_mobile_apk_migration_replayable(test_engine):
    from app.db import split_statements
    from pathlib import Path
    stmts = split_statements(
        Path("changelog/V20261105_01_mobile_apk_build.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 1
    async with test_engine.begin() as conn:
        for st in stmts:
            await conn.execute(text(st))


# ---------- V20261109_01：微信小程序凭据与任务状态（ADR-0043~0045） ----------

async def test_miniprogram_migration_schema(test_engine):
    async with test_engine.connect() as conn:
        t = (await conn.execute(text("SELECT to_regclass('app_mobile_miniprogram')"))).scalar()
        cols = (await conn.execute(text(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name='app_mobile_miniprogram'"))).all()
        idx = (await conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename='app_mobile_miniprogram'"))).scalars().all()
    assert t is not None
    by_name = {c[0]: c for c in cols}
    assert {"app_id", "status", "job_kind", "error", "appid", "key_sha256",
            "key_uploaded_at", "version", "uploaded_at", "preview_at", "updated_at"} <= set(by_name)
    assert by_name["status"][2] == "'idle'::character varying"
    assert by_name["appid"][1] == "YES"           # 未绑定允许 NULL，绑定后靠唯一索引防重
    assert any("appid" in name for name in idx)   # UNIQUE(appid)：一账号只能挂一个应用


async def test_miniprogram_migration_replayable(test_engine):
    from app.db import split_statements
    from pathlib import Path
    stmts = split_statements(
        Path("changelog/V20261109_01_mobile_miniprogram.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 1
    async with test_engine.begin() as conn:
        for st in stmts:
            await conn.execute(text(st))


# ---------- V20261130_01：平台默认对齐演示站（放宽为 0=不限） ----------

_AGENT_DEFAULTS_KEYS = (
    "agent.max_tool_rounds", "agent.preview_max_restarts",
    "agent.preview_confirm_running", "agent.browser_max_per_run",
    "agent.browser_max_steps_per_run", "agent.web_max_fetches_per_run",
)


async def test_agent_defaults_alignment_seed(test_engine):
    """新装库六键与演示站同值；旧默认 30 被放宽，值守卫不碰人工调过的库。"""
    from app.db import split_statements
    from pathlib import Path

    stmts = split_statements(
        Path("changelog/V20261130_01_agent_permissive_defaults.sql").read_text(encoding="utf-8"))
    assert len(stmts) == 2  # 五项种子 + 带值守卫的 UPDATE
    keys_sql = ", ".join(f"'{k}'" for k in _AGENT_DEFAULTS_KEYS)
    async with test_engine.begin() as conn:
        # 回到「V20260917_01 初种之后」的形态：只剩旧默认 30，其余五个键缺失
        await conn.execute(text(f"DELETE FROM app_config WHERE key IN ({keys_sql})"))
        await conn.execute(text(
            "INSERT INTO app_config (key, value) VALUES ('agent.max_tool_rounds', '30')"))
        for st in stmts:
            await conn.execute(text(st))
        rows = dict((await conn.execute(text(
            f"SELECT key, value FROM app_config WHERE key IN ({keys_sql})"))).fetchall())
    assert rows["agent.max_tool_rounds"] == 0
    assert rows["agent.preview_max_restarts"] == 0
    assert rows["agent.preview_confirm_running"] is False
    assert rows["agent.browser_max_per_run"] == 0
    assert rows["agent.browser_max_steps_per_run"] == 0
    assert rows["agent.web_max_fetches_per_run"] == 0

    # 重放不洗人工值：调成 12 之后再跑一遍，仍保持 12
    async with test_engine.begin() as conn:
        await conn.execute(text(
            "UPDATE app_config SET value = '12' WHERE key = 'agent.max_tool_rounds'"))
        for st in stmts:
            await conn.execute(text(st))
        val = (await conn.execute(text(
            "SELECT value FROM app_config WHERE key = 'agent.max_tool_rounds'"))).scalar()
    assert val == 12


async def test_sharing_expansion_migrations_idempotent(test_engine):
    """ADR-0102：chat_session.created_by 加列 + 存量 pending 发布申请作废（可重放）。"""
    from pathlib import Path
    from app.db import split_statements
    for f in ("V20261229_01_chat_session_creator.sql",
              "V20261229_02_cancel_pending_publish_requests.sql"):
        stmts = split_statements(Path("changelog", f).read_text(encoding="utf-8"))
        async with test_engine.begin() as conn:
            for st in stmts:
                await conn.execute(text(st))
    async with test_engine.connect() as conn:
        col = (await conn.execute(text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name='chat_session' AND column_name='created_by'"))).first()
        idx = (await conn.execute(text(
            "SELECT 1 FROM pg_indexes WHERE tablename='chat_session' "
            "AND indexname='ix_chat_session_workspace_created'"))).first()
    assert col is not None and idx is not None
