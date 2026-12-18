"""爬虫工具集核心：限速、robots.txt、断点、校验、分层抓取。"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError
from robotexclusionrulesparser import RobotExclusionRulesParser
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

DEFAULT_UA = "Mozilla/5.0 (compatible; ScraperKit/0.1; +https://example.com/bot)"


@dataclass
class RobotsGuard:
    """按主机缓存 robots.txt 并缓存爬取延迟。"""

    user_agent: str = DEFAULT_UA
    cache_ttl: float = 24 * 3600
    respect_delay: bool = True
    _cache: dict[str, tuple[float, RobotExclusionRulesParser, float]] = field(default_factory=dict)
    _client: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=10, follow_redirects=True))

    def _parser(self, url: str) -> RobotExclusionRulesParser:
        host = urlparse(url).netloc
        now = time.time()
        cached = self._cache.get(host)
        if cached and now - cached[0] < self.cache_ttl:
            return cached[1]
        parser = RobotExclusionRulesParser()
        robots_url = f"{urlparse(url).scheme}://{host}/robots.txt"
        try:
            resp = self._client.get(robots_url, headers={"User-Agent": self.user_agent})
            if resp.status_code < 400:
                parser.parse(resp.text)
        except httpx.HTTPError:
            parser.parse("")
        self._cache[host] = (now, parser, self._crawl_delay(parser))
        return parser

    @staticmethod
    def _crawl_delay(parser: RobotExclusionRulesParser) -> float:
        try:
            value = parser.get_crawl_delay("*")
            return float(value) if value else 0.0
        except (ValueError, TypeError):
            return 0.0

    def allowed(self, url: str) -> bool:
        return bool(self._parser(url).is_allowed(self.user_agent, url))

    def delay(self, url: str) -> float:
        cached = self._cache.get(urlparse(url).netloc)
        return cached[2] if cached and self.respect_delay else 0.0

    def check(self, url: str) -> None:
        if not self.allowed(url):
            raise PermissionError(f"robots.txt 禁止抓取: {url}")


class RateLimiter:
    """每个主机维护上次请求时间，保证最小请求间隔。"""

    def __init__(self, min_interval: float = 1.0) -> None:
        self.min_interval = min_interval
        self._last: dict[str, float] = {}

    def wait(self, url: str, extra_delay: float = 0.0) -> None:
        host = urlparse(url).netloc
        interval = max(self.min_interval, extra_delay)
        elapsed = time.time() - self._last.get(host, 0.0)
        if elapsed < interval:
            time.sleep(interval - elapsed)
        self._last[host] = time.time()


class Checkpoint:
    """记录已处理 URL 到 JSONL 文件，支持断点续跑。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seen: set[str] = set()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.seen.add(json.loads(line)["url"])

    def add(self, url: str) -> None:
        if url in self.seen:
            return
        self.seen.add(url)
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"url": url, "ts": time.time()}, ensure_ascii=False) + "\n")

    def __contains__(self, url: str) -> bool:
        return url in self.seen


class Fetcher:
    """同步抓取器（deprecated）：AsyncFetcher 的 asyncio.run 薄包装。

    不可在已运行的事件循环内调用；需要异步请用 AsyncFetcher。
    """

    def __init__(
        self,
        ua: str = DEFAULT_UA,
        min_interval: float = 1.0,
        timeout: float = 20.0,
        respect_robots: bool = True,
        checkpoint: Checkpoint | None = None,
    ) -> None:
        import asyncio

        from scraper_kit.async_core import AsyncFetcher
        from scraper_kit.config import CrawlConfig

        self._config = CrawlConfig(
            user_agent=ua,
            min_interval=min_interval,
            timeout=timeout,
            respect_robots=respect_robots,
        )
        self._inner = AsyncFetcher(config=self._config, checkpoint=checkpoint)
        self._asyncio = asyncio

    def fetch(self, url: str, *, render: bool = False, tls: bool = False, stealth: bool = False) -> str:
        return self._asyncio.run(
            self._inner.fetch(url, render=render, tls=tls, stealth=stealth)
        )

    def close(self) -> None:
        self._asyncio.run(self._inner.aclose())


def parse_html(html: str, selector: str) -> list[str]:
    """用 selectolax 解析 HTML，返回匹配选择器的文本。"""
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(html)
    return [node.text().strip() for node in tree.css(selector) if node.text() and node.text().strip()]


def validate(items: Iterable[dict[str, Any]], model: type[BaseModel]) -> list[BaseModel]:
    """用 Pydantic 模型校验记录列表，失败时报告具体行。"""
    result: list[BaseModel] = []
    for index, item in enumerate(items, 1):
        try:
            result.append(model.model_validate(item))
        except ValidationError as exc:
            raise ValueError(f"第 {index} 条记录校验失败: {exc}") from exc
    return result


def scrape(
    urls: Iterable[str],
    model: type[BaseModel] | None = None,
    extractor: Callable[[str, str], dict[str, Any]] | None = None,
    **fetcher_kwargs: Any,
) -> list[dict[str, Any]]:
    """同步批量抓取（deprecated）：acrawl 的 asyncio.run 薄包装。"""
    import asyncio

    from scraper_kit.async_core import acrawl
    from scraper_kit.config import CrawlConfig

    ua = fetcher_kwargs.pop("ua", DEFAULT_UA)
    respect = fetcher_kwargs.pop("respect_robots", True)
    checkpoint = fetcher_kwargs.pop("checkpoint", None)
    config = CrawlConfig(
        user_agent=ua,
        respect_robots=respect,
        **{k: v for k, v in fetcher_kwargs.items()
           if k in ("min_interval", "timeout", "concurrency", "retries", "respect_delay")},
    )
    return asyncio.run(
        acrawl(
            urls,
            model=model,
            extractor=extractor,
            config=config,
            checkpoint=checkpoint,
            render=fetcher_kwargs.get("render", False),
            tls=fetcher_kwargs.get("tls", False),
            stealth=fetcher_kwargs.get("stealth", False),
        )
    )
