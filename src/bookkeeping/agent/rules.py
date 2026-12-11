"""After the agent decides: HST amounts, the remaining flags, and the confidence gate."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .models import CONFIDENCE_ORDER, Account, Coding, Entry, Item
from .match import KNOWN_VENDOR

CENT = Decimal("0.01")
PURCHASE_TREATMENTS = {"expense", "bill", "refund"}


def hst_amounts(item: Item, tax_code: str) -> tuple[Decimal, Decimal]:
    """(claimable HST, net) for the item, both with the item's sign.

    HST comes from the receipt's tax line when there is one; otherwise it is estimated as 13/113
    of the total. For "HST 50%" (meals), half of the HST is claimable. Exempt and Out of scope: 0.
    """
    amount = item.amount
    if tax_code not in ("HST 13%", "HST 50%"):
        return Decimal("0.00"), amount
    receipt = item.receipt
    if receipt is not None and receipt.tax_amount is not None and receipt.tax_amount > 0:
        hst = receipt.tax_amount
    else:
        hst = (abs(amount) * 13 / 113).quantize(CENT, ROUND_HALF_UP)
    if tax_code == "HST 50%":
        hst = (hst / 2).quantize(CENT, ROUND_HALF_UP)
    hst = hst.copy_sign(amount) if amount else hst
    return hst, amount - hst


def receipt_arithmetic(item: Item) -> None:
    receipt = item.receipt
    if receipt is None or receipt.subtotal is None:
        return
    if receipt.items and sum(i.amount for i in receipt.items) != receipt.subtotal:
        item.flag("ARITHMETIC", f"Receipt {receipt.number}: the line items don't add up to the subtotal {receipt.subtotal}.")
    if receipt.tax_amount is not None and receipt.subtotal + receipt.tax_amount != receipt.total:
        item.flag("ARITHMETIC", f"Receipt {receipt.number}: subtotal + tax doesn't equal the total {receipt.total}.")


def flag_after_coding(item: Item, coding: Coding) -> None:
    if coding.account_number == "7200":
        item.flag("MISC_ACCOUNT", "Coded to Miscellaneous Expense; check whether a better account fits.")
    if coding.treatment in PURCHASE_TREATMENTS:
        best = item.vendor_matches[0] if item.vendor_matches else None
        if best is None or best.score < KNOWN_VENDOR:
            item.flag("NEW_VENDOR", f"'{item.description}' is not in the vendor history.")
        elif coding.account_number != best.account:
            item.flag(
                "HISTORY_CONFLICT",
                f"Vendor history codes {best.vendor} to {best.account} ({best.account_name}); "
                f"the agent chose {coding.account_number}.",
            )
        if coding.tax_code in ("HST 13%", "HST 50%") and item.receipt is None:
            item.flag(
                "RECEIPT_MISSING",
                "HST is claimed without a receipt or bill; it is estimated as 13/113 of the total. Ask the client for the receipt.",
                severity="documents",
            )
    if coding.concerns:
        # The agent decides whether its own concerns hold the item back, through its confidence:
        # when it is highly confident they are kept as notes, otherwise the item goes to review.
        if coding.confidence == "high":
            item.flag("AGENT_NOTE", "; ".join(coding.concerns), severity="note")
        else:
            item.flag("AGENT_CONCERN", "; ".join(coding.concerns))


def bank_account_for(item: Item, coding: Coding) -> str:
    """The account the money moved through: the statement's account, AP for a bill, chequing for a cheque."""
    if coding.treatment == "bill":
        return "2000"
    if item.line is not None:
        return item.line.account
    if item.cheque is not None:
        return "1000"
    return ""


def make_entry(item: Item, coding: Coding | None, chart: dict[str, Account], cost: Decimal = Decimal(0), seconds: float = 0.0) -> Entry:
    """Combine the item and the agent's coding into a row, applying the confidence gate."""
    date = item.date.strftime("%d/%m/%Y") if item.date else ""
    if coding is None:  # duplicates, or the agent failed
        return Entry(
            item_id=item.item_id, sources=item.sources, date=date, description=item.description,
            treatment="not_posted" if item.duplicate_of else "", account="", account_name="", tax_code="",
            amount=f"{item.amount:.2f}", hst="", net="", bank_account="", confidence="low",
            needs_review=True, flags=item.flags, explanation="; ".join(f.reason for f in item.flags),
            cost_usd=cost, seconds=seconds,
        )

    receipt_arithmetic(item)
    flag_after_coding(item, coding)
    hst, net = hst_amounts(item, coding.tax_code)

    # The gate: code sets the ceiling from hard evidence; the agent can only lower it.
    review_flags = [f for f in item.flags if f.severity == "review"]
    ceiling = "high" if not review_flags else "low"
    confidence = min(ceiling, coding.confidence, key=CONFIDENCE_ORDER.__getitem__)
    account = chart.get(coding.account_number)
    return Entry(
        item_id=item.item_id, sources=item.sources, date=date, description=item.description,
        treatment=coding.treatment, account=coding.account_number, account_name=account.name if account else "",
        tax_code=coding.tax_code, amount=f"{item.amount:.2f}", hst=f"{hst:.2f}", net=f"{net:.2f}",
        bank_account=bank_account_for(item, coding), confidence=confidence,
        needs_review=bool(review_flags) or confidence != "high", flags=item.flags,
        explanation=coding.explanation, cost_usd=cost, seconds=seconds,
    )
