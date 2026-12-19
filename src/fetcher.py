"""信源抓取、去重与关键词粗筛模块。"""

from __future__ import annotations

import calendar
import html
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import feedparser
import requests

logger = logging.getLogger(__name__)

SEEN_RETENTION_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_ENTRIES_PER_FEED = 20
DEFAULT_MAX_PER_SOURCE_IN_POOL = 4
DEFAULT_MAX_DEALS_IN_POOL = 6
DEFAULT_MAX_AGE_DAYS = 7
HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class FeedItem:
    source: str
    category: str
    title: str
    summary: str
    url: str
    published_ts: float
    score: int = 0
    matched_groups: tuple[str, ...] = ()

    def to_llm_dict(self, index: int) -> dict[str, Any]:
        return {
            "id": index,
            "source": self.source,
            "category": self.category,
            "title": self.title,
            "summary": self.summary,
            "url": self.url,
        }


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_seen_urls(seen_path: Path, now_ts: float | None = None) -> dict[str, float]:
    """读取去重记录并自动清理 7 天前的过期条目。"""
    now = now_ts if now_ts is not None else time.time()
    if not seen_path.exists():
        return {}

    try:
        raw = load_json(seen_path)
    except Exception as exc:
        logger.warning("读取 %s 失败，将重置去重记录: %s", seen_path, exc)
        return {}

    if not isinstance(raw, dict):
        return {}

    cutoff = now - SEEN_RETENTION_SECONDS
    cleaned: dict[str, float] = {}
    for url, ts in raw.items():
        if isinstance(url, str) and isinstance(ts, (int, float)) and ts >= cutoff:
            cleaned[url] = float(ts)
    return cleaned


def save_seen_urls(seen_path: Path, seen_map: dict[str, float], now_ts: float | None = None) -> None:
    """清理过期条目并持久化 seen_urls.json。"""
    now = now_ts if now_ts is not None else time.time()
    cutoff = now - SEEN_RETENTION_SECONDS
    pruned = {url: ts for url, ts in seen_map.items() if ts >= cutoff}

    seen_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = seen_path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(pruned, f, ensure_ascii=False, indent=2)
    tmp_path.replace(seen_path)


def clean_summary(raw_text: str, max_chars: int = 220) -> str:
    """去除 HTML 标签与多余空白，并截断至 max_chars 字符以内。"""
    if not raw_text:
        return ""
    text = HTML_TAG_RE.sub(" ", raw_text)
    text = html.unescape(text)
    text = WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_chars:
        return text[: max_chars - 1].rstrip() + "…"
    return text


def _extract_timestamp(entry: Any) -> float | None:
    """提取条目发布时间戳；若信源未提供时间字段则返回 None。"""
    for field in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field)
        if parsed:
            try:
                return float(calendar.timegm(parsed))
            except Exception:
                continue
    return None


