"""Parser for legacy ``.xls`` factory test reports (yarn strength tests).

This module holds the reusable logic behind ``python -m rfq_copilot.report_lookup`` (and the
later database import and local UI): reading one report, finding its specification columns
and returning the measurements of one specification with their source cells. It makes no
model calls and writes nothing.

Data handling (see ``AGENTS.md``): test reports live under
``rfq_copilot.config.get_test_reports_dir()`` and are never committed. This module never
touches the ``sales`` directory. Error messages never contain the private path.

Layout
------
Only the sheet named ``总`` is read; any other sheet is left unparsed. Nothing is read from a
fixed cell address. Cells are found by their labels:

* Header fields, above the measurement table: ``产品名称`` (product), ``规格型号``
  (specification), ``颜色`` (colour), ``批号`` (lot) and ``检测日期`` (test date). A label may
  be followed by a translation and a colon. The values are the filled cells to the right of
  the label, up to the next label on that row; text after a colon inside the label cell
  counts as a value too.
* Each filled cell to the right of ``规格型号`` is one **specification column**. A report
  can hold several specifications side by side; a result belongs to the specification whose
  cell is in the same column.
* Measurement rows, below the header: the metric label is in a cell left of the first
  specification column, the unit is in the next filled cell before that column (or, if
  there is none, in brackets inside the label).

In the one verified layout these are rows 3 to 5 for the header, row 6 onwards for the
measurements, column B for the labels, C for the units and D onwards for the results.

Metrics
-------
Three metrics are extracted (:class:`Metric`). A row needs both the label and the unit:

* breaking force: ``断裂强力`` with unit ``cN``
* breaking tenacity: ``断裂强度`` with unit ``cN/tex``
* elongation at break: ``断裂伸长率`` (or ``断裂伸长``) with unit ``%``

The Chinese term decides. The English terms ``breaking force``, ``tenacity`` and
``elongation`` are only used for a label with no Chinese term. Rows that look similar but
are something else are listed in :attr:`ParsedReport.skipped_rows` and never extracted:
elongation in ``mm``, coefficients of variation (``CV``, ``变异系数``, ``不匀``), minimum,
maximum and deviation rows, and rows whose unit is missing or not the expected one. No unit
is converted.

What is never guessed
---------------------
* Product, colour, specification, lot and date are returned as the text found in the cell.
  Nothing is derived from them: no fibre composition, no test standard, no product type and
  no year for a date written without one.
* An empty or non-numeric result cell stays unknown (:class:`ValueStatus`). A number
  written as text is read only if it is plain digits with an optional decimal point.
* A value is reported in the unit of its row. A result cell with a percent number format
  stores a fraction (``5.2%`` is stored as ``0.052``): in a row whose unit is ``%`` the
  displayed percentage is reported, with a warning; in any other row the cell stays
  unknown. Text such as ``5.2%`` is treated the same way.
* A date written as text is returned as written. A date stored as an Excel date cell is
  rendered from the stored value (:attr:`FieldValue.from_excel_date`): ``YYYY-MM-DD``, or
  ``MM-DD`` when the cell's number format shows no year. Excel fills in the year of entry
  when a date is typed without one, so that year is not part of the report; it is only
  mentioned in a warning.
* A lot (or colour, or date) is tied to a specification only when every specification
  column has its own cell on that row. Otherwise the whole raw text is returned for every
  specification, and for lots :attr:`SpecResult.lot_ambiguous` is set when the report holds
  more than one specification.
* Numbers in a measurement row under a column with no specification are reported in
  :attr:`ParsedReport.warnings` and attributed to no specification.

Specification queries
---------------------
``30S/3`` is parsed by :func:`rfq_copilot.units.parse_yarn_count` and compared with the
yarn counts each specification cell states (:func:`spec_yarn_counts`, as
:class:`rfq_copilot.units.YarnCount`: count and ply). Count and ply must both be equal, so
``30S/2`` and ``130S/3`` do not match ``30S/3``. A cell or a query that holds no marked yarn
count is compared as text instead (width, letter case and spaces ignored).

Specification headers
---------------------
:func:`spec_yarn_counts` reads a header with
:func:`rfq_copilot.sales_history.extract_yarn_counts` (a pure text helper; no sales file is
involved), after one step that only report headers get:

* A **compact header** writes the ply directly after the ``S`` marker, with no slash:
  ``40S2``. It is read as ``40S/2`` (the same as ``Ne 40/2``) when the ply is one digit from
  1 to 9 and nothing after it makes it part of something else. ``40S3`` is ``40S/3``, a
  different specification.
* Any other number glued to the ``S`` marker (``40S20``, ``40S2.5``, ``40S2x3``, ``40S2/3``,
  ``40S2-3``, ``40S2m``) states no yarn count: it is neither a single ``40S`` nor a ply that
  can be told.
* Everything else is unchanged: a bare ``40/2`` is ambiguous and states no count, trade
  shorthand such as ``402`` is not guessed at, and another count system (``Tex 40``,
  ``Nm 40/2``) is never matched to a cotton count.

The header text and its cell are kept as written (:attr:`SpecColumn.text`,
:attr:`SpecColumn.cell`); only the comparison uses the count that was read.
"""

