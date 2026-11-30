"""Automatic UniFi reliability check (speedtest.quality) and the re-check of stored records."""

import json

from speedtest import quality
from speedtest.recheck import recheck_record, recheck_store
from speedtest.store import Store

M = 1_000_000


def test_assess_rules():
    assert quality.assess("during", coverage=1.0, samples=3, wan_known=True) == ("ok", [])
    assert quality.assess("during", coverage=0.8, samples=3, wan_known=True) == ("nok", ["low_coverage"])
    assert quality.assess("baseline", coverage=0.6, samples=2, wan_known=True) == ("ok", [])
    assert quality.assess("baseline", coverage=0.4, samples=1, wan_known=True) == (
        "nok", ["low_coverage", "few_samples"])
    assert quality.assess("during", coverage=1.0, samples=3, wan_known=False)[1] == ["no_wan_rate"]


def test_interval_helpers():
    assert quality.is_silent({"self_dw": 50_000, "self_up": 0})
    assert not quality.is_silent({"self_dw": 2 * M, "self_up": 0})
    assert not hasattr(quality, "wan_below_own")  # dropped in QUALITY_VERSION 2


def summary(**kw):
    w = {"wan_dw_mbps": 20.0, "wan_up_mbps": 5.0, "self_dw_mbps": 10.0, "self_up_mbps": 2.0,
         "other_dw_mbps": 10.0, "other_up_mbps": 3.0, "coverage": 1.0, "samples": 3, "low_confidence": False}
    w.update(kw)
    return w


def test_fallback_and_window_verdict():
    assert quality.fallback_assess(summary(), "during") == ("ok", [])
    # WAN below the test's own traffic is not judged (any more)
    assert quality.fallback_assess(summary(wan_dw_mbps=5.0), "during") == ("ok", [])
    assert quality.fallback_assess(summary(low_confidence=True), "during") == ("ok", [])
    assert quality.fallback_assess(summary(coverage=0.5), "during") == ("nok", ["low_coverage"])
    assert quality.fallback_assess(summary(low_confidence=True), "baseline") == ("ok", [])
    # a stored verdict wins over the summary
    assert quality.window_verdict(summary(verdict="nok", reasons=["few_samples"]), "during") == (
        "nok", ["few_samples"])
    assert quality.window_verdict(None, "during") == (None, [])
    assert quality.window_verdict({}, "baseline") == (None, [])


def test_reasons_text():
    w = summary(verdict="nok", reasons=["low_coverage", "few_samples"], samples=1, coverage=0.5)
    text = quality.reasons_cs(w, "during")
    assert text == ("během testu: data z routeru pokrývají 50 % okna (min. 90 %); "
                    "počet vzorků z routeru 1 (min. 2)")
    assert quality.reasons_cs(summary(verdict="ok", reasons=[]), "during") is None


def raw_capture():
    """Router every 10 s; container silent until t=60, test traffic 20 Mb/s from 60 to 90."""
    gw = [{"fetched_at": t + 1.0, "heartbeat_at": float(t), "rx_bps": rx * M, "tx_bps": 1 * M}
          for t, rx in ((0, 0), (10, 3), (20, 3), (30, 3), (40, 3), (50, 3), (60, 3),
                        (70, 4), (80, 4), (90, 23), (100, 3))]
    own = [[float(t), int(20 * M / 8 * max(0, min(t, 90) - 60)), 0] for t in range(0, 101)]
    return {"monitor": {"marks": {"baseline_start": 0.0, "baseline_end": 60.0, "test_start": 60.0,
                                  "test_end": 90.0},
                        "gateway_samples": gw, "self_samples": own}}


def old_record(rec_id="r1", **net):
    n = {"ok": True, "error": None, "baseline": summary(), "during": summary()}
    n.update(net)
    return {"id": rec_id, "status": "ok", "started_at": "2026-11-10T08:54:00+01:00", "network": n}


def test_recheck_record_from_raw(tmp_path):
    (tmp_path / "r1.json").write_text(json.dumps(raw_capture()))
    new, source = recheck_record(old_record(), tmp_path)
    assert source == "raw" and new["network"]["quality_version"] == quality.QUALITY_VERSION
    b, d = new["network"]["baseline"], new["network"]["during"]
    assert b["verdict"] == "ok" and b["other_dw_mbps"] == 3.0 and b["samples"] == 6
    # WAN below the test's own traffic in (60,80] is clamped to 0, not judged
    assert d["verdict"] == "ok" and d["samples"] == 3 and "mismatched" not in d
    assert d["other_dw_mbps"] == 1.0


def test_recheck_record_without_raw_uses_summary(tmp_path):
    new, source = recheck_record(old_record(during=summary(coverage=0.5)), tmp_path)
    assert source == "summary"
    assert new["network"]["during"]["verdict"] == "nok" and new["network"]["baseline"]["verdict"] == "ok"
    # UniFi not configured: windows stay empty, nothing to judge
    new, source = recheck_record(old_record(ok=False, baseline=None, during=None), tmp_path)
    assert new["network"]["baseline"] is None and new["network"]["during"] is None


def test_recheck_store_once_with_backup(tmp_path):
    store = Store(tmp_path)
    store.upsert_many([old_record("r1"), old_record("r2", during=summary(coverage=0.5)),
                       {"id": "r3", "status": "failed", "started_at": "x", "network": None}])
    (store.raw_dir / "r1.json").write_text(json.dumps(raw_capture()))
    counts = recheck_store(store)
    assert counts == {"raw": 1, "summary": 1, "skipped": 1, "current": 0}
    assert list(tmp_path.glob("measurements.json.bak-recheck-*"))
    recs = {r["id"]: r for r in Store(tmp_path).list_records()}  # persisted
    assert recs["r1"]["network"]["during"]["verdict"] == "ok"
    assert recs["r2"]["network"]["during"]["verdict"] == "nok"
    assert recs["r1"]["network"]["baseline"]["verdict"] == "ok"
    # second start: nothing left to do, no new write
    assert recheck_store(store)["current"] == 2
