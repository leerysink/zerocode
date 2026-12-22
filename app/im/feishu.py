"""飞书适配器（规格 2026-12-16 US-25）：企业自建应用 + 长连接（im.message.receive_v1）+ 对外共享。

- `normalize_inbound`：纯函数，把事件体归一成 InboundMessage（测试靶心）；
- `send_text` / `fetch_recent_messages` / `fetch_quoted_text`：走 OpenAPI（httpx），测试注入桩；
- `start`：长连接收事件——`lark_oapi` 是可选运行期依赖（缺失时给可读报错，不阻塞平台启动）。
"""
import asyncio
import json
import logging
import re
import time

import httpx

from app.im.protocol import InboundMessage

logger = logging.getLogger(__name__)

API_BASE = "https://open.feishu.cn/open-apis"
_MENTION_KEY_RE = re.compile(r"@_user_\d+")


def _parse_content(message: dict) -> str:
    raw = message.get("content") or ""
    try:
        content = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return str(raw or "")
    if not isinstance(content, dict):
        return str(raw or "")
    if (message.get("message_type") or "") == "text" or "text" in content:
        return str(content.get("text") or "")
    # 富文本 post 等：尽力抽出 text 片段；抽不到按空串（首期上下文只吃文本）
    lines = content.get("content")
    if isinstance(lines, list):
        parts = []
        for line in lines:
            if isinstance(line, list):
                for node in line:
                    if isinstance(node, dict) and node.get("tag") == "text":
                        parts.append(str(node.get("text") or ""))
        return "".join(parts)
    return ""


def _post_content_nodes(content) -> list[dict]:
    """飞书 post 富文本节点（兼容直挂 content 与按语言分桶两种外包形状）。"""
    if not isinstance(content, dict):
        return []
    blocks = content.get("content")
    if not isinstance(blocks, list):
        for loc in content.values():
            if isinstance(loc, dict) and isinstance(loc.get("content"), list):
                blocks = loc.get("content")
                break
    nodes = []
    if isinstance(blocks, list):
        for line in blocks:
            if isinstance(line, list):
                nodes.extend(n for n in line if isinstance(n, dict))
    return nodes


def _parse_attachments(message: dict) -> list[dict]:
    """从飞书消息体抽附件元数据（file/image/富文本内嵌 img|media|file）。只归一，不下载。"""
    msg_type = message.get("message_type") or message.get("msg_type") or ""
    raw = message.get("content")
    try:
        content = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(content, dict):
        return []
    msg_id = str(message.get("message_id") or "")
    out: list[dict] = []
    if msg_type == "file":
        fk = content.get("file_key")
        if fk:
            out.append({"kind": "file", "name": str(content.get("file_name") or fk),
                        "size": content.get("file_size") if isinstance(content.get("file_size"), int) else None,
                        "source": {"file_key": str(fk), "message_id": msg_id,
                                   "resource_type": "file"}})
    elif msg_type == "image":
        ik = content.get("image_key")
        if ik:
            out.append({"kind": "image", "name": str(ik), "size": None,
                        "source": {"file_key": str(ik), "message_id": msg_id,
                                   "resource_type": "image"}})
    elif msg_type == "post":
        for node in _post_content_nodes(content):
            tag = node.get("tag")
            if tag == "img" and node.get("image_key"):
                out.append({"kind": "image", "name": str(node.get("image_key")), "size": None,
                            "source": {"file_key": str(node["image_key"]), "message_id": msg_id,
                                       "resource_type": "image"}})
            elif tag in ("media", "file") and node.get("file_key"):
                fs = node.get("file_size")
                out.append({"kind": "file",
                            "name": str(node.get("file_name") or node["file_key"]),
                            "size": fs if isinstance(fs, int) else None,
                            "source": {"file_key": str(node["file_key"]), "message_id": msg_id,
                                       "resource_type": "file"}})
    return out


