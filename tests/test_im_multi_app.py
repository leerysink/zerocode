"""多应用私聊隔离：文案带应用名 + 挂起按发起会话回填 + 多挂起不猜。"""
import asyncio
import json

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


async def _mk_app(sf, owner_id, tmp_path, *, name, slug, prod_port, dev_port):
    async with sf() as s:
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) VALUES (:n, :p, :o) RETURNING id"),
            {"n": slug, "p": str(tmp_path / slug), "o": owner_id})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, dev_port, owner_user_id) "
            "VALUES (:w, :n, :s, 'small', 'vue3-fastapi', :pp, :dp, :o) RETURNING id"),
            {"w": wid, "n": name, "s": slug, "pp": prod_port, "dp": dev_port, "o": owner_id})).scalar()
        await s.commit()
    return aid, wid


async def _setup(client, tmp_path):
    """绑定 owner 的 IM 账号 + 两个应用（工单系统 oc_ga / 官网 oc_gb）。"""
    app = client.app
    sf = app.state.session_factory
    async with sf() as s:
        actor_id = (await s.execute(text("SELECT id FROM actor ORDER BY id LIMIT 1"))).scalar()
    a_id, _ = await _mk_app(sf, actor_id, tmp_path, name="工单系统", slug="mfa",
                            prod_port=19041, dev_port=19042)
    b_id, _ = await _mk_app(sf, actor_id, tmp_path, name="官网", slug="mfb",
                            prod_port=19043, dev_port=19044)
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO im_user_binding (channel, im_user_id, actor_id, dm_chat_id) "
            "VALUES ('feishu', 'ou_owner', :a, 'oc_dm')"), {"a": actor_id})
        await s.commit()
    for app_id, chat_id in ((a_id, "oc_ga"), (b_id, "oc_gb")):
        r = await client.post(f"/api/apps/{app_id}/im-groups",
                              json={"channel": "feishu", "chat_id": chat_id})
        assert r.status_code == 200, r.text
    adapter = FakeAdapter()
    mgr = FakeManager(adapter)
    return a_id, b_id, adapter, mgr


def _group_msg(text_, chat_id, msg_id="om_g"):
    return InboundMessage(channel="feishu", chat_id=chat_id, chat_type="group",
                          sender_id="ou_owner", text=text_, msg_id=msg_id,
                          quoted_text="", mention_bot=True)


def _dm_msg(text_, msg_id="om_dm"):
    return InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                          sender_id="ou_owner", text=text_, msg_id=msg_id,
                          quoted_text="", mention_bot=False)


async def _group_session_id(sf, app_id):
    async with sf() as s:
        return (await s.execute(text(
            "SELECT session_id FROM im_group_binding WHERE app_id=:a"), {"a": app_id})).scalar()


async def _last_session_id(sf):
    async with sf() as s:
        return (await s.execute(text(
            "SELECT last_session_id FROM im_user_binding WHERE im_user_id='ou_owner'"))).scalar()


async def _wait_for(predicate, timeout=8.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.03)
    return False


def _dm_sends(adapter):
    return [s for s in adapter.sent if s[2] == "single"]


async def _enable_write_confirm(monkeypatch):
    import app.agent.session_run as session_run
    real_get_all = session_run.config_service.get_all

    async def with_write_confirm(session, owner_user_id=None):
        cfg = await real_get_all(session, owner_user_id=owner_user_id)
        cfg["agent.write_confirm"] = True
        return cfg

    monkeypatch.setattr(session_run.config_service, "get_all", with_write_confirm)


def _write_call(call_id, path):
    return done(None, [{"id": call_id, "function": {
        "name": "write_file", "arguments": json.dumps({"path": path, "content": "x"})}}])


async def test_dm_messages_carry_app_name(client, tmp_path):
    app = client.app
    a_id, b_id, adapter, mgr = await _setup(client, tmp_path)
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("修好了")])
    await im_service.handle_inbound(app.state, app.state.hub, mgr,
                                    _group_msg("请修复导出", "oc_ga", "om_1"))
    assert await _wait_for(lambda: any("任务完成" in s[1] for s in _dm_sends(adapter)))
    dms = _dm_sends(adapter)
    receipt = [s[1] for s in dms if "已开始处理" in s[1]][-1]
    report = [s[1] for s in dms if "任务完成" in s[1]][-1]
    assert "工单系统" in receipt
    assert "工单系统" in report and "修好了" in report

    # 私聊续聊：无群上下文，也要能反查到应用名
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("再改好了")])
    await im_service.handle_inbound(app.state, app.state.hub, mgr,
                                    _dm_msg("再帮我改一下", "om_dm1"))
    assert await _wait_for(lambda: any("再改好了" in s[1] for s in _dm_sends(adapter)))
    dms = _dm_sends(adapter)
    receipt = [s[1] for s in dms if "已开始处理" in s[1]][-1]
    report = [s[1] for s in dms if "任务完成" in s[1] and "再改好了" in s[1]][-1]
    assert "工单系统" in receipt
    assert "工单系统" in report


