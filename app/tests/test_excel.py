"""Excel export: sheet layout, formulas, failed/manual handling, Log table and chartEx package validity."""

from __future__ import annotations

import io
import json
import posixpath
import random
import re
import zipfile
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl
import pytest
from lxml import etree

from speedtest.demo import make_demo_records, make_record
from speedtest.excel import build_workbook
from speedtest.excel import layout as L
from speedtest.excel.build import LOG_COLUMNS
from speedtest.excel.chartex import BoxChart, BoxSeries, inject_chartex
from speedtest.slots import slot_times
from speedtest.stats import pivot
from speedtest.store import DEFAULT_SETTINGS

SLOTS = slot_times("0-22/2", 55)
FIXTURE = Path(__file__).parent / "fixtures" / "sample_measurements.json"
GEN = datetime(2026, 11, 20, 12, 0)

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "cx": "http://schemas.microsoft.com/office/drawing/2014/chartex",
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
}
SETTINGS_FULL = {
    "name": "Jan Novák",
    "provider": "Demo ISP s.r.o.",
    "technology": "GPON",
    "advertised_up_mbps": 150.0,
    "advertised_down_mbps": 500.0,
    "bdr_up_mbps": 100.0,
    "bdr_down_mbps": 350.0,
    "netmeter_url": "https://nettest.cz/cs/",
}


def fixture_records() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["records"]


def build(records, settings=None, **kw) -> bytes:
    return build_workbook(records, settings or dict(DEFAULT_SETTINGS), SLOTS, generated_at=GEN, **kw)


def load(data: bytes) -> openpyxl.Workbook:
    return openpyxl.load_workbook(io.BytesIO(data))


def parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def n_days_of(records) -> int:
    return len(pivot(records, SLOTS)["days"])


def rels_path(part: str) -> str:
    d, f = posixpath.split(part)
    return posixpath.join(d, "_rels", f + ".rels")


def resolve(source_part: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))


def defined_names(files) -> dict[str, etree._Element]:
    wb = etree.fromstring(files["xl/workbook.xml"])
    return {el.get("name"): el for el in wb.iterfind(".//m:definedNames/m:definedName", NS)}


def sheet_part(files, sheet_name: str) -> str:
    wb = etree.fromstring(files["xl/workbook.xml"])
    rels = etree.fromstring(files["xl/_rels/workbook.xml.rels"])
    targets = {el.get("Id"): el.get("Target") for el in rels}
    for sh in wb.iterfind(".//m:sheets/m:sheet", NS):
        if sh.get("name") == sheet_name:
            return resolve("xl/workbook.xml", targets[sh.get(f"{{{NS['r']}}}id")])
    raise KeyError(sheet_name)


def check_package(data: bytes) -> dict[str, bytes]:
    """Generic validity: XML parses, relationship targets exist, content types cover new parts."""
    files = parts(data)
    assert "[Content_Types].xml" in files
    for name, blob in files.items():
        if name.endswith((".xml", ".rels", ".vml")):
            etree.fromstring(blob)  # raises on malformed XML
    for name, blob in files.items():
        if not name.endswith(".rels"):
            continue
        source = name.replace("_rels/", "")[: -len(".rels")]
        ids = set()
        for rel in etree.fromstring(blob):
            assert rel.get("Id") not in ids, f"duplicate rel id in {name}"
            ids.add(rel.get("Id"))
            if rel.get("TargetMode") == "External":
                continue
            target = resolve(source, rel.get("Target"))
            assert target in files, f"{name}: missing target {target}"
    ct = etree.fromstring(files["[Content_Types].xml"])
    overrides = {el.get("PartName"): el.get("ContentType") for el in ct.iterfind("ct:Override", NS)}
    expected_ct = {
        r"xl/charts/chartEx\d+\.xml": "application/vnd.ms-office.chartex+xml",
        r"xl/charts/style\d+\.xml": "application/vnd.ms-office.chartstyle+xml",
        r"xl/charts/colors\d+\.xml": "application/vnd.ms-office.chartcolorstyle+xml",
        r"xl/drawings/drawing\d+\.xml": "application/vnd.openxmlformats-officedocument.drawing+xml",
    }
    for name in files:
        for pattern, ctype in expected_ct.items():
            if re.fullmatch(pattern, name):
                assert overrides.get("/" + name) == ctype, f"no/wrong content type override for {name}"
    # template's drawing rels type for chartEx
    for name, blob in files.items():
        if re.fullmatch(r"xl/drawings/_rels/drawing\d+\.xml\.rels", name):
            for rel in etree.fromstring(blob):
                assert rel.get("Type") == "http://schemas.microsoft.com/office/2014/relationships/chartEx"
    return files


