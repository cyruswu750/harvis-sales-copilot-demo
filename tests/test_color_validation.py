"""Check prewritten color proposals against synthetic buyer wording."""

import pytest

from rfq_copilot.inquiry_extraction import FieldStatus, InquiryExtraction, validate

REORDER = "The previous roll was grey. For this order, please supply white thread."


@pytest.mark.parametrize(
    ("inquiry", "value", "phrase", "decision", "expected_value"),
    [
        pytest.param(
            REORDER,
            "white",
            "supply white thread",
            FieldStatus.PROPOSED,
            "white",
            id="current-order",
        ),
        pytest.param(
            REORDER,
            "grey",
            "previous roll was grey",
            FieldStatus.MANUAL_REVIEW,
            None,
            id="previous-roll",
        ),
        pytest.param(
            "We are still deciding between red and blue.",
            "red",
            "red",
            FieldStatus.MANUAL_REVIEW,
            None,
            id="unresolved-choice",
        ),
        pytest.param(
            "Please supply white thread.",
            "white",
            "please supply white thread",
            FieldStatus.MANUAL_REVIEW,
            None,
            id="nonverbatim-source",
        ),
        pytest.param(
            "Please quote sewing thread.",
            "white",
            "white thread",
            FieldStatus.MANUAL_REVIEW,
            None,
            id="invented-color",
        ),
    ],
)
def test_color_proposal(
    inquiry: str,
    value: str,
    phrase: str,
    decision: FieldStatus,
    expected_value: str | None,
) -> None:
    empty_text = {"status": "not_stated", "value": "", "source_phrase": ""}
    unasked = {"asked": False, "source_phrase": ""}
    answer = InquiryExtraction.model_validate(
        {
            "specification": empty_text,
            "color": {"status": "stated", "value": value, "source_phrase": phrase},
            "price_unit": empty_text,
            "min_breaking_force": {
                "status": "not_stated",
                "number": "",
                "unit": "",
                "source_phrase": "",
            },
            "asks_fiber_composition": unasked,
            "asks_lead_time": unasked,
        }
    )

    color = validate(answer, inquiry, model="offline-fixture").color

    assert color.status is decision
    assert color.value == expected_value
    if decision is FieldStatus.PROPOSED:
        assert color.source_phrase == phrase
        assert phrase in inquiry
    else:
        assert color.source_phrase is None
