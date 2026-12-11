"""Convert a statement's table into the Week 1 brief's format: Date, Description, Amount.

- Date as DD/MM/YYYY; a yearless date ('Dec 16') takes its year from the statement period.
- One signed amount: money in positive, money out negative.
- Credit cards: the transaction date, purchases and fees negative, payments and returns ('CR') positive.
- Transactions only: opening, closing and balance-forward rows are dropped.
- Description: the transaction's main line, without the wrapped second line (city, FX detail).
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from .parsing import format_date, parse_amount, parse_statement_date
from .table import DESCRIPTION_HEADER_RE, Table

BRIEF_HEADER = ["Date", "Description", "Amount"]
BALANCE_ROW_RE = re.compile(
    r"opening balance|closing balance|balance forward|previous statement balance|new balance", re.I
)


class BriefFormatError(ValueError):
    pass


def _column(header: list[str], *keywords: str) -> int | None:
    for i, name in enumerate(header):
        if any(k in name.lower() for k in keywords):
            return i
    return None


def _amount(cell: str) -> Decimal | None:
    cell = cell.strip()
    return parse_amount(cell.removesuffix("CR").strip()) if cell else None


def to_brief(table: Table, period: tuple[date | None, date | None]) -> list[list[str]]:
    header = table.header
    out_col = _column(header, "withdraw", "debit")
    in_col = _column(header, "deposit", "credit")
    amount_col = _column(header, "amount")
    desc_col = next((i for i, name in enumerate(header) if DESCRIPTION_HEADER_RE.search(name)), 1)
    start, end = period

    rows = []
    for index, row in enumerate(table.rows):
        description = row[desc_col]
        if detail := table.details.get(index):
            description = description.removesuffix(detail).strip()
        if BALANCE_ROW_RE.search(description):
            continue

        if out_col is not None and in_col is not None:
            out, inn = _amount(row[out_col]), _amount(row[in_col])
            if out is None and inn is None:
                continue  # a balance-only row
            amount = (inn or Decimal(0)) - (out or Decimal(0))
        elif amount_col is not None:
            value = _amount(row[amount_col])
            if value is None:
                continue
            amount = value if row[amount_col].strip().endswith("CR") else -value
        else:
            raise BriefFormatError(f"Can't tell money in from money out in the columns {header}.")

        # The first column is the transaction date (on cards, TRANS rather than POSTED).
        when = parse_statement_date(row[0], start, end)
        if when is None:
            if start is None:
                raise BriefFormatError(
                    f"The date {row[0]!r} has no year, and no statement period was found to supply one."
                )
            raise BriefFormatError(f"Could not read the date {row[0]!r}.")
        rows.append([format_date(when), description, f"{amount:.2f}"])
    return rows
