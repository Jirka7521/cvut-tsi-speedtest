"""Re-run the automatic UniFi reliability check (speedtest.quality) on stored records.

Runs by itself at startup for every record checked by an older version of the rules (or
never checked). The windows are recomputed from the record's raw capture
(data/raw/<id>.json) with exactly the code used after a live measurement; when the raw
capture is missing, the verdict is derived from the stored summary instead. A copy of
measurements.json is written first.

    python -m speedtest.recheck [--force]     # --force: re-check every record
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from . import quality
from .netmon import keep_heartbeats, network_windows
from .store import Store
from .unifi import GatewaySample

log = logging.getLogger(__name__)


def _load_monitor_raw(raw_dir: Path, rec_id: str) -> dict[str, Any] | None:
    path = raw_dir / f"{rec_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    mon = data.get("monitor") if isinstance(data, dict) else None
    if not isinstance(mon, dict) or not isinstance(mon.get("marks"), dict):
        return None
    return mon


def windows_from_raw(mon: dict[str, Any], default_interval: float = 3.0) -> tuple[dict | None, dict | None]:
    samples = [
        GatewaySample(s.get("fetched_at"), s.get("heartbeat_at"), s.get("rx_bps"), s.get("tx_bps"), None)
        for s in mon.get("gateway_samples") or []
        if isinstance(s, dict) and s.get("fetched_at") is not None
    ]
    self_series = [tuple(x) for x in mon.get("self_samples") or [] if isinstance(x, list) and len(x) == 3]
    marks = {k: float(v) for k, v in mon["marks"].items() if isinstance(v, (int, float))}
    return network_windows(keep_heartbeats(samples), self_series, marks, default_interval)


def _with_fallback(window: dict | None, kind: str) -> dict | None:
    if not isinstance(window, dict) or not window:
        return window
    w = dict(window)
    w["verdict"], w["reasons"] = quality.fallback_assess(window, kind)
    w["low_confidence"] = w["verdict"] == quality.NOK
    return w


def recheck_record(rec: dict[str, Any], raw_dir: Path, default_interval: float = 3.0) -> tuple[dict, str]:
    """(updated record, "raw" | "summary" | "skipped")."""
    net = rec.get("network")
    if not isinstance(net, dict):
        return rec, "skipped"
    new_net = dict(net)
    source = "summary"
    mon = _load_monitor_raw(raw_dir, str(rec.get("id")))
    if mon is not None and net.get("ok") is not False:
        try:
            new_net["baseline"], new_net["during"] = windows_from_raw(mon, default_interval)
            source = "raw"
        except (TypeError, ValueError, KeyError) as exc:
            log.warning("recheck %s: raw capture unusable (%s); using the stored summary", rec.get("id"), exc)
    if source == "summary":
        new_net["baseline"] = _with_fallback(net.get("baseline"), "baseline")
        new_net["during"] = _with_fallback(net.get("during"), "during")
    new_net["quality_version"] = quality.QUALITY_VERSION
    out = dict(rec)
    out["network"] = new_net
    return out, source


def recheck_store(store: Store, *, force: bool = False, default_interval: float = 3.0) -> dict[str, int]:
    counts = {"raw": 0, "summary": 0, "skipped": 0, "current": 0}
    changed = []
    for rec in store.list_records():
        net = rec.get("network")
        if not force and isinstance(net, dict) and net.get("quality_version") == quality.QUALITY_VERSION:
            counts["current"] += 1
            continue
        if rec.get("status") == "running":
            counts["skipped"] += 1
            continue
        new, source = recheck_record(rec, store.raw_dir, default_interval)
        counts[source] += 1
        if source != "skipped":
            changed.append(new)
    if changed:
        backup = store.backup_measurements(f"bak-recheck-{datetime.now():%Y%m%dT%H%M%S}")
        store.upsert_many(changed)
        log.info("UniFi reliability re-check v%s: %d from raw, %d from summary (backup %s)",
                 quality.QUALITY_VERSION, counts["raw"], counts["summary"], backup)
    return counts


def main() -> None:
    from .config import Config

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true", help="re-check every record, not only outdated ones")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = Config.from_env()
    print(recheck_store(Store(cfg.data_dir), force=args.force, default_interval=cfg.unifi_poll_s))


if __name__ == "__main__":
    main()
