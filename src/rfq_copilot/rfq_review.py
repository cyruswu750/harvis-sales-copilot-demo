"""Evidence and drafting for the local review page of one sewing-thread RFQ.

This module holds the logic behind ``python -m rfq_copilot.review_app``. It has no user
interface, makes no model calls and writes nothing. It only calls the existing APIs:

* :func:`rfq_copilot.sales_history.lookup` for the sales counts (it owns the matching rules),
* :mod:`rfq_copilot.xls_report` for the specification columns of one report and the
  measurements of one of them (it owns the header matching rules),
* :mod:`rfq_copilot.capabilities` for the capability tables,
* :func:`rfq_copilot.units.convert` to bring a requested force into the report's unit.

What is and is not claimed
--------------------------
* The structured fields (:class:`ReviewInputs`) are confirmed by the operator. This module
  extracts nothing from the inquiry text. On the page, the optional
  :mod:`rfq_copilot.inquiry_extraction` can propose field values; they reach this module
  only as fields the operator has confirmed.
* A measurement is a **historical batch result**: what one tested batch gave. It is never
  worded as a guarantee for a future shipment.
* A report column is used only when its header states the requested count and ply
  (:class:`ColumnSelection`), or when the operator selected it by hand and confirmed that it
  represents the requested specification (:class:`ManualColumnConfirmation`). A selection
  made by hand is labelled as such in the result. Until it is confirmed, the breaking force
  stays unknown.
* A capability counts as **verified** only when its row has ``confirmed_by_tech`` true.
  Everything else is marked for confirmation.
* Fibre composition is never derived from a product name (in the inquiry, a sales record or
  a test report) or from a fibre series. A composition the buyer requires
  (:attr:`ReviewInputs.required_composition`) is repeated in the draft as the buyer's
  requirement. It counts as confirmed only when a verified sewing-thread capability row that
  covers the specification states exactly that composition; otherwise it is marked for
  confirmation. A buyer who only asks which composition is available
  (:attr:`ReviewInputs.asks_composition`) is not answered as if a composition were required.
* Price is never filled in. Lead time is stated only from a verified capability row.

Data handling (see ``AGENTS.md``): from the sales workbook only aggregate counts are kept
(:class:`SalesEvidence`). Messages never contain a cell value of a sales file or a private
path. The customer-facing draft contains no sales count, no file name and no cell reference.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from rfq_copilot import sales_history, xls_report
from rfq_copilot.capabilities import (
    CapabilityLoadError,
    GeneralCapability,
    YarnCapability,
    load_general_capabilities,
    load_yarn_capabilities,
)
from rfq_copilot.config import ConfigError, get_sales_dir, get_test_reports_dir
from rfq_copilot.sales_history import (
    LineStatus,
    MatchClass,
    QueryError,
    SalesLookupError,
    SalesQuery,
)
from rfq_copilot.units import IncompatibleUnitsError, UnitError, UnknownUnitError, convert
from rfq_copilot.xls_report import (
    EXPECTED_UNITS,
    FieldValue,
    Measurement,
    Metric,
    ReportError,
    SkippedRow,
    SpecNotFoundError,
    SpecResult,
    ValueStatus,
)

__all__ = [
    "PRODUCT_TYPE",
    "EXAMPLE_INQUIRY",
    "LEAD_TIME_KEY",
    "PRICE_PLACEHOLDER",
    "ReviewInputError",
    "ManualColumnConfirmation",
    "ReviewInputs",
    "canonical_spec",
    "example_inputs",
    "FolderListing",
    "list_sales_workbooks",
    "list_test_reports",
    "EvidenceState",
    "SalesEvidence",
    "ReportState",
    "ColumnSelection",
    "ReportEvidence",
    "SpecChoice",
    "report_spec_choices",
    "ForceOutcome",
    "NoComparison",
    "ForceComparison",
    "is_force_unit",
    "CapabilityData",
    "load_capability_data",
    "SpecCapability",
    "check_spec_capability",
    "CompositionRequirement",
    "LeadTime",
    "ClaimStatus",
    "Claim",
    "ReviewResult",
    "build_review",
    "format_number",
    "describe_fields",
]

#: This version reviews sewing-thread inquiries only.
PRODUCT_TYPE = "sewing_thread"
_PRODUCT_LABEL = "sewing thread"

#: The fictional inquiry the page starts with. :func:`example_inputs` holds its fields.
EXAMPLE_INQUIRY = (
    "Could you quote white 30S/3 sewing thread per kilogram? We need a breaking force of at "
    "least 1,500 cN. Please confirm the fiber composition and lead time."
)

#: Key of the general capability row that holds the standard lead time.
LEAD_TIME_KEY = "standard_lead_time"

PRICE_PLACEHOLDER = "[PRICE TO BE ENTERED]"


def _to_confirm(what: str) -> str:
    return f"[TO CONFIRM: {what}]"


# ---------------------------------------------------------------------------- inputs


class ReviewInputError(ValueError):
    """The confirmed fields cannot be used. ``problems`` lists what to correct."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))

    def __reduce__(self) -> tuple[object, ...]:
        return (type(self), (list(self.problems),))


@dataclass(frozen=True)
class ManualColumnConfirmation:
    """The operator's statement that one report column holds the requested specification.

    It is needed for a column whose header does not state the requested count and ply. It
    names what was on screen when it was given, and applies only while all four still hold:
    another report, another requested specification, another cell or another header text in
    that cell makes it void.
    """

    #: File name of the report, as in :attr:`ReviewInputs.report`.
    report: str
    #: The requested specification in canonical form (:func:`canonical_spec`), e.g. ``"40S/2"``.
    spec: str
    #: The header cell of the column, e.g. ``"总!F3"``.
    cell: str
    #: The header as written in that cell, on one line.
    header: str


