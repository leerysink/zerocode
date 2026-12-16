"""票 003：绑定码私聊绑定（/api/im/bind-code、/api/im/bindings、私聊兑换）。"""
from sqlalchemy import text

from app.im import service as im_service
from app.im.protocol import InboundMessage

CHANNELS_ORDER = ["feishu", "dingtalk", "wecom"]


class FakeAdapter:
    channel = "feishu"

    def __init__(self):
        self.sent = []

    async def send_text(self, chat_id, text, *, chat_type="group", quote_msg_id=None):
        self.sent.append((chat_id, text, chat_type))


class FakeManager:
    def __init__(self, adapter):
        self._adapter = adapter

    def adapter_of(self, channel):
        return self._adapter if self._adapter and self._adapter.channel == channel else None


async def _dm(client, adapter, text_, sender="ou_owner"):
    msg = InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                         sender_id=sender, text=text_)
    await im_service.handle_inbound(
        client.app.state, client.app.state.hub, FakeManager(adapter), msg)


async def _bindings(sf, channel="feishu"):
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT actor_id, im_user_id FROM im_user_binding WHERE channel=:c"),
            {"c": channel})).all()
    return [(r[0], r[1]) for r in rows]


async def test_bind_code_flow(client):
    r = await client.get("/api/im/bindings")
    assert r.status_code == 200
    assert [c["channel"] for c in r.json()["channels"]] == CHANNELS_ORDER
    assert all(c["bound"] is False for c in r.json()["channels"])

    code = (await client.post("/api/im/bind-code")).json()["code"]
    assert isinstance(code, str) and len(code) == 8

    adapter = FakeAdapter()
    await _dm(client, adapter, f"绑定 {code}")
    assert "绑定成功" in adapter.sent[-1][1]

    rows = await _bindings(client.app.state.session_factory)
    assert len(rows) == 1 and rows[0][1] == "ou_owner"

    channels = (await client.get("/api/im/bindings")).json()["channels"]
    assert [c["bound"] for c in channels] == [True, False, False]

    # 同码再用（另一 IM 用户）：已使用，不产生第二个绑定
    adapter2 = FakeAdapter()
    await _dm(client, adapter2, f"绑定 {code}", sender="ou_other")
    assert "已使用" in adapter2.sent[-1][1]
    assert len(await _bindings(client.app.state.session_factory)) == 1

    # 已绑定私聊普通文本 → 指引（非绑定码处理）
    await _dm(client, adapter, "在吗")
    assert "群里" in adapter.sent[-1][1]


async def test_bind_code_invalid_and_expired(client):
    adapter = FakeAdapter()
    await _dm(client, adapter, "绑定 NOPE1234")
    assert "无效" in adapter.sent[-1][1]

    sf = client.app.state.session_factory
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO im_bind_code (code, actor_id, expires_at) "
            "SELECT 'EXPIRED1', id, now() - interval '1 minute' FROM actor ORDER BY id LIMIT 1"))
        await s.commit()
    adapter2 = FakeAdapter()
    await _dm(client, adapter2, "绑定 EXPIRED1")
    assert "过期" in adapter2.sent[-1][1]
    assert await _bindings(sf) == []


async def test_rebind_replaces_old_binding(two_auth_clients):
    alice, bob = two_auth_clients
    sf = alice.app.state.session_factory
    # alice 绑定 ou_A
    c1 = (await alice.post("/api/im/bind-code")).json()["code"]
    a1 = FakeAdapter()
    await _dm(alice, a1, f"绑定 {c1}", sender="ou_A")
    assert "绑定成功" in a1.sent[-1][1]
    # bob 用同一 IM 用户 ou_A 绑定 → 替换 alice 的旧绑定
    c2 = (await bob.post("/api/im/bind-code")).json()["code"]
    a2 = FakeAdapter()
    await _dm(bob, a2, f"绑定 {c2}", sender="ou_A")
    assert "绑定成功" in a2.sent[-1][1]
    rows = await _bindings(sf)
    assert len(rows) == 1 and rows[0][1] == "ou_A"
    # 旧账号 alice 看到未绑定，bob 看到已绑定
    assert all(c["bound"] is False for c in (await alice.get("/api/im/bindings")).json()["channels"])
    assert (await bob.get("/api/im/bindings")).json()["channels"][0]["bound"] is True
