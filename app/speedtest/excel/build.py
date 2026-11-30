"""The .xlsx export: the lab form (`Parametry_pripojky`) filled with all measurements + a `Log` sheet.

Sheet 1 keeps the header of docs/template/Mereni_bezne_rychlosti.xlsx (same labels, merges and
styles), adds a live-formula evaluation and three stacked "metric blocks" (Dw, Up, RTT: one row per
slot, one column per day) each with an Excel 2016 box & whisker chart below it. Sheet 2 is the
full record log as an Excel table. Positions are computed in `layout.py`.
"""

from __future__ import annotations

import io
import math
import re
from datetime import date, datetime, time
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.worksheet.worksheet import Worksheet

from ..quality import NOK, OK, reasons_cs, window_verdict
from ..stats import EXCLUDED, FAILED, exclusion, is_scheduled, other_limit, pivot
from ..store import DEFAULT_SETTINGS
from . import layout as L
from .chartex import BoxChart, BoxSeries, inject_chartex

TZ = ZoneInfo("Europe/Prague")

# colours of the template (Office 2013 theme accents, "lighter 40 %"), as explicit RGB so they do not
# depend on the workbook theme openpyxl writes
FILL_COLORS = {"download": "F8CBAD", "upload": "B4C6E7", "ping": "FFE699"}
DATE_COLOR = "C6E0B4"
FAILED_COLOR = "D9D9D9"
EXCLUDED_COLOR = "E4DFEC"  # test left out: UniFi nok, or other traffic above the limit
AVG_COLOR = "F2F2F2"
NOTE_COLOR = "595959"
SCALE_LOW, SCALE_MID, SCALE_HIGH = "F8696B", "FFEB84", "63BE7B"

WEEKDAYS_CS = ("po", "út", "st", "čt", "pá", "so", "ne")
DATE_FMT = "d.m.yyyy"
VALUE_FMT = "0.0"

HINTS = {
    "name": "Vyplňte Vaše jméno.",
    "provider": "Vyplňte jméno poskytovatele.",
    "technology": "Pokud znáte, doplňte technologii (100Base-T, VDSL2, GPON,LTE, ...)",
    "advertised": "Vyplňte poskytovatelem inzerovanou maximální rychlost.",
    "bdr": "Pokud jste schopni dohledat, vyplňte běžně dostupnou rychlost.",
}
STATUS_CS = {"ok": "ok", "failed": "chyba", "aborted": "přerušeno", "running": "probíhá"}
TRIGGER_CS = {"scheduled": "plánovaný", "manual": "ruční"}

_FONT = "Calibri"


def _font(**kw: Any) -> Font:
    return Font(name=_FONT, size=kw.pop("size", 11), **kw)


def _fill(rgb: str) -> PatternFill:
    return PatternFill(fill_type="solid", start_color=rgb, end_color=rgb)


_SIDES = {s: Side(style=s) for s in ("thin", "medium")}


# --------------------------------------------------------------------------------------------
# value helpers