from __future__ import annotations

import datetime as dt
import io
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import xlrd

from rfq_copilot.config import get_test_reports_dir
from rfq_copilot.sales_history import extract_yarn_counts
from rfq_copilot.units import UnitError, YarnCount, parse_yarn_count

__all__ = [
    "REPORT_SHEET",
    "HEADER_LABELS",
    "EXPECTED_UNITS",
    "Metric",
    "ValueStatus",
    "ReportError",
    "ReportFileError",
    "LayoutError",
    "SpecNotFoundError",
    "CellRef",
    "FieldValue",
    "SpecColumn",
    "MetricRow",
    "SkippedRow",
    "Measurement",
    "SpecResult",
    "ParsedReport",
    "spec_yarn_counts",
    "resolve_report",
    "read_report",
    "lookup",
]

REPORT_SHEET = "总"

#: Header field name -> the Chinese label that introduces it.
HEADER_LABELS: dict[str, str] = {
    "product": "产品名称",
    "spec": "规格型号",
    "color": "颜色",
    "lot": "批号",
    "test_date": "检测日期",
}


class Metric(StrEnum):
    BREAKING_FORCE = "breaking_force"
    BREAKING_TENACITY = "breaking_tenacity"
    ELONGATION_AT_BREAK = "elongation_at_break"


#: The unit a row must carry to be extracted as that metric. Nothing is converted.
EXPECTED_UNITS: dict[Metric, str] = {
    Metric.BREAKING_FORCE: "cN",
    Metric.BREAKING_TENACITY: "cN/tex",
    Metric.ELONGATION_AT_BREAK: "%",
}


class ValueStatus(StrEnum):
    """Why a measurement does or does not have a value."""

    OK = "ok"
    #: The result cell is empty.
    EMPTY = "empty"
    #: The result cell holds something that is not a number (``/``, text, an error, a date).
    NOT_NUMERIC = "not_numeric"
    #: The sheet has no row for this metric.
    NO_ROW = "no_row"


# ---------------------------------------------------------------------------- errors


class ReportError(Exception):
    """Base class. Messages never contain the private path."""


class ReportFileError(ReportError):
    """The report is missing, outside the test-reports directory, or not a readable .xls."""


class LayoutError(ReportError):
    """The workbook does not have the sheet or the labels this parser relies on."""


class SpecNotFoundError(ReportError):
    """No specification column matches the query.

    ``available`` holds the specification columns the report does have.
    """

    def __init__(self, query: str, available: Iterable[SpecColumn]) -> None:
        self.query = query
        self.available = tuple(available)
        found = ", ".join(f"{_one_line(s.text)} [{s.cell}]" for s in self.available)
        super().__init__(
            f"specification {_one_line(query)} is not in this report. "
            f"Specifications found: {found}."
        )

    def __reduce__(self) -> tuple[object, ...]:
        return (type(self), (self.query, self.available))


# ---------------------------------------------------------------------------- model


