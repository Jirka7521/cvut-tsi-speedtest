"""Native Excel 2016+ box & whisker charts (chartEx) injected into an openpyxl-written .xlsx.

openpyxl cannot write chartEx, so the saved package is post-processed:

1. hidden defined names `_xlchart.v1.N` in xl/workbook.xml (chartEx `cx:f` elements reference
   these names, never raw ranges - that is how Excel itself stores them),
2. xl/charts/chartEx{k}.xml (+ style{k}.xml, colors{k}.xml copied from the template and the
   chart's _rels),
3. one xl/drawings/drawing{n}.xml per sheet with an `mc:AlternateContent` anchor per chart
   (fallback text shape for old Excel versions), plus its _rels,
4. the drawing relationship in the sheet's _rels and `<drawing r:id>` in the sheet XML at the
   position CT_Worksheet requires (before legacyDrawing / tableParts / extLst),
5. [Content_Types].xml overrides for every new part.

The structure mirrors the parts of docs/template/Mereni_bezne_rychlosti.xlsx (see templates/).
"""

from __future__ import annotations

import io
import math
import posixpath
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Sequence
from xml.sax.saxutils import escape

from lxml import etree

TEMPLATES = Path(__file__).with_name("templates")

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"

REL_DRAWING = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"
REL_CHARTEX = "http://schemas.microsoft.com/office/2014/relationships/chartEx"
REL_CHART_STYLE = "http://schemas.microsoft.com/office/2011/relationships/chartStyle"
REL_CHART_COLORS = "http://schemas.microsoft.com/office/2011/relationships/chartColorStyle"

CT_DRAWING = "application/vnd.openxmlformats-officedocument.drawing+xml"
CT_CHARTEX = "application/vnd.ms-office.chartex+xml"
CT_CHART_STYLE = "application/vnd.ms-office.chartstyle+xml"
CT_CHART_COLORS = "application/vnd.ms-office.chartcolorstyle+xml"

FALLBACK_TEXT = "Tento graf vyžaduje Excel 2016 nebo novější."

# CT_Worksheet children that must come AFTER <drawing>
_AFTER_DRAWING = (
    "legacyDrawing",
    "legacyDrawingHF",
    "drawingHF",
    "picture",
    "oleObjects",
    "controls",
    "webPublishItems",
    "tableParts",
    "extLst",
)
# CT_Workbook children that come before <definedNames>
_BEFORE_DEFINED_NAMES = (
    "fileVersion",
    "fileSharing",
    "workbookPr",
    "workbookProtection",
    "bookViews",
    "sheets",
    "functionGroups",
    "externalReferences",
)


class BoxSeries(NamedTuple):
    """One box: `name_ref` = the header cell, `values_ref` = the value range.

    Refs may be "Sheet!$D$5" or just "$D$5" (then the chart's sheet is used). `name` and `values`
    are optional cached values written into the chart (Excel recomputes them on open anyway).
    """

    name_ref: str
    values_ref: str
    name: str = ""
    values: tuple[float | None, ...] | None = None


@dataclass
class BoxChart:
    sheet_name: str
    title: str
    axis_title: str
    series: list[BoxSeries | tuple] = field(default_factory=list)
    # zero-based (col0, row0, col1, row1) like xdr:from / xdr:to
    anchor: tuple[int, int, int, int] = (0, 0, 8, 15)
    legend: bool = True
    value_format: str = "General"


# --------------------------------------------------------------------------------------------
# helpers


def _q(tag: str, ns: str = NS_MAIN) -> str:
    return f"{{{ns}}}{tag}"


def _local(el: etree._Element) -> str:
    return etree.QName(el).localname


