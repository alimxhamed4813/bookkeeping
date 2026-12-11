"""`--format brief`: the Week 1 brief's layout (Date, Description, Amount)."""

import csv
import re
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bookkeeping.cli import main
from bookkeeping.normalize import BriefFormatError, to_brief
from bookkeeping.parsing import find_period, resolve_year
from bookkeeping.table import Table

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
EXPECTED = Path(__file__).resolve().parent / "expected_brief"

CHEQUING = "Sample Statement 1 - Maple Northern Bank chequing"
CREDIT_CARD = "Sample Statement 2 - Lakeshore Trust business credit card"
SCANNED = "Sample Statement 3 - Prairie Community Credit Union (scanned)"

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract OCR not installed")

# Opening and closing balances printed on each statement, used to check the expected files themselves.
# Card balances are amounts owed, so spending (negative amounts) increases them.
BALANCES = {
    CHEQUING: (Decimal("4210.66"), Decimal("9638.46"), +1),
    CREDIT_CARD: (Decimal("3488.21"), Decimal("4976.35"), -1),
    SCANNED: (Decimal("5302.18"), Decimal("8756.97"), +1),
}

SAMPLES = [
    pytest.param(CHEQUING, id="chequing"),
    pytest.param(CREDIT_CARD, id="credit-card"),
    pytest.param(SCANNED, id="scanned", marks=needs_tesseract),
]


def read_csv(path: Path) -> list[list[str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


# --------------------------------------------------------------------------- the expected files


@pytest.mark.parametrize("stem", SAMPLES)
def test_expected_brief_csv_follows_the_brief(stem):
    header, *rows = read_csv(EXPECTED / f"{stem}.csv")
    assert header == ["Date", "Description", "Amount"]
    for row in rows:
        day, month, year = map(int, re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", row[0]).groups())
        date(year, month, day)  # a real calendar date
        assert re.fullmatch(r"-?\d+\.\d{2}", row[2]), f"amount not a plain signed number: {row}"
        assert not re.search(r"balance", row[1], re.I), f"balance row kept: {row}"


@pytest.mark.parametrize("stem", SAMPLES)
def test_expected_brief_csv_ties_to_the_statement_balances(stem):
    """Opening balance plus all transactions equals the closing balance."""
    opening, closing, direction = BALANCES[stem]
    total = sum(Decimal(row[2]) for row in read_csv(EXPECTED / f"{stem}.csv")[1:])
    assert opening + direction * total == closing


# --------------------------------------------------------------------------- the command


@pytest.fixture(scope="module")
def brief_outputs(tmp_path_factory) -> dict[str, Path]:
    workdir = tmp_path_factory.mktemp("brief")
    results = {}
    for stem in (CHEQUING, CREDIT_CARD, SCANNED):
        if stem == SCANNED and shutil.which("tesseract") is None:
            continue
        pdf = workdir / f"{stem}.pdf"
        shutil.copy(EXAMPLES / f"{stem}.pdf", pdf)
        assert main([str(pdf), "--format", "brief"]) == 0
        results[stem] = workdir / f"{stem}.csv"
    return results


@pytest.mark.parametrize("stem", SAMPLES)
def test_brief_output_matches_expected_csv(brief_outputs, stem):
    actual, expected = read_csv(brief_outputs[stem]), read_csv(EXPECTED / f"{stem}.csv")
    assert actual[0] == expected[0]
    for i, (got, want) in enumerate(zip(actual[1:], expected[1:]), start=1):
        assert got == want, f"row {i} differs"
    assert len(actual) == len(expected)


def test_default_format_is_unchanged(tmp_path):
    pdf = tmp_path / "statement.pdf"
    shutil.copy(EXAMPLES / f"{CHEQUING}.pdf", pdf)
    assert main([str(pdf)]) == 0
    default = pdf.with_suffix(".csv").read_bytes()
    assert main([str(pdf), "--format", "table"]) == 0
    assert pdf.with_suffix(".csv").read_bytes() == default
    assert read_csv(pdf.with_suffix(".csv"))[0][2] == "Withdrawals ($)"


def test_unknown_format_is_rejected(tmp_path):
    with pytest.raises(SystemExit):
        main([str(tmp_path / "x.pdf"), "--format", "excel"])


# --------------------------------------------------------------------------- conversion rules


PERIOD = (date(2025, 12, 15), date(2026, 1, 14))
CHEQUING_HEADER = ["Date", "Description", "Withdrawals ($)", "Deposits ($)", "Balance ($)"]
CARD_HEADER = ["TRANS", "POSTED", "ACTIVITY DESCRIPTION", "AMOUNT ($)"]


def test_bank_rows_signed_and_balance_rows_dropped():
    table = Table(
        header=CHEQUING_HEADER,
        rows=[
            ["Dec 15", "Opening balance", "", "", "1,000.00"],
            ["Dec 16", "DEPOSIT", "", "1,450.00", "2,450.00"],
            ["Jan 02", "LOAN PAYMENT", "875.00", "", "1,575.00"],
            ["Jan 14", "Closing balance", "", "", "1,575.00"],
        ],
    )
    assert to_brief(table, PERIOD) == [
        ["16/12/2025", "DEPOSIT", "1450.00"],
        ["02/01/2026", "LOAN PAYMENT", "-875.00"],
    ]


def test_card_uses_transaction_date_and_credits_are_positive():
    table = Table(
        header=CARD_HEADER,
        rows=[
            ["", "", "PREVIOUS STATEMENT BALANCE", "3,488.21"],
            ["SEP 06", "SEP 08", "FLOURWORKS SUPPLY CO MISSISSAUGA ON", "842.60"],
            ["SEP 09", "SEP 10", "PAYMENT - THANK YOU", "1,500.00 CR"],
            ["", "", "NEW BALANCE", "2,830.81"],
        ],
        details={1: "MISSISSAUGA ON"},
    )
    assert to_brief(table, (date(2026, 9, 6), date(2026, 10, 5))) == [
        ["06/09/2026", "FLOURWORKS SUPPLY CO", "-842.60"],
        ["09/09/2026", "PAYMENT - THANK YOU", "1500.00"],
    ]


def test_iso_dates_need_no_period():
    table = Table(
        header=["DATE", "TRANSACTION", "DEBIT", "CREDIT", "BALANCE"],
        rows=[
            ["2026-08-01", "BALANCE FORWARD", "", "", "5,302.18"],
            ["2026-08-04", "CHQ#2041", "780.00", "", "4,522.18"],
        ],
    )
    assert to_brief(table, (None, None)) == [["04/08/2026", "CHQ#2041", "-780.00"]]


def test_yearless_dates_without_a_period_are_an_error():
    table = Table(header=CHEQUING_HEADER, rows=[["Dec 16", "DEPOSIT", "", "10.00", "10.00"]])
    with pytest.raises(BriefFormatError, match="period"):
        to_brief(table, (None, None))


@pytest.mark.parametrize(
    "text, period",
    [
        ("Statement period: Dec 15, 2025 to Jan 14, 2026", (date(2025, 12, 15), date(2026, 1, 14))),
        ("Statement period: Sep 6, 2026 - Oct 5, 2026", (date(2026, 9, 6), date(2026, 10, 5))),
        ("Period: 2026-08-01 to 2026-08-31", (date(2026, 8, 1), date(2026, 8, 31))),
        ("No dates here", (None, None)),
    ],
)
def test_find_period(text, period):
    assert find_period(text) == period


def test_resolve_year_across_new_year():
    assert resolve_year(12, 16, *PERIOD) == date(2025, 12, 16)
    assert resolve_year(1, 2, *PERIOD) == date(2026, 1, 2)