def _column_letters(column: int) -> str:
    letters = ""
    while column > 0:
        column, remainder = divmod(column - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


@dataclass(frozen=True)
class CellRef:
    """A cell of the report. ``row`` and ``column`` are 1-based, as in Excel."""

    sheet: str
    row: int
    column: int

    @property
    def column_letters(self) -> str:
        return _column_letters(self.column)

    @property
    def address(self) -> str:
        """``"D7"``."""
        return f"{self.column_letters}{self.row}"

    def __str__(self) -> str:
        return f"{self.sheet}!{self.address}"


@dataclass(frozen=True)
class FieldValue:
    """The text of one header cell, as found (only surrounding whitespace is removed)."""

    text: str
    cell: CellRef
    #: True when the cell is an Excel date, so ``text`` was rendered from the stored date:
    #: ``YYYY-MM-DD``, or ``MM-DD`` when the cell's number format shows no year.
    from_excel_date: bool = False


@dataclass(frozen=True)
class SpecColumn:
    """One specification of the report and the column that holds its results."""

    text: str
    cell: CellRef
    #: Marked yarn counts read out of ``text``. Empty when the text has none.
    yarn_counts: frozenset[YarnCount]

    @property
    def column(self) -> int:
        return self.cell.column


@dataclass(frozen=True)
class MetricRow:
    """A measurement row that is extracted."""

    metric: Metric
    label: str
    label_cell: CellRef
    #: The unit as written in the sheet.
    unit: str
    #: ``None`` when the unit was read from brackets inside the label.
    unit_cell: CellRef | None

    @property
    def row(self) -> int:
        return self.label_cell.row


@dataclass(frozen=True)
class SkippedRow:
    """A row that resembles one of the metrics but is not extracted, with the reason."""

    label: str
    label_cell: CellRef
    unit: str | None
    reason: str


@dataclass(frozen=True)
class Measurement:
    """One metric of one specification column.

    ``value`` is ``None`` unless ``status`` is :attr:`ValueStatus.OK`. ``cell`` is the result
    cell (``None`` only for :attr:`ValueStatus.NO_ROW`). ``value`` is in ``unit``. ``raw_text``
    is the displayed percentage of a percent-formatted cell (``"5.2%"``), what a non-numeric
    cell holds, or the text a numeric value was read from.
    """

    metric: Metric
    status: ValueStatus
    value: float | None = None
    raw_text: str | None = None
    unit: str | None = None
    cell: CellRef | None = None
    label: str | None = None
    label_cell: CellRef | None = None


@dataclass(frozen=True)
class SpecResult:
    """Everything the report says about one specification column."""

    spec: SpecColumn
    product: tuple[FieldValue, ...]
    color: tuple[FieldValue, ...]
    lot: tuple[FieldValue, ...]
    test_date: tuple[FieldValue, ...]
    #: True when the report has several specifications and the lot text is not split by
    #: specification column. ``lot`` then holds the raw text of the whole lot row.
    lot_ambiguous: bool
    #: In :class:`Metric` order. A metric with several rows has one entry per row.
    measurements: tuple[Measurement, ...]

    @property
    def unknown_metrics(self) -> tuple[Metric, ...]:
        """Metrics with no usable value, or with more than one candidate row."""
        unknown = []
        for metric in Metric:
            found = [m for m in self.measurements if m.metric is metric]
            if len(found) != 1 or found[0].status is not ValueStatus.OK:
                unknown.append(metric)
        return tuple(unknown)


@dataclass(frozen=True, eq=False)
class ParsedReport:
    """One parsed report sheet. Build it with :func:`read_report`."""

    sheet: str
    specs: tuple[SpecColumn, ...]
    product: tuple[FieldValue, ...]
    color: tuple[FieldValue, ...]
    lot: tuple[FieldValue, ...]
    test_date: tuple[FieldValue, ...]
    metric_rows: tuple[MetricRow, ...]
    skipped_rows: tuple[SkippedRow, ...]
    #: Things a person should check: duplicated labels, unattributed numbers, odd cells.
    warnings: tuple[str, ...]
    #: Result cells by (row, column): status, value, raw text. Only the cells that are needed.
    _cells: dict[tuple[int, int], tuple[ValueStatus, float | None, str | None]] = field(repr=False)

    def find_specs(self, query: str) -> tuple[SpecColumn, ...]:
        """Return the specification columns that match ``query`` (see the module docstring).

        Raises:
            SpecNotFoundError: no column matches.
        """
        wanted_text = _compact(query)
        wanted_count: YarnCount | None
        try:
            wanted_count = parse_yarn_count(unicodedata.normalize("NFKC", query).strip())
        except UnitError:
            # Not in the strict format: fall back to the count read out of the text, if the
            # text holds exactly one. Otherwise only the text comparison applies.
            counts = spec_yarn_counts(query)
            wanted_count = next(iter(counts)) if len(counts) == 1 else None
        matches = tuple(
            spec
            for spec in self.specs
            if (wanted_count is not None and wanted_count in spec.yarn_counts)
            or (wanted_text and _compact(spec.text) == wanted_text)
        )
        if not matches:
            raise SpecNotFoundError(query, self.specs)
        return matches

    def _field_for(
        self, values: tuple[FieldValue, ...], spec: SpecColumn
    ) -> tuple[bool, tuple[FieldValue, ...]]:
        """Return (tied to this column, values). Tied only if every spec column has a cell."""
        columns = [value.cell.column for value in values]
        if values and sorted(columns) == sorted(s.column for s in self.specs):
            return True, tuple(v for v in values if v.cell.column == spec.column)
        return False, values

    def result_for(self, spec: SpecColumn) -> SpecResult:
        """Collect the header fields and the measurements of one specification column."""
        lot_tied, lot = self._field_for(self.lot, spec)
        measurements: list[Measurement] = []
        for metric in Metric:
            rows = [row for row in self.metric_rows if row.metric is metric]
            if not rows:
                measurements.append(Measurement(metric=metric, status=ValueStatus.NO_ROW))
            for row in rows:
                status, value, raw_text = self._cells[(row.row, spec.column)]
                measurements.append(
                    Measurement(
                        metric=metric,
                        status=status,
                        value=value,
                        raw_text=raw_text,
                        unit=row.unit,
                        cell=CellRef(self.sheet, row.row, spec.column),
                        label=row.label,
                        label_cell=row.label_cell,
                    )
                )
        return SpecResult(
            spec=spec,
            product=self._field_for(self.product, spec)[1],
            color=self._field_for(self.color, spec)[1],
            lot=lot,
            test_date=self._field_for(self.test_date, spec)[1],
            lot_ambiguous=bool(lot) and not lot_tied and len(self.specs) > 1,
            measurements=tuple(measurements),
        )

    def select(self, query: str) -> tuple[SpecResult, ...]:
        """Return one :class:`SpecResult` per specification column that matches ``query``.

        Raises:
            SpecNotFoundError: no column matches.
        """
        return tuple(self.result_for(spec) for spec in self.find_specs(query))


# ---------------------------------------------------------------------------- text helpers


def _nfkc(value: str) -> str:
    return unicodedata.normalize("NFKC", value)


def _compact(value: str) -> str:
    """NFKC-normalised, case-folded text with all whitespace removed (for comparisons)."""
    return "".join(_nfkc(value).casefold().split())


def _one_line(value: str) -> str:
    """``value`` with every run of whitespace (line breaks included) as one space."""
    return " ".join(value.split())


def _number_text(value: float) -> str:
    """A stored number as text. Excel keeps 15 significant digits; ``2468.0`` gives 2468."""
    return format(value, ".15g")


# A count whose "S" marker is directly followed by a number: "40S2", "Ne 40S2", "40'S2".
# The count must not be glued to a preceding digit or dot, as in extract_yarn_counts.
_GLUED_NUMBER = re.compile(
    r"""
    (?P<ne>(?<![0-9a-z.])ne\s*)?
    (?<![0-9.])(?P<count>\d+(?:\.\d+)?)\s*['’]?\s*s
    (?P<glued>\d+(?:\.\d+)?)
    """,
    re.VERBOSE,
)
# What must not follow a compact ply: a letter ("40S2m"), or a sign that ties the digit to
# another number ("40S2/3", "40S2x3", "40S2-3").
_NOT_A_COMPACT_PLY = re.compile(r"[a-z]|\s*[-~/*x×]\s*\d")


def _expand_compact_ply(match: re.Match[str]) -> str:
    """Rewrite an unambiguous ``40s2`` as ``40s/2``. Any other glued number is blanked."""
    glued = match.group("glued")
    one_digit_ply = len(glued) == 1 and glued != "0"
    if one_digit_ply and not _NOT_A_COMPACT_PLY.match(match.string, match.end()):
        return f"{match.group('ne') or ''}{match.group('count')}s/{glued}"
    return " "  # neither a single nor a ply that can be told: no count is read from it


def spec_yarn_counts(text: str) -> frozenset[YarnCount]:
    """The yarn counts a report specification header states (see the module docstring).

    ``"40S/2"``, ``"Ne 40/2"`` and the compact ``"40S2"`` all give ``YarnCount(40, 2)``;
    ``"40S3"`` gives ``YarnCount(40, 3)``. A bare ``"40/2"``, ``"Tex 40"`` and a glued number
    that is not a one-digit ply (``"40S20"``) give nothing.
    """
    normalised = " ".join(_nfkc(text).casefold().split())
    return extract_yarn_counts(_GLUED_NUMBER.sub(_expand_compact_ply, normalised))


# A number written as text in a result cell: digits with an optional decimal point. Anything
# else ("≥2000", "5,2", "1e3", "/") stays unknown and keeps its text.
_PLAIN_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
_COLON = re.compile(r"[:：]")


def _header_field(text: str) -> tuple[str, str] | None:
    """If ``text`` is a header label, return (field name, text after the first colon)."""
    compact = _compact(text)
    for name, label in HEADER_LABELS.items():
        if compact.startswith(label):
            parts = _COLON.split(text, maxsplit=1)
            return name, parts[1].strip() if len(parts) == 2 else ""
    return None


# Parts of an Excel number format that are literal text, not date codes: "quoted text", an
# escaped character, and [bracketed] colour, locale or condition sections.
_FORMAT_LITERALS = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]')


