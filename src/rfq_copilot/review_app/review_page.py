"""Streamlit page: review one sewing-thread RFQ. Start it with ``python -m rfq_copilot.review_app``.

The page only arranges widgets. Everything it shows comes from
:mod:`rfq_copilot.rfq_review`, which calls the sales, test-report and capability APIs.

A result never outlives its inputs:

* A result is kept together with the inputs it was built from. On every rerun the inputs on
  screen are compared with them. If anything differs (the inquiry text, a field or a file
  selection), the result is deleted before anything is drawn.
* The confirmation checkbox belongs to one inquiry text. Editing the inquiry gives a new,
  unticked checkbox, and no result is generated until it is ticked again.

The report column (step 2):

* A column whose header states the requested count and ply is used as it is. If several do,
  the operator chooses one. If none does, the operator may select a column by hand and must
  then confirm, with the requested specification, the header as written and its cell on
  screen together, that it represents the requested specification. Until then the breaking
  force stays unknown. A result from such a column is labelled as a manual selection.
* The choice, the manual selection and its confirmation belong to one report and one
  requested specification. When either changes they are gone: the widgets get new keys and
  start empty. The selected cell is checked again against the report when a result is built.

Optional extraction (:mod:`rfq_copilot.inquiry_extraction`):

* The model is called only in the run in which "Extract fields from inquiry" was pressed, and
  only with the inquiry text. Without an API key the button is disabled and the page works as
  before.
* Proposals that passed the checks are written into the fields of step 1, where the operator
  edits them. They are kept with the inquiry they were made for and removed when it changes.
* An extraction is never a confirmation. It gives a new, unticked confirmation checkbox and
  removes the current result. Until the box is ticked, the selected test report is not
  opened for the proposed specification and nothing is generated.
* A failed extraction changes nothing: the fields, the confirmation and the result stay.

Data handling (see ``AGENTS.md``): from the sales workbook the page shows counts only. It
does not log private data. Explicit saves go to the private SQLite review database.
"""

from __future__ import annotations

import hashlib
from datetime import datetime

import streamlit as st

from rfq_copilot import inquiry_extraction as extraction
from rfq_copilot import rfq_review as review
from rfq_copilot.inquiry_extraction import ExtractionOutcome, FieldStatus, Proposal
from rfq_copilot.review_app import LAUNCH_COMMAND, history_panel, local_only_problem
from rfq_copilot.rfq_review import (
    ClaimStatus,
    ColumnSelection,
    EvidenceState,
    ForceOutcome,
    ManualColumnConfirmation,
    ReportEvidence,
    ReportState,
    ReviewInputs,
    ReviewResult,
)
from rfq_copilot.sales_history import COLOR_TERMS
from rfq_copilot.xls_report import Metric, ValueStatus

RESULT_KEY = "review_result"
GENERATED_AT_KEY = "review_generated_at"
GENERATION_KEY = "review_generation"
DISCARDED_KEY = "review_discarded"
#: The checked proposals of the last extraction (an ``ExtractionOutcome``).
EXTRACTION_KEY = "inquiry_extraction"
#: ``(inquiry, message)`` of the last extraction that failed.
EXTRACTION_FAILURE_KEY = "inquiry_extraction_failure"
#: How many extractions filled the fields. Part of the key of the confirmation checkbox.
EXTRACTION_COUNT_KEY = "inquiry_extraction_count"
#: The inquiry was edited after an extraction: the fields may hold values of the old text.
EXTRACTION_STALE_KEY = "inquiry_extraction_stale"
#: ``(report, requested specification)`` that the column widgets of step 2 belong to.
COLUMN_CONTEXT_KEY = "report_column_context"
#: How often that pair changed. Part of the keys of the column widgets, so a choice, a manual
#: selection or its confirmation never carries over to another report or specification.
COLUMN_EPOCH_KEY = "report_column_epoch"

NOT_STATED = "(not stated)"
EXTRACT_LABEL = "Extract fields from inquiry"
REQUIRED_COMPOSITION_LABEL = "Fibre composition the buyer requires"
ASKS_SAMPLE_LABEL = "Asks for a sample"
ASKS_MOQ_LABEL = "Asks for the minimum order quantity"

