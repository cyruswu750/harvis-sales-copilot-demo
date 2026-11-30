"""Read-only sales-history matching on the invoice summary sheet.

This module holds the reusable logic behind ``python -m rfq_copilot.sales_lookup`` (and the
later local UI): reading the needed columns of a sales workbook, classifying one invoice line
against a query, and counting the results. It makes no model calls and writes nothing.

Confidentiality (see ``AGENTS.md``): sales workbooks are confidential. Nothing here prints or
logs. Exception messages never contain a cell value, a sheet name read from the file, or a
path; parser exceptions are reduced to their type name and parser warnings are discarded.
Only the seven columns in :data:`REQUIRED_HEADERS` are kept in memory, and
:class:`SalesLine` has a redacted ``repr``.

Input
-----
An ``.xlsx`` workbook inside ``rfq_copilot.config.get_sales_dir()``. Only the sheet
``信息汇总表`` is read; other sheets (``发票基础信息``) are never opened. Columns are found by
header name on the header row (Excel row 1 by default), never by column letter:
``货物或应税劳务名称``, ``规格型号``, ``单位``, ``数量``, ``单价``, ``发票状态``, ``是否正数发票``.
All seven are required.

Text is compared after Unicode NFKC normalisation (full-width forms become ASCII), with
whitespace collapsed and letter case ignored.

Matching (each criterion is optional; at least one is needed)
-------------------------------------------------------------
Every applied criterion gets an :class:`Evidence` value per line. Product, colour and
specification evidence is looked for in **both** the product name and the specification
field. A leading tax-category prefix in the product name (``*类别*``) is ignored, so a
category word is never taken as product or colour evidence.

* **Product type**: terms in :data:`PRODUCT_TERMS`. A ``30S/3`` weaving yarn is ``MISMATCH``
  for a sewing-thread query. Terms of two different types on one line are ``AMBIGUOUS``; no
  term at all is ``UNKNOWN``.
* **Specification**: a cotton-count token with an explicit marker (``30S/3``, ``30s/3``,
  ``30'S/3``, ``Ne 30/3``), parsed by :func:`rfq_copilot.units.parse_yarn_count`. Count and
  ply must both be equal: ``30S/2`` and ``30S`` are ``MISMATCH`` for ``30S/3``. A bare
  ``30/3`` and trade shorthand such as ``303`` are not guessed at: ``UNKNOWN``. Two
  different counts on one line, one of them the queried one, are ``AMBIGUOUS``.
* **Colour**: terms in :data:`COLOR_TERMS`. A line with no colour term is ``UNKNOWN`` and is
  never a confirmed match. Shade-qualified terms in :data:`QUALIFIED_COLOR_TERMS` (``本白``,
  ``米白``, ``off-white``, ...) belong to a colour family but are ``AMBIGUOUS`` for it: they
  need a person to decide. Terms of two colours on one line are ``AMBIGUOUS`` as well.
* **Unit**: ``kg``, ``公斤`` and ``千克`` are one unit (:data:`KILOGRAM_SPELLINGS`). Any other
  unit matches only itself. An empty unit cell is ``UNKNOWN``.

The line's :class:`MatchClass` follows from the applied criteria:

* ``EXACT``: every applied criterion is ``MATCH``.
* ``NO_MATCH``: at least one applied criterion is ``MISMATCH``.
* ``COLOR_UNKNOWN``: colour is ``UNKNOWN`` and every other applied criterion is ``MATCH``.
* ``NEEDS_REVIEW``: anything else (nothing contradicts the query, but something is unknown
  or ambiguous).

Invoice status
--------------
Recognised cell values (anything else, including an empty cell, is unfamiliar):

* ``发票状态``: ``正常`` (valid); ``作废`` / ``已作废`` (void); ``已红冲-全额`` (fully reversed by
  a red-letter invoice); ``已红冲-部分`` (partly reversed).
* ``是否正数发票``: ``是`` (positive invoice); ``否`` (negative, i.e. red-letter invoice).

:class:`LineStatus`, first rule that applies:

1. ``VOID``: status is void.
2. ``NEGATIVE``: ``是否正数发票`` is ``否``.
3. ``REVERSED``: status is fully reversed.
4. ``ELIGIBLE``: status is valid **and** ``是否正数发票`` is ``是``.
5. ``REVIEW``: everything else: an unfamiliar or empty value in either column, or a partly
   reversed invoice. These lines might be eligible; a person has to check.

``数量`` and ``单价`` do not change the status. They are only used to count how many eligible
exact matches carry a positive quantity and a positive unit price (a discount line on a valid
invoice, for example, does not).
"""

