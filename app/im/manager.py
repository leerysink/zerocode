"""IM 渠道管理器（规格 2026-12-16 US-03/US-24）：按启用渠道建连、配置变更热重载。

- 渠道默认关闭（im_channel 无行或 enabled=false）：不建立任何外部连接；
- 凭据走既有命名空间 `imcred.<channel>.prod`（app/deploy/creds.py，kind=im）；
- 渠道适配器只经 `adapter_factory` 构造——测试用桩工厂替换，不连真实 IM。
"""
import asyncio
import logging
from collections import OrderedDict

from sqlalchemy import text

from app.deploy import provision
from app.im import service as im_service

logger = logging.getLogger(__name__)


def default_adapter_factory(channel: str, client_id: str, secret: str):
    if channel == "feishu":
        from app.im.feishu import FeishuAdapter
        return FeishuAdapter(client_id, secret)
    if channel == "dingtalk":
        from app.im.dingtalk import DingtalkAdapter
        return DingtalkAdapter(client_id, secret)
    if channel == "wecom":
        from app.im.wecom import WecomAdapter
        return WecomAdapter(client_id, secret)
    raise ValueError(f"未知 IM 渠道: {channel}")


class ChannelManager:
    def __init__(self, app_state, *, adapter_factory=None):
        self.app_state = app_state
        self.adapter_factory = adapter_factory or default_adapter_factory
        self.adapters = {}          # channel -> adapter（仅启用且凭据齐的渠道）
        self._sigs = {}             # channel -> (client_id, secret) 用于热重载判变更
        self._lock = asyncio.Lock()
        # 去重表（US-28）：按 (渠道, msg_id) 幂等，长连接回调可能重推；有界 LRU 防内存涨
        self._seen_msg_ids: "OrderedDict[tuple, None]" = OrderedDict()
        self._seen_limit = 2048

    def _is_duplicate(self, msg) -> bool:
        msg_id = getattr(msg, "msg_id", "")
        if not msg_id:
            return False
        key = (getattr(msg, "channel", ""), msg_id)
        if key in self._seen_msg_ids:
            return True
        self._seen_msg_ids[key] = None
        while len(self._seen_msg_ids) > self._seen_limit:
            self._seen_msg_ids.popitem(last=False)
        return False

    def adapter_of(self, channel: str):
        return self.adapters.get(channel)

    async def start(self) -> None:
        try:
            await self.reload()
        except Exception:
            # 渠道加载失败不能卡平台启动（未迁移的库/配置错误都退化成无渠道）
            logger.warning("IM 渠道启动加载失败，平台继续运行", exc_info=True)

    async def close(self) -> None:
        async with self._lock:
            for ch in list(self.adapters):
                await self._stop_locked(ch)

    async def reload(self) -> None:
        """按库里的 im_channel 重算连接集合：启用的建连/换凭据重连，停用的断开。"""
        async with self._lock:
            wanted = await self._wanted_channels()
            for ch in list(self.adapters):
                if ch not in wanted or self._sigs.get(ch) != wanted[ch]:
                    await self._stop_locked(ch)
            for ch, (client_id, secret) in wanted.items():
                if ch in self.adapters:
                    continue
                try:
                    adapter = self.adapter_factory(ch, client_id, secret)
                    await adapter.start(lambda m: self._dispatch(m))
                except Exception:
                    logger.warning("IM 渠道 %s 建连失败（跳过，不阻塞平台）", ch, exc_info=True)
                    continue
                self.adapters[ch] = adapter
                self._sigs[ch] = (client_id, secret)

    async def _dispatch(self, msg) -> None:
        if self._is_duplicate(msg):
            return
        try:
            await im_service.handle_inbound(
                self.app_state, self.app_state.hub, self, msg)
        except Exception:
            logger.exception("IM 入站消息处理失败 channel=%s", getattr(msg, "channel", "?"))

    async def _stop_locked(self, ch: str) -> None:
        adapter = self.adapters.pop(ch, None)
        self._sigs.pop(ch, None)
        if adapter is not None:
            try:
                await adapter.close()
            except Exception:
                logger.warning("IM 渠道 %s 断开异常", ch, exc_info=True)

    async def _wanted_channels(self) -> dict:
        sf = self.app_state.session_factory
        async with sf() as s:
            rows = (await s.execute(text(
                "SELECT channel, enabled, client_id FROM im_channel"))).mappings().all()
        wanted = {}
        for row in rows:
            ch = row["channel"]
            if not row["enabled"] or not (row["client_id"] or "").strip():
                continue
            cred = await provision.read_cred(sf, ch, "prod", kind="im")
            secret = (cred or {}).get("secret") if isinstance(cred, dict) else None
            if not secret:
                logger.warning("IM 渠道 %s 已启用但未配置凭据，跳过", ch)
                continue
            wanted[ch] = (row["client_id"], secret)
        return wanted
