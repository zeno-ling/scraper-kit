"""同步 API 兼容测试。"""
import inspect

from scraper_kit import (
    AsyncFetcher,
    CrawlConfig,
    Fetcher,
    acrawl,
    scrape,
)


def test_sync_fetcher_still_works():
    f = Fetcher(min_interval=0.1)
    assert f is not None
    f.close()


def test_public_async_api_exported():
    assert inspect.iscoroutinefunction(AsyncFetcher.fetch)
    assert inspect.iscoroutinefunction(acrawl)
    assert CrawlConfig().concurrency == 5


def test_scrape_sync_wrapper():
    result = scrape(["https://example.invalid"], min_interval=0.01)
    assert isinstance(result, list)