async def test_dm_confirm_resolves_pending_app_after_pointer_switched(client, tmp_path, monkeypatch):
    app = client.app
    await _enable_write_confirm(monkeypatch)
    a_id, b_id, adapter, mgr = await _setup(client, tmp_path)
    hub = app.state.hub
    sf = app.state.session_factory

    app.state.llm_factory = lambda cfg: ScriptedLLM([
        _write_call("c1", "src/fix_a.py"),
        # 收口补催（ADR-0095）：写过文件且没验过会先被催一轮，剧本要多一轮才收口
        done("fix_a.py 已写入，核对一遍改动面"),
        done("A写完了")])
    await im_service.handle_inbound(app.state, hub, mgr, _group_msg("请修复A", "oc_ga", "om_a1"))
    assert await _wait_for(lambda: bool(hub.pending_confirms))
    a_sid = await _group_session_id(sf, a_id)
    assert a_sid in hub.pending_confirms
    confirm_text = [s[1] for s in _dm_sends(adapter) if "需要确认" in s[1]][-1]
    assert "工单系统" in confirm_text

    # B 应用同时来一单：last_session_id 指针被切到 B
    app.state.llm_factory = lambda cfg: ScriptedLLM([done("B完了")])
    await im_service.handle_inbound(app.state, hub, mgr, _group_msg("改官网文案", "oc_gb", "om_b1"))
    assert await _wait_for(lambda: any("B完了" in s[1] for s in _dm_sends(adapter)))
    b_sid = await _group_session_id(sf, b_id)
    assert await _last_session_id(sf) == b_sid

    # 私聊「同意」：应回填 A 的挂起确认，而不是投给指针指向的 B
    await im_service.handle_inbound(app.state, hub, mgr, _dm_msg("同意", "om_dm_yes"))
    assert await _wait_for(lambda: any("A写完了" in s[1] for s in _dm_sends(adapter)))
    async with sf() as s:
        b_user_msgs = (await s.execute(text(
            "SELECT content FROM message WHERE session_id=:i AND role='user'"),
            {"i": b_sid})).scalars().all()
    assert not any("同意" in (c or "") for c in b_user_msgs)
    assert await _last_session_id(sf) == a_sid


async def test_dm_ask_reply_resolves_pending_app_after_pointer_switched(client, tmp_path):
    app = client.app
    a_id, b_id, adapter, mgr = await _setup(client, tmp_path)
    hub = app.state.hub
    sf = app.state.session_factory

    app.state.llm_factory = lambda cfg: ScriptedLLM([done(None, [{"id": "q1", "function": {
        "name": "ask_user", "arguments": json.dumps({
            "question": "用哪种方案？",
            "options": [{"label": "方案A"}, {"label": "方案B"}]})}}]),
        done("按方案A改完了")])
    await im_service.handle_inbound(app.state, hub, mgr, _group_msg("请修复A", "oc_ga", "om_a1"))
    assert await _wait_for(lambda: bool(hub.pending_asks))
    a_sid = await _group_session_id(sf, a_id)
    assert a_sid in hub.pending_asks
    ask_text = [s[1] for s in _dm_sends(adapter) if "需要你回答" in s[1]][-1]
    assert "工单系统" in ask_text

    app.state.llm_factory = lambda cfg: ScriptedLLM([done("B完了")])
    await im_service.handle_inbound(app.state, hub, mgr, _group_msg("改官网文案", "oc_gb", "om_b1"))
    assert await _wait_for(lambda: any("B完了" in s[1] for s in _dm_sends(adapter)))
    b_sid = await _group_session_id(sf, b_id)
    assert await _last_session_id(sf) == b_sid

    await im_service.handle_inbound(app.state, hub, mgr, _dm_msg("方案A", "om_dm_ans"))
    assert await _wait_for(lambda: any("按方案A改完了" in s[1] for s in _dm_sends(adapter)))
    async with sf() as s:
        b_user_msgs = (await s.execute(text(
            "SELECT content FROM message WHERE session_id=:i AND role='user'"),
            {"i": b_sid})).scalars().all()
    assert not any("方案A" in (c or "") for c in b_user_msgs)
    assert await _last_session_id(sf) == a_sid


async def test_dm_multiple_pending_hints_without_guessing(client, tmp_path, monkeypatch):
    app = client.app
    await _enable_write_confirm(monkeypatch)
    a_id, b_id, adapter, mgr = await _setup(client, tmp_path)
    hub = app.state.hub
    sf = app.state.session_factory

    app.state.llm_factory = lambda cfg: ScriptedLLM([
        _write_call("c1", "src/a.py"),
        # 收口补催（ADR-0095）：写过文件且没验过会先被催一轮，剧本要多一轮才收口
        done("src/a.py 已写入，核对一遍改动面"),
        done("A写完了")])
    await im_service.handle_inbound(app.state, hub, mgr, _group_msg("请修复A", "oc_ga", "om_a1"))
    assert await _wait_for(lambda: bool(hub.pending_confirms))

    app.state.llm_factory = lambda cfg: ScriptedLLM([
        _write_call("c2", "src/b.py"),
        # 收口补催（ADR-0095）：同上
        done("src/b.py 已写入，核对一遍改动面"),
        done("B写完了")])
    await im_service.handle_inbound(app.state, hub, mgr, _group_msg("请修复B", "oc_gb", "om_b1"))
    assert await _wait_for(lambda: len(hub.pending_confirms) == 2)
    a_sid = await _group_session_id(sf, a_id)
    b_sid = await _group_session_id(sf, b_id)

    n_before = len(_dm_sends(adapter))
    await im_service.handle_inbound(app.state, hub, mgr, _dm_msg("同意", "om_dm_yes"))
    assert len(hub.pending_confirms) == 2  # 多个挂起不猜：两个都没兑现
    hint = [s[1] for s in _dm_sends(adapter)[n_before:] if "多个" in s[1]]
    assert hint and "工单系统" in hint[-1] and "官网" in hint[-1]

    # 清理：分别兑现，等两个 run 收口
    await hub.resolve_confirm(a_sid, True)
    await hub.resolve_confirm(b_sid, True)
    assert await _wait_for(lambda: any("A写完了" in s[1] for s in _dm_sends(adapter)))
    assert await _wait_for(lambda: any("B写完了" in s[1] for s in _dm_sends(adapter)))
