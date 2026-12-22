"""企业微信适配器（规格 2026-12-16 US-27）：智能机器人长连接（官方仅内部群）。

- `normalize_inbound`：把 aibot_msg_callback 帧归一成 InboundMessage（纯函数，测试靶心）；
- `send_text`：在长连接上发 `aibot_send_msg` 帧（主动推送形态；真实租户待实测，见规格 §7）；
- `start`：WebSocket 连接 wss://openws.work.weixin.qq.com，`aibot_subscribe` 订阅 + 30s ping；
- `fetch_recent_messages`：智能机器人无群历史读取接口 → 恒返回空（降级）。
"""
import asyncio
import json
import logging
import re
import time
import uuid

import httpx

from app.im.protocol import InboundMessage

logger = logging.getLogger(__name__)

WSS_URL = "wss://openws.work.weixin.qq.com"
_LEADING_MENTIONS_RE = re.compile(r"^(\s*@\S+)+\s*")


def _parse_wc_attachments(obj: dict) -> list[dict]:
    """企微智能机器人消息体（或引用块）附件元数据：image/file/mixed 内嵌。只归一，不下载。"""
    if not isinstance(obj, dict):
        return []
    out: list[dict] = []

    def _add(kind: str, item):
        if not isinstance(item, dict):
            return
        src = {k: item.get(k) for k in ("url", "aeskey", "media_id") if item.get(k) is not None}
        if not src:
            return
        name = str(item.get("filename") or item.get("file_name")
                   or ("图片" if kind == "image" else "文件"))
        fs = item.get("filesize")
        out.append({"kind": kind, "name": name,
                    "size": fs if isinstance(fs, int) else None, "source": src})

    mt = str(obj.get("msgtype") or "")
    if mt == "image":
        _add("image", obj.get("image"))
    elif mt == "file":
        _add("file", obj.get("file"))
    elif mt == "mixed":
        mixed = obj.get("mixed") if isinstance(obj.get("mixed"), dict) else {}
        for it in (mixed.get("msg_item") or []):
            if not isinstance(it, dict):
                continue
            if it.get("msgtype") == "image":
                _add("image", it.get("image"))
            elif it.get("msgtype") == "file":
                _add("file", it.get("file"))
    return out


def _mixed_text(obj: dict) -> str:
    mixed = obj.get("mixed") if isinstance(obj.get("mixed"), dict) else {}
    parts = []
    for it in (mixed.get("msg_item") or []):
        if isinstance(it, dict) and it.get("msgtype") == "text":
            t = it.get("text") if isinstance(it.get("text"), dict) else {}
            c = str(t.get("content") or "").strip()
            if c:
                parts.append(c)
    return " ".join(parts)


def normalize_inbound(raw: dict) -> InboundMessage | None:
    """把企微智能机器人回调帧归一成 InboundMessage；非消息回调回 None。"""
    if not isinstance(raw, dict):
        return None
    cmd = raw.get("cmd")
    if cmd and cmd != "aibot_msg_callback":
        return None
    body = raw.get("body") if isinstance(raw.get("body"), dict) else raw
    if not isinstance(body, dict):
        return None
    sender = body.get("from") if isinstance(body.get("from"), dict) else {}
    sender_id = str(sender.get("userid") or "")
    chat_id = str(body.get("chatid") or "")
    chat_type_raw = str(body.get("chattype") or "")
    chat_type = "single" if chat_type_raw == "single" else "group"
    if chat_type == "single" and not chat_id:
        # 官方文档提示单聊可能没有 chatid：用 p2p:<userid> 补一个稳定编号
        chat_id = f"p2p:{sender_id}"
    if not chat_id or not sender_id:
        return None
    text_obj = body.get("text") if isinstance(body.get("text"), dict) else {}
    text = _LEADING_MENTIONS_RE.sub("", str(text_obj.get("content") or "")).strip()
    if not text and str(body.get("msgtype") or "") == "mixed":
        text = _LEADING_MENTIONS_RE.sub("", _mixed_text(body)).strip()
    msg_id = str(body.get("msgid") or "")
    quote = body.get("quote") if isinstance(body.get("quote"), dict) else {}
    quoted_msg_id = str(quote.get("msgid") or "")
    quoted_text = ""
    if quote:
        qtext = quote.get("text") if isinstance(quote.get("text"), dict) else {}
        quoted_text = str(qtext.get("content") or "").strip()
    return InboundMessage(
        channel="wecom", chat_id=chat_id, chat_type=chat_type,
        sender_id=sender_id, text=text, msg_id=msg_id,
        quoted_msg_id=quoted_msg_id, quoted_text=quoted_text,
        mention_bot=True,
        attachments=_parse_wc_attachments(body),
        quoted_attachments=_parse_wc_attachments(quote),
    )


