"""Reading and writing amounts and dates as statements print them."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

MONTHS = {"JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"}

# Characters OCR commonly confuses with digits. Only applied to tokens that are
# otherwise shaped like an amount.
_OCR_DIGIT_FIXES = str.maketrans({"O": "0", "o": "0", "S": "5", "s": "5", "l": "1", "I": "1", "B": "8"})
_AMOUNT_SHAPE = re.compile(r"^\(?-?\$?[0-9OoSslIB][0-9OoSslIB,.]*[.,][0-9OoSslIB]{2}\)?-?$")


def parse_amount(token: str) -> Decimal | None:
    """Parse '1,234.56', '$1,234.56', '(12.00)' or '12.00-' into a Decimal.

    Returns None if the token is not an amount. The last '.dd' or ',dd' is always
    taken as cents, which also repairs OCR reading '990.00' as '990,00'.
    """
    token = token.strip()
    if not _AMOUNT_SHAPE.match(token):
        return None
    negative = token.startswith(("(", "-")) or token.endswith("-")
    core = token.strip("()$-").translate(_OCR_DIGIT_FIXES)
    if len(core) < 4 or core[-3] not in ".,":
        return None
    whole = core[:-3].replace(",", "").replace(".", "")
    cents = core[-2:]
    if not (whole.isdigit() and cents.isdigit()):
        return None
    value = Decimal(f"{whole}.{cents}")
    return -value if negative else value


def format_amount(value: Decimal) -> str:
    """Format the way the statements print amounts: '1,234.50'."""
    return f"{value:,.2f}"


_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_MONTH_DAY = re.compile(r"^([A-Za-z]{3}) (\d{1,2})$")


def is_date(text: str) -> bool:
    """'Dec 16', 'SEP 06' or '2026-08-04'."""
    text = text.strip()
    if m := _ISO_DATE.match(text):
        try:
            date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return False
        return True
    if m := _MONTH_DAY.match(text):
        return m[1].upper() in MONTHS and 1 <= int(m[2]) <= 31
    return False


_MONTH_NUMBERS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1
)}
_PERIOD_PATTERNS = [
    # "Statement period: Dec 15, 2025 to Jan 14, 2026" / "Sep 6, 2026 - Oct 5, 2026"
    re.compile(r"([A-Za-z]{3,9}\.? \d{1,2}, \d{4})\s*(?:to|-|–|through)\s*([A-Za-z]{3,9}\.? \d{1,2}, \d{4})", re.I),
    # "Period: 2026-08-01 to 2026-08-31"
    re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:to|-|–|through)\s*(\d{4}-\d{2}-\d{2})", re.I),
]


def _full_date(text: str) -> date | None:
    """'2026-08-01' or 'Dec 15, 2025' -> date."""
    if m := _ISO_DATE.match(text):
        return date(int(m[1]), int(m[2]), int(m[3]))
    if m := re.match(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})$", text):
        month = _MONTH_NUMBERS.get(m[1].upper())
        return date(int(m[3]), month, int(m[2])) if month else None
    return None


def find_period(text: str) -> tuple[date | None, date | None]:
    """The statement period printed in the header, or (None, None)."""
    for pattern in _PERIOD_PATTERNS:
        if m := pattern.search(text):
            return _full_date(m[1]), _full_date(m[2])
    return None, None


def resolve_year(month: int, day: int, start: date, end: date) -> date:
    """Give a yearless date ('Dec 16') the year that puts it inside, or nearest to, the period.

    A statement from Dec 15, 2025 to Jan 14, 2026 prints 'Dec 16' and 'Jan 02' with no year.
    """
    def distance(d: date) -> int:
        return (start - d).days if d < start else (d - end).days if d > end else 0

    candidates = []
    for year in range(start.year - 1, end.year + 2):
        try:
            candidates.append(date(year, month, day))
        except ValueError:  # Feb 29 in a non-leap year
            continue
    return min(candidates, key=distance)


def parse_statement_date(text: str, start: date | None, end: date | None) -> date | None:
    """'2026-08-04', or 'Dec 16' / 'SEP 06' with the year taken from the statement period."""
    text = text.strip()
    if m := _ISO_DATE.match(text):
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = _MONTH_DAY.match(text)
    if not m or start is None or end is None:
        return None
    return resolve_year(_MONTH_NUMBERS[m[1].upper()], int(m[2]), start, end)


# Go Fig's date style (from the Week 1 brief), used in every CSV this project writes.
DATE_FORMAT = "%d/%m/%Y"


def format_date(d: date) -> str:
    """date(2026, 9, 6) -> '06/09/2026'."""
    return d.strftime(DATE_FORMAT)


def read_date(text: str) -> date | None:
    """'06/09/2026' (Go Fig's style) or '2026-09-06' (ISO) -> date; anything else -> None."""
    text = (text or "").strip()
    if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text):
        try:
            return date(int(m[3]), int(m[2]), int(m[1]))
        except ValueError:
            return None
    if m := _ISO_DATE.match(text):
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None