@dataclass(frozen=True)
class ReviewInputs:
    """The inquiry, the fields the operator confirmed for it, and the selected files.

    A :class:`ReviewResult` keeps the inputs it was built from, so the page can tell whether
    a result still belongs to what is on screen (:meth:`ReviewResult.is_for`).
    """

    inquiry: str
    #: Yarn count with ply, e.g. ``"30S/3"``.
    spec: str
    #: A colour name known to the sales lookup (``"white"``), or ``None`` if not stated.
    color: str | None
    #: The unit the price is asked for, e.g. ``"kg"``.
    quote_unit: str
    #: The requested minimum breaking force, or ``None`` if the inquiry states none.
    min_breaking_force: float | None
    #: The unit of ``min_breaking_force`` as a :mod:`rfq_copilot.units` name (``"cN"``).
    breaking_force_unit: str
    #: The buyer asks which fibre composition (or material) is available.
    asks_composition: bool = True
    asks_lead_time: bool = True
    #: The fibre composition the buyer requires, as the inquiry states it
    #: (``"100% meta-aramid"``), or ``None`` if the inquiry requires none. A requirement is
    #: not a question: it is set whether or not ``asks_composition`` is.
    required_composition: str | None = None
    #: File name inside the configured ``sales`` folder, or ``None``.
    sales_workbook: str | None = None
    sales_header_row: int = 1
    #: File name inside the configured ``test_reports`` folder, or ``None``.
    report: str | None = None
    #: The chosen specification cell (``"总!E3"``): one of several columns that match
    #: ``spec`` or, when none matches, the column the operator selected by hand.
    report_spec_cell: str | None = None
    #: Required for a column selected by hand. Without it that column is not used.
    report_spec_confirmation: ManualColumnConfirmation | None = None
    asks_sample: bool = False
    asks_moq: bool = False


def example_inputs() -> ReviewInputs:
    """The fields of :data:`EXAMPLE_INQUIRY`, with no file selected."""
    return ReviewInputs(
        inquiry=EXAMPLE_INQUIRY,
        spec="30S/3",
        color="white",
        quote_unit="kg",
        min_breaking_force=1500.0,
        breaking_force_unit="cN",
    )


def canonical_spec(spec: str) -> str | None:
    """``"Ne 40/2"`` -> ``"40S/2"``. ``None`` if ``spec`` is not a usable count and ply."""
    try:
        return SalesQuery.from_text(spec=spec).spec_text  # text only: no sales file is read
    except QueryError:
        return None


def format_number(value: float) -> str:
    """``1500.0`` -> ``"1,500"``; ``2222.5`` -> ``"2,222.5"``."""
    return format(value, ",.10g")


# ---------------------------------------------------------------------------- folders


@dataclass(frozen=True)
class FolderListing:
    """The selectable file names of a configured folder, or why there are none."""

    names: tuple[str, ...]
    #: Set when the folder is not configured or cannot be listed. Never contains the path.
    error: str | None = None


def _list_folder(get_dir: Callable[[], Path], suffix: str) -> FolderListing:
    try:
        folder = get_dir()
    except ConfigError as exc:
        return FolderListing((), str(exc))
    try:
        names = [
            entry.name
            for entry in folder.iterdir()
            # "~$name.xlsx" is the lock file Excel keeps next to an open workbook.
            if entry.suffix.lower() == suffix
            and not entry.name.startswith("~$")
            and entry.is_file()
        ]
    except OSError as exc:  # the OS message contains the private path
        return FolderListing((), f"the folder could not be listed ({type(exc).__name__}).")
    return FolderListing(tuple(sorted(names, key=str.casefold)))


def list_sales_workbooks() -> FolderListing:
    """File names of the ``.xlsx`` workbooks in the configured ``sales`` folder.

    Names only: no file is opened. Like everything that touches ``sales``, this runs only on
    the user's machine, launched by the user.
    """
    return _list_folder(get_sales_dir, ".xlsx")


def list_test_reports() -> FolderListing:
    """File names of the legacy ``.xls`` reports in the configured ``test_reports`` folder."""
    return _list_folder(get_test_reports_dir, ".xls")


# ---------------------------------------------------------------------------- sales


class EvidenceState(StrEnum):
    OK = "ok"
    NOT_SELECTED = "not_selected"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class SalesEvidence:
    """Aggregate counts from :func:`rfq_copilot.sales_history.lookup`. No cell values."""

    state: EvidenceState
    #: Why the counts are missing. Never contains a cell value, a file name or a path.
    message: str | None = None
    data_rows: int = 0
    #: Lines that match every confirmed field on a valid, positive invoice.
    eligible_exact: int = 0
    eligible_exact_with_quantity_and_price: int = 0
    #: Exact matches whose invoice status a person has to check.
    exact_status_review: int = 0
    #: Eligible lines that match except that they name no colour.
    eligible_color_unknown: int = 0


def _sales_evidence(inputs: ReviewInputs, query: SalesQuery) -> SalesEvidence:
    if inputs.sales_workbook is None:
        return SalesEvidence(EvidenceState.NOT_SELECTED, "no sales workbook is selected.")
    try:
        summary = sales_history.lookup(
            inputs.sales_workbook, query, header_row=inputs.sales_header_row
        )
    except (SalesLookupError, ConfigError) as exc:  # their messages are value- and path-free
        return SalesEvidence(EvidenceState.UNAVAILABLE, str(exc))
    except Exception as exc:
        # An unexpected error can carry cell contents in its message: keep the type only.
        return SalesEvidence(
            EvidenceState.UNAVAILABLE, f"the sales lookup failed ({type(exc).__name__})."
        )
    return SalesEvidence(
        state=EvidenceState.OK,
        data_rows=summary.data_rows,
        eligible_exact=summary.count(MatchClass.EXACT, LineStatus.ELIGIBLE),
        eligible_exact_with_quantity_and_price=summary.eligible_exact_with_quantity_and_price,
        exact_status_review=summary.count(MatchClass.EXACT, LineStatus.REVIEW),
        eligible_color_unknown=summary.count(MatchClass.COLOR_UNKNOWN, LineStatus.ELIGIBLE),
    )


# ---------------------------------------------------------------------------- report


class ReportState(StrEnum):
    OK = "ok"
    NOT_SELECTED = "not_selected"
    #: The file is missing, unreadable or does not have the expected layout.
    UNAVAILABLE = "unavailable"
    #: The report has no column for the confirmed specification.
    SPEC_NOT_FOUND = "spec_not_found"
    #: Several columns match the specification and none is chosen.
    SPEC_AMBIGUOUS = "spec_ambiguous"
    #: No column matches, and the column selected by hand is not confirmed for this report
    #: and specification (or can no longer be used).
    SPEC_UNCONFIRMED = "spec_unconfirmed"


