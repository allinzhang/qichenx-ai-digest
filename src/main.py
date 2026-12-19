"""ai-digest 入口程序：抓取 -> 去重防霸屏 -> 多 Profile 定制摘要 -> 推送 -> 记录去重。"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.fetcher import (
    fetch_candidates,
    filter_candidates_for_profile,
    load_json,
    save_seen_urls,
)
from src.notifiers import BaseNotifier
from src.notifiers.telegram import TelegramNotifier
from src.notifiers.wecom import WeComNotifier
from src.summarizer import summarize_candidates

ROOT_DIR = Path(__file__).resolve().parent.parent
FEEDS_PATH = ROOT_DIR / "config" / "feeds.json"
KEYWORDS_PATH = ROOT_DIR / "config" / "keywords.json"
PROFILES_PATH = ROOT_DIR / "config" / "profiles.json"
SEEN_PATH = ROOT_DIR / "data" / "seen_urls.json"


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def load_profiles(profiles_path: Path, profile_filter: str | None = None) -> list[dict[str, Any]]:
    """读取订阅者 Profile；若配置文件不存在则回退为单人默认配置。"""
    if not profiles_path.exists():
        profiles = [
            {
                "id": "default",
                "name": "AI 每日早报",
                "enabled": True,
                "tg_chat_id_env": "TG_CHAT_ID",
                "max_main_items": 20,
                "max_deal_items": 2,
                "custom_prompt": "",
            }
        ]
    else:
        profiles = load_json(profiles_path)

    if profile_filter:
        return [p for p in profiles if p.get("id") == profile_filter]
    return [p for p in profiles if p.get("enabled", True)]


def get_notifiers_for_profile(profile: dict[str, Any]) -> list[BaseNotifier]:
    chat_id_env = str(profile.get("tg_chat_id_env", "TG_CHAT_ID")).strip() or "TG_CHAT_ID"
    chat_id = os.getenv(chat_id_env, "").strip()

    candidates: list[BaseNotifier] = [
        TelegramNotifier(chat_id=chat_id),
        WeComNotifier(),
    ]
    return [notifier for notifier in candidates if notifier.is_enabled()]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="极简零数据库 AI 每日早报聚合推送")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="试运行模式：执行抓取与摘要并打印结果，不推送且不写入 seen_urls.json",
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="仅测试信源抓取与关键词粗筛，不调用 DeepSeek API",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="仅运行指定 id 的订阅者 Profile（忽略 enabled 状态，便于调试）",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="输出调试日志",
    )
    return parser.parse_args()


def main() -> int:
    load_dotenv(ROOT_DIR / ".env")
    args = parse_args()
    setup_logging(verbose=args.verbose)
    logger = logging.getLogger("ai-digest")

    profiles = load_profiles(PROFILES_PATH, profile_filter=args.profile)
    if not profiles:
        logger.error("未找到可用的订阅者 Profile（检查 config/profiles.json 或 --profile 参数）。")
        return 1

    logger.info("开始执行 ai-digest 每日早报任务（启用 Profile 数: %d）...", len(profiles))
    candidates, seen_map = fetch_candidates(
        feeds_path=FEEDS_PATH,
        keywords_path=KEYWORDS_PATH,
        seen_path=SEEN_PATH,
    )

    if not candidates:
        logger.info("今日无新增候选内容，任务结束。")
        save_seen_urls(SEEN_PATH, seen_map)
        return 0

    if args.skip_llm:
        logger.info("已启用 --skip-llm，输出防霸屏后的 %d 条候选项：", len(candidates))
        for idx, item in enumerate(candidates, start=1):
            print(f"{idx:02d}. [score={item.score}] [{item.category}] [{item.source}] {item.title}")
            print(f"    {item.url}")
        return 0

    any_profile_sent = False
    for profile in profiles:
        pid = str(profile.get("id", "default"))
        profile_candidates = filter_candidates_for_profile(candidates, profile)
        if not profile_candidates:
            logger.info("Profile [%s] 过滤后无匹配候选项，跳过。", pid)
            continue

        try:
            digest = summarize_candidates(profile_candidates, profile=profile)
        except Exception as exc:
            logger.exception("Profile [%s] DeepSeek 摘要失败: %s", pid, exc)
            continue

        if not digest.get("items") and not digest.get("deals"):
            logger.info("Profile [%s] AI 判断今日无高价值条目，跳过推送。", pid)
            continue

        if args.dry_run:
            tg = TelegramNotifier()
            print(f"\n========== DRY RUN 预览 [Profile: {pid}] ==========\n")
            print(tg.format_message(digest))
            print("\n====================================================\n")
            continue

        notifiers = get_notifiers_for_profile(profile)
        if not notifiers:
            logger.error(
                "Profile [%s] 未检测到已启用的推送渠道（请检查环境变量 %s）。",
                pid,
                profile.get("tg_chat_id_env", "TG_CHAT_ID"),
            )
            continue

        for notifier in notifiers:
            try:
                if notifier.send(digest):
                    any_profile_sent = True
            except Exception as exc:
                logger.exception("Profile [%s] 渠道 [%s] 推送失败: %s", pid, notifier.name, exc)

    if args.dry_run:
        logger.info("Dry-run 完成，未推送且未更新 seen_urls.json。")
        return 0

    if not any_profile_sent:
        logger.error("所有 Profile 均未成功推送，保留 seen_urls.json 以便下次重试。")
        return 1

    now_ts = time.time()
    for item in candidates:
        seen_map[item.url] = now_ts
    save_seen_urls(SEEN_PATH, seen_map, now_ts=now_ts)
    logger.info("任务完成，已记录 %d 条 URL 至 %s。", len(candidates), SEEN_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
