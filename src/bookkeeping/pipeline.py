from __future__ import annotations

import csv
from pathlib import Path

from .normalize import BRIEF_HEADER, to_brief
from .parsing import find_period
from .pdf_lines import read_lines
from .table import Table, extract_table
from .validate import CheckResult, check_table


def default_output_path(pdf: Path) -> Path:
    """statement.pdf -> statement.csv, in the same folder."""
    return pdf.with_suffix(".csv")


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def convert(pdf: Path, output: Path, fmt: str = "table") -> tuple[int, CheckResult]:
    """Write the statement's CSV and return (rows written, balance check result).

    fmt "table" copies the statement's table as printed; "brief" uses the Week 1 brief's
    Date, Description, Amount layout. The balance check runs on the table either way.
    """
    lines, _used_ocr = read_lines(pdf)
    table = extract_table(lines)
    result = check_table(table)
    if fmt == "brief":
        period = find_period(" ".join(line.text for line in lines if line.page == 1))
        rows = to_brief(table, period)
        write_csv(output, BRIEF_HEADER, rows)
        return len(rows), result
    write_csv(output, table.header, table.rows)
    return len(table.rows), result
