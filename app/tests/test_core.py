"""Tests for slots, store and stats."""

import json
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from speedtest import stats
from speedtest.demo import make_demo_records
from speedtest.slots import job_hours_minute, next_slot, parse_hours, slot_for, slot_times
from speedtest.store import Store, StoreCorruptError, clean_settings

Z = ZoneInfo("Europe/Prague")


# -- slots ---------------------------------------------------------------------------------------
def test_parse_hours_forms():
    assert parse_hours("0-22/2") == list(range(0, 23, 2))
    assert parse_hours("*/2") == list(range(0, 24, 2))
    assert parse_hours("1,5,9") == [1, 5, 9]
    assert parse_hours("1/2") == list(range(1, 24, 2))
    with pytest.raises(ValueError):
        parse_hours("25")


def test_slot_times_even_hours():
    times = slot_times("0-22/2", 55)
    assert times[0] == "00:55" and times[-1] == "22:55" and len(times) == 12


def test_job_fires_baseline_before_slot():
    assert job_hours_minute("0-22/2", 55, 60) == ("0,2,4,6,8,10,12,14,16,18,20,22", 54, 0)
    # lead crossing the hour shifts the hours back
    assert job_hours_minute("0-22/2", 0, 60) == ("1,3,5,7,9,11,13,15,17,19,21,23", 59, 0)


@pytest.mark.parametrize(
    "now, expected",
    [
        (datetime(2026, 11, 10, 13, 0, tzinfo=Z), datetime(2026, 11, 10, 14, 55, tzinfo=Z)),
        (datetime(2026, 11, 10, 14, 55, 0, tzinfo=Z), datetime(2026, 11, 10, 16, 55, tzinfo=Z)),
        (datetime(2026, 11, 10, 23, 0, tzinfo=Z), datetime(2026, 11, 11, 0, 55, tzinfo=Z)),
    ],
)
def test_next_slot(now, expected):
    assert next_slot(now, "0-22/2", 55) == expected


def test_slot_for_job_time():
    now = datetime(2026, 11, 10, 14, 54, 0, tzinfo=Z)
    assert slot_for(now, "0-22/2", 55, 360) == datetime(2026, 11, 10, 14, 55, tzinfo=Z)
    assert slot_for(datetime(2026, 11, 10, 15, 54, tzinfo=Z), "0-22/2", 55, 360) is None


def test_scheduler_trigger_next_fire_times():
    from speedtest.config import Config
    from speedtest.scheduler import make_trigger

    trig = make_trigger(Config(baseline_s=60))
    t = trig.get_next_fire_time(None, datetime(2026, 11, 10, 13, 0, tzinfo=Z))
    assert (t.hour, t.minute, t.second) == (14, 54, 0)
    t = trig.get_next_fire_time(None, datetime(2026, 11, 10, 23, 0, tzinfo=Z))
    assert (t.day, t.hour, t.minute) == (11, 0, 54)


# -- store ---------------------------------------------------------------------------------------
def test_store_roundtrip_and_upsert(tmp_path):
    s = Store(tmp_path)
    recs = make_demo_records(1)
    for r in recs:
        s.upsert_record(r)
    assert len(Store(tmp_path).list_records()) == len(recs)
    r0 = dict(recs[0], status="failed")
    s.upsert_record(r0)
    again = Store(tmp_path).list_records()
    assert len(again) == len(recs)
    assert next(r for r in again if r["id"] == r0["id"])["status"] == "failed"
    data = json.loads((tmp_path / "measurements.json").read_text())
    assert data["schema_version"] == 1
    assert not list(tmp_path.glob(".measurements.json.*.tmp"))


