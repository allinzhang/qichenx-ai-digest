"""ai-digest 入口程序：抓取 -> 去重粗筛 -> 单次 DeepSeek 摘要 -> 推送 -> 记录去重。"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from src.fetcher import fetch_candidates, save_seen_urls
from src.notifiers import BaseNotifier
from src.notifiers.telegram import TelegramNotifier
from src.notifiers.wecom import WeComNotifier
from src.summarizer import summarize_candidates

ROOT_DIR = Path(__file__).resolve().parent.parent
FEEDS_PATH = ROOT_DIR / "config" / "feeds.json"
KEYWORDS_PATH = ROOT_DIR / "config" / "keywords.json"
SEEN_PATH = ROOT_DIR / "data" / "seen_urls.json"


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def get_notifiers() -> list[BaseNotifier]:
    candidates: list[BaseNotifier] = [
        TelegramNotifier(),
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

    logger.info("开始执行 ai-digest 每日早报任务...")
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
        logger.info("已启用 --skip-llm，输出粗筛后的 %d 条候选项：", len(candidates))
        for idx, item in enumerate(candidates, start=1):
            print(f"{idx:02d}. [score={item.score}] [{item.source}] {item.title}")
            print(f"    {item.url}")
        return 0

    digest = summarize_candidates(candidates)

    if args.dry_run:
        tg = TelegramNotifier()
        print("\n========== DRY RUN 预览 (Telegram HTML) ==========\n")
        print(tg.format_message(digest))
        print("\n==================================================\n")
        logger.info("Dry-run 完成，未推送且未更新 seen_urls.json。")
        return 0

    notifiers = get_notifiers()
    if not notifiers:
        logger.error("未检测到任何已启用的推送渠道，请检查 .env 配置。")
        return 1

    any_success = False
    for notifier in notifiers:
        try:
            if notifier.send(digest):
                any_success = True
        except Exception as exc:
            logger.exception("渠道 [%s] 推送失败: %s", notifier.name, exc)

    if not any_success:
        logger.error("所有推送渠道均失败，保留 seen_urls.json 以便下次重试。")
        return 1

    now_ts = time.time()
    for item in candidates:
        seen_map[item.url] = now_ts
    save_seen_urls(SEEN_PATH, seen_map, now_ts=now_ts)
    logger.info("任务完成，已记录 %d 条 URL 至 %s。", len(candidates), SEEN_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
