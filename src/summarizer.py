"""DeepSeek 单次调用摘要与精选模块（支持多 Profile 自定义提示词与福利独立分栏）。"""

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

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _build_system_prompt(profile: dict[str, Any]) -> str:
    max_main = profile.get("max_main_items")
    max_deals = int(profile.get("max_deal_items", 2) or 0)
    custom_prompt = str(profile.get("custom_prompt", "")).strip()

    if isinstance(max_main, int) and max_main > 0:
        main_limit_rule = f"主资讯（items）宁缺毋滥，按价值从高到低自主筛选，最多不超过 {max_main} 条；若真正有价值的内容较少，绝不硬凑。"
    else:
        main_limit_rule = "主资讯（items）不设固定条数限制，完全由你按是否真正对读者有用自主判断，宁缺毋滥，绝不硬凑。"

    if max_deals > 0:
        deal_rule = (
            f"独立福利区（deals）不占用主资讯名额，严格最多精选 {max_deals} 条。"
            "只保留真正有价值的大模型免费 Token / API 额度 / 开发者工具限免或大厂云高价值福利；"
            "严禁放入虚拟主机、便宜 VPS、垃圾主机商推广。若无真正值得推荐的福利，deals 必须返回空数组 []。"
        )
    else:
        deal_rule = "本期不需要任何优惠/羊毛信息，deals 必须返回空数组 []，且不要在 items 中放入任何优惠广告。"

    lines = [
        "你是一名资深 AI 工程与 FDE（Forward Deployed Engineer）技术主编，负责为订阅者筛选真正有价值的「AI 每日早报」。",
        "",
        "严格要求：",
        f"1. {main_limit_rule}",
        "2. 主资讯（items）严禁混入优惠、折扣、羊毛、免费主机类信息；同时自动合并去重同一事件。",
        f"3. {deal_rule}",
        "4. 全部输出简体中文，标题精炼直白，每条仅附 1 句核心点评（≤45字），直击技术要点或实际价值，严禁空话套话。",
        "5. 为每条主资讯分配分类标签 Emoji：",
        "   - 🔥 模型发布 / 行业重磅 / 大牛观点",
        "   - 🛠️ AI 工程 / 开源工具 / FDE 实战",
        "   - 📌 深度文章 / 精选周刊",
        "   福利区 deals 统一使用 🎁 标签。",
    ]

    if custom_prompt:
        lines.extend([
            "",
            "订阅者专属偏好补充（高优先级遵守）：",
            custom_prompt,
        ])

    lines.extend([
        "",
        "严格输出合法 JSON，不要输出任何额外说明文字，格式如下：",
        "{",
        '  "headline": "今日一句话总览（≤30字）",',
        '  "items": [',
        "    {",
        '      "tag": "🛠️",',
        '      "title": "精炼中文标题",',
        '      "one_liner": "一句话核心亮点（≤45字）",',
        '      "url": "必须原样保留候选中的 url"',
        "    }",
        "  ],",
        '  "deals": [',
        "    {",
        '      "tag": "🎁",',
        '      "title": "精炼福利标题",',
        '      "one_liner": "核心额度与门槛说明（≤45字）",',
        '      "url": "必须原样保留候选中的 url"',
        "    }",
        "  ]",
        "}",
    ])
    return "\n".join(lines)


def summarize_candidates(
    candidates: list[FeedItem],
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """将候选项打包，按指定 Profile 发起唯一 1 次 DeepSeek API 调用。"""
    if not candidates:
        raise ValueError("候选项为空，无需调用 DeepSeek API")

    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise ValueError("未配置环境变量 DEEPSEEK_API_KEY")

    prof = profile or {}
    profile_id = str(prof.get("id", "default"))
    profile_name = str(prof.get("name", "AI 每日早报")).strip() or "AI 每日早报"
    max_main = prof.get("max_main_items")
    max_deals = int(prof.get("max_deal_items", 2) or 0)

    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()
    timeout = int(os.getenv("LLM_TIMEOUT", "60"))

    payload_items = [item.to_llm_dict(idx + 1) for idx, item in enumerate(candidates)]
    user_prompt = (
        f"今天是 {datetime.now().strftime('%Y-%m-%d')}，以下是今日粗筛后的 {len(payload_items)} 条候选资讯：\n"
        + json.dumps(payload_items, ensure_ascii=False)
    )

    body = {
        "model": model,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _build_system_prompt(prof)},
            {"role": "user", "content": user_prompt},
        ],
    }

    logger.info(
        "正在为 Profile [%s] 调用 DeepSeek (%s)，输入候选 %d 条...",
        profile_id,
        model,
        len(payload_items),
    )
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
            "Profile [%s] DeepSeek Token 消耗: prompt=%s, completion=%s, total=%s",
            profile_id,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
            usage.get("total_tokens"),
        )

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(_strip_code_fence(content))

    items = parsed.get("items") or []
    deals = parsed.get("deals") or []
    if not isinstance(items, list):
        items = []
    if not isinstance(deals, list):
        deals = []

    if isinstance(max_main, int) and max_main > 0:
        items = items[:max_main]
    deals = deals[:max_deals] if max_deals > 0 else []

    return {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "profile_id": profile_id,
        "profile_name": profile_name,
        "headline": str(parsed.get("headline", "今日 AI 工程精选")).strip(),
        "items": items,
        "deals": deals,
    }
