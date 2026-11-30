"""Runtime configuration, read once from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


def _str(name: str, default: str | None) -> str | None:
    raw = os.environ.get(name, "").strip()
    return raw or default


@dataclass(frozen=True)
class Config:
    data_dir: Path = Path("/data")
    tz: str = "Europe/Prague"
    # Cron "hour" field of the measurement slots and the slot minute (test starts at HH:MM:00).
    schedule_hours: str = "0-22/2"
    schedule_minute: int = 55
    # Seconds of UniFi/self-traffic sampling before the test starts (the job fires this much earlier).
    baseline_s: int = 60
    test_timeout_s: int = 180
    retry_delay_s: int = 60
    # A manual "run now" is refused if a scheduled slot starts within this many minutes.
    manual_block_min: int = 8

    nettest_url: str = "https://nettest.ctu.gov.cz/cs/Test"
    nettest_run_qos: bool = False
    # Extra seconds to wait for the result page/JSON after the measurement itself has finished.
    nettest_result_wait_s: int = 30

    unifi_url: str | None = "https://192.168.133.1"
    unifi_api_key_file: Path = Path("/run/secrets/unifi_api_key")
    unifi_verify_tls: bool = False
    unifi_site_id: str | None = None
    unifi_gateway_id: str | None = None
    unifi_poll_s: float = 3.0
    # After the test, keep sampling until the next gateway heartbeat (at most this long).
    unifi_post_wait_s: float = 45.0

    xlsx_chartex: bool = True
    log_level: str = "INFO"
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            data_dir=Path(_str("DATA_DIR", "/data")),
            tz=_str("APP_TZ", None) or _str("TZ", "Europe/Prague"),
            schedule_hours=_str("SCHEDULE_HOURS", "0-22/2"),
            schedule_minute=_int("SCHEDULE_MINUTE", 55),
            baseline_s=_int("BASELINE_S", 60),
            test_timeout_s=_int("TEST_TIMEOUT_S", 180),
            retry_delay_s=_int("RETRY_DELAY_S", 60),
            manual_block_min=_int("MANUAL_BLOCK_MIN", 8),
            nettest_url=_str("NETTEST_URL", "https://nettest.ctu.gov.cz/cs/Test"),
            nettest_run_qos=_bool("NETTEST_RUN_QOS", False),
            nettest_result_wait_s=_int("NETTEST_RESULT_WAIT_S", 30),
            unifi_url=_str("UNIFI_URL", "https://192.168.133.1"),
            unifi_api_key_file=Path(_str("UNIFI_API_KEY_FILE", "/run/secrets/unifi_api_key")),
            unifi_verify_tls=_bool("UNIFI_VERIFY_TLS", False),
            unifi_site_id=_str("UNIFI_SITE_ID", None),
            unifi_gateway_id=_str("UNIFI_GATEWAY_ID", None),
            unifi_poll_s=_float("UNIFI_POLL_S", 3.0),
            unifi_post_wait_s=_float("UNIFI_POST_WAIT_S", 45.0),
            xlsx_chartex=_bool("XLSX_CHARTEX", True),
            log_level=_str("LOG_LEVEL", "INFO"),
        )

    def unifi_api_key(self) -> str | None:
        """The API key from the secret file, or None when UniFi is not configured."""
        try:
            key = self.unifi_api_key_file.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return key or None
