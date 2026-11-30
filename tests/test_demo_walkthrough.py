"""The demo walkthrough as a test: one inquiry, two synthetic test reports, one saved edit.

The inquiry is the built-in fictional example: white 30S/3 sewing thread with a breaking force
of at least 1,500 cN. Report A holds a batch that reached it and report B a batch that did not,
with a lot text that cannot be assigned to the specification. Everything is written by
``scripts/make_synthetic_example.py`` into ``tmp_path``.

The page is run in-process with Streamlit's ``AppTest``. No API key is set and the model
client is replaced by one that fails the test if it is ever built, so the whole walkthrough
is the path without a model.

Nothing here depends on the capability tables, so the same file passes in the private
repository and in the exported demo, whose capability tables are invented.
"""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import pytest
from streamlit import config
from streamlit.testing.v1 import AppTest

from rfq_copilot import inquiry_extraction, xls_report
from rfq_copilot import review_history as history
from rfq_copilot.review_app import PAGE
from rfq_copilot.rfq_review import (
    EXAMPLE_INQUIRY,
    ClaimStatus,
    ForceOutcome,
    ReviewResult,
    build_review,
    example_inputs,
)
from rfq_copilot.xls_report import Metric

REQUESTED = "1,500 cN"
MEASURED_A = "1,850 cN"
MEASURED_B = "1,320 cN"
CELL = "总!E6"

DRAFT_FORCE_A = (
    "Breaking force: you asked for a minimum of 1,500 cN. In our test of a previously produced "
    "batch of this specification, the measured breaking force was 1,850 cN. This is a "
    "historical result for that batch only and is not a guarantee for future shipments. "
    "[TO CONFIRM: breaking-force commitment for this order]"
)
DRAFT_FORCE_B = (
    "Breaking force: you asked for a minimum of 1,500 cN. We cannot confirm this value at "
    "present. [TO CONFIRM: whether a minimum of 1,500 cN can be met]"
)

CONFIRM_LABEL = "I have read the inquiry above and confirm that the fields in step 1 match it."
RESULT_REMOVED = "That result no longer applies and was removed."
LOCAL_ONLY = {"server.address": "localhost", "browser.gatherUsageStats": False}


def review(report: str) -> ReviewResult:
    return build_review(replace(example_inputs(), report=report))


def force_claim(result: ReviewResult):
    (claim,) = [c for c in result.claims if c.topic.startswith("Breaking force")]
    return claim


# ---------------------------------------------------------------------------- the fixtures


def test_the_inquiry_is_the_built_in_example() -> None:
    inputs = example_inputs()
    assert inputs.inquiry == EXAMPLE_INQUIRY
    assert "white 30S/3 sewing thread" in EXAMPLE_INQUIRY
    assert "at least 1,500 cN" in EXAMPLE_INQUIRY
    assert (inputs.spec, inputs.color, inputs.quote_unit) == ("30S/3", "white", "kg")
    assert (inputs.min_breaking_force, inputs.breaking_force_unit) == (1500.0, "cN")


def test_the_two_reports_hold_the_values_the_walkthrough_names(
    private_dir: Path, example: ModuleType
) -> None:
    measured, lots = {}, {}
    for name in (example.REPORT_A, example.REPORT_B):
        _, (column,) = xls_report.lookup(name, "30S/3")
        (force,) = [m for m in column.measurements if m.metric is Metric.BREAKING_FORCE]
        measured[name] = (force.value, force.unit, str(force.cell))
        lots[name] = (column.lot_ambiguous, [str(v.cell) for v in column.lot])
    assert measured == {
        example.REPORT_A: (1850.0, "cN", CELL),
        example.REPORT_B: (1320.0, "cN", CELL),
    }
    # Report A has one lot cell per specification column. Report B has one lot text for all.
    assert lots == {
        example.REPORT_A: (False, ["总!E5"]),
        example.REPORT_B: (True, ["总!B5"]),
    }


# ---------------------------------------------------------------------------- the logic


def test_report_a_is_a_historical_batch_result_and_not_a_promise(
    private_dir: Path, example: ModuleType
) -> None:
    result = review(example.REPORT_A)
    comparison = result.comparison
    assert comparison.outcome is ForceOutcome.MEETS
    assert (comparison.threshold, comparison.threshold_unit) == (1500.0, "cN")
    assert (comparison.actual, comparison.actual_unit, comparison.cell) == (1850.0, "cN", CELL)
    assert force_claim(result).status is ClaimStatus.HISTORICAL_BATCH
    assert force_claim(result).source == f"report cell {CELL}"
    assert DRAFT_FORCE_A in result.reply_draft.splitlines()


def test_report_b_is_below_the_request_and_the_draft_confirms_nothing(
    private_dir: Path, example: ModuleType
) -> None:
    result = review(example.REPORT_B)
    comparison = result.comparison
    assert comparison.outcome is ForceOutcome.BELOW
    assert (comparison.actual, comparison.actual_unit, comparison.cell) == (1320.0, "cN", CELL)
    assert force_claim(result).status is ClaimStatus.NOT_MET
    assert result.report.result is not None and result.report.result.lot_ambiguous
    assert DRAFT_FORCE_B in result.reply_draft.splitlines()

    # For the salesperson only: the measured value, its cell and the lot text.
    internal = "\n".join(result.checklist)
    assert "1,320 cN" in internal and CELL in internal
    assert example.REPORT_B_LOT_TEXT in internal and "批号不明确" in internal
    # None of it is in the reply for the buyer.
    for private in ("1,320", "1320", "SYN-LOT", "总!", example.REPORT_B, "lot"):
        assert private not in result.reply_draft


