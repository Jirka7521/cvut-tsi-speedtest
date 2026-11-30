from datetime import datetime, timezone

import httpx
import pytest

from speedtest.unifi import UnifiClient, UnifiError, parse_iso

KEY = "SECRET-KEY-123"
BASE = "https://192.168.133.1"
P = "/proxy/network/integration/v1"


def make(handler, **kw):
    return UnifiClient(BASE, KEY, transport=httpx.MockTransport(handler), **kw)


def sites(*items):
    return {"count": len(items), "data": list(items)}


DEVICES = {"data": [
    {"id": "sw1", "name": "Switch", "model": "USW-24", "features": ["switching"], "ipAddress": "192.168.133.5"},
    {"id": "gw1", "name": "UDR7", "model": "UDR7", "features": ["Gateway", "switching"], "ipAddress": "192.168.133.1"},
]}


def std_handler(calls=None, devices=DEVICES, site_list=None):
    site_list = site_list or sites({"id": "s1", "internalReference": "default", "name": "Default"})

    def h(req: httpx.Request):
        if calls is not None:
            calls.append(req.url.path)
        assert req.headers["X-API-KEY"] == KEY
        p = req.url.path.removeprefix(P)
        if p == "/sites":
            return httpx.Response(200, json=site_list)
        if p == "/sites/s1/devices":
            return httpx.Response(200, json=devices)
        if p.endswith("/statistics/latest"):
            return httpx.Response(200, json={
                "lastHeartbeatAt": "2026-11-10T13:54:12Z",
                "uplink": {"txRateBps": 1000000, "rxRateBps": 8000000}})
        if p == "/sites/s1/clients":
            return httpx.Response(200, json={"totalCount": 42, "data": []})
        return httpx.Response(404)
    return h


async def test_discover_default_site_and_gateway_by_features():
    c = make(std_handler())
    info = await c.discover()
    assert info["site_id"] == "s1"
    assert info["gateway"] == {"id": "gw1", "name": "UDR7", "model": "UDR7", "ip": "192.168.133.1"}
    await c.aclose()


async def test_discover_cached():
    calls = []
    c = make(std_handler(calls))
    await c.discover()
    await c.discover()
    assert calls.count(P + "/sites") == 1


async def test_site_single_non_default():
    c = make(std_handler(site_list=sites({"id": "s1", "internalReference": "x"})))
    assert (await c.discover())["site_id"] == "s1"


async def test_site_multiple_without_default_fails():
    c = make(std_handler(site_list=sites({"id": "a"}, {"id": "b"})))
    with pytest.raises(UnifiError):
        await c.discover()


async def test_configured_site_skips_listing():
    calls = []
    c = make(std_handler(calls), site_id="s1")
    await c.discover()
    assert P + "/sites" not in calls


async def test_gateway_by_model_and_ip_and_config():
    devs = {"data": [{"id": "a", "model": "USW"}, {"id": "b", "model": "UDM-Pro"}]}
    assert (await make(std_handler(devices=devs)).discover())["gateway"]["id"] == "b"
    devs = {"data": [{"id": "a", "model": "X"}, {"id": "b", "model": "Y", "ipAddress": "192.168.133.1"}]}
    assert (await make(std_handler(devices=devs)).discover())["gateway"]["id"] == "b"
    assert (await make(std_handler(), gateway_id="sw1").discover())["gateway"]["id"] == "sw1"
    with pytest.raises(UnifiError):
        await make(std_handler(devices={"data": [{"id": "a", "model": "X"}]})).discover()


async def test_gateway_sample_parse():
    c = make(std_handler())
    s = await c.gateway_sample()
    assert s.heartbeat_at == datetime(2026, 11, 10, 13, 54, 12, tzinfo=timezone.utc).timestamp()
    assert s.rx_bps == 8000000 and s.tx_bps == 1000000
    assert s.raw["uplink"]["rxRateBps"] == 8000000


async def test_gateway_sample_missing_fields():
    def h(req):
        p = req.url.path.removeprefix(P)
        if p == "/sites":
            return httpx.Response(200, json=sites({"id": "s1", "internalReference": "default"}))
        if p == "/sites/s1/devices":
            return httpx.Response(200, json=DEVICES)
        return httpx.Response(200, json={"uptimeSec": 5})
    s = await make(h).gateway_sample()
    assert s.heartbeat_at is None and s.rx_bps is None and s.tx_bps is None


def test_parse_iso():
    assert parse_iso("2026-11-10T13:54:12Z") == parse_iso("2026-11-10T14:54:12+01:00")
    assert parse_iso(None) is None and parse_iso("garbage") is None


async def test_client_count():
    assert await make(std_handler()).client_count() == 42


async def test_401_does_not_leak_key():
    def h(req):
        return httpx.Response(401, json={"message": "nope"})
    c = make(h)
    with pytest.raises(UnifiError) as ei:
        await c.discover()
    assert "401" in str(ei.value) and "/sites" in str(ei.value)
    assert KEY not in str(ei.value) and KEY not in repr(ei.value)


async def test_transport_error_wrapped():
    def h(req):
        raise httpx.ConnectError("boom " + KEY)
    with pytest.raises(UnifiError) as ei:
        await make(h).discover()
    assert KEY not in str(ei.value)


async def test_404_rediscovers_once():
    state = {"gw": "old", "stats": 0}

    def h(req):
        p = req.url.path.removeprefix(P)
        if p == "/sites":
            return httpx.Response(200, json=sites({"id": "s1", "internalReference": "default"}))
        if p == "/sites/s1/devices":
            return httpx.Response(200, json={"data": [{"id": state["gw"], "features": ["gateway"]}]})
        if p.endswith("/statistics/latest"):
            state["stats"] += 1
            if state["gw"] == "old" and "/old/" in p:
                state["gw"] = "new"
                return httpx.Response(404)
            return httpx.Response(200, json={"uplink": {"rxRateBps": 1, "txRateBps": 2}})
        return httpx.Response(404)
    c = make(h)
    s = await c.gateway_sample()
    assert s.rx_bps == 1 and state["stats"] == 2
    assert (await c.discover())["gateway"]["id"] == "new"


async def test_404_twice_raises():
    def h(req):
        p = req.url.path.removeprefix(P)
        if p == "/sites":
            return httpx.Response(200, json=sites({"id": "s1", "internalReference": "default"}))
        if p == "/sites/s1/devices":
            return httpx.Response(200, json=DEVICES)
        return httpx.Response(404)
    with pytest.raises(UnifiError) as ei:
        await make(h).gateway_sample()
    assert ei.value.status == 404


async def test_raw_get():
    assert await make(std_handler()).raw_get("/sites") is not None