_METRIC_LABELS = {
    Metric.BREAKING_FORCE: "breaking force",
    Metric.BREAKING_TENACITY: "breaking tenacity",
    Metric.ELONGATION_AT_BREAK: "elongation at break",
}
_VALUE_NOTES = {
    ValueStatus.NO_ROW: "unknown (no row with this label and unit)",
    ValueStatus.EMPTY: "unknown (empty cell)",
    ValueStatus.NOT_NUMERIC: "unknown (not a number)",
}
_COLUMN_SELECTION_LABELS = {
    ColumnSelection.MATCHED: "Its header states the requested count and ply",
    ColumnSelection.CHOSEN: "Chosen by you among the columns whose header states it",
    ColumnSelection.MANUAL: "MANUAL SELECTION: selected by hand and confirmed by you",
}
_CLAIM_LABELS = {
    ClaimStatus.VERIFIED: "Verified capability",
    ClaimStatus.HISTORICAL_BATCH: "Historical batch, not a guarantee",
    ClaimStatus.NOT_MET: "Below the request",
    ClaimStatus.NEEDS_CONFIRMATION: "To confirm",
    ClaimStatus.MANUAL_ENTRY: "Manual entry",
}


# ---------------------------------------------------------------------------- inputs


def _field_defaults() -> dict[str, object]:
    """The widget values of the first screen: the fields of the example inquiry."""
    example = review.example_inputs()
    return {
        "spec": example.spec,
        "color": example.color or NOT_STATED,
        "quote_unit": example.quote_unit,
        "has_min_breaking_force": example.min_breaking_force is not None,
        "min_breaking_force": example.min_breaking_force or 0.0,
        "breaking_force_unit": example.breaking_force_unit,
        "asks_composition": example.asks_composition,
        "asks_lead_time": example.asks_lead_time,
        "required_composition": example.required_composition or "",
    }


def _confirmation_key(inquiry: str) -> str:
    """The key of the confirmation checkbox: one per inquiry text and per extraction."""
    digest = hashlib.sha256(inquiry.encode("utf-8")).hexdigest()[:16]
    return f"confirm_{digest}_{st.session_state.get(EXTRACTION_COUNT_KEY, 0)}"


def _fields_confirmed(inquiry: str) -> bool:
    return bool(st.session_state.get(_confirmation_key(inquiry), False))