def test_store_concurrent_writes(tmp_path):
    s = Store(tmp_path)
    recs = make_demo_records(2)

    def write(chunk):
        for r in chunk:
            s.upsert_record(r)

    threads = [threading.Thread(target=write, args=(recs[i::4],)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(Store(tmp_path).list_records()) == len(recs)


def test_store_corrupt_file_is_moved_aside(tmp_path):
    (tmp_path / "measurements.json").write_text("{not json")
    with pytest.raises(StoreCorruptError):
        Store(tmp_path)
    assert list(tmp_path.glob("measurements.json.corrupt-*"))


def test_settings_validation(tmp_path):
    s = Store(tmp_path)
    saved = s.put_settings({"name": "  Jan Novák ", "advertised_down_mbps": "500,5", "bogus": 1})
    assert saved["name"] == "Jan Novák" and saved["advertised_down_mbps"] == 500.5
    assert "bogus" not in saved
    assert s.get_settings()["advertised_down_mbps"] == 500.5
    with pytest.raises(ValueError):
        clean_settings({"advertised_up_mbps": -1})
    with pytest.raises(ValueError):
        clean_settings({"name": "x" * 500})


def test_other_limit_settings():
    assert clean_settings({})["other_limit_mbps"] is None and clean_settings({})["other_limit_during"] is False
    s = clean_settings({"other_limit_mbps": "10,5", "other_limit_during": "true"})
    assert s["other_limit_mbps"] == 10.5 and s["other_limit_during"] is True
    assert clean_settings({"other_limit_mbps": "", "other_limit_during": False})["other_limit_mbps"] is None
    with pytest.raises(ValueError):
        clean_settings({"other_limit_during": "maybe"})
    with pytest.raises(ValueError):
        clean_settings({"other_limit_mbps": -1})


# -- stats ---------------------------------------------------------------------------------------
def test_quartiles_match_excel_quartile_exc():
    # Excel: QUARTILE.EXC({1..10},1)=2.75, (…,3)=8.25; MEDIAN=5.5
    assert stats.quartiles_exclusive(range(1, 11)) == (2.75, 5.5, 8.25)
    # Excel: QUARTILE.EXC({6,7,15,36,39,40,41,42,43,47,49},1)=15, (…,3)=43
    q1, med, q3 = stats.quartiles_exclusive([6, 7, 15, 36, 39, 40, 41, 42, 43, 47, 49])
    assert (q1, med, q3) == (15, 40, 43)


def test_percentile_inc_matches_excel():
    # Excel PERCENTILE({1,2,3,4,5},0.05)=1.2
    assert stats.percentile_inc([1, 2, 3, 4, 5], 0.05) == pytest.approx(1.2)
    assert stats.percentile_inc([], 0.5) is None


def test_box_whiskers_and_outliers():
    b = stats.box([10, 11, 12, 13, 14, 100])
    assert b["outliers"] == [100]
    assert b["whisker_high"] == 14


@pytest.mark.parametrize(
    "down, up, category, ratio_ok",
    [
        (29.9, 20, "non-NGA", True),
        (30, 10, "NGA 30+", True),
        (30, 9.9, "non-NGA", False),
        (100, 100 / 3, "NGA 100+", True),
        (450, 110, "NGA 100+", False),
        (99.9, 50, "NGA 30+", True),
    ],
)
def test_nga(down, up, category, ratio_ok):
    v = stats.nga(down, up)
    assert v["category"] == category
    assert v["ratio_ok"] is ratio_ok


def _quiet(recs):
    """Demo records with reliable UniFi data and almost no other traffic (before and during)."""
    for r in recs:
        for kind in ("baseline", "during"):
            w = (r.get("network") or {}).get(kind)
            if w:
                w["other_dw_mbps"] = w["other_up_mbps"] = 0.5
                w["verdict"], w["reasons"] = "ok", []
    return recs


def test_traffic_limit_leaves_tests_out_of_pivot_and_overview():
    recs = _quiet(make_demo_records(3))
    slots = slot_times("0-22/2", 55)
    ok_sched = [r for r in recs if r["trigger"] == "scheduled" and r["status"] == "ok" and r["network"]["during"]]
    before, during = ok_sched[0], ok_sched[1]
    before["network"]["baseline"]["other_dw_mbps"] = 50.0
    during["network"]["during"]["other_up_mbps"] = 60.0
    failed = next(r for r in recs if r["status"] == "failed")
    failed["network"]["baseline"]["other_dw_mbps"] = 99.0

    off = {"other_limit_mbps": None}
    on = {"other_limit_mbps": 20}
    both = {"other_limit_mbps": 20, "other_limit_during": True}
    assert stats.exclusion(before, off) is None and stats.exclusion(before, {}) is None
    assert stats.exclusion(before, on) == {
        "nok": [], "limit_mbps": 20.0, "hits": [{"window": "baseline", "direction": "dw", "other_mbps": 50.0}]}
    assert stats.exclusion(during, on) is None  # during only when switched on
    assert stats.exclusion(during, both)["hits"] == [
        {"window": "during", "direction": "up", "other_mbps": 60.0}]
    assert stats.exclusion(failed, both) is None  # failed tests stay "failed"

    pv = stats.pivot(recs, slots, on)
    for m in stats.METRICS:
        assert pv["cells"][m][before["slot_date"]][before["slot_time"]] == stats.EXCLUDED
        assert stats.is_value(pv["cells"][m][during["slot_date"]][during["slot_time"]])
    assert pv["cells"]["download"][failed["slot_date"]][failed["slot_time"]] == stats.FAILED

    n_all = stats.overview(recs, slots)["overall"]["download"]["n"]
    ov = stats.overview(recs, slots, on)
    assert ov["counts"]["excluded"] == 1 and ov["overall"]["download"]["n"] == n_all - 1
    assert ov["other_limit"] == {"limit_mbps": 20.0, "during": False}
    day = next(d for d in ov["per_day"] if d["date"] == before["slot_date"])
    assert day["download"]["n"] == sum(
        1 for v in pv["cells"]["download"][before["slot_date"]].values() if stats.is_value(v))
    ov = stats.overview(recs, slots, both)
    assert ov["counts"]["excluded"] == 2 and ov["overall"]["download"]["n"] == n_all - 2


def test_any_nok_leaves_the_test_out_without_a_limit():
    recs = _quiet(make_demo_records(2))
    slots = slot_times("0-22/2", 55)
    ok_sched = [r for r in recs if r["trigger"] == "scheduled" and r["status"] == "ok" and r["network"]["during"]]
    a, b = ok_sched[0], ok_sched[1]
    a["network"]["baseline"].update(verdict="nok", reasons=["few_samples"])
    b["network"]["during"].update(verdict="nok", reasons=["low_coverage"])
    assert stats.exclusion(a, {}) == {"nok": ["baseline"], "limit_mbps": None, "hits": []}
    assert stats.exclusion(b, {})["nok"] == ["during"]
    # no verdict stored: derived from the summary (coverage 0.5 < 0.9 during the test)
    del b["network"]["during"]["verdict"]
    b["network"]["during"]["coverage"] = 0.5
    assert stats.exclusion(b, {})["nok"] == ["during"]
    # UniFi not configured / no windows: nothing to judge, the test counts
    c = ok_sched[2]
    c["network"] = {"ok": False, "baseline": None, "during": None}
    assert stats.exclusion(c, {}) is None
    pv = stats.pivot(recs, slots, {})
    assert pv["cells"]["download"][a["slot_date"]][a["slot_time"]] == stats.EXCLUDED
    assert pv["cells"]["ping"][b["slot_date"]][b["slot_time"]] == stats.EXCLUDED
    assert c["id"] in pv["counted_ids"] and a["id"] not in pv["counted_ids"]
    assert stats.overview(recs, slots, {})["counts"]["excluded"] == 2


def test_pivot_and_overview_on_demo():
    recs = make_demo_records(4)
    slots = slot_times("0-22/2", 55)
    pv = stats.pivot(recs, slots)
    assert len(pv["days"]) == 4
    n_failed = sum(1 for r in recs if r["status"] != "ok" and r["trigger"] == "scheduled")
    n_cells_failed = sum(1 for d in pv["cells"]["download"].values() for v in d.values() if v == stats.FAILED)
    assert n_cells_failed == n_failed
    ov = stats.overview(recs, slots)
    assert ov["counts"]["manual"] == 2
    n_nok = sum(1 for r in recs if r["trigger"] == "scheduled" and stats.exclusion(r, {}))
    assert ov["counts"]["excluded"] == n_nok + sum(1 for r in recs if r["trigger"] == "manual" and stats.exclusion(r, {}))
    assert ov["overall"]["download"]["n"] == sum(
        1 for r in recs if r["trigger"] == "scheduled" and r["status"] == "ok"
    ) - n_nok
    assert ov["nga"]["p5"]["category"] in {"NGA 100+", "NGA 30+", "non-NGA"}
    assert len(ov["per_day"]) == 4
