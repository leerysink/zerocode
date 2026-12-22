"""IM 渠道协议（规格 2026-12-16 US-24）：入站消息的统一形状与渠道常量。"""
from dataclasses import dataclass, field

CHANNELS = ("feishu", "dingtalk", "wecom")
CHANNEL_LABELS = {"feishu": "飞书", "dingtalk": "钉钉", "wecom": "企业微信"}

# 外部客户群只有飞书可用（官方「对外共享」机器人可进外部群）；企微/钉钉仅内部群。
EXTERNAL_GROUP_CHANNELS = ("feishu",)


@dataclass
class InboundMessage:
    channel: str
    chat_id: str
    chat_type: str              # "group" | "single"
    sender_id: str
    text: str
    msg_id: str = ""
    quoted_msg_id: str = ""
    quoted_text: str = ""
    mention_bot: bool = True
    chat_name: str = ""
    # 群附件元数据（ADR-0094，规格 2026-12-22 US-07）：每条形如
    # {"kind": "file"|"image", "name": str, "size": int|None, "source": dict}
    # source 是渠道私有定位键，只由对应适配器解释（下载走 adapter.download_attachment）。
    attachments: list[dict] = field(default_factory=list)
    quoted_attachments: list[dict] = field(default_factory=list)
