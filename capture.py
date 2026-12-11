#!/usr/bin/env python3
"""Part 1 capture: turn cheques or receipts into clean CSV rows, and spot duplicates.

Usage:
    uv run capture.py cheque  part_one_examples/part_one_cheques  -o output
    uv run capture.py receipt part_one_examples/part_one_reciepts -o output

LOCATION is one file or a folder of files (PDF, PNG, JPG). Two CSVs are written to the
output folder: cheques.csv + cheque_duplicates.csv, or receipts.csv + receipt_duplicates.csv.

How documents are read (see src/bookkeeping/ocr.py): one OpenRouter request per document.
Mistral OCR reads the page and DeepSeek V4.1 Flash fills in the fields as JSON.
  * Receipts: the OCR text alone.
  * Cheques: the OCR text, plus a second, image-only request for the handwritten cheque
    number, which the OCR engine skips. The amount is read twice, from the figures box and
    from the amount written in words, and the two readings are compared.
Results are cached in .cache/ocr/, so re-running on the same files costs nothing.

Exit codes: 0 = CSVs written, 1 = bad input, 3 = OCR unavailable (no OPENROUTER_API_KEY, or
OpenRouter keeps failing).
"""

from __future__ import annotations

import argparse
import csv
import difflib
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path

from bookkeeping.ocr import OcrUnavailableError, ledger, read_document
from bookkeeping.parsing import format_date, read_date

SUPPORTED = {".pdf", ".png", ".jpg", ".jpeg"}
PARALLEL_REQUESTS = 4


def warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


# ----------------------------------------------------------------------------- files and OCR


def find_documents(location: Path) -> list[Path]:
    if location.is_dir():
        return sorted(p for p in location.iterdir() if p.suffix.lower() in SUPPORTED)
    return [location] if location.suffix.lower() in SUPPORTED else []


def money(text: str) -> Decimal | None:
    """'$1,071.09' -> Decimal('1071.09')."""
    match = re.search(r"\d[\d,]*\.\d{2}", text)
    return Decimal(match.group().replace(",", "")) if match else None


LOOKS_LIKE_DIGIT = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "S": "5", "B": "8"})

# ----------------------------------------------------------------------------- receipts

RECEIPT_PROMPT = """You are given a receipt or bill: the text an OCR engine read from it. Fill in the fields exactly as printed.

- receipt_number: the number after "Receipt #" (or invoice number), without the "#".
- vendor: the business name at the top. location: the city line under it.
- date: as printed.
- items: every purchased line above the subtotal, each with its description and amount.
- subtotal, total: as printed.
- tax_label and tax_amount: the tax line, e.g. "HST 13%" and its amount.
- paid_by: the text after "Paid by:", or an empty string if there is none.
- note: any other line about payment or terms (for example an unpaid invoice's due date), or an empty string. Ignore lines saying the document is a sample.

Use an empty string for a field that is not on the document."""

_TEXT = {"type": "string"}
RECEIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "receipt_number": _TEXT, "vendor": _TEXT, "location": _TEXT, "date": _TEXT,
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {"description": _TEXT, "amount": _TEXT},
            "required": ["description", "amount"],
            "additionalProperties": False,
        }},
        "subtotal": _TEXT, "tax_label": _TEXT, "tax_amount": _TEXT, "total": _TEXT, "paid_by": _TEXT, "note": _TEXT,
    },
    "required": ["receipt_number", "vendor", "location", "date", "items", "subtotal", "tax_label",
                 "tax_amount", "total", "paid_by", "note"],
    "additionalProperties": False,
}


def plain_amount(text: str) -> str:
    value = money(text)
    return f"{value:.2f}" if value is not None else ""


def receipt_date(path: Path, printed: str) -> str:
    """The printed date in Go Fig's DD/MM/YYYY style ('2026-09-06' -> '06/09/2026')."""
    when = read_date(printed) or parse_handwritten_date(printed)
    if when is None:
        warn(f"{path.name}: could not understand the date {printed!r}; left as printed.")
        return printed.strip()
    return format_date(when)