def test_switching_the_report_changes_one_line_of_the_draft(
    private_dir: Path, example: ModuleType
) -> None:
    draft_a = review(example.REPORT_A).reply_draft.splitlines()
    draft_b = review(example.REPORT_B).reply_draft.splitlines()
    assert len(draft_a) == len(draft_b)
    changed = [(a, b) for a, b in zip(draft_a, draft_b, strict=True) if a != b]
    assert changed == [(DRAFT_FORCE_A, DRAFT_FORCE_B)]
    # Whatever the report says, the price is left to the salesperson.
    assert "Price: [PRICE TO BE ENTERED] per kg." in draft_a


# ---------------------------------------------------------------------------- the page


@pytest.fixture
def page(private_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[AppTest]:
    """The page on its first screen, served as the launcher serves it, without a model."""

    def no_client() -> None:
        raise AssertionError("the walkthrough must not build a model client")

    monkeypatch.setattr(inquiry_extraction, "_create_client", no_client)
    before = {name: config.get_option(name) for name in LOCAL_ONLY}
    for name, value in LOCAL_ONLY.items():
        config.set_option(name, value)
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception
    yield at
    for name, value in before.items():
        config.set_option(name, value)


def select_report(at: AppTest, name: str) -> AppTest:
    at.selectbox(key="report").select(name).run()
    assert not at.exception
    return at


def generate(at: AppTest) -> AppTest:
    (box,) = [c for c in at.checkbox if c.label == CONFIRM_LABEL]
    if not box.value:
        box.check().run()
    at.button(key="generate").click().run()
    assert not at.exception
    return at


def metrics(at: AppTest) -> dict[str, str]:
    return {m.label: m.value for m in at.metric}


def reply_draft(at: AppTest):
    drafts = [t for t in at.text_area if t.label == "Reply draft"]
    return drafts[0] if drafts else None


def test_the_page_says_that_no_model_is_called(page: AppTest) -> None:
    assert not inquiry_extraction.is_configured()
    assert "No model calls, no uploads." in page.caption[0].value
    assert page.button(key="extract").disabled
    assert "Optional, and switched off: ANTHROPIC_API_KEY is not set" in page.caption[1].value
    assert "manually confirmed in this version" in page.info[0].value
    assert page.text_area(key="inquiry").value == EXAMPLE_INQUIRY


def test_walkthrough_report_a_then_report_b(page: AppTest, example: ModuleType) -> None:
    # Report A: the request, the measurement, its unit and its source cell.
    generate(select_report(page, example.REPORT_A))
    assert metrics(page) == {
        "Requested minimum": REQUESTED,
        "Selected batch measured": MEASURED_A,
        "Report cell": CELL,
    }
    reached = [s.value for s in page.success if "reached the requested minimum" in s.value]
    assert reached == [
        f"The selected batch reached the requested minimum: {MEASURED_A} against {REQUESTED} "
        f"(cell {CELL}). This is the result of one tested batch. It is not a guarantee for a "
        "future shipment."
    ]
    assert not [w for w in page.warning if "Lot ambiguous" in w.value]
    assert DRAFT_FORCE_A in reply_draft(page).value.splitlines()

    # The inquiry and its fields stay as they are. Only the report changes.
    inquiry, spec = page.text_area(key="inquiry").value, page.text_input(key="spec").value
    select_report(page, example.REPORT_B)
    assert (page.text_area(key="inquiry").value, page.text_input(key="spec").value) == (
        inquiry,
        spec,
    )
    # The result for report A is gone before anything is generated for report B.
    assert [w.value for w in page.warning if RESULT_REMOVED in w.value]
    assert reply_draft(page) is None and not page.metric

    generate(page)
    assert metrics(page) == {
        "Requested minimum": REQUESTED,
        "Selected batch measured": MEASURED_B,
        "Report cell": CELL,
    }
    assert [e.value for e in page.error] == [
        f"The selected batch is below the requested minimum: {MEASURED_B} against {REQUESTED} "
        f"(cell {CELL}). Do not confirm this value to the customer."
    ]
    assert [w.value for w in page.warning if w.value.startswith("**Lot ambiguous.**")]
    draft = reply_draft(page).value
    assert DRAFT_FORCE_B in draft.splitlines()
    assert DRAFT_FORCE_A not in draft
    assert "1,320" not in draft and "SYN-LOT" not in draft and "总!" not in draft


def test_walkthrough_ends_with_an_edited_revision_saved_locally(
    page: AppTest, example: ModuleType, private_dir: Path
) -> None:
    generate(select_report(page, example.REPORT_B))
    generated = reply_draft(page).value
    edited = generated.replace(
        "We cannot confirm this value at present. "
        "[TO CONFIRM: whether a minimum of 1,500 cN can be met]",
        "We cannot confirm this value yet. Our technical team is checking it and we will "
        "come back to you before we quote.",
    )
    assert edited != generated

    reply_draft(page).set_value(edited).run()
    page.text_input(key="history_id").set_value("T-001").run()
    page.button(key="freeze").click().run()
    assert not page.exception

    saved = history.load("T-001")
    assert saved.drafts == (generated, edited)  # the generated draft is kept as version 1
    assert (saved.decision, saved.sent) == ("Pending", False)
    assert (private_dir / "rfq_reviews.db").is_file()
    snapshot = saved.snapshot
    assert snapshot["draft_method"] == "build_review"
    assert snapshot["extraction_model"] is None  # no model proposed a field
    assert snapshot["confirmed"]["report"] == example.REPORT_B
    assert snapshot["comparison"]["outcome"] == "below"
    assert (snapshot["comparison"]["actual"], snapshot["comparison"]["cell"]) == (1320, CELL)
    assert snapshot["lot_ambiguous"] is True