class ColumnSelection(StrEnum):
    """How the report column of a result was arrived at."""

    #: The only column whose header states the requested count and ply.
    MATCHED = "matched"
    #: Several headers state it. The operator chose this column.
    CHOSEN = "chosen"
    #: No header states it. The operator selected this column by hand and confirmed that it
    #: represents the requested specification.
    MANUAL = "manual"


@dataclass(frozen=True)
class SpecChoice:
    """A specification column of the report: its header cell and the header as written."""

    cell: str
    text: str

    @property
    def label(self) -> str:
        return f"{self.text} [{self.cell}]"


@dataclass(frozen=True)
class ReportEvidence:
    """What the selected report says about the confirmed specification."""

    state: ReportState
    message: str | None = None
    #: The matching columns. More than one means the operator has to choose.
    choices: tuple[SpecChoice, ...] = ()
    #: Every specification of the report, as ``"30S/2 [总!D3]"`` (for a missing spec).
    available_specs: tuple[str, ...] = ()
    #: For a missing spec: the columns the operator may select by hand. A column whose header
    #: states another yarn count is not among them.
    selectable: tuple[SpecChoice, ...] = ()
    #: Set only when ``state`` is OK.
    result: SpecResult | None = None
    #: How the column of ``result`` was arrived at. Set only when ``state`` is OK.
    selection: ColumnSelection | None = None
    warnings: tuple[str, ...] = ()
    skipped_rows: tuple[SkippedRow, ...] = ()

    @property
    def column(self) -> str | None:
        """The header of the used column as written, with its cell: ``"40S2 [总!D3]"``."""
        if self.result is None:
            return None
        return f"{_one_line(self.result.spec.text)} [{self.result.spec.cell}]"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _report_evidence(
    report_name: str | None,
    spec: str,
    spec_cell: str | None,
    confirmation: ManualColumnConfirmation | None = None,
) -> ReportEvidence:
    if report_name is None:
        return ReportEvidence(ReportState.NOT_SELECTED, "no test report is selected.")
    try:
        report = xls_report.read_report(xls_report.resolve_report(report_name))
    except (ReportError, ConfigError) as exc:  # their messages never contain the path
        return ReportEvidence(ReportState.UNAVAILABLE, str(exc))
    except Exception as exc:
        return ReportEvidence(
            ReportState.UNAVAILABLE, f"the report could not be used ({type(exc).__name__})."
        )
    read = {"warnings": report.warnings, "skipped_rows": report.skipped_rows}
    try:
        matches = report.find_specs(spec)
    except SpecNotFoundError:
        return _unmatched_evidence(report, report_name, spec, spec_cell, confirmation)
    choices = tuple(SpecChoice(str(m.cell), _one_line(m.text)) for m in matches)
    chosen = [m for m in matches if spec_cell is None or str(m.cell) == spec_cell]
    if len(chosen) == 1:
        return ReportEvidence(
            ReportState.OK,
            choices=choices,
            result=report.result_for(chosen[0]),
            selection=ColumnSelection.MATCHED if len(matches) == 1 else ColumnSelection.CHOSEN,
            **read,
        )
    message = (
        f"{len(matches)} columns of the report match this specification. Choose one."
        if spec_cell is None
        else "the chosen specification column is no longer in the report. Choose again."
    )
    return ReportEvidence(ReportState.SPEC_AMBIGUOUS, message, choices=choices, **read)


def _unmatched_evidence(
    report: xls_report.ParsedReport,
    report_name: str,
    spec: str,
    spec_cell: str | None,
    confirmation: ManualColumnConfirmation | None,
) -> ReportEvidence:
    """No header states ``spec``: only a column selected by hand and confirmed is used."""
    listed = {
        "available_specs": tuple(f"{_one_line(s.text)} [{s.cell}]" for s in report.specs),
        # A header that states another count and ply contradicts the requested one.
        "selectable": tuple(
            SpecChoice(str(s.cell), _one_line(s.text)) for s in report.specs if not s.yarn_counts
        ),
        "warnings": report.warnings,
        "skipped_rows": report.skipped_rows,
    }
    if spec_cell is None:
        return ReportEvidence(
            ReportState.SPEC_NOT_FOUND,
            "the selected report has no column for this specification.",
            **listed,
        )
    # The selection is checked against the report as it is now, not as it was on screen.
    column = next((s for s in report.specs if str(s.cell) == spec_cell), None)
    if column is None:
        problem = "the column selected by hand is not in the current report. Select again."
    elif column.yarn_counts:
        problem = (
            "the header of the column selected by hand states another yarn count, so it "
            "cannot stand for this specification."
        )
    elif confirmation is None:
        problem = (
            "a column was selected by hand, but it is not confirmed that it represents this "
            "specification."
        )
    elif confirmation != ManualColumnConfirmation(
        report_name, spec, spec_cell, _one_line(column.text)
    ):
        problem = (
            "the confirmation of the column selected by hand was given for another report, "
            "specification or column header. Select and confirm again."
        )
    else:
        return ReportEvidence(
            ReportState.OK,
            result=report.result_for(column),
            selection=ColumnSelection.MANUAL,
            **listed,
        )
    return ReportEvidence(ReportState.SPEC_UNCONFIRMED, problem, **listed)


def report_spec_choices(
    report_name: str | None, spec: str, spec_cell: str | None = None
) -> ReportEvidence:
    """Read ``report_name`` and return the columns that match ``spec``.

    For the page, before a result is built: it shows whether the report covers the
    specification, lets the operator choose when several columns match and, when none
    matches, lists the columns that may be selected by hand (``selectable``).

    ``spec_cell`` names one of several matching columns by its header cell (``"总!E3"``); the
    evidence is then that column's. It never stands for a column selected by hand: a column
    whose header does not state ``spec`` needs the operator's confirmation, which only
    :func:`build_review` takes.
    """
    return _report_evidence(report_name, spec, spec_cell)


def describe_fields(values: tuple[FieldValue, ...]) -> str:
    """Header values as written in the report, each with its cell."""
    return " | ".join(f"{_one_line(value.text)} [{value.cell}]" for value in values)


# ---------------------------------------------------------------------------- comparison


class ForceOutcome(StrEnum):
    #: The tested batch reached the requested minimum.
    MEETS = "meets"
    #: The tested batch is below the requested minimum.
    BELOW = "below"
    NOT_COMPARED = "not_compared"


