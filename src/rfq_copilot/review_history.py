"""Local, transactional history for the RFQ review page."""

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass

from rfq_copilot.config import get_private_data_dir
from rfq_copilot.rfq_review import ReviewResult, describe_fields


class HistoryError(ValueError):
    pass


@dataclass(frozen=True)
class SavedReview:
    case_id: str
    snapshot: dict
    drafts: tuple[str, ...]
    selected: int | None
    decision: str
    note: str
    sent: bool
    version: int


def check_id(case_id: str) -> None:
    if not re.fullmatch(r"[THL]-[0-9]{3,8}", case_id):
        raise HistoryError("Use an anonymous ID such as T-001, H-001 or L-001.")


@contextmanager
def _database(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    path = get_private_data_dir() / "rfq_reviews.db"
    if not write and not path.is_file():
        raise HistoryError("No saved review with that ID.")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if write:
            db.execute(
                """CREATE TABLE IF NOT EXISTS review (
                    id TEXT PRIMARY KEY, snapshot TEXT NOT NULL,
                    selected INTEGER, decision TEXT NOT NULL DEFAULT 'Pending',
                    note TEXT NOT NULL DEFAULT '', sent INTEGER NOT NULL DEFAULT 0,
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS revision (
                    id TEXT NOT NULL REFERENCES review(id), number INTEGER NOT NULL,
                    body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(id, number))"""
            )
        yield db


def _snapshot(result: ReviewResult, model: str | None) -> dict:
    fields = asdict(result.inputs)
    for key in ("sales_workbook", "sales_header_row"):
        fields.pop(key)
    batch = result.report.result
    return {
        "confirmed": fields,
        "extraction_model": model,
        "draft_method": "build_review",
        "report_state": result.report.state,
        "report_column": result.report.column,
        "lot": describe_fields(batch.lot) if batch else None,
        "lot_ambiguous": batch.lot_ambiguous if batch else None,
        "comparison": asdict(result.comparison),
        "claims": [asdict(claim) for claim in result.claims],
    }


def create(case_id: str, result: ReviewResult, editor: str, model: str | None) -> None:
    check_id(case_id)
    if not editor.strip():
        raise HistoryError("The draft is empty.")
    snapshot = json.dumps(_snapshot(result, model), ensure_ascii=False)
    with _database(write=True) as db:
        inserted = db.execute(
            "INSERT INTO review(id,snapshot) VALUES (?,?) ON CONFLICT(id) DO NOTHING",
            (case_id, snapshot),
        )
        if not inserted.rowcount:
            raise HistoryError("This ID is already in use. Open its saved history.")
        drafts = [result.reply_draft]
        if editor != result.reply_draft:
            drafts.append(editor)
        db.executemany(
            "INSERT INTO revision(id,number,body) VALUES (?,?,?)",
            [(case_id, n, body) for n, body in enumerate(drafts, 1)],
        )


def load(case_id: str) -> SavedReview:
    check_id(case_id)
    with _database() as db:
        row = db.execute(
            "SELECT snapshot, selected, decision, note, sent, version FROM review WHERE id=?",
            (case_id,),
        ).fetchone()
        if row is None:
            raise HistoryError("No saved review with that ID.")
        drafts = tuple(
            body
            for (body,) in db.execute(
                "SELECT body FROM revision WHERE id=? ORDER BY number", (case_id,)
            )
        )
    return SavedReview(
        case_id, json.loads(row[0]), drafts, row[1], row[2], row[3], bool(row[4]), row[5]
    )


@contextmanager
def _change(record: SavedReview) -> Iterator[sqlite3.Connection]:
    with _database(write=True) as db:
        updated = db.execute(
            "UPDATE review SET version=version+1 WHERE id=? AND version=? AND sent=0",
            (record.case_id, record.version),
        )
        if not updated.rowcount:
            raise HistoryError("The record changed or was marked sent. Reopen it to continue.")
        yield db


def revise(record: SavedReview, body: str) -> None:
    if not body.strip() or body == record.drafts[-1]:
        raise HistoryError("Enter a changed, nonempty draft.")
    with _change(record) as db:
        db.execute(
            "INSERT INTO revision(id,number,body) VALUES (?,?,?)",
            (record.case_id, len(record.drafts) + 1, body),
        )
        db.execute(
            "UPDATE review SET selected=NULL, decision='Pending', note='' WHERE id=?",
            (record.case_id,),
        )


def decide(record: SavedReview, number: int | None, kind: str, note: str) -> None:
    if number is None:
        decision = "Discarded"
    elif not 1 <= number <= len(record.drafts):
        raise HistoryError("Choose a saved revision.")
    elif record.drafts[number - 1] == record.drafts[0]:
        decision = "Accepted as written"
    elif kind in ("Wording only", "Substantive") and note.strip():
        decision = kind
    else:
        raise HistoryError("Classify the edit and record what changed and its basis.")
    with _change(record) as db:
        db.execute(
            "UPDATE review SET selected=?, decision=?, note=? WHERE id=?",
            (number, decision, note.strip(), record.case_id),
        )


def mark_sent(record: SavedReview) -> None:
    if not record.case_id.startswith("L-") or record.selected is None:
        raise HistoryError("Choose a revision of a live inquiry before marking it sent.")
    with _change(record) as db:
        db.execute("UPDATE review SET sent=1 WHERE id=?", (record.case_id,))