def _format_shows_year(number_format: str) -> bool:
    """Whether an Excel date format displays the year (``y``, or the era year ``e``)."""
    codes = _FORMAT_LITERALS.sub("", number_format).split(";")[0]
    return re.search(r"[ye]", codes, re.IGNORECASE) is not None


def _format_is_percent(number_format: str) -> bool:
    """Whether an Excel number format displays the stored value multiplied by 100 with ``%``."""
    return "%" in _FORMAT_LITERALS.sub("", number_format).split(";")[0]


# Unit spellings after _compact(), with surrounding brackets removed.
_UNITS = {"cn": "cN", "cn/tex": "cN/tex", "%": "%", "mm": "mm"}
_BRACKETS = "()[]{}【】"
_BRACKETED = re.compile(r"[(\[【]([^()\[\]【】]*)[)\]】]")


def _canonical_unit(text: str) -> str | None:
    return _UNITS.get(_compact(text).strip(_BRACKETS))


def _unit_in_label(label: str) -> str | None:
    """The unit written in brackets inside a label, if the label names exactly one."""
    found = [m.group(1).strip() for m in _BRACKETED.finditer(_nfkc(label)) if m.group(1).strip()]
    if len(found) == 1:
        return found[0]
    canonical = {_canonical_unit(text) for text in found}
    if found and len(canonical) == 1 and None not in canonical:
        return found[0]  # the same unit after the Chinese and after the English label
    return None


