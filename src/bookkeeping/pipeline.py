from __future__ import annotations

import csv
from pathlib import Path

from .normalize import BRIEF_HEADER, to_brief
from .parsing import find_period
from .pdf_lines import read_lines
from . import ocr
from .table import Table, extract_table, table_from_markdown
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


def read_statement(pdf: Path) -> tuple[Table, str, CheckResult]:
    """Read a statement PDF: its transaction table, its first-page text, and the balance check.

    The balance check may correct OCR misreads in the table, so it always runs before the
    table is used.
    """
    lines, scanned = read_lines(pdf)
    if scanned:
        # No text layer: Mistral OCR (through OpenRouter) reads it, tables as markdown.
        text = ocr.read_document(pdf).text
        table = table_from_markdown(text)
    else:
        text = "\n".join(line.text for line in lines if line.page == 1)
        table = extract_table(lines)
    return table, text, check_table(table)


def convert(pdf: Path, output: Path, fmt: str = "brief") -> tuple[int, CheckResult]:
    """Write the statement's CSV and return (rows written, balance check result).

    fmt "brief" (the default) uses the Week 1 brief's Date, Description, Amount layout;
    "table" copies the statement's table as printed. The balance check runs on the table either way.
    """
    table, text, result = read_statement(pdf)
    if fmt == "brief":
        rows = to_brief(table, find_period(text))
        write_csv(output, BRIEF_HEADER, rows)
        return len(rows), result
    write_csv(output, table.header, table.rows)
    return len(table.rows), result
