"""群附件入站（ADR-0094，规格 2026-12-22 US-07）：三家适配器归一/引用/下载桩。"""
import json

import httpx

from app.im.dingtalk import DingtalkAdapter, normalize_inbound as dt_normalize
from app.im.wecom import WecomAdapter, normalize_inbound as wc_normalize


# ---------- 飞书 ----------

def test_feishu_normalize_attachments_file_and_post():
    from app.im.feishu import normalize_inbound as fs_normalize

    file_evt = {"header": {"event_type": "im.message.receive_v1"},
                "event": {"sender": {"sender_type": "user", "sender_id": {"open_id": "ou_a"}},
                          "message": {"chat_id": "oc_g", "chat_type": "group", "message_id": "om_f1",
                                      "message_type": "file",
                                      "content": json.dumps({"file_key": "fk1",
                                                             "file_name": "导入数据.xlsx"}),
                                      "mentions": [{"key": "@_user_1"}]}}}
    msg = fs_normalize(file_evt)
    assert len(msg.attachments) == 1
    a = msg.attachments[0]
    assert a["kind"] == "file" and a["name"] == "导入数据.xlsx"
    assert a["source"]["file_key"] == "fk1" and a["source"]["message_id"] == "om_f1"

    post_evt = {"header": {"event_type": "im.message.receive_v1"},
                "event": {"sender": {"sender_type": "user", "sender_id": {"open_id": "ou_a"}},
                          "message": {"chat_id": "oc_g", "chat_type": "group", "message_id": "om_p1",
                                      "message_type": "post",
                                      "content": json.dumps({"content": [[
                                          {"tag": "text", "text": "看图"},
                                          {"tag": "img", "image_key": "img_k1"}]]}),
                                      "mentions": [{"key": "@_user_1"}]}}}
    msg2 = fs_normalize(post_evt)
    assert msg2.attachments and msg2.attachments[0]["kind"] == "image"
    assert msg2.attachments[0]["source"]["file_key"] == "img_k1"
    assert "看图" in msg2.text


async def test_feishu_quoted_attachments_and_download_via_stub():
    from app.im.feishu import FeishuAdapter

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-ok", "expire": 7200})
        if path == "/open-apis/im/v1/messages/om_q":
            return httpx.Response(200, json={"code": 0, "data": {"items": [
                {"msg_type": "file",
                 "body": {"content": json.dumps({"file_key": "fkq", "file_name": "引用.xlsx"})}}]}})
        if path == "/open-apis/im/v1/messages/om_q/resources/fkq":
            assert request.url.params.get("type") == "file"
            return httpx.Response(200, content=b"QUOTEDBYTES")
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = FeishuAdapter("cid", "sec", http_client=http)
    q = await adapter.fetch_quoted_attachments("om_q")
    assert len(q) == 1 and q[0]["kind"] == "file" and q[0]["name"] == "引用.xlsx"
    att = {"kind": "file", "name": "引用.xlsx",
           "source": {"file_key": "fkq", "message_id": "om_q", "resource_type": "file"}}
    assert await adapter.download_attachment(att) == b"QUOTEDBYTES"
    assert await adapter.download_attachment(att, max_bytes=3) is None
    assert await adapter.fetch_quoted_attachments("om_missing") == []
    assert await adapter.download_attachment(
        {"source": {"file_key": "nope", "message_id": "om_q"}}) is None
    await http.aclose()


# ---------- 钉钉 ----------

def test_dingtalk_normalize_attachments_and_quote():
    dt_file = {"data": {"msgId": "m_f", "msgtype": "file",
                        "content": {"downloadCode": "dc1", "fileName": "数据.xlsx"},
                        "conversationId": "cid", "conversationType": "2",
                        "senderStaffId": "s", "isInAtList": True, "robotCode": "dingabc"}}
    msg = dt_normalize(dt_file)
    assert len(msg.attachments) == 1 and msg.attachments[0]["kind"] == "file"
    assert msg.attachments[0]["name"] == "数据.xlsx"
    assert msg.attachments[0]["source"]["download_code"] == "dc1"

    dt_pic = {"data": {"msgId": "m_p", "msgtype": "picture",
                       "content": {"downloadCode": "dc2"},
                       "conversationId": "cid", "conversationType": "2", "senderStaffId": "s"}}
    assert dt_normalize(dt_pic).attachments[0]["kind"] == "image"

    dt_rich = {"data": {"msgId": "m_r", "msgtype": "richText",
                        "content": {"richText": [{"text": "看"},
                                                 {"type": "picture", "downloadCode": "dc3"}]},
                        "conversationId": "cid", "conversationType": "2", "senderStaffId": "s"}}
    rmsg = dt_normalize(dt_rich)
    assert len(rmsg.attachments) == 1 and rmsg.attachments[0]["source"]["download_code"] == "dc3"

    dt_quote = {"data": {"msgId": "m_q", "msgtype": "text", "text": {"content": "@机器人 看这个"},
                         "conversationId": "cid", "conversationType": "2", "senderStaffId": "s",
                         "originalMsgId": "m_f",
                         "quote": {"msgtype": "file",
                                   "content": json.dumps({"downloadCode": "qdc", "fileName": "引用.xlsx"})}}}
    qmsg = dt_normalize(dt_quote)
    assert len(qmsg.quoted_attachments) == 1
    assert qmsg.quoted_attachments[0]["name"] == "引用.xlsx"
    assert qmsg.quoted_attachments[0]["source"]["download_code"] == "qdc"


