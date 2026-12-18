"""CrawlConfig 默认值测试。"""
from scraper_kit.config import CrawlConfig


def test_config_defaults():
    c = CrawlConfig()
    assert c.concurrency == 5 and c.min_interval == 1.0
    assert c.retries == 3 and c.respect_delay is True
    assert c.respect_robots is True
