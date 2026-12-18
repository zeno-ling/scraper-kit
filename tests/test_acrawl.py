"""acrawl 批量并发与逐条校验测试。"""
import asyncio
import time

import pytest
from pydantic import BaseModel

from scraper_kit.async_core import acrawl


class Item(BaseModel):
    name: str
    count: int


@pytest.mark.asyncio
async def test_acrawl_concurrent_and_skip_bad(tmp_path):
    async def fake_fetch(u):
        await asyncio.sleep(0.05)
        return u

    def extract(html, url):
        return {"name": url, "count": 1 if "good" in url else "bad"}

    result = await acrawl(
        ["https://a.com/good1", "https://a.com/good2", "https://a.com/bad"],
        extractor=extract,
        model=Item,
        _fetch=fake_fetch,
        checkpoint_path=str(tmp_path / "cp.jsonl"),
    )
    assert len(result) == 2
    body = (tmp_path / "cp.jsonl").read_text()
    assert "bad" not in body
    assert "good1" in body and "good2" in body


@pytest.mark.asyncio
async def test_acrawl_concurrency_faster_than_serial():
    async def fake_fetch(u):
        await asyncio.sleep(0.1)
        return u

    start = time.monotonic()
    await acrawl([f"https://a.com/p{i}" for i in range(3)], _fetch=fake_fetch, concurrency=3)
    elapsed = time.monotonic() - start
    assert elapsed < 0.25


@pytest.mark.asyncio
async def test_acrawl_checkpoint_written_after_validation(tmp_path, monkeypatch):
    """真实 fetch 路径下坏记录不进断点（review 发现的 bug）。"""
    from scraper_kit.async_core import AsyncFetcher

    async def fake_get(self, url):
        return url

    monkeypatch.setattr(AsyncFetcher, "_get_http", fake_get)

    cp = str(tmp_path / "cp.jsonl")
    result = await acrawl(
        ["https://a.com/good", "https://a.com/bad"],
        extractor=lambda h, u: {"name": u, "count": 1 if "good" in u else "bad"},
        model=Item,
        checkpoint_path=cp,
        respect_delay=False,
        respect_robots=False,
    )
    assert len(result) == 1
    body = (tmp_path / "cp.jsonl").read_text()
    assert "good" in body and "bad" not in body


@pytest.mark.asyncio
async def test_acrawl_passthrough_layer_kwargs(monkeypatch):
    seen = []

    class FakeFetcher:
        def __init__(self, **kw):
            pass

        async def fetch(self, url, **kw):
            seen.append(kw)
            return "<html>"

        async def aclose(self):
            pass

    monkeypatch.setattr("scraper_kit.async_core.AsyncFetcher", FakeFetcher)
    await acrawl(["https://a.com/p"], render=True, tls=False, stealth=False)
    assert seen == [{"render": True, "tls": False, "stealth": False}]
