"""端到端：真实本地 HTTP 服务上验证并发与同主机限速。"""
import http.server
import threading
import time

import pytest

from scraper_kit.async_core import acrawl


def start_server():
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(time.monotonic())
            time.sleep(0.1)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body>ok</body></html>")

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, hits


@pytest.mark.asyncio
async def test_e2e_concurrency():
    srv, hits = start_server()
    port = srv.server_port
    start = time.monotonic()
    await acrawl(
        [f"http://127.0.0.1:{port}/p{i}" for i in range(3)],
        concurrency=3,
        min_interval=0.01,
        respect_delay=False,
        respect_robots=False,
    )
    elapsed = time.monotonic() - start
    assert elapsed < 0.28, f"并发未生效: {elapsed}"
    srv.shutdown()
    srv.server_close()


@pytest.mark.asyncio
async def test_e2e_same_host_rate_limit():
    srv, hits = start_server()
    port = srv.server_port
    await acrawl(
        [f"http://127.0.0.1:{port}/p{i}" for i in range(3)],
        concurrency=3,
        min_interval=0.15,
        respect_delay=False,
        respect_robots=False,
    )
    gaps = [b - a for a, b in zip(hits, hits[1:])]
    assert len(gaps) == 2, hits
    assert all(g >= 0.14 for g in gaps), gaps
    srv.shutdown()
    srv.server_close()