def normalize_inbound(raw: dict) -> InboundMessage | None:
    """把飞书 im.message.receive_v1 事件体归一成 InboundMessage；非消息事件回 None。"""
    if not isinstance(raw, dict):
        return None
    header = raw.get("header") if isinstance(raw.get("header"), dict) else {}
    event_type = header.get("event_type") or raw.get("type") or ""
    if event_type and event_type != "im.message.receive_v1":
        return None
    event = raw.get("event") if isinstance(raw.get("event"), dict) else {}
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    if not message or not sender:
        return None
    if sender.get("sender_type") == "app":
        return None  # 机器人自己发的消息不回环
    sid = sender.get("sender_id") if isinstance(sender.get("sender_id"), dict) else {}
    sender_id = (sid.get("open_id") or sid.get("user_id") or sid.get("union_id") or "")
    chat_id = str(message.get("chat_id") or "")
    chat_type_raw = str(message.get("chat_type") or "")
    chat_type = "single" if chat_type_raw in ("p2p", "single") else "group"
    text = _MENTION_KEY_RE.sub("", _parse_content(message)).strip()
    mentions = message.get("mentions") if isinstance(message.get("mentions"), list) else []
    # 机器人只在被 @（群）或单聊时收到消息；显式 mention 列表用于判断
    mention_bot = chat_type == "single" or bool(mentions) or not chat_type_raw
    msg_id = str(message.get("message_id") or "")
    quoted_msg_id = str(message.get("parent_id") or message.get("root_id") or "")
    return InboundMessage(
        channel="feishu", chat_id=chat_id, chat_type=chat_type,
        sender_id=str(sender_id), text=text, msg_id=msg_id,
        quoted_msg_id=quoted_msg_id, mention_bot=mention_bot,
        chat_name=str(message.get("chat_name") or ""),
        attachments=_parse_attachments(message),
    )


