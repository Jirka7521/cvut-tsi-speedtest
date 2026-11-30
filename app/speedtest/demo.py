"""Synthetic measurement records (same schema as real ones) for tests and UI development.

    python -m speedtest.demo 14 > /tmp/demo.json      # 14 days of fake data
"""

from __future__ import annotations

import json
import random
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import quality
from .slots import slot_times


def _window(rng: random.Random, wan_dw: float, wan_up: float, self_dw: float, self_up: float,
            kind: str = "baseline") -> dict:
    w = {
        "wan_dw_mbps": round(wan_dw, 2),
        "wan_up_mbps": round(wan_up, 2),
        "self_dw_mbps": round(self_dw, 2),
        "self_up_mbps": round(self_up, 2),
        "other_dw_mbps": round(max(0.0, wan_dw - self_dw), 2),
        "other_up_mbps": round(max(0.0, wan_up - self_up), 2),
        "coverage": 1.0,
        "samples": rng.randint(2, 5),
    }
    if rng.random() < 0.04:  # now and then the router misses a heartbeat -> "nok"
        w["coverage"], w["samples"] = round(rng.uniform(0.3, 0.85), 2), 1
    w["verdict"], w["reasons"] = quality.fallback_assess(w, kind)
    w["low_confidence"] = w["verdict"] == quality.NOK
    return w


def make_record(
    rng: random.Random,
    start: datetime,
    trigger: str = "scheduled",
    status: str = "ok",
) -> dict:
    hour = start.hour
    evening = 1.0 - (0.25 if 18 <= hour <= 23 else 0.0)
    dw = rng.gauss(420, 25) * evening
    up = rng.gauss(110, 8)
    ping = abs(rng.gauss(9 if evening == 1.0 else 13, 1.5))
    rec_id = start.strftime("%Y%m%dT%H%M%S") + f"-{rng.randrange(16**4):04x}"
    finished = start + timedelta(seconds=rng.randint(40, 70))
    rec = {
        "id": rec_id,
        "trigger": trigger,
        "slot_date": start.date().isoformat() if trigger == "scheduled" else None,
        "slot_time": start.strftime("%H:%M") if trigger == "scheduled" else None,
        "started_at": start.isoformat(),
        "finished_at": finished.isoformat(),
        "status": status,
        "attempts": [{"started_at": start.isoformat(), "error": None, "screenshot": None}],
        "result": None,
        "env": {
            "browser_version": "Chromium 140.0.7339.16",
            "user_agent": "Mozilla/5.0 (X11; Linux aarch64) HeadlessChrome/140.0.7339.16",
            "cpu_avg_pct": round(rng.uniform(35, 60), 1),
            "cpu_max_core_pct": round(rng.uniform(70, 100), 1),
        },
        "network": {
            "ok": True,
            "error": None,
            "gateway": {"id": "gw-demo", "name": "UDR7", "model": "UDR7"},
            "clients_total": rng.randint(14, 26),
            "heartbeat_s": 10.0,
            "baseline": _window(rng, rng.uniform(0.2, 8), rng.uniform(0.1, 2), 0.01, 0.01),
            # the router's figures lag behind the test, so WAN is often below the test itself
            "during": _window(rng, dw * rng.uniform(0.3, 1.2) + rng.uniform(0, 3),
                              up * rng.uniform(0.3, 1.2) + rng.uniform(0, 1), dw, up, "during"),
            "quality_version": quality.QUALITY_VERSION,
        },
    }
    if status == "ok":
        rec["result"] = {
            "download_mbps": round(dw, 2),
            "upload_mbps": round(up, 2),
            "ping_median_ms": round(ping, 2),
            "ping_min_ms": round(ping * 0.85, 2),
            "jitter_ms": round(abs(rng.gauss(1.2, 0.4)), 2),
            "loss_pct": 0.0,
            "server": "CZ.NIC Praha",
            "client_ip": "203.0.113.17",
            "provider": "Demo ISP s.r.o.",
            "test_uuid": f"demo-{rec_id}",
            "open_test_uuid": f"Odemo-{rec_id}",
            "result_url": f"https://nettest.ctu.gov.cz/cs/Opentest?Odemo-{rec_id}",
            "source": "result_request",
        }
    else:
        rec["attempts"] = [
            {"started_at": start.isoformat(), "error": "Timeout waiting for result", "screenshot": None},
            {
                "started_at": (start + timedelta(seconds=90)).isoformat(),
                "error": "Measurement server unreachable",
                "screenshot": f"artifacts/{rec_id}-2.png",
            },
        ]
        rec["network"]["during"] = None
    return rec


def make_demo_records(days: int = 4, seed: int = 1, tz: str = "Europe/Prague",
                      first_day: date | None = None) -> list[dict]:
    rng = random.Random(seed)
    zone = ZoneInfo(tz)
    first_day = first_day or date(2026, 11, 10)
    records = []
    for d in range(days):
        day = first_day + timedelta(days=d)
        for label in slot_times("0-22/2", 55):
            h, m = map(int, label.split(":"))
            start = datetime(day.year, day.month, day.day, h, m, rng.randint(0, 3), tzinfo=zone)
            status = "failed" if rng.random() < 0.05 else "ok"
            records.append(make_record(rng, start, "scheduled", status))
        if d % 2 == 0:
            manual = datetime(day.year, day.month, day.day, 15, 12, 30, tzinfo=zone)
            records.append(make_record(rng, manual, "manual", "ok"))
    return records


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    json.dump({"schema_version": 1, "records": make_demo_records(n)}, sys.stdout, ensure_ascii=False, indent=2)
