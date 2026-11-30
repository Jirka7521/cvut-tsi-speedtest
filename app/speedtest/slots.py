"""Measurement slots: which HH:MM times a day the scheduled test runs at."""

from __future__ import annotations

from datetime import datetime, timedelta


def parse_hours(expr: str) -> list[int]:
    """Parse a cron-style hour field ("0-22/2", "*/2", "1,5,9", "8-20") into sorted hours."""
    hours: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
            if step < 1:
                raise ValueError(f"invalid step in hour field: {expr!r}")
        if part in ("*", ""):
            lo, hi = 0, 23
        elif "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
        else:
            lo = int(part)
            hi = 23 if "/" in expr and step > 1 else lo
        if not (0 <= lo <= 23 and 0 <= hi <= 23 and lo <= hi):
            raise ValueError(f"invalid hour field: {expr!r}")
        hours.update(range(lo, hi + 1, step))
    if not hours:
        raise ValueError(f"empty hour field: {expr!r}")
    return sorted(hours)


def slot_times(hours_expr: str, minute: int) -> list[str]:
    """All slot labels of a day, e.g. ["00:55", "02:55", ..., "22:55"]."""
    if not 0 <= minute <= 59:
        raise ValueError("minute must be 0-59")
    return [f"{h:02d}:{minute:02d}" for h in parse_hours(hours_expr)]


def job_hours_minute(hours_expr: str, minute: int, lead_s: int) -> tuple[str, int, int]:
    """Cron (hour expr, minute, second) for a job that fires `lead_s` seconds before each slot.

    The baseline phase needs the job to start before HH:MM. When the lead crosses into the
    previous hour (minute < lead), the hour list is shifted back by one.
    """
    total = minute * 60 - lead_s
    hours = parse_hours(hours_expr)
    if total >= 0:
        return ",".join(str(h) for h in hours), total // 60, total % 60
    total += 3600
    shifted = sorted(((h - 1) % 24) for h in hours)
    return ",".join(str(h) for h in shifted), total // 60, total % 60


def slot_for(now: datetime, hours_expr: str, minute: int, max_ahead_s: int) -> datetime | None:
    """The slot start (aware datetime) at or after `now` within `max_ahead_s`, else None."""
    hours = set(parse_hours(hours_expr))
    candidate = now.replace(minute=minute, second=0, microsecond=0)
    for _ in range(3):
        if candidate >= now - timedelta(seconds=1) and candidate.hour in hours:
            if (candidate - now).total_seconds() <= max_ahead_s:
                return candidate
            return None
        candidate += timedelta(hours=1)
    return None


def next_slot(now: datetime, hours_expr: str, minute: int) -> datetime:
    """Next slot start strictly after `now` (aware datetime in now's tz)."""
    hours = set(parse_hours(hours_expr))
    candidate = now.replace(minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(hours=1)
    for _ in range(48):
        if candidate.hour in hours:
            return candidate
        candidate += timedelta(hours=1)
    raise RuntimeError("no slot found in 48 h")
