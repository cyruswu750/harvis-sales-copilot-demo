# Harvis Sales Copilot

Two tools for industrial materials sales at Harvis Advanced Materials LLC.

- **RFQ Copilot** — Run a local demo that checks a buyer’s requirements against factory test reports and drafts a reply using synthetic data.
- **Buyer Research Agent** — [View the recorded walkthrough](docs/buyer-research.md) showing how the agent checks product-page evidence before recommending a prospect for follow-up.

> The production system is private. This demo uses synthetic inquiries, test reports, and sales records.

## RFQ Copilot

**RFQ Copilot** is an LLM-assisted quoting and technical review tool for industrial-materials RFQs (aramid yarn and sewing thread). When a buyer requests a specification such as *"a breaking force of at least 1,500 cN"*, the tool:

1. **Verifies extracted requirements against the buyer's wording:** An optional LLM step proposes structured fields from the inquiry, and deterministic validation rejects any proposal whose source phrase does not appear verbatim in the buyer's text or conflicts with another value.
2. **Traces batch measurements to individual Excel cells:** Parses legacy `.xls` factory test reports by label, normalizes units (`cN`, `N`, `lbf`), preserves exact cell coordinates (e.g., `总!E6`), and flags ambiguous lot-to-spec mappings (`lot_ambiguous`).
3. **Checks strength claims against batch evidence:** Compares requested strength thresholds against historical batch measurements and generates conservative buyer-facing reply drafts alongside an internal salesperson checklist—never treating a single historical batch as a guarantee and never auto-filling prices.

## Evidence-Driven Behavior (Same Inquiry, Two Test Reports)

| Requirement: min. 1,500 cN (`30S/3`, white) | Report A (`synthetic_report_a.xls`) | Report B (`synthetic_report_b.xls`) |
| :--- | :--- | :--- |
| **Measured breaking force** | `1,850 cN` | `1,320 cN` |
| **Excel cell reference** | `总!E6` | `总!E6` |
| **Lot assignment** | `SYN-LOT-A2` (matched to `30S/3` column) | **Ambiguous** (single text across columns) |
| **Internal salesperson view** | Reached — *"Historical batch, not a guarantee"* | Below minimum — *"Do not confirm this value to the customer"* |
| **Buyer-facing draft** | Cites `1,850 cN` as a prior batch only + `[TO CONFIRM: breaking-force commitment]` | *"We cannot confirm this value at present."* + `[TO CONFIRM]` |

## Demo Preview

| 1. Inquiry & Guarded Extraction | 2. Cell-Traced Comparison (Report A) | 3. Risk Flag & Decision (Report B) |
| :---: | :---: | :---: |
| ![Inquiry screen with model step disabled](docs/screenshots/01_inquiry_no_model.png) | ![Report A comparison showing 1,850 cN at cell 总!E6](docs/screenshots/02_report_a_comparison.png) | ![Report B warning: lot ambiguous and 1,320 cN below 1,500 cN](docs/screenshots/00_report_b_decision.png) |

*(No LLM API key is required to run the demo walkthrough; the optional Claude extraction step is disabled unless `ANTHROPIC_API_KEY` is set.)*

## Quick Start

Requires **Python 3.11+**.

### macOS / Linux
```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"

# Generate synthetic test reports (.xls) and sales workbook (.xlsx)
.venv/bin/python scripts/make_synthetic_example.py /tmp/rfq-demo-data
export RFQ_PRIVATE_DATA_DIR=/tmp/rfq-demo-data
unset ANTHROPIC_API_KEY

# Launch local Streamlit review app (http://localhost:8501)
.venv/bin/python -m rfq_copilot.review_app
```

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"

# Generate synthetic test reports (.xls) and sales workbook (.xlsx)
.\.venv\Scripts\python scripts\make_synthetic_example.py "$env:TEMP\rfq-demo-data"
$env:RFQ_PRIVATE_DATA_DIR = "$env:TEMP\rfq-demo-data"
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue

# Launch local Streamlit review app (http://localhost:8501)
.\.venv\Scripts\python -m rfq_copilot.review_app
```

### Run Automated Walkthrough Tests

The [offline color validation tests](tests/test_color_validation.py) pass prewritten proposals to `validate()` and check which color a reviewer sees. They run with the suite below and require no API key.

```bash
# macOS / Linux
.venv/bin/python -m pytest

# Windows (PowerShell)
.\.venv\Scripts\python -m pytest
```

*(To test the optional LLM inquiry extraction step, install `pip install -e ".[model]"` and set `ANTHROPIC_API_KEY`.)*

## Architecture & Key Files

| File | Responsibility |
| :--- | :--- |
| [`src/rfq_copilot/inquiry_extraction.py`](src/rfq_copilot/inquiry_extraction.py) | Optional LLM extraction schema (`SYSTEM_PROMPT`) and deterministic `validate()` checks against the buyer's exact wording. |
| [`src/rfq_copilot/xls_report.py`](src/rfq_copilot/xls_report.py) | Legacy `.xls` report parser preserving exact cell coordinates (`总!E6`) and detecting ambiguous lot assignments (`lot_ambiguous`). |
| [`src/rfq_copilot/rfq_review.py`](src/rfq_copilot/rfq_review.py) | Core deterministic review engine (`build_review`), threshold comparison (`_compare_force`), claim status attribution (`_claims`), and template-based reply drafting. |
| [`src/rfq_copilot/units.py`](src/rfq_copilot/units.py) | Engineering unit conversion and normalization (`cN`, `N`, `lbf`). |
| [`src/rfq_copilot/capabilities.py`](src/rfq_copilot/capabilities.py) | Row-validated capability matrix lookup (`pydantic`). |
| [`src/rfq_copilot/review_history.py`](src/rfq_copilot/review_history.py) | Local SQLite revision history tracking frozen evidence alongside human edits. |
| [`src/rfq_copilot/review_app/review_page.py`](src/rfq_copilot/review_app/review_page.py) | Streamlit human-in-the-loop UI that invalidates stale results whenever inquiry inputs or evidence files change. |
| [`tests/test_demo_walkthrough.py`](tests/test_demo_walkthrough.py) | End-to-end walkthrough test verifying the UI flow with a guard ensuring no unexpected model calls occur. |
