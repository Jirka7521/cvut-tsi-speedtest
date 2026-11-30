"""JSON persistence: measurements.json (all test records) and settings.json (Excel header fields).

Writes are atomic: a temp file in the same directory, fsync, then os.replace. The temp file must
live next to the target (not in /tmp, which is a separate tmpfs) or os.replace fails with EXDEV.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

DEFAULT_SETTINGS: dict[str, Any] = {
    "name": "",
    "provider": "",
    "technology": "",
    "advertised_up_mbps": None,
    "advertised_down_mbps": None,
    "bdr_up_mbps": None,
    "bdr_down_mbps": None,
    "netmeter_url": "https://nettest.cz/cs/",
    # tests whose other-traffic (UniFi) exceeds this limit [Mb/s, either direction] are left out
    # of the charts and of sheet 1; None = off. The before-test window always counts, the
    # during-test window only with other_limit_during.
    "other_limit_mbps": None,
    "other_limit_during": False,
}

_NUMERIC_SETTINGS = {"advertised_up_mbps", "advertised_down_mbps", "bdr_up_mbps", "bdr_down_mbps", "other_limit_mbps"}
_BOOL_SETTINGS = {"other_limit_during"}
_TEXT_LIMIT = 200


class StoreCorruptError(RuntimeError):
    pass


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _load_json(path: Path) -> Any:
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as exc:
        backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        os.replace(path, backup)
        raise StoreCorruptError(
            f"{path} is not valid JSON ({exc}); moved to {backup.name}. Fix or remove it, then restart."
        ) from exc


def clean_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate user-supplied settings: known keys only, numbers >= 0 or None, booleans, short strings."""
    out = deepcopy(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if key not in raw:
            continue
        value = raw[key]
        if key in _BOOL_SETTINGS:
            if isinstance(value, bool):
                out[key] = value
            elif str(value).strip().lower() in ("1", "true", "on", "yes", "ano"):
                out[key] = True
            elif value is None or str(value).strip().lower() in ("", "0", "false", "off", "no", "ne"):
                out[key] = False
            else:
                raise ValueError(f"{key} must be true or false")
            continue
        if key in _NUMERIC_SETTINGS:
            if value in (None, ""):
                out[key] = None
                continue
            try:
                num = float(str(value).replace(",", "."))
            except ValueError as exc:
                raise ValueError(f"{key} must be a number") from exc
            if num < 0 or num > 100_000:
                raise ValueError(f"{key} is out of range")
            out[key] = num
        else:
            text = "" if value is None else str(value).strip()
            if len(text) > _TEXT_LIMIT:
                raise ValueError(f"{key} is too long (max {_TEXT_LIMIT} characters)")
            out[key] = text
    return out


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.measurements_path = self.data_dir / "measurements.json"
        self.settings_path = self.data_dir / "settings.json"
        self.raw_dir = self.data_dir / "raw"
        self.artifacts_dir = self.data_dir / "artifacts"
        self.browser_dir = self.data_dir / "browser"
        self._lock = threading.RLock()
        for d in (self.data_dir, self.raw_dir, self.artifacts_dir, self.browser_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._records: list[dict[str, Any]] = self._load_records()

    # -- measurements -------------------------------------------------------------------------
    def _load_records(self) -> list[dict[str, Any]]:
        data = _load_json(self.measurements_path)
        if data is None:
            return []
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            raise StoreCorruptError(f"{self.measurements_path} has an unexpected structure")
        return data["records"]

    def _flush(self) -> None:
        _atomic_write_json(
            self.measurements_path, {"schema_version": SCHEMA_VERSION, "records": self._records}
        )

    def list_records(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(deepcopy(self._records), key=lambda r: r.get("started_at") or "")

    def get_record(self, rec_id: str) -> dict[str, Any] | None:
        with self._lock:
            for rec in self._records:
                if rec.get("id") == rec_id:
                    return deepcopy(rec)
        return None

    def upsert_record(self, record: dict[str, Any]) -> None:
        """Insert a record, or replace the one with the same id."""
        with self._lock:
            for i, rec in enumerate(self._records):
                if rec.get("id") == record["id"]:
                    self._records[i] = deepcopy(record)
                    break
            else:
                self._records.append(deepcopy(record))
            self._flush()

    def upsert_many(self, records: list[dict[str, Any]]) -> None:
        """Insert or replace several records with a single write."""
        with self._lock:
            index = {rec.get("id"): i for i, rec in enumerate(self._records)}
            for record in records:
                i = index.get(record["id"])
                if i is None:
                    index[record["id"]] = len(self._records)
                    self._records.append(deepcopy(record))
                else:
                    self._records[i] = deepcopy(record)
            self._flush()

    def backup_measurements(self, tag: str) -> Path | None:
        """Copy measurements.json to measurements.json.<tag> (before a bulk change)."""
        with self._lock:
            if not self.measurements_path.exists():
                return None
            dest = self.measurements_path.with_name(f"{self.measurements_path.name}.{tag}")
            _atomic_write_json(dest, _load_json(self.measurements_path))
            return dest

    def export_payload(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "records": self.list_records()}

    def save_raw(self, rec_id: str, payload: dict[str, Any]) -> Path:
        path = self.raw_dir / f"{rec_id}.json"
        _atomic_write_json(path, payload)
        return path

    # -- settings -----------------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            data = _load_json(self.settings_path) or {}
            merged = deepcopy(DEFAULT_SETTINGS)
            merged.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
            return merged

    def put_settings(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.get_settings()
            current.update(raw)
            cleaned = clean_settings(current)
            _atomic_write_json(self.settings_path, cleaned)
            return cleaned
