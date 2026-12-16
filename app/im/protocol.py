"""IM 渠道协议（规格 2026-12-16 US-24）：入站消息的统一形状与渠道常量。"""
from dataclasses import dataclass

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
