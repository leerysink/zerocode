"""票 001：共享「会话消息投递」接缝（app/agent/session_run.py）。

不经 WebSocket 直接调用 `deliver_user_message`，覆盖四态（空闲起 run / 运行中 steering /
压缩中拒收 / 取消中拒收）与空消息忽略；并验证起 run 后消息落库与 last_outcome 收口。
"""
import asyncio

from sqlalchemy import text

from app.agent.llm import ScriptedLLM
from app.agent.session_run import deliver_user_message


def done(content):
    return [{"type": "done", "message": {"role": "assistant", "content": content, "tool_calls": None}}]


async def _new_session(client, tmp_path):
    ws = (await client.post("/api/workspaces", json={"root_path": str(tmp_path)})).json()
    sess = (await client.post("/api/sessions", json={"workspace_id": ws["id"]})).json()
    return sess["id"]


async def _messages(state, sid):
    async with state.session_factory() as s:
        rows = (await s.execute(text(
            "SELECT role, content FROM message WHERE session_id=:i ORDER BY seq"),
            {"i": sid})).all()
    return [(r[0], r[1]) for r in rows]


async def test_deliver_starts_run_without_ws(client, tmp_path):
    sid = await _new_session(client, tmp_path)
    state = client.app.state
    state.llm_factory = lambda cfg: ScriptedLLM([done("好了")])
    hub = state.hub

    outcome = await deliver_user_message(state, hub, sid, "打个招呼")
    assert outcome["status"] == "started"
    await asyncio.wait_for(outcome["task"], timeout=10)

    assert hub.last_outcome[sid]["outcome"] == "completed"
    assert sid not in hub.running
    assert await _messages(state, sid) == [("user", "打个招呼"), ("assistant", "好了")]


async def test_deliver_while_running_queues_steering(client, tmp_path):
    sid = await _new_session(client, tmp_path)
    state = client.app.state
    hub = state.hub
    hub.running.add(sid)
    try:
        outcome = await deliver_user_message(state, hub, sid, "插一句话", client_msg_id="c1")
        assert outcome["status"] == "queued"
        queued = hub.pending[sid]
        assert len(queued) == 1
        assert queued[0]["content"] == "插一句话"
        assert queued[0]["client_msg_id"] == "c1"
    finally:
        hub.running.discard(sid)
        hub.pending.pop(sid, None)


async def test_deliver_compacting_rejected(client, tmp_path):
    sid = await _new_session(client, tmp_path)
    state = client.app.state
    hub = state.hub
    hub.running.add(sid)
    hub.compacting.add(sid)
    try:
        outcome = await deliver_user_message(state, hub, sid, "等等")
        assert outcome == {"status": "rejected", "message": "上下文压缩中，请稍候", "running": True}
    finally:
        hub.running.discard(sid)
        hub.compacting.discard(sid)


async def test_deliver_cancelling_rejected(client, tmp_path):
    sid = await _new_session(client, tmp_path)
    state = client.app.state
    hub = state.hub
    hub.running.add(sid)
    ev = asyncio.Event()
    ev.set()
    hub.cancel_events[sid] = ev
    try:
        outcome = await deliver_user_message(state, hub, sid, "再发一句")
        assert outcome == {"status": "rejected", "message": "正在停止上一轮，请稍候再发",
                           "running": False}
    finally:
        hub.running.discard(sid)
        hub.cancel_events.pop(sid, None)


async def test_deliver_empty_ignored(client, tmp_path):
    sid = await _new_session(client, tmp_path)
    state = client.app.state
    hub = state.hub
    outcome = await deliver_user_message(state, hub, sid, "   ")
    assert outcome == {"status": "ignored"}
    assert sid not in hub.running
