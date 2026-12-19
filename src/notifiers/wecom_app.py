"""企业微信自建应用推送器（Markdown 模式，直连企微 API，支持 UTF-8 字节分片）。"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any

import requests

from src.notifiers import BaseNotifier

logger = logging.getLogger(__name__)

WECOM_TOKEN_URL = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
WECOM_SEND_URL = "https://qyapi.weixin.qq.com/cgi-bin/message/send"
# 企业微信 Markdown 单条消息上限为 2048 字节（UTF-8），预留安全余量按 1800 字节分片
WECOM_MAX_BYTES = 1800
# Token 过期前提前刷新缓冲秒数
TOKEN_EXPIRE_BUFFER_SECONDS = 200


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节数安全截断，避免切坏多字节字符。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "..."
    budget = max(0, max_bytes - len(suffix.encode("utf-8")))
    return encoded[:budget].decode("utf-8", errors="ignore").rstrip() + suffix


def _normalize_to_user(raw: str) -> str:
    """将逗号/中文逗号/竖线分隔的用户列表规范化为企微接口要求的 `|` 分隔格式。"""
    parts = [p.strip() for p in re.split(r"[,，|]+", raw or "") if p.strip()]
    return "|".join(parts) if parts else "@all"


def _escape_md_link_text(text: str) -> str:
    """清理标题中的换行和方括号，防止破坏 Markdown 超链接语法。"""
    cleaned = " ".join(text.split())
    return cleaned.replace("[", "【").replace("]", "】")


class WeComAppNotifier(BaseNotifier):
    """企业微信自建应用消息推送器（支持私聊指定用户或 @all）。"""

    name = "wecom_app"
    # 进程级内存缓存: (corpid, secret) -> (access_token, expires_at)
    _token_cache: dict[tuple[str, str], tuple[str, float]] = {}

    def __init__(
        self,
        corpid: str | None = None,
        agent_id: str | int | None = None,
        secret: str | None = None,
        to_user: str | None = None,
    ) -> None:
        self.corpid = (corpid if corpid is not None else os.getenv("WECOM_CORPID", "")).strip()
        raw_agent_id = (
            str(agent_id) if agent_id is not None else os.getenv("WECOM_AGENT_ID", "")
        ).strip()
        self.agent_id: int | None = int(raw_agent_id) if raw_agent_id.isdigit() else None
        self.secret = (secret if secret is not None else os.getenv("WECOM_SECRET", "")).strip()
        raw_to_user = to_user if to_user is not None else os.getenv("WECOM_TO_USER", "@all")
        self.to_user = _normalize_to_user(raw_to_user)
        self.timeout = int(os.getenv("HTTP_TIMEOUT", "20"))

    def is_enabled(self) -> bool:
        return bool(self.corpid and self.agent_id is not None and self.secret)

    def get_access_token(self, force_refresh: bool = False) -> str:
        """获取并内存缓存企业微信自建应用 access_token（直连企微 API，不走代理）。"""
        if not self.corpid or not self.secret:
            raise ValueError("企业微信自建应用需要配置 WECOM_CORPID 和 WECOM_SECRET")

        cache_key = (self.corpid, self.secret)
        now = time.time()
        if not force_refresh and cache_key in self._token_cache:
            token, expires_at = self._token_cache[cache_key]
            if now < expires_at:
                return token

        resp = requests.get(
            WECOM_TOKEN_URL,
            params={"corpid": self.corpid, "corpsecret": self.secret},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()

        errcode = data.get("errcode", -1)
        if errcode != 0 or not data.get("access_token"):
            errmsg = data.get("errmsg", "unknown error")
            logger.error("获取企业微信 access_token 失败: errcode=%s, errmsg=%s", errcode, errmsg)
            raise RuntimeError(f"企业微信 gettoken 失败 (errcode={errcode}, errmsg={errmsg})")

        token = str(data["access_token"])
        expires_in = int(data.get("expires_in", 7200))
        expires_at = now + max(60, expires_in - TOKEN_EXPIRE_BUFFER_SECONDS)
        self._token_cache[cache_key] = (token, expires_at)
        logger.debug("已获取企业微信 access_token（有效期 %ds）", expires_in)
        return token

    def _format_entry(self, item: dict[str, Any], default_tag: str = "•") -> str | None:
        tag = str(item.get("tag", default_tag)).strip() or default_tag
        title = _escape_md_link_text(str(item.get("title", "")).strip())
        one_liner = " ".join(str(item.get("one_liner", "")).split())
        url = str(item.get("url", "")).strip()
        if not title or not url:
            return None

        line1 = f"{tag} **[{title}]({url})**"
        if one_liner:
            return f"{line1}\n> {one_liner}"
        return line1

    def format_message(self, digest: dict[str, Any]) -> str:
        """将结构化早报渲染为企业微信 Markdown 格式。"""
        date_str = str(digest.get("date", "")).strip()
        profile_name = str(digest.get("profile_name", "AI 每日早报")).strip() or "AI 每日早报"
        headline = " ".join(str(digest.get("headline", "")).split())
        items = digest.get("items", []) or []
        deals = digest.get("deals", []) or []

        header = f"**☀️ {profile_name} | {date_str}**" if date_str else f"**☀️ {profile_name}**"
        if headline:
            header += f"\n> {headline}"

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
            blocks.append("**─── 🎁 今日精选福利 ───**")
            blocks.extend(deal_blocks)

        return "\n\n".join(blocks)

    def _split_chunks(self, text: str, max_bytes: int = WECOM_MAX_BYTES) -> list[str]:
        """按 UTF-8 字节数与条目边界分片，确保每片严格不超过 max_bytes。"""
        if _utf8_len(text) <= max_bytes:
            return [text]

        raw_blocks = text.split("\n\n")
        chunks: list[str] = []
        current = ""
        idx = 0

        while idx < len(raw_blocks):
            block = raw_blocks[idx]
            if _utf8_len(block) > max_bytes:
                block = _truncate_utf8(block, max_bytes)

            # 避免福利分栏标题孤立留在当前分片末尾：若下一块是第一条福利，则检查两者合并是否超限
            if block == "**─── 🎁 今日精选福利 ───**" and idx + 1 < len(raw_blocks):
                next_block = raw_blocks[idx + 1]
                if _utf8_len(next_block) > max_bytes:
                    next_block = _truncate_utf8(next_block, max_bytes)
                combined = f"{block}\n\n{next_block}"
                candidate = f"{current}\n\n{combined}" if current else combined
                if _utf8_len(candidate) > max_bytes and current:
                    chunks.append(current)
                    current = ""

            candidate = f"{current}\n\n{block}" if current else block
            if _utf8_len(candidate) > max_bytes:
                if current:
                    chunks.append(current)
                current = block
            else:
                current = candidate

            idx += 1

        if current:
            chunks.append(current)
        return chunks

    def _post_markdown(self, content: str, access_token: str) -> dict[str, Any]:
        payload = {
            "touser": self.to_user,
            "msgtype": "markdown",
            "agentid": self.agent_id,
            "markdown": {
                "content": content,
            },
        }
        resp = requests.post(
            WECOM_SEND_URL,
            params={"access_token": access_token},
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def send(self, digest: dict[str, Any]) -> bool:
        if not self.is_enabled():
            logger.warning("企业微信自建应用未配置完整，跳过推送")
            return False

        message = self.format_message(digest)
        chunks = self._split_chunks(message, max_bytes=WECOM_MAX_BYTES)
        access_token = self.get_access_token()

        for idx, chunk in enumerate(chunks, start=1):
            data = self._post_markdown(chunk, access_token)
            errcode = data.get("errcode", -1)

            # 若 token 失效/过期，强制刷新后重试一次
            if errcode in (40014, 42001):
                logger.warning("企业微信 access_token 已失效 (errcode=%s)，尝试刷新重试", errcode)
                access_token = self.get_access_token(force_refresh=True)
                data = self._post_markdown(chunk, access_token)
                errcode = data.get("errcode", -1)

            if errcode != 0:
                errmsg = data.get("errmsg", "unknown error")
                logger.error(
                    "企业微信自建应用推送失败 (%d/%d): errcode=%s, errmsg=%s, response=%s",
                    idx,
                    len(chunks),
                    errcode,
                    errmsg,
                    data,
                )
                raise RuntimeError(f"企业微信推送失败 (errcode={errcode}, errmsg={errmsg})")

            if data.get("invaliduser"):
                logger.warning("企业微信推送存在无效接收人: invaliduser=%s", data["invaliduser"])

            logger.info(
                "企业微信自建应用推送成功 (%d/%d, bytes=%d, touser=%s)",
                idx,
                len(chunks),
                _utf8_len(chunk),
                self.to_user,
            )

        return True
