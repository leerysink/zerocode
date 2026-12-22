"""钉钉适配器（规格 2026-12-16 US-26）：企业内部应用机器人 + Stream 模式（内部群 @ 与单聊）。

- `normalize_inbound`：把机器人消息回调数据归一成 InboundMessage（纯函数，测试靶心）；
- `send_text`：走钉钉 OpenAPI（httpx，测试注入桩）；群聊用 groupMessages/send，
  单聊按 userId（staffId）用 oToMessages/batchSend；
- `start`：Stream 长连接（`dingtalk-stream` 为可选运行期依赖，缺失时给可读报错）；
- `fetch_recent_messages`：钉钉机器人无群历史读取能力 → 恒返回空（降级，不伪造）。
"""
import asyncio
import json
import logging
import re
import time

import httpx

from app.im.protocol import InboundMessage

logger = logging.getLogger(__name__)

API_BASE = "https://api.dingtalk.com"
_LEADING_MENTIONS_RE = re.compile(r"^(\s*@\S+)+\s*")


def _parse_dt_attachments(msg: dict) -> list[dict]:
    """钉钉机器人消息体（或引用块）里的附件元数据：file/picture/richText。只归一，不下载。"""
    if not isinstance(msg, dict):
        return []
    msg_type = str(msg.get("msgtype") or msg.get("messageType") or "")
    content = msg.get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (TypeError, ValueError):
            content = {}
    if not isinstance(content, dict):
        content = {}
    out: list[dict] = []

    def _add(download_code, name, kind):
        if not download_code:
            return
        out.append({"kind": kind, "name": str(name or ("图片" if kind == "image" else download_code)),
                    "size": None, "source": {"download_code": str(download_code)}})

    if msg_type == "file":
        _add(content.get("downloadCode"), content.get("fileName") or "文件", "file")
    elif msg_type == "picture":
        _add(content.get("downloadCode"), content.get("fileName") or "图片", "image")
    elif msg_type in ("richText", "rich_text"):
        items = content.get("richText") if isinstance(content.get("richText"), list) else []
        for it in items:
            if isinstance(it, dict) and it.get("downloadCode"):
                _add(it.get("downloadCode"), it.get("fileName") or "图片", "image")
    return out


def normalize_inbound(raw: dict) -> InboundMessage | None:
    """把钉钉机器人消息回调归一成 InboundMessage；非消息（或已加密缺字段）回 None。"""
    if not isinstance(raw, dict):
        return None
    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    chat_id = str(data.get("conversationId") or "")
    if not chat_id:
        return None
    conv_type = str(data.get("conversationType") or "")
    chat_type = "single" if conv_type == "1" else "group"
    sender_id = str(data.get("senderStaffId") or data.get("senderId") or "")
    if not sender_id:
        return None
    text_obj = data.get("text") if isinstance(data.get("text"), dict) else {}
    text = _LEADING_MENTIONS_RE.sub("", str(text_obj.get("content") or "")).strip()
    msg_id = str(data.get("msgId") or data.get("messageId") or "")
    # 群聊只应响应 @ 了机器人的消息；isInAtList 明确为 False 时不算 mention
    mention_bot = chat_type == "single" or data.get("isInAtList") is not False
    quote = data.get("quote") if isinstance(data.get("quote"), dict) else {}
    quoted_msg_id = str(data.get("originalMsgId") or quote.get("msgId") or "")
    return InboundMessage(
        channel="dingtalk", chat_id=chat_id, chat_type=chat_type,
        sender_id=sender_id, text=text, msg_id=msg_id,
        quoted_msg_id=quoted_msg_id, mention_bot=mention_bot,
        chat_name=str(data.get("conversationTitle") or ""),
        attachments=_parse_dt_attachments(data),
        quoted_attachments=_parse_dt_attachments(quote),
    )


