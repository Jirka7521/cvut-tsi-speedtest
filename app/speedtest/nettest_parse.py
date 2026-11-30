"""Turn what was captured from the nettest.cz page into a CONTRACT `result` object.

Sources, in order of preference (each value records where it came from):
  result_request  the JSON the page's RMBT websocket client POSTs to /RMBTControlServer/result
                  (exactly what the browser measured: test_speed_download/upload in kbit/s,
                  pings[].value_server in ns, test_ping_shortest in ns)
  opentests       /RMBTStatisticServer/opentests/<O-uuid> (download_kbit, upload_kbit, ping_ms)
  dom             numbers shown on the page (#infodown, #infoup, #infoping)
Server name, public IP and provider come from the /RMBTControlServer/testRequest response;
open_test_uuid from /RMBTControlServer/testresult.
"""

from __future__ import annotations

import re
import statistics
from typing import Any

RESULT_PAGE = "https://nettest.ctu.gov.cz/cs/Opentest?{open_uuid}"

_NUM = re.compile(r"-?\d+(?:[.,]\d+)?")


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = _NUM.search(value.replace("\xa0", " ").replace(" ", ""))
        if m:
            return float(m.group(0).replace(",", "."))
    return None


def _positive(value: float | None) -> float | None:
    return value if value is not None and value > 0 else None


def _r(value: float | None, nd: int = 2) -> float | None:
    return round(value, nd) if value is not None else None


def _first(d: Any, *keys: str) -> Any:
    if not isinstance(d, dict):
        return None
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _testresult_item(testresult: Any) -> dict:
    if isinstance(testresult, dict):
        items = testresult.get("testresult")
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items[0]
    return {}


def _ping_stats(pings: Any) -> tuple[float | None, float | None]:
    """(median ms, jitter ms) from RMBT pings [{value, value_server, time_ns}] (ns)."""
    if not isinstance(pings, list):
        return None, None
    vals = []
    for p in pings:
        if isinstance(p, dict):
            v = _num(p.get("value_server"))
            if v is None:
                v = _num(p.get("value"))
            if v is not None and v > 0:
                vals.append(v / 1e6)
    if not vals:
        return None, None
    median = statistics.median(vals)
    jitter = (
        sum(abs(b - a) for a, b in zip(vals, vals[1:])) / (len(vals) - 1) if len(vals) > 1 else None
    )
    return median, jitter


def parse_capture(capture: dict[str, Any]) -> dict[str, Any]:
    """Build the CONTRACT `result` dict. Values that could not be found are None."""
    body = capture.get("result_request") or {}
    treq = capture.get("test_request") or {}
    tres = _testresult_item(capture.get("testresult"))
    otest = capture.get("opentest") or {}
    dom = capture.get("dom") or {}

    out: dict[str, Any] = {
        "download_mbps": None,
        "upload_mbps": None,
        "ping_median_ms": None,
        "ping_min_ms": None,
        "jitter_ms": None,
        "loss_pct": None,
        "server": None,
        "client_ip": None,
        "provider": None,
        "test_uuid": None,
        "open_test_uuid": None,
        "result_url": None,
        "source": None,
    }

    # 1) what the browser itself submitted
    dl = _positive(_num(body.get("test_speed_download")))
    ul = _positive(_num(body.get("test_speed_upload")))
    if dl is not None and ul is not None:
        out["download_mbps"] = dl / 1000.0
        out["upload_mbps"] = ul / 1000.0
        out["source"] = "result_request"
    med, jit = _ping_stats(body.get("pings"))
    out["ping_median_ms"] = med
    out["jitter_ms"] = jit
    shortest = _positive(_num(body.get("test_ping_shortest")))
    out["ping_min_ms"] = shortest / 1e6 if shortest is not None else None

    # 2) the statistics server (open data)
    if out["download_mbps"] is None:
        odl = _positive(_num(_first(otest, "download_kbit")))
        oul = _positive(_num(_first(otest, "upload_kbit")))
        if odl is not None and oul is not None:
            out["download_mbps"], out["upload_mbps"] = odl / 1000.0, oul / 1000.0
            out["source"] = "opentests"
    if out["ping_median_ms"] is None:
        out["ping_median_ms"] = _positive(_num(_first(otest, "ping_ms", "ping_median_ms")))

    # 3) what the page displayed
    if out["download_mbps"] is None:
        ddl, dul = _positive(_num(dom.get("download"))), _positive(_num(dom.get("upload")))
        if ddl is not None and dul is not None:
            out["download_mbps"], out["upload_mbps"] = ddl, dul
            out["source"] = "dom"
    if out["ping_median_ms"] is None:
        out["ping_median_ms"] = _positive(_num(dom.get("ping")))
    if out["ping_min_ms"] is None and out["ping_median_ms"] is not None and otest:
        out["ping_min_ms"] = _positive(_num(_first(otest, "ping_shortest_ms")))

    out["server"] = _first(treq, "test_server_name") or _first(otest, "server_name") or dom.get("server")
    out["client_ip"] = _first(treq, "client_remote_ip") or dom.get("ip")
    out["provider"] = (
        _first(treq, "provider")
        or _first(otest, "public_ip_as_name", "provider_name")
        or dom.get("provider")
    )
    out["test_uuid"] = (
        _first(body, "test_uuid") or _first(treq, "test_uuid") or capture.get("result_hash_uuid")
    )
    open_uuid = _first(tres, "open_test_uuid") or _first(otest, "open_test_uuid")
    out["open_test_uuid"] = open_uuid
    out["result_url"] = RESULT_PAGE.format(open_uuid=open_uuid) if open_uuid else None

    loss = _num(_first(otest, "packet_loss_rate", "loss"))
    out["loss_pct"] = loss

    for key in ("download_mbps", "upload_mbps", "ping_median_ms", "ping_min_ms", "jitter_ms", "loss_pct"):
        out[key] = _r(out[key])
    for key in ("server", "client_ip", "provider", "test_uuid", "open_test_uuid"):
        if out[key] is not None:
            out[key] = str(out[key])[:200]
    return out


def is_complete(result: dict[str, Any]) -> bool:
    return all(result.get(k) is not None for k in ("download_mbps", "upload_mbps", "ping_median_ms"))
