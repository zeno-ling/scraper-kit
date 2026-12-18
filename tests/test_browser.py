"""浏览器池测试：复用、隔离、stealth 走独立引擎（注入 spy，不依赖真实浏览器）。"""
import asyncio
from contextlib import asynccontextmanager

import pytest

from scraper_kit.browser import BrowserPool


class SpyEngine:
    def __init__(self, name, calls, contexts):
        self.name = name
        self.calls = calls
        self.contexts = contexts
        self.closed = False

    @asynccontextmanager
    async def new_page(self, url):
        self.calls.append((self.name, url))
        host = url.split("/")[2]
        ctx = self.contexts.setdefault((self.name, host), object())
        yield ctx

    async def aclose(self):
        self.closed = True


def make_engine(name, calls, contexts):
    return SpyEngine(name, calls, contexts)


@pytest.mark.asyncio
async def test_stealth_uses_separate_engine():
    calls, ctxs = [], {}
    pool = BrowserPool(
        20,
        patchright_factory=lambda: make_engine("patchright", calls, ctxs),
        camoufox_factory=lambda: make_engine("camoufox", calls, ctxs),
    )
    async with pool.get_page("https://a.com/p", stealth=False):
        pass
    async with pool.get_page("https://a.com/p", stealth=True):
        pass
    names = {n for n, _ in calls}
    assert "patchright" in names and "camoufox" in names
    await pool.aclose()


@pytest.mark.asyncio
async def test_same_host_reuses_context():
    calls, ctxs = [], {}
    pool = BrowserPool(
        20,
        patchright_factory=lambda: make_engine("patchright", calls, ctxs),
        camoufox_factory=lambda: make_engine("camoufox", calls, ctxs),
    )
    async with pool.get_page("https://a.com/1") as c1:
        async with pool.get_page("https://a.com/2") as c2:
            assert c1 is c2
    await pool.aclose()


@pytest.mark.asyncio
async def test_different_hosts_separate_contexts():
    calls, ctxs = [], {}
    pool = BrowserPool(
        20,
        patchright_factory=lambda: make_engine("patchright", calls, ctxs),
        camoufox_factory=lambda: make_engine("camoufox", calls, ctxs),
    )
    async with pool.get_page("https://a.com/") as c1:
        async with pool.get_page("https://b.com/") as c2:
            assert c1 is not c2
    await pool.aclose()


@pytest.mark.asyncio
async def test_real_engine_lock_prevents_duplicate_start():
    """真实引擎在并发下只 launch 一次、每主机只建一个 context。"""
    launches, new_contexts = [], []

    class FakePage:
        async def goto(self, *a, **k):
            pass

        async def wait_for_timeout(self, *a):
            pass

        async def content(self):
            return "html"

        async def close(self):
            pass

    class FakeCtx:
        async def new_page(self):
            return FakePage()

    class FakeBrowser:
        async def new_context(self):
            await asyncio.sleep(0.01)
            new_contexts.append(1)
            return FakeCtx()

        async def close(self):
            pass

    class FakeChromium:
        async def launch(self, **k):
            await asyncio.sleep(0.01)
            launches.append(1)
            return FakeBrowser()

    class FakePW:
        def __init__(self):
            self.chromium = FakeChromium()

        async def start(self):
            await asyncio.sleep(0.01)
            return self

        async def stop(self):
            pass

    from scraper_kit.browser import _PatchrightEngine

    eng = _PatchrightEngine(lambda: FakePW(), 20)

    async def open_one():
        async with eng.new_page("https://a.com/p"):
            pass

    await asyncio.gather(*[open_one() for _ in range(5)])
    assert len(launches) == 1, launches
    assert len(new_contexts) == 1, new_contexts
    await eng.aclose()


@pytest.mark.asyncio
async def test_aclose_closes_both_engines():
    calls, ctxs = [], {}
    pw = make_engine("patchright", calls, ctxs)
    cf = make_engine("camoufox", calls, ctxs)
    pool = BrowserPool(20, patchright_factory=lambda: pw, camoufox_factory=lambda: cf)
    async with pool.get_page("https://a.com", stealth=False):
        pass
    async with pool.get_page("https://a.com", stealth=True):
        pass
    await pool.aclose()
    assert pw.closed is True and cf.closed is True