def quote_sheet(name: str) -> str:
    """Sheet name as used in a formula reference ('My Sheet'!A1, Plain!A1)."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name):
        return name
    return "'" + name.replace("'", "''") + "'"


def _full_ref(ref: str, sheet: str) -> str:
    return ref if "!" in ref else f"{quote_sheet(sheet)}!{ref}"


def _to_bytes(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _rels_path(part: str) -> str:
    d, f = posixpath.split(part)
    return posixpath.join(d, "_rels", f + ".rels")


def _resolve_target(source_part: str, target: str) -> str:
    """Zip path of a relationship target (absolute "/xl/..." or relative to the source part)."""
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))


def _next_free(names: set[str], pattern: str, start: int = 1) -> int:
    i = start
    while pattern.format(i) in names:
        i += 1
    return i


def _new_rels_root() -> etree._Element:
    return etree.Element(_q("Relationships", NS_PKG_REL), nsmap={None: NS_PKG_REL})


def _add_rel(root: etree._Element, rel_type: str, target: str) -> str:
    used = {el.get("Id") for el in root}
    rid = f"rId{_next_free(used, 'rId{}')}"
    etree.SubElement(root, _q("Relationship", NS_PKG_REL), Id=rid, Type=rel_type, Target=target)
    return rid


def _guid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


def _fmt_num(v: float) -> str:
    return repr(float(v)) if not float(v).is_integer() else str(int(v))


# --------------------------------------------------------------------------------------------
# part builders


def _rich_text(text: str) -> str:
    return (
        '<cx:tx><cx:rich><a:bodyPr rot="0" spcFirstLastPara="1" vertOverflow="ellipsis" vert="horz" '
        'wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="ctr" anchorCtr="1"/><a:lstStyle/>'
        '<a:p><a:pPr algn="ctr"><a:defRPr b="1"/></a:pPr><a:r><a:rPr lang="cs-CZ" b="1"/>'
        f"<a:t>{escape(text)}</a:t></a:r></a:p></cx:rich></cx:tx>"
    )


def chartex_xml(chart: BoxChart, names: list[tuple[str, str]]) -> str:
    """chartEx part; `names[i]` = (defined name of series i's header, of its value range)."""
    series = [BoxSeries(*s) for s in chart.series]
    data_parts = []
    series_parts = []
    for i, (s, (name_dn, values_dn)) in enumerate(zip(series, names)):
        cache = ""
        if s.values is not None:
            pts = "".join(
                f'<cx:pt idx="{j}">{_fmt_num(v)}</cx:pt>'
                for j, v in enumerate(s.values)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            )
            cache = (
                f'<cx:lvl ptCount="{len(s.values)}" formatCode="{escape(chart.value_format)}">{pts}</cx:lvl>'
            )
        data_parts.append(
            f'<cx:data id="{i}"><cx:numDim type="val"><cx:f>{values_dn}</cx:f>{cache}</cx:numDim></cx:data>'
        )
        series_parts.append(
            f'<cx:series layoutId="boxWhisker" uniqueId="{_guid()}">'
            f"<cx:tx><cx:txData><cx:f>{name_dn}</cx:f><cx:v>{escape(s.name)}</cx:v></cx:txData></cx:tx>"
            f'<cx:dataId val="{i}"/>'
            '<cx:layoutPr><cx:visibility meanLine="0" meanMarker="1" nonoutliers="0" outliers="1"/>'
            '<cx:statistics quartileMethod="exclusive"/></cx:layoutPr></cx:series>'
        )
    legend = '<cx:legend pos="b" align="ctr" overlay="0"/>' if chart.legend else ""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cx:chartSpace xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        f'xmlns:r="{NS_R}" xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex">'
        f"<cx:chartData>{''.join(data_parts)}</cx:chartData>"
        '<cx:chart><cx:title pos="t" align="ctr" overlay="0">'
        f"{_rich_text(chart.title)}</cx:title>"
        f"<cx:plotArea><cx:plotAreaRegion>{''.join(series_parts)}</cx:plotAreaRegion>"
        # one category only (one box per series): no category tick labels (Excel would print "1")
        '<cx:axis id="0"><cx:catScaling gapWidth="0.5"/></cx:axis>'
        '<cx:axis id="1"><cx:valScaling/><cx:title>'
        f"{_rich_text(chart.axis_title)}</cx:title><cx:majorGridlines/><cx:tickLabels/></cx:axis>"
        f"</cx:plotArea>{legend}</cx:chart></cx:chartSpace>"
    )