def read_receipt(path: Path) -> dict:
    fields = read_document(path, RECEIPT_PROMPT, RECEIPT_SCHEMA).data
    number = fields["receipt_number"].strip().lstrip("#").strip()
    row = {
        # OCR confuses 0/O and 5/S; after the leading letter a receipt number is digits.
        "receipt_number": number[:1] + number[1:].translate(LOOKS_LIKE_DIGIT),
        "vendor": fields["vendor"].strip(),
        "location": fields["location"].strip(),
        "date": receipt_date(path, fields["date"]),
        "items": [(item["description"].strip(), plain_amount(item["amount"])) for item in fields["items"]],
        "subtotal": plain_amount(fields["subtotal"]),
        "tax": fields["tax_label"].strip(),
        "tax_amount": plain_amount(fields["tax_amount"]),
        "total": plain_amount(fields["total"]),
        "paid_by": fields["paid_by"].strip(),
        "note": fields["note"].strip(),
    }
    check_receipt(path, row)
    return row


def check_receipt(path: Path, row: dict) -> None:
    """The receipt's own arithmetic tells us whether the amounts were read correctly."""
    try:
        items = sum(Decimal(amount) for _, amount in row["items"])
        subtotal, tax, total = Decimal(row["subtotal"]), Decimal(row["tax_amount"]), Decimal(row["total"])
    except ArithmeticError:
        warn(f"{path.name}: could not read the subtotal, tax or total; check this receipt.")
        return
    if items != subtotal:
        warn(f"{path.name}: line items add up to {items}, but the subtotal reads {subtotal}.")
    if subtotal + tax != total:
        warn(f"{path.name}: subtotal {subtotal} + tax {tax} does not equal the total {total}.")


def receipt_table(rows: list[dict]) -> tuple[list[str], list[list[str]]]:
    item_count = max((len(r["items"]) for r in rows), default=0)
    header = ["receipt_number", "vendor", "location", "date"]
    for i in range(1, item_count + 1):
        header += [f"item_{i}", f"item_{i}_amount"]
    header += ["subtotal", "tax", "tax_amount", "total", "paid_by", "note"]
    table = []
    for r in rows:
        cells = [r["receipt_number"], r["vendor"], r["location"], r["date"]]
        for i in range(item_count):
            cells += list(r["items"][i]) if i < len(r["items"]) else ["", ""]
        cells += [r["subtotal"], r["tax"], r["tax_amount"], r["total"], r["paid_by"], r["note"]]
        table.append(cells)
    return header, table


def receipt_duplicates(rows: list[dict]) -> list[list[str]]:
    """A receipt that repeats an earlier one in everything but its receipt number."""
    seen: dict[tuple, str] = {}
    found = []
    for r in rows:
        key = (r["vendor"].upper(), r["date"], r["total"], tuple(r["items"]))
        if key in seen:
            found.append([r["receipt_number"], seen[key], "Same vendor, date, items and total"])
        else:
            seen[key] = r["receipt_number"]
    return found


# ----------------------------------------------------------------------------- cheques

CHEQUE_PROMPT = """You are given the text an OCR engine read from a scanned bank cheque. Fill in the fields.

- date: the handwriting on the DATE line, as written.
- payee: the name after "PAY TO THE ORDER OF".
- amount: the figures in the $ box, as written.
- amount_in_words: the amount written in words on the line ending in DOLLARS, including any cents written at its end, as written.
- memo: the handwriting after FOR.
- bank: the printed bank name. bank_address: the printed address on one line, with a comma between the street and the city.

The OCR engine can misread hurried handwriting: change a word only when it is clearly an OCR error, choosing the reading that makes sense for the payee's business. Use an empty string for a field you cannot read."""

# The OCR engine skips the handwritten cheque number, so it is read from the image.
NUMBER_PROMPT = """This is a scanned bank cheque. What number is handwritten in its top right corner? Use an empty string if there is none."""

