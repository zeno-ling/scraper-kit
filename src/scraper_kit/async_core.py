"""异步核心：分层抓取、重试、并发调度、批量校验。"""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from scraper_kit.browser import BrowserPool
from scraper_kit.config import CrawlConfig, DEFAULT_UA
from scraper_kit.core import Checkpoint, parse_html  # noqa: F401  兼容再导出
from scraper_kit.rate import AsyncRateLimiter
from scraper_kit.robots import AsyncRobotsGuard

_RETRYABLE = retry_if_exception(
    lambda exc: isinstance(exc, Exception)
    and not isinstance(exc, (PermissionError, ValueError))
)


class AsyncFetcher:
    """异步分层抓取器。"""

    def __init__(
        self,
        config: CrawlConfig | None = None,
        checkpoint: Checkpoint | None = None,
    ) -> None:
        self.config = config or CrawlConfig()
        self.checkpoint = checkpoint
        self._http = httpx.AsyncClient(
            timeout=self.config.timeout,
            follow_redirects=True,
            headers={"User-Agent": self.config.user_agent},
        )
        self._guard = AsyncRobotsGuard(
            user_agent=self.config.user_agent,
            cache_ttl=self.config.cache_ttl,
            respect_delay=self.config.respect_delay,
        )
        self._limiter = AsyncRateLimiter(self.config.min_interval)
        self._pool = BrowserPool(self.config.timeout)
        self._sem = asyncio.Semaphore(self.config.concurrency)
        self._tls = None

    async def _get_http(self, url: str) -> str:
        resp = await self._http.get(url)
        resp.raise_for_status()
        return resp.text

    async def _fetch_tls(self, url: str) -> str:
        if self._tls is None:
            from curl_cffi.requests import AsyncSession

            self._tls = AsyncSession(timeout=self.config.timeout)
        resp = await self._tls.get(url, impersonate="chrome")
        return resp.text

    async def _fetch_browser(self, url: str, *, stealth: bool = False) -> str:
        async with self._pool.get_page(url, stealth=stealth) as page:
            return await page.content()

    async def _dispatch(self, url: str, *, render: bool, tls: bool, stealth: bool) -> str:
        if stealth:
            return await self._fetch_browser(url, stealth=True)
        if render:
            return await self._fetch_browser(url)
        if tls:
            return await self._fetch_tls(url)
        return await self._get_http(url)

    async def fetch(
        self,
        url: str,
        *,
        render: bool = False,
        tls: bool = False,
        stealth: bool = False,
    ) -> str:
        if self.checkpoint and url in self.checkpoint:
            raise ValueError(f"URL 已在断点中: {url}")
        if self.config.respect_robots:
            await self._guard.check(url)
        extra = await self._guard.delay(url) if self.config.respect_delay else 0.0
        await self._limiter.wait(url, extra)

        async with self._sem:
            async for attempt in AsyncRetrying(
                retry=_RETRYABLE,
                stop=stop_after_attempt(self.config.retries),
                wait=wait_exponential(multiplier=1, min=1, max=10),
                reraise=True,
            ):
                with attempt:
                    text = await self._dispatch(url, render=render, tls=tls, stealth=stealth)

        if self.checkpoint:
            self.checkpoint.add(url)
        return text

    async def aclose(self) -> None:
        await self._http.aclose()
        await self._guard.aclose()
        await self._pool.aclose()
        if self._tls is not None:
            await self._tls.close()
            self._tls = None


async def acrawl(
    urls: Iterable[str],
    model: type[BaseModel] | None = None,
    extractor: Callable[[str, str], dict[str, Any]] | None = None,
    config: CrawlConfig | None = None,
    checkpoint_path: str | None = None,
    checkpoint: Checkpoint | None = None,
    _fetch: Callable[[str], Any] | None = None,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """批量并发抓取：逐条校验，失败只跳过该条。"""
    from pathlib import Path

    cfg = config or CrawlConfig()
    for key in ("concurrency", "min_interval", "timeout", "retries", "respect_delay", "respect_robots", "user_agent"):
        if key in kwargs:
            setattr(cfg, key, kwargs[key])

    cp = checkpoint
    if cp is None and checkpoint_path is not None:
        cp = Checkpoint(Path(checkpoint_path))

    # checkpoint 交给 acrawl 在校验成功后统一写入；fetcher 自身不写，
    # 避免坏记录在校验前被记入断点、resume 时被永久跳过。
    fetcher = None if _fetch is not None else AsyncFetcher(config=cfg)

    async def run_one(url: str, index: int):
        try:
            if _fetch is not None:
                html = await _fetch(url)
            else:
                html = await fetcher.fetch(
                    url,
                    render=kwargs.get("render", False),
                    tls=kwargs.get("tls", False),
                    stealth=kwargs.get("stealth", False),
                )
        except (ValueError, PermissionError) as exc:
            print(f"[跳过] {url}: {exc}")
            return None
        except Exception as exc:
            print(f"[失败] {url}: {exc}")
            return None

        try:
            record = extractor(html, url) if extractor else {"url": url, "html": html}
        except Exception as exc:
            print(f"[提取失败] {url} (第 {index} 条): {exc}")
            return None
        if model is not None:
            try:
                record = model.model_validate(record).model_dump()
            except Exception as exc:
                print(f"[校验失败] {url} (第 {index} 条): {exc}")
                return None
        if cp is not None:
            cp.add(url)
        return record

    try:
        results = await asyncio.gather(
            *(run_one(url, i) for i, url in enumerate(urls, 1))
        )
    finally:
        if fetcher is not None:
            await fetcher.aclose()
    return [r for r in results if r is not None]