from __future__ import annotations

import math
import re
import unicodedata
import warnings
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from openpyxl import load_workbook

from rfq_copilot.config import get_sales_dir
from rfq_copilot.units import UnitError, YarnCount, parse_yarn_count

__all__ = [
    "SUMMARY_SHEET",
    "REQUIRED_HEADERS",
    "PRODUCT_TERMS",
    "COLOR_TERMS",
    "QUALIFIED_COLOR_TERMS",
    "KILOGRAM_SPELLINGS",
    "STATUS_VALUES",
    "POSITIVE_FLAG_VALUES",
    "SalesLookupError",
    "QueryError",
    "WorkbookError",
    "MissingHeaderError",
    "Evidence",
    "MatchClass",
    "LineStatus",
    "SalesQuery",
    "SalesLine",
    "LineResult",
    "LookupSummary",
    "normalize_unit",
    "extract_yarn_counts",
    "classify_status",
    "classify_line",
    "resolve_sales_workbook",
    "read_sales_lines",
    "summarize",
    "lookup",
]

SUMMARY_SHEET = "信息汇总表"

H_PRODUCT_NAME = "货物或应税劳务名称"
H_SPEC = "规格型号"
H_UNIT = "单位"
H_QUANTITY = "数量"
H_UNIT_PRICE = "单价"
H_STATUS = "发票状态"
H_POSITIVE = "是否正数发票"

#: Headers that must be present on the header row of :data:`SUMMARY_SHEET`.
REQUIRED_HEADERS: tuple[str, ...] = (
    H_PRODUCT_NAME,
    H_SPEC,
    H_UNIT,
    H_QUANTITY,
    H_UNIT_PRICE,
    H_STATUS,
    H_POSITIVE,
)

#: Product type -> terms that are evidence of it. The longest term at a position wins, so
#: ``织布纱`` is read as one yarn term.
PRODUCT_TERMS: dict[str, tuple[str, ...]] = {
    "sewing_thread": ("缝纫线", "sewing thread"),
    "embroidery_thread": ("绣花线", "embroidery thread"),
    "yarn": ("织布纱", "机织纱", "针织纱", "纱线", "纱", "weaving yarn", "knitting yarn", "yarn"),
}

#: Colour -> terms that confirm it.
COLOR_TERMS: dict[str, tuple[str, ...]] = {
    "white": ("白色", "白", "漂白", "特白", "纯白", "增白", "white"),
    "black": ("黑色", "黑", "black"),
    "red": ("红色", "红", "red"),
    "blue": ("蓝色", "蓝", "blue"),
    "navy": ("藏青", "藏蓝", "海军蓝", "navy"),
    "green": ("绿色", "绿", "green"),
    "yellow": ("黄色", "黄", "yellow"),
    "grey": ("灰色", "灰", "grey", "gray"),
    "brown": ("棕色", "棕", "咖啡色", "咖啡", "brown"),
    "pink": ("粉色", "粉红", "pink"),
    "purple": ("紫色", "紫", "purple"),
    "orange": ("橙色", "橙", "橘色", "桔色", "orange"),
    "beige": ("米色", "beige"),
}

