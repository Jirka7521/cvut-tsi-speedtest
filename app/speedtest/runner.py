"""One measurement run: UniFi baseline -> nettest (with one retry) -> post sampling -> save.

Timeline of a scheduled run (slot 14:55, BASELINE_S=60):
  14:54:00  job fires; network monitor starts (self traffic 1 Hz, UniFi gateway every 3 s)
  14:55:00  baseline ends; Chromium opens nettest.cz; the test starts ~1-3 s later
  ~14:56    result submitted; monitor keeps polling until the next gateway heartbeat (<= 45 s)
            record written to data/measurements.json, raw captures to data/raw/<id>.json
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import __version__
from .config import Config
from .netmon import NetworkMonitor
from .nettest import NettestOutcome, run_nettest
from .slots import next_slot, slot_for, slot_times
from .store import Store
from .unifi import UnifiClient

log = logging.getLogger(__name__)


def _iso(ts: float, zone: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, zone).isoformat(timespec="seconds")


class Runner:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self.zone = ZoneInfo(cfg.tz)
        self.slot_times = slot_times(cfg.schedule_hours, cfg.schedule_minute)
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.phase: str | None = None
        self.current_id: str | None = None
        records = store.list_records()
        self.last_record_id: str | None = records[-1]["id"] if records else None

    # -- state ----------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._lock.locked()

    def now(self) -> datetime:
        return datetime.now(self.zone)

    def next_slot(self) -> datetime:
        return next_slot(self.now(), self.cfg.schedule_hours, self.cfg.schedule_minute)

    def manual_block_reason(self) -> str | None:
        if self.running:
            return "A test is already running."
        nxt = self.next_slot()
        job_at = nxt.timestamp() - self.cfg.baseline_s
        if job_at - time.time() < self.cfg.manual_block_min * 60:
            return f"The scheduled test at {nxt:%H:%M} starts soon; try again after it."
        return None

    def unifi_configured(self) -> bool:
        return bool(self.cfg.unifi_url and self.cfg.unifi_api_key())

    def status(self) -> dict[str, Any]:
        nxt = self.next_slot()
        reason = self.manual_block_reason()
        return {
            "now": self.now().isoformat(timespec="seconds"),
            "running": self.running,
            "phase": self.phase,
            "current_id": self.current_id,
            "next_run": nxt.isoformat(timespec="seconds"),
            "next_slot": f"{nxt:%H:%M}",
            "manual_allowed": reason is None,
            "manual_block_reason": reason,
            "last_record_id": self.last_record_id,
            "version": __version__,
            "unifi_configured": self.unifi_configured(),
            "slot_times": self.slot_times,
        }

    # -- triggers -------------------------------------------------------------------------------
    async def run_scheduled(self) -> None:
        """APScheduler job: fires BASELINE_S before a slot."""
        now = self.now()
        slot = slot_for(now, self.cfg.schedule_hours, self.cfg.schedule_minute, self.cfg.baseline_s + 300)
        if slot is None:
            log.warning("scheduled job fired at %s but no slot is near; skipping", now)
            return
        log.info("scheduled run for slot %s", slot.strftime("%Y-%m-%d %H:%M"))
        await self._run("scheduled", slot)

    def start_manual(self) -> None:
        reason = self.manual_block_reason()
        if reason:
            raise RuntimeError(reason)
        self._task = asyncio.create_task(self._run("manual", None))

    async def shutdown(self) -> None:
        """Cancel a run in progress (container stopping): it is saved as 'aborted'."""
        tasks = [t for t in asyncio.all_tasks() if getattr(t, "_speedtest_run", False) and not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- the run --------------------------------------------------------------------------------
    def _make_unifi(self) -> UnifiClient | None:
        key = self.cfg.unifi_api_key()
        if not (self.cfg.unifi_url and key):
            return None
        return UnifiClient(
            self.cfg.unifi_url,
            key,
            verify_tls=self.cfg.unifi_verify_tls,
            site_id=self.cfg.unifi_site_id,
            gateway_id=self.cfg.unifi_gateway_id,
        )

    async def _run(self, trigger: str, slot: datetime | None) -> None:
        current = asyncio.current_task()
        if current is not None:
            current._speedtest_run = True  # type: ignore[attr-defined]
        if self._lock.locked():
            log.info("%s run waiting for the run in progress to finish", trigger)
        async with self._lock:
            await self._run_locked(trigger, slot)

    async def _run_locked(self, trigger: str, slot: datetime | None) -> None:
        cfg, zone = self.cfg, self.zone
        start_local = self.now()
        rec_id = f"{(slot or start_local):%Y%m%dT%H%M%S}-{secrets.token_hex(2)}"
        record: dict[str, Any] = {
            "id": rec_id,
            "trigger": trigger,
            "slot_date": slot.date().isoformat() if slot else None,
            "slot_time": f"{slot:%H:%M}" if slot else None,
            "started_at": None,
            "finished_at": None,
            "status": "running",
            "attempts": [],
            "result": None,
            "env": {"browser_version": None, "user_agent": None, "cpu_avg_pct": None, "cpu_max_core_pct": None},
            "network": None,
        }
        self.current_id = rec_id
        unifi = self._make_unifi()
        monitor = NetworkMonitor(unifi, poll_s=cfg.unifi_poll_s)
        captures: list[dict[str, Any]] = []
        outcome: NettestOutcome | None = None
        finished_monitor = False
        try:
            self.phase = "baseline"
            await monitor.start()
            monitor.mark("baseline_start")
            if slot is not None:
                delay = slot.timestamp() - time.time()
                delay = max(0.0, min(delay, cfg.baseline_s + 120))
            else:
                delay = float(cfg.baseline_s)
            await asyncio.sleep(delay)
            monitor.mark("baseline_end")

            for attempt in (1, 2):
                self.phase = "testing"
                att_start = time.time()
                if record["started_at"] is None:
                    record["started_at"] = _iso(att_start, zone)
                record["attempts"].append({"started_at": _iso(att_start, zone), "error": None, "screenshot": None})
                monitor.marks.pop("test_end", None)
                monitor.mark("test_start", att_start)
                try:
                    outcome = await asyncio.wait_for(
                        run_nettest(
                            cfg,
                            browser_dir=self.store.browser_dir,
                            artifacts_dir=self.store.artifacts_dir,
                            artifact_name=f"{rec_id}-{attempt}",
                            on_measure_start=lambda t: monitor.mark("test_start", t),
                            on_measure_end=lambda t: monitor.mark("test_end", t),
                        ),
                        timeout=cfg.test_timeout_s + cfg.nettest_result_wait_s + 90,
                    )
                except asyncio.TimeoutError:
                    outcome = NettestOutcome(ok=False, error="hard timeout (browser did not finish)", result=None)
                captures.append(outcome.capture)
                record["attempts"][-1].update(error=outcome.error, screenshot=outcome.screenshot)
                record["env"]["browser_version"] = outcome.browser_version
                record["env"]["user_agent"] = outcome.user_agent
                if outcome.ok:
                    break
                if attempt == 1:
                    log.info("attempt 1 failed (%s); retrying in %s s", outcome.error, cfg.retry_delay_s)
                    self.phase = "retry_wait"
                    await asyncio.sleep(cfg.retry_delay_s)

            if "test_end" not in monitor.marks:
                monitor.mark("test_end")
            self.phase = "post"
            await monitor.finish(cfg.unifi_post_wait_s if outcome and outcome.ok else 0.0)
            finished_monitor = True
            record["status"] = "ok" if outcome and outcome.ok else "failed"
            record["result"] = outcome.result if outcome and outcome.ok else None
        except asyncio.CancelledError:
            record["status"] = "aborted"
            if record["attempts"]:
                record["attempts"][-1]["error"] = record["attempts"][-1]["error"] or "aborted (container stopped)"
            else:
                record["attempts"].append({"started_at": _iso(time.time(), zone), "error": "aborted before the test started", "screenshot": None})
            raise
        except Exception as exc:  # noqa: BLE001 - never lose a record because of a bug
            log.exception("run %s crashed", rec_id)
            record["status"] = "failed"
            record["attempts"].append({"started_at": _iso(time.time(), zone), "error": f"internal error: {exc}", "screenshot": None})
        finally:
            self.phase = "saving"
            if not finished_monitor:
                try:
                    await asyncio.shield(monitor.finish(0.0))
                except BaseException:  # noqa: BLE001
                    pass
            try:
                record["network"] = monitor.network_summary()
                record["env"].update(monitor.cpu_summary())
            except Exception as exc:  # noqa: BLE001
                log.warning("network summary failed: %s", exc)
                record["network"] = {"ok": False, "error": f"summary failed: {exc}", "gateway": None,
                                     "clients_total": None, "heartbeat_s": None, "baseline": None, "during": None}
            if record["started_at"] is None:
                record["started_at"] = start_local.isoformat(timespec="seconds")
            record["finished_at"] = _iso(time.time(), zone)
            try:
                self.store.upsert_record(record)
                self.store.save_raw(rec_id, {"record_id": rec_id, "nettest": captures, "monitor": monitor.raw()})
                self.last_record_id = rec_id
            except Exception:  # noqa: BLE001
                log.exception("could not save record %s", rec_id)
            if unifi is not None:
                try:
                    await unifi.aclose()
                except Exception:  # noqa: BLE001
                    pass
            self.phase = None
            self.current_id = None
            r = record.get("result") or {}
            log.info(
                "run %s %s: dw=%s up=%s rtt=%s other_baseline=%s",
                rec_id, record["status"], r.get("download_mbps"), r.get("upload_mbps"), r.get("ping_median_ms"),
                ((record.get("network") or {}).get("baseline") or {}).get("other_dw_mbps"),
            )