# Latin terms must stand alone ("CV%", "强力CV", "Min."), so "min" inside "nominal" is no match.
_CV = re.compile(r"(?<![a-z])cv(?![a-z])|变异系数|不匀")
_QUALIFIER = re.compile(
    r"(?<![a-z])(?:max|min|maximum|minimum|std|sd|deviation)(?![a-z])|最大|最小|标准差|偏差"
)
_CHINESE_TERMS: tuple[tuple[str, Metric], ...] = (
    ("断裂强力", Metric.BREAKING_FORCE),
    ("断裂强度", Metric.BREAKING_TENACITY),
    ("断裂伸长", Metric.ELONGATION_AT_BREAK),
)
_ENGLISH_TERMS: tuple[tuple[str, Metric], ...] = (
    ("breakingforce", Metric.BREAKING_FORCE),
    ("tenacity", Metric.BREAKING_TENACITY),
    ("elongation", Metric.ELONGATION_AT_BREAK),
)


def _label_metrics(label: str) -> set[Metric]:
    """The metrics a label names. The Chinese terms decide; English is the fallback."""
    compact = _compact(label)
    chinese = {metric for term, metric in _CHINESE_TERMS if term in compact}
    return chinese or {metric for term, metric in _ENGLISH_TERMS if term in compact}


def _classify_row(label: str, unit: str | None) -> tuple[Metric | None, str | None]:
    """Return (metric, None) for a row to extract, (None, reason) for a look-alike row.

    ``(None, None)`` means the label is unrelated to the three metrics.
    """
    metrics = _label_metrics(label)
    if not metrics:
        return None, None
    if len(metrics) > 1:
        return None, "the label names more than one metric"
    metric = next(iter(metrics))
    combined = _nfkc(f"{label} {unit or ''}").casefold()
    if _CV.search(combined):
        return None, "coefficient of variation, not the measurement itself"
    if _QUALIFIER.search(combined):
        return None, "minimum, maximum or deviation row, not the measurement itself"
    expected = EXPECTED_UNITS[metric]
    if unit is None:
        return None, f"no unit found (expected {expected})"
    canonical = _canonical_unit(unit)
    if canonical == expected:
        return metric, None
    if metric is Metric.ELONGATION_AT_BREAK and canonical == "mm":
        return None, "elongation in mm, not elongation at break in %"
    return None, f"unit is {_one_line(unit)}, expected {expected}"


# ---------------------------------------------------------------------------- sheet access


