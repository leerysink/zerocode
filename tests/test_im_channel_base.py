"""票 002：IM 渠道底座（四表 / 渠道凭据 / 治理台配置 API / 渠道管理器 / 飞书适配器）。

- 渠道凭据走 imcred.<channel>.prod，不外显；
- 渠道默认关闭 → 启动与 reload 均不建连；
- 飞书 normalize 纯函数夹具 + OpenAPI 发送/拉历史桩；
- 未绑定私聊回提示、未绑定群 @ 引用回复群 ID（2026-12-17 修订：原静默）。
"""
import json

import httpx
import pytest

from app.im import service as im_service
from app.im.feishu import FeishuAdapter, normalize_inbound
from app.im.protocol import InboundMessage


# ---------- 渠道配置 API ----------

async def test_im_channels_admin_only(two_auth_clients):
    alice, bob = two_auth_clients
    assert (await bob.get("/api/admin/im-channels")).status_code == 403
    assert (await bob.put("/api/admin/im-channels/feishu",
                          json={"enabled": True, "client_id": "cli_x"})).status_code == 403
    r = await alice.get("/api/admin/im-channels")
    assert r.status_code == 200
    chans = r.json()["channels"]
    assert [c["channel"] for c in chans] == ["feishu", "dingtalk", "wecom"]
    assert all(c["enabled"] is False and c["secret_set"] is False for c in chans)


async def test_im_channel_secret_write_only_and_not_leaked(client):
    r = await client.put("/api/admin/im-channels/feishu",
                         json={"enabled": True, "client_id": "cli_123", "secret": "s3cret-value"})
    assert r.status_code == 200
    data = r.json()
    assert data["enabled"] is True and data["client_id"] == "cli_123"
    assert data["secret_set"] is True
    assert "s3cret-value" not in r.text and "secret" not in data

    # 留空/缺省 secret = 不改已登记凭据
    r2 = await client.put("/api/admin/im-channels/feishu",
                          json={"enabled": True, "client_id": "cli_123"})
    assert r2.status_code == 200 and r2.json()["secret_set"] is True

    # 渠道凭据不进任何配置读取面（imcred.*）
    for url in ("/api/config", "/api/admin/config"):
        body = (await client.get(url)).text
        assert "imcred" not in body and "s3cret-value" not in body
    # 未知渠道 404
    assert (await client.put("/api/admin/im-channels/unknown",
                             json={"enabled": True})).status_code == 404


# ---------- 渠道管理器 ----------

class FakeAdapter:
    def __init__(self, channel, client_id, secret):
        self.channel = channel
        self.client_id = client_id
        self.secret = secret
        self.started = False
        self.closed = False
        self.sent = []
        self.on_message = None

    async def start(self, on_message):
        self.started = True
        self.on_message = on_message

    async def close(self):
        self.closed = True

    async def send_text(self, chat_id, text, *, chat_type="group", quote_msg_id=None):
        self.sent.append((chat_id, text, chat_type, quote_msg_id))


async def test_manager_default_off_and_reload_connects(client):
    app = client.app
    mgr = app.state.im_manager
    created = []

    def factory(ch, cid, sec):
        a = FakeAdapter(ch, cid, sec)
        created.append(a)
        return a

    mgr.adapter_factory = factory

    # 默认关闭：无任何连接
    await mgr.reload()
    assert created == [] and mgr.adapters == {}

    # 开启（带凭据）→ 建连；凭据缺一不可
    r = await client.put("/api/admin/im-channels/feishu",
                         json={"enabled": True, "client_id": "cli_1", "secret": "sec_1"})
    assert r.status_code == 200
    assert "feishu" in mgr.adapters
    assert created[-1].started and created[-1].client_id == "cli_1" and created[-1].secret == "sec_1"

    # 停用 → 断开并摘除
    await client.put("/api/admin/im-channels/feishu",
                     json={"enabled": False, "client_id": "cli_1"})
    assert mgr.adapters == {} and created[-1].closed is True


async def test_manager_enabled_without_secret_does_not_connect(client):
    app = client.app
    mgr = app.state.im_manager
    created = []
    mgr.adapter_factory = lambda ch, cid, sec: created.append(ch) or FakeAdapter(ch, cid, sec)
    await client.put("/api/admin/im-channels/dingtalk",
                     json={"enabled": True, "client_id": "cli_2"})
    assert created == [] and mgr.adapters == {}


# ---------- 飞书 normalize（纯函数） ----------

def _feishu_event(text="@_user_1 帮我看看导出报错", chat_type="group", msg_type="text",
                  mentions=None, parent_id="", sender_type="user"):
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_owner"}, "sender_type": sender_type},
            "message": {
                "message_id": "om_1", "chat_id": "oc_group", "chat_type": chat_type,
                "message_type": msg_type,
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "mentions": mentions if mentions is not None else [{"key": "@_user_1"}],
                "parent_id": parent_id, "root_id": "",
            },
        },
    }


