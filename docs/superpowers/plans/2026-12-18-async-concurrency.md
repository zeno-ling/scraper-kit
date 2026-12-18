# scraper-kit 异步并发重构 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 scraper-kit 重构成异步核心 + 浏览器复用 + 单机并发抓取，保留同步薄包装兼容现有调用。

**Architecture:** 按职责拆成 config / robots / browser / async_core 四个新模块，core.py 退化为同步包装层；异步层用 asyncio.Semaphore 控全局并发、per-host Lock + 时间戳限速，浏览器按引擎各自懒启动一个实例并按主机复用 context。校验改为逐条，失败只跳过该条并照常记断点。

**Tech Stack:** Python 3.14、asyncio、httpx.AsyncClient、curl_cffi.AsyncSession、patchright.async_api、camoufox.async_api、tenacity.AsyncRetrying、pydantic、selectolax、pytest-asyncio。

**Spec:** docs/superpowers/specs/2026-12-18-async-concurrency-design.md

## Global Constraints

- Python >= 3.14，uv 管理依赖。
- 不改 `parse_html` / `validate` 的现有语义；公开 `validate()` 保持整批校验行为。
- 现有 6 个测试必须继续通过；README 同步示例原样可跑。
- 不修改依赖包名（`camoufox` 的 FutureWarning 仅记录）。
- 合规不可让步：限速与 robots.txt 在并发下必须生效且无竞态；按主机隔离浏览器 context。
- 重试排除 `PermissionError`（robots 禁止）和 `ValueError`（断点命中/参数错误），其余网络与浏览器异常重试 3 次指数退避。

## Review Focus

- 并发下同一主机的请求间隔小于 `min_interval`，或绕过了 `Crawl-delay` —— 每个 AsyncFetcher 实例内 per-host 限速锁必须覆盖所有层级请求；Task 2 用时间断言测。
- 某条记录校验失败导致整批重抓或断点写错 —— acrawl 逐条校验、只跳过坏记录；Task 4 用混合好坏数据测断点内容。
- stealth 请求与非 stealth 请求共享浏览器导致 cookie/缓存串号 —— 两套引擎各自独立 browser 与 context 池；Task 3 用 spy 断言走不同实例。
- `fetch(url, stealth=True)` 实际没走到 Camoufox —— 用 spy 替换适配器断言调用路径；Task 3 测。
- 同步包装在已有事件循环里被调用导致 RuntimeError —— 文档说明限制；Task 6 用 `asyncio.run` 包装并写清用法，正文标注不可在循环内调用。

---

### Task 1: 依赖与配置骨架

**Files:**
- Modify: `pyproject.toml`
- Create: `src/scraper_kit/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: 无
- Produces: `CrawlConfig(concurrency: int = 5, min_interval: float = 1.0, timeout: float = 20.0, retries: int = 3, cache_ttl: float = 86400.0, respect_delay: bool = True, user_agent: str = DEFAULT_UA)`

- [ ] **Step 1: 加入 pytest-asyncio 依赖**

在 `pyproject.toml` 的 `dev` group 加 `"pytest-asyncio>=1.2.0"`，运行 `uv lock` 更新 `uv.lock`。

- [ ] **Step 2: 写 CrawlConfig 的失败测试**

```python
from scraper_kit.config import CrawlConfig

def test_config_defaults():
    c = CrawlConfig()
    assert c.concurrency == 5 and c.min_interval == 1.0
    assert c.retries == 3 and c.respect_delay is True
```

- [ ] **Step 3: 运行确认失败**

Run: `uv run pytest tests/test_config.py -q`
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 4: 实现 CrawlConfig**

在 `src/scraper_kit/config.py` 定义 dataclass，字段默认值与 Interfaces 一致，`DEFAULT_UA` 从 core 移入或重新定义（保持字符串一致）。

- [ ] **Step 5: 运行确认通过并提交**

Run: `uv run pytest -q`
Expected: 全部 PASS
Commit: `git add pyproject.toml uv.lock src/scraper_kit/config.py tests/test_config.py && git commit -m "feat: add CrawlConfig and async test deps"`

---

### Task 2: 异步限速器

**Files:**
- Create: `src/scraper_kit/rate.py`
- Test: `tests/test_rate.py`

**Interfaces:**
- Consumes: `CrawlConfig.min_interval`（Task 1）
- Produces: `AsyncRateLimiter(min_interval: float)`, `await wait(url: str, extra_delay: float = 0.0) -> None`

- [ ] **Step 1: 写测试**

```python
import asyncio, time
from scraper_kit.rate import AsyncRateLimiter