#: Colour -> shade-qualified terms. They place a line in the colour family without
#: confirming the colour: the line is ``AMBIGUOUS`` for that colour, ``MISMATCH`` for others.
QUALIFIED_COLOR_TERMS: dict[str, tuple[str, ...]] = {
    "white": (
        "本白",
        "原白",
        "米白",
        "乳白",
        "奶白",
        "灰白",
        "象牙白",
        "白坯",
        "本色",
        "原色",
        "off-white",
        "off white",
        "raw white",
        "natural white",
        "ivory",
        "cream",
    ),
}

#: Spellings of the kilogram (compared after normalisation, so ``KG`` and ``ｋｇ`` count too).
KILOGRAM_SPELLINGS: tuple[str, ...] = ("kg", "公斤", "千克")

#: Recognised ``发票状态`` values -> meaning.
STATUS_VALUES: dict[str, str] = {
    "正常": "valid",
    "作废": "void",
    "已作废": "void",
    "已红冲-全额": "reversed",
    "已红冲-部分": "partly_reversed",
}

#: Recognised ``是否正数发票`` values -> whether the invoice is positive.
POSITIVE_FLAG_VALUES: dict[str, bool] = {"是": True, "否": False}


# ---------------------------------------------------------------------------- errors


class SalesLookupError(Exception):
    """Base class. Messages never contain cell values, file names or paths."""


class QueryError(SalesLookupError):
    """The operator's query is not usable. The message does not echo the query text."""


class WorkbookError(SalesLookupError):
    """The workbook is missing, outside the sales directory, unreadable or has no summary."""


class MissingHeaderError(WorkbookError):
    """Required headers are absent from, or repeated on, the header row.

    ``missing`` and ``duplicated`` hold names from :data:`REQUIRED_HEADERS` only. Headers
    found in the file are never reported (a wrong header row would make them cell values).
    """

    def __init__(self, missing: Iterable[str], duplicated: Iterable[str] = ()) -> None:
        self.missing = tuple(missing)
        self.duplicated = tuple(duplicated)
        parts = []
        if self.missing:
            parts.append("missing required header(s): " + ", ".join(self.missing))
        if self.duplicated:
            parts.append("required header(s) found more than once: " + ", ".join(self.duplicated))
        super().__init__(
            f"the header row of sheet {SUMMARY_SHEET} is not usable: " + "; ".join(parts)
        )

    def __reduce__(self) -> tuple[object, ...]:
        return (type(self), (self.missing, self.duplicated))


# ---------------------------------------------------------------------------- enums


class Evidence(StrEnum):
    """What a line says about one criterion of the query."""

    MATCH = "match"
    MISMATCH = "different"
    UNKNOWN = "unknown"
    AMBIGUOUS = "ambiguous"


class MatchClass(StrEnum):
    EXACT = "exact"
    COLOR_UNKNOWN = "color_unknown"
    NEEDS_REVIEW = "needs_review"
    NO_MATCH = "no_match"


class LineStatus(StrEnum):
    ELIGIBLE = "eligible"
    NEGATIVE = "negative"
    VOID = "void"
    REVERSED = "reversed"
    REVIEW = "review"


# ---------------------------------------------------------------------------- text helpers


def _text(value: object) -> str:
    """NFKC-normalised, case-folded text with whitespace collapsed. ``None`` gives ``""``."""
    if value is None:
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def _compact(value: object) -> str:
    """:func:`_text` with all whitespace removed (headers, units, status cells)."""
    return _text(value).replace(" ", "")


_TAX_CATEGORY_PREFIX = re.compile(r"^\s*\*[^*]*\*")


def _evidence_texts(line: SalesLine) -> tuple[str, str]:
    """The two fields searched for evidence: product name without tax prefix, and spec."""
    return _TAX_CATEGORY_PREFIX.sub("", _text(line.product_name)), _text(line.spec)