class NoComparison(StrEnum):
    """Why the requested minimum and the report were not compared."""

    NO_THRESHOLD = "no_threshold"
    NO_REPORT = "no_report"
    REPORT_UNAVAILABLE = "report_unavailable"
    SPEC_NOT_FOUND = "spec_not_found"
    SPEC_AMBIGUOUS = "spec_ambiguous"
    SPEC_NOT_CONFIRMED = "spec_not_confirmed"
    NO_ROW = "no_row"
    SEVERAL_ROWS = "several_rows"
    EMPTY_CELL = "empty_cell"
    NOT_A_NUMBER = "not_a_number"
    UNKNOWN_UNIT = "unknown_unit"
    INCOMPATIBLE_UNIT = "incompatible_unit"


_FORCE_UNIT = EXPECTED_UNITS[Metric.BREAKING_FORCE]

_NO_COMPARISON_EN = {
    NoComparison.NO_THRESHOLD: "no minimum breaking force is entered.",
    NoComparison.NO_REPORT: "no test report is selected.",
    NoComparison.REPORT_UNAVAILABLE: "the selected test report could not be used.",
    NoComparison.SPEC_NOT_FOUND: "the selected report has no column for this specification.",
    NoComparison.SPEC_AMBIGUOUS: (
        "several columns of the report match this specification and none is chosen."
    ),
    NoComparison.SPEC_NOT_CONFIRMED: (
        "no column of the report matches this specification, and the column selected by hand "
        "is not confirmed for it."
    ),
    NoComparison.NO_ROW: f"the report has no breaking-force row in {_FORCE_UNIT}.",
    NoComparison.SEVERAL_ROWS: (
        "several rows of the report are labelled as breaking force; none is preferred."
    ),
    NoComparison.EMPTY_CELL: "the breaking-force cell of this specification is empty.",
    NoComparison.NOT_A_NUMBER: (
        "the breaking-force cell of this specification does not hold a number."
    ),
    NoComparison.UNKNOWN_UNIT: (
        "the unit of the requested minimum is not a known unit, so it cannot be compared "
        f"with the report's {_FORCE_UNIT} value. Force units: cN, N, lbf (case-sensitive)."
    ),
    NoComparison.INCOMPATIBLE_UNIT: (
        "the unit of the requested minimum is not a force unit, so it cannot be compared "
        f"with the report's {_FORCE_UNIT} value."
    ),
}

_NO_COMPARISON_ZH = {
    NoComparison.NO_THRESHOLD: "未填写最低断裂强力",
    NoComparison.NO_REPORT: "未选择检测报告",
    NoComparison.REPORT_UNAVAILABLE: "所选检测报告无法使用",
    NoComparison.SPEC_NOT_FOUND: "所选报告中没有该规格",
    NoComparison.SPEC_AMBIGUOUS: "报告中有多列对应该规格，尚未选定",
    NoComparison.SPEC_NOT_CONFIRMED: "报告中没有自动匹配该规格的列，人工选择的列尚未确认",
    NoComparison.NO_ROW: f"报告中没有单位为 {_FORCE_UNIT} 的断裂强力行",
    NoComparison.SEVERAL_ROWS: "报告中有多行断裂强力，无法确定用哪一行",
    NoComparison.EMPTY_CELL: "该规格的断裂强力单元格为空",
    NoComparison.NOT_A_NUMBER: "该规格的断裂强力单元格不是数字",
    NoComparison.UNKNOWN_UNIT: "客户要求的单位无法识别，不能与报告的 cN 值比较",
    NoComparison.INCOMPATIBLE_UNIT: "客户要求的单位不是力的单位，不能与报告的 cN 值比较",
}

_REPORT_STATE_REASONS = {
    ReportState.NOT_SELECTED: NoComparison.NO_REPORT,
    ReportState.UNAVAILABLE: NoComparison.REPORT_UNAVAILABLE,
    ReportState.SPEC_NOT_FOUND: NoComparison.SPEC_NOT_FOUND,
    ReportState.SPEC_AMBIGUOUS: NoComparison.SPEC_AMBIGUOUS,
    ReportState.SPEC_UNCONFIRMED: NoComparison.SPEC_NOT_CONFIRMED,
}

_VALUE_STATUS_REASONS = {
    ValueStatus.NO_ROW: NoComparison.NO_ROW,
    ValueStatus.EMPTY: NoComparison.EMPTY_CELL,
    ValueStatus.NOT_NUMERIC: NoComparison.NOT_A_NUMBER,
}


@dataclass(frozen=True)
class ForceComparison:
    """The requested minimum breaking force against the selected batch measurement.

    ``actual`` is the value of the report cell, unconverted, in ``actual_unit`` (the unit as
    written in the report). The request is converted to the report's unit, never the other
    way round. ``outcome`` describes the tested batch only.
    """

    outcome: ForceOutcome
    reason: NoComparison | None = None
    threshold: float | None = None
    threshold_unit: str | None = None
    #: The request in the report's unit. Equal to ``threshold`` when the units are the same.
    threshold_in_report_unit: float | None = None
    actual: float | None = None
    actual_unit: str | None = None
    #: The result cell, e.g. ``"总!E6"``.
    cell: str | None = None
    #: The label of the measurement row and its cell.
    source_row: str | None = None
    #: The header of the report column as written, with its cell: ``"40S2 [总!D3]"``.
    column: str | None = None
    #: How that column was arrived at. ``None`` when no column was used.
    selection: ColumnSelection | None = None

    @property
    def reason_text(self) -> str | None:
        return None if self.reason is None else _NO_COMPARISON_EN[self.reason]

    @property
    def reason_text_zh(self) -> str | None:
        return None if self.reason is None else _NO_COMPARISON_ZH[self.reason]

    @property
    def manual_selection(self) -> bool:
        """Whether the column was selected by hand (its header did not match the request)."""
        return self.selection is ColumnSelection.MANUAL

    @property
    def converted(self) -> bool:
        """Whether the request was stated in another unit than the report's."""
        return self.threshold_in_report_unit is not None and self.threshold_unit != _FORCE_UNIT


def is_force_unit(unit: str) -> bool:
    """Whether a request in ``unit`` can be compared with the report's breaking force."""
    try:
        convert(1.0, unit, _FORCE_UNIT)
    except UnitError:
        return False
    return True


