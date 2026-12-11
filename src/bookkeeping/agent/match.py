"""Turn documents and statement lines into items: duplicates set aside, receipts matched to lines.

Everything here is deterministic. An item is one economic event:
- a receipt or bill, plus the statement line that paid it (if found);
- a cheque, plus the statement line that cleared it (if found);
- a statement line with no document.
"""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal

from rapidfuzz import fuzz, process, utils

from .models import Cheque, Item, Receipt, Statement, StatementLine, Vendor, VendorMatch

DAYS_BEFORE = 3  # a statement line may be dated up to 3 days before the receipt...
DAYS_AFTER = 7  # ...or up to 7 days after it (posting delays)
SAME_VENDOR = 80  # fuzzy score for "this line is from the receipt's vendor"
KNOWN_VENDOR = 90  # fuzzy score for "this is a vendor in the history"


def vendor_matches(name: str, vendors: list[Vendor], limit: int = 3) -> list[VendorMatch]:
    """The closest vendors in the history. Token-set matching ignores extra words such as
    'POS PURCHASE -' or a store number, so 'PARKING - GREEN P #4421' matches 'GREEN P'."""
    if not name.strip():
        return []
    by_name = {v.name: v for v in vendors}
    found = process.extract(name, list(by_name), scorer=fuzz.token_set_ratio, processor=utils.default_process, limit=limit)
    return [
        VendorMatch(
            vendor=v.name, account=v.account, account_name=v.account_name, tax_code=v.default_tax,
            basis=v.basis, score=round(score, 1),
        )
        for match, score, _ in found
        for v in [by_name[match]]
    ]


def _same_vendor(a: str, b: str) -> bool:
    return fuzz.token_set_ratio(a, b, processor=utils.default_process) >= SAME_VENDOR


def payment_kind(paid_by: str) -> str | None:
    """'card', 'bank', or None when the receipt does not say it was paid."""
    text = paid_by.lower()
    if re.search(r"visa|mastercard|master card|amex|american express|credit", text):
        return "card"
    if re.search(r"debit|cheque|check|bank|e-transfer|etransfer|cash", text):
        return "bank"
    return None


def _in_period(statement: Statement, when) -> bool:
    return statement.period_start is not None and statement.period_start <= when <= statement.period_end


def build_items(
    statements: list[Statement],
    receipts: list[Receipt],
    receipt_duplicates: dict[str, str],
    cheques: list[Cheque],
    cheque_duplicates: dict[str, str],
    vendors: list[Vendor],
    client: str,
) -> list[Item]:
    used: set[str] = set()
    all_lines = [line for s in statements for line in s.lines]
    items: list[Item] = []

    # Receipts and bills.
    for receipt in receipts:
        if receipt.number in receipt_duplicates:
            original = receipt_duplicates[receipt.number]
            item = Item(
                item_id=receipt.number, date=receipt.date, description=receipt.vendor, amount=-receipt.total,
                receipt=receipt, payment="not posted (duplicate)", duplicate_of=original,
            )
            item.flag("DUPLICATE", f"Same vendor, date, items and total as {original}; not posted.")
            items.append(item)
            continue
        items.append(_receipt_item(receipt, statements, all_lines, used))

    # Cheques.
    for cheque in cheques:
        if cheque.number in cheque_duplicates:
            item = Item(
                item_id=f"CHQ-{cheque.number}", date=cheque.date, description=cheque.payee, amount=-cheque.amount,
                cheque=cheque, payment="not posted (duplicate)", duplicate_of=f"CHQ-{cheque_duplicates[cheque.number]}",
            )
            item.flag("DUPLICATE", f"Repeats cheque {cheque_duplicates[cheque.number]}; not posted.")
            items.append(item)
            continue
        items.append(_cheque_item(cheque, all_lines, used))

    # Statement lines no document explains.
    for line in all_lines:
        if line.line_id not in used:
            items.append(Item(
                item_id=line.line_id, date=line.date, description=line.description, amount=line.amount, line=line,
                payment=f"{'card' if line.kind == 'card' else 'bank'} statement line, no receipt or bill",
            ))

    for item in items:
        name = item.receipt.vendor if item.receipt else item.cheque.payee if item.cheque else item.description
        item.vendor_matches = vendor_matches(name, vendors)
        if item.line and item.line.holder and not _same_vendor(item.line.holder, client):
            item.flag(
                "ENTITY_MISMATCH",
                f"The statement ({item.line.statement}) is in the name of {item.line.holder}, not {client}.",
            )
    return items


def _receipt_item(receipt: Receipt, statements: list[Statement], all_lines: list[StatementLine], used: set[str]) -> Item:
    kind = payment_kind(receipt.paid_by)
    item = Item(
        item_id=receipt.number, date=receipt.date, description=receipt.vendor, amount=-receipt.total,
        receipt=receipt, payment="",
    )
    if kind is None:
        item.payment = "not paid: no payment shown on the document" + (f" ({receipt.note})" if receipt.note else "")
        return item

    candidates = [
        line for line in all_lines
        if line.line_id not in used
        and line.kind == kind
        and abs(line.amount) == receipt.total
        and receipt.date - timedelta(days=DAYS_BEFORE) <= line.date <= receipt.date + timedelta(days=DAYS_AFTER)
        and _same_vendor(line.description, receipt.vendor)
    ]
    if not candidates:
        covering = [s for s in statements if s.kind == kind and _in_period(s, receipt.date)]
        item.payment = f"paid by {receipt.paid_by}; no matching {kind} statement line"
        if covering:
            item.flag(
                "PAYMENT_NOT_FOUND",
                f"Receipt says paid by {receipt.paid_by}, but no line for {receipt.total} appears on "
                f"{covering[0].path.split('/')[-1]}, which covers {receipt.date}.",
            )
        return item

    candidates.sort(key=lambda line: abs((line.date - receipt.date).days))
    line = candidates[0]
    if len(candidates) > 1 and (candidates[1].date - receipt.date) == (line.date - receipt.date):
        item.flag("AMBIGUOUS_MATCH", f"{len(candidates)} statement lines fit this receipt; matched {line.line_id}.")
    used.add(line.line_id)
    item.line = line
    item.amount = line.amount
    item.payment = f"paid by {receipt.paid_by}; matched to {kind} statement line {line.line_id}"
    if line.amount > 0:
        item.flag(
            "SIGN_MISMATCH",
            f"The receipt reads like a purchase, but statement line {line.line_id} ({line.description}) "
            f"is money returned: treat it as a refund.",
        )
    return item


def _cheque_item(cheque: Cheque, all_lines: list[StatementLine], used: set[str]) -> Item:
    item = Item(
        item_id=f"CHQ-{cheque.number}", date=cheque.date, description=cheque.payee, amount=-cheque.amount,
        cheque=cheque, payment="paid by cheque from the chequing account",
    )
    pattern = re.compile(rf"\b(?:CHEQUE|CHQ|CHK)\s*#?\s*{re.escape(cheque.number)}\b", re.I)
    for line in all_lines:
        if line.line_id in used or line.kind != "bank" or abs(line.amount) != cheque.amount:
            continue
        if pattern.search(line.description):
            used.add(line.line_id)
            item.line = line
            item.payment = f"paid by cheque; cleared as bank statement line {line.line_id}"
            break
    return item


def money(value: Decimal) -> str:
    return f"{value:.2f}"