async def test_async_rate_limiter_same_host():
    limiter = AsyncRateLimiter(min_interval=0.2)
    start = time.monotonic()
    await asyncio.gather(*[limiter.wait("https://a.com/p") for _ in range(3)])
    assert time.monotonic() - start >= 0.4
```

另加测试：不同主机互不阻塞；`extra_delay` 叠加生效。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_rate.py -v`
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: 实现**

`asyncio.Lock` 保护 per-host 时间戳字典；持锁计算 `now - last`，不足则 `await asyncio.sleep(diff)`；更新 `last` 为实际完成时间。锁按 host 粒度（用 `dict[str, asyncio.Lock]`）避免不同主机互相阻塞。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_rate.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/scraper_kit/rate.py tests/test_rate.py && git commit -m "feat: async per-host rate limiter"
```

---

### Task 3: 异步 robots.txt 守卫

**File:** Create `src/scraper_kit/robots.py`

**Interfaces:**
- Consumes: `DEFAULT_UA`（core.py）、`httpx.AsyncClient`
- Produces: `AsyncRobotsGuard(user_agent=DEFAULT_UA, cache_ttl=86400)`, `await allowed(url) -> bool`, `await delay(url) -> float`, `await check(url) -> None`

- [ ] **Step 1: 写测试（mock AsyncClient）**

```python
import pytest
from scraper_kit.robots import AsyncRobotsGuard

@pytest.mark.asyncio
async def test_robots_check_forbidden(monkeypatch):
    class FakeResp:
        status_code = 200
        text = "User-agent: *\nDisallow: /private"
    class FakeClient:
        async def get(self, url, headers): return FakeResp()
    g = AsyncRobotsGuard()
    g._client = FakeClient()
    with pytest.raises(PermissionError):
        await g.check("https://x.com/private")
```

另加测试：24h 内同主机只请求一次 robots（并发 gather 下计数为 1）；`Crawl-delay: 2` 被 `delay()` 返回。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_robots.py -v`
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: 实现**

结构对齐现有 `RobotsGuard`：per-host `(timestamp, parser, crawl_delay)` 缓存；per-host `asyncio.Lock` 防并发重复拉取；`get_crawl_delay(user_agent)` 匹配具体 UA 而非写死 `*`；异常时按允许全部处理（与现有行为一致）。`_client` 用 `httpx.AsyncClient(timeout=10, follow_redirects=True)`，`aclose()` 关闭。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_robots.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/scraper_kit/robots.py tests/test_robots.py && git commit -m "feat: async robots.txt guard with per-host cache"
```

---

### Task 4: 浏览器池（复用 + 隔离 + stealth）

**Files:**
- Create: `src/scraper_kit/browser.py`
- Test: `tests/test_browser.py`

**Interfaces:**
- Consumes: `CrawlConfig.timeout`
- Produces:
  - `BrowserPool(timeout: float, patchright_factory=None, camoufox_factory=None)`
  - `async get_page(url: str, stealth: bool = False) -> AsyncContextManager[Page]`
  - `async aclose() -> None`
  - 内部：`_pw`, `_pw_browser`, `_camoufox`，以及两套 `dict[host, context]`

- [ ] **Step 1: 写测试（注入 factory spy，不依赖真实浏览器）**

```python
import pytest
from scraper_kit.browser import BrowserPool

@pytest.mark.asyncio
async def test_stealth_uses_separate_engine():
    calls = []
    def pw_factory():
        calls.append("patchright")
        class Ctx:
            async def new_page(self): return object()
        class B:
            async def new_context(self): return Ctx()
        class PW:
            async def start(self):
                return type("S", (), {"chromium": type("C", (), {"launch": staticmethod(lambda **k: asyncio.sleep(0, result=B()))})()})()
        return PW()
    def cf_factory():
        calls.append("camoufox")
        class Ctx:
            async def new_page(self): return object()
        class CF:
            async def __aenter__(self): return self
            async def new_context(self): return Ctx()
        return CF()
    pool = BrowserPool(20, patchright_factory=pw_factory, camoufox_factory=cf_factory)
    async with pool.get_page("https://a.com", stealth=False): pass
    async with pool.get_page("https://a.com", stealth=True): pass
    assert "patchright" in calls and "camoufox" in calls
    await pool.aclose()
```

另加测试：同一主机两次调用复用同一 context（spy 计数）；不同主机得不同 context；`aclose()` 关闭两个引擎。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_browser.py -v`
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: 实现**