class WecomAdapter:
    channel = "wecom"

    def __init__(self, client_id: str, secret: str, *, ws_url: str = WSS_URL,
                 http_client: httpx.AsyncClient | None = None):
        self.client_id = client_id   # 智能机器人 BotID
        self.secret = secret
        self.ws_url = ws_url
        self._http = http_client
        self._ws = None
        self._task = None
        self._closing = False
        self._subscribe_req_id = None
        # 回复窗口：aibot_respond_msg 需透传回调 req_id（24h 内有效）；过期改走 aibot_send_msg 推送
        self._reply_req_by_chat = {}   # 群 chatid -> (req_id, ts)
        self._reply_req_by_user = {}   # 单聊 userid -> (req_id, ts)

    @staticmethod
    def _req_id() -> str:
        return uuid.uuid4().hex

    async def start(self, on_message) -> None:
        self._closing = False
        self._task = asyncio.create_task(self._run(on_message))

    async def _run(self, on_message) -> None:
        import websockets
        while not self._closing:
            try:
                async with websockets.connect(self.ws_url) as ws:
                    self._ws = ws
                    req_id = self._req_id()
                    self._subscribe_req_id = req_id
                    await ws.send(json.dumps({
                        "cmd": "aibot_subscribe",
                        "headers": {"req_id": req_id},
                        "body": {"bot_id": self.client_id, "secret": self.secret},
                    }, ensure_ascii=False))
                    ping = asyncio.create_task(self._ping_loop(ws))
                    try:
                        async for raw in ws:
                            await self._handle_frame(on_message, raw)
                    finally:
                        ping.cancel()
                        self._ws = None
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("企微长连接断开/失败，5 秒后重连", exc_info=True)
                self._ws = None
                await asyncio.sleep(5)

    async def _ping_loop(self, ws) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await ws.send(json.dumps({"cmd": "ping", "headers": {"req_id": self._req_id()}}))
            except Exception:
                return

    async def _handle_frame(self, on_message, raw) -> None:
        try:
            frame = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            if not isinstance(frame, dict):
                return
            cmd = str(frame.get("cmd") or "")
            headers = frame.get("headers") if isinstance(frame.get("headers"), dict) else {}
            req_id = str(headers.get("req_id") or "")
            if not cmd and "errcode" in frame:
                # 订阅/命令应答：订阅成功记日志；其余命令失败记告警（便于现场核对帧格式）
                if req_id and req_id == self._subscribe_req_id:
                    errcode = frame.get("errcode")
                    if errcode not in (0, None):
                        raise RuntimeError(
                            f"企微长连接订阅失败: errcode={errcode} errmsg={frame.get('errmsg')}")
                    logger.info("企微长连接订阅成功 bot_id=%s", self.client_id)
                elif frame.get("errcode") not in (0, None):
                    logger.warning("企微长连接命令失败 req_id=%s errcode=%s errmsg=%s",
                                   req_id, frame.get("errcode"), frame.get("errmsg"))
                return
            if req_id:
                body = frame.get("body") if isinstance(frame.get("body"), dict) else {}
                if str(body.get("chattype") or "") == "single":
                    sender = body.get("from") if isinstance(body.get("from"), dict) else {}
                    uid = str(sender.get("userid") or "")
                    if uid:
                        self._reply_req_by_user[uid] = (req_id, time.time())
                else:
                    cid = str(body.get("chatid") or "")
                    if cid:
                        self._reply_req_by_chat[cid] = (req_id, time.time())
            msg = normalize_inbound(frame)
            if msg is not None:
                await on_message(msg)
            elif cmd and cmd != "aibot_msg_callback":
                logger.info("企微长连接收到非消息帧 cmd=%s", cmd)
        except RuntimeError:
            raise
        except Exception:
            logger.exception("企微入站消息处理失败")

    def _reply_req(self, key: str, store: dict, *, max_age_s: float = 23 * 3600):
        rec = store.get(key)
        if not rec:
            return ""
        req_id, ts = rec
        return req_id if time.time() - ts <= max_age_s else ""

    async def send_text(self, chat_id: str, text: str, *, chat_type: str = "group",
                        quote_msg_id: str | None = None) -> None:
        """有 24h 内回调 req_id 时走 aibot_respond_msg（流式帧 finish=true 一次成型）；
        否则走 aibot_send_msg 主动推送（单聊 chatid 填 userid，群聊填群 chatid，markdown）。"""
        ws = self._ws
        if ws is None:
            logger.warning("企微长连接未建立，跳过发送 chat=%s", chat_id)
            return
        if chat_type == "single":
            uid = chat_id[4:] if chat_id.startswith("p2p:") else chat_id
            req = self._reply_req(uid, self._reply_req_by_user)
            if req:
                frame = {
                    "cmd": "aibot_respond_msg",
                    "headers": {"req_id": req},
                    "body": {"msgtype": "stream",
                             "stream": {"id": uuid.uuid4().hex, "finish": True, "content": text}},
                }
            else:
                frame = {
                    "cmd": "aibot_send_msg",
                    "headers": {"req_id": self._req_id()},
                    "body": {"chatid": uid, "chat_type": 1, "msgtype": "markdown",
                             "markdown": {"content": text}},
                }
        else:
            req = self._reply_req(chat_id, self._reply_req_by_chat)
            if req:
                frame = {
                    "cmd": "aibot_respond_msg",
                    "headers": {"req_id": req},
                    "body": {"msgtype": "stream",
                             "stream": {"id": uuid.uuid4().hex, "finish": True, "content": text}},
                }
            else:
                frame = {
                    "cmd": "aibot_send_msg",
                    "headers": {"req_id": self._req_id()},
                    "body": {"chatid": chat_id, "chat_type": 2, "msgtype": "markdown",
                             "markdown": {"content": text}},
                }
        try:
            await ws.send(json.dumps(frame, ensure_ascii=False))
            logger.info("企微长连接已发送消息 cmd=%s chat_id=%s", frame["cmd"], chat_id)
        except Exception:
            logger.warning("企微发送消息失败 chat=%s", chat_id, exc_info=True)

    async def fetch_recent_messages(self, chat_id: str, limit: int) -> list[dict]:
        return []  # 智能机器人无群历史读取接口：降级为空

    async def fetch_quoted_attachments(self, msg_id: str) -> list[dict]:
        return []  # 智能机器人无消息回查接口：引用附件已在入站 quote 块尽力解析（能力缺失降级）

    async def download_attachment(self, att: dict, *, max_bytes: int | None = None) -> bytes | None:
        """按元数据里的直链下载字节；只有 aeskey/media_id 的加密形态本期不支持 → None 降级。"""
        source = att.get("source") if isinstance(att, dict) else None
        if not isinstance(source, dict):
            return None
        url = source.get("url")
        if not url:
            return None
        try:
            if self._http is not None:
                r = await self._http.get(url)
            else:
                async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
                    r = await c.get(url)
            if r.status_code != 200:
                return None
            blob = r.content
            if max_bytes is not None and len(blob) > max_bytes:
                return None
            return blob
        except Exception:
            logger.info("企微附件下载失败", exc_info=True)
            return None

    async def close(self) -> None:
        self._closing = True
        if self._task is not None:
            self._task.cancel()
            self._task = None
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
