"""Network monitoring around a speed test: own-traffic, host CPU and UniFi WAN rates.

The gateway reports a rate averaged over its heartbeat interval, so we keep one
sample per heartbeat, treat it as covering (t_prev, t], subtract our own traffic
over the same interval and overlap-weight the results onto the wanted windows.
Every window then gets an automatic "ok"/"nok" verdict from speedtest.quality.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
import time
from typing import Any

from . import quality
from .unifi import GatewaySample, UnifiClient

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- /proc readers


class SelfCounter:
    """This container's own traffic from /proc/net/dev."""

    def __init__(self, iface: str | None = None, proc_net_dev: str = "/proc/net/dev"):
        self.iface = iface
        self._path = proc_net_dev

    def _parse(self) -> dict[str, tuple[int, int]]:
        out: dict[str, tuple[int, int]] = {}
        with open(self._path) as f:
            for line in f:
                if ":" not in line:
                    continue
                name, _, rest = line.partition(":")
                parts = rest.split()
                if len(parts) < 9:
                    continue
                try:
                    out[name.strip()] = (int(parts[0]), int(parts[8]))
                except ValueError:
                    continue
        return out

    def read(self) -> tuple[float, int, int]:
        stats = self._parse()
        if self.iface is None:
            cand = {k: v for k, v in stats.items() if k != "lo"}
            if not cand:
                raise RuntimeError("no network interface found")
            self.iface = max(cand, key=lambda k: cand[k][0])
        if self.iface not in stats:
            raise RuntimeError(f"interface {self.iface} not found")
        rx, tx = stats[self.iface]
        return time.time(), rx, tx


class CpuSampler:
    """Per-core (busy, total) jiffies from /proc/stat."""

    def __init__(self, proc_stat: str = "/proc/stat"):
        self._path = proc_stat

    def read(self) -> tuple[float, list[tuple[int, int]]]:
        cores: list[tuple[int, int]] = []
        with open(self._path) as f:
            for line in f:
                p = line.split()
                if not p or not p[0].startswith("cpu") or p[0] == "cpu":
                    continue
                v = [int(x) for x in p[1:9]] + [0] * max(0, 8 - len(p[1:9]))
                total = sum(v[:8])
                idle = v[3] + v[4]
                cores.append((total - idle, total))
        return time.time(), cores


# ------------------------------------------------------------------ pure maths


def _gw_ts(s: GatewaySample) -> float:
    return s.heartbeat_at if s.heartbeat_at is not None else s.fetched_at


def _interp(series: list[tuple[float, int, int]], t: float, idx: int) -> float:
    if t <= series[0][0]:
        return float(series[0][idx])
    if t >= series[-1][0]:
        return float(series[-1][idx])
    lo, hi = 0, len(series) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if series[mid][0] <= t:
            lo = mid
        else:
            hi = mid
    t0, t1 = series[lo][0], series[hi][0]
    if t1 == t0:
        return float(series[hi][idx])
    f = (t - t0) / (t1 - t0)
    return series[lo][idx] + f * (series[hi][idx] - series[lo][idx])


def self_rate_bps(series: list[tuple[float, int, int]], a: float, b: float) -> tuple[float, float]:
    """(rx_bps, tx_bps) of this container over (a, b], interpolated, clamped to the series range."""
    if len(series) < 2:
        return 0.0, 0.0
    # clamp to the recorded range: rate over the part of the interval we actually observed
    a, b = max(a, series[0][0]), min(b, series[-1][0])
    if b <= a:
        return 0.0, 0.0
    return (
        (_interp(series, b, 1) - _interp(series, a, 1)) * 8 / (b - a),
        (_interp(series, b, 2) - _interp(series, a, 2)) * 8 / (b - a),
    )


def observed_intervals(gw_samples: list[GatewaySample]) -> list[float]:
    ts = sorted(_gw_ts(s) for s in gw_samples)
    return [b - a for a, b in zip(ts, ts[1:]) if b > a]


def median_interval(gw_samples: list[GatewaySample]) -> float | None:
    d = observed_intervals(gw_samples)
    return statistics.median(d) if d else None


def build_intervals(
    gw_samples: list[GatewaySample],
    self_series: list[tuple[float, int, int]],
    default_interval: float = 3.0,
) -> list[dict]:
    """One dict per gateway sample interval with wan/self/other rates (bits/s) per direction."""
    samples = sorted(gw_samples, key=_gw_ts)
    if not samples:
        return []
    spans: list[tuple[float, float, GatewaySample]] = []
    if len(samples) == 1:
        t = _gw_ts(samples[0])
        spans.append((t - default_interval, t, samples[0]))
    else:
        for prev, cur in zip(samples, samples[1:]):
            a, b = _gw_ts(prev), _gw_ts(cur)
            if b > a:
                spans.append((a, b, cur))
    out = []
    for a, b, s in spans:
        srx, stx = self_rate_bps(self_series, a, b)
        iv = {"start": a, "end": b, "clamped": False}
        for key, wan, own in (("dw", s.rx_bps, srx), ("up", s.tx_bps, stx)):
            iv[f"wan_{key}"] = wan
            iv[f"self_{key}"] = own
            if wan is None:
                iv[f"other_{key}"] = None
                continue
            diff = wan - own
            if diff < -0.05 * own:
                iv["clamped"] = True
            iv[f"other_{key}"] = max(0.0, diff)
        out.append(iv)
    return out


