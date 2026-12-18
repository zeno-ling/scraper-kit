"""异步 per-host 限速器。"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import urlparse


class AsyncRateLimiter:
    """每个主机维护上次请求时间，保证最小请求间隔。"""

    def __init__(self, min_interval: float = 1.0) -> None:
        self.min_interval = min_interval
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def wait(self, url: str, extra_delay: float = 0.0) -> None:
        host = urlparse(url).netloc
        lock = self._locks.setdefault(host, asyncio.Lock())
        interval = max(self.min_interval, extra_delay)
        async with lock:
            now = time.monotonic()
            elapsed = now - self._last.get(host, 0.0)
            if elapsed < interval:
                await asyncio.sleep(interval - elapsed)
            self._last[host] = time.monotonic()
