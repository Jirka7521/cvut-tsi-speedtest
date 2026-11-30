import asyncio

import pytest

from speedtest.netmon import (
    CpuSampler, NetworkMonitor, SelfCounter, align_window, cpu_stats,
)
from speedtest.unifi import GatewaySample, UnifiError

M = 1_000_000


def gw(t, rx_mbps, tx_mbps, hb=True):
    return GatewaySample(fetched_at=t + 1, heartbeat_at=t if hb else None,
                         rx_bps=rx_mbps * M if rx_mbps is not None else None,
                         tx_bps=tx_mbps * M if tx_mbps is not None else None, raw={})


def series(rate_rx_mbps, rate_tx_mbps, t0=0, t1=200):
    """1 Hz own-traffic series with constant rates."""
    return [(float(t), int(rate_rx_mbps * M / 8 * (t - t0)), int(rate_tx_mbps * M / 8 * (t - t0)))
            for t in range(t0, t1 + 1)]


# ------------------------------------------------------------ alignment maths

def test_basic_subtraction_and_weighting():
    # intervals (0,10] wan 100/20 ; (10,20] wan 200/40; self 10/2 constant
    g = [gw(0, 0, 0), gw(10, 100, 20), gw(20, 200, 40)]
    w = align_window(g, series(10, 2), 0, 20)
    assert w["wan_dw_mbps"] == 150.0 and w["wan_up_mbps"] == 30.0
    assert w["self_dw_mbps"] == 10.0 and w["self_up_mbps"] == 2.0
    assert w["other_dw_mbps"] == 140.0 and w["other_up_mbps"] == 28.0
    assert w["coverage"] == 1.0 and w["samples"] == 2 and w["low_confidence"] is False


def test_interval_overlap_weighting():
    g = [gw(0, 0, 0), gw(10, 100, 0), gw(20, 200, 0)]
    # window 5..20: 5 s of 100, 10 s of 200 -> (500+2000)/15
    w = align_window(g, series(0, 0), 5, 20)
    assert w["wan_dw_mbps"] == round(2500 / 15, 2)
    assert w["coverage"] == 1.0 and w["samples"] == 2


def test_partial_coverage_is_nok():
    g = [gw(0, 0, 0), gw(10, 100, 10), gw(20, 100, 10)]
    w = align_window(g, series(0, 0), 0, 80)
    assert w["coverage"] == 0.25 and w["verdict"] == "nok" and "low_coverage" in w["reasons"]
    assert w["low_confidence"] is True
    w = align_window(g, series(0, 0), 0, 22)  # 20 of 22 s covered, 2 intervals
    assert w["coverage"] == round(20 / 22, 3) and w["verdict"] == "ok" and w["low_confidence"] is False
    w = align_window(g, series(0, 0), -10, 15)  # 15 of 25 s covered
    assert w["verdict"] == "nok" and w["reasons"] == ["low_coverage"]


def test_wan_below_own_traffic_is_clamped_not_judged():
    g = [gw(0, 0, 0), gw(10, 5, 1), gw(20, 50, 1)]
    w = align_window(g, series(10, 0), 0, 20)  # (0,10]: self dw 10 > wan 5 (router lags)
    assert w["verdict"] == "ok" and w["reasons"] == [] and "mismatched" not in w
    assert w["low_confidence"] is False and w["other_dw_mbps"] == 20.0  # clamped 0 and 40


def test_small_negative_within_tolerance_not_flagged():
    g = [gw(0, 0, 0), gw(10, 9.8, 0), gw(20, 9.8, 0)]
    w = align_window(g, series(10, 0), 0, 20)
    assert w["other_dw_mbps"] == 0.0 and w["verdict"] == "ok"


def test_baseline_uses_only_silent_intervals():
    # (0,10] and (10,20] silent, (20,30] already carries 20 Mbit/s of the test
    own = [(float(t), 0 if t <= 20 else int(20 * M / 8 * (t - 20)), 0) for t in range(0, 31)]
    g = [gw(0, 0, 0), gw(10, 3, 1), gw(20, 5, 1), gw(30, 40, 1)]
    w = align_window(g, own, 0, 30, kind="baseline")
    assert w["excluded"] == 1 and w["samples"] == 2 and w["coverage"] == round(20 / 30, 3)
    assert w["wan_dw_mbps"] == 4.0 and w["other_dw_mbps"] == 4.0 and w["verdict"] == "ok"
    # the same window judged as "during" keeps the busy interval
    assert align_window(g, own, 0, 30)["samples"] == 3
    # nothing silent -> values unknown, nok
    w = align_window(g, series(5, 0), 0, 30, kind="baseline")
    assert w["samples"] == 0 and w["wan_dw_mbps"] is None and w["verdict"] == "nok"


