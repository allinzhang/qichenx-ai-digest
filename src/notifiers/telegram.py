"""Telegram 推送器（HTML 模式，精炼 2 行一条，支持 Cloudflare Worker 中转）。"""

from __future__ import annotations

import html
import logging
import os
from typing import Any

import requests

from src.notifiers import BaseNotifier

logger = logging.getLogger(__name__)

TG_MAX_LENGTH = 4096


class TelegramNotifier(BaseNotifier):
    name = "telegram"

    def __init__(self, chat_id: str | None = None) -> None:
        self.chat_id = (chat_id if chat_id is not None else os.getenv("TG_CHAT_ID", "")).strip()
        self.bot_token = os.getenv("TG_BOT_TOKEN", "").strip()
        self.worker_url = os.getenv("CF_WORKER_URL", "").strip()
        self.proxy_key = os.getenv("PROXY_KEY", "").strip()
        self.timeout = int(os.getenv("HTTP_TIMEOUT", "20"))

    def is_enabled(self) -> bool:
        if not self.chat_id:
            return False
        via_worker = bool(self.worker_url and self.proxy_key)
        direct = bool(self.bot_token)
        return via_worker or direct

    def _format_entry(self, item: dict[str, Any], default_tag: str = "•") -> str | None:
        tag = html.escape(str(item.get("tag", default_tag)).strip() or default_tag)
        title = html.escape(str(item.get("title", "")).strip())
        one_liner = html.escape(str(item.get("one_liner", "")).strip())
        url = html.escape(str(item.get("url", "")).strip(), quote=True)
        if not title or not url:
            return None
        line1 = f'{tag} <a href="{url}"><b>{title}</b></a>'
        line2 = f"└ {one_liner}"
        return f"{line1}\n{line2}"

    def format_message(self, digest: dict[str, Any]) -> str:
        """生成 Telegram HTML 早报，每条严格精炼为 2 行，福利区独立分栏。"""
        date_str = html.escape(str(digest.get("date", "")))
        profile_name = html.escape(str(digest.get("profile_name", "AI 每日早报")).strip() or "AI 每日早报")
        headline = html.escape(str(digest.get("headline", "")))
        items = digest.get("items", []) or []
        deals = digest.get("deals", []) or []

        header = f"<b>☀️ {profile_name} | {date_str}</b>"
        if headline:
            header += f"\n<i>{headline}</i>"

        blocks: list[str] = [header]
        for item in items:
            formatted = self._format_entry(item, default_tag="•")
            if formatted:
                blocks.append(formatted)

        deal_blocks: list[str] = []
        for deal in deals:
            formatted = self._format_entry(deal, default_tag="🎁")
            if formatted:
                deal_blocks.append(formatted)

        if deal_blocks:
            blocks.append("<b>─── 🎁 今日精选福利 ───</b>")
            blocks.extend(deal_blocks)

        return "\n\n".join(blocks)

    def _split_chunks(self, text: str) -> list[str]:
        if len(text) <= TG_MAX_LENGTH:
            return [text]

        chunks: list[str] = []
        current = ""
        for block in text.split("\n\n"):
            candidate = f"{current}\n\n{block}" if current else block
            if len(candidate) > TG_MAX_LENGTH:
                if current:
                    chunks.append(current)
                current = block
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks

    def _post_send_message(self, text: str) -> None:
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        headers = {"Content-Type": "application/json"}
        if self.worker_url and self.proxy_key:
            endpoint = f"{self.worker_url.rstrip('/')}/tg/sendMessage"
            headers["X-Proxy-Key"] = self.proxy_key
            if self.bot_token:
                headers["X-TG-Token"] = self.bot_token
        elif self.bot_token:
            endpoint = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        else:
            raise ValueError("Telegram 推送需要配置 CF_WORKER_URL+PROXY_KEY 或 TG_BOT_TOKEN")

        resp = requests.post(endpoint, headers=headers, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok", False):
            raise RuntimeError(f"Telegram API 返回错误: {data}")

    def send(self, digest: dict[str, Any]) -> bool:
        if not self.is_enabled():
            logger.warning("Telegram 未配置完整，跳过推送")
            return False

        message = self.format_message(digest)
        chunks = self._split_chunks(message)
        for idx, chunk in enumerate(chunks, start=1):
            self._post_send_message(chunk)
            logger.info("Telegram 推送成功 (%d/%d)", idx, len(chunks))
        return True