def formulas(wb) -> list[str]:
    out = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    out.append(c.value)
    return out


# ---------------------------------------------------------------------------------------------
# builds for various sizes


@pytest.mark.parametrize("days", [0, 1, 30])
def test_builds_for_demo_sizes(days):
    records = make_demo_records(days=days)
    data = build(records)
    files = check_package(data)
    wb = load(data)
    assert wb.sheetnames == [L.SHEET_MAIN, L.SHEET_LOG]
    ws = wb[L.SHEET_MAIN]
    lay = L.compute_layout(days, len(SLOTS), with_charts=days > 0)
    assert ws["A1"].value == "Ověření parametrů internetové přípojky"
    for blk in lay.blocks:
        assert ws.cell(blk.title_row, 2).value == L.BLOCK_TITLES[blk.metric]
        assert ws.cell(blk.header_row, 2).value == "Měření"
        assert ws.cell(blk.header_row, 3).value == "Čas"
        assert ws.cell(blk.header_row, lay.avg_col).value == "Ø slot"
        assert ws.cell(blk.first_row, 2).value == "č. 1"
        assert ws.cell(blk.first_row, 3).value == "00:55"
        assert ws.cell(blk.last_row, 2).value == f"č. {len(SLOTS)}"
        assert ws.cell(blk.last_row, 3).value == "22:55"
        assert ws.cell(blk.avg_row, 2).value == "Průměr"
    # overlapping merged ranges make Excel "repair" the file
    for sheet in wb.worksheets:
        cells: set[tuple[int, int]] = set()
        for mr in sheet.merged_cells.ranges:
            area = {(r, c) for r in range(mr.min_row, mr.max_row + 1) for c in range(mr.min_col, mr.max_col + 1)}
            assert not (area & cells), f"overlapping merge {mr}"
            cells |= area
    chart_parts = [n for n in files if n.startswith("xl/charts/chartEx")]
    assert len(chart_parts) == (3 if days else 0)
    if records:
        assert wb[L.SHEET_LOG].max_row - 1 == len(records)
    assert not any("_xlfn" in f for f in formulas(wb))


def test_zero_days_is_valid_and_has_placeholder_column():
    data = build([])
    files = check_package(data)
    assert not any("drawing" in n and n.endswith(".xml") and "comments" not in n for n in files)
    wb = load(data)
    ws = wb[L.SHEET_MAIN]
    lay = L.compute_layout(0, len(SLOTS), with_charts=False)
    blk = lay.block("download")
    assert ws.cell(blk.header_row, L.FIRST_DAY_COL).value == "–"
    assert ws.cell(blk.avg_row, L.FIRST_DAY_COL).value == f'=IFERROR(AVERAGE(D{blk.first_row}:D{blk.last_row}),"–")'
    assert ws["D14"].value == f"=COUNT({lay.value_range('download', absolute=True)})"
    log = wb[L.SHEET_LOG]
    assert [c.value for c in log[1]] == [c[0] for c in LOG_COLUMNS]
    assert log.tables["Mereni"].ref == f"A1:{L.col(len(LOG_COLUMNS))}2"


