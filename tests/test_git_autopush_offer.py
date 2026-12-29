# tests/test_git_autopush_offer.py
"""自动推确认事件（票 008）：run 收口确实落了提交且开启 auto_push 才发 `git_autopush_offer`；
关闭 / 未配置 / 无写盘一律不发；旁路异常不影响收口；status 帧时序不变。"""
import asyncio
import json

import pytest
from sqlalchemy import text as sql

from app.agent.llm import ScriptedLLM
from app.agent.loop import AgentRunner
from app.db import make_session_factory
from app.services import git_remote


def done(content, tool_calls=None):
    return [{"type": "done", "message": {"role": "assistant", "content": content,
                                         "tool_calls": tool_calls}}]


def tool_call(id_, name, **args):
    return {"id": id_, "function": {"name": name,
                                    "arguments": json.dumps(args, ensure_ascii=False)}}


def cfg_provider(**over):
    async def _p():
        return {"agent.write_confirm": False, "agent.ask_timeout_seconds": 0,
                "agent.max_tool_rounds": 30, "agent.history_window": 40,
                "clarify.enabled": False, **over}
    return _p


class Recorder:
    def __init__(self):
        self.events = []

    async def __call__(self, ev):
        self.events.append(ev)


async def _mk(test_engine, tmp_path):
    sf = make_session_factory(test_engine)
    async with sf() as s:
        ws = (await s.execute(sql(
            "INSERT INTO workspace (name, root_path) VALUES ('t', :p) RETURNING id"),
            {"p": str(tmp_path)})).scalar()
        sid = (await s.execute(sql(
            "INSERT INTO chat_session (workspace_id) VALUES (:w) RETURNING id"),
            {"w": ws})).scalar()
        await s.commit()
    return sf, ws, sid


async def _run(sf, sid, turns):
    rec = Recorder()
    runner = AgentRunner(sf, ScriptedLLM(turns), cfg_provider(), rec,
                         lambda *a, **k: asyncio.sleep(0, None), lambda *a, **k: True)
    status = await runner.run(sid, "开始", asyncio.Event())
    return status, rec.events


WRITE = [done(None, [tool_call("c1", "write_file", path="a.txt", content="hi")]), done("写好了")]


@pytest.mark.asyncio
async def test_autopush_offer_emitted_after_commit_when_enabled(test_engine, tmp_path):
    sf, wid, sid = await _mk(test_engine, tmp_path)
    await git_remote.put_remote_config(sf, wid, 1, url="https://gitee.com/u/r.git", auto_push=True)

    status, evs = await _run(sf, sid, WRITE)
    assert status == "idle"
    offers = [e for e in evs if e.get("type") == "git_autopush_offer"]
    assert len(offers) == 1
    assert offers[0]["workspace_id"] == wid
    assert offers[0]["url"] == "https://gitee.com/u/r.git"
    assert offers[0]["sha"]
    idx_status = max(i for i, e in enumerate(evs) if e.get("type") == "status")
    idx_offer = evs.index(offers[0])
    assert idx_offer > idx_status, "status 帧仍在快照之前；offer 只能在收口末尾发"


@pytest.mark.asyncio
async def test_autopush_offer_not_emitted_when_disabled_or_no_writes(test_engine, tmp_path):
    sf, wid, sid = await _mk(test_engine, tmp_path)
    await git_remote.put_remote_config(sf, wid, 1, url="https://gitee.com/u/r.git")

    _, evs = await _run(sf, sid, WRITE)
    assert not any(e.get("type") == "git_autopush_offer" for e in evs), "开关默认关不得发 offer"

    # 开着开关但本轮纯读（无写盘）→ 不收口快照，也不发 offer
    await git_remote.put_remote_config(sf, wid, 1, auto_push=True)
    status2, evs2 = await _run(sf, sid, [done("只是回答")])
    assert status2 == "idle"
    assert not any(e.get("type") == "git_autopush_offer" for e in evs2)


@pytest.mark.asyncio
async def test_autopush_offer_failure_never_breaks_run(test_engine, tmp_path, monkeypatch):
    sf, wid, sid = await _mk(test_engine, tmp_path)
    await git_remote.put_remote_config(sf, wid, 1, url="https://gitee.com/u/r.git", auto_push=True)

    async def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(git_remote, "autopush_payload", boom)
    status, evs = await _run(sf, sid, WRITE)
    assert status == "idle"
    assert any(e.get("type") == "status" and e.get("status") == "idle" for e in evs)
    assert not any(e.get("type") == "git_autopush_offer" for e in evs)


@pytest.mark.asyncio
async def test_autopush_payload_requires_enabled_remote(test_engine, tmp_path):
    sf, wid, _sid = await _mk(test_engine, tmp_path)
    assert await git_remote.autopush_payload(sf, wid, "abc") is None
    await git_remote.put_remote_config(sf, wid, 1, url="https://github.com/u/r.git")
    assert await git_remote.autopush_payload(sf, wid, "abc") is None
    await git_remote.put_remote_config(sf, wid, 1, auto_push=True)
    payload = await git_remote.autopush_payload(sf, wid, "abc")
    assert payload == {"type": "git_autopush_offer", "workspace_id": wid,
                       "url": "https://github.com/u/r.git", "sha": "abc"}
    assert await git_remote.autopush_payload(sf, None, "abc") is None
    assert await git_remote.autopush_payload(sf, wid, None) is None


@pytest.mark.asyncio
async def test_im_watcher_ignores_git_autopush_offer():
    """IM 通道对未知事件类型保持静默：不私聊发卡、不抛错（自动推确认只在网页聊天页）。"""
    from app.im import service as im_service

    sent = []

    class Adapter:
        async def send_text(self, *a, **k):
            sent.append((a, k))

    ctx = {"adapter": Adapter(), "chat_id": "c1", "chat_type": "group"}
    watcher = im_service._make_watcher(ctx)
    await watcher(1, {"type": "git_autopush_offer", "workspace_id": 7,
                      "url": "https://gitee.com/u/r.git", "sha": "abc"})
    assert sent == []
