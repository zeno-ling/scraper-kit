"""scraper-kit：分层爬虫工具集。"""
from scraper_kit.config import CrawlConfig
from scraper_kit.core import (
    Checkpoint,
    Fetcher,
    RateLimiter,
    RobotsGuard,
    parse_html,
    scrape,
    validate,
)
from scraper_kit.async_core import AsyncFetcher, acrawl

__all__ = [
    "Fetcher",
    "RobotsGuard",
    "RateLimiter",
    "Checkpoint",
    "parse_html",
    "validate",
    "scrape",
    "AsyncFetcher",
    "acrawl",
    "CrawlConfig",
]


def main() -> None:
    print("scraper-kit：见 README.md 与 src/scraper_kit/core.py 的用法示例。")
