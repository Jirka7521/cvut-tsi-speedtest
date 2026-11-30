"""Row/column positions of the `Parametry_pripojky` sheet (pure arithmetic, no openpyxl).

Sheet layout (1-based rows, letters = columns; N = days, S = slots):

    1        title (A1:L1)
    2-9      form header like the template (name, provider, technology, advertised and
             "běžně dostupná" speeds, netmeter URL)
    10       generation time, measurement period, test counts
    12-20    "Vyhodnocení" (A:C labels, D=Dw, E=Up, F=RTT) and "Hodnocení NGA" (H:I labels,
             J = from means, K = from 5th percentiles)
    22-24    notes (percentile, NGA definition, scheduled-only)
    26-31    colour legend and the "Ostatní provoz" explanation
    33       "Naměřené parametry internetové přípojky"
    34...    three stacked metric blocks (Dw, Up, RTT), each:
               title        block title (B..Ø column merged)
               title + 1    weekday abbreviations above the dates
               title + 2    header: B "Měření", C "Čas", D.. dates, then "Ø slot"
               title + 3    S slot rows
               ...          "Průměr" row
               ...          legend line ("šedá buňka = test selhal ...")
               ...          16 rows reserved for the box-plot chart (only when charts are on)
             one empty row between blocks.

Day columns start at D; with zero days one empty placeholder column keeps every formula valid.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from openpyxl.utils import get_column_letter

SHEET_MAIN = "Parametry_pripojky"
SHEET_LOG = "Log"

# block order on the sheet: metric key (speedtest.stats.METRICS) -> titles
METRIC_ORDER: tuple[str, ...] = ("download", "upload", "ping")
BLOCK_TITLES: dict[str, str] = {
    "download": "Směr downstream – Dw [Mb/s]",
    "upload": "Směr upstream – Up [Mb/s]",
    "ping": "Doba odezvy – RTT [ms]",
}
SHORT_LABELS: dict[str, str] = {"download": "Dw [Mb/s]", "upload": "Up [Mb/s]", "ping": "RTT [ms]"}
CHART_TITLES: dict[str, str] = {
    "download": "Směr downstream – rozložení po dnech",
    "upload": "Směr upstream – rozložení po dnech",
    "ping": "Doba odezvy (RTT) – rozložení po dnech",
}
AXIS_TITLES: dict[str, str] = {"download": "Dw [Mbit/s]", "upload": "Up [Mbit/s]", "ping": "RTT [ms]"}

FIRST_DAY_COL = 4  # D
LABEL_COL = 2  # B ("č. 1")
TIME_COL = 3  # C ("00:55")
DAY_COL_WIDTH = 11.0
CHART_ROWS = 16
NOTE_LAST_COL = 16  # P: long notes are merged A..P / C..P (see build.py)

# header / evaluation area (fixed rows)
ROW_TITLE = 1
ROW_INFO = 10
ROW_EVAL_TITLE = 12
ROW_EVAL_HEADER = 13
EVAL_STATS: tuple[tuple[str, str], ...] = (
    ("count", "Počet měření"),
    ("mean", "Průměr"),
    ("median", "Medián"),
    ("min", "Minimum"),
    ("max", "Maximum"),
    ("p5", "5. percentil"),
    ("p95", "95. percentil"),
)
ROW_EVAL_FIRST = ROW_EVAL_HEADER + 1  # 14
EVAL_COLS: dict[str, int] = {"download": 4, "upload": 5, "ping": 6}  # D, E, F
NGA_LABEL_COL = 8  # H (merged H:I)
NGA_MEAN_COL = 10  # J
NGA_P5_COL = 11  # K
NGA_ROWS: tuple[tuple[str, str], ...] = (
    ("category", "Kategorie NGA"),
    ("ratio", "Poměr Up/Dw"),
    ("ratio_ok", "Up ≥ Dw/3"),
)
ROW_NOTES = ROW_EVAL_FIRST + len(EVAL_STATS) + 1  # 22
ROW_LEGEND = ROW_NOTES + 4  # 26
ROW_MEASURED_TITLE = ROW_LEGEND + 8  # 34 (7 legend lines + a gap)
ROW_FIRST_BLOCK = ROW_MEASURED_TITLE + 1  # 35


def col(c: int) -> str:
    return get_column_letter(c)


def eval_row(stat: str) -> int:
    return ROW_EVAL_FIRST + [k for k, _ in EVAL_STATS].index(stat)


def nga_row(key: str) -> int:
    return ROW_EVAL_FIRST + [k for k, _ in NGA_ROWS].index(key)


def chart_width_cols(n_days: int) -> int:
    return max(8, min(n_days + 3, 20))


@dataclass(frozen=True)
class BlockLayout:
    metric: str
    title: str
    title_row: int
    weekday_row: int
    header_row: int
    first_row: int  # first slot row
    last_row: int  # last slot row
    avg_row: int  # "Průměr"
    legend_row: int
    chart_first_row: int | None  # 1-based, inclusive (None = no chart space reserved)
    chart_last_row: int | None
    end_row: int  # last row used by the block (incl. chart space)


@dataclass(frozen=True)
class SheetLayout:
    n_days: int
    n_slots: int
    with_charts: bool
    blocks: list[BlockLayout] = field(default_factory=list)

    @property
    def n_day_cols(self) -> int:
        return max(1, self.n_days)

    @property
    def first_day_col(self) -> int:
        return FIRST_DAY_COL

    @property
    def last_day_col(self) -> int:
        return FIRST_DAY_COL + self.n_day_cols - 1

    @property
    def avg_col(self) -> int:
        return self.last_day_col + 1

    @property
    def last_col(self) -> int:
        """Rightmost column the sheet uses (at least L like the template)."""
        return max(self.avg_col, 12)

    def day_col(self, i: int) -> int:
        return FIRST_DAY_COL + i

    def block(self, metric: str) -> BlockLayout:
        for b in self.blocks:
            if b.metric == metric:
                return b
        raise KeyError(metric)

    def value_range(self, metric: str, absolute: bool = False) -> str:
        """All day x slot value cells of a block, e.g. "D37:Q48"."""
        b = self.block(metric)
        d = "$" if absolute else ""
        return (
            f"{d}{col(self.first_day_col)}{d}{b.first_row}:"
            f"{d}{col(self.last_day_col)}{d}{b.last_row}"
        )

    def day_value_range(self, metric: str, i: int) -> str:
        """Absolute range of day `i` (0-based) inside a block, e.g. "$E$37:$E$48"."""
        b = self.block(metric)
        c = col(self.day_col(i))
        return f"${c}${b.first_row}:${c}${b.last_row}"

    def day_header_cell(self, metric: str, i: int) -> str:
        b = self.block(metric)
        return f"${col(self.day_col(i))}${b.header_row}"

    def chart_anchor(self, metric: str) -> tuple[int, int, int, int] | None:
        """Zero-based (col0, row0, col1, row1) like xdr:from/xdr:to; the chart starts at column D
        (right of the frozen A:C, so it scrolls as a whole)."""
        b = self.block(metric)
        if b.chart_first_row is None or b.chart_last_row is None:
            return None
        col0 = FIRST_DAY_COL - 1
        return (col0, b.chart_first_row - 1, col0 + chart_width_cols(self.n_days), b.chart_last_row)


def compute_layout(n_days: int, n_slots: int, with_charts: bool) -> SheetLayout:
    n_slots = max(1, n_slots)
    blocks: list[BlockLayout] = []
    r = ROW_FIRST_BLOCK
    for metric in METRIC_ORDER:
        title_row = r
        weekday_row = r + 1
        header_row = r + 2
        first_row = r + 3
        last_row = first_row + n_slots - 1
        avg_row = last_row + 1
        legend_row = avg_row + 1
        if with_charts:
            chart_first = legend_row + 2
            chart_last = chart_first + CHART_ROWS - 1
            end = chart_last
        else:
            chart_first = chart_last = None
            end = legend_row
        blocks.append(
            BlockLayout(
                metric=metric,
                title=BLOCK_TITLES[metric],
                title_row=title_row,
                weekday_row=weekday_row,
                header_row=header_row,
                first_row=first_row,
                last_row=last_row,
                avg_row=avg_row,
                legend_row=legend_row,
                chart_first_row=chart_first,
                chart_last_row=chart_last,
                end_row=end,
            )
        )
        r = end + 2
    return SheetLayout(n_days=n_days, n_slots=n_slots, with_charts=with_charts, blocks=blocks)
