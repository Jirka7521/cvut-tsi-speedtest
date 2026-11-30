"""Minimal async client for the UniFi Network Integration API (API-key auth)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx


class UnifiError(Exception):
    """Any UniFi failure. The message never contains the API key."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class GatewaySample:
    fetched_at: float
    heartbeat_at: float | None
    rx_bps: float | None  # WAN download
    tx_bps: float | None  # WAN upload
    raw: dict


_GATEWAY_MODEL_RE = re.compile(r"^(UDR|UDM|UCG|UXG|UDW|EFG|UX)", re.IGNORECASE)


def parse_iso(value: Any) -> float | None:
    """Parse an ISO-8601 timestamp ('Z' or offset) to epoch seconds; None if unparsable."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _items(payload: Any) -> list[dict]:
    if isinstance(payload, dict):
        payload = payload.get("data")
    return [x for x in payload if isinstance(x, dict)] if isinstance(payload, list) else []


def pick_gateway(devices: list[dict], gateway_id: str | None, host: str | None) -> dict | None:
    if gateway_id:
        for d in devices:
            if d.get("id") == gateway_id:
                return d
        return None
    for d in devices:
        feats = d.get("features")
        if isinstance(feats, list) and any("gateway" in str(f).lower() for f in feats):
            return d
        if isinstance(feats, dict) and any("gateway" in str(f).lower() for f in feats):
            return d
    for d in devices:
        if _GATEWAY_MODEL_RE.match(str(d.get("model") or "")):
            return d
    if host:
        for d in devices:
            if d.get("ipAddress") == host:
                return d
    return None


class UnifiClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        verify_tls: bool = False,
        site_id: str | None = None,
        gateway_id: str | None = None,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._host = urlparse(self._base_url).hostname
        self._cfg_site_id = site_id
        self._cfg_gateway_id = gateway_id
        self._info: dict | None = None
        self._client = httpx.AsyncClient(
            base_url=f"{self._base_url}/proxy/network/integration/v1",
            headers={"X-API-KEY": api_key, "Accept": "application/json"},
            verify=verify_tls,
            timeout=timeout,
            transport=transport,
        )

    async def raw_get(self, path: str, params: dict | None = None) -> Any:
        path = "/" + path.lstrip("/")
        try:
            resp = await self._client.get(path, params=params)
        except httpx.HTTPError as e:
            raise UnifiError(f"GET {path}: {type(e).__name__}") from None
        if resp.status_code >= 400:
            raise UnifiError(f"GET {path} -> HTTP {resp.status_code}", resp.status_code)
        try:
            return resp.json()
        except ValueError:
            raise UnifiError(f"GET {path}: invalid JSON") from None

    async def discover(self) -> dict:
        if self._info is not None:
            return self._info
        site_id = self._cfg_site_id
        if not site_id:
            sites = _items(await self.raw_get("/sites"))
            if not sites:
                raise UnifiError("no UniFi sites found")
            chosen = next((s for s in sites if s.get("internalReference") == "default"), None)
            if chosen is None and len(sites) == 1:
                chosen = sites[0]
            if chosen is None:
                raise UnifiError("multiple UniFi sites, none is 'default'; set UNIFI_SITE_ID")
            site_id = chosen.get("id")
            if not site_id:
                raise UnifiError("site without id")
        devices = _items(await self.raw_get(f"/sites/{site_id}/devices", {"limit": 200}))
        gw = pick_gateway(devices, self._cfg_gateway_id, self._host)
        if gw is None:
            if self._cfg_gateway_id:
                gw = {"id": self._cfg_gateway_id}
            else:
                raise UnifiError("gateway device not found")
        self._info = {
            "site_id": site_id,
            "gateway": {
                "id": gw.get("id"),
                "name": gw.get("name"),
                "model": gw.get("model"),
                "ip": gw.get("ipAddress"),
            },
        }
        return self._info

    async def _with_rediscover(self, build_path):
        info = await self.discover()
        try:
            return await self.raw_get(build_path(info))
        except UnifiError as e:
            if e.status != 404:
                raise
        self._info = None
        info = await self.discover()
        return await self.raw_get(build_path(info))

    async def gateway_sample(self) -> GatewaySample:
        data = await self._with_rediscover(
            lambda i: f"/sites/{i['site_id']}/devices/{i['gateway']['id']}/statistics/latest"
        )
        now = time.time()
        if not isinstance(data, dict):
            raise UnifiError("statistics: unexpected response shape")
        uplink = data.get("uplink") if isinstance(data.get("uplink"), dict) else {}
        return GatewaySample(
            fetched_at=now,
            heartbeat_at=parse_iso(data.get("lastHeartbeatAt")),
            rx_bps=_num(uplink.get("rxRateBps")),
            tx_bps=_num(uplink.get("txRateBps")),
            raw=data,
        )

    async def client_count(self) -> int | None:
        info = await self.discover()
        path = f"/sites/{info['site_id']}/clients"
        try:
            data = await self.raw_get(path, {"limit": 1})
        except UnifiError as e:
            if e.status != 404:
                raise
            self._info = None
            info = await self.discover()
            data = await self.raw_get(f"/sites/{info['site_id']}/clients", {"limit": 1})
        total = data.get("totalCount") if isinstance(data, dict) else None
        return int(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else None

    async def aclose(self) -> None:
        await self._client.aclose()
