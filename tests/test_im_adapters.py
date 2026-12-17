"""票 006/007：钉钉 / 企微适配器（normalize 纯函数 + 发送桩 + 去重 + 核心路由复用）。"""
import asyncio
import json
from types import SimpleNamespace

import httpx
from sqlalchemy import text

from app.agent.llm import ScriptedLLM
from app.im import service as im_service
from app.im.dingtalk import DingtalkAdapter, normalize_inbound as dt_normalize
from app.im.manager import ChannelManager
from app.im.wecom import WecomAdapter, normalize_inbound as wc_normalize
from app.im.protocol import InboundMessage


# ---------- 钉钉 normalize ----------

DT_GROUP_EVENT = {
    "specVersion": "1.0", "type": "event",
    "headers": {"eventType": "robot.message.receive", "topic": "/v1.0/im/bot/messages/get"},
    "data": {
        "msgId": "msg_dt_1", "msgtype": "text",
        "text": {"content": "@机器人 帮我看下导出报错"},
        "conversationId": "cid_group_1", "conversationType": "2",
        "conversationTitle": "客户群",
        "senderStaffId": "staff_owner", "senderNick": "李工",
        "isInAtList": True, "robotCode": "dingabc",
    },
}


def test_dingtalk_normalize_group():
    msg = dt_normalize(DT_GROUP_EVENT)
    assert msg is not None
    assert (msg.channel, msg.chat_id, msg.chat_type) == ("dingtalk", "cid_group_1", "group")
    assert msg.sender_id == "staff_owner"
    assert msg.text == "帮我看下导出报错"
    assert msg.msg_id == "msg_dt_1" and msg.mention_bot is True
    # 扁平化（无 data 信封）同样可解析
    assert dt_normalize(DT_GROUP_EVENT["data"]).text == "帮我看下导出报错"


def test_dingtalk_normalize_single_and_not_at():
    single = {"data": {"msgId": "m1", "text": {"content": "你好"}, "conversationId": "cid_dm",
                       "conversationType": "1", "senderStaffId": "staff_1"}}
    msg = dt_normalize(single)
    assert msg.chat_type == "single" and msg.mention_bot is True and msg.text == "你好"

    not_at = {"data": {"msgId": "m2", "text": {"content": "闲聊"}, "conversationId": "cid_g",
                       "conversationType": "2", "senderStaffId": "s", "isInAtList": False}}
    assert dt_normalize(not_at).mention_bot is False
    assert dt_normalize({"text": {"content": "无会话"}}) is None


# ---------- 企微 normalize ----------

WC_FRAME = {
    "cmd": "aibot_msg_callback",
    "headers": {"req_id": "r1"},
    "body": {"msgid": "wc_msg_1", "aibotid": "aib1", "chatid": "wc_group_1",
             "chattype": "group", "from": {"userid": "u_owner"},
             "msgtype": "text", "text": {"content": "@RobotA hello robot"}},
}


def test_wecom_normalize_group_and_single():
    msg = wc_normalize(WC_FRAME)
    assert msg is not None
    assert (msg.channel, msg.chat_id, msg.chat_type) == ("wecom", "wc_group_1", "group")
    assert msg.sender_id == "u_owner" and msg.text == "hello robot"
    assert msg.msg_id == "wc_msg_1"

    single = {"cmd": "aibot_msg_callback",
              "body": {"msgid": "wc_m2", "chattype": "single", "from": {"userid": "u_x"},
                       "msgtype": "text", "text": {"content": "在吗"}}}
    msg2 = wc_normalize(single)
    assert msg2.chat_type == "single" and msg2.chat_id == "p2p:u_x" and msg2.text == "在吗"
    # 非消息回调 / 缺字段 → None
    assert wc_normalize({"cmd": "aibot_event_callback", "body": {}}) is None
    assert wc_normalize({"cmd": "aibot_msg_callback", "body": {}}) is None


# ---------- 发送（桩） ----------

