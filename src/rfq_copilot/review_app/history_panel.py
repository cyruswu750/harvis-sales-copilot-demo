"""Save an explicit private snapshot and reopen it without requiring the source files."""

import sqlite3

import streamlit as st

from rfq_copilot import review_history as history
from rfq_copilot.config import ConfigError
from rfq_copilot.rfq_review import ReviewResult


def show(result: ReviewResult | None, editor: str, model: str | None) -> None:
    with st.expander("Saved RFQ reviews"):
        st.caption("T = synthetic, H = historical, L = live. Use one anonymous ID per thread.")
        case_id = st.text_input("Review ID", key="history_id").strip().upper()
        try:
            if st.button("Save generated review", disabled=result is None, key="freeze"):
                history.create(case_id, result, editor, model)
                st.session_state["opened_review"] = case_id
            if st.button("Open saved review", key="open_history"):
                history.check_id(case_id)
                st.session_state["opened_review"] = case_id
            if case_id and case_id == st.session_state.get("opened_review"):
                _editor(history.load(case_id))
        except history.HistoryError as exc:
            st.warning(str(exc))
        except (ConfigError, sqlite3.Error, OSError):
            st.error("Check the configured private data folder and access to the review database.")


def _editor(record: history.SavedReview) -> None:
    tag = f"{record.case_id}_{record.version}"
    st.write(f"{record.case_id} · {record.decision} · Sent: {'yes' if record.sent else 'no'}")
    st.write("Frozen requirements and evidence")
    st.json(record.snapshot)
    st.write("Original draft (v1)")
    st.text(record.drafts[0])
    if record.selected is not None:
        st.write(f"Selected for reply (v{record.selected})")
        st.text(record.drafts[record.selected - 1])
    if record.note:
        st.text(record.note)
    number = st.selectbox(
        "Saved revision",
        range(1, len(record.drafts) + 1),
        index=len(record.drafts) - 1,
        key=f"revision_{tag}",
    )
    body = record.drafts[number - 1]
    edited = st.text_area("Revision text", body, key=f"edit_{tag}_{number}", disabled=record.sent)
    if record.sent:
        return
    dirty = edited != body
    if st.button("Save revision", key=f"revise_{tag}", disabled=not dirty):
        history.revise(record, edited)
        st.rerun()
    kind = st.selectbox("Edit type", ["Substantive", "Wording only"], key=f"kind_{tag}_{number}")
    note = st.text_input("What changed and what supports it?", key=f"note_{tag}_{number}")
    if st.button("Use this version", key=f"adopt_{tag}", disabled=dirty):
        history.decide(record, number, kind, note)
        st.rerun()
    if st.button("Discard draft", key=f"discard_{tag}", disabled=dirty):
        history.decide(record, None, kind, note)
        st.rerun()
    if record.selected == number and record.case_id.startswith("L-"):
        if st.button("I sent this exact version", key=f"sent_{tag}", disabled=dirty):
            history.mark_sent(record)
            st.rerun()