def _fetch_feed_content(
    feed_url: str,
    use_proxy: bool,
    worker_url: str,
    proxy_key: str,
    timeout: int = 20,
) -> str:
    headers = {
        "User-Agent": "ai-digest-bot/1.0 (+https://github.com/ai-digest)",
    }

    if use_proxy:
        if not worker_url or not proxy_key:
            raise ValueError("信源启用了 use_proxy=true，但未配置 CF_WORKER_URL 或 PROXY_KEY")
        target = f"{worker_url.rstrip('/')}/rss?{urlencode({'url': feed_url})}"
        headers["X-Proxy-Key"] = proxy_key
    else:
        target = feed_url

    resp = requests.get(target, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def _compile_keywords(keywords_cfg: dict[str, Any]) -> tuple[dict[str, tuple[int, list[re.Pattern[str]]]], list[re.Pattern[str]]]:
    compiled_groups: dict[str, tuple[int, list[re.Pattern[str]]]] = {}
    for group_name, group_data in keywords_cfg.get("groups", {}).items():
        weight = int(group_data.get("weight", 1))
        patterns = [re.compile(p) for p in group_data.get("patterns", [])]
        compiled_groups[group_name] = (weight, patterns)

    exclude_patterns = [re.compile(p) for p in keywords_cfg.get("exclude_patterns", [])]
    return compiled_groups, exclude_patterns


def _score_item(
    title: str,
    summary: str,
    category: str,
    compiled_groups: dict[str, tuple[int, list[re.Pattern[str]]]],
    exclude_patterns: list[re.Pattern[str]],
) -> tuple[int, tuple[str, ...]]:
    haystack = f"{title}\n{summary}"
    for exc_pat in exclude_patterns:
        if exc_pat.search(haystack):
            return -1, ()

    score = 0
    matched: list[str] = []
    for group_name, (weight, patterns) in compiled_groups.items():
        if any(pat.search(haystack) for pat in patterns):
            score += weight
            matched.append(group_name)

    # 官方博客、顶级聚合周报与福利源给保底分，避免简洁标题被误过滤
    if score == 0 and category in {"ai_official", "ai_aggregator", "deals_and_freebies"}:
        score = 1
        matched.append(category)

    return score, tuple(matched)


def _select_diverse_candidates(
    candidates: list[FeedItem],
    limit: int,
    max_per_source: int,
    max_deals: int,
) -> list[FeedItem]:
    """按分数与时间排序后，限制单源与福利源上限，避免单一信源霸屏。"""
    candidates.sort(key=lambda item: (item.score, item.published_ts), reverse=True)

    selected: list[FeedItem] = []
    source_counts: dict[str, int] = {}
    deals_count = 0

    for item in candidates:
        if len(selected) >= limit:
            break
        if item.category == "deals_and_freebies":
            if max_deals >= 0 and deals_count >= max_deals:
                continue
        if max_per_source > 0 and source_counts.get(item.source, 0) >= max_per_source:
            continue

        selected.append(item)
        source_counts[item.source] = source_counts.get(item.source, 0) + 1
        if item.category == "deals_and_freebies":
            deals_count += 1

    return selected


def filter_candidates_for_profile(
    candidates: list[FeedItem],
    profile: dict[str, Any],
) -> list[FeedItem]:
    """按订阅者 Profile 的偏好分类与福利开关过滤候选池。"""
    preferred = set(profile.get("preferred_categories") or [])
    allow_deals = int(profile.get("max_deal_items", 2) or 0) > 0

    filtered: list[FeedItem] = []
    for item in candidates:
        if preferred and item.category not in preferred:
            continue
        if not allow_deals and item.category == "deals_and_freebies":
            continue
        filtered.append(item)
    return filtered


def fetch_candidates(
    feeds_path: Path,
    keywords_path: Path,
    seen_path: Path,
    max_candidates: int | None = None,
) -> tuple[list[FeedItem], dict[str, float]]:
    """抓取所有启用信源，完成去重、关键词粗筛并返回前 N 条候选项。"""
    feeds_cfg = load_json(feeds_path)
    keywords_cfg = load_json(keywords_path)

    limit = max_candidates or int(keywords_cfg.get("max_candidates", 40))
    max_per_source = int(keywords_cfg.get("max_per_source_in_pool", DEFAULT_MAX_PER_SOURCE_IN_POOL))
    max_deals = int(keywords_cfg.get("max_deals_in_pool", DEFAULT_MAX_DEALS_IN_POOL))
    default_max_age_days = int(keywords_cfg.get("max_age_days", DEFAULT_MAX_AGE_DAYS))
    summary_max_chars = int(keywords_cfg.get("summary_max_chars", 220))
    compiled_groups, exclude_patterns = _compile_keywords(keywords_cfg)

    worker_url = os.getenv("CF_WORKER_URL", "").strip()
    proxy_key = os.getenv("PROXY_KEY", "").strip()
    timeout = int(os.getenv("HTTP_TIMEOUT", "20"))

    now_ts = time.time()
    seen_map = load_seen_urls(seen_path, now_ts=now_ts)
    batch_seen: set[str] = set()
    candidates: list[FeedItem] = []
    skipped_stale_total = 0

    for feed in feeds_cfg:
        if not feed.get("enabled", True):
            continue

        name = feed["name"]
        url = feed["url"]
        category = feed.get("category", "general")
        use_proxy = bool(feed.get("use_proxy", False))
        max_entries = int(feed.get("max_entries", DEFAULT_MAX_ENTRIES_PER_FEED))
        max_age_days = int(feed.get("max_age_days", default_max_age_days))
        min_published_ts = now_ts - max_age_days * 24 * 3600 if max_age_days > 0 else 0.0

        try:
            raw_xml = _fetch_feed_content(
                feed_url=url,
                use_proxy=use_proxy,
                worker_url=worker_url,
                proxy_key=proxy_key,
                timeout=timeout,
            )
            parsed = feedparser.parse(raw_xml)
        except Exception as exc:
            logger.warning("抓取信源 [%s] 失败（已跳过）: %s", name, exc)
            continue

        raw_entries = getattr(parsed, "entries", []) or []
        entries = raw_entries[:max_entries] if max_entries > 0 else raw_entries
        logger.info(
            "信源 [%s] 获取原始条目 %d 条，截取前 %d 条处理",
            name,
            len(raw_entries),
            len(entries),
        )

        for entry in entries:
            link = (entry.get("link") or "").strip()
            title = clean_summary(entry.get("title") or "", max_chars=160)
            if not link or not title:
                continue
            if link in seen_map or link in batch_seen:
                continue

            extracted_ts = _extract_timestamp(entry)
            if extracted_ts is not None and min_published_ts > 0 and extracted_ts < min_published_ts:
                skipped_stale_total += 1
                continue
            published_ts = extracted_ts if extracted_ts is not None else now_ts

            raw_summary = (
                entry.get("summary")
                or entry.get("description")
                or (entry.get("content", [{}])[0].get("value") if entry.get("content") else "")
                or ""
            )
            summary = clean_summary(raw_summary, max_chars=summary_max_chars)

            score, matched = _score_item(title, summary, category, compiled_groups, exclude_patterns)
            if score <= 0:
                continue

            batch_seen.add(link)
            candidates.append(
                FeedItem(
                    source=name,
                    category=category,
                    title=title,
                    summary=summary,
                    url=link,
                    published_ts=published_ts,
                    score=score,
                    matched_groups=matched,
                )
            )

    selected = _select_diverse_candidates(
        candidates=candidates,
        limit=limit,
        max_per_source=max_per_source,
        max_deals=max_deals,
    )
    logger.info(
        "粗筛后候选 %d 条（已过滤超过时间窗口的旧文 %d 条），去重防霸屏后保留 %d 条送入 LLM",
        len(candidates),
        skipped_stale_total,
        len(selected),
    )
    return selected, seen_map
