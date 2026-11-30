"""Run one nettest.cz (ČTÚ NetTest, Open-RMBT) measurement in headless Chromium.

The page https://nettest.ctu.gov.cz/cs/Test starts the websocket test by itself ~0.9 s after load
once the terms cookie (RMBTTermsV7) is present. We capture the JSON the page exchanges with the
control server instead of scraping the UI:
  testRequest  (response)  server name, public IP, provider, test uuid  -> measurement starts
  result       (request)   the measured values the browser submits      -> measurement ended
  testresult   (response)  open_test_uuid (public result link), loaded by the Result page
On success the page navigates to /cs/Result#<testUUID>; on error it fills #popuperror.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .config import Config
from .nettest_parse import is_complete, parse_capture

log = logging.getLogger(__name__)

NETTEST_HOST = "nettest.ctu.gov.cz"
CHROMIUM_ARGS = [
    "--disable-gpu",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-extensions",
    "--disable-sync",
    "--mute-audio",
    "--no-first-run",
    "--disable-features=Translate,MediaRouter,OptimizationHints",
]
USER_CONF = {
    "runQos": False,
    "qosSsl": True,
    "runNdt": False,
    "preferredTest": "websocket",
    "preferredServer": "default",
    "overrideControlServer": False,
    "ipVersion": "default",
    "fixedDownloadThreads": None,
    "fixedUploadThreads": None,
}


class NettestError(RuntimeError):
    pass


@dataclass
class NettestOutcome:
    ok: bool
    error: str | None
    result: dict[str, Any] | None
    browser_version: str | None = None
    user_agent: str | None = None
    measure_start: float | None = None  # epoch: testRequest answered (traffic starts)
    measure_end: float | None = None  # epoch: result submitted (traffic ended)
    screenshot: str | None = None  # path relative to the data dir
    capture: dict[str, Any] = field(default_factory=dict)


def _json_or_none(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _cookies(run_qos: bool) -> list[dict[str, Any]]:
    expires = int(time.time()) + 80 * 24 * 3600
    conf = dict(USER_CONF, runQos=run_qos)
    base = {"domain": NETTEST_HOST, "path": "/", "expires": expires, "secure": True, "sameSite": "Lax"}
    return [
        dict(base, name="RMBTTermsV7", value="true"),
        # setCookie() on the site uses escape(); getCookie() unescapes -> percent-encoding works.
        dict(base, name="RMBTOptions", value=quote(json.dumps(conf, separators=(",", ":")), safe="")),
        dict(base, name="RMBTndt", value="0"),
    ]


async def _read_dom(page) -> dict[str, str]:
    script = """() => {
        const t = (sel) => { const e = document.querySelector(sel); return e ? e.textContent.trim() : null; };
        return {download: t('#infodown'), upload: t('#infoup'), ping: t('#infoping'),
                server: t('#infoserver'), ip: t('#infoip'), provider: t('#infoprovider'),
                error: t('#popuperror')};
    }"""
    try:
        return await page.evaluate(script)
    except Exception:  # page navigated away / closed
        return {}


async def run_nettest(
    cfg: Config,
    *,
    browser_dir: Path,
    artifacts_dir: Path,
    artifact_name: str,
    on_measure_start: Callable[[float], None] | None = None,
    on_measure_end: Callable[[float], None] | None = None,
) -> NettestOutcome:
    """Run one measurement; never raises for test failures (returns ok=False with an error)."""
    from playwright.async_api import async_playwright  # imported lazily: heavy, not needed in tests

    capture: dict[str, Any] = {"events": []}
    outcome = NettestOutcome(ok=False, error=None, result=None, capture=capture)
    state_file = browser_dir / "storage_state.json"
    t0 = time.time()

    def event(name: str, **extra: Any) -> None:
        capture["events"].append({"t": round(time.time() - t0, 3), "event": name, **extra})

    def on_request(request) -> None:
        url = request.url
        if request.method == "POST" and url.endswith("/RMBTControlServer/result"):
            body = _json_or_none(request.post_data)
            capture["result_request"] = body
            outcome.measure_end = time.time()
            event("result_request")
            if on_measure_end:
                on_measure_end(outcome.measure_end)

    async def handle_response(response) -> None:
        url = response.url.split("?", 1)[0]
        try:
            if url.endswith("/RMBTControlServer/testRequest"):
                capture["test_request"] = await response.json()
                outcome.measure_start = time.time()
                event("test_request", status=response.status)
                if on_measure_start:
                    on_measure_start(outcome.measure_start)
            elif url.endswith("/RMBTControlServer/testresult"):
                capture["testresult"] = await response.json()
                event("testresult", status=response.status)
            elif "/RMBTStatisticServer/opentests/" in url and response.status == 200:
                capture["opentest"] = await response.json()
                event("opentest")
            elif url.endswith("/RMBTControlServer/settings"):
                event("settings", status=response.status)
        except Exception as exc:  # body unavailable (redirect, navigation) — keep going
            event("response_parse_error", url=url, error=str(exc)[:200])

    pending: set[asyncio.Task] = set()

    def on_response(response) -> None:
        task = asyncio.create_task(handle_response(response))
        pending.add(task)
        task.add_done_callback(pending.discard)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        outcome.browser_version = f"Chromium {browser.version} (headless, Playwright)"
        try:
            context = await browser.new_context(
                storage_state=str(state_file) if state_file.exists() else None,
                locale="cs-CZ",
                timezone_id=cfg.tz,
                viewport={"width": 1280, "height": 900},
            )
            await context.add_cookies(_cookies(cfg.nettest_run_qos))
            page = await context.new_page()
            page.on("request", on_request)
            page.on("response", on_response)
            outcome.user_agent = await page.evaluate("navigator.userAgent")

            event("goto")
            await page.goto(cfg.nettest_url, wait_until="domcontentloaded", timeout=60_000)

            deadline = time.monotonic() + cfg.test_timeout_s
            agreed = False
            while True:
                if "/Result" in page.url:
                    capture["result_hash_uuid"] = page.url.split("#", 1)[1] if "#" in page.url else None
                    event("result_page", url=page.url)
                    break
                dom = await _read_dom(page)
                err_text = (dom.get("error") or "").strip()
                if err_text and await page.locator("#popuperror").is_visible():
                    raise NettestError(f"nettest error popup: {err_text[:300]}")
                if not agreed:
                    # Terms dialog fallback (should not appear because of the cookie).
                    agree = page.locator(".ui-dialog button", has_text="Agree")
                    if await agree.count() and await agree.first.is_visible():
                        event("terms_dialog")
                        await agree.first.click()
                        agreed = True
                if time.monotonic() > deadline:
                    capture["dom"] = dom
                    raise NettestError(f"timeout after {cfg.test_timeout_s} s waiting for the result")
                await asyncio.sleep(1.0)

            # Result page: wait for testresult (open_test_uuid) and, if loaded, opentests.
            wait_until = time.monotonic() + cfg.nettest_result_wait_s
            while time.monotonic() < wait_until:
                if "testresult" in capture and ("opentest" in capture or time.monotonic() > wait_until - cfg.nettest_result_wait_s / 2):
                    break
                await asyncio.sleep(0.5)
            if "result_request" not in capture:
                capture["dom"] = await _read_dom(page)

            result = parse_capture(capture)
            if not is_complete(result):
                raise NettestError("result page reached but the measured values are incomplete")
            outcome.ok = True
            outcome.result = result
            try:
                await context.storage_state(path=str(state_file))
            except Exception as exc:
                log.warning("could not save browser state: %s", exc)
        except Exception as exc:
            outcome.ok = False
            outcome.error = str(exc).splitlines()[0][:500] if str(exc) else exc.__class__.__name__
            log.warning("nettest attempt failed: %s", outcome.error)
            try:
                pages = browser.contexts[0].pages if browser.contexts else []
                if pages:
                    shot = artifacts_dir / f"{artifact_name}.png"
                    await pages[0].screenshot(path=str(shot), full_page=True, timeout=10_000)
                    (artifacts_dir / f"{artifact_name}.html").write_text(
                        await pages[0].content(), encoding="utf-8"
                    )
                    outcome.screenshot = f"artifacts/{shot.name}"
            except Exception as shot_exc:
                log.warning("could not save failure screenshot: %s", shot_exc)
        finally:
            for task in list(pending):
                task.cancel()
            await browser.close()
    event("done", ok=outcome.ok)
    return outcome
