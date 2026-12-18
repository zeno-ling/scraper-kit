# scraper-kit

分层爬虫工具集，遵循 2026 年爬虫最佳实践：优先 API、robots.txt 合规、按主机限速、指数退避重试、断点续跑、写入前校验、分层升级到浏览器。

## 安装

```bash
uv sync
uv run patchright install chromium       # 浏览器渲染层（Patchright）
uv run camoufox fetch                    # 反指纹浏览器（可选，需 GitHub 网络）
```

国内网络下载 Camoufox 浏览器本体若超时，可设置代理后重试（用完取消）：

```bash
export http_proxy=http://127.0.0.1:7897 https_proxy=http://127.0.0.1:7897
uv run camoufox fetch
unset http_proxy https_proxy
```

## 异步并发（推荐）

0.2.0 起核心为 asyncio，`Fetcher`/`scrape` 保留为同步薄包装（deprecated，不可在已运行的事件循环内调用）。

```python
import asyncio
from scraper_kit import AsyncFetcher, acrawl, CrawlConfig

async def main():
    cfg = CrawlConfig(concurrency=5, min_interval=1.0)
    records = await acrawl(
        ["https://quotes.toscrape.com/"],
        config=cfg,
    )
    print(len(records))

    fetcher = AsyncFetcher(config=cfg)
    try:
        html = await fetcher.fetch("https://example.com")          # HTTP
        html = await fetcher.fetch("https://example.com", tls=True)    # TLS 指纹
        html = await fetcher.fetch("https://example.com", render=True)  # 浏览器渲染
        html = await fetcher.fetch("https://example.com", stealth=True) # 反指纹浏览器
    finally:
        await fetcher.aclose()

asyncio.run(main())
```

并发由 `concurrency` 控制，同一主机按 `min_interval` 与 `Crawl-delay` 限速；Patchright 与 Camoufox 各自懒启动一个实例、按主机复用 context，退出时 `aclose()` 统一回收。校验逐条进行，坏记录只跳过自身，不影响已抓取的断点。

## 分层策略

| 层级 | 触发条件 | 实现 |
| :--- | :--- | :--- |
| HTTP | 静态页面 | `httpx` |
| TLS 指纹 | 检测客户端指纹 | `curl_cffi`（`fetch(url, tls=True)`） |
| 浏览器渲染 | JavaScript 动态内容 | `Patchright` / `Playwright`（`fetch(url, render=True)`） |
| 反指纹浏览器 | 强指纹检测 | `Camoufox`（`fetch(url, render=True, stealth=True)`） |

## 快速开始

```python
from pydantic import BaseModel, HttpUrl
from scraper_kit import Fetcher, parse_html, scrape

class Quote(BaseModel):
    text: str
    author: str

def extract(html: str, url: str) -> dict:
    texts = parse_html(html, ".quote .text")
    return {"text": texts[0] if texts else "", "author": "unknown", "url": url}

records = scrape(
    ["https://quotes.toscrape.com/"],
    model=Quote,
    extractor=extract,
    min_interval=1.0,
)
print(records)
```

单独抓取：

```python
from scraper_kit import Fetcher

fetcher = Fetcher(min_interval=1.0)
html = fetcher.fetch("https://example.com")           # HTTP
html = fetcher.fetch("https://example.com", tls=True)  # TLS 指纹伪装
html = fetcher.fetch("https://example.com", render=True)  # 浏览器渲染
fetcher.close()
```

## 核心组件

- `RobotsGuard`：按主机缓存 `robots.txt`（24 小时）并读取 `Crawl-delay`。
- `RateLimiter`：按主机限制最小请求间隔，自动叠加 `Crawl-delay`。
- `Checkpoint`：JSONL 断点，重复运行跳过已抓取 URL。
- `Fetcher`：三层抓取，内置 3 次指数退避重试与超时控制。
- `validate`：Pydantic 模型批量校验，失败报告具体行号。
- `parse_html`：selectolax CSS 选择器解析。

## 合规

默认遵守 `robots.txt`，标识 User-Agent，按主机限速。抓取前确认目标站点的服务条款与数据合规要求，优先使用官方 API。
