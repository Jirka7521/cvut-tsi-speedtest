"""HTTP API (see docs/CONTRACT.md)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, Response

from . import stats
from .excel import build_workbook
from .runner import Runner
from .store import Store

router = APIRouter()

_ARTIFACT_RE = re.compile(r"^[A-Za-z0-9_.-]+\.png$")


def _runner(request: Request) -> Runner:
    return request.app.state.runner


def _store(request: Request) -> Store:
    return request.app.state.store


@router.get("/healthz")
def healthz() -> dict[str, bool]:
    return {"ok": True}


@router.get("/api/status")
def status(request: Request) -> dict[str, Any]:
    return _runner(request).status()


@router.get("/api/measurements")
def measurements(request: Request) -> dict[str, Any]:
    """All records; each carries "excluded" (stats.exclusion with the current settings)."""
    store = _store(request)
    settings = store.get_settings()
    records = store.list_records()
    for rec in records:
        rec["excluded"] = stats.exclusion(rec, settings)
    return {"records": records}


@router.get("/api/summary")
def summary(request: Request) -> dict[str, Any]:
    runner, store = _runner(request), _store(request)
    return stats.overview(store.list_records(), runner.slot_times, store.get_settings())


@router.post("/api/run", status_code=202)
async def run_now(request: Request) -> dict[str, Any]:
    runner = _runner(request)
    try:
        runner.start_manual()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"accepted": True}


@router.get("/api/settings")
def get_settings(request: Request) -> dict[str, Any]:
    return _store(request).get_settings()


@router.put("/api/settings")
def put_settings(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return _store(request).put_settings(body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/export.xlsx")
def export_xlsx(request: Request) -> Response:
    store, runner = _store(request), _runner(request)
    data = build_workbook(
        store.list_records(),
        store.get_settings(),
        runner.slot_times,
        chartex=request.app.state.cfg.xlsx_chartex,
        generated_at=runner.now().replace(tzinfo=None),
    )
    name = f"Mereni_bezne_rychlosti_{datetime.now(runner.zone):%Y-%m-%d}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.get("/export.json")
def export_json(request: Request) -> Response:
    runner = _runner(request)
    payload = _store(request).export_payload()
    name = f"measurements_{datetime.now(runner.zone):%Y-%m-%d}.json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.get("/artifacts/{name}")
def artifact(request: Request, name: str) -> FileResponse:
    if not _ARTIFACT_RE.match(name):
        raise HTTPException(status_code=404)
    path = _store(request).artifacts_dir / name
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/png")

