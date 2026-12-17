"""票 005：私聊继续对话（last_session_id 投递 / 无会话提示 / 运行中插话）。"""
import asyncio

from sqlalchemy import text

from app.agent.llm import ScriptedLLM
from app.im import service as im_service
from app.im.protocol import InboundMessage


def done(content, tool_calls=None):
    return [{"type": "done", "message": {"role": "assistant", "content": content,
                                         "tool_calls": tool_calls}}]


class FakeAdapter:
    channel = "feishu"

    def __init__(self):
        self.sent = []

    async def send_text(self, chat_id, text, *, chat_type="group", quote_msg_id=None):
        self.sent.append((chat_id, text, chat_type, quote_msg_id))

    async def fetch_recent_messages(self, chat_id, limit):
        return []


class FakeManager:
    def __init__(self, adapter):
        self._adapter = adapter

    def adapter_of(self, channel):
        return self._adapter if self._adapter and self._adapter.channel == channel else None


async def _mk_app(sf, owner_id, tmp_path):
    async with sf() as s:
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) VALUES ('imdm', :p, :o) RETURNING id"),
            {"p": str(tmp_path / "imdm"), "o": owner_id})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, dev_port, owner_user_id) "
            "VALUES (:w, 'IM 私聊续聊', 'imdm', 'small', 'vue3-fastapi', 19031, 19032, :o) RETURNING id"),
            {"w": wid, "o": owner_id})).scalar()
        await s.execute(text(
            "INSERT INTO im_user_binding (channel, im_user_id, actor_id, dm_chat_id) "
            "VALUES ('feishu', 'ou_owner', :a, 'oc_dm')"), {"a": owner_id})
        await s.commit()
    return aid, wid


async def _wait_for(predicate, timeout=8.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.03)
    return False


def _dm_texts(adapter):
    return [s[1] for s in adapter.sent if s[2] == "single"]


async def _setup(client, tmp_path):
    app = client.app
    sf = app.state.session_factory
    async with sf() as s:
        actor_id = (await s.execute(text("SELECT id FROM actor ORDER BY id LIMIT 1"))).scalar()
    app_id, wid = await _mk_app(sf, actor_id, tmp_path)
    r = await client.post(f"/api/apps/{app_id}/im-groups",
                          json={"channel": "feishu", "chat_id": "oc_group"})
    assert r.status_code == 200, r.text
    adapter = FakeAdapter()
    mgr = FakeManager(adapter)
    return app_id, wid, adapter, mgr


async def test_dm_continue_routes_to_last_session(client, tmp_path):
    app = client.app
    app_id, wid, adapter, mgr = await _setup(client, tmp_path)
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("第一次完成")])
    await im_service.handle_inbound(
        app.state, app.state.hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_group", chat_type="group",
                       sender_id="ou_owner", text="请修复导出", msg_id="om_1"))
    assert await _wait_for(lambda: any("任务完成" in t for t in _dm_texts(adapter)))

    # 私聊直接回复继续：投递到同一专用会话（无群上下文包装，就是原话）
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("私聊续改完成")])
    await im_service.handle_inbound(
        app.state, app.state.hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                       sender_id="ou_owner", text="再帮我改一下 XX", msg_id="om_dm1"))
    assert await _wait_for(lambda: any("私聊续改完成" in t for t in _dm_texts(adapter)))
    assert any("已开始处理" in t and t.startswith("已开始处理") for t in _dm_texts(adapter))
    # 私聊续聊的最终回答只回私聊，不串到群里
    assert not any("私聊续改完成" in s[1] for s in adapter.sent if s[2] == "group")

    sf = app.state.session_factory
    async with sf() as s:
        sessions = (await s.execute(text(
            "SELECT id FROM chat_session WHERE workspace_id=:w"), {"w": wid})).scalars().all()
        last = (await s.execute(text(
            "SELECT last_session_id FROM im_user_binding WHERE im_user_id='ou_owner'"))).scalar()
        contents = (await s.execute(text(
            "SELECT content FROM message WHERE session_id=:i AND role='user' ORDER BY seq"),
            {"i": sessions[0]})).scalars().all()
    assert len(sessions) == 1 and last == sessions[0]
    assert "再帮我改一下 XX" in contents


