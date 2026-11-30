"""FastAPI app: website + API + the in-process scheduler (run with exactly one uvicorn worker)."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import router
from .config import Config
from .recheck import recheck_store
from .runner import Runner
from .scheduler import JOB_ID, make_scheduler
from .store import Store

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(cfg: Config | None = None, *, start_scheduler: bool = True) -> FastAPI:
    cfg = cfg or Config.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("speedtest")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Read-only root fs: HOME and the cache dir live on the /tmp tmpfs, which starts empty.
        for var in ("HOME", "XDG_CACHE_HOME"):
            if os.environ.get(var):
                Path(os.environ[var]).mkdir(parents=True, exist_ok=True)
        store = Store(cfg.data_dir)
        # records checked by an older version of the UniFi reliability rules (or never): re-check
        try:
            counts = await asyncio.to_thread(recheck_store, store, default_interval=cfg.unifi_poll_s)
            if counts["raw"] or counts["summary"]:
                log.info("re-checked UniFi reliability of %d records", counts["raw"] + counts["summary"])
        except Exception:  # noqa: BLE001 - never block the logger on this
            log.exception("UniFi reliability re-check failed; records left unchanged")
        runner = Runner(cfg, store)
        app.state.cfg, app.state.store, app.state.runner = cfg, store, runner
        scheduler = None
        if start_scheduler:
            scheduler = make_scheduler(cfg, runner)
            scheduler.start()
            job = scheduler.get_job(JOB_ID)
            log.info(
                "speedtest %s started; slots %s; next job %s; UniFi %s",
                __version__, ", ".join(runner.slot_times), job.next_run_time if job else None,
                "configured" if runner.unifi_configured() else "NOT configured",
            )
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
            await runner.shutdown()

    app = FastAPI(title="CVUT TSI speed test", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    return app


app = create_app()  # uvicorn speedtest.main:app