def test_none_when_no_data():
    assert align_window([], series(1, 1), 0, 10) is None
    g = [gw(0, 0, 0), gw(10, 1, 1)]
    assert align_window(g, series(1, 1), 50, 60) is None
    assert align_window(g, series(1, 1), 5, 5) is None


def test_single_sample_uses_default_interval():
    g = [gw(100, 80, 8)]
    w = align_window(g, series(0, 0, 0, 200), 90, 100, default_interval=10)
    assert w["wan_dw_mbps"] == 80.0 and w["samples"] == 1
    assert w["verdict"] == "nok" and w["reasons"] == ["few_samples"]


def test_self_interpolation_between_seconds():
    # series only every 4 s; interval (1, 3] must interpolate
    s = [(0.0, 0, 0), (4.0, 4 * M // 8 * 10, 0)]  # 10 Mbit/s
    g = [gw(1, 0, 0), gw(3, 50, 0)]
    w = align_window(g, s, 1, 3)
    assert w["self_dw_mbps"] == 10.0 and w["other_dw_mbps"] == 40.0


def test_heartbeat_none_uses_fetched_at():
    g = [gw(0, 0, 0, hb=False), gw(10, 100, 0, hb=False)]  # fetched_at = 1, 11
    w = align_window(g, series(0, 0), 1, 11)
    assert w["wan_dw_mbps"] == 100.0 and w["coverage"] == 1.0


def test_missing_rate_gives_none_value():
    g = [gw(0, 0, 0), gw(10, None, 5)]
    w = align_window(g, series(0, 0), 0, 10)
    assert w["wan_dw_mbps"] is None and w["other_dw_mbps"] is None and w["wan_up_mbps"] == 5.0


# --------------------------------------------------------------- /proc readers

NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo:  5000 10 0 0 0 0 0 0  5000 10 0 0 0 0 0 0
  eth0: 123456 100 0 0 0 0 0 0  7890 50 0 0 0 0 0 0
  eth1: 10 1 0 0 0 0 0 0  20 1 0 0 0 0 0 0
"""


def test_self_counter_autodetect(tmp_path):
    p = tmp_path / "dev"
    p.write_text(NETDEV)
    ts, rx, tx = SelfCounter(proc_net_dev=str(p)).read()
    assert (rx, tx) == (123456, 7890) and ts > 0


def test_self_counter_named_iface(tmp_path):
    p = tmp_path / "dev"
    p.write_text(NETDEV)
    assert SelfCounter("eth1", str(p)).read()[1:] == (10, 20)
    with pytest.raises(RuntimeError):
        SelfCounter("nope", str(p)).read()


STAT1 = """cpu  100 0 100 800 0 0 0 0 0 0
cpu0 50 0 50 400 0 0 0 0 0 0
cpu1 50 0 50 400 0 0 0 0 0 0
intr 1
"""


def test_cpu_sampler_parse(tmp_path):
    p = tmp_path / "stat"
    p.write_text(STAT1)
    ts, cores = CpuSampler(str(p)).read()
    assert cores == [(100, 500), (100, 500)]


def test_cpu_stats():
    s = [
        (0.0, [(0, 0), (0, 0)]),
        (1.0, [(50, 100), (100, 100)]),   # 50 %, 100 %
        (2.0, [(100, 200), (100, 200)]),  # 50 %, 0 %
        (3.0, [(100, 300), (100, 300)]),  # outside window
    ]
    r = cpu_stats(s, 0.0, 2.0)
    assert r["cpu_max_core_pct"] == 100.0
    assert r["cpu_avg_pct"] == 50.0  # (75 + 25)/2
    assert cpu_stats(s, 10, 20) == {"cpu_avg_pct": None, "cpu_max_core_pct": None}


# ------------------------------------------------------------ monitor (async)

class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    async def sleep(self, d):
        self.t += d / 3  # three concurrent tasks share the fake time
        await asyncio.sleep(0)


class FakeSelf:
    """Silent until the test starts at t=1030, then 10 / 1 Mbit/s."""

    def __init__(self, clock):
        self.clock = clock

    def read(self):
        t = self.clock()
        busy = max(0.0, t - 1030)
        return t, int(busy * M / 8 * 10), int(busy * M / 8 * 1)


class FakeCpu:
    def __init__(self, clock):
        self.clock = clock

    def read(self):
        n = int(self.clock() - 1000) * 100
        return self.clock(), [(n // 2, n)]


class FakeUnifi:
    def __init__(self, clock, fail=False):
        self.clock = clock
        self.fail = fail

    async def discover(self):
        if self.fail:
            raise UnifiError("GET /sites -> HTTP 401")
        return {"site_id": "s", "gateway": {"id": "g", "name": "UDR", "model": "UDR7", "ip": "1.1.1.1"}}

    async def client_count(self):
        return 17

    async def gateway_sample(self):
        t = self.clock()
        hb = (t // 10) * 10  # heartbeat every 10 s
        return GatewaySample(t, hb, 110 * M, 11 * M, {"x": 1})


def mk(unifi_factory):
    clk = FakeClock()
    mon = NetworkMonitor(unifi_factory(clk), poll_s=1.0, self_interval_s=1.0,
                         self_counter=FakeSelf(clk), cpu=FakeCpu(clk), clock=clk, sleep=clk.sleep)
    return clk, mon


async def test_monitor_full_run():
    clk, mon = mk(lambda c: FakeUnifi(c))
    await mon.start()
    mon.mark("baseline_start")
    while clk() < 1030:
        await clk.sleep(1)
    mon.mark("test_start")
    while clk() < 1060:
        await clk.sleep(1)
    mon.mark("test_end")
    await mon.finish(post_wait_s=45)
    assert not mon._tasks
    n = mon.network_summary()
    assert n["ok"] is True and n["error"] is None
    assert n["gateway"] == {"id": "g", "name": "UDR", "model": "UDR7"}
    assert n["clients_total"] == 17 and n["heartbeat_s"] == 10.0
    assert n["quality_version"] >= 1
    b, d = n["baseline"], n["during"]
    assert b["wan_dw_mbps"] == 110.0 and b["self_dw_mbps"] == pytest.approx(0, abs=0.1)
    assert b["other_dw_mbps"] == pytest.approx(110.0, abs=0.1) and b["verdict"] == "ok"
    assert d["wan_dw_mbps"] == 110.0 and d["self_dw_mbps"] == pytest.approx(10.0, abs=0.3)
    assert d["other_dw_mbps"] == pytest.approx(100.0, abs=0.3) and d["other_up_mbps"] == pytest.approx(10.0, abs=0.1)
    assert d["coverage"] > 0.9 and d["verdict"] == "ok"
    c = mon.cpu_summary()
    assert c["cpu_avg_pct"] == 50.0 and c["cpu_max_core_pct"] == 50.0
    r = mon.raw()
    assert r["marks"]["test_end"] >= 1060 and r["gateway_samples"][0]["raw"] == {"x": 1}
    assert len(r["self_samples"]) > 10


async def test_finish_waits_for_heartbeat_after_test_end():
    clk, mon = mk(lambda c: FakeUnifi(c))
    await mon.start()
    mon.mark("baseline_start")
    await clk.sleep(30)
    mon.mark("test_start")
    await clk.sleep(15)
    mon.mark("test_end")
    end = mon.marks["test_end"]
    await mon.finish(post_wait_s=45)
    assert any(s.heartbeat_at > end for s in mon.gw_kept)


async def test_unifi_failure_recorded_not_raised():
    clk, mon = mk(lambda c: FakeUnifi(c, fail=True))
    await mon.start()
    mon.mark("baseline_start")
    await clk.sleep(3)
    mon.mark("test_start")
    await clk.sleep(3)
    mon.mark("test_end")
    await mon.finish(post_wait_s=2)
    n = mon.network_summary()
    assert n["ok"] is False and "401" in n["error"]
    assert n["baseline"] is None and n["during"] is None


async def test_unifi_not_configured():
    mon = NetworkMonitor(None)
    mon.mark("baseline_start")
    assert mon.network_summary() == {
        "ok": False, "error": "UniFi not configured", "gateway": None, "clients_total": None,
        "heartbeat_s": None, "baseline": None, "during": None, "quality_version": 2}
    await mon.finish(post_wait_s=1)
    assert mon.cpu_summary() == {"cpu_avg_pct": None, "cpu_max_core_pct": None}