def _wmean(pairs: list[tuple[float, float]]) -> float | None:
    w = sum(p[0] for p in pairs)
    return None if w <= 0 else sum(p[0] * p[1] for p in pairs) / w


def window_from_intervals(
    intervals: list[dict], start: float, end: float, kind: str = "during"
) -> dict | None:
    """Window stats for [start, end] plus the automatic verdict (speedtest.quality).

    kind="baseline" uses only intervals in which this container was silent; the others are
    counted in "excluded". None when no gateway interval overlaps the window at all.
    """
    if end <= start:
        return None
    used, excluded = [], 0
    for iv in intervals:
        ov = min(end, iv["end"]) - max(start, iv["start"])
        if ov <= 0:
            continue
        if kind == "baseline" and not quality.is_silent(iv):
            excluded += 1
            continue
        used.append((ov, iv))
    if not used and not excluded:
        return None

    def mean(key: str) -> float | None:
        v = _wmean([(ov, iv[key]) for ov, iv in used if iv.get(key) is not None])
        return None if v is None else round(v / 1e6, 2)

    coverage = min(1.0, sum(ov for ov, _ in used) / (end - start))
    wan_known = any(iv.get("wan_dw") is not None or iv.get("wan_up") is not None for _, iv in used)
    verdict, reasons = quality.assess(kind, coverage=coverage, samples=len(used), wan_known=wan_known)
    return {
        "wan_dw_mbps": mean("wan_dw"),
        "wan_up_mbps": mean("wan_up"),
        "self_dw_mbps": mean("self_dw"),
        "self_up_mbps": mean("self_up"),
        "other_dw_mbps": mean("other_dw"),
        "other_up_mbps": mean("other_up"),
        "coverage": round(coverage, 3),
        "samples": len(used),
        "excluded": excluded,
        "verdict": verdict,
        "reasons": reasons,
        "low_confidence": verdict == quality.NOK,
    }


def align_window(
    gw_samples: list[GatewaySample],
    self_series: list[tuple[float, int, int]],
    start: float,
    end: float,
    default_interval: float = 3.0,
    kind: str = "during",
) -> dict | None:
    """Window stats (CONTRACT `Window`) for [start, end]; None when no gateway interval overlaps."""
    di = median_interval(gw_samples) or default_interval
    return window_from_intervals(build_intervals(gw_samples, self_series, di), start, end, kind)


def _heartbeat_key(s: GatewaySample) -> Any:
    return s.heartbeat_at if s.heartbeat_at is not None else (s.rx_bps, s.tx_bps)


def keep_heartbeats(samples: list[GatewaySample]) -> list[GatewaySample]:
    """One sample per gateway heartbeat (what NetworkMonitor keeps while polling)."""
    kept: list[GatewaySample] = []
    last: Any = object()
    for s in samples:
        key = _heartbeat_key(s)
        if key != last:
            last = key
            kept.append(s)
    return kept


def network_windows(
    gw_kept: list[GatewaySample],
    self_series: list[tuple[float, int, int]],
    marks: dict[str, float],
    default_interval: float = 3.0,
) -> tuple[dict | None, dict | None]:
    """(baseline, during) windows from the run's marks.

    "baseline_end" (set by the runner before the first attempt) keeps the baseline window
    fixed even when a retry moves "test_start" later; without it the baseline ends at test_start.
    """
    di = median_interval(gw_kept) or default_interval
    intervals = build_intervals(gw_kept, self_series, di)

    def win(a: str, b: str, kind: str) -> dict | None:
        if a not in marks or b not in marks:
            return None
        return window_from_intervals(intervals, marks[a], marks[b], kind)

    baseline = win("baseline_start", "baseline_end" if "baseline_end" in marks else "test_start", "baseline")
    return baseline, win("test_start", "test_end", "during")


def cpu_stats(
    cpu_series: list[tuple[float, list[tuple[int, int]]]], start: float, end: float
) -> dict:
    avgs: list[float] = []
    max_core: float | None = None
    for (t0, c0), (t1, c1) in zip(cpu_series, cpu_series[1:]):
        if t0 < start or t1 > end or len(c0) != len(c1):
            continue
        tb = tt = 0
        for (b0, T0), (b1, T1) in zip(c0, c1):
            dt = T1 - T0
            if dt <= 0:
                continue
            pct = 100.0 * (b1 - b0) / dt
            max_core = pct if max_core is None else max(max_core, pct)
            tb += b1 - b0
            tt += dt
        if tt > 0:
            avgs.append(100.0 * tb / tt)
    return {
        "cpu_avg_pct": round(sum(avgs) / len(avgs), 1) if avgs else None,
        "cpu_max_core_pct": round(max_core, 1) if max_core is not None else None,
    }