def test_fixture_layout_values_and_formulas():
    records = fixture_records()
    data = build(records, SETTINGS_FULL)
    check_package(data)
    wb = load(data)
    ws = wb[L.SHEET_MAIN]
    days = pivot(records, SLOTS)["days"]
    assert len(days) == 4
    lay = L.compute_layout(4, len(SLOTS), with_charts=True)

    # header filled from settings, hints hidden
    assert ws["A2"].value == "Přijmení a jméno:" and ws["C2"].value == "Jan Novák"
    assert ws["C3"].value == "Demo ISP s.r.o." and ws["C4"].value == "GPON"
    assert (ws["C5"].value, ws["C6"].value, ws["C7"].value, ws["C8"].value) == (150, 500, 100, 350)
    assert ws["B5"].value == "Upstream:" and ws["B6"].value == "Downstream:"
    assert all(ws[f"H{r}"].value is None for r in range(2, 9))
    assert ws["B9"].hyperlink.target == "https://nettest.cz/cs/"
    assert "A1:L1" in {str(r) for r in ws.merged_cells.ranges}
    assert "10.11.2026 – 13.11.2026" in ws[f"A{L.ROW_INFO}"].value

    # day columns: real dates
    for blk in lay.blocks:
        for i, d in enumerate(days):
            cell = ws.cell(blk.header_row, lay.day_col(i))
            assert cell.value.date() == date.fromisoformat(d)
            assert cell.number_format == "d.m.yyyy"
        assert ws.cell(blk.weekday_row, lay.day_col(0)).value == "út"  # 10.11.2026 is a Tuesday

    # values come from the scheduled records
    first = next(r for r in records if r["trigger"] == "scheduled" and r["slot_time"] == "00:55"
                 and r["slot_date"] == days[0])
    dw = lay.block("download")
    assert ws.cell(dw.first_row, lay.day_col(0)).value == pytest.approx(first["result"]["download_mbps"])
    assert ws.cell(lay.block("upload").first_row, lay.day_col(0)).value == pytest.approx(
        first["result"]["upload_mbps"])
    assert ws.cell(lay.block("ping").first_row, lay.day_col(0)).value == pytest.approx(
        first["result"]["ping_median_ms"])
    assert ws.cell(dw.first_row, lay.day_col(0)).number_format == "0.0"

    # block formulas
    assert ws.cell(dw.avg_row, 4).value == f'=IFERROR(AVERAGE(D{dw.first_row}:D{dw.last_row}),"–")'
    assert ws.cell(dw.first_row, lay.avg_col).value == f'=IFERROR(AVERAGE(D{dw.first_row}:G{dw.first_row}),"–")'
    assert ws.cell(dw.avg_row, lay.avg_col).value == f'=IFERROR(AVERAGE(D{dw.first_row}:G{dw.last_row}),"–")'

    # evaluation formulas point at the blocks
    rng = {m: lay.value_range(m, absolute=True) for m in L.METRIC_ORDER}
    assert ws["D14"].value == f"=COUNT({rng['download']})"
    assert ws["E15"].value == f'=IFERROR(AVERAGE({rng["upload"]}),"–")'
    assert ws["F16"].value == f'=IFERROR(MEDIAN({rng["ping"]}),"–")'
    assert ws["D19"].value == f'=IFERROR(PERCENTILE({rng["download"]},0.05),"–")'
    assert ws["D20"].value == f'=IFERROR(PERCENTILE({rng["download"]},0.95),"–")'
    assert "NGA 100+" in ws["J14"].value and "$D$15" in ws["J14"].value
    assert "NGA 30+" in ws["K14"].value and "$D$19" in ws["K14"].value
    assert '"ano","ne"' in ws["J16"].value
    assert ws["A14"].value == "Počet měření" and ws["A19"].value == "5. percentil"
    assert any("5. percentil ≈ běžně dostupná rychlost" in (ws.cell(r, 1).value or "")
               for r in range(L.ROW_NOTES, L.ROW_NOTES + 3))
    for f in formulas(wb):
        assert "_xlfn" not in f
        names = set(re.findall(r"([A-Z][A-Z.]+)\(", f))
        assert names <= {"AVERAGE", "MEDIAN", "MIN", "MAX", "COUNT", "PERCENTILE", "IF", "AND", "IFERROR"}, f

    # colour scales: speeds red->green, RTT reversed
    cf = {str(rng_.sqref): rules for rng_, rules in ws.conditional_formatting._cf_rules.items()}
    dw_rule = cf[lay.value_range("download")][0]
    rtt_rule = cf[lay.value_range("ping")][0]
    assert dw_rule.colorScale.color[0].rgb.endswith("F8696B")
    assert dw_rule.colorScale.color[2].rgb.endswith("63BE7B")
    assert rtt_rule.colorScale.color[0].rgb.endswith("63BE7B")
    assert dw_rule.colorScale.cfvo[1].type == "percentile" and float(dw_rule.colorScale.cfvo[1].val) == 50

    # sheet setup
    assert ws.freeze_panes == "D1"
    assert ws.page_setup.orientation == "landscape"
    assert ws.page_setup.fitToWidth == 1
    assert ws.print_title_cols.replace("$", "") == "A:C"
    assert wb.calculation.fullCalcOnLoad is True