def _anchor_xml(anchor: tuple[int, int, int, int], shape_id: int, rid: str) -> str:
    c0, r0, c1, r1 = anchor
    return (
        "<xdr:twoCellAnchor>"
        f"<xdr:from><xdr:col>{c0}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{r0}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>"
        f"<xdr:to><xdr:col>{c1}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{r1}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>"
        '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        '<mc:Choice xmlns:cx1="http://schemas.microsoft.com/office/drawing/2015/9/8/chartex" Requires="cx1">'
        '<xdr:graphicFrame macro=""><xdr:nvGraphicFramePr>'
        f'<xdr:cNvPr id="{shape_id}" name="Graf {shape_id - 1}"/><xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr>'
        '<xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/drawing/2014/chartex">'
        '<cx:chart xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex" '
        f'xmlns:r="{NS_R}" r:id="{rid}"/></a:graphicData></a:graphic></xdr:graphicFrame></mc:Choice>'
        '<mc:Fallback><xdr:sp macro="" textlink=""><xdr:nvSpPr><xdr:cNvPr id="0" name=""/>'
        '<xdr:cNvSpPr><a:spLocks noTextEdit="1"/></xdr:cNvSpPr></xdr:nvSpPr><xdr:spPr>'
        '<a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        '<a:solidFill><a:prstClr val="white"/></a:solidFill><a:ln w="1"><a:solidFill><a:prstClr val="green"/></a:solidFill></a:ln>'
        '</xdr:spPr><xdr:txBody><a:bodyPr vertOverflow="clip" horzOverflow="clip"/><a:lstStyle/>'
        f'<a:p><a:r><a:rPr sz="1100"/><a:t>{escape(FALLBACK_TEXT)}</a:t></a:r></a:p></xdr:txBody></xdr:sp>'
        "</mc:Fallback></mc:AlternateContent><xdr:clientData/></xdr:twoCellAnchor>"
    )


def drawing_xml(anchors: list[tuple[tuple[int, int, int, int], str]]) -> str:
    body = "".join(_anchor_xml(a, i + 2, rid) for i, (a, rid) in enumerate(anchors))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">{body}</xdr:wsDr>'
    )


def _chart_rels_xml(k: int) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<Relationships xmlns="{NS_PKG_REL}">'
        f'<Relationship Id="rId2" Type="{REL_CHART_COLORS}" Target="colors{k}.xml"/>'
        f'<Relationship Id="rId1" Type="{REL_CHART_STYLE}" Target="style{k}.xml"/>'
        "</Relationships>"
    )


# --------------------------------------------------------------------------------------------
# package surgery


def _sheet_parts(files: dict[str, bytes]) -> dict[str, str]:
    """Sheet name -> zip path of its worksheet part."""
    wb = etree.fromstring(files["xl/workbook.xml"])
    rels = etree.fromstring(files["xl/_rels/workbook.xml.rels"])
    targets = {el.get("Id"): el.get("Target") for el in rels}
    out = {}
    sheets = wb.find(_q("sheets"))
    for sh in sheets if sheets is not None else []:
        rid = sh.get(_q("id", NS_R))
        if rid in targets:
            out[sh.get("name")] = _resolve_target("xl/workbook.xml", targets[rid])
    return out


def _add_defined_names(wb_xml: bytes, names: list[tuple[str, str]]) -> bytes:
    root = etree.fromstring(wb_xml)
    dn_el = root.find(_q("definedNames"))
    if dn_el is None:
        dn_el = etree.Element(_q("definedNames"))
        pos = 0
        for i, child in enumerate(root):
            if isinstance(child.tag, str) and _local(child) in _BEFORE_DEFINED_NAMES:
                pos = i + 1
        root.insert(pos, dn_el)
    for name, ref in names:
        el = etree.SubElement(dn_el, _q("definedName"), name=name, hidden="1")
        el.text = ref
    # Excel keeps them sorted by name; not required, but keeps the file looking native
    dn_el[:] = sorted(dn_el, key=lambda e: ((e.get("name") or "").lower(), e.get("localSheetId") or ""))
    return _to_bytes(root)


def _insert_drawing_el(sheet_xml: bytes, rid: str) -> bytes:
    root = etree.fromstring(sheet_xml)
    if root.find(_q("drawing")) is not None:
        raise ValueError("the worksheet already has a <drawing>; refusing to add another one")
    el = etree.Element(_q("drawing"), nsmap={"r": NS_R})
    el.set(_q("id", NS_R), rid)
    for i, child in enumerate(root):
        if isinstance(child.tag, str) and _local(child) in _AFTER_DRAWING:
            root.insert(i, el)
            break
    else:
        root.append(el)
    return _to_bytes(root)


def _add_overrides(ct_xml: bytes, overrides: list[tuple[str, str]]) -> bytes:
    root = etree.fromstring(ct_xml)
    existing = {el.get("PartName") for el in root if _local(el) == "Override"}
    for part, ctype in overrides:
        name = "/" + part.lstrip("/")
        if name in existing:
            continue
        etree.SubElement(root, _q("Override", NS_CT), PartName=name, ContentType=ctype)
    return _to_bytes(root)


