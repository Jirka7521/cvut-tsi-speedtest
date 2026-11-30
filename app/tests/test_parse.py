"""nettest capture parsing (synthetic captures shaped like the site's RMBT client traffic)."""

from speedtest.nettest_parse import is_complete, parse_capture

PINGS = [{"value": v + 200_000, "value_server": v, "time_ns": i * 10**9} for i, v in
         enumerate([9_100_000, 8_900_000, 9_400_000, 9_000_000, 12_000_000])]

CAPTURE = {
    "test_request": {
        "test_server_name": "CZ.NIC Praha",
        "client_remote_ip": "203.0.113.17",
        "provider": "Demo ISP",
        "test_uuid": "abc-uuid",
    },
    "result_request": {
        "test_speed_download": 412345,  # kbit/s
        "test_speed_upload": 104567,
        "test_ping_shortest": 8_900_000,  # ns
        "pings": PINGS,
        "test_uuid": "abc-uuid",
    },
    "testresult": {"testresult": [{"open_test_uuid": "O1234"}]},
    "result_hash_uuid": "abc-uuid",
}


def test_parse_from_result_request():
    r = parse_capture(CAPTURE)
    assert r["source"] == "result_request"
    assert r["download_mbps"] == 412.35 and r["upload_mbps"] == 104.57
    assert r["ping_median_ms"] == 9.1
    assert r["ping_min_ms"] == 8.9
    assert r["jitter_ms"] is not None and r["jitter_ms"] > 0
    assert r["server"] == "CZ.NIC Praha" and r["client_ip"] == "203.0.113.17"
    assert r["open_test_uuid"] == "O1234"
    assert r["result_url"] == "https://nettest.ctu.gov.cz/cs/Opentest?O1234"
    assert is_complete(r)


def test_fallback_to_opentests():
    cap = {"opentest": {"download_kbit": 300000, "upload_kbit": 90000, "ping_ms": 11.2, "open_test_uuid": "O9"}}
    r = parse_capture(cap)
    assert r["source"] == "opentests"
    assert (r["download_mbps"], r["upload_mbps"], r["ping_median_ms"]) == (300.0, 90.0, 11.2)
    assert r["result_url"].endswith("O9")


def test_fallback_to_dom_with_czech_decimal_comma():
    cap = {"dom": {"download": "412,3 Mbit/s", "upload": "104,6 Mbit/s", "ping": "9 ms"}}
    r = parse_capture(cap)
    assert r["source"] == "dom"
    assert (r["download_mbps"], r["upload_mbps"], r["ping_median_ms"]) == (412.3, 104.6, 9.0)


def test_incomplete_capture():
    r = parse_capture({"test_request": {"test_server_name": "x"}})
    assert not is_complete(r)
    assert r["download_mbps"] is None
