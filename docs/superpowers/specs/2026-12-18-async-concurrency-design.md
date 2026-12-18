# scraper-kit 异步并发重构设计

日期：2026-12-18

## 意图与原因

`scraper-kit` 0.1.0 目前是单线程同步实现：每请求新建并关闭浏览器、`scrape()` 串行循环、限速用 `time.sleep`。README 宣称的 stealth 入口、断点续跑、全层重试实际并未接通。用户选择「大改」方向：重构成异步核心 + 浏览器复用，目标是单机大规模并发抓取，同时保留 2026 爬虫合规实践（robots.txt、按主机限速、指数退避、断点、校验、分层升级）。

## 目标

- 核心抓取改为 asyncio：`httpx.AsyncClient`、`curl_cffi.requests.AsyncSession`、`patchright.async_api`、`camoufox.async_api.AsyncCamoufox`。
- 浏览器复用：单一 playwright 实例 + 单一 browser 懒启动，按主机复用 `BrowserContext`，请求内只开廉价 `page`；统一退出清理。
- 并发调度：全局 `asyncio.Semaphore` 控并发，per-host 异步限速，批量 `asyncio.gather`。
- 接通 README 承诺：`fetch(..., stealth=True)` 可达、Checkpoint 真正接入批量流程、TLS/浏览器层也走重试、`scrape` 能传层级参数。
- 保留合规：robots.txt 缓存与 `Crawl-delay`、按主机限速、3 次指数退避、写入前 Pydantic 校验。
- 旧同步 API 保留为薄包装（`asyncio.run`），标记 deprecated，不破坏现有 6 个测试与 README 示例。

## 非目标

- 不做分布式（多机、队列、去重后端）；仅单机 asyncio 并发。
- 不破解验证码、不做 JS 逆向、不绕过登录墙。
- 不保证任何特定站点的可抓性；违反目标站服务条款不在范围内。
- 不改 `parse_html` / `validate` 的语义。

## 反目标（做了就算失败）

- 为并发牺牲合规：限速与 robots.txt 不能因为并发而失效或竞态。
- 浏览器复用导致跨站 cookie / 缓存串号：必须按主机隔离 context。
- 破坏性删除同步 API 而不给迁移路径。
- 重试只包 HTTP 层，TLS / 浏览器层裸奔。

## 约束

- Python >= 3.14，uv 管理依赖（现有 `uv.lock`）。
- 现有依赖已确认提供异步接口：`httpx.AsyncClient`、`curl_cffi.requests.AsyncSession`、`patchright.async_api.async_playwright`、`camoufox.async_api.AsyncCamoufox`。
- `camoufox` 当前导入触发 FutureWarning（已改名 camoucat）；本次不改依赖名，仅记录。
- 测试依赖：`pytest`，本次新增 `pytest-asyncio` 到 dev group。
- 保持现有 6 个测试通过（同步包装保证）。

## 方案

### 方案 A：异步核心 + 同步薄包装（推荐）

`async` 作为一等 API（`AsyncFetcher` / `acrawl`），同步 `Fetcher` / `scrape` 退化为 `asyncio.run` 包装并标注 deprecated。浏览器用单 browser + per-host context 池。改动集中在 `core.py`，新增少量模块。

- 优点：一次实现覆盖两种调用方；现有用户与测试不破；并发能力完整。
- 缺点：需维护一层包装；同步包装无法在已有事件循环内调用（文档说明）。

### 方案 B：纯异步，删除同步 API

只保留 `async` 接口，同步用户必须迁移。

- 优点：无包装层，代码最干净。
- 缺点：破坏现有 6 个测试与 README 示例；用户未要求破坏性变更；不符「保留迁移路径」的反目标。

### 方案 C：worker 队列 + 多进程

producer 产 URL，固定数量 worker 消费，多进程跑浏览器。

- 优点：CPU 密集解析可并行。
- 缺点：爬虫主要是 IO 密集，进程间限速/断点/浏览器共享复杂；超出「单机 asyncio 并发」范围。

