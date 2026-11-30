"""Statistics shared by the website and the Excel export.

Quartiles follow Excel's exclusive method (QUARTILE.EXC / PERCENTILE.EXC), which is what the
template's box-whisker charts use (quartileMethod="exclusive"). P5/P95 follow Excel's
PERCENTILE (inclusive), which is what the workbook formulas use.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Iterable

from . import quality

# metric key -> (record.result field, Czech label, unit)
METRICS: dict[str, tuple[str, str, str]] = {
    "download": ("download_mbps", "Downstream", "Mb/s"),
    "upload": ("upload_mbps", "Upstream", "Mb/s"),
    "ping": ("ping_median_ms", "RTT", "ms"),
}

NGA_LEVELS = (100.0, 30.0)
FAILED = "failed"
EXCLUDED = "excluded"  # ok test left out: UniFi data nok, or other traffic above the limit


def _clean(values: Iterable[Any]) -> list[float]:
    out = []
    for v in values:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)) and math.isfinite(v):
            out.append(float(v))
    return sorted(out)


def percentile_inc(values: Iterable[Any], p: float) -> float | None:
    """Excel PERCENTILE / PERCENTILE.INC."""
    xs = _clean(values)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    rank = p * (len(xs) - 1)
    lo = math.floor(rank)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (rank - lo) * (xs[hi] - xs[lo])


def percentile_exc(values: Iterable[Any], p: float) -> float | None:
    """Excel PERCENTILE.EXC; None where Excel would return #NUM!."""
    xs = _clean(values)
    n = len(xs)
    if n == 0:
        return None
    rank = p * (n + 1)  # 1-based
    if rank < 1 or rank > n:
        return None
    lo = math.floor(rank)
    if lo >= n:
        return xs[-1]
    return xs[lo - 1] + (rank - lo) * (xs[lo] - xs[lo - 1])


def quartiles_exclusive(values: Iterable[Any]) -> tuple[float, float, float] | None:
    """(Q1, median, Q3) like QUARTILE.EXC; falls back to inclusive for tiny samples."""
    xs = _clean(values)
    if not xs:
        return None
    q1 = percentile_exc(xs, 0.25)
    q3 = percentile_exc(xs, 0.75)
    med = percentile_inc(xs, 0.5)
    if q1 is None or q3 is None:
        q1, q3 = percentile_inc(xs, 0.25), percentile_inc(xs, 0.75)
    return q1, med, q3  # type: ignore[return-value]


def box(values: Iterable[Any]) -> dict[str, Any] | None:
    """Box-plot numbers: quartiles (exclusive), whiskers at the furthest points within 1.5 IQR."""
    xs = _clean(values)
    if not xs:
        return None
    q1, med, q3 = quartiles_exclusive(xs)  # type: ignore[misc]
    iqr = q3 - q1
    lo_fence, hi_fence = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    inside = [x for x in xs if lo_fence <= x <= hi_fence] or xs
    return {
        "n": len(xs),
        "min": xs[0],
        "max": xs[-1],
        "q1": q1,
        "median": med,
        "q3": q3,
        "mean": sum(xs) / len(xs),
        "whisker_low": inside[0],
        "whisker_high": inside[-1],
        "outliers": [x for x in xs if x < lo_fence or x > hi_fence],
    }


def summary(values: Iterable[Any]) -> dict[str, Any]:
    xs = _clean(values)
    if not xs:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None, "p5": None, "p95": None}
    return {
        "n": len(xs),
        "mean": sum(xs) / len(xs),
        "median": percentile_inc(xs, 0.5),
        "min": xs[0],
        "max": xs[-1],
        "p5": percentile_inc(xs, 0.05),
        "p95": percentile_inc(xs, 0.95),
    }


def nga(down: float | None, up: float | None) -> dict[str, Any]:
    """NGA category for one (down, up) pair in Mbit/s.

    Category: the highest level L in {100, 30} with down >= L and up >= L/3 (the upload rule read
    against the category threshold). `ratio_ok` is the strict reading: up >= down/3 (measured).
    """
    if down is None or up is None:
        return {"category": None, "ratio": None, "ratio_ok": None, "down": down, "up": up}
    category = "non-NGA"
    for level in NGA_LEVELS:
        if down >= level and up >= level / 3:
            category = f"NGA {int(level)}+"
            break
    ratio = (up / down) if down > 0 else None
    return {
        "category": category,
        "ratio": ratio,
        "ratio_ok": (up >= down / 3) if down > 0 else None,
        "down": down,
        "up": up,
    }


def is_scheduled(rec: dict[str, Any]) -> bool:
    return rec.get("trigger") == "scheduled" and bool(rec.get("slot_date")) and bool(rec.get("slot_time"))


def metric_value(rec: dict[str, Any], metric: str) -> float | None:
    if rec.get("status") != "ok":
        return None
    result = rec.get("result") or {}
    v = result.get(METRICS[metric][0])
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def other_limit(settings: dict[str, Any] | None) -> float | None:
    v = (settings or {}).get("other_limit_mbps")
    return float(v) if _is_number(v) and v >= 0 else None