def _compare_force(inputs: ReviewInputs, report: ReportEvidence) -> ForceComparison:
    threshold, unit = inputs.min_breaking_force, inputs.breaking_force_unit
    known: dict[str, object] = {"threshold": threshold, "threshold_unit": unit}

    def not_compared(reason: NoComparison, **more: object) -> ForceComparison:
        return ForceComparison(ForceOutcome.NOT_COMPARED, reason, **known, **more)

    if threshold is None:
        return not_compared(NoComparison.NO_THRESHOLD)
    if report.result is None:
        return not_compared(_REPORT_STATE_REASONS[report.state])
    known |= {"column": report.column, "selection": report.selection}
    rows = [m for m in report.result.measurements if m.metric is Metric.BREAKING_FORCE]
    if len(rows) > 1:
        return not_compared(NoComparison.SEVERAL_ROWS)
    measurement = rows[0]
    measured: dict[str, object] = {
        "actual_unit": measurement.unit,
        "cell": None if measurement.cell is None else str(measurement.cell),
        "source_row": _source_row(measurement),
    }
    if measurement.status is not ValueStatus.OK or measurement.value is None:
        reason = _VALUE_STATUS_REASONS.get(measurement.status, NoComparison.NOT_A_NUMBER)
        return not_compared(reason, **measured)
    try:
        # A row is only extracted as breaking force when its unit is cN, so the request is
        # brought into cN. The report value itself is never converted.
        in_report_unit = convert(threshold, unit, _FORCE_UNIT)
    except UnknownUnitError:
        return not_compared(NoComparison.UNKNOWN_UNIT, actual=measurement.value, **measured)
    except IncompatibleUnitsError:
        return not_compared(NoComparison.INCOMPATIBLE_UNIT, actual=measurement.value, **measured)
    # A request converted from another unit can be off by a rounding error in the last digit.
    meets = measurement.value >= in_report_unit or math.isclose(
        measurement.value, in_report_unit, rel_tol=1e-9
    )
    return ForceComparison(
        ForceOutcome.MEETS if meets else ForceOutcome.BELOW,
        threshold_in_report_unit=in_report_unit,
        actual=measurement.value,
        **known,
        **measured,
    )


def _source_row(measurement: Measurement) -> str | None:
    if measurement.label is None:
        return None
    return f"{_one_line(measurement.label)} [{measurement.label_cell}]"


# ---------------------------------------------------------------------------- capabilities


@dataclass(frozen=True)
class CapabilityData:
    """The capability rows the review uses, or why they could not be loaded."""

    yarn: tuple[YarnCapability, ...] = ()
    general: tuple[GeneralCapability, ...] = ()
    error: str | None = None


def load_capability_data() -> CapabilityData:
    """Load the bundled yarn and general capability tables."""
    try:
        return CapabilityData(tuple(load_yarn_capabilities()), tuple(load_general_capabilities()))
    except CapabilityLoadError as exc:  # bundled reference data: the message is not private
        return CapabilityData(error=str(exc))


@dataclass(frozen=True)
class SpecCapability:
    """Whether verified capability rows cover the confirmed count and ply."""

    verified: bool
    #: The verified sewing-thread rows that cover the specification.
    rows: tuple[YarnCapability, ...] = ()
    #: Why it is not verified.
    reason: str | None = None

    @property
    def series(self) -> tuple[str, ...]:
        """The fibre series of ``rows``, without repeats, in table order."""
        return tuple(dict.fromkeys(row.series_en for row in self.rows))

    @property
    def source(self) -> str:
        return ", ".join(f"{row.id} ({row.source})" for row in self.rows)


def _covers(row: YarnCapability, count_ne: float, ply: int) -> bool:
    """A bound that is not stated does not confirm anything, so it does not cover."""
    return (
        row.count_min_ne is not None
        and row.count_max_ne is not None
        and row.count_min_ne <= count_ne <= row.count_max_ne
        and row.ply_options is not None
        and ply in row.ply_options
    )


def _spec_capability(query: SalesQuery, data: CapabilityData) -> SpecCapability:
    if data.error is not None:
        return SpecCapability(False, reason="the capability tables could not be loaded.")
    assert query.spec is not None
    verified = [
        row for row in data.yarn if row.product_type == PRODUCT_TYPE and row.confirmed_by_tech
    ]
    if not verified:
        return SpecCapability(False, reason="no sewing-thread capability row is confirmed.")
    covering = tuple(row for row in verified if _covers(row, query.spec.count_ne, query.spec.ply))
    if covering:
        return SpecCapability(True, covering)
    over_hard_limit = all(
        row.count_max_is_hard_limit
        and row.count_max_ne is not None
        and query.spec.count_ne > row.count_max_ne
        for row in verified
    )
    if over_hard_limit:
        return SpecCapability(
            False, reason="the count is above the confirmed hard limit of the sewing-thread rows."
        )
    return SpecCapability(
        False,
        reason="the count or the ply is outside what the confirmed sewing-thread rows state.",
    )


def check_spec_capability(
    spec: str, capabilities: CapabilityData | None = None
) -> tuple[str, SpecCapability]:
    """What the review states about the sewing-thread specification ``spec`` alone.

    Returns the specification in canonical form (``"Ne 40/2"`` -> ``"40S/2"``) and the same
    :class:`SpecCapability` a :class:`ReviewResult` built for that specification holds: it is
    decided by the same rows and the same rule. For callers that have no inquiry, such as
    the factory tools of :mod:`rfq_copilot.factory_tools`.

    Raises:
        ReviewInputError: ``spec`` is not a usable count and ply.
    """
    try:
        query = SalesQuery.from_text(product_type=PRODUCT_TYPE, spec=spec)  # text only
    except QueryError as exc:
        raise ReviewInputError([f"The specification is not usable: {exc}"]) from None
    if query.spec is None or query.spec_text is None:
        raise ReviewInputError(["The specification is empty."])
    data = capabilities if capabilities is not None else load_capability_data()
    return query.spec_text, _spec_capability(query, data)


@dataclass(frozen=True)
class CompositionRequirement:
    """The fibre composition the buyer requires, and whether capability rows confirm it."""

    #: The requirement as the operator confirmed it, on one line: ``"100% meta-aramid"``.
    required: str
    #: Whether a verified sewing-thread row that covers the specification states exactly it.
    verified: bool
    #: Those rows.
    rows: tuple[YarnCapability, ...] = ()

    @property
    def source(self) -> str:
        return ", ".join(f"{row.id} ({row.source})" for row in self.rows)