async def test_dingtalk_send_text_via_openapi():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, dict(request.headers), json.loads(request.content.decode())))
        if request.url.path.endswith("/oauth2/accessToken"):
            return httpx.Response(200, json={"accessToken": "dt-token", "expireIn": 7200})
        return httpx.Response(200, json={"processQueryKey": "ok"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = DingtalkAdapter("ding_client", "ding_secret", http_client=http)
    await adapter.send_text("cid_group_1", "群消息")
    await adapter.send_text("staff_owner", "私聊消息", chat_type="single")
    await http.aclose()

    paths = [c[0] for c in calls]
    assert "/v1.0/oauth2/accessToken" in paths
    group_call = next(c for c in calls if c[0].endswith("/robot/groupMessages/send"))
    assert group_call[2]["openConversationId"] == "cid_group_1"
    assert group_call[2]["robotCode"] == "ding_client"
    assert json.loads(group_call[2]["msgParam"])["content"] == "群消息"
    assert group_call[1].get("x-acs-dingtalk-access-token") == "dt-token"
    single_call = next(c for c in calls if c[0].endswith("/robot/oToMessages/batchSend"))
    assert single_call[2]["userIds"] == ["staff_owner"]
    assert json.loads(single_call[2]["msgParam"])["content"] == "私聊消息"
    assert await adapter.fetch_recent_messages("cid_group_1", 5) == []


async def test_wecom_send_text_over_long_connection():
    sent = []

    class FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

    adapter = WecomAdapter("bot_id", "bot_secret")
    adapter._ws = FakeWS()
    # 1) 无回调用例：aibot_send_msg 主动推送（群 chat_type=2 / 单聊 chat_type=1、chatid=userid、markdown）
    await adapter.send_text("wc_group_1", "你好企微")
    assert sent[-1]["cmd"] == "aibot_send_msg"
    assert sent[-1]["body"]["chatid"] == "wc_group_1"
    assert sent[-1]["body"]["chat_type"] == 2 and sent[-1]["body"]["msgtype"] == "markdown"
    assert sent[-1]["body"]["markdown"]["content"] == "你好企微"
    await adapter.send_text("p2p:u_owner", "私聊推送", chat_type="single")
    assert sent[-1]["body"]["chatid"] == "u_owner" and sent[-1]["body"]["chat_type"] == 1
    assert await adapter.fetch_recent_messages("wc_group_1", 5) == []

    # 2) 收到回调后：用回调 req_id 走 aibot_respond_msg（流式帧 finish=true 一次成型）
    seen = []

    async def on_message(m):
        seen.append(m)

    await adapter._handle_frame(on_message, json.dumps(WC_FRAME))
    assert len(seen) == 1 and seen[0].chat_id == "wc_group_1"
    req_id = WC_FRAME["headers"]["req_id"]
    await adapter.send_text("wc_group_1", "回你", chat_type="group")
    assert sent[-1]["cmd"] == "aibot_respond_msg" and sent[-1]["headers"]["req_id"] == req_id
    st = sent[-1]["body"]["stream"]
    assert st["content"] == "回你" and st["finish"] is True and st["id"]

    # 单聊回调（无 chatid → p2p:<userid>）的 req_id 按 userid 记
    single = {"cmd": "aibot_msg_callback", "headers": {"req_id": "rs1"},
              "body": {"msgid": "m3", "chattype": "single", "from": {"userid": "u_x"},
                       "msgtype": "text", "text": {"content": "在吗"}}}
    await adapter._handle_frame(on_message, json.dumps(single))
    await adapter.send_text("p2p:u_x", "单聊回复", chat_type="single")
    assert sent[-1]["cmd"] == "aibot_respond_msg" and sent[-1]["headers"]["req_id"] == "rs1"

    # 3) 未连接时不抛（记警告跳过）
    adapter2 = WecomAdapter("bot_id", "bot_secret")
    await adapter2.send_text("wc_group_1", "没人收")


# ---------- 去重（US-28） ----------

async def test_manager_dispatch_dedupes_by_msg_id(monkeypatch):
    calls = []

    async def fake_handle(app_state, hub, manager, msg):
        calls.append(msg.msg_id)

    monkeypatch.setattr(im_service, "handle_inbound", fake_handle)
    state = SimpleNamespace(session_factory=None, hub=None)
    mgr = ChannelManager(state)
    msg = InboundMessage(channel="feishu", chat_id="oc", chat_type="group",
                         sender_id="ou", text="hi", msg_id="m-1")
    await mgr._dispatch(msg)
    await mgr._dispatch(msg)  # 重复回调：不再投递
    await mgr._dispatch(InboundMessage(channel="feishu", chat_id="oc", chat_type="group",
                                       sender_id="ou", text="hi2", msg_id="m-2"))
    assert calls == ["m-1", "m-2"]


# ---------- 核心路由复用（钉钉 / 企微 形状走同一 004 主链路） ----------

class FakeAdapter:
    def __init__(self, channel):
        self.channel = channel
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


async def _wait_for(predicate, timeout=8.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.03)
    return False


async def test_channel_shaped_messages_reuse_dispatch_pipeline(client, tmp_path):
    app = client.app
    sf = app.state.session_factory
    async with sf() as s:
        actor_id = (await s.execute(text("SELECT id FROM actor ORDER BY id LIMIT 1"))).scalar()
        wid = (await s.execute(text(
            "INSERT INTO workspace (name, root_path, owner_user_id) VALUES ('imch', :p, :o) RETURNING id"),
            {"p": str(tmp_path / "imch"), "o": actor_id})).scalar()
        aid = (await s.execute(text(
            "INSERT INTO app_project (workspace_id, name, slug, scale, stack, prod_port, dev_port, owner_user_id) "
            "VALUES (:w, 'IM 渠道', 'imch', 'small', 'vue3-fastapi', 19041, 19042, :o) RETURNING id"),
            {"w": wid, "o": actor_id})).scalar()
        await s.execute(text(
            "INSERT INTO im_user_binding (channel, im_user_id, actor_id, dm_chat_id) "
            "VALUES ('dingtalk', 'staff_owner', :a, 'staff_owner'), "
            "       ('wecom', 'u_owner', :a, 'p2p:u_owner')"), {"a": actor_id})
        await s.execute(text(
            "INSERT INTO im_group_binding (channel, chat_id, app_id) VALUES "
            "('dingtalk', 'cid_group_1', :a), ('wecom', 'wc_group_1', :a)"), {"a": aid})
        await s.commit()

    # 钉钉形状（normalize 输出）→ 主链路
    dt_adapter = FakeAdapter("dingtalk")
    app.state.llm_factory = lambda cfg: ScriptedLLM([[
        {"type": "done", "message": {"role": "assistant", "content": "钉钉渠道处理好了",
                                     "tool_calls": None}}]])
    await im_service.handle_inbound(
        app.state, app.state.hub, FakeManager(dt_adapter), dt_normalize(DT_GROUP_EVENT))
    assert await _wait_for(lambda: any("任务完成" in s[1] for s in dt_adapter.sent))
    assert any(s[0] == "staff_owner" and s[2] == "single" and "钉钉渠道处理好了" in s[1]
               for s in dt_adapter.sent)

    # 企微形状 → 主链路
    wc_adapter = FakeAdapter("wecom")
    app.state.llm_factory = lambda cfg: ScriptedLLM([[
        {"type": "done", "message": {"role": "assistant", "content": "企微渠道处理好了",
                                     "tool_calls": None}}]])
    await im_service.handle_inbound(
        app.state, app.state.hub, FakeManager(wc_adapter), wc_normalize(WC_FRAME))
    assert await _wait_for(lambda: any("任务完成" in s[1] for s in wc_adapter.sent))
    assert any(s[0] == "p2p:u_owner" and s[2] == "single" and "企微渠道处理好了" in s[1]
               for s in wc_adapter.sent)