def exclusion(rec: dict[str, Any], settings: dict[str, Any] | None) -> dict[str, Any] | None:
    """Why an ok test is left out of the evaluation (charts, statistics, sheet 1), or None.

    * ``nok``: the windows ("baseline", "during") the automatic UniFi check
      (speedtest.quality) marked "nok". At least one nok = the whole test is left out.
    * ``hits``: other traffic above settings["other_limit_mbps"] in either direction, always
      in the 60 s before the test and also during it when settings["other_limit_during"] is on.
    Tests without UniFi data are not left out; failed tests stay "failed".
    """
    if rec.get("status") != "ok":
        return None
    net = rec.get("network")
    if not isinstance(net, dict) or net.get("ok") is False:
        return None
    nok = [k for k in ("baseline", "during") if quality.window_verdict(net.get(k), k)[0] == quality.NOK]
    limit = other_limit(settings)
    hits = []
    if limit is not None:
        kinds = ("baseline", "during") if (settings or {}).get("other_limit_during") is True else ("baseline",)
        for kind in kinds:
            w = net.get(kind)
            if not isinstance(w, dict):
                continue
            for d in ("dw", "up"):
                v = w.get(f"other_{d}_mbps")
                if _is_number(v) and v > limit:
                    hits.append({"window": kind, "direction": d, "other_mbps": float(v)})
    if not nok and not hits:
        return None
    return {"nok": nok, "limit_mbps": limit, "hits": hits}


def is_value(v: Any) -> bool:
    """A pivot cell that holds a measured value (not FAILED / EXCLUDED / missing)."""
    return _is_number(v)


def pivot(
    records: list[dict[str, Any]], slot_times: list[str], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Scheduled records as metric -> date -> slot -> value | "failed" | "excluded".

    Only slot times in `slot_times` are used; a later ok record wins over an earlier one, a
    counted value wins over an excluded one, and an excluded one over a failed one.
    Days are every date that has at least one scheduled record, in order. "counted_ids" are the
    records whose values are in the cells.
    """
    slots = set(slot_times)
    cells: dict[str, dict[str, dict[str, Any]]] = {m: defaultdict(dict) for m in METRICS}
    days: set[str] = set()
    counted: dict[tuple[str, str], Any] = {}
    for rec in sorted(records, key=lambda r: r.get("started_at") or ""):
        if not is_scheduled(rec) or rec["slot_time"] not in slots:
            continue
        day, slot = rec["slot_date"], rec["slot_time"]
        days.add(day)
        excluded = exclusion(rec, settings) is not None
        for m in METRICS:
            v = metric_value(rec, m)
            prev = cells[m][day].get(slot)
            if v is not None and not excluded:
                cells[m][day][slot] = v
                counted[(day, slot)] = rec.get("id")
            elif v is not None and excluded:
                if not is_value(prev):
                    cells[m][day][slot] = EXCLUDED
            elif prev is None and rec.get("status") in ("failed", "aborted"):
                cells[m][day][slot] = FAILED
    return {
        "days": sorted(days),
        "slots": list(slot_times),
        "cells": {m: {d: dict(v) for d, v in by_day.items()} for m, by_day in cells.items()},
        "counted_ids": {i for i in counted.values() if i is not None},
    }


def overview(
    records: list[dict[str, Any]], slot_times: list[str], settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Everything the dashboard needs: overall stats, NGA verdicts, per-day boxes, counts.

    Tests left out by `exclusion` (UniFi nok, other-traffic limit) are not in any statistic.
    """
    sched = [r for r in records if is_scheduled(r)]
    excluded = {id(r) for r in records if exclusion(r, settings) is not None}
    pv = pivot(records, slot_times, settings)
    overall = {m: summary(metric_value(r, m) for r in sched if id(r) not in excluded) for m in METRICS}
    per_day = []
    for day in pv["days"]:
        entry: dict[str, Any] = {"date": day}
        for m in METRICS:
            vals = [v for v in pv["cells"][m].get(day, {}).values() if is_value(v)]
            entry[m] = box(vals)
        per_day.append(entry)
    nga_mean = nga(overall["download"]["mean"], overall["upload"]["mean"])
    nga_p5 = nga(overall["download"]["p5"], overall["upload"]["p5"])
    return {
        "slot_times": list(slot_times),
        "days": pv["days"],
        "overall": overall,
        "nga": {"mean": nga_mean, "p5": nga_p5},
        "per_day": per_day,
        "counts": {
            "total": len(records),
            "scheduled": len(sched),
            "ok": sum(1 for r in records if r.get("status") == "ok"),
            "failed": sum(1 for r in records if r.get("status") in ("failed", "aborted")),
            "manual": sum(1 for r in records if r.get("trigger") == "manual"),
            "excluded": len(excluded),
            "complete_days": sum(
                1
                for d in pv["days"]
                if sum(1 for v in pv["cells"]["download"].get(d, {}).values() if is_value(v)) >= 5
            ),
        },
        "other_limit": {
            "limit_mbps": other_limit(settings),
            "during": bool((settings or {}).get("other_limit_during")),
        },
    }