def _inquiry_and_fields() -> ReviewInputs:
    example = review.example_inputs()
    st.header("1. Inquiry and fields")
    inquiry = st.text_area(
        "Original inquiry",
        value=example.inquiry,
        height=110,
        key="inquiry",
        help="Starts with a fictional example. Replace it with the customer's text.",
    )
    # The fields get their values through the session state, so that an extraction can fill
    # them in before they are drawn.
    for key, value in _field_defaults().items():
        if key not in st.session_state:
            st.session_state[key] = value
    can_extract = _extraction(inquiry)
    if can_extract:
        st.info(
            "**The fields below are confirmed by you.** They start with the values of the "
            "example inquiry and do not change when you edit the inquiry. "
            f'"{EXTRACT_LABEL}" proposes values for them, each with the phrase of the '
            "inquiry it was read from. A proposal is not a confirmation: read the inquiry, "
            "correct each field, then confirm in step 3."
        )
    else:
        st.info(
            "**The fields below are manually confirmed in this version.** Nothing is read "
            "out of the inquiry text. The fields start with the values of the example "
            "inquiry and do not change when you edit the inquiry: read the inquiry, then "
            "correct each field."
        )
    first = st.columns(4)
    first[0].text_input(
        "Product type",
        value="sewing thread",
        disabled=True,
        key="product_type",
        help="This version reviews sewing-thread inquiries only.",
    )
    spec = first[1].text_input(
        "Specification (count and ply)",
        key="spec",
        help="For example 30S/3 or Ne 30/3. A bare 30/3 is ambiguous and is not accepted.",
    )
    color = first[2].selectbox("Colour", [NOT_STATED, *COLOR_TERMS], key="color")
    quote_unit = first[3].text_input("Price asked per", key="quote_unit")

    second = st.columns(4)
    has_threshold = second[0].checkbox(
        "The inquiry states a minimum breaking force", key="has_min_breaking_force"
    )
    threshold = second[1].number_input(
        "Minimum breaking force",
        min_value=0.0,
        step=50.0,
        key="min_breaking_force",
        disabled=not has_threshold,
    )
    force_unit = second[2].text_input(
        "Unit of the minimum",
        key="breaking_force_unit",
        disabled=not has_threshold,
        help="A force unit, written exactly: cN, N or lbf.",
    )
    asks_composition = second[3].checkbox("Asks for the fibre composition", key="asks_composition")
    asks_lead_time = second[3].checkbox("Asks for the lead time", key="asks_lead_time")
    inquiry_key = hashlib.sha256(inquiry.encode("utf-8")).hexdigest()[:16]
    asks_sample = second[3].checkbox(ASKS_SAMPLE_LABEL, key=f"asks_sample_{inquiry_key}")
    asks_moq = second[3].checkbox(ASKS_MOQ_LABEL, key=f"asks_moq_{inquiry_key}")
    required_composition = st.columns(2)[0].text_input(
        REQUIRED_COMPOSITION_LABEL,
        key="required_composition",
        placeholder=NOT_STATED,
        help=(
            "Only when the inquiry states the composition it wants: enter it as written, for "
            "example 100% meta-aramid. The reply draft repeats it as the buyer's requirement "
            "and says whether it is confirmed. Leave it empty when the inquiry only asks "
            "which composition or materials are available: that is the checkbox above."
        ),
    )
    if has_threshold and not review.is_force_unit(force_unit.strip()):
        st.warning(
            "The unit of the minimum is not a force unit this page can compare (cN, N, lbf, "
            "written exactly). The request will not be compared with the report."
        )

    # After an extraction the report is opened only for fields the operator has confirmed.
    proposed_only = bool(st.session_state.get(EXTRACTION_COUNT_KEY)) and not _fields_confirmed(
        inquiry
    )
    sales_workbook, header_row, report, spec_cell, column_confirmation = _evidence_files(
        spec.strip(), proposed_only
    )
    return ReviewInputs(
        inquiry=inquiry,
        spec=spec.strip(),
        color=None if color == NOT_STATED else color,
        quote_unit=quote_unit.strip(),
        min_breaking_force=float(threshold) if has_threshold else None,
        breaking_force_unit=force_unit.strip(),
        asks_composition=asks_composition,
        asks_lead_time=asks_lead_time,
        asks_sample=asks_sample,
        asks_moq=asks_moq,
        required_composition=" ".join(required_composition.split()) or None,
        sales_workbook=sales_workbook,
        sales_header_row=int(header_row),
        report=report,
        report_spec_cell=spec_cell,
        report_spec_confirmation=column_confirmation,
    )


# ---------------------------------------------------------------------------- extraction


def _extraction(inquiry: str) -> bool:
    """The optional extraction button and its outcome. Returns whether it is available.

    Runs before the fields are drawn. The model is called only when the button was pressed.
    """
    state = st.session_state
    outcome: ExtractionOutcome | None = state.get(EXTRACTION_KEY)
    if outcome is not None and not outcome.is_for(inquiry):
        # The proposals were made for another text.
        del state[EXTRACTION_KEY]
        state[EXTRACTION_STALE_KEY] = True
    failure: tuple[str, str] | None = state.get(EXTRACTION_FAILURE_KEY)
    if failure is not None and failure[0] != inquiry:
        del state[EXTRACTION_FAILURE_KEY]

    configured = extraction.is_configured()
    clicked = st.button(
        EXTRACT_LABEL, key="extract", disabled=not configured or not inquiry.strip()
    )
    if configured:
        st.caption(
            "Optional. Sends the inquiry text above, and nothing else, to the model "
            f"{extraction.configured_model()}. No file name, path, sales figure, test report "
            "or other content of this page is sent. The proposals go into the fields below, "
            "which you check and confirm."
        )
    else:
        st.caption(
            f"Optional, and switched off: {extraction.API_KEY_ENV_VAR} is not set, so the "
            "inquiry is not sent anywhere. Fill in the fields below yourself. To switch it "
            "on, see the README."
        )
    if clicked:
        _run_extraction(inquiry)

    if state.get(EXTRACTION_FAILURE_KEY) is not None:
        st.warning(
            f"Extraction did not work: {state[EXTRACTION_FAILURE_KEY][1]} Nothing was "
            "changed. Fill in the fields below yourself."
        )
    if state.get(EXTRACTION_KEY) is not None:
        _show_extraction(state[EXTRACTION_KEY])
    elif state.get(EXTRACTION_STALE_KEY):
        st.warning(
            "The inquiry changed after the last extraction. Its proposals were for the "
            "earlier text and were removed. The fields below may still hold the earlier "
            "values: extract again, or correct each field."
        )
    return configured


