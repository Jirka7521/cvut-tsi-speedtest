"""Automatic reliability check ("ok" / "nok") of the UniFi traffic windows.

Fixed rules, no human or AI judgement: the same code runs after every measurement and when
old records are re-checked from their raw captures (speedtest.recheck). A window is "nok"
as soon as one rule fails; the failed rules are kept as reason codes.

Rules
* Both windows
  * ``no_wan_rate``: the router reported no WAN rate at all.
  * ``low_coverage``: the router's sample intervals cover less than MIN_COVERAGE of the window.
  * ``few_samples``: fewer than MIN_SAMPLES router intervals overlap the window.
* Baseline (the 60 s before the test)
  * Only router intervals in which this container was silent (< SILENT_BPS each way) are
    used, so the WAN rate there is the other devices' traffic and nothing else. An interval
    that already contains the start of the test is left out (``excluded``) and lowers the
    coverage instead of distorting the value.
* During the test: only the rules for both windows (there is no check whether the router's
  WAN rate is lower than the test's own traffic).
"""

from __future__ import annotations

from typing import Any

QUALITY_VERSION = 2  # 2: dropped the during-test rule wan_below_own

SILENT_BPS = 100_000  # own traffic below 0.1 Mb/s counts as "container silent"
# The UDR7 reports every ~2-25 s (often ~22 s), so a 60 s baseline holds only 2-4 router
# intervals, and the last one usually already contains the start of the test (excluded).
MIN_COVERAGE = {"baseline": 0.5, "during": 0.9}
MIN_SAMPLES = {"baseline": 2, "during": 2}

OK, NOK = "ok", "nok"
REASON_CODES = ("no_wan_rate", "low_coverage", "few_samples")


def is_silent(iv: dict[str, Any]) -> bool:
    """True when this container moved (almost) nothing in a router interval."""
    return all((iv.get(f"self_{d}") or 0.0) <= SILENT_BPS for d in ("dw", "up"))


def assess(kind: str, *, coverage: float, samples: int, wan_known: bool) -> tuple[str, list[str]]:
    """(verdict, reasons) for one window. `kind` is "baseline" or "during"."""
    reasons: list[str] = []
    if not wan_known:
        reasons.append("no_wan_rate")
    if coverage < MIN_COVERAGE[kind]:
        reasons.append("low_coverage")
    if samples < MIN_SAMPLES[kind]:
        reasons.append("few_samples")
    return (NOK if reasons else OK), reasons


def fallback_assess(window: dict[str, Any], kind: str) -> tuple[str, list[str]]:
    """Verdict from a stored window summary alone (old record whose raw capture is missing)."""
    wan_known = window.get("wan_dw_mbps") is not None or window.get("wan_up_mbps") is not None
    coverage = float(window.get("coverage") or 0.0)
    samples = int(window.get("samples") or 0)
    return assess(kind, coverage=coverage, samples=samples, wan_known=wan_known)


def window_verdict(window: dict[str, Any] | None, kind: str) -> tuple[str | None, list[str]]:
    """The verdict stored in a window, or one derived from its summary; (None, []) without data."""
    if not isinstance(window, dict) or not window:
        return None, []
    verdict = window.get("verdict")
    if verdict in (OK, NOK):
        reasons = window.get("reasons")
        return verdict, [r for r in reasons if isinstance(r, str)] if isinstance(reasons, list) else []
    return fallback_assess(window, kind)


def reasons_cs(window: dict[str, Any] | None, kind: str) -> str | None:
    """Czech description of why a window is "nok" (for the Excel Log)."""
    verdict, reasons = window_verdict(window, kind)
    if verdict != NOK:
        return None
    w = window or {}
    texts = []
    for code in reasons:
        if code == "no_wan_rate":
            texts.append("router nehlásil rychlost WAN")
        elif code == "low_coverage":
            cov = float(w.get("coverage") or 0.0)
            texts.append(f"data z routeru pokrývají {cov * 100:.0f} % okna (min. {MIN_COVERAGE[kind] * 100:.0f} %)")
        elif code == "few_samples":
            texts.append(f"počet vzorků z routeru {int(w.get('samples') or 0)} (min. {MIN_SAMPLES[kind]})")
        else:
            texts.append(code)
    label = "před testem" if kind == "baseline" else "během testu"
    return f"{label}: " + "; ".join(texts) if texts else None
