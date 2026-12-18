"""异步 robots.txt 守卫：按主机缓存并按 UA 匹配 Crawl-delay。"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import urlparse

import httpx
from robotexclusionrulesparser import RobotExclusionRulesParser

from scraper_kit.config import DEFAULT_UA


class AsyncRobotsGuard:
    """按主机缓存 robots.txt（默认 24 小时）并读取 Crawl-delay。"""

    def __init__(
        self,
        user_agent: str = DEFAULT_UA,
        cache_ttl: float = 24 * 3600,
        respect_delay: bool = True,
    ) -> None:
        self.user_agent = user_agent
        self.cache_ttl = cache_ttl
        self.respect_delay = respect_delay
        self._cache: dict[str, tuple[float, RobotExclusionRulesParser, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._client = httpx.AsyncClient(timeout=10, follow_redirects=True)

    async def _parser(self, url: str) -> RobotExclusionRulesParser:
        parts = urlparse(url)
        host = parts.netloc
        now = time.monotonic()
        cached = self._cache.get(host)
        if cached and now - cached[0] < self.cache_ttl:
            return cached[1]

        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            cached = self._cache.get(host)
            now = time.monotonic()
            if cached and now - cached[0] < self.cache_ttl:
                return cached[1]
            parser = RobotExclusionRulesParser()
            robots_url = f"{parts.scheme}://{host}/robots.txt"
            try:
                resp = await self._client.get(robots_url, headers={"User-Agent": self.user_agent})
                if resp.status_code < 400:
                    parser.parse(resp.text)
            except httpx.HTTPError:
                parser.parse("")
            delay = self._crawl_delay(parser)
            self._cache[host] = (time.monotonic(), parser, delay)
            return parser

    def _crawl_delay(self, parser: RobotExclusionRulesParser) -> float:
        for ua in (self.user_agent, "*"):
            try:
                value = parser.get_crawl_delay(ua)
            except (ValueError, TypeError):
                value = None
            if value:
                try:
                    return float(value)
                except (ValueError, TypeError):
                    return 0.0
        return 0.0

    async def allowed(self, url: str) -> bool:
        parser = await self._parser(url)
        return bool(parser.is_allowed(self.user_agent, url))

    async def delay(self, url: str) -> float:
        parser = await self._parser(url)
        host = urlparse(url).netloc
        cached = self._cache.get(host)
        value = cached[2] if cached else 0.0
        return value if self.respect_delay else 0.0

    async def check(self, url: str) -> None:
        if not await self.allowed(url):
            raise PermissionError(f"robots.txt 禁止抓取: {url}")

    async def aclose(self) -> None:
        await self._client.aclose()