# ---------------------------------------------------------------- the monitor


class NetworkMonitor:
    def __init__(
        self,
        unifi: "UnifiClient | None",
        *,
        poll_s: float = 3.0,
        self_interval_s: float = 1.0,
        self_counter: SelfCounter | None = None,
        cpu: CpuSampler | None = None,
        clock=time.time,
        sleep=asyncio.sleep,
    ):
        self.unifi = unifi
        self.poll_s = poll_s
        self.self_interval_s = self_interval_s
        self.self_counter = self_counter or SelfCounter()
        self.cpu = cpu or CpuSampler()
        self.clock = clock
        self.sleep = sleep
        self.marks: dict[str, float] = {}
        self.self_series: list[tuple[float, int, int]] = []
        self.cpu_series: list[tuple[float, list[tuple[int, int]]]] = []
        self.gw_all: list[GatewaySample] = []  # every poll result
        self.gw_kept: list[GatewaySample] = []  # one per heartbeat
        self.gateway: dict | None = None
        self.clients_total: int | None = None
        self.last_error: str | None = None
        self._tasks: list[asyncio.Task] = []
        self._last_key: Any = object()

    # -- background tasks
    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._self_loop()))
        if self.unifi is not None:
            self._tasks.append(asyncio.create_task(self._gateway_loop()))

    async def _self_loop(self) -> None:
        while True:
            try:
                ts, rx, tx = self.self_counter.read()
                # use our clock for alignment; fall back to the file's time when real
                self.self_series.append((self.clock(), rx, tx))
                cts, cores = self.cpu.read()
                self.cpu_series.append((self.clock(), cores))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.debug("self/cpu sample failed: %s", e)
            await self.sleep(self.self_interval_s)

    async def _gateway_loop(self) -> None:
        assert self.unifi is not None
        while True:
            try:
                if self.gateway is None:
                    info = await self.unifi.discover()
                    self.gateway = info.get("gateway")
                if self.clients_total is None:
                    try:
                        self.clients_total = await self.unifi.client_count()
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        self.last_error = str(e)
                s = await self.unifi.gateway_sample()
                self._add_sample(s)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e) or type(e).__name__
                log.warning("UniFi poll failed: %s", self.last_error)
            await self.sleep(self.poll_s)

    def _add_sample(self, s: GatewaySample) -> None:
        self.gw_all.append(s)
        key = _heartbeat_key(s)
        if key != self._last_key:
            self._last_key = key
            if s.heartbeat_at is None:
                s = GatewaySample(s.fetched_at, None, s.rx_bps, s.tx_bps, s.raw)
            self.gw_kept.append(s)
        self.last_error = None

    def mark(self, name: str, ts: float | None = None) -> None:
        self.marks[name] = self.clock() if ts is None else ts

    async def finish(self, post_wait_s: float = 45.0) -> None:
        try:
            if self.unifi is not None:
                end = self.marks.get("test_end")
                if end is None:
                    end = self.clock()
                    self.marks["test_end"] = end
                deadline = self.clock() + post_wait_s
                while self.clock() < deadline:
                    if any(_gw_ts(s) > end for s in self.gw_kept):
                        break
                    await self.sleep(min(0.5, self.poll_s))
        finally:
            for t in self._tasks:
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()

    # -- results
    def network_summary(self) -> dict:
        if self.unifi is None:
            return {
                "ok": False, "error": "UniFi not configured", "gateway": None,
                "clients_total": None, "heartbeat_s": None, "baseline": None, "during": None,
                "quality_version": quality.QUALITY_VERSION,
            }
        baseline, during = network_windows(self.gw_kept, self.self_series, self.marks, self.poll_s)
        hb = median_interval(self.gw_kept)
        ok = bool(self.gw_kept) and (baseline is not None or during is not None)
        error = None
        if not ok:
            error = self.last_error or (
                "no gateway sample covering the measurement" if self.gw_kept else "no gateway data received"
            )
        gw = self.gateway
        return {
            "ok": ok,
            "error": error,
            "gateway": {"id": gw.get("id"), "name": gw.get("name"), "model": gw.get("model")} if gw else None,
            "clients_total": self.clients_total,
            "heartbeat_s": round(hb, 1) if hb is not None else None,
            "baseline": baseline,
            "during": during,
            "quality_version": quality.QUALITY_VERSION,
        }

    def cpu_summary(self) -> dict:
        if "test_start" not in self.marks or "test_end" not in self.marks:
            return {"cpu_avg_pct": None, "cpu_max_core_pct": None}
        return cpu_stats(self.cpu_series, self.marks["test_start"], self.marks["test_end"])

    def raw(self) -> dict:
        return {
            "marks": dict(self.marks),
            "gateway": self.gateway,
            "last_error": self.last_error,
            "gateway_samples": [
                {"fetched_at": s.fetched_at, "heartbeat_at": s.heartbeat_at,
                 "rx_bps": s.rx_bps, "tx_bps": s.tx_bps, "raw": s.raw}
                for s in self.gw_all
            ],
            "self_samples": [list(x) for x in self.self_series],
        }