`get_page` 返回 async context manager：`__aenter__` 按 stealth 选引擎、按 host 取或建 context、建 page 返回；`__aexit__` 关 page 不关 context。`aclose()` 关两个 browser 与 playwright。不要为 Camoufox 套 Patchright 的 context API；两个工厂默认分别是 `patchright.async_api.async_playwright` 与 `camoufox.async_api.AsyncCamoufox`，测试时可由构造参数替换。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_browser.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/scraper_kit/browser.py tests/test_browser.py && git commit -m "feat: browser pool with per-host contexts and separate stealth engine"
```

---

### Task 5: 异步抓取器与重试

**Files:**
- Create: `src/scraper_kit/async_core.py`
- Test: `tests/test_async_fetcher.py`

**Interfaces:**
- Consumes: `CrawlConfig`（Task 1）、`AsyncRateLimiter`（Task 2）、`AsyncRobotsGuard`（Task 3）、`BrowserPool`（Task 4）
- Produces:
  - `AsyncFetcher(config: CrawlConfig | None = None, checkpoint: Checkpoint | None = None)`
  - `await fetch(url, *, render=False, tls=False, stealth=False) -> str`
  - `async aclose() -> None`
  - 内部方法 `_get_http`, `_fetch_tls`, `_fetch_browser` 均由 tenacity 包装

- [ ] **Step 1: 写测试（注入假传输层）**

```python
import pytest
from scraper_kit.async_core import AsyncFetcher

@pytest.mark.asyncio
async def test_fetch_layers_dispatch(spy):
    f = AsyncFetcher()
    f._get_http = spy("http")
    f._fetch_tls = spy("tls")
    f._fetch_browser = spy("browser")
    await f.fetch("https://a.com")
    await f.fetch("https://a.com", tls=True)
    await f.fetch("https://a.com", render=True)
    assert spy.calls == ["http", "tls", "browser"]
```

另加测试：`PermissionError` 只调用一次不重试；`ValueError` 同；模拟网络异常恰好重试 3 次；断点命中 URL 抛 `ValueError` 且无网络调用；stealth 参数透传给 browser 层。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_async_fetcher.py -v`
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: 实现**

`fetch` 顺序：断点命中检查（抛 `ValueError`）→ robots `check`（抛 `PermissionError`）→ `limiter.wait(url, await guard.delay(url) if respect_robots else 0)` → semaphore 包裹层级调用 → 成功后 checkpoint.add。层级选择互斥：`stealth=True` 优先走 browser 层并传 `stealth=True` 给 BrowserPool；否则 `render=True` 走 Patchright browser；否则 `tls=True` 走 curl_cffi；否则 HTTP。重试谓词：`retry_if_exception(lambda e: not isinstance(e, (PermissionError, ValueError)))`，`stop_after_attempt(config.retries)`, `wait_exponential(multiplier=1, min=1, max=10)`, `reraise=True`。各层用 config 里的 timeout/UA。`aclose()` 关 http client、robots client、browser pool。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_async_fetcher.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/scraper_kit/async_core.py tests/test_async_fetcher.py && git commit -m "feat: async fetcher with layered retry and checkpoint"
```

---

### Task 6: 批量并发与逐条校验

**Files:**
- Modify: `src/scraper_kit/async_core.py`
- Create: `tests/test_acrawl.py`

**Interfaces:**
- Consumes: `AsyncFetcher`（Task 5）、`Checkpoint`（core.py）、Pydantic model
- Produces: `await acrawl(urls: Iterable[str], extractor: Callable[[str, str], dict] | None, model: type[BaseModel] | None, **kwargs) -> list[dict]`

- [ ] **Step 1: 写测试**

```python
import asyncio, time
import pytest
from pydantic import BaseModel
from scraper_kit.async_core import acrawl

class Item(BaseModel):
    name: str
    count: int

@pytest.mark.asyncio
async def test_acrawl_concurrent_and_skip_bad(tmp_path):
    async def fake_fetch(u): await asyncio.sleep(0.1); return u
    seen = []
    def extract(html, url):
        return {"name": url, "count": 1 if "good" in url else "bad"}
    result = await acrawl(
        ["https://a.com/good1", "https://a.com/good2", "https://a.com/bad"],
        extractor=extract, model=Item, _fetch=fake_fetch, checkpoint_path=tmp_path / "cp.jsonl",
    )
    assert len(result) == 2
    assert "bad" not in (tmp_path / "cp.jsonl").read_text()
```

另加测试：`concurrency=5` 对含 0.1s 延迟的 3 个 URL 总耗时 < 0.25s；`render/tls/stealth` 参数透传到 fetch。

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/test_acrawl.py -v`
Expected: FAIL with ImportError

- [ ] **Step 3: 实现**

