"""异步 per-host 限速器测试。"""
import asyncio
import time

import pytest

from scraper_kit.rate import AsyncRateLimiter


@pytest.mark.asyncio
async def test_async_rate_limiter_same_host():
    limiter = AsyncRateLimiter(min_interval=0.2)
    start = time.monotonic()
    await asyncio.gather(*[limiter.wait("https://a.com/p") for _ in range(3)])
    assert time.monotonic() - start >= 0.4


@pytest.mark.asyncio
async def test_async_rate_limiter_different_hosts():
    limiter = AsyncRateLimiter(min_interval=0.2)
    start = time.monotonic()
    await asyncio.gather(
        limiter.wait("https://a.com/p"),
        limiter.wait("https://b.com/p"),
    )
    assert time.monotonic() - start < 0.15


@pytest.mark.asyncio
async def test_async_rate_limiter_extra_delay():
    limiter = AsyncRateLimiter(min_interval=0.05)
    start = time.monotonic()
    await limiter.wait("https://a.com/p")
    await limiter.wait("https://a.com/p", extra_delay=0.2)
    assert time.monotonic() - start >= 0.19