def test_hints_shown_only_for_empty_settings():
    ws = load(build(fixture_records(), {**DEFAULT_SETTINGS, "name": "Eva"}))[L.SHEET_MAIN]
    assert ws["H2"].value is None
    assert ws["H3"].value == "Vyplňte jméno poskytovatele."
    assert ws["H4"].value.startswith("Pokud znáte, doplňte technologii")
    assert ws["H5"].value == ws["H6"].value == "Vyplňte poskytovatelem inzerovanou maximální rychlost."
    assert ws["H7"].value == "Pokud jste schopni dohledat, vyplňte běžně dostupnou rychlost."


def test_failed_slot_is_empty_grey_with_comment():
    records = fixture_records()
    failed = next(r for r in records if r["status"] == "failed")
    days = pivot(records, SLOTS)["days"]
    lay = L.compute_layout(len(days), len(SLOTS), with_charts=True)
    ws = load(build(records))[L.SHEET_MAIN]
    c = lay.day_col(days.index(failed["slot_date"]))
    for blk in lay.blocks:
        cell = ws.cell(blk.first_row + SLOTS.index(failed["slot_time"]), c)
        assert cell.value is None
        assert cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb.endswith("D9D9D9")
        assert cell.comment is not None
        assert cell.comment.text.startswith("Test selhal: " + failed["attempts"][-1]["error"])
    # a missing slot (never ran) is plain empty
    records2 = [r for r in records if not (r["slot_date"] == days[0] and r["slot_time"] == "00:55")]
    ws2 = load(build(records2))[L.SHEET_MAIN]
    cell = ws2.cell(lay.block("download").first_row, lay.day_col(0))
    assert cell.value is None and cell.comment is None and cell.fill.fill_type is None


def test_over_limit_test_left_out_of_sheet1():
    records = fixture_records()
    victim = next(r for r in records if r["status"] == "ok" and r["trigger"] == "scheduled"
                  and (r.get("network") or {}).get("baseline"))
    for r in records:  # only the victim has notable other traffic
        b = (r.get("network") or {}).get("baseline")
        if b:
            b["other_dw_mbps"] = b["other_up_mbps"] = 0.5
    victim["network"]["baseline"]["other_dw_mbps"] = 42.0
    days = pivot(records, SLOTS)["days"]
    lay = L.compute_layout(len(days), len(SLOTS), with_charts=True)
    settings = {**SETTINGS_FULL, "other_limit_mbps": 10}
    wb = load(build(records, settings))
    ws = wb[L.SHEET_MAIN]
    c = lay.day_col(days.index(victim["slot_date"]))
    for blk in lay.blocks:
        cell = ws.cell(blk.first_row + SLOTS.index(victim["slot_time"]), c)
        assert cell.value is None  # not in any formula or box plot range
        assert cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb.endswith("E4DFEC")
        assert cell.comment.text.startswith("Vyřazeno z vyhodnocení – ostatní provoz před testem Dw 42,0 Mb/s")
        assert "(limit 10,0 Mb/s)" in cell.comment.text and "Naměřeno: Dw " in cell.comment.text
    texts = [x.value for row in ws.iter_rows() for x in row if isinstance(x.value, str)]
    assert any("vyřazené (UniFi nok / limit ostatního provozu): 1" in t for t in texts)
    assert any(t.startswith("- Fialová buňka = test vyřazený z vyhodnocení a grafů") and "> 10,0 Mb/s" in t for t in texts)
    log = wb[L.SHEET_LOG]
    headers = [x.value for x in log[1]]
    rows = {r["ID"]: r for r in (dict(zip(headers, (x.value for x in row))) for row in log.iter_rows(min_row=2))}
    assert rows[victim["id"]]["Započítáno na 1. listu"] == "ne"
    assert rows[victim["id"]]["Důvod vyřazení"] == "ostatní provoz před testem Dw 42,0 Mb/s (limit 10,0 Mb/s)"
    for rec in records:
        row = rows[rec["id"]]
        if rec["trigger"] == "manual":
            assert (row["Započítáno na 1. listu"], row["Důvod vyřazení"]) == ("ne", "ruční test (jen na listu Log)")
        elif rec["status"] == "failed":
            assert (row["Započítáno na 1. listu"], row["Důvod vyřazení"]) == ("ne", "test selhal")
        elif rec is not victim:
            assert (row["Započítáno na 1. listu"], row["Důvod vyřazení"]) == ("ano", None)
    # without a limit nothing is left out
    ws = load(build(records, SETTINGS_FULL))[L.SHEET_MAIN]
    assert ws.cell(lay.block("download").first_row + SLOTS.index(victim["slot_time"]), c).value == \
        victim["result"]["download_mbps"]