def inject_chartex(xlsx: bytes, charts: Sequence[BoxChart]) -> bytes:
    """Return a copy of the .xlsx package with the given box & whisker charts added."""
    charts = [c for c in charts if c.series]
    if not charts:
        return xlsx
    with zipfile.ZipFile(io.BytesIO(xlsx)) as zin:
        order = zin.namelist()
        files = {n: zin.read(n) for n in order}
        infos = {n: zin.getinfo(n) for n in order}

    sheet_parts = _sheet_parts(files)
    style_xml = (TEMPLATES / "chartex_style.xml").read_bytes()
    colors_xml = (TEMPLATES / "chartex_colors.xml").read_bytes()

    existing_dn = {
        el.get("name")
        for el in etree.fromstring(files["xl/workbook.xml"]).iter(_q("definedName"))
    }
    used_idx = [
        int(m.group(1)) for n in existing_dn if n and (m := re.fullmatch(r"_xlchart\.v1\.(\d+)", n))
    ]
    next_dn = max(used_idx) + 1 if used_idx else 0
    new_names: list[tuple[str, str]] = []
    overrides: list[tuple[str, str]] = []

    by_sheet: dict[str, list[BoxChart]] = {}
    for chart in charts:
        if chart.sheet_name not in sheet_parts:
            raise KeyError(f"sheet {chart.sheet_name!r} not found in workbook")
        by_sheet.setdefault(chart.sheet_name, []).append(chart)

    for sheet_name, sheet_charts in by_sheet.items():
        sheet_part = sheet_parts[sheet_name]
        n = _next_free(set(files), "xl/drawings/drawing{}.xml")
        drawing_part = f"xl/drawings/drawing{n}.xml"
        drawing_rels = _new_rels_root()
        anchors = []
        for chart in sheet_charts:
            k = _next_free(set(files), "xl/charts/chartEx{}.xml")
            while f"xl/charts/style{k}.xml" in files or f"xl/charts/colors{k}.xml" in files:
                k += 1
            names = []
            for s in (BoxSeries(*s) for s in chart.series):
                name_dn = f"_xlchart.v1.{next_dn}"
                values_dn = f"_xlchart.v1.{next_dn + 1}"
                next_dn += 2
                new_names.append((name_dn, _full_ref(s.name_ref, sheet_name)))
                new_names.append((values_dn, _full_ref(s.values_ref, sheet_name)))
                names.append((name_dn, values_dn))
            chart_part = f"xl/charts/chartEx{k}.xml"
            files[chart_part] = chartex_xml(chart, names).encode("utf-8")
            files[f"xl/charts/style{k}.xml"] = style_xml
            files[f"xl/charts/colors{k}.xml"] = colors_xml
            files[_rels_path(chart_part)] = _chart_rels_xml(k).encode("utf-8")
            overrides += [
                (chart_part, CT_CHARTEX),
                (f"xl/charts/style{k}.xml", CT_CHART_STYLE),
                (f"xl/charts/colors{k}.xml", CT_CHART_COLORS),
            ]
            rid = _add_rel(drawing_rels, REL_CHARTEX, f"../charts/chartEx{k}.xml")
            anchors.append((tuple(chart.anchor), rid))
        files[drawing_part] = drawing_xml(anchors).encode("utf-8")
        files[_rels_path(drawing_part)] = _to_bytes(drawing_rels)
        overrides.append((drawing_part, CT_DRAWING))

        # sheet -> drawing relationship and <drawing r:id> element
        sheet_rels_path = _rels_path(sheet_part)
        sheet_rels = (
            etree.fromstring(files[sheet_rels_path]) if sheet_rels_path in files else _new_rels_root()
        )
        if any(el.get("Type") == REL_DRAWING for el in sheet_rels):
            raise ValueError(f"sheet {sheet_name!r} already has a drawing relationship")
        target = posixpath.relpath(drawing_part, posixpath.dirname(sheet_part))
        sheet_rid = _add_rel(sheet_rels, REL_DRAWING, target)
        files[sheet_rels_path] = _to_bytes(sheet_rels)
        files[sheet_part] = _insert_drawing_el(files[sheet_part], sheet_rid)

    files["xl/workbook.xml"] = _add_defined_names(files["xl/workbook.xml"], new_names)
    files["[Content_Types].xml"] = _add_overrides(files["[Content_Types].xml"], overrides)

    out = io.BytesIO()
    names_out = ["[Content_Types].xml"] + [n for n in order if n != "[Content_Types].xml"]
    names_out += [n for n in files if n not in names_out]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in names_out:
            info = infos.get(name)
            if info is not None:
                zi = zipfile.ZipInfo(name, date_time=info.date_time)
            else:
                zi = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(zi, files[name])
    return out.getvalue()