def _run_extraction(inquiry: str) -> None:
    """Call the model for ``inquiry`` (the button was pressed) and fill the fields in."""
    state = st.session_state
    state.pop(EXTRACTION_FAILURE_KEY, None)
    try:
        with st.spinner("Asking the model for the fields of this inquiry..."):
            outcome = extraction.extract_fields(inquiry)
    except extraction.ExtractionError as exc:  # its message is a fixed text
        state[EXTRACTION_FAILURE_KEY] = (inquiry, str(exc))
        return
    except Exception as exc:  # whatever went wrong, the page goes on by hand
        message = f"The extraction failed ({type(exc).__name__})."
        state[EXTRACTION_FAILURE_KEY] = (inquiry, message)
        return
    _fill_fields(outcome)
    state[EXTRACTION_KEY] = outcome
    state[EXTRACTION_STALE_KEY] = False
    # Proposed fields are not confirmed fields: a new, unticked confirmation checkbox, and
    # no result from before.
    state[EXTRACTION_COUNT_KEY] = state.get(EXTRACTION_COUNT_KEY, 0) + 1
    if state.pop(RESULT_KEY, None) is not None:
        state[DISCARDED_KEY] = True


def _fill_fields(outcome: ExtractionOutcome) -> None:
    """Write the proposals into the field widgets. A field for manual review is not touched."""
    state = st.session_state
    if outcome.spec.status is FieldStatus.PROPOSED:
        state["spec"] = outcome.spec.value
    if outcome.color.status is not FieldStatus.MANUAL_REVIEW:
        state["color"] = outcome.color.value or NOT_STATED
    if outcome.quote_unit.status is FieldStatus.PROPOSED:
        state["quote_unit"] = outcome.quote_unit.value
    force = outcome.min_breaking_force
    if force.status is FieldStatus.PROPOSED and force.value is not None:
        state["has_min_breaking_force"] = True
        state["min_breaking_force"] = float(force.value.value)
        state["breaking_force_unit"] = force.value.unit
    elif force.status is FieldStatus.NOT_STATED:
        # The inquiry states no minimum: nothing of an earlier threshold is kept.
        state["has_min_breaking_force"] = False
        state["min_breaking_force"] = 0.0
        state["breaking_force_unit"] = ""
    for key, asked in (
        ("asks_composition", outcome.asks_composition),
        ("asks_lead_time", outcome.asks_lead_time),
    ):
        if asked.status is not FieldStatus.MANUAL_REVIEW:
            state[key] = asked.status is FieldStatus.PROPOSED


def _proposal_row(field: str, proposal: Proposal, value: str, cleared: str) -> dict[str, str]:
    if proposal.status is FieldStatus.PROPOSED:
        return {
            "Field": field,
            "Proposed value": value,
            "Source phrase in the inquiry": proposal.source_phrase or "",
            "Status": "Proposed. Check it.",
        }
    if proposal.status is FieldStatus.NOT_STATED:
        return {
            "Field": field,
            "Proposed value": cleared,
            "Source phrase in the inquiry": "none",
            "Status": "Not stated in the inquiry. Field cleared.",
        }
    return {
        "Field": field,
        "Proposed value": "none",
        "Source phrase in the inquiry": "none",
        "Status": f"Manual review: {proposal.reason} Field not changed.",
    }