def _text(value: Any, limit: int = 2000) -> str | None:
    """Cell-safe text: no control characters openpyxl rejects, bounded length."""
    if value is None:
        return None
    s = ILLEGAL_CHARACTERS_RE.sub("", str(value)).strip()
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return s or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _parse_dt(value: Any) -> datetime | None:
    """ISO 8601 (with the local offset) -> naive local datetime (openpyxl rejects tz-aware ones)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.replace(tzinfo=None)


def _sort_key(rec: dict[str, Any]) -> tuple:
    raw = rec.get("started_at")
    try:
        dt = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        dt = None
    if dt is not None and dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return (dt is None, dt.timestamp() if dt else 0.0, str(raw or ""))


def _fmt_date(d: date) -> str:
    return f"{d.day}.{d.month}.{d.year}"


def _days_word(n: int) -> str:
    if n == 1:
        return "den"
    if 2 <= n <= 4:
        return "dny"
    return "dní"


def _attempt_errors(rec: dict[str, Any]) -> list[tuple[int, str]]:
    out = []
    for i, att in enumerate(rec.get("attempts") or [], start=1):
        err = _text((att or {}).get("error"), 500) if isinstance(att, dict) else None
        if err:
            out.append((i, err))
    return out


def _mbps(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


WINDOW_CS = {"baseline": "před testem", "during": "během testu"}


def _exclusion_text(rec: dict[str, Any], excl: dict[str, Any] | None) -> str | None:
    """Why a test is left out (stats.exclusion), in Czech:
    'UniFi nok před testem: …; ostatní provoz před testem Dw 28,4 Mb/s (limit 10,0 Mb/s)'."""
    if not excl:
        return None
    parts = []
    for kind in excl.get("nok") or []:
        why = reasons_cs(_window(rec, kind), kind)
        parts.append(f"UniFi nok {why}" if why else f"UniFi nok {WINDOW_CS.get(kind, kind)}")
    hits = excl.get("hits") or []
    if hits:
        values = ", ".join(
            f"{WINDOW_CS.get(h['window'], h['window'])} {'Dw' if h['direction'] == 'dw' else 'Up'} "
            f"{_mbps(h['other_mbps'])} Mb/s"
            for h in hits
        )
        parts.append(f"ostatní provoz {values} (limit {_mbps(excl['limit_mbps'])} Mb/s)")
    return "; ".join(parts) or None


def _exclusion_comment(rec: dict[str, Any], excl: dict[str, Any] | None) -> str:
    text = "Vyřazeno z vyhodnocení – " + (_exclusion_text(rec, excl) or "nespolehlivá data UniFi")
    res = rec.get("result") if isinstance(rec.get("result"), dict) else {}
    measured = []
    for key, label, unit in (("download_mbps", "Dw", "Mb/s"), ("upload_mbps", "Up", "Mb/s"),
                             ("ping_median_ms", "RTT", "ms")):
        v = _num(res.get(key))
        if v is not None:
            measured.append(f"{label} {_mbps(v)} {unit}")
    if measured:
        text += "\nNaměřeno: " + ", ".join(measured)
    started = _parse_dt(rec.get("started_at"))
    extra = [f"start {started:%H:%M:%S}"] if started else []
    if rec.get("id"):
        extra.append(f"ID {rec['id']}")
    if extra:
        text += "\n(" + ", ".join(extra) + ")"
    return text


def _failure_comment(rec: dict[str, Any]) -> str:
    errors = _attempt_errors(rec)
    if errors:
        msg = errors[-1][1]
    elif rec.get("status") == "aborted":
        msg = "test byl přerušen"
    else:
        msg = "neznámá chyba"
    text = f"Test selhal: {msg}"
    attempts = len(rec.get("attempts") or [])
    started = _parse_dt(rec.get("started_at"))
    extra = []
    if attempts > 1:
        extra.append(f"pokusů: {attempts}")
    if started:
        extra.append(f"start {started:%H:%M:%S}")
    if rec.get("id"):
        extra.append(f"ID {rec['id']}")
    if extra:
        text += "\n(" + ", ".join(extra) + ")"
    return text


# --------------------------------------------------------------------------------------------
# styling helpers


def _box(
    ws: Worksheet,
    r0: int,
    c0: int,
    r1: int,
    c1: int,
    hsplits: Iterable[int] = (),
    vsplits: Iterable[int] = (),
) -> None:
    """Thin grid with a medium outline; medium lines below rows in `hsplits` and right of
    columns in `vsplits`."""
    hs, vs = set(hsplits), set(vsplits)
    cache: dict[tuple, Border] = {}
    for r in range(r0, r1 + 1):
        for c in range(c0, c1 + 1):
            key = (
                "medium" if c == c0 or (c - 1) in vs else "thin",
                "medium" if c == c1 or c in vs else "thin",
                "medium" if r == r0 or (r - 1) in hs else "thin",
                "medium" if r == r1 or r in hs else "thin",
            )
            if key not in cache:
                cache[key] = Border(
                    left=_SIDES[key[0]], right=_SIDES[key[1]], top=_SIDES[key[2]], bottom=_SIDES[key[3]]
                )
            ws.cell(r, c).border = cache[key]


def _set(ws: Worksheet, ref: str | tuple[int, int], value: Any = None, **style: Any):
    cell = ws[ref] if isinstance(ref, str) else ws.cell(*ref)
    if value is not None:
        cell.value = value
    for k, v in style.items():
        setattr(cell, k, v)
    return cell


# --------------------------------------------------------------------------------------------
# sheet 1


def _write_header(ws: Worksheet, settings: dict[str, Any], info: str) -> None:
    ws.merge_cells("A1:L1")
    _set(ws, "A1", "Ověření parametrů internetové přípojky", font=_font(size=14, bold=True),
         alignment=Alignment(horizontal="center"))
    ws.row_dimensions[1].height = 18.75

    right = Alignment(horizontal="right", vertical="center")
    hint_font = _font(italic=True)
    hint_align = Alignment(horizontal="left", vertical="center")
    for row, label, key in (
        (2, "Přijmení a jméno:", "name"),
        (3, "Poskytovatel připojení:", "provider"),
        (4, "Technologie:", "technology"),
    ):
        ws.merge_cells(f"A{row}:B{row}")
        ws.merge_cells(f"C{row}:G{row}")
        _set(ws, f"A{row}", label, font=_font(), alignment=right)
        value = _text(settings.get(key), 200)
        _set(ws, f"C{row}", value, font=_font(bold=True), alignment=Alignment(horizontal="left", vertical="center"))
        if not value:
            _set(ws, f"H{row}", HINTS[key], font=hint_font, alignment=hint_align)

    for top, label, prefix, hint in (
        (5, "Inzerovaná rychlost\n[Mbit/s]", "advertised", HINTS["advertised"]),
        (7, "Běžně dostupná rychlost \n[Mbit/s]", "bdr", HINTS["bdr"]),
    ):
        ws.merge_cells(f"A{top}:A{top + 1}")
        _set(ws, f"A{top}", label, font=_font(),
             alignment=Alignment(horizontal="center", vertical="center", wrap_text=True))
        for row, direction in ((top, "up"), (top + 1, "down")):
            _set(ws, f"B{row}", "Upstream:" if direction == "up" else "Downstream:", font=_font(), alignment=right)
            value = _num(settings.get(f"{prefix}_{direction}_mbps"))
            _set(ws, f"C{row}", value, font=_font(bold=True), alignment=Alignment(horizontal="center"))
            _set(ws, f"D{row}", "Mbit/s", font=_font())
            if value is None:
                _set(ws, f"H{row}", hint, font=hint_font)

    _set(ws, "A9", "Adresa netmeteru:", font=_font(bold=True))
    ws.merge_cells("B9:G9")
    url = _text(settings.get("netmeter_url"), 500) or DEFAULT_SETTINGS["netmeter_url"]
    cell = _set(ws, "B9", url, font=_font(color="0563C1", underline="single"))
    if re.match(r"https?://", url):
        cell.hyperlink = url

    # long texts starting in the frozen columns A:C are merged across the split, because Excel
    # does not let text overflow from a frozen pane into the scrolling one
    ws.merge_cells(start_row=L.ROW_INFO, start_column=1, end_row=L.ROW_INFO, end_column=L.NOTE_LAST_COL)
    _set(ws, f"A{L.ROW_INFO}", info, font=_font(size=10, italic=True, color=NOTE_COLOR),
         alignment=Alignment(horizontal="left", vertical="center"))


def _write_evaluation(ws: Worksheet, lay: L.SheetLayout) -> None:
    title_font = _font(size=12, bold=True)
    bold = _font(bold=True)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    label_align = Alignment(horizontal="left", vertical="center", indent=1)

    # statistics table A12:F20
    last_stat_row = L.ROW_EVAL_FIRST + len(L.EVAL_STATS) - 1
    ws.merge_cells(start_row=L.ROW_EVAL_TITLE, start_column=1, end_row=L.ROW_EVAL_TITLE, end_column=6)
    _set(ws, (L.ROW_EVAL_TITLE, 1), "Vyhodnocení (plánovaná měření)", font=title_font, alignment=center)
    ws.merge_cells(start_row=L.ROW_EVAL_HEADER, start_column=1, end_row=L.ROW_EVAL_HEADER, end_column=3)
    _set(ws, (L.ROW_EVAL_HEADER, 1), "Ukazatel", font=bold, alignment=label_align)
    for metric, c in L.EVAL_COLS.items():
        _set(ws, (L.ROW_EVAL_HEADER, c), L.SHORT_LABELS[metric], font=bold, alignment=center,
             fill=_fill(FILL_COLORS[metric]))
    for key, label in L.EVAL_STATS:
        r = L.eval_row(key)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
        _set(ws, (r, 1), label, font=bold, alignment=label_align)
        for metric, c in L.EVAL_COLS.items():
            rng = lay.value_range(metric, absolute=True)
            formula = {
                "count": f"=COUNT({rng})",
                "mean": f'=IFERROR(AVERAGE({rng}),"–")',
                "median": f'=IFERROR(MEDIAN({rng}),"–")',
                "min": f'=IFERROR(IF(COUNT({rng})=0,"–",MIN({rng})),"–")',
                "max": f'=IFERROR(IF(COUNT({rng})=0,"–",MAX({rng})),"–")',
                "p5": f'=IFERROR(PERCENTILE({rng},0.05),"–")',
                "p95": f'=IFERROR(PERCENTILE({rng},0.95),"–")',
            }[key]
            _set(ws, (r, c), formula, alignment=center, number_format="0" if key == "count" else VALUE_FMT,
                 font=_font(bold=key in ("mean", "p5")))
    _box(ws, L.ROW_EVAL_TITLE, 1, last_stat_row, 6, hsplits=(L.ROW_EVAL_TITLE, L.ROW_EVAL_HEADER), vsplits=(3,))

    # NGA verdicts H12:K16 (J = from means, K = from 5th percentiles)
    last_nga_row = L.ROW_EVAL_FIRST + len(L.NGA_ROWS) - 1
    ws.merge_cells(start_row=L.ROW_EVAL_TITLE, start_column=L.NGA_LABEL_COL, end_row=L.ROW_EVAL_TITLE,
                   end_column=L.NGA_P5_COL)
    _set(ws, (L.ROW_EVAL_TITLE, L.NGA_LABEL_COL), "Hodnocení NGA", font=title_font, alignment=center)
    ws.merge_cells(start_row=L.ROW_EVAL_HEADER, start_column=L.NGA_LABEL_COL, end_row=L.ROW_EVAL_HEADER,
                   end_column=L.NGA_LABEL_COL + 1)
    _set(ws, (L.ROW_EVAL_HEADER, L.NGA_LABEL_COL), "Kritérium", font=bold, alignment=label_align)
    _set(ws, (L.ROW_EVAL_HEADER, L.NGA_MEAN_COL), "z průměrů", font=bold, alignment=center)
    _set(ws, (L.ROW_EVAL_HEADER, L.NGA_P5_COL), "z 5. percentilu", font=bold, alignment=center)
    ws.row_dimensions[L.ROW_EVAL_HEADER].height = 30
    dw_c = L.col(L.EVAL_COLS["download"])
    up_c = L.col(L.EVAL_COLS["upload"])
    for key, label in L.NGA_ROWS:
        r = L.nga_row(key)
        ws.merge_cells(start_row=r, start_column=L.NGA_LABEL_COL, end_row=r, end_column=L.NGA_LABEL_COL + 1)
        _set(ws, (r, L.NGA_LABEL_COL), label, font=bold, alignment=label_align)
        for c, stat in ((L.NGA_MEAN_COL, "mean"), (L.NGA_P5_COL, "p5")):
            dw = f"${dw_c}${L.eval_row(stat)}"
            up = f"${up_c}${L.eval_row(stat)}"
            guard = f"COUNT({dw},{up})<2"
            formula = {
                "category": (
                    f'=IFERROR(IF({guard},"–",IF(AND({dw}>=100,{up}>=100/3),"NGA 100+",'
                    f'IF(AND({dw}>=30,{up}>=10),"NGA 30+","non-NGA"))),"–")'
                ),
                "ratio": f'=IFERROR(IF({guard},"–",{up}/{dw}),"–")',
                "ratio_ok": f'=IFERROR(IF({guard},"–",IF({up}>={dw}/3,"ano","ne")),"–")',
            }[key]
            _set(ws, (r, c), formula, alignment=center, font=_font(bold=key == "category"),
                 number_format="0.00" if key == "ratio" else "General")
    _box(ws, L.ROW_EVAL_TITLE, L.NGA_LABEL_COL, last_nga_row, L.NGA_P5_COL,
         hsplits=(L.ROW_EVAL_TITLE, L.ROW_EVAL_HEADER), vsplits=(L.NGA_LABEL_COL + 1,))

    note = _font(size=10, italic=True, color=NOTE_COLOR)
    notes = (
        "5. percentil ≈ běžně dostupná rychlost (hodnota dosažená v 95 % měření).",
        "Kategorie NGA: NGA 100+ = Dw ≥ 100 Mb/s a Up ≥ 100/3 Mb/s; NGA 30+ = Dw ≥ 30 Mb/s a Up ≥ 10 Mb/s; "
        "jinak non-NGA. „Up ≥ Dw/3“ porovnává naměřený upstream s třetinou naměřeného downstreamu.",
        "Vyhodnocení se počítá vzorci z bloků níže (jen plánovaná měření; ruční testy a vyřazené testy "
        "(UniFi nok, limit ostatního provozu) jsou pouze na listu Log).",
    )
    for i, text in enumerate(notes):
        r = L.ROW_NOTES + i
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=L.NOTE_LAST_COL)
        _set(ws, (r, 1), text, font=note, alignment=Alignment(horizontal="left", vertical="center"))


def _excluded_legend(settings: dict[str, Any]) -> str:
    limit = other_limit(settings)
    text = "- Fialová buňka = test vyřazený z vyhodnocení a grafů: data z routeru UniFi jsou nok"
    if limit is None:
        text += " (limit ostatního provozu není nastaven)."
    else:
        during = " nebo během testu" if settings.get("other_limit_during") is True else ""
        text += f", nebo ostatní provoz před testem{during} > {_mbps(limit)} Mb/s (limit z nastavení)."
    return text + " Důvod je v komentáři buňky a na listu Log."


def _write_legend(ws: Worksheet, settings: dict[str, Any]) -> None:
    lines = (
        (FILL_COLORS["download"], "- Změřená přenosová rychlost ve směru downstream (z Internetu)."),
        (FILL_COLORS["upload"], "- Změřená přenosová rychlost ve směru upstream (do Internetu)."),
        (FILL_COLORS["ping"], "- Změřená doba odezvy."),
        (FAILED_COLOR, "- Šedá buňka = test v daném čase selhal (buňka je prázdná; chyba je v komentáři buňky "
                       "a na listu Log). Prázdná bílá buňka = měření neproběhlo."),
        (None, "- Barevná škála hodnot: zelená = lepší, červená = horší (u RTT je lepší nižší hodnota)."),
        (None, "- Ostatní provoz (list Log) = provoz ostatních zařízení v síti podle routeru UniFi za 60 s "
               "před testem. Spolehlivost dat z routeru se kontroluje automaticky (ok / nok na listu Log)."),
        (EXCLUDED_COLOR, _excluded_legend(settings)),
    )
    for i, (color, text) in enumerate(lines):
        r = L.ROW_LEGEND + i
        if color:
            _set(ws, (r, 2), fill=_fill(color))
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=L.NOTE_LAST_COL)
        _set(ws, (r, 3), text, font=_font(), number_format="@",
             alignment=Alignment(horizontal="left", vertical="center"))


def _write_block(
    ws: Worksheet,
    lay: L.SheetLayout,
    blk: L.BlockLayout,
    days: list[date],
    slots: list[str],
    cells: dict[str, dict[str, Any]],
    failed_recs: dict[tuple[str, str], dict[str, Any]],
    excluded_recs: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]],
) -> None:
    metric = blk.metric
    fd, ld, ac = lay.first_day_col, lay.last_day_col, lay.avg_col
    center = Alignment(horizontal="center", vertical="center")
    bold = _font(bold=True)
    metric_fill = _fill(FILL_COLORS[metric])
    date_fill = _fill(DATE_COLOR)
    avg_fill = _fill(AVG_COLOR)
    failed_fill = _fill(FAILED_COLOR)
    excluded_fill = _fill(EXCLUDED_COLOR)

    # title bar (merged over the whole block width: no overflow out of the frozen pane)
    ws.merge_cells(start_row=blk.title_row, start_column=L.LABEL_COL, end_row=blk.title_row, end_column=ac)
    _set(ws, (blk.title_row, L.LABEL_COL), blk.title, font=_font(size=12, bold=True),
         alignment=Alignment(horizontal="left", vertical="center", indent=1))
    for c in range(L.LABEL_COL, ac + 1):
        cell = ws.cell(blk.title_row, c)
        cell.fill = metric_fill
        cell.border = Border(top=_SIDES["medium"], left=_SIDES["medium"] if c == L.LABEL_COL else None,
                             right=_SIDES["medium"] if c == ac else None)
    ws.row_dimensions[blk.title_row].height = 18.75

    # weekday + date header
    _set(ws, (blk.weekday_row, L.TIME_COL), "Den", font=_font(italic=True), alignment=center)
    _set(ws, (blk.header_row, L.LABEL_COL), "Měření", font=bold, alignment=center)
    _set(ws, (blk.header_row, L.TIME_COL), "Čas", font=bold, alignment=center)
    mondays = []
    for i in range(lay.n_day_cols):
        c = lay.day_col(i)
        d = days[i] if i < len(days) else None
        if d is not None:
            weekend = d.weekday() >= 5
            _set(ws, (blk.weekday_row, c), WEEKDAYS_CS[d.weekday()], alignment=center,
                 font=_font(italic=True, bold=weekend, color="C00000" if weekend else None))
            _set(ws, (blk.header_row, c), d, font=bold, alignment=center, fill=date_fill, number_format=DATE_FMT)
            if d.weekday() == 0 and i > 0:
                mondays.append(c - 1)
        else:
            _set(ws, (blk.header_row, c), "–", font=bold, alignment=center, fill=date_fill)
    _set(ws, (blk.header_row, ac), "Ø slot", font=bold, alignment=center, fill=avg_fill)
    ws.cell(blk.weekday_row, ac).fill = avg_fill

    # slot rows
    for j, slot in enumerate(slots):
        r = blk.first_row + j
        _set(ws, (r, L.LABEL_COL), f"č. {j + 1}", font=bold, alignment=center)
        _set(ws, (r, L.TIME_COL), slot, alignment=center, fill=date_fill, number_format="@")
        for i, d in enumerate(days):
            c = lay.day_col(i)
            v = cells.get(d.isoformat(), {}).get(slot)
            cell = ws.cell(r, c)
            cell.alignment = center
            cell.number_format = VALUE_FMT
            if v == FAILED:
                cell.fill = failed_fill
                rec = failed_recs.get((d.isoformat(), slot))
                text = _failure_comment(rec) if rec else "Test selhal: neznámá chyba"
                cell.comment = Comment(text, "speedtest", width=260, height=90)
            elif v == EXCLUDED:
                cell.fill = excluded_fill
                rec, excl = excluded_recs.get((d.isoformat(), slot), ({}, None))
                cell.comment = Comment(_exclusion_comment(rec, excl), "speedtest", width=300, height=100)
            elif v is not None:
                cell.value = v
        _set(ws, (r, ac), f'=IFERROR(AVERAGE({L.col(fd)}{r}:{L.col(ld)}{r}),"–")', font=_font(italic=True),
             alignment=center, fill=avg_fill, number_format=VALUE_FMT)

    # averages
    ws.merge_cells(start_row=blk.avg_row, start_column=L.LABEL_COL, end_row=blk.avg_row, end_column=L.TIME_COL)
    _set(ws, (blk.avg_row, L.LABEL_COL), "Průměr", font=bold, alignment=center)
    for i in range(lay.n_day_cols):
        c = L.col(lay.day_col(i))
        _set(ws, (blk.avg_row, lay.day_col(i)), f'=IFERROR(AVERAGE({c}{blk.first_row}:{c}{blk.last_row}),"–")',
             font=bold, alignment=center, number_format=VALUE_FMT)
    _set(ws, (blk.avg_row, ac), f'=IFERROR(AVERAGE({lay.value_range(metric)}),"–")', font=bold,
         alignment=center, fill=avg_fill, number_format=VALUE_FMT)

    _box(ws, blk.weekday_row, L.LABEL_COL, blk.avg_row, ac,
         hsplits=(blk.header_row, blk.last_row), vsplits=[L.TIME_COL, ld, *mondays])

    # colour scale (reversed for RTT: low = green)
    low, high = (SCALE_HIGH, SCALE_LOW) if metric == "ping" else (SCALE_LOW, SCALE_HIGH)
    ws.conditional_formatting.add(
        lay.value_range(metric),
        ColorScaleRule(start_type="min", start_color=low, mid_type="percentile", mid_value=50,
                       mid_color=SCALE_MID, end_type="max", end_color=high),
    )

    ws.merge_cells(start_row=blk.legend_row, start_column=L.LABEL_COL, end_row=blk.legend_row,
                   end_column=max(ac, L.NOTE_LAST_COL - 4))
    _set(ws, (blk.legend_row, L.LABEL_COL),
         "šedá buňka = test selhal; fialová = test vyřazený (UniFi nok nebo ostatní provoz; detail v komentáři a na listu Log)",
         font=_font(size=9, italic=True, color=NOTE_COLOR), alignment=Alignment(horizontal="left"))


def _write_main_sheet(
    ws: Worksheet,
    records: list[dict[str, Any]],
    settings: dict[str, Any],
    slots: list[str],
    with_charts: bool,
    generated_at: datetime,
) -> tuple[L.SheetLayout, list[date], dict[str, Any]]:
    pv = pivot(records, slots, settings)
    days = [date.fromisoformat(d) for d in pv["days"]]
    lay = L.compute_layout(len(days), len(slots), with_charts and bool(days))
    slots = slots or [""]

    # the record behind each FAILED cell (latest failed/aborted attempt of that slot)
    failed_recs: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in sorted(records, key=_sort_key):
        if is_scheduled(rec) and rec.get("status") in ("failed", "aborted"):
            failed_recs[(rec["slot_date"], rec["slot_time"])] = rec
    # the record behind each EXCLUDED cell, with the reason
    excluded_recs: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]] = {}
    for rec in sorted(records, key=_sort_key):
        excl = exclusion(rec, settings) if is_scheduled(rec) else None
        if excl:
            excluded_recs[(rec["slot_date"], rec["slot_time"])] = (rec, excl)

    sched = [r for r in records if is_scheduled(r) and r.get("slot_time") in set(slots)]
    n_ok = sum(1 for r in sched if r.get("status") == "ok")
    n_excluded = sum(1 for r in sched if exclusion(r, settings))
    n_failed = sum(1 for r in sched if r.get("status") in ("failed", "aborted"))
    n_manual = sum(1 for r in records if r.get("trigger") == "manual")
    info = f"Vygenerováno {_fmt_date(generated_at.date())} {generated_at:%H:%M}"
    if days:
        info += (
            f" · období měření {_fmt_date(days[0])} – {_fmt_date(days[-1])} "
            f"({len(days)} {_days_word(len(days))} s měřením)"
        )
    else:
        info += " · zatím žádné plánované měření"
    info += f" · plánované testy – úspěšné: {n_ok}, neúspěšné: {n_failed}"
    if n_excluded:
        info += f", vyřazené (UniFi nok / limit ostatního provozu): {n_excluded}"
    info += f" · ruční testy: {n_manual}"

    ws.sheet_view.zoomScale = 85
    widths = {1: 23.0, 2: 12.28515625, 3: 10.140625}
    for c, w in widths.items():
        ws.column_dimensions[L.col(c)].width = w
    for c in range(L.FIRST_DAY_COL, lay.last_col + 1):
        ws.column_dimensions[L.col(c)].width = L.DAY_COL_WIDTH

    _write_header(ws, settings, info)
    _write_evaluation(ws, lay)
    _write_legend(ws, settings)

    ws.merge_cells(start_row=L.ROW_MEASURED_TITLE, start_column=L.LABEL_COL, end_row=L.ROW_MEASURED_TITLE,
                   end_column=max(lay.avg_col, 12))
    _set(ws, (L.ROW_MEASURED_TITLE, L.LABEL_COL), "Naměřené parametry internetové přípojky",
         font=_font(size=14, bold=True), alignment=Alignment(horizontal="left", vertical="center"))
    ws.row_dimensions[L.ROW_MEASURED_TITLE].height = 18.75
    for blk in lay.blocks:
        _write_block(ws, lay, blk, days, slots, pv["cells"][blk.metric], failed_recs, excluded_recs)

    ws.freeze_panes = "D1"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.6
    ws.print_title_cols = "A:C"
    return lay, days, pv


def _charts(lay: L.SheetLayout, days: list[date], cells: dict[str, Any], slots: list[str]) -> list[BoxChart]:
    charts = []
    for blk in lay.blocks:
        anchor = lay.chart_anchor(blk.metric)
        if anchor is None or not days:
            continue
        # No cached values (values=None): exactly like the template's chartEx, Excel computes the
        # boxes from the referenced ranges when it opens the file.
        series = [
            BoxSeries(
                name_ref=lay.day_header_cell(blk.metric, i),
                values_ref=lay.day_value_range(blk.metric, i),
                name=_fmt_date(d),
            )
            for i, d in enumerate(days)
        ]
        charts.append(
            BoxChart(
                sheet_name=L.SHEET_MAIN,
                title=L.CHART_TITLES[blk.metric],
                axis_title=L.AXIS_TITLES[blk.metric],
                series=series,
                anchor=anchor,
                value_format=VALUE_FMT,
            )
        )
    return charts


# --------------------------------------------------------------------------------------------
# sheet 2 (Log)


def _window(rec: dict[str, Any], name: str) -> dict[str, Any]:
    net = rec.get("network") or {}
    if not isinstance(net, dict) or net.get("ok") is False:
        return {}
    w = net.get(name)
    return w if isinstance(w, dict) else {}


def _result(rec: dict[str, Any]) -> dict[str, Any]:
    res = rec.get("result")
    return res if isinstance(res, dict) else {}


def _env(rec: dict[str, Any]) -> dict[str, Any]:
    env = rec.get("env")
    return env if isinstance(env, dict) else {}


def _log_date(rec: dict[str, Any]) -> date | None:
    if is_scheduled(rec):
        try:
            return date.fromisoformat(rec["slot_date"])
        except ValueError:
            pass
    dt = _parse_dt(rec.get("started_at"))
    return dt.date() if dt else None


def _log_time(rec: dict[str, Any]) -> time | None:
    dt = _parse_dt(rec.get("started_at"))
    return dt.time().replace(microsecond=0) if dt else None


def _verdict(rec: dict[str, Any], kind: str) -> str | None:
    """Automatic "ok"/"nok" of a UniFi window (speedtest.quality); None without data."""
    return window_verdict(_window(rec, kind), kind)[0]


def _verdict_reasons(rec: dict[str, Any]) -> str | None:
    texts = [t for t in (reasons_cs(_window(rec, k), k) for k in ("baseline", "during")) if t]
    return _text(" | ".join(texts), 500) if texts else None


def _errors_text(rec: dict[str, Any]) -> str | None:
    errors = _attempt_errors(rec)
    if not errors:
        return None
    if len(errors) == 1 and len(rec.get("attempts") or []) <= 1:
        return errors[0][1]
    return "; ".join(f"pokus {i}: {e}" for i, e in errors)


LogCol = tuple[str, float, str | None, Callable[[dict[str, Any]], Any] | None]

LOG_COLUMNS: list[LogCol] = [
    ("Datum", 11, DATE_FMT, _log_date),
    ("Slot", 7, "@", lambda r: _text(r.get("slot_time")) if r.get("trigger") == "scheduled" else None),
    ("Začátek", 9, "hh:mm:ss", _log_time),
    ("Typ", 10, None, lambda r: TRIGGER_CS.get(r.get("trigger"), _text(r.get("trigger")))),
    ("Stav", 10, None, lambda r: STATUS_CS.get(r.get("status"), _text(r.get("status")))),
    ("Dw [Mb/s]", 10, "0.0", lambda r: _num(_result(r).get("download_mbps"))),
    ("Up [Mb/s]", 10, "0.0", lambda r: _num(_result(r).get("upload_mbps"))),
    ("RTT medián [ms]", 10, "0.0", lambda r: _num(_result(r).get("ping_median_ms"))),
    ("RTT min [ms]", 9, "0.0", lambda r: _num(_result(r).get("ping_min_ms"))),
    ("Jitter [ms]", 9, "0.00", lambda r: _num(_result(r).get("jitter_ms"))),
    ("Ztrátovost [%]", 10, "0.0", lambda r: _num(_result(r).get("loss_pct"))),
    ("Server", 18, None, lambda r: _text(_result(r).get("server"), 200)),
    ("Poskytovatel", 18, None, lambda r: _text(_result(r).get("provider"), 200)),
    ("IP adresa", 15, None, lambda r: _text(_result(r).get("client_ip"), 100)),
    ("Ostatní provoz Dw před testem [Mb/s]", 13, "0.00", lambda r: _num(_window(r, "baseline").get("other_dw_mbps"))),
    ("Ostatní provoz Up před testem [Mb/s]", 13, "0.00", lambda r: _num(_window(r, "baseline").get("other_up_mbps"))),
    ("UniFi před testem", 9, None, lambda r: _verdict(r, "baseline")),
    ("WAN Dw během testu [Mb/s]", 12, "0.0", lambda r: _num(_window(r, "during").get("wan_dw_mbps"))),
    ("WAN Up během testu [Mb/s]", 12, "0.0", lambda r: _num(_window(r, "during").get("wan_up_mbps"))),
    ("Ostatní provoz Dw během testu [Mb/s]", 13, "0.00", lambda r: _num(_window(r, "during").get("other_dw_mbps"))),
    ("Ostatní provoz Up během testu [Mb/s]", 13, "0.00", lambda r: _num(_window(r, "during").get("other_up_mbps"))),
    ("UniFi během testu", 9, None, lambda r: _verdict(r, "during")),
    ("Důvod nok (UniFi)", 40, None, _verdict_reasons),
    # filled in _write_log (they need the settings and the sheet-1 pivot)
    ("Započítáno na 1. listu", 11, None, None),
    ("Důvod vyřazení", 45, None, None),
    ("Klientů v síti", 9, "0", lambda r: _num((r.get("network") or {}).get("clients_total"))
     if (r.get("network") or {}).get("ok") is not False else None),
    ("CPU průměr [%]", 9, "0", lambda r: _num(_env(r).get("cpu_avg_pct"))),
    ("CPU max. jádro [%]", 9, "0", lambda r: _num(_env(r).get("cpu_max_core_pct"))),
    ("Prohlížeč", 22, None, lambda r: _text(_env(r).get("browser_version"), 200)),
    ("Výsledek nettest", 10, None, lambda r: _text(_result(r).get("result_url"), 2000)),
    ("Chyba", 45, None, _errors_text),
    ("ID", 24, None, lambda r: _text(r.get("id"), 100)),
]
LOG_LINK_COL = [c[0] for c in LOG_COLUMNS].index("Výsledek nettest") + 1
LOG_STATUS_COL = [c[0] for c in LOG_COLUMNS].index("Stav") + 1
LOG_COUNTED_COL = [c[0] for c in LOG_COLUMNS].index("Započítáno na 1. listu") + 1
LOG_WHY_COL = [c[0] for c in LOG_COLUMNS].index("Důvod vyřazení") + 1
_LOG_TITLES = [c[0] for c in LOG_COLUMNS]
# verdict column -> the value columns it judges (greyed out when "nok")
LOG_VERDICT_GROUPS = {
    _LOG_TITLES.index(verdict) + 1: [_LOG_TITLES.index(t) + 1 for t in values]
    for verdict, values in (
        ("UniFi před testem", ("Ostatní provoz Dw před testem [Mb/s]", "Ostatní provoz Up před testem [Mb/s]")),
        ("UniFi během testu", ("WAN Dw během testu [Mb/s]", "WAN Up během testu [Mb/s]",
                               "Ostatní provoz Dw během testu [Mb/s]", "Ostatní provoz Up během testu [Mb/s]")),
    )
}


def _not_counted_reason(rec: dict[str, Any], settings: dict[str, Any], slots: list[str]) -> str:
    """Why a Log row has no value on sheet 1."""
    if rec.get("trigger") == "manual":
        return "ruční test (jen na listu Log)"
    status = rec.get("status")
    if status in ("failed", "aborted"):
        return "test selhal" if status == "failed" else "test přerušen"
    if status != "ok":
        return STATUS_CS.get(status, _text(status) or "bez výsledku")
    excl = exclusion(rec, settings)
    if excl:
        return _exclusion_text(rec, excl) or "vyřazeno"
    if not is_scheduled(rec) or rec.get("slot_time") not in slots:
        return "mimo plánované časy"
    return "ve stejném slotu je započítán jiný test"


def _write_log(
    ws: Worksheet,
    records: list[dict[str, Any]],
    settings: dict[str, Any],
    slots: list[str],
    counted_ids: set[Any],
) -> None:
    ncol = len(LOG_COLUMNS)
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for c, (title, width, _fmt, _get) in enumerate(LOG_COLUMNS, start=1):
        _set(ws, (1, c), title, alignment=header_align)
        ws.column_dimensions[L.col(c)].width = width
    ws.row_dimensions[1].height = 48

    link_font = _font(color="0563C1", underline="single")
    rows = sorted(records, key=_sort_key)
    for i, rec in enumerate(rows, start=2):
        for c, (_title, _w, fmt, get) in enumerate(LOG_COLUMNS, start=1):
            try:
                if c == LOG_COUNTED_COL:
                    value = "ano" if rec.get("id") in counted_ids else "ne"
                elif c == LOG_WHY_COL:
                    value = None if rec.get("id") in counted_ids else _text(
                        _not_counted_reason(rec, settings, slots), 500)
                else:
                    value = get(rec)
            except (AttributeError, TypeError, ValueError):
                value = None
            cell = ws.cell(i, c)
            if c == LOG_LINK_COL:
                if value and re.match(r"https?://", value):
                    cell.value = "odkaz"
                    cell.hyperlink = value
                    cell.font = link_font
                continue
            if value is not None:
                cell.value = value
            if fmt:
                cell.number_format = fmt

    last_row = max(2, len(rows) + 1)
    ref = f"A1:{L.col(ncol)}{last_row}"
    table = Table(displayName="Mereni", ref=ref)
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleLight9", showFirstColumn=False, showLastColumn=False,
        showRowStripes=False, showColumnStripes=False,
    )
    ws.add_table(table)
    ws.freeze_panes = "A2"

    data_ref = f"A2:{L.col(ncol)}{last_row}"
    status = L.col(LOG_STATUS_COL)
    ws.conditional_formatting.add(
        data_ref,
        FormulaRule(formula=[f'AND(${status}2<>"",${status}2<>"ok")'], fill=_fill("FFC7CE"),
                    font=Font(color="9C0006")),
    )
    # automatic UniFi reliability check: ok = green, nok = red, the judged values greyed out
    for vcol, value_cols in LOG_VERDICT_GROUPS.items():
        v = L.col(vcol)
        cell_ref = f"{v}2:{v}{last_row}"
        ws.conditional_formatting.add(
            cell_ref, FormulaRule(formula=[f'${v}2="{NOK}"'], fill=_fill("FFC7CE"), font=Font(color="9C0006", bold=True))
        )
        ws.conditional_formatting.add(
            cell_ref, FormulaRule(formula=[f'${v}2="{OK}"'], fill=_fill("C6EFCE"), font=Font(color="006100"))
        )
        for c in value_cols:
            ws.conditional_formatting.add(
                f"{L.col(c)}2:{L.col(c)}{last_row}",
                FormulaRule(formula=[f'${v}2="{NOK}"'], font=Font(color="A6A6A6", italic=True)),
            )
    # counted on sheet 1: ano = green, ne = purple (like the cells on sheet 1)
    x = L.col(LOG_COUNTED_COL)
    ws.conditional_formatting.add(
        f"{x}2:{x}{last_row}",
        FormulaRule(formula=[f'${x}2="ne"'], fill=_fill(EXCLUDED_COLOR), font=Font(color="5B3F86", bold=True)),
    )
    ws.conditional_formatting.add(
        f"{x}2:{x}{last_row}", FormulaRule(formula=[f'${x}2="ano"'], fill=_fill("C6EFCE"), font=Font(color="006100"))
    )
    ws.conditional_formatting.add(
        data_ref, FormulaRule(formula=["AND($A2<>\"\",MOD(INT($A2),2)=0)"], fill=_fill("EAF1FB"))
    )
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.print_title_rows = "1:1"


# --------------------------------------------------------------------------------------------


def build_workbook(
    records: list[dict],
    settings: dict,
    slot_times: list[str],
    *,
    chartex: bool = True,
    generated_at: datetime | None = None,
) -> bytes:
    """The export workbook (.xlsx bytes)."""
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    records = [r for r in (records or []) if isinstance(r, dict)]
    slots = list(slot_times or [])
    if generated_at is None:
        generated_at = datetime.now(TZ)
    if generated_at.tzinfo is not None:
        generated_at = generated_at.astimezone(TZ).replace(tzinfo=None)

    wb = Workbook()
    ws = wb.active
    ws.title = L.SHEET_MAIN
    lay, days, pv = _write_main_sheet(ws, records, settings, slots, chartex, generated_at)
    _write_log(wb.create_sheet(L.SHEET_LOG), records, settings, slots or [""], pv["counted_ids"])

    wb.active = 0
    wb.calculation.fullCalcOnLoad = True
    wb.properties.title = "Ověření parametrů internetové přípojky"
    wb.properties.creator = "CVUT TSI speedtest"

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    if chartex and days:
        data = inject_chartex(data, _charts(lay, days, pv["cells"], slots or [""]))
    return data
