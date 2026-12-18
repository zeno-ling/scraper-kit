"""异步抓取器测试：层级分派、重试谓词、断点命中。"""
import asyncio

import pytest

from scraper_kit.async_core import AsyncFetcher
from scraper_kit.config import CrawlConfig


def local_fetcher(**kw):
    return AsyncFetcher(config=CrawlConfig(respect_delay=False, **kw))


class Spy:
    def __init__(self, name, fail_times=0, exc=None):
        self.name = name
        self.calls = []
        self.fail_times = fail_times
        self.exc = exc or RuntimeError("net")

    async def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if len(self.calls) <= self.fail_times:
            raise self.exc
        return f"{self.name}:{url}"


@pytest.mark.asyncio
async def test_fetch_layers_dispatch():
    f = local_fetcher()
    http, tls, browser = Spy("http"), Spy("tls"), Spy("browser")
    f._get_http, f._fetch_tls, f._fetch_browser = http, tls, browser
    assert await f.fetch("https://a.com/p") == "http:https://a.com/p"
    assert await f.fetch("https://a.com/p", tls=True) == "tls:https://a.com/p"
    assert await f.fetch("https://a.com/p", render=True) == "browser:https://a.com/p"
    assert await f.fetch("https://a.com/p", stealth=True) == "browser:https://a.com/p"
    assert browser.calls[-1][1]["stealth"] is True
    assert [c[1] for c in [http.calls[-1], tls.calls[-1]]] == [{}, {}]
    await f.aclose()


@pytest.mark.asyncio
async def test_permission_error_not_retried():
    f = local_fetcher()
    spy = Spy("http", exc=PermissionError("forbidden"), fail_times=99)
    f._get_http = spy
    with pytest.raises(PermissionError):
        await f.fetch("https://a.com/p")
    assert len(spy.calls) == 1
    await f.aclose()


@pytest.mark.asyncio
async def test_value_error_not_retried():
    f = local_fetcher()
    spy = Spy("http", exc=ValueError("bad"), fail_times=99)
    f._get_http = spy
    with pytest.raises(ValueError):
        await f.fetch("https://a.com/p")
    assert len(spy.calls) == 1
    await f.aclose()


@pytest.mark.asyncio
async def test_network_error_retried_three_times():
    f = local_fetcher()
    spy = Spy("http", fail_times=2)
    f._get_http = spy
    assert await f.fetch("https://a.com/p") == "http:https://a.com/p"
    assert len(spy.calls) == 3
    await f.aclose()


@pytest.mark.asyncio
async def test_checkpoint_hit_no_network(tmp_path):
    from scraper_kit.core import Checkpoint
    cp = Checkpoint(tmp_path / "cp.jsonl")
    cp.add("https://a.com/p")
    f = AsyncFetcher(checkpoint=cp, config=CrawlConfig(respect_delay=False))
    spy = Spy("http")
    f._get_http = spy
    with pytest.raises(ValueError):
        await f.fetch("https://a.com/p")
    assert spy.calls == []
    await f.aclose()