def _show_extraction(outcome: ExtractionOutcome) -> None:
    force = outcome.min_breaking_force
    force_text = (
        f"{review.format_number(force.value.value)} {force.value.unit}"
        if force.value is not None
        else ""
    )
    rows = {
        "Specification": (outcome.spec, outcome.spec.value or "", ""),
        "Colour": (outcome.color, outcome.color.value or "", NOT_STATED),
        "Price asked per": (outcome.quote_unit, outcome.quote_unit.value or "", ""),
        "Minimum breaking force": (force, force_text, "no minimum"),
        "Asks for the fibre composition": (outcome.asks_composition, "yes", "no"),
        "Asks for the lead time": (outcome.asks_lead_time, "yes", "no"),
    }
    st.table([_proposal_row(field, *row) for field, row in rows.items()])
    st.caption(
        f"Proposed by {outcome.model} for the inquiry above. Each source phrase was found "
        "word for word in the inquiry. The proposals are in the fields below and are not "
        "confirmed: compare each one with its phrase, correct the field if needed, then "
        "confirm in step 3."
    )
    st.caption(
        f'"{REQUIRED_COMPOSITION_LABEL}" is not proposed and was not changed: if the inquiry '
        "states a composition it wants (for example 100% meta-aramid), enter it yourself, "
        "and clear the field if it holds the value of an earlier inquiry."
    )
    st.caption(
        f'"{ASKS_SAMPLE_LABEL}" and "{ASKS_MOQ_LABEL}" are not proposed and were not changed: '
        "an empty box does not mean that the inquiry does not ask. Tick each one yourself if "
        "the inquiry asks for it."
    )
    manual = [field for field, row in rows.items() if row[0].status is FieldStatus.MANUAL_REVIEW]
    if manual:
        st.warning(
            f"Left for manual review: {', '.join(manual)}. These fields were not changed and "
            "may not match the inquiry. Fill them in from the inquiry."
        )


def _evidence_files(
    spec: str, proposed_only: bool
) -> tuple[str | None, int, str | None, str | None, ManualColumnConfirmation | None]:
    """The file selections. ``proposed_only``: the fields are extracted and not yet confirmed."""
    st.header("2. Local evidence files")
    left, right = st.columns(2)
    with left:
        st.subheader("Sales workbook")
        sales = review.list_sales_workbooks()
        if sales.error is not None:
            st.warning(f"Sales folder: {sales.error}")
        elif not sales.names:
            st.warning("The configured sales folder holds no .xlsx workbook.")
        sales_workbook = st.selectbox(
            "Workbook in the sales folder (.xlsx)",
            sales.names,
            index=None,
            placeholder="Select a workbook",
            key="sales_workbook",
            disabled=not sales.names,
        )
        header_row = st.number_input(
            "Row that holds the column names",
            min_value=1,
            value=1,
            step=1,
            key="sales_header_row",
        )
        st.caption(
            "Only sheet 信息汇总表 is read, and only to count lines. No row, customer, invoice "
            "number, price or quantity is shown."
        )
    with right:
        st.subheader("Test report")
        reports = review.list_test_reports()
        if reports.error is not None:
            st.warning(f"Test-report folder: {reports.error}")
        elif not reports.names:
            st.warning("The configured test_reports folder holds no legacy .xls report.")
        report = st.selectbox(
            "Report in the test_reports folder (.xls)",
            reports.names,
            index=None,
            placeholder="Select a report",
            key="report",
            disabled=not reports.names,
        )
        spec_cell, column_confirmation = None, None
        opened = report is not None and not proposed_only
        # Aliases of one specification ("40S/2", "Ne 40/2") are one context.
        _column_context((report, review.canonical_spec(spec) or spec) if opened else None)
        if report is not None and proposed_only:
            st.info(
                "The fields were filled in by an extraction. The report is opened once you "
                "have confirmed them in step 3."
            )
        elif report is not None:
            spec_cell, column_confirmation = _report_column(report, spec)
    return sales_workbook, int(header_row), report, spec_cell, column_confirmation


def _column_context(context: tuple[str, str] | None) -> None:
    """Start the column widgets afresh when the report or the requested specification changed.

    ``None``: no report is open. A choice made before does not come back with the report.
    """
    state = st.session_state
    if state.get(COLUMN_CONTEXT_KEY) != context:
        state[COLUMN_CONTEXT_KEY] = context
        state[COLUMN_EPOCH_KEY] = state.get(COLUMN_EPOCH_KEY, 0) + 1


def _report_column(report: str, spec: str) -> tuple[str | None, ManualColumnConfirmation | None]:
    """Show whether ``report`` covers ``spec``.

    Returns the chosen header cell, if the operator has to choose one, and the confirmation
    of a column selected by hand.
    """
    found = review.report_spec_choices(report, spec)
    epoch = st.session_state.get(COLUMN_EPOCH_KEY, 0)
    if found.state is ReportState.OK:
        st.success(f"Specification column for {spec}: {found.choices[0].label}")
        return None, None
    if found.state is ReportState.SPEC_AMBIGUOUS:
        st.warning(f"{len(found.choices)} columns of this report match {spec}. Choose one.")
        labels = {choice.cell: choice.label for choice in found.choices}
        cell = st.selectbox(
            "Specification column",
            list(labels),
            index=None,
            format_func=labels.__getitem__,
            placeholder="Select a column",
            key=f"report_spec_cell_{epoch}",
        )
        return cell, None
    if found.state is ReportState.SPEC_NOT_FOUND:
        available = ", ".join(found.available_specs)
        st.warning(f"This report has no column for {spec}. Specifications found: {available}.")
        return _manual_column(report, spec, found, epoch)
    st.error(f"Test report: {found.message}")
    return None, None