def _composition_key(text: str) -> str:
    """Letter case and spacing do not make another composition. Anything else does."""
    return "".join(text.split()).casefold()


def _composition_requirement(
    inputs: ReviewInputs, spec_capability: SpecCapability
) -> CompositionRequirement | None:
    """``None`` when the confirmed fields state no required composition.

    Only the material a verified row states is compared (``"100% Para-aramid"``). The fibre
    series of a row (``"Meta-aramid"``) names a family of products, blends included, so it
    does not confirm an exact composition.
    """
    required = _one_line(inputs.required_composition or "")
    if not required:
        return None
    rows = tuple(
        row
        for row in spec_capability.rows
        if _composition_key(row.material_en) == _composition_key(required)
    )
    return CompositionRequirement(required, bool(rows), rows)


@dataclass(frozen=True)
class LeadTime:
    """The standard lead time, if a verified general capability row states it."""

    verified: bool
    #: The value and unit of the row, e.g. ``"30 days"``, when verified.
    text: str | None = None
    source: str | None = None


def _lead_time(data: CapabilityData) -> LeadTime:
    row = next((row for row in data.general if row.key == LEAD_TIME_KEY), None)
    if row is None or not row.confirmed_by_tech or not row.value or not row.unit:
        return LeadTime(False)
    return LeadTime(True, f"{row.value} {row.unit}", f"{row.key} ({row.source})")


# ---------------------------------------------------------------------------- claims


class ClaimStatus(StrEnum):
    #: Stated by a capability row that the technical team confirmed.
    VERIFIED = "verified"
    #: One tested batch reached the request. Not a guarantee for a future shipment.
    HISTORICAL_BATCH = "historical_batch"
    #: The tested batch is below the request.
    NOT_MET = "not_met"
    NEEDS_CONFIRMATION = "needs_confirmation"
    MANUAL_ENTRY = "manual_entry"


@dataclass(frozen=True)
class Claim:
    """One thing the reply would say, and what supports it. Internal: not for the customer."""

    topic: str
    status: ClaimStatus
    detail: str
    #: Where the support comes from, or ``"none"``.
    source: str = "none"


def _force_text(value: float | None, unit: str | None) -> str:
    return f"{format_number(value)} {unit}" if value is not None else "unknown"


def _claims(
    inputs: ReviewInputs,
    spec_text: str,
    comparison: ForceComparison,
    spec_capability: SpecCapability,
    composition: CompositionRequirement | None,
    lead_time: LeadTime,
) -> tuple[Claim, ...]:
    claims = [
        Claim(
            f"Price per {inputs.quote_unit}",
            ClaimStatus.MANUAL_ENTRY,
            "The price is entered by the salesperson. Nothing is taken from sales records.",
        )
    ]
    if spec_capability.verified:
        claims.append(
            Claim(
                f"Specification {spec_text}",
                ClaimStatus.VERIFIED,
                "Count and ply are within the confirmed sewing-thread capability "
                f"({', '.join(spec_capability.series)}).",
                f"yarn capability {spec_capability.source}",
            )
        )
    else:
        claims.append(
            Claim(
                f"Specification {spec_text}",
                ClaimStatus.NEEDS_CONFIRMATION,
                f"Not verified: {spec_capability.reason}",
            )
        )
    if inputs.color is not None:
        claims.append(
            Claim(
                f"Colour {inputs.color}",
                ClaimStatus.NEEDS_CONFIRMATION,
                "The capability tables hold no colour data. Past sales are not a capability.",
            )
        )
    if comparison.threshold is not None:
        claims.append(_force_claim(comparison, spec_text))
    if composition is not None:
        claims.append(_composition_claim(composition, spec_text))
    elif inputs.asks_composition:
        claims.append(
            Claim(
                "Fibre composition",
                ClaimStatus.NEEDS_CONFIRMATION,
                "The confirmed fields state no fibre. Composition is never derived from a "
                "product name (inquiry, sales record or test report).",
            )
        )
    if inputs.asks_lead_time:
        if lead_time.verified:
            claims.append(
                Claim(
                    "Lead time",
                    ClaimStatus.VERIFIED,
                    f"Standard lead time {lead_time.text}. It is not specific to this order.",
                    f"general capability {lead_time.source}",
                )
            )
        else:
            claims.append(
                Claim(
                    "Lead time",
                    ClaimStatus.NEEDS_CONFIRMATION,
                    "No confirmed capability row states a standard lead time.",
                )
            )
    return tuple(claims)


def _composition_claim(composition: CompositionRequirement, spec_text: str) -> Claim:
    topic = f"Fibre composition {composition.required}"
    if composition.verified:
        return Claim(
            topic,
            ClaimStatus.VERIFIED,
            f"Required by the buyer. A confirmed sewing-thread capability row that covers "
            f"{spec_text} states this composition.",
            f"yarn capability {composition.source}",
        )
    return Claim(
        topic,
        ClaimStatus.NEEDS_CONFIRMATION,
        f"Required by the buyer. No confirmed sewing-thread capability row that covers "
        f"{spec_text} states this exact composition. It is not derived from a fibre series "
        "or a product name.",
    )


def _force_claim(comparison: ForceComparison, spec_text: str) -> Claim:
    requested = _force_text(comparison.threshold, comparison.threshold_unit)
    topic = f"Breaking force of at least {requested}"
    source = f"report cell {comparison.cell}" if comparison.cell else "none"
    manual = ""
    if comparison.manual_selection:
        # The result is labelled: this column was not matched by its header.
        manual = (
            f" Manual column selection: no header of the report matched {spec_text}; the "
            f"operator selected column {comparison.column} and confirmed that it represents "
            f"{spec_text}."
        )
        source = f"{source}; column {comparison.column} selected by hand"
    if comparison.outcome is ForceOutcome.NOT_COMPARED:
        return Claim(
            topic,
            ClaimStatus.NEEDS_CONFIRMATION,
            f"No applicable test result: {comparison.reason_text}{manual}",
            source,
        )
    measured = _force_text(comparison.actual, comparison.actual_unit)
    if comparison.outcome is ForceOutcome.MEETS:
        return Claim(
            topic,
            ClaimStatus.HISTORICAL_BATCH,
            f"The selected batch measured {measured}. This is the result of one tested batch, "
            f"not a guarantee for a future shipment.{manual}",
            source,
        )
    return Claim(
        topic,
        ClaimStatus.NOT_MET,
        f"The selected batch measured {measured}, below the request. Do not confirm it.{manual}",
        source,
    )


