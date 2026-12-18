"""核心组件单元测试。"""
import time

import pytest
from pydantic import BaseModel

from scraper_kit.core import Checkpoint, RateLimiter, parse_html, validate


def test_parse_html():
    html = "<html><body><div class='t'>A</div><div class='t'>B</div></body></html>"
    assert parse_html(html, ".t") == ["A", "B"]


def test_parse_html_empty():
    assert parse_html("<html></html>", ".missing") == []


def test_rate_limiter():
    limiter = RateLimiter(min_interval=0.2)
    url = "https://example.com/a"
    start = time.time()
    limiter.wait(url)
    limiter.wait(url)
    assert time.time() - start >= 0.18


def test_checkpoint(tmp_path):
    path = tmp_path / "cp.jsonl"
    cp = Checkpoint(path)
    assert "https://a.com" not in cp
    cp.add("https://a.com")
    assert "https://a.com" in cp
    cp2 = Checkpoint(path)
    assert "https://a.com" in cp2


class Item(BaseModel):
    name: str
    count: int


def test_validate_ok():
    result = validate([{"name": "x", "count": 1}], Item)
    assert result[0].name == "x"


def test_validate_fail():
    with pytest.raises(ValueError, match="第 1 条记录校验失败"):
        validate([{"name": "x", "count": "bad"}], Item)