def _manual_column(
    report: str, spec: str, found: ReportEvidence, epoch: int
) -> tuple[str | None, ManualColumnConfirmation | None]:
    """Optional: a column selected by hand, and the confirmation that it is the specification."""
    requested = review.canonical_spec(spec)
    if requested is None or not found.selectable:
        return None, None  # nothing to select for, or every header states another yarn count
    labels = {choice.cell: choice.label for choice in found.selectable}
    cell = st.selectbox(
        f"Optional: select the column that holds {requested}",
        list(labels),
        index=None,
        format_func=labels.__getitem__,
        placeholder="No column selected",
        key=f"report_manual_cell_{epoch}",
        help=(
            "Only if you know that a column of this report is this specification although "
            "its header is written differently. A column whose header states another count "
            "and ply is not offered."
        ),
    )
    if cell is None:
        st.caption("No column is selected: the breaking force of this specification is unknown.")
        return None, None
    header = next(choice.text for choice in found.selectable if choice.cell == cell)
    st.table(
        [
            {
                "Requested specification": requested,
                "Report header as written": header,
                "Header cell": cell,
            }
        ]
    )
    digest = hashlib.sha256(f"{cell}\n{header}".encode()).hexdigest()[:16]
    confirmed = st.checkbox(
        f"I confirm that the column with header cell {cell}, shown above, represents the "
        f"requested specification {requested}.",
        # Another column, or another header in that cell, is another checkbox.
        key=f"report_manual_confirm_{epoch}_{digest}",
    )
    if not confirmed:
        st.info(
            "Not confirmed: the breaking force stays unknown. The header of this column does "
            "not state the requested count and ply, so it is used only once you confirm it."
        )
        return cell, None
    st.caption("Manual selection. The result will say that this column was selected by hand.")
    return cell, ManualColumnConfirmation(report=report, spec=requested, cell=cell, header=header)


# ---------------------------------------------------------------------------- generate


def _drop_result_if_inputs_changed(inputs: ReviewInputs) -> None:
    result: ReviewResult | None = st.session_state.get(RESULT_KEY)
    if result is not None and not result.is_for(inputs):
        del st.session_state[RESULT_KEY]
        st.session_state[DISCARDED_KEY] = True


def _confirm_and_generate(inputs: ReviewInputs) -> None:
    st.header("3. Confirm and generate")
    # The checkbox belongs to this exact inquiry text. Another text is another checkbox,
    # which starts unticked.
    # After an extraction it is a new checkbox as well.
    confirmed = st.checkbox(
        "I have read the inquiry above and confirm that the fields in step 1 match it.",
        key=_confirmation_key(inputs.inquiry),
    )
    clicked = st.button("Generate result", type="primary", key="generate", disabled=not confirmed)
    if not clicked:
        return
    if not confirmed:  # a click that arrives together with an edit of the inquiry
        st.warning("The inquiry changed. Confirm the fields for it before generating a result.")
        return
    try:
        result = review.build_review(inputs)
    except review.ReviewInputError as exc:
        for problem in exc.problems:
            st.error(problem)
        return
    st.session_state[RESULT_KEY] = result
    st.session_state[GENERATED_AT_KEY] = datetime.now().strftime("%H:%M:%S")
    st.session_state[GENERATION_KEY] = st.session_state.get(GENERATION_KEY, 0) + 1
    st.session_state[DISCARDED_KEY] = False
    st.session_state[EXTRACTION_STALE_KEY] = False


# ---------------------------------------------------------------------------- result