async def test_dingtalk_download_attachment_via_stub():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/oauth2/accessToken"):
            return httpx.Response(200, json={"accessToken": "dt-tok", "expireIn": 7200})
        if path == "/v1.0/robot/messageFiles/download":
            return httpx.Response(200, json={"downloadUrl": "https://cdn.test/files/f.xlsx"})
        if path == "/files/f.xlsx":
            return httpx.Response(200, content=b"DTXLSX")
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = DingtalkAdapter("ding_client", "ding_secret", http_client=http)
    att = {"kind": "file", "name": "数据.xlsx", "source": {"download_code": "dc1"}}
    assert await adapter.download_attachment(att) == b"DTXLSX"
    assert await adapter.download_attachment(att, max_bytes=3) is None
    assert await adapter.fetch_quoted_attachments("m_f") == []
    assert await adapter.download_attachment({"source": {}}) is None
    await http.aclose()


# ---------- 企微 ----------

def test_wecom_normalize_attachments_mixed_and_quote():
    wc_file = {"cmd": "aibot_msg_callback",
               "body": {"msgid": "wm1", "chatid": "cg", "chattype": "group",
                        "from": {"userid": "u"}, "msgtype": "file",
                        "file": {"url": "https://files.test/files/a.xlsx", "filename": "数据.xlsx"}}}
    msg = wc_normalize(wc_file)
    assert len(msg.attachments) == 1 and msg.attachments[0]["kind"] == "file"
    assert msg.attachments[0]["name"] == "数据.xlsx"
    assert msg.attachments[0]["source"]["url"].endswith("a.xlsx")

    wc_img = {"cmd": "aibot_msg_callback",
              "body": {"msgid": "wm2", "chatid": "cg", "chattype": "group",
                       "from": {"userid": "u"}, "msgtype": "image",
                       "image": {"url": "https://files.test/files/a.png"}}}
    assert wc_normalize(wc_img).attachments[0]["kind"] == "image"

    wc_mixed = {"cmd": "aibot_msg_callback",
                "body": {"msgid": "wm3", "chatid": "cg", "chattype": "group",
                         "from": {"userid": "u"}, "msgtype": "mixed",
                         "mixed": {"msg_item": [
                             {"msgtype": "text", "text": {"content": "@RobotA 看这个"}},
                             {"msgtype": "image", "image": {"url": "https://files.test/files/b.png"}}]}}}
    mmsg = wc_normalize(wc_mixed)
    assert len(mmsg.attachments) == 1 and mmsg.attachments[0]["kind"] == "image"
    assert "看这个" in mmsg.text

    wc_quote = {"cmd": "aibot_msg_callback",
                "body": {"msgid": "wm4", "chatid": "cg", "chattype": "group",
                         "from": {"userid": "u"}, "msgtype": "text",
                         "text": {"content": "引用看下"},
                         "quote": {"msgtype": "file",
                                   "file": {"url": "https://files.test/files/q.xlsx",
                                            "filename": "引用.xlsx"}}}}
    qmsg = wc_normalize(wc_quote)
    assert len(qmsg.quoted_attachments) == 1
    assert qmsg.quoted_attachments[0]["name"] == "引用.xlsx"


async def test_wecom_download_attachment_via_url_stub():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/files/a.xlsx":
            return httpx.Response(200, content=b"WXLSX")
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = WecomAdapter("bot_id", "bot_secret", http_client=http)
    att = {"kind": "file", "name": "数据.xlsx",
           "source": {"url": "https://files.test/files/a.xlsx"}}
    assert await adapter.download_attachment(att) == b"WXLSX"
    assert await adapter.download_attachment(att, max_bytes=3) is None
    assert await adapter.download_attachment({"source": {}}) is None
    assert await adapter.fetch_quoted_attachments("wm1") == []
    await http.aclose()
