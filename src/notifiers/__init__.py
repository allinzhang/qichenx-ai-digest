"""推送通知层抽象接口。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseNotifier(ABC):
    """所有推送渠道的统一基类。"""

    name: str = "base"

    @abstractmethod
    def is_enabled(self) -> bool:
        """当前渠道是否已完成必要环境变量配置。"""

    @abstractmethod
    def format_message(self, digest: dict[str, Any]) -> str:
        """将结构化早报格式化为目标平台文本。"""

    @abstractmethod
    def send(self, digest: dict[str, Any]) -> bool:
        """发送早报，成功返回 True。"""