def _show_sales(result: ReviewResult) -> None:
    st.subheader("Sales history (internal, counts only)")
    sales = result.sales
    if sales.state is not EvidenceState.OK:
        st.warning(f"No sales counts: {sales.message}")
        return
    columns = st.columns(4)
    columns[0].metric("Eligible exact matches", sales.eligible_exact)
    columns[1].metric(
        "of these, with quantity and unit price", sales.eligible_exact_with_quantity_and_price
    )
    columns[2].metric("Exact matches, invoice status to check", sales.exact_status_review)
    columns[3].metric("Eligible, no colour stated", sales.eligible_color_unknown)
    inputs = result.inputs
    criteria = ", ".join(
        part
        for part in ("sewing thread", result.spec_text, inputs.color, inputs.quote_unit)
        if part
    )
    st.caption(
        f"Lines of the summary sheet that match: {criteria}. {sales.data_rows} data rows read. "
        "Eligible means invoice status 正常 and 是否正数发票 = 是. "
        "Internal: these counts do not go into the reply."
    )


def _measurement_rows(result: ReviewResult) -> list[dict[str, str]]:
    assert result.report.result is not None
    rows = []
    for m in result.report.result.measurements:
        value = (
            review.format_number(m.value)
            if m.status is ValueStatus.OK and m.value is not None
            else _VALUE_NOTES[m.status]
        )
        if m.status is ValueStatus.NOT_NUMERIC and m.raw_text:
            value = f"unknown (cell holds {' '.join(m.raw_text.split())!r})"
        rows.append(
            {
                "Metric": _METRIC_LABELS[m.metric],
                "Value": value,
                "Unit": m.unit or "n/a",
                "Cell": str(m.cell) if m.cell is not None else "n/a",
                "Source row": (
                    f"{' '.join(m.label.split())} [{m.label_cell}]"
                    if m.label is not None
                    else "n/a"
                ),
            }
        )
    return rows


def _show_report(result: ReviewResult) -> None:
    st.subheader("Test report evidence (historical batch)")
    report = result.report
    if report.result is None:
        st.warning(f"No measurement: {report.message}")
        if report.available_specs:
            st.caption("Specifications in the report: " + ", ".join(report.available_specs))
        return
    spec = report.result
    st.caption(
        f"Requested specification {result.spec_text}. Report column, as written: "
        f"{report.column}. {_COLUMN_SELECTION_LABELS[report.selection]}."
    )
    if report.selection is ColumnSelection.MANUAL:
        st.warning(
            f"**Manual column selection.** No header of this report states {result.spec_text}. "
            f"You selected column {report.column} and confirmed that it represents "
            f"{result.spec_text}. The measurements below are from that column."
        )
    as_written = {
        "Specification": f"{' '.join(spec.spec.text.split())} [{spec.spec.cell}]",
        "Product": review.describe_fields(spec.product) or "not found in the report",
        "Colour": review.describe_fields(spec.color) or "not found in the report",
        "Lot": review.describe_fields(spec.lot) or "not found in the report",
        "Test date": review.describe_fields(spec.test_date) or "not found in the report",
    }
    st.table(
        [
            {"Field": name, "As written in the report [cell]": text}
            for name, text in as_written.items()
        ]
    )
    if spec.lot_ambiguous:
        st.warning(
            "**Lot ambiguous.** The lot text is not split by specification column, so it "
            "cannot be assigned to this specification. The raw text is shown above."
        )
    elif not spec.lot:
        st.warning("**No lot.** The report states no lot for this specification.")
    st.table(_measurement_rows(result))
    st.caption(
        "Values are shown in the unit of their row, unconverted. Product and colour are shown "
        "as written; nothing is derived from them, in particular no fibre composition."
    )
    for warning in report.warnings:
        st.warning(f"Report: {warning}")
    if report.skipped_rows:
        with st.expander(f"Similar rows that are not used ({len(report.skipped_rows)})"):
            for row in report.skipped_rows:
                st.write(f"{row.label_cell}  {' '.join(row.label.split())}: {row.reason}")


