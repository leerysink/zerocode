"""按发言者解析（ADR-0102 / 票 002）：模型配置/技能/embedding 跟随本轮发言账号。

缺省（speaker_user_id=None，IM 与存量调用）回落工作区所有者，旧行为不变。
"""
import secrets
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.db import make_session_factory

pytestmark = pytest.mark.asyncio


async def _mk_actor(sf, nickname):
    async with sf() as s:
        uid = (await s.execute(text(
            "INSERT INTO actor (nickname, token) VALUES (:n, :t) RETURNING id"),
            {"n": nickname, "t": secrets.token_hex(8)})).scalar()
        await s.commit()
    return uid


async def _mk_ws_session(sf, tmp_path, owner_id):
    async with sf() as s:
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) "
            "VALUES ('sp', :p, :o) RETURNING id"),
            {"p": str(tmp_path / f"ws-{secrets.token_hex(4)}"), "o": owner_id})).scalar()
        sid = (await s.execute(text(
            "INSERT INTO chat_session (workspace_id) VALUES (:w) RETURNING id"),
            {"w": wid})).scalar()
        await s.commit()
    return wid, sid


async def _mk_skill(sf, owner_id, name, root):
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO user_skill (owner_user_id, slug, name, description, source_type, "
            "source_url, skill_dir, enabled) VALUES "
            "(:o, :sl, :n, 'd', 'url', 'https://e/x', :dir, true)"),
            {"o": owner_id, "sl": name, "n": name,
             "dir": str(root / "users" / str(owner_id) / "skills" / name)})
        await s.commit()


async def test_config_getter_uses_speaker_or_workspace_owner(test_engine, tmp_path, monkeypatch):
    from app.agent import session_run
    sf = make_session_factory(test_engine)
    owner = await _mk_actor(sf, "sp-owner")
    other = await _mk_actor(sf, "sp-other")
    _wid, sid = await _mk_ws_session(sf, tmp_path, owner)
    state = SimpleNamespace(session_factory=sf)
    calls = []

    async def fake_get_all(s, owner_user_id=None):
        calls.append(owner_user_id)
        return {}

    monkeypatch.setattr(session_run.config_service, "get_all", fake_get_all)
    await session_run.config_getter_for(state, sid, speaker_user_id=other)
    await session_run.config_getter_for(state, sid)
    assert calls == [other, owner]


async def test_enabled_skills_and_root_follow_speaker(test_engine, tmp_path):
    from app.agent.loop import AgentRunner
    from app.skills.library import skills_root
    sf = make_session_factory(test_engine)
    owner = await _mk_actor(sf, "sk-owner")
    other = await _mk_actor(sf, "sk-other")
    _wid, sid = await _mk_ws_session(sf, tmp_path, owner)
    await _mk_skill(sf, owner, "owner-skill", tmp_path)
    await _mk_skill(sf, other, "other-skill", tmp_path)

    ra = AgentRunner(sf, None, lambda: {}, None, None, None,
                     speaker_user_id=other)
    assert [s["name"] for s in await ra._enabled_skills_of(sid)] == ["other-skill"]
    assert await ra._skills_root_of(sid) == skills_root(other)

    r0 = AgentRunner(sf, None, lambda: {}, None, None, None)
    assert [s["name"] for s in await r0._enabled_skills_of(sid)] == ["owner-skill"]
    assert await r0._skills_root_of(sid) == skills_root(owner)


async def test_memory_embedding_uses_speaker(test_engine, tmp_path, monkeypatch):
    from app.services import memory_service as mem
    sf = make_session_factory(test_engine)
    owner = await _mk_actor(sf, "emb-owner")
    other = await _mk_actor(sf, "emb-other")
    wid, _sid = await _mk_ws_session(sf, tmp_path, owner)
    seen = []

    async def fake_literal(s, uid, title, content):
        seen.append(uid)
        return None

    monkeypatch.setattr(mem, "_embedding_literal", fake_literal)
    # 写入：显式 embed_user_id 用发言者；缺省回落工作区所有者
    await mem.create(sf, wid, "preference", "内容一", embed_user_id=other)
    await mem.create(sf, wid, "preference", "内容二")
    # 召回：embed_user_id 透传到向量查询的 embedding 解析
    await mem.recall_memories(sf, wid, "查询词",
                              policy=mem.RecallPolicy(enabled=True, top_k=5,
                                                      min_similarity=0.5, max_tokens=1000),
                              embed_user_id=other)
    assert seen == [other, owner, other]
