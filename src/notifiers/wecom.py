"""企业微信机器人推送器（预留接口占位）。"""

from __future__ import annotations

import os
from typing import Any

from src.notifiers import BaseNotifier


class WeComNotifier(BaseNotifier):
    """企业微信群机器人 Webhook 推送（后续按需实现）。"""

    name = "wecom"

    def __init__(self) -> None:
        self.webhook_url = os.getenv("WECOM_WEBHOOK_URL", "").strip()

    def is_enabled(self) -> bool:
        # TODO: 实现 send() 后返回 bool(self.webhook_url)
        return False

    def format_message(self, digest: dict[str, Any]) -> str:
        # TODO: 格式化为企业微信 Markdown 文本
        raise NotImplementedError("WeComNotifier 尚未实现")

    def send(self, digest: dict[str, Any]) -> bool:
        # TODO: POST 到企业微信机器人 Webhook（国内服务器可直连）
        raise NotImplementedError("WeComNotifier 尚未实现")