def test_feishu_normalize_group_mention():
    msg = normalize_inbound(_feishu_event())
    assert msg is not None
    assert (msg.channel, msg.chat_id, msg.chat_type) == ("feishu", "oc_group", "group")
    assert msg.sender_id == "ou_owner"
    assert msg.text == "帮我看看导出报错"
    assert msg.msg_id == "om_1" and msg.mention_bot is True


def test_feishu_normalize_single_chat_and_quote():
    msg = normalize_inbound(_feishu_event(text="你好", chat_type="p2p",
                                          mentions=[], parent_id="om_prev"))
    assert msg is not None and msg.chat_type == "single" and msg.text == "你好"
    assert msg.quoted_msg_id == "om_prev" and msg.mention_bot is True


def test_feishu_normalize_skips_app_and_other_events():
    assert normalize_inbound(_feishu_event(sender_type="app")) is None
    other = _feishu_event()
    other["header"]["event_type"] = "im.chat.member.bot.added_v1"
    assert normalize_inbound(other) is None


# ---------- 飞书适配器 OpenAPI（httpx 桩） ----------

def _feishu_http(handler_calls):
    def handler(request: httpx.Request) -> httpx.Response:
        handler_calls.append((request.method, request.url.path, request))
        if request.url.path.endswith("/auth/v3/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-1", "expire": 7200})
        if request.url.path.endswith("/im/v1/messages") and request.method == "GET":
            return httpx.Response(200, json={"code": 0, "data": {"items": [
                {"message_id": "om_2", "msg_type": "text",
                 "sender": {"id": "ou_a"},
                 "body": {"content": json.dumps({"text": "第二条"})}},
                {"message_id": "om_1", "msg_type": "text",
                 "sender": {"id": "ou_b"},
                 "body": {"content": json.dumps({"text": "第一条"})}},
            ]}})
        return httpx.Response(200, json={"code": 0})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_feishu_send_text_and_fetch_recent():
    calls = []
    http = _feishu_http(calls)
    adapter = FeishuAdapter("cli_1", "sec_1", http_client=http)
    await adapter.send_text("oc_group", "你好", chat_type="group")
    await adapter.send_text("oc_group", "回复你", quote_msg_id="om_1")
    paths = [(m, p) for m, p, _ in calls]
    assert ("POST", "/open-apis/im/v1/messages") in paths
    assert ("POST", "/open-apis/im/v1/messages/om_1/reply") in paths
    post = next(req for m, p, req in calls if p.endswith("/im/v1/messages"))
    body = json.loads(post.content.decode("utf-8"))
    assert body["receive_id"] == "oc_group"
    assert json.loads(body["content"])["text"] == "你好"

    recent = await adapter.fetch_recent_messages("oc_group", 5)
    assert [r["text"] for r in recent] == ["第一条", "第二条"]  # 翻回时间正序
    await http.aclose()


class _FakeManager:
    def __init__(self, adapter):
        self._adapter = adapter

    def adapter_of(self, channel):
        return self._adapter if self._adapter and self._adapter.channel == channel else None


async def test_unbound_dm_gets_hint_and_unbound_group_gets_chat_id(client):
    app = client.app
    adapter = FakeAdapter("feishu", "cli", "sec")
    mgr = _FakeManager(adapter)
    dm = InboundMessage(channel="feishu", chat_id="oc_dm", chat_type="single",
                        sender_id="ou_stranger", text="你好")
    await im_service.handle_inbound(app.state, app.state.hub, mgr, dm)
    assert len(adapter.sent) == 1
    chat_id, text, chat_type, _ = adapter.sent[0]
    assert chat_id == "oc_dm" and chat_type == "single" and "未绑定" in text

    grp = InboundMessage(channel="feishu", chat_id="oc_group", chat_type="group",
                         sender_id="ou_stranger", text="在吗", msg_id="om_g1")
    await im_service.handle_inbound(app.state, app.state.hub, mgr, grp)
    assert len(adapter.sent) == 2
    chat_id, text, chat_type, quote = adapter.sent[1]
    assert chat_id == "oc_group" and chat_type == "group" and quote == "om_g1"
    assert "oc_group" in text and "IM 群绑定" in text

    # 非 @ 的未绑定群消息不回复
    await im_service.handle_inbound(app.state, app.state.hub, mgr, InboundMessage(
        channel="feishu", chat_id="oc_group", chat_type="group",
        sender_id="ou_stranger", text="闲聊", mention_bot=False))
    assert len(adapter.sent) == 2