def test_any_nok_row_left_out_of_sheet1():
    records = fixture_records()
    victim = next(r for r in records if r["status"] == "ok" and r["trigger"] == "scheduled"
                  and (r.get("network") or {}).get("during"))
    victim["network"]["during"].update(verdict="nok", reasons=["few_samples"], samples=1)
    days = pivot(records, SLOTS)["days"]
    lay = L.compute_layout(len(days), len(SLOTS), with_charts=True)
    wb = load(build(records, SETTINGS_FULL))  # no other-traffic limit set
    ws = wb[L.SHEET_MAIN]
    c = lay.day_col(days.index(victim["slot_date"]))
    for blk in lay.blocks:
        cell = ws.cell(blk.first_row + SLOTS.index(victim["slot_time"]), c)
        assert cell.value is None and cell.fill.fgColor.rgb.endswith("E4DFEC")
        assert cell.comment.text.startswith(
            "Vyřazeno z vyhodnocení – UniFi nok během testu: počet vzorků z routeru 1 (min. 2)")
    log = wb[L.SHEET_LOG]
    headers = [x.value for x in log[1]]
    row = next(dict(zip(headers, (x.value for x in r))) for r in log.iter_rows(min_row=2)
               if r[headers.index("ID")].value == victim["id"])
    assert row["UniFi během testu"] == "nok" and row["Započítáno na 1. listu"] == "ne"
    assert row["Důvod vyřazení"] == "UniFi nok během testu: počet vzorků z routeru 1 (min. 2)"
    x = L.col(headers.index("Započítáno na 1. listu") + 1)
    cf = [r.formula[0] for rules in log.conditional_formatting._cf_rules.values() for r in rules]
    assert f'${x}2="ne"' in cf and f'${x}2="ano"' in cf


def test_manual_records_only_in_log():
    records = fixture_records()
    days = pivot(records, SLOTS)["days"]
    # replace the scheduled 14:55 test of day 1 by a manual one at the same time, with a marker value
    target = next(r for r in records if r["slot_date"] == days[0] and r["slot_time"] == "14:55")
    manual = deepcopy(target)
    manual.update(trigger="manual", slot_date=None, slot_time=None, id=target["id"] + "-m")
    manual["result"]["download_mbps"] = 987.65
    records = [r for r in records if r is not target] + [manual]
    data = build(records)
    wb = load(data)
    ws = wb[L.SHEET_MAIN]
    lay = L.compute_layout(len(days), len(SLOTS), with_charts=True)
    cell = ws.cell(lay.block("download").first_row + SLOTS.index("14:55"), lay.day_col(0))
    assert cell.value is None
    values = [c.value for row in ws.iter_rows() for c in row]
    assert 987.65 not in values

    log = wb[L.SHEET_LOG]
    assert log.max_row - 1 == len(records)
    headers = [c.value for c in log[1]]
    rows = [dict(zip(headers, (c.value for c in row))) for row in log.iter_rows(min_row=2)]
    m = next(r for r in rows if r["ID"] == manual["id"])
    assert m["Typ"] == "ruční" and m["Dw [Mb/s]"] == pytest.approx(987.65) and m["Slot"] is None
    assert sum(1 for r in rows if r["Typ"] == "ruční") == sum(1 for r in records if r["trigger"] == "manual")