def _show_comparison(result: ReviewResult) -> None:
    st.subheader("Requested minimum breaking force and the selected batch")
    comparison = result.comparison
    if comparison.threshold is None:
        st.info("No minimum breaking force is entered, so nothing is compared.")
        return
    requested = f"{review.format_number(comparison.threshold)} {comparison.threshold_unit}"
    measured = (
        f"{review.format_number(comparison.actual)} {comparison.actual_unit}"
        if comparison.actual is not None
        else "unknown"
    )
    columns = st.columns(3)
    columns[0].metric("Requested minimum", requested)
    columns[1].metric("Selected batch measured", measured)
    columns[2].metric("Report cell", comparison.cell or "n/a")
    if comparison.converted and comparison.threshold_in_report_unit is not None:
        st.caption(
            f"The request of {requested} is "
            f"{review.format_number(comparison.threshold_in_report_unit)} cN in the unit of "
            "the report. The report value is not converted."
        )
    if comparison.manual_selection:
        st.warning(
            f"Manual selection: the measurement is from column {comparison.column}, which you "
            f"selected by hand and confirmed as {result.spec_text}."
        )
    if comparison.outcome is ForceOutcome.MEETS:
        st.success(
            f"The selected batch reached the requested minimum: {measured} against {requested} "
            f"(cell {comparison.cell}). This is the result of one tested batch. It is not a "
            "guarantee for a future shipment."
        )
    elif comparison.outcome is ForceOutcome.BELOW:
        st.error(
            f"The selected batch is below the requested minimum: {measured} against "
            f"{requested} (cell {comparison.cell}). Do not confirm this value to the customer."
        )
    else:
        st.warning(f"Not compared: {comparison.reason_text}")


def _show_claims(result: ReviewResult) -> None:
    st.subheader("What the reply can say")
    st.table(
        [
            {
                "Topic": claim.topic,
                "Status": _CLAIM_LABELS[claim.status],
                "Basis": claim.detail,
                "Source": claim.source,
            }
            for claim in result.claims
        ]
    )


def _show_result(inputs: ReviewInputs) -> None:
    st.header("4. Result")
    result: ReviewResult | None = st.session_state.get(RESULT_KEY)
    if result is None or not result.is_for(inputs):
        if st.session_state.get(DISCARDED_KEY):
            st.warning(
                "The inquiry, a field or a file selection changed after the last result was "
                "generated. That result no longer applies and was removed. Confirm the fields "
                "and generate a new one."
            )
        else:
            st.info("No result yet. Confirm the fields in step 3 and generate one.")
        return
    st.caption(
        f"Generated at {st.session_state.get(GENERATED_AT_KEY, '')} for the inquiry, fields "
        "and files shown above."
    )
    _show_sales(result)
    _show_report(result)
    _show_comparison(result)
    _show_claims(result)

    draft, checklist = st.columns([3, 2])
    with draft:
        st.subheader("Reply draft (English, editable)")
        st.text_area(
            "Reply draft",
            value=result.reply_draft,
            height=520,
            # A new result gets a new editor, so edits to an older draft cannot carry over.
            key=f"reply_draft_{st.session_state.get(GENERATION_KEY, 0)}",
            label_visibility="collapsed",
        )
        st.caption(
            "For the customer. It holds no sales count, no invoice detail, no file name and no "
            "cell reference. Enter the price and settle every [TO CONFIRM ...] before sending."
        )
    with checklist:
        st.subheader("销售核对清单（仅限内部）")
        st.markdown("\n".join(f"{n}. {item}" for n, item in enumerate(result.checklist, start=1)))


def main() -> None:
    st.set_page_config(page_title="RFQ review (local)", layout="wide")
    problem = local_only_problem()
    if problem is not None:
        st.error(
            f"This page is for this computer only and will not start: {problem} "
            "Stop it and start it with the command below."
        )
        st.code(LAUNCH_COMMAND, language=None)
        return
    st.title("RFQ review: sewing thread")
    if extraction.is_configured():
        network = (
            f"Runs on this computer only. Drafts can be saved locally. Nothing is sent except when "
            f'you press "{EXTRACT_LABEL}": that sends the inquiry text, and only that, to '
            "the configured model. "
        )
    else:
        network = (
            "Runs on this computer only. No model calls, no uploads. Drafts can be saved locally. "
        )
    st.caption(
        network + "Test results describe one tested batch: they are not a guarantee for a "
        "future shipment."
    )
    inputs = _inquiry_and_fields()
    _drop_result_if_inputs_changed(inputs)
    _confirm_and_generate(inputs)
    _show_result(inputs)
    result = st.session_state.get(RESULT_KEY)
    generation = st.session_state.get(GENERATION_KEY, 0)
    editor = st.session_state.get(f"reply_draft_{generation}", "")
    outcome = st.session_state.get(EXTRACTION_KEY)
    model = outcome.model if outcome and outcome.is_for(inputs.inquiry) else None
    history_panel.show(result, editor, model)


main()
