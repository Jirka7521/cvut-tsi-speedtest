"""Live diagnostics: run once inside the container before relying on the schedule.

    docker compose run --rm speedtest python -m speedtest.spike [--no-nettest] [--no-unifi] [--seconds 120]

1. UniFi: lists sites/devices, the chosen gateway, statistics/latest and the client count, then
   samples the gateway for --seconds to show the heartbeat interval and the uplink rates.
2. nettest: runs one real measurement and prints the parsed result plus the measurement server
   address/port (needed for a tight firewall rule).
Everything is also written to data/raw/spike-<timestamp>.json (API key never included).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

from .config import Config
from .nettest import run_nettest
from .store import Store
from .unifi import UnifiClient, UnifiError


def _print(title: str, obj) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str)[:6000])


async def spike_unifi(cfg: Config, seconds: int, out: dict) -> None:
    key = cfg.unifi_api_key()
    if not (cfg.unifi_url and key):
        print("UniFi: not configured (UNIFI_URL / secrets/unifi_api_key)")
        return
    client = UnifiClient(cfg.unifi_url, key, verify_tls=cfg.unifi_verify_tls,
                         site_id=cfg.unifi_site_id, gateway_id=cfg.unifi_gateway_id)
    try:
        out["sites"] = await client.raw_get("/sites")
        _print("UniFi /sites", out["sites"])
        info = await client.discover()
        out["discover"] = info
        _print("UniFi chosen site + gateway", info)
        out["devices"] = await client.raw_get(f"/sites/{info['site_id']}/devices", {"limit": 200})
        _print("UniFi devices (names/models/features)", [
            {k: d.get(k) for k in ("id", "name", "model", "ipAddress", "features", "state")}
            for d in out["devices"].get("data", [])
        ])
        sample = await client.gateway_sample()
        out["statistics_latest"] = sample.raw
        _print("UniFi gateway statistics/latest", sample.raw)
        out["clients_total"] = await client.client_count()
        print(f"\nclients connected: {out['clients_total']}")
        print(f"\nSampling gateway every 2 s for {seconds} s (heartbeat changes marked *):")
        samples, last_hb = [], None
        t_end = time.time() + seconds
        while time.time() < t_end:
            s = await client.gateway_sample()
            changed = s.heartbeat_at != last_hb
            last_hb = s.heartbeat_at
            samples.append({"t": s.fetched_at, "hb": s.heartbeat_at, "rx_bps": s.rx_bps, "tx_bps": s.tx_bps})
            rx = f"{s.rx_bps / 1e6:8.2f}" if s.rx_bps is not None else "    None"
            tx = f"{s.tx_bps / 1e6:8.2f}" if s.tx_bps is not None else "    None"
            print(f"  {datetime.now():%H:%M:%S} {'*' if changed else ' '} hb={s.heartbeat_at} rx={rx} Mb/s tx={tx} Mb/s")
            await asyncio.sleep(2)
        out["samples"] = samples
        hbs = sorted({s["hb"] for s in samples if s["hb"]})
        if len(hbs) > 1:
            gaps = [b - a for a, b in zip(hbs, hbs[1:])]
            print(f"\nheartbeat interval: min {min(gaps):.1f} s, max {max(gaps):.1f} s")
    except UnifiError as exc:
        print(f"\nUniFi ERROR: {exc}")
        out["error"] = str(exc)
    finally:
        await client.aclose()


async def spike_nettest(cfg: Config, store: Store, out: dict) -> None:
    print("\nRunning one nettest.cz measurement (about 1 minute)...")
    marks = {}
    outcome = await run_nettest(
        cfg,
        browser_dir=store.browser_dir,
        artifacts_dir=store.artifacts_dir,
        artifact_name=f"spike-{int(time.time())}",
        on_measure_start=lambda t: marks.__setitem__("start", t),
        on_measure_end=lambda t: marks.__setitem__("end", t),
    )
    out["nettest"] = {"ok": outcome.ok, "error": outcome.error, "result": outcome.result,
                      "browser": outcome.browser_version, "user_agent": outcome.user_agent,
                      "marks": marks, "capture": outcome.capture, "screenshot": outcome.screenshot}
    treq = outcome.capture.get("test_request") or {}
    _print("testRequest (server assignment)", {k: treq.get(k) for k in (
        "test_server_name", "test_server_address", "test_server_port", "test_server_encryption",
        "test_server_type", "client_remote_ip", "provider", "test_duration", "test_numthreads")})
    _print("events", outcome.capture.get("events"))
    _print("parsed result", outcome.result if outcome.ok else {"error": outcome.error, "screenshot": outcome.screenshot})
    if marks.get("start") and marks.get("end"):
        print(f"\nmeasurement traffic window: {marks['end'] - marks['start']:.1f} s")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-nettest", action="store_true")
    ap.add_argument("--no-unifi", action="store_true")
    ap.add_argument("--seconds", type=int, default=120)
    args = ap.parse_args()
    cfg = Config.from_env()
    import os

    for var in ("HOME", "XDG_CACHE_HOME"):
        if os.environ.get(var):
            Path(os.environ[var]).mkdir(parents=True, exist_ok=True)
    store = Store(cfg.data_dir)
    out: dict = {"started": datetime.now().isoformat()}
    if not args.no_unifi:
        await spike_unifi(cfg, args.seconds, out)
    if not args.no_nettest:
        await spike_nettest(cfg, store, out)
    path = Path(store.raw_dir) / f"spike-{datetime.now():%Y%m%dT%H%M%S}.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\nSaved everything to {path}")


if __name__ == "__main__":
    asyncio.run(main())
