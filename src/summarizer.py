"""DeepSeek 单次调用摘要与精选模块。"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime
from typing import Any

import requests

from src.fetcher import FeedItem

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是一名资深 AI 工程与 FDE（Forward Deployed Engineer）技术编辑，负责为程序员撰写极简「AI 每日早报」。

严格要求：
1. 从给定的候选列表中，去重并精选 6~12 条最具价值的条目（优先：免费 Token/API 羊毛优惠、AI 工程实践/开源工具、一线模型与 Agent 更新）。
2. 全部输出为简体中文，标题精炼直白，每条仅附 1 句核心点评（≤45字），严禁废话。
3. 为每条分配一个分类标签 Emoji：
   - 🎁 免费 Token / 优惠羊毛
   - 🛠️ AI 工程 / 开源工具 / FDE 实战
   - 🔥 模型发布 / 行业重磅
4. 严格输出合法 JSON，不要输出任何额外说明文字，格式如下：
{
  "headline": "今日一句话总览（≤30字）",
  "items": [
    {
      "tag": "🛠️",
      "title": "精炼中文标题",
      "one_liner": "一句话核心亮点（≤45字）",
      "url": "必须原样保留候选中的 url"
    }
  ]
}"""

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def summarize_candidates(candidates: list[FeedItem]) -> dict[str, Any]:
    """将最多 25 条候选项打包，发起唯一 1 次 DeepSeek API 调用。"""
    if not candidates:
        raise ValueError("候选项为空，无需调用 DeepSeek API")

    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise ValueError("未配置环境变量 DEEPSEEK_API_KEY")

    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()
    timeout = int(os.getenv("LLM_TIMEOUT", "60"))

    payload_items = [item.to_llm_dict(idx + 1) for idx, item in enumerate(candidates[:25])]
    user_prompt = (
        f"今天是 {datetime.now().strftime('%Y-%m-%d')}，以下是今日粗筛后的 {len(payload_items)} 条候选资讯：\n"
        + json.dumps(payload_items, ensure_ascii=False)
    )

    body = {
        "model": model,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }

    logger.info("正在调用 DeepSeek (%s)，输入候选 %d 条...", model, len(payload_items))
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()

    usage = data.get("usage", {})
    if usage:
        logger.info(
            "DeepSeek Token 消耗: prompt=%s, completion=%s, total=%s",
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
            usage.get("total_tokens"),
        )

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(_strip_code_fence(content))

    items = parsed.get("items", [])
    if not isinstance(items, list) or not items:
        raise ValueError(f"DeepSeek 返回结构缺少有效 items: {content[:200]}")

    return {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "headline": str(parsed.get("headline", "今日 AI 工程与优惠速览")).strip(),
        "items": items,
    }
