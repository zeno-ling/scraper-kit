"""异步 robots.txt 守卫测试（mock AsyncClient）。"""
import asyncio

import pytest

from scraper_kit.robots import AsyncRobotsGuard


class FakeResp:
    def __init__(self, text: str, status: int = 200):
        self.text = text
        self.status_code = status


class CountingClient:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    async def get(self, url, headers):
        self.calls += 1
        await asyncio.sleep(0.01)
        return FakeResp(self.text)


@pytest.mark.asyncio
async def test_robots_check_forbidden():
    g = AsyncRobotsGuard()
    g._client = CountingClient("User-agent: *\nDisallow: /private")
    with pytest.raises(PermissionError):
        await g.check("https://x.com/private")
    assert await g.allowed("https://x.com/public")


@pytest.mark.asyncio
async def test_robots_cache_single_fetch_under_concurrency():
    g = AsyncRobotsGuard()
    g._client = CountingClient("User-agent: *\nAllow: /")
    await asyncio.gather(*[g.allowed("https://x.com/p") for _ in range(5)])
    assert g._client.calls == 1


@pytest.mark.asyncio
async def test_robots_crawl_delay():
    g = AsyncRobotsGuard(user_agent="MyBot")
    g._client = CountingClient("User-agent: MyBot\nCrawl-delay: 2\nDisallow:")
    assert await g.delay("https://x.com/p") == 2.0


@pytest.mark.asyncio
async def test_robots_fetch_error_allows():
    class BadClient:
        async def get(self, url, headers):
            raise __import__("httpx").HTTPError("boom")

    g = AsyncRobotsGuard()
    g._client = BadClient()
    assert await g.allowed("https://x.com/p")
