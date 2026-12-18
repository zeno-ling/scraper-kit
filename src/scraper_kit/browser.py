"""浏览器池：两套独立引擎，按主机复用 context，懒启动统一回收。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import urlparse


class BrowserPool:
    """Patchright 与 Camoufox 各自懒启动、按主机复用 context。

    ``patchright_factory`` / ``camoufox_factory`` 返回带 ``new_page(url)`` 异步
    上下文管理器与 ``aclose()`` 的对象；默认用真实引擎，测试可注入 spy。
    """

    def __init__(
        self,
        timeout: float = 20.0,
        patchright_factory=None,
        camoufox_factory=None,
    ) -> None:
        self.timeout = timeout
        self._factories = {
            False: patchright_factory or self._default_patchright,
            True: camoufox_factory or self._default_camoufox,
        }
        self._engines: dict[bool, object] = {}

    def _engine(self, stealth: bool):
        if stealth not in self._engines:
            self._engines[stealth] = self._factories[stealth]()
        return self._engines[stealth]

    @asynccontextmanager
    async def get_page(self, url: str, stealth: bool = False):
        engine = self._engine(stealth)
        async with engine.new_page(url) as page:
            yield page

    async def aclose(self) -> None:
        for engine in self._engines.values():
            if hasattr(engine, "aclose"):
                await engine.aclose()
        self._engines.clear()

    def _default_patchright(self):
        from patchright.async_api import async_playwright

        return _PatchrightEngine(async_playwright, self.timeout)

    def _default_camoufox(self):
        from camoufox.async_api import AsyncCamoufox

        return _CamoufoxEngine(AsyncCamoufox, self.timeout)


class _PatchrightEngine:
    def __init__(self, async_playwright, timeout: float) -> None:
        self._pw_factory = async_playwright
        self._timeout = timeout
        self._pw = None
        self._browser = None
        self._contexts: dict[str, object] = {}
        self._lock = asyncio.Lock()

    async def _start(self):
        async with self._lock:
            if self._browser is None:
                self._pw = await self._pw_factory().start()
                self._browser = await self._pw.chromium.launch(headless=True)

    async def _context(self, host: str):
        async with self._lock:
            ctx = self._contexts.get(host)
            if ctx is None:
                ctx = await self._browser.new_context()
                self._contexts[host] = ctx
            return ctx

    @asynccontextmanager
    async def new_page(self, url: str):
        await self._start()
        host = urlparse(url).netloc
        ctx = await self._context(host)
        page = await ctx.new_page()
        try:
            await page.goto(url, timeout=self._timeout * 1000, wait_until="domcontentloaded")
            await page.wait_for_timeout(800)
            yield page
        finally:
            await page.close()

    async def aclose(self):
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()
        self._browser = None
        self._pw = None
        self._contexts.clear()


class _CamoufoxEngine:
    def __init__(self, AsyncCamoufox, timeout: float) -> None:
        self._factory = AsyncCamoufox
        self._timeout = timeout
        self._session = None
        self._browser = None
        self._contexts: dict[str, object] = {}
        self._lock = asyncio.Lock()

    async def _start(self):
        async with self._lock:
            if self._browser is None:
                self._session = self._factory(headless=True)
                self._browser = await self._session.__aenter__()

    async def _context(self, host: str):
        async with self._lock:
            ctx = self._contexts.get(host)
            if ctx is None:
                ctx = self._browser  # Camoufox 自身充当 context
                self._contexts[host] = ctx
            return ctx

    @asynccontextmanager
    async def new_page(self, url: str):
        await self._start()
        host = urlparse(url).netloc
        ctx = await self._context(host)
        page = await ctx.new_page()
        try:
            await page.goto(url, timeout=self._timeout * 1000, wait_until="domcontentloaded")
            await page.wait_for_timeout(800)
            yield page
        finally:
            await page.close()

    async def aclose(self):
        if self._session is not None:
            await self._session.__aexit__(None, None, None)
        self._session = None
        self._browser = None
        self._contexts.clear()
