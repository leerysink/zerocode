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
import uuid

from app.im.protocol import InboundMessage

logger = logging.getLogger(__name__)

WSS_URL = "wss://openws.work.weixin.qq.com"
_LEADING_MENTIONS_RE = re.compile(r"^(\s*@\S+)+\s*")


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
    )


class WecomAdapter:
    channel = "wecom"

    def __init__(self, client_id: str, secret: str, *, ws_url: str = WSS_URL):
        self.client_id = client_id   # 智能机器人 BotID
        self.secret = secret
        self.ws_url = ws_url
        self._ws = None
        self._task = None
        self._closing = False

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
                    await ws.send(json.dumps({
                        "cmd": "aibot_subscribe",
                        "headers": {"req_id": self._req_id()},
                        "body": {"bot_id": self.client_id, "secret": self.secret},
                    }, ensure_ascii=False))
                    ping = asyncio.create_task(self._ping_loop(ws))
                    try:
                        async for raw in ws:
                            await self._handle_frame(on_message, raw)
                    finally:
                        ping.cancel()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("企微长连接断开，5 秒后重连", exc_info=True)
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
            msg = normalize_inbound(frame if isinstance(frame, dict) else {})
            if msg is not None:
                await on_message(msg)
        except Exception:
            logger.exception("企微入站消息处理失败")

    async def send_text(self, chat_id: str, text: str, *, chat_type: str = "group",
                        quote_msg_id: str | None = None) -> None:
        ws = self._ws
        if ws is None:
            logger.warning("企微长连接未建立，跳过发送 chat=%s", chat_id)
            return
        frame = {
            "cmd": "aibot_send_msg",
            "headers": {"req_id": self._req_id()},
            "body": {"chatid": chat_id, "msgtype": "text", "text": {"content": text}},
        }
        try:
            await ws.send(json.dumps(frame, ensure_ascii=False))
        except Exception:
            logger.warning("企微发送消息失败 chat=%s", chat_id, exc_info=True)

    async def fetch_recent_messages(self, chat_id: str, limit: int) -> list[dict]:
        return []  # 智能机器人无群历史读取接口：降级为空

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