`acrawl` 用 `asyncio.gather` 跑每 URL 的协程（内部捕获 `ValueError`/`PermissionError` 并打印跳过，与现有 scrape 行为一致）；每条抓取结果经 extractor 后 `model.model_validate` 逐条校验，失败打印警告含 URL 与索引并 return None；全部成功后才 `checkpoint.add(url)`。返回 dict 列表。注入点 `_fetch` 仅供测试，默认用 AsyncFetcher.fetch。fetcher 在 `finally` 里 `aclose()`。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/test_acrawl.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/scraper_kit/async_core.py tests/test_acrawl.py && git commit -m "feat: acrawl with concurrency and per-record validation"
```

---

### Task 7: 同步包装兼容 + 公开 API + 文档

**Files:**
- Modify: `src/scraper_kit/core.py`（Fetcher/scrape 改为薄包装）、`src/scraper_kit/__init__.py`、`pyproject.toml`、`README.md`
- Test: `tests/test_core.py`（保留原测试），新增 `tests/test_compat.py`

**Interfaces:**
- Consumes: `AsyncFetcher`, `acrawl`（Task 5/6）
- Produces: 同名的 `Fetcher`, `scrape`, `RobotsGuard`, `RateLimiter`, `Checkpoint`, `parse_html`, `validate`；新导出 `AsyncFetcher`, `acrawl`, `CrawlConfig`

- [ ] **Step 1: 写兼容测试**

```python
def test_sync_fetcher_still_works():
    from scraper_kit import Fetcher, scrape, AsyncFetcher, acrawl, CrawlConfig
    f = Fetcher(min_interval=0.1)
    assert f is not None
    f.close()
    import inspect
    assert "stealth" in inspect.signature(AsyncFetcher.fetch).parameters
```

另加测试：`scrape` 对本地 fixture 返回 list，行为与原测试一致；README 首段示例原样执行。

- [ ] **Step 2: 运行确认失败（新测试）**

Run: `uv run pytest tests/test_compat.py -v`
Expected: FAIL with ImportError on `AsyncFetcher`

- [ ] **Step 3: 实现**

`core.py` 里 `Fetcher` 改为持有 `AsyncFetcher`，同步方法用 `asyncio.run` 包装；`scrape` 同理调用 `asyncio.run(acrawl(...))`，参数映射兼容旧关键字。`RobotsGuard`/`RateLimiter` 保留原同步实现供直接用户使用（Fetcher 内部不再依赖它们），标注 deprecated docstring。`__init__.py` 导出新增符号。`pyproject.toml` 的 description 从占位符改为真实描述。README 增加异步段与并发示例，保留原同步示例。

- [ ] **Step 4: 运行全部测试确认通过**

Run: `uv run pytest -q`
Expected: 全部 PASS（含原有 6 个）

- [ ] **Step 5: 手动验收**

Run:
```bash
uv run python -c "from scraper_kit import Fetcher, AsyncFetcher, acrawl, CrawlConfig; print('ok')"
```
Expected: 输出 `ok`

- [ ] **Step 6: Commit**

```bash
git add src/scraper_kit/core.py src/scraper_kit/__init__.py pyproject.toml README.md tests/test_compat.py && git commit -m "feat: sync wrappers, public async API, docs"
```

---

### Task 8: 并发与限速端到端验收

**Files:**
- Test: `tests/test_e2e.py`

**Interfaces:**
- Consumes: `acrawl`（Task 6）、本地 HTTP fixture

- [ ] **Step 1: 写一个带延迟的本地 fixture 服务测试**

```python
import asyncio, http.server, threading, time
import pytest
from scraper_kit.async_core import acrawl

HITS = []
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        HITS.append(time.monotonic())
        time.sleep(0.1)
        self.send_response(200); self.end_headers()
        self.wfile.write(b"<html>ok</html>")
    def log_message(self, *a): pass

@pytest.mark.asyncio
async def test_e2e_concurrency_and_rate(tmp_path):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    HITS.clear()
    start = time.monotonic()
    await acrawl([f"{base}/p{i}" for i in range(3)], concurrency=3, min_interval=0.15)
    elapsed = time.monotonic() - start
    assert elapsed < 0.4
    assert all(b - a >= 0.14 for a, b in zip(HITS, HITS[1:]))
    srv.shutdown()
```

- [ ] **Step 2: 运行确认通过**

Run: `uv run pytest tests/test_e2e.py -v`
Expected: PASS

- [ ] **Step 3: Commit**

```bash
git add tests/test_e2e.py && git commit -m "test: e2e concurrency and per-host rate limit"
```
