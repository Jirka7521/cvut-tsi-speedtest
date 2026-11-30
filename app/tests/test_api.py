"""API + runner end-to-end with a fake nettest (no browser, no UniFi)."""

import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from speedtest import runner as runner_mod
from speedtest.config import Config
from speedtest.main import create_app
from speedtest.nettest import NettestOutcome

RESULT = {
    "download_mbps": 401.2, "upload_mbps": 101.5, "ping_median_ms": 9.3, "ping_min_ms": 8.1,
    "jitter_ms": 0.7, "loss_pct": None, "server": "Test", "client_ip": "203.0.113.1",
    "provider": "ISP", "test_uuid": "u", "open_test_uuid": "O1",
    "result_url": "https://nettest.ctu.gov.cz/cs/Opentest?O1", "source": "result_request",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    calls = {"n": 0, "fail_first": False}

    async def fake_run_nettest(cfg, *, browser_dir, artifacts_dir, artifact_name, on_measure_start=None, on_measure_end=None):
        calls["n"] += 1
        t = time.time()
        if on_measure_start:
            on_measure_start(t)
        if calls["fail_first"] and calls["n"] == 1:
            return NettestOutcome(ok=False, error="boom", result=None, browser_version="Chromium X")
        if on_measure_end:
            on_measure_end(time.time())
        return NettestOutcome(ok=True, error=None, result=dict(RESULT), browser_version="Chromium X",
                              user_agent="UA", capture={"events": []})

    monkeypatch.setattr(runner_mod, "run_nettest", fake_run_nettest)
    cfg = Config(data_dir=tmp_path, baseline_s=0, retry_delay_s=0, manual_block_min=0,
                 unifi_url=None, unifi_api_key_file=tmp_path / "nokey")
    app = create_app(cfg, start_scheduler=False)
    with TestClient(app) as c:
        c.calls = calls
        yield c


def _wait_idle(c, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = c.get("/api/status").json()
        if not st["running"]:
            return st
        time.sleep(0.1)
    raise AssertionError("run did not finish")


def test_health_and_index(client):
    assert client.get("/healthz").json() == {"ok": True}
    r = client.get("/")
    assert r.status_code == 200 and "<html" in r.text.lower()
    assert client.get("/static/app.js").status_code == 200


def test_status_shape(client):
    st = client.get("/api/status").json()
    for key in ("now", "running", "phase", "next_run", "next_slot", "manual_allowed",
                "last_record_id", "version", "unifi_configured", "slot_times"):
        assert key in st
    assert st["slot_times"][0] == "00:55"
    assert st["unifi_configured"] is False


def test_manual_run_records_result(client):
    assert client.post("/api/run").status_code == 202
    st = _wait_idle(client)
    recs = client.get("/api/measurements").json()["records"]
    assert len(recs) == 1
    rec = recs[0]
    assert rec["status"] == "ok" and rec["trigger"] == "manual"
    assert rec["slot_date"] is None and rec["result"]["download_mbps"] == 401.2
    assert rec["network"]["ok"] is False and rec["network"]["error"] == "UniFi not configured"
    assert st["last_record_id"] == rec["id"]
    summary = client.get("/api/summary").json()
    assert summary["counts"]["manual"] == 1


def test_retry_after_failure(client):
    client.calls["fail_first"] = True
    client.post("/api/run")
    _wait_idle(client)
    rec = client.get("/api/measurements").json()["records"][0]
    assert rec["status"] == "ok"
    assert len(rec["attempts"]) == 2 and rec["attempts"][0]["error"] == "boom"


def test_run_conflict_while_running(client, monkeypatch):
    client.post("/api/run")
    second = client.post("/api/run")
    assert second.status_code in (202, 409)
    _wait_idle(client)


def test_other_limit_marks_measurements_and_summary(client):
    import random
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from speedtest.demo import make_record

    rec = make_record(random.Random(3), datetime(2026, 11, 10, 8, 55, tzinfo=ZoneInfo("Europe/Prague")))
    rec["network"]["baseline"]["other_dw_mbps"] = 30.0
    for kind in ("baseline", "during"):
        rec["network"][kind].update(verdict="ok", reasons=[])
    client.app.state.store.upsert_record(rec)
    assert client.get("/api/measurements").json()["records"][0]["excluded"] is None
    assert client.get("/api/summary").json()["counts"]["excluded"] == 0
    r = client.put("/api/settings", json={"other_limit_mbps": "10,0", "other_limit_during": False})
    assert r.status_code == 200 and r.json()["other_limit_mbps"] == 10  # decimal comma accepted
    assert client.put("/api/settings", json={"other_limit_mbps": "abc"}).status_code == 422
    got = client.get("/api/measurements").json()["records"][0]["excluded"]
    assert got["limit_mbps"] == 10 and got["hits"][0]["other_mbps"] == 30.0
    summary = client.get("/api/summary").json()
    assert summary["counts"]["excluded"] == 1 and summary["overall"]["download"]["n"] == 0
    assert summary["other_limit"] == {"limit_mbps": 10.0, "during": False}
    # the stored record itself is not changed
    assert "excluded" not in client.get("/export.json").json()["records"][0]


def test_settings_roundtrip_and_validation(client):
    r = client.put("/api/settings", json={"name": "Jan", "advertised_down_mbps": 500})
    assert r.status_code == 200 and r.json()["advertised_down_mbps"] == 500
    assert client.get("/api/settings").json()["name"] == "Jan"
    bad = client.put("/api/settings", json={"advertised_up_mbps": -5})
    assert bad.status_code == 422


def test_exports(client):
    client.post("/api/run")
    _wait_idle(client)
    x = client.get("/export.xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert "attachment" in x.headers["content-disposition"]
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(x.content))
    assert "Parametry_pripojky" in wb.sheetnames and "Log" in wb.sheetnames
    j = client.get("/export.json")
    assert j.status_code == 200 and j.json()["schema_version"] == 1


def test_artifact_path_traversal_blocked(client):
    assert client.get("/artifacts/..%2Fmeasurements.json").status_code == 404
    assert client.get("/artifacts/missing.png").status_code == 404