class _Vocabulary:
    """Finds vocabulary terms in text. At any position the longest term wins."""

    def __init__(
        self,
        confirmed: Mapping[str, tuple[str, ...]],
        qualified: Mapping[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.names = tuple(confirmed)
        self._terms: dict[str, tuple[str, bool]] = {}
        for is_confirmed, table in ((True, confirmed), (False, qualified or {})):
            for name, terms in table.items():
                for term in terms:
                    self._terms[_text(term)] = (name, is_confirmed)
        ordered = sorted(self._terms, key=len, reverse=True)
        self._pattern = re.compile("|".join(self._term_pattern(term) for term in ordered))

    @staticmethod
    def _term_pattern(term: str) -> str:
        if term.isascii():  # whole words only: "red" is not evidence inside "shredded"
            return rf"(?<![a-z]){re.escape(term)}(?![a-z])"
        return re.escape(term)

    def find(self, texts: Iterable[str]) -> set[tuple[str, bool]]:
        """``(name, confirmed)`` for every term found in ``texts`` (already normalised)."""
        return {self._terms[m.group()] for text in texts for m in self._pattern.finditer(text)}

    def evidence(self, texts: Iterable[str], wanted: str) -> Evidence:
        found = self.find(texts)
        if not found:
            return Evidence.UNKNOWN
        names = {name for name, _ in found}
        if wanted not in names:
            return Evidence.MISMATCH
        if names == {wanted} and all(is_confirmed for _, is_confirmed in found):
            return Evidence.MATCH
        return Evidence.AMBIGUOUS

    def canonical(self, text: object) -> str | None:
        """The name for an operator's word: a name itself, or one of its confirming terms."""
        key = _text(text).replace("-", " ").replace("_", " ")
        for name in self.names:
            if key == name.replace("_", " "):
                return name
        name, is_confirmed = self._terms.get(key, (None, False))
        return name if is_confirmed else None


_PRODUCTS = _Vocabulary(PRODUCT_TERMS)
_COLORS = _Vocabulary(COLOR_TERMS, QUALIFIED_COLOR_TERMS)
_KILOGRAM = frozenset(_compact(s) for s in KILOGRAM_SPELLINGS)


def normalize_unit(value: object) -> str | None:
    """Return the comparable form of a unit of sale, or ``None`` for an empty cell.

    ``kg``, ``公斤`` and ``千克`` (any letter case or width, surrounding spaces) give ``"kg"``.
    Any other unit is returned normalised and matches only itself.
    """
    unit = _compact(value)
    if not unit:
        return None
    return "kg" if unit in _KILOGRAM else unit


# A count needs an explicit marker: "s" after the count or an "Ne" prefix, as in
# rfq_copilot.units.parse_yarn_count. A bare "30/3" is ambiguous there and is skipped here.
# The count must not be glued to a preceding digit or dot ("130S/3" is not "30S/3"); a fibre
# prefix is fine ("T30S/3"). A single ("30S") is not read out of "30S/3.5", "30S x 3" or a
# word such as "30 sets".
_YARN_COUNT_TOKEN = re.compile(
    r"""
    (?:
        (?<![0-9a-z.])ne\s*(?P<ne_count>\d+(?:\.\d+)?)(?:\s*['’]?\s*s)?
      |
        (?<![0-9.])(?P<count>\d+(?:\.\d+)?)\s*['’]?\s*s
    )
    (?:
        \s*/\s*(?P<ply>\d+)(?!\d)(?!\.\d)
      |
        (?![a-z])(?!\s*/)(?!\s*[*x×]\s*\d)
    )
    """,
    re.VERBOSE,
)


def extract_yarn_counts(*texts: object) -> frozenset[YarnCount]:
    """Return every marked cotton-count token in ``texts`` as a :class:`YarnCount`.

    ``"30S/3"``, ``"30 s / 3"``, ``"30'S/3"``, ``"Ne 30/3"`` and ``"３０Ｓ／３"`` all give
    ``YarnCount(30, 3)``; ``"30S"`` gives ``YarnCount(30, 1)``. Unmarked numbers, a bare
    ``"30/3"`` and invalid tokens (zero count or ply) give nothing.
    """
    counts: set[YarnCount] = set()
    for text in texts:
        for match in _YARN_COUNT_TOKEN.finditer(_text(text)):
            count = match.group("ne_count") or match.group("count")
            try:
                counts.add(parse_yarn_count(f"{count}s/{match.group('ply') or 1}"))
            except UnitError:
                continue
    return frozenset(counts)


def _is_positive_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(_compact(value).replace(",", ""))
        except ValueError:
            return False
    else:
        return False
    return math.isfinite(number) and number > 0


# ---------------------------------------------------------------------------- query / line


@dataclass(frozen=True)
class SalesQuery:
    """What the operator is looking for. ``None`` means the criterion is not applied.

    Build it with :meth:`from_text`, which normalises and validates the operator's words.
    """

    product_type: str | None = None
    spec: YarnCount | None = None
    color: str | None = None
    unit: str | None = None

    @classmethod
    def from_text(
        cls,
        product_type: str | None = None,
        spec: str | None = None,
        color: str | None = None,
        unit: str | None = None,
    ) -> SalesQuery:
        """Build a query from operator text. Raises :class:`QueryError` if unusable."""
        product_name = color_name = unit_name = None
        yarn_count = None
        if product_type is not None:
            product_name = _PRODUCTS.canonical(product_type)
            if product_name is None:
                known = ", ".join(_PRODUCTS.names)
                raise QueryError(f"unknown product type. Known product types: {known}.")
        if spec is not None:
            try:
                yarn_count = parse_yarn_count(unicodedata.normalize("NFKC", spec).strip())
            except UnitError as exc:  # its message never echoes the input
                raise QueryError(f"specification not usable: {exc}") from None
        if color is not None:
            color_name = _COLORS.canonical(color)
            if color_name is None:
                known = ", ".join(_COLORS.names)
                raise QueryError(f"unknown color. Known colors: {known}.")
        if unit is not None:
            unit_name = normalize_unit(unit)
            if unit_name is None:
                raise QueryError("unit must not be empty.")
        if (product_name, yarn_count, color_name, unit_name) == (None, None, None, None):
            raise QueryError("give at least one of: product type, specification, color, unit.")
        return cls(product_type=product_name, spec=yarn_count, color=color_name, unit=unit_name)

    @property
    def spec_text(self) -> str | None:
        """The specification in canonical form, e.g. ``"30S/3"`` (``"30S"`` for a single)."""
        if self.spec is None:
            return None
        ply = f"/{self.spec.ply}" if self.spec.ply > 1 else ""
        return f"{self.spec.count_ne:g}S{ply}"


@dataclass(frozen=True, repr=False)
class SalesLine:
    """The seven needed cells of one invoice line, as read. Confidential: never print it."""

    product_name: object = None
    spec: object = None
    unit: object = None
    quantity: object = None
    unit_price: object = None
    status: object = None
    positive_flag: object = None

    def __repr__(self) -> str:  # keeps cell values out of tracebacks and debug output
        return "SalesLine(<redacted>)"


@dataclass(frozen=True)
class LineResult:
    """How one line compares to a query. Holds labels only, no cell values.

    A criterion the query does not apply is ``None``.
    """

    product: Evidence | None
    spec: Evidence | None
    color: Evidence | None
    unit: Evidence | None
    match: MatchClass
    status: LineStatus
    has_quantity_and_price: bool


def classify_status(status: object, positive_flag: object) -> LineStatus:
    """Classify a line from its ``发票状态`` and ``是否正数发票`` cells (see module docstring)."""
    validity = STATUS_VALUES.get(_compact(status))
    positive = POSITIVE_FLAG_VALUES.get(_compact(positive_flag))
    if validity == "void":
        return LineStatus.VOID
    if positive is False:
        return LineStatus.NEGATIVE
    if validity == "reversed":
        return LineStatus.REVERSED
    if validity == "valid" and positive is True:
        return LineStatus.ELIGIBLE
    return LineStatus.REVIEW


def _spec_evidence(texts: Iterable[str], wanted: YarnCount) -> Evidence:
    counts = extract_yarn_counts(*texts)
    if not counts:
        return Evidence.UNKNOWN
    if counts == {wanted}:
        return Evidence.MATCH
    return Evidence.AMBIGUOUS if wanted in counts else Evidence.MISMATCH


def _unit_evidence(value: object, wanted: str) -> Evidence:
    unit = normalize_unit(value)
    if unit is None:
        return Evidence.UNKNOWN
    return Evidence.MATCH if unit == wanted else Evidence.MISMATCH


def _match_class(color: Evidence | None, applied: list[Evidence]) -> MatchClass:
    if Evidence.MISMATCH in applied:
        return MatchClass.NO_MATCH
    if all(e is Evidence.MATCH for e in applied):
        return MatchClass.EXACT
    if color is Evidence.UNKNOWN and applied.count(Evidence.MATCH) == len(applied) - 1:
        return MatchClass.COLOR_UNKNOWN
    return MatchClass.NEEDS_REVIEW


def classify_line(line: SalesLine, query: SalesQuery) -> LineResult:
    """Compare one invoice line to ``query``."""
    texts = _evidence_texts(line)
    product = spec = color = unit = None
    if query.product_type is not None:
        product = _PRODUCTS.evidence(texts, query.product_type)
    if query.spec is not None:
        spec = _spec_evidence(texts, query.spec)
    if query.color is not None:
        color = _COLORS.evidence(texts, query.color)
    if query.unit is not None:
        unit = _unit_evidence(line.unit, query.unit)
    applied = [e for e in (product, spec, color, unit) if e is not None]
    return LineResult(
        product=product,
        spec=spec,
        color=color,
        unit=unit,
        match=_match_class(color, applied),
        status=classify_status(line.status, line.positive_flag),
        has_quantity_and_price=(
            _is_positive_number(line.quantity) and _is_positive_number(line.unit_price)
        ),
    )


# ---------------------------------------------------------------------------- workbook


def resolve_sales_workbook(name: str | Path) -> Path:
    """Return the path of workbook ``name`` inside the configured sales directory.

    ``name`` is a file name (or a path) relative to ``get_sales_dir()``. The result must be
    an existing ``.xlsx`` file inside that directory; anything else raises
    :class:`WorkbookError`. ``ConfigError`` from the configuration is passed through.
    """
    sales_dir = get_sales_dir()
    try:
        root = sales_dir.resolve()
        path = (sales_dir / name).resolve()
        inside = path.is_relative_to(root)
        is_file = inside and path.is_file()
    except (OSError, RuntimeError, ValueError, TypeError):
        raise WorkbookError("the workbook path could not be checked.") from None
    if not inside:
        raise WorkbookError("the workbook must be inside the configured sales directory.")
    if path.suffix.lower() != ".xlsx":
        raise WorkbookError("the workbook must be an .xlsx file.")
    if not is_file:
        raise WorkbookError("workbook not found in the configured sales directory.")
    return path


def _column_positions(header_row: Iterable[object]) -> dict[str, int]:
    positions: dict[str, list[int]] = {name: [] for name in REQUIRED_HEADERS}
    for index, cell in enumerate(header_row):
        key = _compact(cell)
        if key in positions:
            positions[key].append(index)
    missing = [name for name, found in positions.items() if not found]
    duplicated = [name for name, found in positions.items() if len(found) > 1]
    if missing or duplicated:
        raise MissingHeaderError(missing, duplicated)
    return {name: found[0] for name, found in positions.items()}


def _is_blank(row: tuple[object, ...]) -> bool:
    return all(cell is None or (isinstance(cell, str) and not cell.strip()) for cell in row)


def _lines_from_rows(rows: Iterable[tuple[object, ...]], header_row: int) -> list[SalesLine]:
    indexes: list[int] | None = None  # in REQUIRED_HEADERS order, which is SalesLine's
    lines: list[SalesLine] = []
    for number, row in enumerate(rows, start=1):
        if number < header_row:
            continue
        if indexes is None:
            positions = _column_positions(row)
            indexes = [positions[name] for name in REQUIRED_HEADERS]
        elif not _is_blank(row):
            # Rows can be shorter than the header row when trailing cells are empty.
            lines.append(SalesLine(*(row[i] if i < len(row) else None for i in indexes)))
    if indexes is None:  # the sheet ends before the header row
        raise MissingHeaderError(REQUIRED_HEADERS)
    return lines


def read_sales_lines(path: str | Path, header_row: int = 1) -> list[SalesLine]:
    """Read the needed columns of sheet ``信息汇总表`` from the workbook at ``path``.

    ``header_row`` is the 1-based Excel row holding the column names. Fully empty rows are
    skipped. No other sheet is opened, and no other column is kept.

    Raises:
        MissingHeaderError: a required header is absent or repeated.
        WorkbookError: the sheet is absent, or the file cannot be read. For parser failures
            the message gives the exception type only.
    """
    if isinstance(header_row, bool) or not isinstance(header_row, int) or header_row < 1:
        raise WorkbookError("header_row must be an integer >= 1.")
    try:
        # Parser warnings can quote cell values, so they are discarded.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            workbook = load_workbook(Path(path), read_only=True, data_only=True)
            try:
                sheet_name = next(
                    (n for n in workbook.sheetnames if _compact(n) == SUMMARY_SHEET), None
                )
                if sheet_name is None:
                    raise WorkbookError(f"the workbook has no sheet named {SUMMARY_SHEET}.")
                sheet = workbook[sheet_name]
                # Do not trust the stored sheet dimensions: some exporters write them wrong,
                # which would silently truncate the rows.
                sheet.reset_dimensions()
                return _lines_from_rows(sheet.iter_rows(values_only=True), header_row)
            finally:
                workbook.close()
    except SalesLookupError:
        raise
    except Exception as exc:
        # Parser and filesystem messages can quote cell contents or the private path.
        raise WorkbookError(
            f"the workbook could not be read ({type(exc).__name__}). "
            "If it is open in Excel, close it and try again."
        ) from None


# ---------------------------------------------------------------------------- summary

_CRITERIA = ("product", "spec", "color", "unit")


@dataclass(frozen=True)
class LookupSummary:
    """Aggregate counts for one query. Contains no cell values."""

    query: SalesQuery
    data_rows: int
    by_match_and_status: Mapping[tuple[MatchClass, LineStatus], int]
    evidence: Mapping[str, Mapping[Evidence, int]] = field(default_factory=dict)
    eligible_exact_with_quantity_and_price: int = 0

    def count(self, match: MatchClass | None = None, status: LineStatus | None = None) -> int:
        """Lines with this match class and status; ``None`` sums over that dimension."""
        return sum(
            n
            for (m, s), n in self.by_match_and_status.items()
            if (match is None or m is match) and (status is None or s is status)
        )


def summarize(lines: Iterable[SalesLine], query: SalesQuery) -> LookupSummary:
    """Classify every line against ``query`` and count the results."""
    cells: Counter[tuple[MatchClass, LineStatus]] = Counter()
    evidence: dict[str, Counter[Evidence]] = {
        name: Counter()
        for name, wanted in zip(
            _CRITERIA, (query.product_type, query.spec, query.color, query.unit), strict=True
        )
        if wanted is not None
    }
    data_rows = usable = 0
    for line in lines:
        result = classify_line(line, query)
        data_rows += 1
        cells[(result.match, result.status)] += 1
        for name, counter in evidence.items():
            counter[getattr(result, name)] += 1
        if (
            result.match is MatchClass.EXACT
            and result.status is LineStatus.ELIGIBLE
            and result.has_quantity_and_price
        ):
            usable += 1
    return LookupSummary(
        query=query,
        data_rows=data_rows,
        by_match_and_status=dict(cells),
        evidence={name: dict(counter) for name, counter in evidence.items()},
        eligible_exact_with_quantity_and_price=usable,
    )


def lookup(workbook_name: str | Path, query: SalesQuery, header_row: int = 1) -> LookupSummary:
    """Count the lines of a workbook in the sales directory that match ``query``."""
    path = resolve_sales_workbook(workbook_name)
    return summarize(read_sales_lines(path, header_row=header_row), query)
