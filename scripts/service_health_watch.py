"""Check one public health endpoint without masking platform rate limits."""

import json
import os
import sys
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ATTEMPTS = 5
REQUEST_TIMEOUT = 40
BACKOFF_SECONDS = (20, 40, 60, 80)
MAX_RETRY_AFTER = 90


def retry_delay(header, attempt, now=None):
    """Return a delay, or None when Retry-After exceeds our retry budget."""
    fallback = BACKOFF_SECONDS[attempt - 1]
    if not header:
        return fallback
    try:
        if header.strip().isdigit():
            seconds = int(header.strip())
        else:
            deadline = parsedate_to_datetime(header)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            seconds = max(0, int((deadline - (now or datetime.now(timezone.utc))).total_seconds() + 0.999))
    except (TypeError, ValueError, OverflowError):
        return fallback
    if seconds > MAX_RETRY_AFTER:
        return None
    return max(1, seconds)


def probe(url):
    request = Request(url, headers={"User-Agent": "gestionale-service-health-watch/1"})
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            code = response.status
            headers = response.headers
            body = response.read(65537)
    except HTTPError as exc:
        return exc.code, exc.headers, False
    except (URLError, TimeoutError, OSError) as exc:
        print(f"Request failed: {exc}", flush=True)
        return 0, {}, False

    healthy = False
    if code == 200 and len(body) <= 65536:
        try:
            data = json.loads(body)
            healthy = data.get("status") == "ok" and data.get("database") == "ok"
        except (UnicodeDecodeError, ValueError, AttributeError):
            pass
    return code, headers, healthy


def check_service(label, url, probe_fn=probe, sleep_fn=time.sleep):
    codes = []
    for attempt in range(1, ATTEMPTS + 1):
        code, headers, healthy = probe_fn(url)
        if healthy:
            print(f"Verified {label} health (HTTP 200, database OK)", flush=True)
            return 0
        codes.append(code)
        routing = headers.get("X-Render-Routing")
        detail = f", Render routing: {routing}" if routing else ""
        print(f"Health not confirmed for {label} (attempt {attempt}/{ATTEMPTS}, HTTP {code or 'no response'}{detail})", flush=True)
        if attempt == ATTEMPTS:
            break
        if code == 429:
            delay = retry_delay(headers.get("Retry-After"), attempt)
            if delay is None:
                print(f"{label}: Retry-After exceeds {MAX_RETRY_AFTER} seconds; stopping retries", flush=True)
                break
        else:
            delay = 12
        sleep_fn(delay)

    if codes and all(code == 429 for code in codes):
        message = f"{label} health unverified: HTTP 429 rate limiting blocked every probe"
    else:
        message = f"{label} health failed verification: responses {codes}"
    print(f"::error title={label} health check::{message}", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write(f"- **{label}:** {message}\n")
    return 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in {"production", "staging"}:
        raise SystemExit("usage: service_health_watch.py {production|staging} URL")
    raise SystemExit(check_service(sys.argv[1], sys.argv[2]))
