from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import pipeline
from .normalize import BriefFormatError
from .ocr import OcrUnavailableError, ledger
from .table import NoTableFoundError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bookkeeping",
        description="Convert the transaction table in a bank or credit card statement PDF into a CSV file.",
    )
    parser.add_argument("pdf", type=Path, help="path to the statement PDF")
    parser.add_argument(
        "-o", "--output", type=Path, help="where to write the CSV (default: next to the PDF, same name, .csv)"
    )
    parser.add_argument(
        "--format",
        choices=["table", "brief"],
        default="brief",
        help="brief (default): Date (DD/MM/YYYY), Description, Amount (money in positive), transactions only. "
        "table: the statement's own columns, as printed",
    )
    args = parser.parse_args(argv)

    pdf: Path = args.pdf
    if not pdf.is_file():
        print(f"Error: {pdf}: file not found", file=sys.stderr)
        return 1
    output = args.output or pipeline.default_output_path(pdf)

    try:
        row_count, result = pipeline.convert(pdf, output, args.format)
    except OcrUnavailableError as exc:
        print(f"Error: {pdf.name}: {exc}", file=sys.stderr)
        return 1
    except (NoTableFoundError, BriefFormatError) as exc:
        print(f"Error: {pdf.name}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pdfplumber/pdfminer raise many types for damaged or non-PDF files
        print(f"Error: could not read {pdf.name} as a PDF ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1

    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print(f"Wrote {row_count} rows to {output}")
    if ledger.documents:
        print(ledger.summary())
    if result.reconciles:
        print("Totals check out: every balance on the statement matches the rows.")
    return 2 if result.reconciles is False else 0


if __name__ == "__main__":
    sys.exit(main())