def test_log_sheet():
    records = fixture_records()
    data = build(records)
    files = parts(data)
    wb = load(data)
    log = wb[L.SHEET_LOG]
    assert log.max_row - 1 == len(records)
    headers = [c.value for c in log[1]]
    assert headers[:5] == ["Datum", "Slot", "Začátek", "Typ", "Stav"]
    assert headers[-3:] == ["Výsledek nettest", "Chyba", "ID"]
    assert "Ostatní provoz Dw před testem [Mb/s]" in headers
    assert "UniFi před testem" in headers and "UniFi během testu" in headers
    assert "Nízká spolehlivost UniFi" not in headers
    table = log.tables["Mereni"]
    assert table.ref == f"A1:{L.col(len(headers))}{len(records) + 1}"
    assert table.tableStyleInfo.showRowStripes is False
    assert log.freeze_panes == "A2"
    assert log.auto_filter.ref is None  # the table has its own filter
    sheet_xml = etree.fromstring(files[sheet_part(files, L.SHEET_LOG)])
    assert sheet_xml.find("m:autoFilter", NS) is None

    rows = [dict(zip(headers, (c.value for c in row))) for row in log.iter_rows(min_row=2)]
    started = [r["Datum"] + timedelta(hours=r["Začátek"].hour, minutes=r["Začátek"].minute,
                                      seconds=r["Začátek"].second) for r in rows]
    assert started == sorted(started)
    assert all(isinstance(r["Datum"], datetime) for r in rows)  # real dates (day banding needs them)
    failed = next(r for r in rows if r["Stav"] == "chyba")
    assert failed["Dw [Mb/s]"] is None and "Measurement server unreachable" in failed["Chyba"]
    ok = next(r for r in rows if r["Stav"] == "ok")
    assert ok["Typ"] == "plánovaný" and ok["Výsledek nettest"] == "odkaz"
    link_cell = next(c for c in log[L.col(headers.index("Výsledek nettest") + 1)][1:] if c.hyperlink)
    assert link_cell.hyperlink.target.startswith("https://nettest.ctu.gov.cz/")
    rec0 = sorted(records, key=lambda r: r["started_at"])[0]
    assert rows[0]["Ostatní provoz Dw před testem [Mb/s]"] == pytest.approx(
        rec0["network"]["baseline"]["other_dw_mbps"])
    assert rows[0]["Ostatní provoz Dw během testu [Mb/s]"] == pytest.approx(
        rec0["network"]["during"]["other_dw_mbps"])
    assert all(r["UniFi před testem"] in ("ok", "nok", None) for r in rows)
    assert all(r["UniFi během testu"] in ("ok", "nok", None) for r in rows)
    assert all((r["Důvod nok (UniFi)"] is not None) == ("nok" in (r["UniFi před testem"], r["UniFi během testu"]))
               for r in rows)

    cf_formulas = [r.formula[0] for rules in log.conditional_formatting._cf_rules.values() for r in rules]
    assert any("MOD(INT($A2),2)=0" in f for f in cf_formulas)


def test_log_tolerates_missing_and_odd_fields():
    rng = random.Random(3)
    rec = make_record(rng, datetime(2026, 11, 10, 8, 55, tzinfo=ZoneInfo("Europe/Prague")), "scheduled", "aborted")
    rec["network"] = {"ok": False, "error": "UniFi not configured"}
    rec["env"] = None
    rec["attempts"] = [{"started_at": rec["started_at"], "error": "Chyba \x1b[31m s řídicím znakem\x07",
                        "screenshot": None}]
    running = make_record(rng, datetime(2026, 11, 10, 10, 55, tzinfo=ZoneInfo("Europe/Prague")))
    running["status"] = "running"
    running["result"] = None
    data = build([rec, running])
    check_package(data)
    wb = load(data)
    rows = list(wb[L.SHEET_LOG].iter_rows(min_row=2, values_only=True))
    assert len(rows) == 2
    headers = [c[0] for c in LOG_COLUMNS]
    assert rows[0][headers.index("Stav")] == "přerušeno"
    assert rows[1][headers.index("Stav")] == "probíhá"
    assert rows[0][headers.index("Klientů v síti")] is None
    ws = wb[L.SHEET_MAIN]
    lay = L.compute_layout(1, len(SLOTS), with_charts=True)
    cell = ws.cell(lay.block("download").first_row + SLOTS.index("08:55"), lay.day_col(0))
    assert cell.value is None and cell.comment.text.startswith("Test selhal: Chyba")


def test_generated_at_aware_datetime_is_accepted():
    data = build_workbook(fixture_records(), SETTINGS_FULL, SLOTS,
                          generated_at=datetime(2026, 11, 20, 11, 0, tzinfo=ZoneInfo("UTC")))
    ws = load(data)[L.SHEET_MAIN]
    assert ws[f"A{L.ROW_INFO}"].value.startswith("Vygenerováno 20.11.2026 12:00")


# ---------------------------------------------------------------------------------------------
# chartEx package


