"""批量抓取配置。"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_UA = "Mozilla/5.0 (compatible; ScraperKit/0.1; +https://example.com/bot)"


@dataclass
class CrawlConfig:
    """收敛并发、限速、超时、重试等参数。"""

    concurrency: int = 5
    min_interval: float = 1.0
    timeout: float = 20.0
    retries: int = 3
    cache_ttl: float = 24 * 3600
    respect_delay: bool = True
    respect_robots: bool = True
    user_agent: str = DEFAULT_UA