CHEQUE_FIELDS = ["date", "payee", "amount", "amount_in_words", "memo", "bank", "bank_address"]


def _schema(fields: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {name: _TEXT for name in fields},
        "required": fields,
        "additionalProperties": False,
    }


def read_cheque(path: Path) -> dict:
    seen = read_document(path, CHEQUE_PROMPT, _schema(CHEQUE_FIELDS)).data
    seen["cheque_number"] = read_document(
        path, NUMBER_PROMPT, _schema(["cheque_number"]), with_image=True, with_ocr=False
    ).data["cheque_number"]

    figures = parse_figures(seen["amount"])
    written = words_to_amount(seen["amount_in_words"])
    amount = settle_amount(path, seen["amount"], figures, written)

    cheque_date = parse_handwritten_date(seen["date"])
    if cheque_date is None:
        warn(f"{path.name}: could not understand the date {seen['date']!r}; left as written.")

    address = re.sub(r"\s*\n\s*", ", ", seen["bank_address"].strip())
    return {
        "cheque_number": re.sub(r"\D", "", seen["cheque_number"]),
        "date": format_date(cheque_date) if cheque_date else seen["date"].strip(),
        "payee": tidy(seen["payee"]),
        "amount": f"{amount:.2f}" if amount is not None else "",
        # Once the words have been understood, write them out in one consistent style.
        "amount_in_words": amount_to_words(amount) if written is not None else tidy(seen["amount_in_words"]),
        "memo": tidy(seen["memo"]),
        "bank": seen["bank"].strip().lstrip("# "),
        "bank_address": fix_postal_code(re.sub(r",\s*,", ",", address)),
    }


def fix_postal_code(address: str) -> str:
    """Canadian postal codes alternate letter-digit-letter digit-letter-digit; OCR mixes up 0/O and 1/I."""
    match = re.search(r"\b([A-Z0-9]{3}) ?([A-Z0-9]{3})$", address)
    if not match:
        return address
    code = match[1] + match[2]
    to_letter = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B"})
    fixed = "".join(
        ch.translate(to_letter) if i % 2 == 0 else ch.translate(LOOKS_LIKE_DIGIT) for i, ch in enumerate(code)
    )
    return f"{address[: match.start()]}{fixed[:3]} {fixed[3:]}"


def tidy(text: str) -> str:
    """Collapse spaces and drop trailing punctuation ('Lakeshore Hardware Ltd.' -> '... Ltd')."""
    return re.sub(r"\s+", " ", text).strip(" .,;:-–—")


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def parse_handwritten_date(text: str) -> date | None:
    """'Aug 4/2026', 'Aug 6/26', 'Aug 17.26' or 'August 4, 2026' -> date."""
    # The separator before the year is usually '/', '.' or ','. A slash is sometimes read as a '1' ('25 126').
    match = re.search(r"([A-Za-z]{3})[a-z]*\.?\s*(\d{1,2})(?:st|nd|rd|th)?(?:\D{1,3}|\s+[1lI|])(\d{4}|\d{2})\b", text)
    if not match or match[1].lower() not in MONTHS:
        return None
    year = int(match[3]) + (2000 if len(match[3]) == 2 else 0)
    try:
        return date(year, MONTHS.index(match[1].lower()) + 1, int(match[2]))
    except ValueError:
        return None