def chart_info(files):
    """[(anchor (c0,r0,c1,r1), chartEx root)] in drawing order for the main sheet."""
    sp = sheet_part(files, L.SHEET_MAIN)
    srels = etree.fromstring(files[rels_path(sp)])
    sheet = etree.fromstring(files[sp])
    drawing_el = sheet.find("m:drawing", NS)
    assert drawing_el is not None
    rid = drawing_el.get(f"{{{NS['r']}}}id")
    drawing_part = resolve(sp, next(r.get("Target") for r in srels if r.get("Id") == rid))
    drels = {r.get("Id"): r.get("Target") for r in etree.fromstring(files[rels_path(drawing_part)])}
    drawing = etree.fromstring(files[drawing_part])
    out = []
    for anchor in drawing.iterfind("xdr:twoCellAnchor", NS):
        pos = tuple(int(anchor.findtext(f"xdr:{a}/xdr:{b}", namespaces=NS))
                    for a, b in (("from", "col"), ("from", "row"), ("to", "col"), ("to", "row")))
        chart = anchor.find(".//cx:chart", NS)
        target = resolve(drawing_part, drels[chart.get(f"{{{NS['r']}}}id")])
        out.append((pos, etree.fromstring(files[target])))
    return out


@pytest.mark.parametrize("days", [1, 4, 30])
def test_chartex_series_reference_hidden_names_in_block_columns(days):
    records = fixture_records() if days == 4 else make_demo_records(days=days)
    n_days = n_days_of(records)
    assert n_days == days
    data = build(records)
    files = check_package(data)
    lay = L.compute_layout(n_days, len(SLOTS), with_charts=True)
    names = defined_names(files)
    charts = chart_info(files)
    assert len(charts) == 3
    ids = set()
    for blk, (pos, chart) in zip(lay.blocks, charts):
        assert pos == lay.chart_anchor(blk.metric)
        assert pos[2] - pos[0] == max(8, min(n_days + 3, 20))
        series = chart.findall(".//cx:plotAreaRegion/cx:series", NS)
        assert len(series) == n_days
        data_by_id = {d.get("id"): d for d in chart.iterfind("cx:chartData/cx:data", NS)}
        for i, s in enumerate(series):
            assert s.get("layoutId") == "boxWhisker"
            assert s.get("uniqueId") not in ids
            ids.add(s.get("uniqueId"))
            assert s.find("cx:layoutPr/cx:statistics", NS).get("quartileMethod") == "exclusive"
            vis = s.find("cx:layoutPr/cx:visibility", NS)
            assert (vis.get("meanMarker"), vis.get("outliers")) == ("1", "1")
            c = L.col(lay.day_col(i))
            name_dn = s.findtext("cx:tx/cx:txData/cx:f", namespaces=NS)
            values_dn = data_by_id[s.find("cx:dataId", NS).get("val")].findtext("cx:numDim/cx:f", namespaces=NS)
            for dn, expected in (
                (name_dn, f"{L.SHEET_MAIN}!${c}${blk.header_row}"),
                (values_dn, f"{L.SHEET_MAIN}!${c}${blk.first_row}:${c}${blk.last_row}"),
            ):
                assert re.fullmatch(r"_xlchart\.v1\.\d+", dn)
                assert names[dn].get("hidden") == "1"
                assert names[dn].text == expected
        # every cx:f anywhere in the chart is a hidden defined name
        for f in chart.iter(f"{{{NS['cx']}}}f"):
            assert f.text in names and names[f.text].get("hidden") == "1"


def test_drawing_element_position_and_definednames_order():
    files = parts(build(fixture_records()))
    sp = sheet_part(files, L.SHEET_MAIN)
    sheet = etree.fromstring(files[sp])
    tags = [etree.QName(el).localname for el in sheet]
    assert "drawing" in tags and "legacyDrawing" in tags  # comments -> legacyDrawing
    assert tags.index("drawing") < tags.index("legacyDrawing")
    for later in ("tableParts", "extLst"):
        if later in tags:
            assert tags.index("drawing") < tags.index(later)
    for earlier in ("sheetData", "mergeCells", "conditionalFormatting", "hyperlinks", "pageMargins", "pageSetup"):
        if earlier in tags:
            assert tags.index(earlier) < tags.index("drawing")
    wb = etree.fromstring(files["xl/workbook.xml"])
    wtags = [etree.QName(el).localname for el in wb]
    assert wtags.index("sheets") < wtags.index("definedNames") < wtags.index("calcPr")
    # the style/colors parts are the template's
    tpl = Path(__file__).parents[1] / "speedtest" / "excel" / "templates"
    assert files["xl/charts/style1.xml"] == (tpl / "chartex_style.xml").read_bytes()
    assert files["xl/charts/colors1.xml"] == (tpl / "chartex_colors.xml").read_bytes()