class _Sheet:
    """Typed access to an xlrd sheet. Rows and columns are 0-based here."""

    def __init__(self, book: xlrd.Book, sheet: xlrd.sheet.Sheet) -> None:
        self._book = book
        self._sheet = sheet
        self.name: str = sheet.name
        self.nrows: int = sheet.nrows
        self.ncols: int = sheet.ncols

    def ref(self, row: int, column: int) -> CellRef:
        return CellRef(self.name, row + 1, column + 1)

    def text(self, row: int, column: int) -> str:
        """The cell as display text, ``""`` if empty. Used for labels and header values."""
        cell_type = self._sheet.cell_type(row, column)
        value = self._sheet.cell_value(row, column)
        if cell_type == xlrd.XL_CELL_TEXT:
            return value.strip()
        if cell_type == xlrd.XL_CELL_NUMBER:
            return _number_text(value)
        if cell_type == xlrd.XL_CELL_DATE:
            return self.date(row, column)[0]
        if cell_type == xlrd.XL_CELL_BOOLEAN:
            return "TRUE" if value else "FALSE"
        if cell_type == xlrd.XL_CELL_ERROR:
            return xlrd.error_text_from_code.get(value, "#ERROR")
        return ""

    def is_date(self, row: int, column: int) -> bool:
        return self._sheet.cell_type(row, column) == xlrd.XL_CELL_DATE

    def _number_format(self, row: int, column: int) -> str | None:
        """The cell's Excel number format, or ``None`` if the workbook does not give it."""
        try:
            xf = self._book.xf_list[self._sheet.cell_xf_index(row, column)]
            return self._book.format_map[xf.format_key].format_str or None
        except (xlrd.XLRDError, AttributeError, IndexError, KeyError, TypeError):
            return None

    def date(self, row: int, column: int) -> tuple[str, str | None]:
        """An Excel date cell as (text, note for the reader or ``None``).

        A date typed without a year is stored by Excel with the year of the day it was typed.
        That year is not part of what the report says, so a cell whose number format shows no
        year is returned as month and day only.
        """
        value = self._sheet.cell_value(row, column)
        try:
            moment = xlrd.xldate_as_datetime(value, self._book.datemode)
        except (xlrd.XLDateError, ValueError, OverflowError):
            return _number_text(value), None
        if value < 1:  # a time of day with no date part
            return moment.time().isoformat(), None
        iso = moment.date().isoformat() if moment.time() == dt.time(0) else moment.isoformat(" ")
        number_format = self._number_format(row, column)
        if number_format is None:
            return iso, (
                "is an Excel date cell whose number format could not be read. The stored "
                "date is shown; Excel may display it differently, for example without the year."
            )
        if _format_shows_year(number_format):
            return iso, None
        return f"{moment.month:02d}-{moment.day:02d}", (
            f"is an Excel date cell that displays no year (number format {number_format}). "
            f"Only month and day are reported. The workbook stores the year {moment.year}, "
            "which Excel fills in by itself when a date is typed without one."
        )

    @property
    def has_number_formats(self) -> bool:
        """False when the workbook was opened without its formatting records."""
        return bool(self._book.formatting_info)

    def is_percent_formatted(self, row: int, column: int) -> bool:
        """Whether a number cell is displayed as a percentage (``0.052`` shown as ``5.2%``)."""
        number_format = self._number_format(row, column)
        return (
            self._sheet.cell_type(row, column) == xlrd.XL_CELL_NUMBER
            and number_format is not None
            and _format_is_percent(number_format)
        )

    def result(
        self, row: int, column: int, *, percent_row: bool
    ) -> tuple[ValueStatus, float | None, str | None]:
        """A result cell as (status, value, raw text). Only real numbers become values.

        The value is in the unit of the row. A percentage (a cell with a percent number
        format, or text such as ``5.2%``) is the displayed number in a row whose unit is
        ``%`` (``percent_row``) and not a value in any other row.
        """
        cell_type = self._sheet.cell_type(row, column)
        value = self._sheet.cell_value(row, column)
        if cell_type == xlrd.XL_CELL_NUMBER:
            if not self.is_percent_formatted(row, column):
                return ValueStatus.OK, float(value), None
            # Excel stores 5.2% as 0.052 and keeps 15 significant digits.
            shown = float(format(value * 100, ".15g"))
            raw = f"{_number_text(shown)}%"
            return (
                (ValueStatus.OK, shown, raw)
                if percent_row
                else (ValueStatus.NOT_NUMERIC, None, raw)
            )
        if cell_type == xlrd.XL_CELL_TEXT:
            raw = value.strip()
            if not raw:
                return ValueStatus.EMPTY, None, None
            plain = _nfkc(raw)
            if percent_row and plain.endswith("%"):
                plain = plain[:-1].rstrip()
            if _PLAIN_NUMBER.fullmatch(plain) is None:
                return ValueStatus.NOT_NUMERIC, None, raw
            return ValueStatus.OK, float(plain), raw
        if cell_type in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return ValueStatus.EMPTY, None, None
        # A date-formatted, boolean or error cell is not a measurement value.
        return ValueStatus.NOT_NUMERIC, None, self.text(row, column)

    def is_number(self, row: int, column: int) -> bool:
        return self._sheet.cell_type(row, column) == xlrd.XL_CELL_NUMBER


# ---------------------------------------------------------------------------- parsing


def _cells_list(cells: Iterable[CellRef]) -> str:
    return ", ".join(str(cell) for cell in cells)


def _row_labels(sheet: _Sheet, row: int) -> Iterator[tuple[int, str, str]]:
    """Yield (column, field name, inline value) for each header label on ``row``."""
    for column in range(sheet.ncols):
        field = _header_field(sheet.text(row, column))
        if field is not None:
            yield column, field[0], field[1]


def _find_spec_row(sheet: _Sheet) -> tuple[int, int]:
    """The (row, column) of the first ``规格型号`` label, scanning rows top to bottom."""
    for row in range(sheet.nrows):
        for column, name, _ in _row_labels(sheet, row):
            if name == "spec":
                return row, column
    raise LayoutError(
        f"sheet {sheet.name} has no cell starting with {HEADER_LABELS['spec']}; "
        "the specification columns cannot be found."
    )


def _metric_rows(
    sheet: _Sheet, first_row: int, first_spec_column: int
) -> tuple[list[MetricRow], list[SkippedRow]]:
    """Classify every row from ``first_row`` on by its label and unit."""
    rows: list[MetricRow] = []
    skipped: list[SkippedRow] = []
    for row in range(first_row, sheet.nrows):
        for column in range(first_spec_column):
            label = sheet.text(row, column)
            if not label or not _label_metrics(label):
                continue
            unit_column = next(
                (c for c in range(column + 1, first_spec_column) if sheet.text(row, c)), None
            )
            unit = sheet.text(row, unit_column) if unit_column is not None else None
            unit_cell = sheet.ref(row, unit_column) if unit_column is not None else None
            if unit is None:
                unit = _unit_in_label(label)
            metric, reason = _classify_row(label, unit)
            if metric is not None and unit is not None:
                rows.append(MetricRow(metric, label, sheet.ref(row, column), unit, unit_cell))
            elif reason is not None:
                skipped.append(SkippedRow(label, sheet.ref(row, column), unit, reason))
            break  # the leftmost metric label decides the row
    return rows, skipped