def fix_outlier_years(paths: list[Path], rows: list[dict]) -> None:
    """Correct a year that does not fit the rest of the batch, and say so.

    The model reads the month and day reliably but sometimes misreads a handwritten year
    ('26' as '66' or '20'). Cheques captured together are written close together in time,
    so a date more than a year away from the batch's middle date gets the nearest
    plausible year instead. Every correction is printed as a warning for a human to check.
    """
    dated = []
    for path, row in zip(paths, rows):
        if (read := read_date(row["date"])) is not None:
            dated.append((path, row, read))
    if len(dated) < 3:
        return
    middle = sorted(d for _, _, d in dated)[len(dated) // 2]
    for path, row, read in dated:
        if abs((read - middle).days) <= 366:
            continue
        candidates = []
        for year in (middle.year - 1, middle.year, middle.year + 1):
            try:
                candidates.append(read.replace(year=year))
            except ValueError:  # Feb 29 in a non-leap year
                continue
        best = min(candidates, key=lambda d: abs((d - middle).days))
        warn(
            f"{path.name}: the year was read as {read.year}, which does not fit the other cheques in this "
            f"batch (around {middle:%b %Y}). Used {best.year}; please check."
        )
        row["date"] = format_date(best)


def parse_figures(text: str) -> Decimal | None:
    """The amount box: '1250-', '$2,075.—', '3,410.75' or '918.66' -> Decimal."""
    cleaned = re.sub(r"[^\d.,]", "", text).strip(".,")
    if not cleaned:
        return None
    if m := re.fullmatch(r"([\d,]+)[.,](\d{2})", cleaned):
        return Decimal(f"{m[1].replace(',', '')}.{m[2]}")
    digits = re.sub(r"\D", "", cleaned)
    return Decimal(digits) if digits else None


UNITS = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
NUMBER_WORDS = {w: i for i, w in enumerate(UNITS)} | {w: i * 10 for i, w in enumerate(TENS) if w}
NUMBER_WORDS |= {"hundred": 100, "thousand": 1000, "million": 1_000_000}
FILLER_WORDS = {"and", "dollars", "dollar", "only", "cents", "xx", "x", "no"}


def words_to_amount(text: str) -> Decimal | None:
    """'One thousand two hundred + fifty xx' -> 1250.00; 'Nine hundred eighteen 66/100' -> 918.66.

    Handwriting is messy, so each word is matched to the closest number word. Digits at the
    end of the line are the cents.
    """
    cents = 0
    ending = re.sub(r"[\s.\-–—]*\b(dollars?|cents?)\b[\s.]*$", "", text.strip(), flags=re.I)
    if m := re.search(r"(\d{1,2})\s*(?:/\s*(?:100|xx))?\s*$", ending.strip(" .-–—"), re.I):
        cents = int(m[1])
    total = current = 0
    found_number = False
    last_was_unit = False
    for token in re.findall(r"[a-z]+", text.lower()):
        if token in FILLER_WORDS:
            continue
        close = difflib.get_close_matches(token, NUMBER_WORDS, n=1, cutoff=0.75)
        if not close:
            continue
        value = NUMBER_WORDS[close[0]]
        found_number = True
        if value >= 1000:
            total += (current or 1) * value
            current = 0
        elif value == 100:
            current = (current or 1) * 100
        elif value >= 20:
            # "two forty" is how people say (and sometimes write) two hundred forty.
            if last_was_unit and 1 <= current % 100 <= 9:
                current += (current % 100) * 99
            current += value
        else:
            current += value
        last_was_unit = value < 20
    if not found_number:
        return None
    return Decimal(total + current) + Decimal(cents) / 100


def amount_to_words(amount: Decimal) -> str:
    """1250.00 -> 'One thousand two hundred fifty and 00/100'."""
    dollars, cents = int(amount), int(amount * 100) % 100

    def below_thousand(n: int) -> list[str]:
        words = []
        if n >= 100:
            words += [UNITS[n // 100], "hundred"]
            n %= 100
        if n >= 20:
            words.append(TENS[n // 10] + (f"-{UNITS[n % 10]}" if n % 10 else ""))
        elif n > 0:
            words.append(UNITS[n])
        return words

    words = []
    for scale, name in ((1_000_000, "million"), (1000, "thousand")):
        if dollars >= scale:
            words += below_thousand(dollars // scale) + [name]
            dollars %= scale
    words += below_thousand(dollars)
    text = " ".join(words) or "zero"
    return f"{text[0].upper()}{text[1:]} and {cents:02d}/100"


def settle_amount(path: Path, box_text: str, figures: Decimal | None, written: Decimal | None) -> Decimal | None:
    """Compare the amount read from the figures box with the amount read from the words."""
    if figures is None and written is None:
        warn(f"{path.name}: could not read the amount.")
        return None
    if figures is None or written is None:
        which = "amount in words" if written is None else "figures in the amount box"
        warn(f"{path.name}: could not read the {which}; the amount has no second reading to confirm it.")
        return figures if figures is not None else written
    if figures == written:
        return figures
    # A decimal point is easy to miss in handwriting: '1,746 20' reads as 174620.
    if re.sub(r"\D", "", box_text) == f"{written:.2f}".replace(".", ""):
        return written
    if int(figures) == int(written):
        warn(
            f"{path.name}: the dollars agree, but the cents read {figures % 1 * 100:02.0f} in the figures box "
            f"and {written % 1 * 100:02.0f} in the words. Used the figures; please check."
        )
        return figures
    warn(
        f"{path.name}: the figures read {figures:.2f} but the words read {written:.2f}. "
        f"Used the words (the legal amount on a cheque); please check."
    )
    return written


CHEQUE_COLUMNS = ["cheque_number", "date", "payee", "amount", "amount_in_words", "memo", "bank", "bank_address"]


def cheque_duplicates(rows: list[dict]) -> list[list[str]]:
    """A cheque number that appears twice, or the same payee, date and amount on two cheques."""
    by_number: dict[str, str] = {}
    by_details: dict[tuple, str] = {}
    found = []
    for r in rows:
        number, details = r["cheque_number"], (r["payee"].upper(), r["date"], r["amount"])
        if number and number in by_number:
            found.append([number, by_number[number], "Same cheque number"])
        elif details in by_details:
            found.append([number, by_details[details], "Same payee, date and amount"])
        by_number.setdefault(number, number)
        by_details.setdefault(details, number)
    return found


# ----------------------------------------------------------------------------- command line


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Turn cheques or receipts into clean CSV rows and spot duplicates.")
    parser.add_argument("type", choices=["cheque", "receipt"], help="what kind of document LOCATION holds")
    parser.add_argument("location", type=Path, help="a file, or a folder of files (PDF, PNG, JPG)")
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("output"), help="folder for the CSVs (default: output/)")
    args = parser.parse_args(argv)

    if not args.location.exists():
        print(f"Error: {args.location} does not exist.", file=sys.stderr)
        return 1
    documents = find_documents(args.location)
    if not documents:
        print(f"Error: no PDF, PNG or JPG files found at {args.location}.", file=sys.stderr)
        return 1

    reader = read_receipt if args.type == "receipt" else read_cheque
    print(f"Reading {len(documents)} {args.type}(s) through OpenRouter (Mistral OCR) ...", flush=True)
    try:
        with ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS) as pool:
            rows = list(pool.map(reader, documents))
    except OcrUnavailableError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 3
    if args.type == "receipt":
        header, table = receipt_table(rows)
        duplicates = receipt_duplicates(rows)
    else:
        fix_outlier_years(documents, rows)
        header, table = CHEQUE_COLUMNS, [[r[c] for c in CHEQUE_COLUMNS] for r in rows]
        duplicates = cheque_duplicates(rows)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    main_csv = args.output_dir / f"{args.type}s.csv"
    duplicates_csv = args.output_dir / f"{args.type}_duplicates.csv"
    write_csv(main_csv, header, table)
    write_csv(duplicates_csv, [f"{args.type}_number", "duplicate_of", "reason"], duplicates)

    print(f"Wrote {len(table)} {args.type}s to {main_csv}")
    print(ledger.summary())
    if duplicates:
        print(f"Found {len(duplicates)} duplicate(s), listed in {duplicates_csv}:")
        for number, original, reason in duplicates:
            print(f"  {number} duplicates {original}: {reason}")
    else:
        print(f"No duplicates found ({duplicates_csv} is empty).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