class FeishuAdapter:
    channel = "feishu"

    def __init__(self, client_id: str, secret: str, *,
                 http_client: httpx.AsyncClient | None = None):
        self.client_id = client_id
        self.secret = secret
        self._http = http_client
        self._token = ""
        self._token_expire_at = 0.0
        self._task = None
        self._main_loop = None

    # ---- OpenAPI ----

    async def _post_json(self, path: str, payload: dict, token: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if self._http is not None:
            r = await self._http.post(f"{API_BASE}{path}", json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(f"{API_BASE}{path}", json=payload, headers=headers)
        return r.json()

    async def _get_json(self, path: str, params: dict, token: str) -> dict:
        headers = {"Authorization": f"Bearer {token}"}
        if self._http is not None:
            r = await self._http.get(f"{API_BASE}{path}", params=params, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.get(f"{API_BASE}{path}", params=params, headers=headers)
        return r.json()

    async def _tenant_token(self, *, force: bool = False) -> str:
        if not force and self._token and time.time() < self._token_expire_at:
            return self._token
        data = await self._post_json("/auth/v3/tenant_access_token/internal",
                                     {"app_id": self.client_id, "app_secret": self.secret})
        if data.get("code") not in (0, None):
            raise RuntimeError(f"飞书取租户令牌失败: {data.get('msg') or data.get('code')}")
        self._token = str(data.get("tenant_access_token") or "")
        self._token_expire_at = time.time() + max(int(data.get("expire") or 7200) - 120, 60)
        return self._token

    async def send_text(self, chat_id: str, text: str, *, chat_type: str = "group",
                        quote_msg_id: str | None = None) -> None:
        token = await self._tenant_token()
        content = json.dumps({"text": text}, ensure_ascii=False)
        if quote_msg_id:
            data = await self._post_json(
                f"/im/v1/messages/{quote_msg_id}/reply",
                {"msg_type": "text", "content": content}, token)
        else:
            data = await self._post_json(
                "/im/v1/messages?receive_id_type=chat_id",
                {"receive_id": chat_id, "msg_type": "text", "content": content}, token)
        if data.get("code") not in (0, None):
            logger.warning("飞书发送消息失败 chat=%s code=%s msg=%s",
                           chat_id, data.get("code"), data.get("msg"))

    async def fetch_recent_messages(self, chat_id: str, limit: int) -> list[dict]:
        """尽力取最近 limit 条群消息（按时间正序）。无权限/接口失败 → 空列表（降级，不伪造）。"""
        if limit <= 0:
            return []
        try:
            token = await self._tenant_token()
            data = await self._get_json("/im/v1/messages", {
                "container_id_type": "chat", "container_id": chat_id,
                "page_size": max(1, min(int(limit), 50)), "sort_type": "ByCreateTimeDesc",
            }, token)
            if data.get("code") not in (0, None):
                logger.info("飞书拉群历史不可用（降级为空）chat=%s code=%s", chat_id, data.get("code"))
                return []
            items = ((data.get("data") or {}).get("items")) or []
            out = []
            for it in reversed(items):          # ByCreateTimeDesc → 翻回正序
                if not isinstance(it, dict):
                    continue
                msg_type = it.get("msg_type") or it.get("message_type") or "text"
                sender_obj = (it.get("sender") or {}) if isinstance(it.get("sender"), dict) else {}
                sid = sender_obj.get("id")
                if isinstance(sid, dict):
                    sid = sid.get("open_id") or sid.get("user_id") or ""
                body = {"message_type": msg_type, "content": it.get("body", {}).get("content")
                        if isinstance(it.get("body"), dict) else it.get("content")}
                out.append({"sender": str(sid or ""), "text": _parse_content(body).strip(),
                            "msg_id": str(it.get("message_id") or "")})
            return [m for m in out if m["text"]]
        except Exception:
            logger.info("飞书拉群历史异常（降级为空）chat=%s", chat_id, exc_info=True)
            return []

    async def fetch_quoted_text(self, msg_id: str) -> str:
        """取被引用消息的纯文本；失败/无权限 → 空串。"""
        if not msg_id:
            return ""
        try:
            token = await self._tenant_token()
            data = await self._get_json(f"/im/v1/messages/{msg_id}", {}, token)
            if data.get("code") not in (0, None):
                return ""
            items = ((data.get("data") or {}).get("items")) or []
            if not items:
                return ""
            it = items[0]
            body = it.get("body") if isinstance(it.get("body"), dict) else {}
            return _parse_content({"message_type": it.get("msg_type"), "content": body.get("content")}).strip()
        except Exception:
            return ""

    async def fetch_quoted_attachments(self, msg_id: str) -> list[dict]:
        """取被引用消息的附件元数据；失败/无权限 → 空列表（降级）。"""
        if not msg_id:
            return []
        try:
            token = await self._tenant_token()
            data = await self._get_json(f"/im/v1/messages/{msg_id}", {}, token)
            if data.get("code") not in (0, None):
                return []
            items = ((data.get("data") or {}).get("items")) or []
            if not items:
                return []
            it = items[0]
            body = it.get("body") if isinstance(it.get("body"), dict) else {}
            return _parse_attachments({"message_type": it.get("msg_type"),
                                       "content": body.get("content"),
                                       "message_id": msg_id})
        except Exception:
            logger.info("飞书取被引用消息附件失败 msg=%s", msg_id, exc_info=True)
            return []

    async def download_attachment(self, att: dict, *, max_bytes: int | None = None) -> bytes | None:
        """按附件元数据下载字节（消息资源 API）；失败/超限 → None（调用方降级）。"""
        source = att.get("source") if isinstance(att, dict) else None
        if not isinstance(source, dict):
            return None
        fk, mid = source.get("file_key"), source.get("message_id")
        rtype = source.get("resource_type") or "file"
        if not fk or not mid:
            return None
        try:
            token = await self._tenant_token()
            headers = {"Authorization": f"Bearer {token}"}
            url = f"{API_BASE}/im/v1/messages/{mid}/resources/{fk}"
            params = {"type": rtype}
            if self._http is not None:
                r = await self._http.get(url, params=params, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=30) as c:
                    r = await c.get(url, params=params, headers=headers)
            if r.status_code != 200:
                return None
            blob = r.content
            if max_bytes is not None and len(blob) > max_bytes:
                return None
            return blob
        except Exception:
            logger.info("飞书附件下载失败 key=%s", fk, exc_info=True)
            return None

    # ---- 长连接 ----

    async def start(self, on_message) -> None:
        """建立飞书长连接。`lark_oapi` 缺失时抛 RuntimeError（由管理器记警告，不阻塞平台）。"""
        try:
            import lark_oapi as lark
        except ImportError as e:
            raise RuntimeError("飞书适配器需要可选依赖 lark-oapi（pip install lark-oapi）") from e
        self._main_loop = asyncio.get_running_loop()

        def _on_message(data):
            try:
                raw = json.loads(lark.JSON.marshal(data))
            except Exception:
                logger.exception("飞书事件序列化失败")
                return
            fut = asyncio.run_coroutine_threadsafe(self._dispatch(on_message, raw), self._main_loop)
            _ = fut

        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(_on_message)
                   .build())
        ws_client = lark.ws.Client(self.client_id, self.secret, event_handler=handler)
        self._task = asyncio.create_task(asyncio.to_thread(ws_client.start))

    async def _dispatch(self, on_message, raw: dict) -> None:
        try:
            msg = normalize_inbound(raw)
            if msg is None:
                return
            if msg.quoted_msg_id and not msg.quoted_text:
                msg.quoted_text = await self.fetch_quoted_text(msg.quoted_msg_id)
            await on_message(msg)
        except Exception:
            logger.exception("飞书入站消息处理失败")

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
