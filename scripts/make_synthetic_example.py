"""Write a small synthetic private-data folder for trying the RFQ review page.

Usage (PowerShell)::

    python scripts\\make_synthetic_example.py "$env:TEMP\\rfq-synthetic-example"
    $env:RFQ_PRIVATE_DATA_DIR = "$env:TEMP\\rfq-synthetic-example"
    python -m rfq_copilot.review_app

Everything written here is invented: products, lots, customers, invoice numbers, prices and
measurements. No real file is read. The folder gets the layout the project expects:

    sales\\synthetic_sales.xlsx          4 eligible exact matches for white 30S/3 thread per kg
    test_reports\\synthetic_report_a.xls 30S/3 at 1,850 cN, one lot per specification
    test_reports\\synthetic_report_b.xls 30S/3 at 1,320 cN, one lot text for all specifications
    test_reports\\synthetic_report_c.xls no 30S/3 column

With ``--compact-headers`` one more report is written, for trying how the page reads headers
that are not written as ``40S/2``::

    python scripts\\make_synthetic_example.py "$env:TEMP\\rfq-compact-header" --compact-headers

    test_reports\\synthetic_report_d.xls headers 40S2 (1,180 cN), 40S/3 (1,760 cN), 60/3 (1,450 cN)

With ``--report-registry`` the reports are registered for the factory rules MCP server
(``python -m rfq_copilot.factory_mcp``), which looks a report up by ID, never by file name::

    python scripts\\make_synthetic_example.py "$env:TEMP\\rfq-mcp-demo" --report-registry

    test_reports\\synthetic_report_e.xls two columns headed 30S/3 (1,790 cN and 1,640 cN)
    test_reports\\report_registry.json   the IDs SYN-RPT-A, SYN-RPT-B, SYN-RPT-C, SYN-RPT-E

The target must not already hold a ``sales`` or ``test_reports`` folder, so this can never
write into a real private data folder. Writing the legacy ``.xls`` files needs ``xlwt``,
which the ``dev`` extra installs.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from openpyxl import Workbook

SALES_WORKBOOK = "synthetic_sales.xlsx"
REPORT_A = "synthetic_report_a.xls"
REPORT_B = "synthetic_report_b.xls"
REPORT_C = "synthetic_report_c.xls"
#: Written only with ``--compact-headers``.
REPORT_D = "synthetic_report_d.xls"

#: With ``--report-registry``: two batches of the same specification, side by side.
REPORT_E = "synthetic_report_e.xls"
REPORT_E_SPECS = ["30S/3", "30S/3", "40S/2"]
REPORT_E_FORCES = [1790, 1640, 1010]
REPORT_E_FORCE_CELLS = ["总!D6", "总!E6", "总!F6"]
#: The registry file the factory tools read (``rfq_copilot.factory_tools.REGISTRY_FILE``).
REGISTRY_FILE = "report_registry.json"
#: Report ID -> file, as ``--report-registry`` registers them (report D too, when written).
REPORT_IDS = {
    "SYN-RPT-A": REPORT_A,
    "SYN-RPT-B": REPORT_B,
    "SYN-RPT-C": REPORT_C,
    "SYN-RPT-D": REPORT_D,
    "SYN-RPT-E": REPORT_E,
}

SUMMARY_SHEET = "信息汇总表"
REPORT_SHEET = "总"

#: What the sales lookup must count for: sewing thread, 30S/3, white, kg.
ELIGIBLE_EXACT = 4
ELIGIBLE_EXACT_WITH_QUANTITY_AND_PRICE = 3

#: Breaking force (cN) of the 30S/3 column, and where it is.
REPORT_A_FORCE = 1850
REPORT_B_FORCE = 1320
FORCE_CELL = "总!E6"
REPORT_A_LOT = "SYN-LOT-A2"
REPORT_B_LOT_TEXT = "SYN-LOT-B1 / SYN-LOT-B2 / SYN-LOT-B3"

#: Report D. ``40S2`` is the compact spelling of 40S/2, ``40S/3`` is another specification,
#: and a bare ``60/3`` states no yarn count: it can only be selected by hand.
REPORT_D_SPECS = ["40S2", "40S/3", "60/3"]
REPORT_D_FORCES = [1180, 1760, 1450]
REPORT_D_SPEC_CELLS = ["总!D3", "总!E3", "总!F3"]
REPORT_D_FORCE_CELLS = ["总!D6", "总!E6", "总!F6"]

#: The product name in the reports names a fibre on purpose: the page must not turn it into
#: a composition statement.
REPORT_PRODUCT = "涤纶缝纫线 SYNTHETIC"

# Invented values that must never reach the customer-facing draft.
CUSTOMERS = ("SYNTHETIC CUSTOMER A", "SYNTHETIC CUSTOMER B")
INVOICE_NUMBERS = ("SYN-INV-0001", "SYN-INV-0002")
QUANTITY = 4321.5
UNIT_PRICE = 87.65

_SALES_HEADERS = [
    "序号",
    "购买方名称",
    "数电发票号码",
    "货物或应税劳务名称",
    "规格型号",
    "单位",
    "数量",
    "单价",
    "发票状态",
    "是否正数发票",
]

# (product name, specification, unit, status, positive flag, has quantity and price)
_SALES_ROWS: list[tuple[str, str, str, str, str, bool]] = [
    ("缝纫线", "30S/3 白色", "公斤", "正常", "是", True),
    ("*纺织产品*缝纫线", "30s/3 漂白", "KG", "正常", "是", True),
    ("缝纫线 白色", "30S/3", "千克", "正常", "是", True),
    ("缝纫线 白色", "30S/3", "公斤", "正常", "是", False),  # no quantity or price
    ("缝纫线 白色", "30S/3", "公斤", "已作废", "是", True),  # void
    ("缝纫线 白色", "30S/3", "公斤", "正常", "否", True),  # negative
    ("缝纫线", "30S/3", "公斤", "正常", "是", True),  # no colour word
    ("缝纫线 本白", "30S/3", "公斤", "正常", "是", True),  # shade needs a person
    ("缝纫线 白色", "30S/2", "公斤", "正常", "是", True),  # another specification
    ("缝纫线 黑色", "30S/3", "公斤", "正常", "是", True),  # another colour
]


def _write_sales(path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SUMMARY_SHEET
    sheet.append(_SALES_HEADERS)
    for number, (name, spec, unit, status, positive, has_numbers) in enumerate(
        _SALES_ROWS, start=1
    ):
        sheet.append(
            [
                number,
                CUSTOMERS[number % 2],
                INVOICE_NUMBERS[number % 2],
                name,
                spec,
                unit,
                QUANTITY if has_numbers else None,
                UNIT_PRICE if has_numbers else None,
                status,
                positive,
            ]
        )
    workbook.save(path)


def report_rows(
    specs: list[str], lots: list[str], force: list[float], date: str
) -> list[list[object]]:
    """The verified layout: header in rows 3 to 5, measurements from row 6, results from D."""
    count = len(specs)
    return [
        ["缝纫线检测报告 Sewing Thread Test Report (SYNTHETIC)"],
        [],
        ["产品名称", REPORT_PRODUCT, "规格型号", *specs],
        ["颜色", "白色", "检测日期", date],
        ["批号", None, None, *lots] if len(lots) == count else ["批号", lots[0]],
        [1, "断裂强力\nBreaking force", "cN", *force],
        [2, "断裂强力CV\nCV of breaking force", "%", *([2.5] * count)],
        [3, "断裂强度\nBreaking tenacity", "cN/tex", *([30.5] * count)],
        [4, "断裂伸长率\nElongation at break", "%", *([14.5] * count)],
    ]


def write_report(path: Path, rows: list[list[object]]) -> None:
    import xlwt  # dev extra; imported here so the message below can explain a missing install

    book = xlwt.Workbook(encoding="utf-8")
    sheet = book.add_sheet(REPORT_SHEET)
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value is not None:
                sheet.write(r, c, value)
    book.save(str(path))


def compact_header_report_rows() -> list[list[object]]:
    """The rows of report D."""
    lots = ["SYN-LOT-D1", "SYN-LOT-D2", "SYN-LOT-D3"]
    return report_rows(REPORT_D_SPECS, lots, REPORT_D_FORCES, "6月11日")


class ExampleError(Exception):
    """The example cannot be written. The message does not contain the target path."""


def two_batches_report_rows() -> list[list[object]]:
    """The rows of report E: two columns state 30S/3, so the specification is ambiguous."""
    lots = ["SYN-LOT-E1", "SYN-LOT-E2", "SYN-LOT-E3"]
    return report_rows(REPORT_E_SPECS, lots, REPORT_E_FORCES, "7月2日")


def write_example(
    target: Path, compact_headers: bool = False, report_registry: bool = False
) -> list[Path]:
    """Create the synthetic folder under ``target`` and return the files written.

    ``compact_headers`` adds report D and ``report_registry`` adds report E and the registry
    of report IDs (see the module docstring).
    """
    sales_dir = target / "sales"
    reports_dir = target / "test_reports"
    if sales_dir.exists() or reports_dir.exists():
        raise ExampleError(
            "the target already holds a 'sales' or 'test_reports' folder. Choose a new, empty "
            "folder: this script never writes into an existing data folder."
        )
    sales_dir.mkdir(parents=True)
    reports_dir.mkdir()
    specs = ["30S/2", "30S/3", "40S/2"]
    reports = {
        REPORT_A: report_rows(
            specs, ["SYN-LOT-A1", REPORT_A_LOT, "SYN-LOT-A3"], [1210, REPORT_A_FORCE, 990], "3月5日"
        ),
        REPORT_B: report_rows(specs, [REPORT_B_LOT_TEXT], [1180, REPORT_B_FORCE, 960], "4月9日"),
        REPORT_C: report_rows(
            ["20S/2", "40S/2"], ["SYN-LOT-C1", "SYN-LOT-C2"], [1640, 970], "5月7日"
        ),
    }
    if compact_headers:
        reports[REPORT_D] = compact_header_report_rows()
    if report_registry:
        reports[REPORT_E] = two_batches_report_rows()
    written = [sales_dir / SALES_WORKBOOK]
    _write_sales(written[0])
    for name, rows in reports.items():
        write_report(reports_dir / name, rows)
        written.append(reports_dir / name)
    if report_registry:
        registered = [
            {"id": report_id, "file": name}
            for report_id, name in REPORT_IDS.items()
            if name in reports
        ]
        text = json.dumps({"format": 1, "reports": registered}, indent=2)
        written.append(reports_dir / REGISTRY_FILE)
        written[-1].write_text(text + "\n", encoding="utf-8", newline="\n")
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/make_synthetic_example.py",
        description="Write a synthetic private-data folder for trying the RFQ review page.",
    )
    parser.add_argument("target", type=Path, help="a new folder outside the repository")
    parser.add_argument(
        "--compact-headers",
        action="store_true",
        help=f"also write {REPORT_D}, whose headers are 40S2, 40S/3 and a bare 60/3",
    )
    parser.add_argument(
        "--report-registry",
        action="store_true",
        help=(
            f"also write {REPORT_E} (two columns headed 30S/3) and {REGISTRY_FILE}, which "
            "registers the reports under the IDs SYN-RPT-A ... for the factory rules MCP server"
        ),
    )
    args = parser.parse_args(argv)
    try:
        written = write_example(
            args.target,
            compact_headers=args.compact_headers,
            report_registry=args.report_registry,
        )
    except ExampleError as exc:
        sys.stderr.write(f"make_synthetic_example failed: {exc}\n")
        return 1
    except ImportError:
        sys.stderr.write(
            "make_synthetic_example failed: xlwt is not installed. "
            'Run: python -m pip install -e ".[dev]"\n'
        )
        return 1
    except OSError as exc:
        sys.stderr.write(f"make_synthetic_example failed ({type(exc).__name__})\n")
        return 1
    # Synthetic files only: the names below are the ones this script chose.
    sys.stdout.write(f"wrote {len(written)} synthetic files:\n")
    for path in written:
        sys.stdout.write(f"  {path.parent.name}/{path.name}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