class DingtalkAdapter:
    channel = "dingtalk"

    def __init__(self, client_id: str, secret: str, *,
                 http_client: httpx.AsyncClient | None = None):
        self.client_id = client_id
        self.secret = secret
        self._http = http_client
        self._token = ""
        self._token_expire_at = 0.0
        self._task = None

    async def _post_json(self, path: str, payload: dict, token: str | None = None) -> dict:
        headers = {"x-acs-dingtalk-access-token": token} if token else {}
        if self._http is not None:
            r = await self._http.post(f"{API_BASE}{path}", json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(f"{API_BASE}{path}", json=payload, headers=headers)
        return r.json()

    async def _access_token(self, *, force: bool = False) -> str:
        if not force and self._token and time.time() < self._token_expire_at:
            return self._token
        data = await self._post_json("/v1.0/oauth2/accessToken",
                                     {"appKey": self.client_id, "appSecret": self.secret})
        token = data.get("accessToken")
        if not token:
            raise RuntimeError(f"钉钉取 accessToken 失败: {data.get('message') or data.get('code')}")
        self._token = str(token)
        self._token_expire_at = time.time() + max(int(data.get("expireIn") or 7200) - 120, 60)
        return self._token

    async def send_text(self, chat_id: str, text: str, *, chat_type: str = "group",
                        quote_msg_id: str | None = None) -> None:
        try:
            token = await self._access_token()
            msg_param = json.dumps({"content": text}, ensure_ascii=False)
            if chat_type == "single":
                # 钉钉单聊按 userId 寻址：绑定流程把 staffId 存作 dm_chat_id
                data = await self._post_json("/v1.0/robot/oToMessages/batchSend", {
                    "robotCode": self.client_id, "userIds": [chat_id],
                    "msgKey": "sampleText", "msgParam": msg_param}, token)
            else:
                data = await self._post_json("/v1.0/robot/groupMessages/send", {
                    "robotCode": self.client_id, "openConversationId": chat_id,
                    "msgKey": "sampleText", "msgParam": msg_param}, token)
            if data.get("errcode") not in (None, 0) or data.get("code"):
                logger.warning("钉钉发送消息失败 chat=%s resp=%s", chat_id, data)
        except Exception:
            logger.warning("钉钉发送消息异常 chat=%s", chat_id, exc_info=True)

    async def fetch_recent_messages(self, chat_id: str, limit: int) -> list[dict]:
        return []  # 钉钉机器人无群历史读取能力：降级为空（回报注明「上下文受限」）

    async def fetch_quoted_attachments(self, msg_id: str) -> list[dict]:
        return []  # 钉钉无消息回查接口：引用消息附件已在入站 quote 块尽力解析（能力缺失降级）

    async def download_attachment(self, att: dict, *, max_bytes: int | None = None) -> bytes | None:
        """按 downloadCode 换 downloadUrl 再取字节；失败/超限 → None（调用方降级）。"""
        source = att.get("source") if isinstance(att, dict) else None
        if not isinstance(source, dict):
            return None
        dc = source.get("download_code")
        if not dc:
            return None
        try:
            token = await self._access_token()
            data = await self._post_json(
                "/v1.0/robot/messageFiles/download",
                {"downloadCode": str(dc), "robotCode": self.client_id}, token)
            url = data.get("downloadUrl")
            if not url:
                return None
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
            logger.info("钉钉附件下载失败 code=%s", dc, exc_info=True)
            return None

    async def start(self, on_message) -> None:
        """建立钉钉 Stream 长连接。`dingtalk-stream` 缺失时抛 RuntimeError（管理器记警告）。"""
        try:
            import dingtalk_stream
        except ImportError as e:
            raise RuntimeError("钉钉适配器需要可选依赖 dingtalk-stream（pip install dingtalk-stream）") from e
        loop = asyncio.get_running_loop()

        class _Handler(dingtalk_stream.ChatbotHandler):
            async def process(self, callback):
                try:
                    raw = json.loads(callback.data) if isinstance(callback.data, str) else callback.data
                    msg = normalize_inbound(raw if isinstance(raw, dict) else {})
                    if msg is not None:
                        asyncio.run_coroutine_threadsafe(on_message(msg), loop)
                except Exception:
                    logger.exception("钉钉入站消息处理失败")
                return dingtalk_stream.AckMessage.STATUS_OK, "OK"

        credential = dingtalk_stream.Credential(self.client_id, self.secret)
        client = dingtalk_stream.DingTalkStreamClient(credential)
        client.register_callback_handler(dingtalk_stream.ChatbotMessage.TOPIC, _Handler())
        self._task = asyncio.create_task(asyncio.to_thread(client.start_forever))

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
