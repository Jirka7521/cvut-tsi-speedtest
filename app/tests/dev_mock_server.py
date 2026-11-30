"""Dev-only mock server for the static frontend (stdlib only).

    cd app && python3 -m tests.dev_mock_server 8099
    # or: python3 tests/dev_mock_server.py 8099
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

from speedtest.slots import slot_times  # noqa: E402
from speedtest.stats import overview, exclusion  # noqa: E402

STATIC = APP / "static"
FIXTURE = APP / "tests" / "fixtures" / "sample_measurements.json"
SLOTS = slot_times("0-22/2", 55)
RECORDS = sorted(json.loads(FIXTURE.read_text())["records"], key=lambda r: r["started_at"])
SETTINGS = {
    "name": "", "provider": "", "technology": "", "advertised_up_mbps": None,
    "advertised_down_mbps": None, "bdr_up_mbps": None, "bdr_down_mbps": None, "netmeter_url": "",
    "other_limit_mbps": None, "other_limit_during": False,
}
T0 = time.time()
FORCED_RUN_UNTIL = 0.0
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}


def running() -> bool:
    return time.time() < FORCED_RUN_UNTIL or int(time.time() - T0) % 40 >= 20


def status() -> dict:
    now = datetime.now(ZoneInfo("Europe/Prague"))
    run = running()
    phase = None
    if run:
        phase = "baseline" if int(time.time()) % 10 < 5 else "testing"
    return {
        "now": now.isoformat(), "running": run, "phase": phase, "current_id": None,
        "next_run": now.replace(hour=14, minute=55, second=0, microsecond=0).isoformat(),
        "next_slot": "14:55", "manual_allowed": not run, "manual_block_reason": None,
        "last_record_id": RECORDS[-1]["id"] if RECORDS else None, "version": "dev-mock",
        "unifi_configured": True, "slot_times": SLOTS,
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode())

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/":
            return self._send(200, (STATIC / "index.html").read_bytes(), TYPES[".html"])
        if path.startswith("/static/"):
            f = (STATIC / path[len("/static/"):]).resolve()
            if STATIC.resolve() in f.parents and f.is_file():
                return self._send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))
            return self._json({"detail": "not found"}, 404)
        if path == "/healthz":
            return self._json({"ok": True})
        if path == "/api/status":
            return self._json(status())
        if path == "/api/measurements":
            return self._json({"records": [{**r, "excluded": exclusion(r, SETTINGS)} for r in RECORDS]})
        if path == "/api/summary":
            return self._json(overview(RECORDS, SLOTS, SETTINGS))
        if path == "/api/settings":
            return self._json(SETTINGS)
        if path == "/export.json":
            return self._send(200, json.dumps({"schema_version": 1, "records": RECORDS}).encode(),
                              extra={"Content-Disposition": 'attachment; filename="measurements.json"'})
        if path == "/export.xlsx":
            return self._json({"detail": "not available in mock"}, 404)
        self._json({"detail": "not found"}, 404)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self) -> None:  # noqa: N802
        global FORCED_RUN_UNTIL
        if self.path == "/api/run":
            if running():
                return self._json({"detail": "A test is already running"}, 409)
            FORCED_RUN_UNTIL = time.time() + 12
            return self._json({"accepted": True, "id": "mock"}, 202)
        self._json({"detail": "not found"}, 404)

    def do_PUT(self) -> None:  # noqa: N802
        if self.path == "/api/settings":
            try:
                body = self._body()
            except ValueError:
                return self._json({"detail": "invalid JSON"}, 422)
            for k in ("advertised_up_mbps", "advertised_down_mbps", "bdr_up_mbps", "bdr_down_mbps", "other_limit_mbps"):
                v = body.get(k)
                if v in (None, ""):
                    body[k] = None
                    continue
                try:
                    body[k] = float(str(v).replace(",", "."))
                except ValueError:
                    return self._json({"detail": f"{k} must be a number"}, 422)
                if body[k] < 0:
                    return self._json({"detail": f"{k} must be a non-negative number"}, 422)
            SETTINGS.update({k: v for k, v in body.items() if k in SETTINGS})
            return self._json(SETTINGS)
        self._json({"detail": "not found"}, 404)

    def log_message(self, fmt, *args) -> None:
        sys.stderr.write("%s\n" % (fmt % args))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    print(f"mock server on http://127.0.0.1:{port}/")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
