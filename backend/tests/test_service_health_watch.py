"""Exercise the monitoring outcomes without contacting live services."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from scripts import service_health_watch as watch


def test_rate_limit_recovery_respects_retry_after(capsys):
    responses = iter(
        [
            (429, {"Retry-After": "35"}, False),
            (200, {}, True),
        ]
    )
    sleeps = []

    assert watch.check_service("production", "https://example.test/api/", lambda _: next(responses), sleeps.append) == 0
    assert sleeps == [35]
    assert "Verified production health" in capsys.readouterr().out


def test_persistent_rate_limit_fails_with_distinct_reason(capsys):
    sleeps = []

    assert watch.check_service("staging", "https://example.test/api/", lambda _: (429, {}, False), sleeps.append) == 1
    assert sleeps == [20, 40, 60, 80]
    assert "staging health unverified: HTTP 429" in capsys.readouterr().out


def test_mixed_failures_are_not_mislabeled_as_rate_limit(capsys):
    responses = iter([(429, {}, False), (503, {}, False)] * 3)

    assert watch.check_service("production", "https://example.test/api/", lambda _: next(responses), lambda _: None) == 1
    assert "health failed verification" in capsys.readouterr().out


def test_retry_after_date_and_excessive_delay():
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert watch.retry_delay(format_datetime(now + timedelta(seconds=45)), 1, now=now) == 45
    assert watch.retry_delay("120", 1, now=now) is None
    assert watch.retry_delay("invalid", 2, now=now) == 40


def test_probe_reads_real_http_response():
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/limited":
                self.send_response(429)
                self.send_header("Retry-After", "60")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok","database":"ok"}')

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        code, headers, healthy = watch.probe(base_url + "/limited")
        assert (code, headers.get("Retry-After"), healthy) == (429, "60", False)
        code, _, healthy = watch.probe(base_url + "/healthy")
        assert (code, healthy) == (200, True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
