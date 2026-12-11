from __future__ import annotations

import csv
import re
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..normalize import to_brief
from ..parsing import find_period, read_date
from ..pipeline import read_statement
from .models import Account, Cheque, Receipt, ReceiptItem, Statement, StatementLine, Vendor

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CAPTURE_SCRIPT = PROJECT_ROOT / "capture.py"
HOLDER_RE = re.compile(r"^(?:#\s*)?(.*?\b(?:LTD|LIMITED|INC|CORP|CORPORATION|LLC|LLP|CO)\b\.?)", re.I | re.M)


def find_client_files(folder: Path) -> tuple[Path, Path, str]:
    chart = next(folder.glob("*Chart of Accounts*.csv"), None)
    vendors = next(folder.glob("*Vendor History*.csv"), None)
    if chart is None or vendors is None:
        raise FileNotFoundError(f"Expected '... Chart of Accounts.csv' and '... Vendor History.csv' in {folder}.")
    client = re.sub(r"\s*\(.*?\)\s*", " ", chart.name.split(" - ")[0]).strip()
    return chart, vendors, client


def load_chart(path: Path) -> dict[str, Account]:
    with path.open(newline="", encoding="utf-8") as f:
        return {
            row["Account Number"]: Account(
                number=row["Account Number"], name=row["Account Name"], type=row["Account Type"],
                default_tax=row["Default HST Code"], notes=row.get("Notes", ""),
            )
            for row in csv.DictReader(f)
        }


def load_vendors(path: Path) -> list[Vendor]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            Vendor(
                name=row["Vendor"], account=row["Usual Account"], account_name=row["Account Name"],
                default_tax=row["Default HST Code"], basis=row.get("Basis", ""),
            )
            for row in csv.DictReader(f)
        ]


def account_for(kind: str, chart: dict[str, Account]) -> str:
    wanted = "Credit Card" if kind == "card" else "Bank"
    return next((a.number for a in chart.values() if a.type == wanted), "")


def holder_name(text: str) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if m := HOLDER_RE.match(line):
            if not re.search(r"\b(bank|trust|credit union)\b", m[1], re.I):
                return m[1].strip()
    return ""


def load_statements(pdfs: list[Path], chart: dict[str, Account]) -> list[Statement]:
    statements = []
    counters: dict[str, int] = {}
    for pdf in pdfs:
        table, text, check = read_statement(pdf)
        start, end = find_period(text)
        kind = "card" if any("amount" in h.lower() for h in table.header) else "bank"
        account = account_for(kind, chart)
        holder = holder_name(text)
        lines = []
        for day, description, amount in to_brief(table, (start, end)):
            counters[account] = counters.get(account, 0) + 1
            lines.append(StatementLine(
                line_id=f"{account}-{counters[account]:02d}", account=account, kind=kind, statement=pdf.name,
                holder=holder, date=read_date(day), description=description, amount=Decimal(amount),
            ))
        statements.append(Statement(
            path=str(pdf), kind=kind, account=account, holder=holder, period_start=start, period_end=end,
            reconciles=check.reconciles, lines=lines,
        ))
    return statements


def run_capture(kind: str, folder: Path, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [sys.executable, str(CAPTURE_SCRIPT), kind, str(folder), "-o", str(output_dir)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"capture.py {kind} failed:\n{result.stderr.strip()}")
    return output_dir


def _decimal(text: str) -> Decimal | None:
    text = (text or "").strip()
    return Decimal(text) if text else None


def _date(text: str, source: Path) -> date:
    when = read_date(text)
    if when is None:
        raise RuntimeError(f"{source.name}: can't read the date {text!r} (expected DD/MM/YYYY).")
    return when


def load_receipts(csv_path: Path) -> list[Receipt]:
    receipts = []
    with csv_path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            items = []
            i = 1
            while f"item_{i}" in row:
                if row[f"item_{i}"].strip():
                    items.append(ReceiptItem(description=row[f"item_{i}"], amount=Decimal(row[f"item_{i}_amount"])))
                i += 1
            receipts.append(Receipt(
                number=row["receipt_number"], vendor=row["vendor"], location=row["location"],
                date=_date(row["date"], csv_path), items=items, subtotal=_decimal(row["subtotal"]),
                tax_label=row["tax"], tax_amount=_decimal(row["tax_amount"]), total=Decimal(row["total"]),
                paid_by=row["paid_by"], note=row["note"],
            ))
    return receipts


def load_cheques(csv_path: Path) -> list[Cheque]:
    cheques = []
    with csv_path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            when = read_date(row["date"])
            cheques.append(Cheque(
                number=row["cheque_number"], date=when, payee=row["payee"], amount=Decimal(row["amount"] or "0"),
                memo=row["memo"], bank=row["bank"],
            ))
    return cheques


def load_duplicates(csv_path: Path) -> dict[str, str]:
    if not csv_path.exists():
        return {}
    with csv_path.open(newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        next(reader, None)
        return {row[0]: row[1] for row in reader if row}