async def test_dm_without_session_gets_hint(client, tmp_path):
    app = client.app
    app_id, wid, adapter, mgr = await _setup(client, tmp_path)
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("不该跑到这")])
    await im_service.handle_inbound(
        app.state, app.state.hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                       sender_id="ou_owner", text="来改个东西"))
    assert len(_dm_texts(adapter)) == 1
    assert "群里" in _dm_texts(adapter)[0]
    sf = app.state.session_factory
    async with sf() as s:
        n = (await s.execute(text(
            "SELECT count(*) FROM chat_session WHERE workspace_id=:w"), {"w": wid})).scalar()
    assert n == 0


async def test_dm_while_running_queues_steering_and_deleted_session_hint(client, tmp_path):
    app = client.app
    app_id, wid, adapter, mgr = await _setup(client, tmp_path)
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("第一次完成")])
    await im_service.handle_inbound(
        app.state, app.state.hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_group", chat_type="group",
                       sender_id="ou_owner", text="请修复导出", msg_id="om_1"))
    assert await _wait_for(lambda: any("任务完成" in t for t in _dm_texts(adapter)))

    sf = app.state.session_factory
    hub = app.state.hub
    async with sf() as s:
        sid = (await s.execute(text(
            "SELECT last_session_id FROM im_user_binding WHERE im_user_id='ou_owner'"))).scalar()
    # 伪造「运行中」：私聊文本应作为插话入队并私聊回执
    hub.running.add(sid)
    try:
        await im_service.handle_inbound(
            app.state, hub, mgr,
            InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                           sender_id="ou_owner", text="补充一句"))
        assert any("插话" in t for t in _dm_texts(adapter))
        assert hub.pending[sid][-1]["content"] == "补充一句"
    finally:
        hub.running.discard(sid)
        hub.pending.pop(sid, None)

    # 专用会话被删后：私聊回落指引，不崩不建新会话
    async with sf() as s:
        await s.execute(text("UPDATE im_user_binding SET last_session_id = NULL"))
        await s.execute(text("DELETE FROM chat_session WHERE id=:i"), {"i": sid})
        await s.commit()
    n_before = len(_dm_texts(adapter))
    await im_service.handle_inbound(
        app.state, hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                       sender_id="ou_owner", text="还在吗"))
    assert len(_dm_texts(adapter)) == n_before + 1
    assert "群里" in _dm_texts(adapter)[-1]


async def test_dm_triggered_run_ask_stays_in_dm(client, tmp_path):
    import json as _json

    app = client.app
    app_id, wid, adapter, mgr = await _setup(client, tmp_path)
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("第一次完成")])
    await im_service.handle_inbound(
        app.state, app.state.hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_group", chat_type="group",
                       sender_id="ou_owner", text="请修复导出", msg_id="om_1"))
    assert await _wait_for(lambda: any("任务完成" in t for t in _dm_texts(adapter)))

    # 私聊续聊触发的 run：ask_user 发到私聊（不再发群），私聊回复兑现
    app.state.llm_factory = lambda cfg: ScriptedLLM([
        done(None, [{"id": "c1", "function": {
            "name": "ask_user",
            "arguments": _json.dumps({"question": "用哪种方案？", "options": [
                {"label": "方案A"}, {"label": "方案B"}]})}}]),
        done("按方案A改完"),
    ])
    await im_service.handle_inbound(
        app.state, app.state.hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                       sender_id="ou_owner", text="再帮我改一下 XX", msg_id="om_dm1"))
    assert await _wait_for(lambda: any("需要你回答" in t for t in _dm_texts(adapter)))
    hub = app.state.hub
    assert await _wait_for(lambda: bool(hub.pending_asks))
    await im_service.handle_inbound(
        app.state, hub, mgr,
        InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                       sender_id="ou_owner", text="1", msg_id="om_dm2"))
    assert await _wait_for(lambda: any("按方案A改完" in t for t in _dm_texts(adapter)))
    assert not any("需要你回答" in s[1] for s in adapter.sent if s[2] == "group")
    assert not any("按方案A改完" in s[1] for s in adapter.sent if s[2] == "group")