# ---------------------------------------------------------------------------- reply draft


def _reply_draft(
    inputs: ReviewInputs,
    spec_text: str,
    comparison: ForceComparison,
    spec_capability: SpecCapability,
    composition: CompositionRequirement | None,
    lead_time: LeadTime,
) -> str:
    """The customer-facing draft. No sales count, no file name, no cell reference, no lot."""
    item = f"{spec_text} {_PRODUCT_LABEL}"
    if inputs.color is not None:
        item = f"{inputs.color} {item}"
    lines = [
        f"Subject: Your inquiry - {item}",
        "",
        "Dear Sir or Madam,",
        "",
        f"Thank you for your inquiry about {item}.",
        "",
        f"Price: {PRICE_PLACEHOLDER} per {inputs.quote_unit}.",
        "",
    ]
    if spec_capability.verified:
        lines.append(
            f"Specification: {spec_text} is within our confirmed sewing-thread production range."
        )
    else:
        what = _to_confirm(f"whether {spec_text} can be produced")
        lines.append(f"Specification: {what}")
    lines.append("")
    if inputs.color is not None:
        lines += [f"Colour: {inputs.color}. {_to_confirm('colour availability')}", ""]
    if comparison.threshold is not None:
        lines += [_reply_force(comparison), ""]
    if composition is not None:
        lines += [_reply_composition(composition, spec_text), ""]
    elif inputs.asks_composition:
        text = f"Fibre composition: {_to_confirm('fibre composition of the quoted thread')}"
        if spec_capability.series:
            text += (
                " For reference, we produce sewing thread in the following fibre series: "
                f"{', '.join(spec_capability.series)}."
            )
        lines += [text, ""]
    if inputs.asks_lead_time:
        if lead_time.verified:
            lines.append(f"Lead time: our standard lead time is {lead_time.text}.")
        else:
            lines.append(f"Lead time: {_to_confirm('lead time')}")
        lines.append("")
    if inputs.asks_sample:
        lines += [f"Sample: {_to_confirm('sample availability for this specification')}", ""]
    if inputs.asks_moq:
        lines += [
            f"Minimum order quantity: {_to_confirm('minimum order quantity for this order')}",
            "",
        ]
    lines += ["Best regards,", "[YOUR NAME]"]
    return "\n".join(lines)


def _reply_composition(composition: CompositionRequirement, spec_text: str) -> str:
    """The buyer's required composition, acknowledged as a requirement."""
    opening = f"Fibre composition: you require {composition.required}."
    if composition.verified:
        return (
            f"{opening} {spec_text} {_PRODUCT_LABEL} in this composition is within our "
            "confirmed production range."
        )
    what = _to_confirm(f"whether the quoted thread is {composition.required}")
    return f"{opening} We have not yet confirmed this composition for the quoted thread. {what}"


def _reply_force(comparison: ForceComparison) -> str:
    requested = _force_text(comparison.threshold, comparison.threshold_unit)
    opening = f"Breaking force: you asked for a minimum of {requested}."
    if comparison.outcome is ForceOutcome.MEETS:
        measured = _force_text(comparison.actual, comparison.actual_unit)
        commitment = _to_confirm("breaking-force commitment for this order")
        return (
            f"{opening} In our test of a previously produced batch of this specification, the "
            f"measured breaking force was {measured}. This is a historical result for that "
            f"batch only and is not a guarantee for future shipments. {commitment}"
        )
    if comparison.outcome is ForceOutcome.BELOW:
        what = _to_confirm(f"whether a minimum of {requested} can be met")
        return f"{opening} We cannot confirm this value at present. {what}"
    what = _to_confirm("breaking force - no applicable test result on file")
    return f"{opening} {what}"


# ---------------------------------------------------------------------------- checklist


def _checklist_force(comparison: ForceComparison) -> str:
    requested = f"客户要求 ≥ {_force_text(comparison.threshold, comparison.threshold_unit)}"
    if comparison.converted and comparison.threshold_in_report_unit is not None:
        in_report_unit = format_number(comparison.threshold_in_report_unit)
        requested += f"（换算为 {in_report_unit} {_FORCE_UNIT}）"
    if comparison.outcome is ForceOutcome.NOT_COMPARED:
        return (
            f"【待确认】断裂强力：{requested}；未能比较：{comparison.reason_text_zh}。请技术确认。"
        )
    measured = (
        f"所选报告该规格批次实测 {_force_text(comparison.actual, comparison.actual_unit)}"
        f"（单元格 {comparison.cell}）"
    )
    if comparison.manual_selection:
        measured += "（人工选择的报告列）"
    if comparison.outcome is ForceOutcome.MEETS:
        return (
            f"【历史批次】断裂强力：{requested}；{measured}，达到要求。"
            "这只是历史批次的检测结果，不是对今后出货的保证；承诺前请技术确认。"
        )
    return (
        f"【未达到】断裂强力：{requested}；{measured}，低于要求。不要向客户确认该指标，请技术确认。"
    )


def _checklist_manual_column(report: ReportEvidence, spec_text: str) -> str:
    return (
        f"【人工选择】检测报告列：报告中没有表头能自动对应 {spec_text} 的列。操作员手动选择了"
        f"表头为 {report.column} 的列，并确认它代表 {spec_text}。"
        "引用该列的检测结果前，请核实这一列确实是该规格。"
    )


def _checklist_lot(result: SpecResult) -> str:
    if not result.lot:
        return "【待确认】批号：报告中未找到批号。"
    lot = describe_fields(result.lot)
    if result.lot_ambiguous:
        return (
            "【批号不明确】报告中的批号没有按规格分列，无法对应到该规格"
            f"（原文：{lot}）。引用前请核实。"
        )
    return f"批号（报告原文）：{lot}。"


def _checklist_composition(composition: CompositionRequirement, spec_text: str) -> str:
    if composition.verified:
        ids = "、".join(row.id for row in composition.rows)
        return (
            f"【已核实】成分：客户要求 {composition.required}。已核实的缝纫线能力表（{ids}）"
            f"写明了这一成分，且覆盖规格 {spec_text}。"
        )
    return (
        f"【待确认】成分：客户要求 {composition.required}。已核实的缝纫线能力表没有写明这一"
        "确切成分，不得根据品名或纤维系列推断。请技术确认后再答复客户。"
    )