def _header_fields(
    sheet: _Sheet, rows: Iterable[int], warnings: list[str]
) -> dict[str, list[FieldValue]]:
    """Collect the values of every header label on ``rows``.

    The values of a label are the text after a colon in its own cell and the filled cells to
    its right, up to the next label on the row. Only the first occurrence of a label is used.
    """
    fields: dict[str, list[FieldValue]] = {name: [] for name in HEADER_LABELS}
    label_cells: dict[str, list[CellRef]] = {name: [] for name in HEADER_LABELS}
    for row in rows:
        labels = list(_row_labels(sheet, row))
        for index, (column, name, inline) in enumerate(labels):
            label_cells[name].append(sheet.ref(row, column))
            if len(label_cells[name]) > 1:
                continue
            if inline:
                fields[name].append(FieldValue(inline, sheet.ref(row, column)))
            stop = labels[index + 1][0] if index + 1 < len(labels) else sheet.ncols
            for value_column in range(column + 1, stop):
                text = sheet.text(row, value_column)
                if not text:
                    continue
                cell = sheet.ref(row, value_column)
                is_date = sheet.is_date(row, value_column)
                fields[name].append(FieldValue(text, cell, from_excel_date=is_date))
                note = sheet.date(row, value_column)[1] if is_date else None
                if note:
                    warnings.append(f"{cell} ({HEADER_LABELS[name]}) {note}")
    for name, cells in label_cells.items():
        if len(cells) > 1:
            warnings.append(
                f"label {HEADER_LABELS[name]} appears more than once ({_cells_list(cells)}); "
                f"only {cells[0]} is used."
            )
    return fields


def _parse_sheet(sheet: _Sheet) -> ParsedReport:
    warnings: list[str] = []
    spec_row, spec_label_column = _find_spec_row(sheet)

    # The specification columns come from the specification row alone.
    spec_label = sheet.ref(spec_row, spec_label_column)
    spec_values = _header_fields(sheet, [spec_row], [])["spec"]
    inline_spec = any(value.cell == spec_label for value in spec_values)
    spec_values = [value for value in spec_values if value.cell != spec_label]
    if not spec_values:
        detail = (
            "its value is inside the label cell, so the result columns cannot be told apart."
            if inline_spec
            else "no specification is filled in to its right."
        )
        raise LayoutError(f"label {HEADER_LABELS['spec']} at {spec_label}: {detail}")
    specs = tuple(
        SpecColumn(value.text, value.cell, spec_yarn_counts(value.text)) for value in spec_values
    )
    for spec in specs:
        if len(spec.yarn_counts) > 1:
            warnings.append(
                f"specification cell {spec.cell} names more than one yarn count; its column "
                "cannot be attributed to a single specification."
            )

    first_spec_column = min(spec.column for spec in specs) - 1
    metric_rows, skipped_rows = _metric_rows(sheet, spec_row + 1, first_spec_column)
    for metric in Metric:
        cells = [row.label_cell for row in metric_rows if row.metric is metric]
        if len(cells) > 1:
            warnings.append(
                f"{len(cells)} rows are labelled as {metric.value} ({_cells_list(cells)}); "
                "all of them are reported and none is preferred."
            )

    # Header labels are looked for above the measurement table only.
    table_rows = [row.row for row in metric_rows] or [row.label_cell.row for row in skipped_rows]
    header_end = min(table_rows, default=sheet.nrows + 1) - 1
    fields = _header_fields(sheet, range(header_end), warnings)

    spec_columns = {spec.column - 1 for spec in specs}
    cells: dict[tuple[int, int], tuple[ValueStatus, float | None, str | None]] = {}
    unattributed: dict[int, list[CellRef]] = {}
    for metric_row in metric_rows:
        row = metric_row.row - 1
        described = metric_row.unit_cell or metric_row.label_cell
        percent_row = _canonical_unit(metric_row.unit) == "%"
        percent_cells: list[CellRef] = []
        for column in range(described.column, sheet.ncols):  # right of the label and the unit
            if column in spec_columns:
                cells[(row + 1, column + 1)] = sheet.result(row, column, percent_row=percent_row)
                if sheet.is_percent_formatted(row, column):
                    percent_cells.append(sheet.ref(row, column))
            elif sheet.is_number(row, column):
                unattributed.setdefault(column, []).append(sheet.ref(row, column))
        if percent_cells and percent_row:
            warnings.append(
                f"{_cells_list(percent_cells)}: percent-formatted cells. The percentage Excel "
                "displays is reported (the stored fraction multiplied by 100)."
            )
        elif percent_cells:
            warnings.append(
                f"{_cells_list(percent_cells)}: percent-formatted cells in a row whose unit is "
                f"{_one_line(metric_row.unit)}. They are left unknown."
            )
    if metric_rows and not sheet.has_number_formats:
        warnings.append(
            "the number formats of this workbook could not be read. A result cell that Excel "
            "displays as a percentage would be reported as its stored fraction (5.2% as 0.052)."
        )
    for column in sorted(unattributed):
        warnings.append(
            f"column {_column_letters(column + 1)} holds numbers in measurement rows "
            f"({_cells_list(unattributed[column])}) but has no specification at "
            f"{sheet.ref(spec_row, column)}; they are not attributed to any specification."
        )

    return ParsedReport(
        sheet=sheet.name,
        specs=specs,
        product=tuple(fields["product"]),
        color=tuple(fields["color"]),
        lot=tuple(fields["lot"]),
        test_date=tuple(fields["test_date"]),
        metric_rows=tuple(metric_rows),
        skipped_rows=tuple(skipped_rows),
        warnings=tuple(warnings),
        _cells=cells,
    )