选择方案 A：用户要的是大规模并发且已有同步用户，A 在能力与兼容间最平衡。

## 已定技术决策

- 并发模型：`asyncio.Semaphore(concurrency)` 限制同时在途请求；per-host `asyncio.Lock` + 时间戳实现异步限速，叠加 `Crawl-delay`。
- 浏览器复用：懒启动单个 playwright + browser（Patchright）；`dict[host, BrowserContext]` 复用；每请求新建 page 并在结束后关闭；`aclose()` 统一回收。引擎的懒启动与 per-host context 创建用 `asyncio.Lock` 双重检查保护，避免并发首次请求启动多个 browser 进程（进程泄漏 + 破坏单例目标）。Patchright 与 Camoufox 是两个独立引擎，不共用 browser：`stealth=True` 走第二个懒启动的 `AsyncCamoufox` browser，配自己的 per-host context 池，由同一个 `aclose()` 一并回收。两层共享 semaphore 但各自隔离 cookie/缓存。
- 重试：`tenacity.AsyncRetrying` 包住所有抓取层（HTTP/TLS/render/stealth），3 次指数退避，`reraise=True`。重试谓词只匹配 `Exception` 且排除 `PermissionError`（robots 禁止）与 `ValueError`（断点命中/参数错误），因此 `asyncio.CancelledError`（Python 3.8+ 为 BaseException）不被吞掉，可正常取消；其余网络与浏览器异常纳入重试。
- robots.txt：`AsyncRobotsGuard` 用 `AsyncClient` 获取，缓存 24h，按 `user_agent` 匹配 `Crawl-delay`；用 per-host lock 防并发重复拉取。
- 校验策略：`acrawl` 逐条 `model.model_validate`，不调用整批 `validate()`。某条记录校验失败只跳过该条并打印警告（含 URL 与记录索引），其余照常入库、照常记断点；断点续跑不会因一条坏数据重抓全部。提取器异常同样只跳过该条。公开的 `validate()` 函数语义不变，整批校验行为保留给直接调用者。
- Checkpoint：`acrawl` 独占断点写入，只在单条 URL 的「抓取 + 提取 + 校验」全部成功后才记录该 URL；`AsyncFetcher` 自身不写断点（避免坏记录在校验前被记入、resume 时永久跳过）。写入用 asyncio.Lock 串行化，保证并发下 JSONL 完整。
- 配置：新增 `CrawlConfig` dataclass 收敛 concurrency / min_interval / timeout / retries 等参数；`respect_robots` 与 `respect_delay` 是两个独立开关——关闭 Crawl-delay 不会顺带关闭 robots.txt 合规检查；`Fetcher`/`scrape` 关键字参数继续兼容。
- 公开 API：`fetch(url, *, render=False, tls=False, stealth=False)`；`acrawl` 支持上述层级参数；保留 `scrape` 同步入口。

## 留给 builder 的部分

- 具体函数拆分与文件布局（建议 `core.py` 保留入口，新增 `async_core.py`、`browser.py`、`robots.py` 等，以实际可读性为准）。
- 测试用本地 HTTP fixture 还是公开示例站，由 builder 按稳定性决定；至少覆盖：异步抓取、并发限速、stealth 入口可达、checkpoint 并发安全、同步包装兼容。
- 文档与 README 更新由 builder 一并完成。

## 验收标准

- `uv run pytest -q` 全绿（含新增异步测试）。
- README 的同步示例原样可跑。
- 一个并发示例：对多 URL 抓取，实测总耗时显著小于串行（`concurrency=5` 下对含延迟的本地 fixture 验证）。
- 限速生效：同一主机并发请求的实测间隔 >= `min_interval`。
- `fetch(url, stealth=True)` 可真正调用到 Camoufox 路径（用 mock 或 spy 验证，不强依赖浏览器二进制）。