def _checklist_sales(sales: SalesEvidence) -> str:
    if sales.state is EvidenceState.NOT_SELECTED:
        return "【内部参考】销售记录：未选择销售工作簿，没有查询。"
    if sales.state is EvidenceState.UNAVAILABLE:
        return "【内部参考】销售记录：所选工作簿无法查询，原因见页面。"
    return (
        f"【内部参考】销售记录：完全匹配且发票有效的记录 {sales.eligible_exact} 行"
        f"（其中数量和单价均为正数的 {sales.eligible_exact_with_quantity_and_price} 行）。"
        "仅供内部参考，不得写入客户回复。"
    )


def _checklist(
    inputs: ReviewInputs,
    spec_text: str,
    sales: SalesEvidence,
    report: ReportEvidence,
    comparison: ForceComparison,
    spec_capability: SpecCapability,
    composition: CompositionRequirement | None,
    lead_time: LeadTime,
) -> tuple[str, ...]:
    """The salesperson's checklist, in Chinese. Internal: not for the customer."""
    items = [f"【人工填写】价格：按 {inputs.quote_unit} 报价，价格需人工填写，系统不提供价格。"]
    if comparison.threshold is not None:
        items.append(_checklist_force(comparison))
    if report.selection is ColumnSelection.MANUAL:
        items.append(_checklist_manual_column(report, spec_text))
    if report.result is not None:
        items.append(_checklist_lot(report.result))
    if composition is not None:
        items.append(_checklist_composition(composition, spec_text))
    elif inputs.asks_composition:
        items.append("【待确认】成分：询盘未写明纤维成分。不得根据品名推断成分，请技术确认后填写。")
    if inputs.asks_lead_time:
        if lead_time.verified:
            items.append(
                f"【已核实】交期：能力表的标准交期为 {lead_time.text}（技术已确认）。"
                "这不是针对本单的交期，本单如有特殊数量或要求请再确认。"
            )
        else:
            items.append("【待确认】交期：能力表中没有已核实的标准交期，请确认。")
    if spec_capability.verified:
        ids = "、".join(row.id for row in spec_capability.rows)
        items.append(f"【已核实】规格：{spec_text} 在已核实的缝纫线能力范围内（能力表 {ids}）。")
    else:
        items.append(f"【待确认】规格：{spec_text} 不在已核实的缝纫线能力范围内，请确认能否生产。")
    if inputs.color is not None:
        items.append(f"【待确认】颜色：{inputs.color}。能力表没有颜色数据，请确认能否供应。")
    items.append(_checklist_sales(sales))
    items.append(
        "发送前：填写价格，处理回复草稿中所有 [TO CONFIRM …] 标记，"
        "并核对报告中的品名、颜色与询盘一致。"
    )
    return tuple(items)


# ---------------------------------------------------------------------------- result


@dataclass(frozen=True)
class ReviewResult:
    """Everything the page shows for one set of confirmed inputs."""

    #: The inputs this result was built from. The result applies to nothing else.
    inputs: ReviewInputs
    #: The specification in canonical form, e.g. ``"30S/3"``.
    spec_text: str
    sales: SalesEvidence
    report: ReportEvidence
    comparison: ForceComparison
    spec_capability: SpecCapability
    #: The composition the buyer requires and whether it is verified, or ``None``.
    composition: CompositionRequirement | None
    lead_time: LeadTime
    claims: tuple[Claim, ...]
    #: Customer-facing draft, in English. The operator edits it before sending.
    reply_draft: str
    #: Internal checklist for the salesperson, in Chinese.
    checklist: tuple[str, ...]

    def is_for(self, inputs: ReviewInputs) -> bool:
        """Whether this result was built from exactly ``inputs`` (inquiry text included)."""
        return self.inputs == inputs


def _validated_query(inputs: ReviewInputs) -> SalesQuery:
    problems = []
    if not inputs.inquiry.strip():
        problems.append("The inquiry is empty.")
    query = None
    try:
        query = SalesQuery.from_text(
            product_type=PRODUCT_TYPE,
            spec=inputs.spec,
            color=inputs.color,
            unit=inputs.quote_unit,
        )
    except QueryError as exc:
        problems.append(f"The fields are not usable: {exc}")
    threshold = inputs.min_breaking_force
    if threshold is not None and not (math.isfinite(threshold) and threshold > 0):
        problems.append("The minimum breaking force must be a number above 0, or left empty.")
    if threshold is not None and not inputs.breaking_force_unit.strip():
        problems.append("Give the unit of the minimum breaking force.")
    if problems or query is None or query.spec_text is None:
        raise ReviewInputError(problems)
    return query


def build_review(inputs: ReviewInputs, capabilities: CapabilityData | None = None) -> ReviewResult:
    """Gather the evidence for ``inputs`` and write the reply draft and the checklist.

    Missing evidence never raises: a file that is not selected, not found or unreadable, a
    specification the report does not have, a column selected by hand that is not confirmed,
    and an unusable measurement all give a result whose claims are marked for confirmation.

    Raises:
        ReviewInputError: the inquiry is empty or a confirmed field is not usable.
    """
    query = _validated_query(inputs)
    spec_text = query.spec_text
    assert spec_text is not None
    data = capabilities if capabilities is not None else load_capability_data()
    sales = _sales_evidence(inputs, query)
    report = _report_evidence(
        inputs.report, spec_text, inputs.report_spec_cell, inputs.report_spec_confirmation
    )
    comparison = _compare_force(inputs, report)
    spec_capability = _spec_capability(query, data)
    composition = _composition_requirement(inputs, spec_capability)
    lead_time = _lead_time(data)
    return ReviewResult(
        inputs=inputs,
        spec_text=spec_text,
        sales=sales,
        report=report,
        comparison=comparison,
        spec_capability=spec_capability,
        composition=composition,
        lead_time=lead_time,
        claims=_claims(inputs, spec_text, comparison, spec_capability, composition, lead_time),
        reply_draft=_reply_draft(
            inputs, spec_text, comparison, spec_capability, composition, lead_time
        ),
        checklist=_checklist(
            inputs, spec_text, sales, report, comparison, spec_capability, composition, lead_time
        ),
    )