# ---------------------------------------------------------------------------- workbook


def resolve_report(name: str | Path) -> Path:
    """Return the path of report ``name`` inside the configured test-reports directory.

    ``name`` is a file name (or a path) relative to ``get_test_reports_dir()``. The result
    must be an existing ``.xls`` file inside that directory; anything else raises
    :class:`ReportFileError`. ``ConfigError`` from the configuration is passed through.
    """
    reports_dir = get_test_reports_dir()
    try:
        root = reports_dir.resolve()
        path = (reports_dir / name).resolve()
        inside = path.is_relative_to(root)
        is_file = inside and path.is_file()
    except (OSError, RuntimeError, ValueError, TypeError):
        raise ReportFileError("the report path could not be checked.") from None
    if not inside:
        raise ReportFileError("the report must be inside the configured test_reports directory.")
    if path.suffix.lower() != ".xls":
        raise ReportFileError("the report must be a legacy .xls file (.xlsx is not supported yet).")
    if not is_file:
        raise ReportFileError("report not found in the configured test_reports directory.")
    return path


def _open_book(data: bytes, *, formatting_info: bool) -> xlrd.Book:
    # The parser is given bytes, never the path, and its log is discarded (by default it
    # prints to stdout). on_demand leaves the other sheets unparsed.
    return xlrd.open_workbook(
        file_contents=data,
        on_demand=True,
        formatting_info=formatting_info,
        logfile=io.StringIO(),
    )


def read_report(path: str | Path) -> ParsedReport:
    """Parse sheet ``总`` of the legacy ``.xls`` workbook at ``path``.

    No other sheet is parsed. Formula cells give their stored result.

    Raises:
        ReportFileError: the file cannot be read, or is not a legacy ``.xls`` workbook.
        LayoutError: the sheet or the ``规格型号`` label is missing, or no specification is
            filled in.
    """
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        # The OS message contains the private path, so only the error type is reported.
        raise ReportFileError(
            f"the report could not be read ({type(exc).__name__}). "
            "If it is open in Excel, close it and try again."
        ) from None
    try:
        # Formatting information is needed for the number format of date cells. If the parser
        # cannot handle the workbook's formatting records, the cell contents are still read.
        try:
            book = _open_book(data, formatting_info=True)
        except xlrd.XLRDError:
            raise
        except Exception:
            book = _open_book(data, formatting_info=False)
    except Exception as exc:
        detail = f": {exc}" if isinstance(exc, xlrd.XLRDError) else ""
        raise ReportFileError(
            f"the file is not a readable legacy .xls workbook ({type(exc).__name__}{detail})."
        ) from None
    try:
        names = book.sheet_names()
        name = next((n for n in names if n.strip() == REPORT_SHEET), None)
        if name is None:
            raise LayoutError(
                f"the workbook has no sheet named {REPORT_SHEET}. Sheets found: {', '.join(names)}."
            )
        try:
            sheet = _Sheet(book, book.sheet_by_name(name))
        except Exception as exc:
            raise ReportFileError(
                f"sheet {REPORT_SHEET} could not be read ({type(exc).__name__})."
            ) from None
        return _parse_sheet(sheet)
    finally:
        book.release_resources()


def lookup(report_name: str | Path, spec: str) -> tuple[ParsedReport, tuple[SpecResult, ...]]:
    """Read report ``report_name`` from the test-reports directory and select ``spec``.

    Returns the parsed report and one :class:`SpecResult` per matching specification column.

    Raises:
        ConfigError: ``RFQ_PRIVATE_DATA_DIR`` is not usable.
        ReportFileError, LayoutError: see :func:`resolve_report` and :func:`read_report`.
        SpecNotFoundError: the report has no such specification.
    """
    report = read_report(resolve_report(report_name))
    return report, report.select(spec)