def test_chartex_false_has_no_chart_parts():
    data = build(fixture_records(), chartex=False)
    files = check_package(data)
    assert not [n for n in files if n.startswith("xl/charts/") or re.match(r"xl/drawings/drawing\d+\.xml", n)]
    assert not any(n.startswith("_xlchart") for n in defined_names(files))
    sheet = etree.fromstring(files[sheet_part(files, L.SHEET_MAIN)])
    assert sheet.find("m:drawing", NS) is None
    # without charts no rows are reserved for them
    lay = L.compute_layout(4, len(SLOTS), with_charts=False)
    ws = load(data)[L.SHEET_MAIN]
    assert ws.cell(lay.block("upload").title_row, 2).value == L.BLOCK_TITLES["upload"]
    assert lay.block("upload").title_row == lay.block("download").legend_row + 2


def test_inject_chartex_refuses_second_drawing_and_escapes_text():
    data = build(fixture_records(), chartex=False)
    chart = BoxChart(
        sheet_name=L.SHEET_MAIN,
        title="A < B & \"C\"",
        axis_title="x > y",
        series=[("$D$36", "$D$37:$D$48"), BoxSeries("$E$36", "$E$37:$E$48", "11.11.2026", (1.0, None, 2.5))],
        anchor=(3, 50, 11, 66),
    )
    once = inject_chartex(data, [chart])
    files = check_package(once)
    root = etree.fromstring(files["xl/charts/chartEx1.xml"])
    texts = [t.text for t in root.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t")]
    assert texts == ['A < B & "C"', "x > y"]
    lvl = root.findall(".//cx:numDim/cx:lvl", NS)
    assert len(lvl) == 1 and lvl[0].get("ptCount") == "3" and len(lvl[0]) == 2
    with pytest.raises(ValueError):
        inject_chartex(once, [chart])
    assert inject_chartex(data, []) == data
    load(once)  # openpyxl still reads it


def test_quoted_sheet_names_in_defined_names():
    wb = openpyxl.Workbook()
    wb.active.title = "Můj list"
    wb.active["A1"] = "x"
    buf = io.BytesIO()
    wb.save(buf)
    out = inject_chartex(buf.getvalue(), [BoxChart("Můj list", "t", "a", [("$A$1", "$A$2:$A$5")], (0, 6, 8, 20))])
    files = check_package(out)
    refs = {n: el.text for n, el in defined_names(files).items() if n.startswith("_xlchart")}
    assert sorted(refs.values()) == ["'Můj list'!$A$1", "'Můj list'!$A$2:$A$5"]
    sheet = etree.fromstring(files[sheet_part(files, "Můj list")])
    assert sheet.find("m:drawing", NS) is not None


def test_sheet1_has_no_during_test_traffic_and_log_marks_nok():
    records = make_demo_records(4, seed=5, tz="Europe/Prague", first_day=date(2026, 11, 10))
    data = build(records)
    wb = load(data)
    texts = [c.value for row in wb[L.SHEET_MAIN].iter_rows() for c in row if isinstance(c.value, str)]
    assert not any("během testu" in t for t in texts)
    assert any("ok / nok" in t for t in texts)
    log = wb[L.SHEET_LOG]
    headers = [c.value for c in log[1]]
    rows = [dict(zip(headers, (c.value for c in row))) for row in log.iter_rows(min_row=2)]
    assert {"ok", "nok"} <= {r["UniFi během testu"] for r in rows}
    nok = next(r for r in rows if r["UniFi během testu"] == "nok")
    assert nok["Ostatní provoz Dw během testu [Mb/s]"] is not None  # kept, only marked
    assert "během testu:" in nok["Důvod nok (UniFi)"]
    v = L.col(headers.index("UniFi během testu") + 1)
    cf = [r.formula[0] for rules in log.conditional_formatting._cf_rules.values() for r in rules]
    assert f'${v}2="nok"' in cf and f'${v}2="ok"' in cf
