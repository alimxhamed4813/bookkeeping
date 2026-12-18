from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

Treatment = Literal[
    "expense", "bill", "refund", "transfer", "bill_payment", "income", "loan_payment", "tax_remittance", "other",
]
TaxCode = Literal["HST 13%", "HST 50%", "Exempt", "Out of scope"]
Confidence = Literal["high", "medium", "low"]
CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}


class Account(BaseModel):
    number: str
    name: str
    type: str
    default_tax: str
    notes: str = ""


class Vendor(BaseModel):
    name: str
    account: str
    account_name: str
    default_tax: str
    basis: str = ""


class VendorMatch(BaseModel):
    vendor: str
    account: str
    account_name: str
    tax_code: str
    basis: str
    score: float


class StatementLine(BaseModel):
    line_id: str
    account: str
    kind: Literal["bank", "card"]
    statement: str
    holder: str
    date: date
    description: str
    amount: Decimal


class Statement(BaseModel):
    path: str
    kind: Literal["bank", "card"]
    account: str
    holder: str
    period_start: date | None
    period_end: date | None
    reconciles: bool | None
    lines: list[StatementLine]


class ReceiptItem(BaseModel):
    description: str
    amount: Decimal


class Receipt(BaseModel):
    number: str
    vendor: str
    location: str
    date: date
    items: list[ReceiptItem]
    subtotal: Decimal | None
    tax_label: str
    tax_amount: Decimal | None
    total: Decimal
    paid_by: str
    note: str


class Cheque(BaseModel):
    number: str
    date: date | None
    payee: str
    amount: Decimal
    memo: str
    bank: str


class Flag(BaseModel):
    code: str
    severity: Literal["review", "documents", "note"]
    reason: str


class Item(BaseModel):

    item_id: str
    date: date | None
    description: str
    amount: Decimal
    receipt: Receipt | None = None
    cheque: Cheque | None = None
    line: StatementLine | None = None
    payment: str
    paid_with: Literal["card", "bank"] | None = None
    duplicate_of: str | None = None
    held: bool = False
    vendor_matches: list[VendorMatch] = Field(default_factory=list)
    flags: list[Flag] = Field(default_factory=list)

    @property
    def not_posted(self) -> bool:
        return self.duplicate_of is not None or self.held

    @property
    def sources(self) -> str:
        parts = []
        if self.receipt:
            parts.append(self.receipt.number)
        if self.cheque:
            parts.append(self.cheque.number)
        if self.line:
            parts.append(self.line.line_id)
        return " + ".join(parts)

    def flag(self, code: str, reason: str, severity: Literal["review", "documents", "note"] = "review") -> None:
        if not any(f.code == code for f in self.flags):
            self.flags.append(Flag(code=code, severity=severity, reason=reason))


class Coding(BaseModel):
    """What the agent decides for one item."""

    treatment: Treatment
    account_number: str = Field(description="An account number from the chart of accounts.")
    tax_code: TaxCode
    confidence: Confidence
    concerns: list[str] = Field(description="Anything a bookkeeper should check. Empty if none.")
    explanation: str = Field(description="One or two plain sentences naming the evidence used.")


class Entry(BaseModel):

    item_id: str
    sources: str
    date: str
    description: str
    treatment: str
    account: str
    account_name: str
    tax_code: str
    amount: str
    hst: str
    net: str
    bank_account: str
    confidence: str
    needs_review: bool
    flags: list[Flag]
    explanation: str
    cost_usd: Decimal = Decimal(0)
    seconds: float = 0.0
