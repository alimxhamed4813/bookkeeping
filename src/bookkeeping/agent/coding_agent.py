"""The coding agent: one PydanticAI run per item, on DeepSeek V4.1 Flash through OpenRouter."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.models import Model

from .match import vendor_matches
from .models import Account, Coding, Item, StatementLine, Vendor

PROMPT_VERSION = "coding_v1"
PROMPT_FILE = Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md"
MODEL_NAME = "deepseek/deepseek-v4.1-flash"
PROVIDER = "coreweave"  # pinned, with fallbacks off: $0.13 / $0.59 per million tokens

# Which account types each treatment may post to.
ALLOWED_TYPES = {
    "expense": {"Expense", "Cost of Sales", "Asset"},
    "bill": {"Expense", "Cost of Sales", "Asset"},
    "refund": {"Expense", "Cost of Sales", "Asset"},
    "transfer": {"Bank", "Credit Card"},
    "bill_payment": {"Liability"},
    "income": {"Income"},
    "loan_payment": {"Liability"},
    "tax_remittance": {"Liability"},
}
OUT_OF_SCOPE = {"transfer", "bill_payment", "loan_payment", "tax_remittance"}


@dataclass
class Deps:
    chart: dict[str, Account]
    vendors: list[Vendor]
    lines: list[StatementLine] = field(default_factory=list)


def instructions(client: str, chart: dict[str, Account], vendors: list[Vendor]) -> str:
    chart_rows = "\n".join(f"| {a.number} | {a.name} | {a.type} | {a.default_tax} | {a.notes} |" for a in chart.values())
    vendor_rows = "\n".join(
        f"| {v.name} | {v.account} | {v.account_name} | {v.default_tax} | {v.basis} |" for v in vendors
    )
    return PROMPT_FILE.read_text().format(client=client, chart=chart_rows, vendors=vendor_rows)


def openrouter_model(reasoning: str = "low") -> tuple[Model, dict]:
    """The pinned OpenRouter model and its settings. Needs OPENROUTER_API_KEY (loaded from .env)."""
    from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
    from pydantic_ai.providers.openrouter import OpenRouterProvider

    from ..ocr import api_key

    model = OpenRouterModel(MODEL_NAME, provider=OpenRouterProvider(api_key=api_key()))
    settings = OpenRouterModelSettings(
        temperature=0,
        seed=0,
        openrouter_provider={"order": [PROVIDER], "allow_fallbacks": False},
        openrouter_usage={"include": True},
        openrouter_reasoning={"effort": reasoning},
    )
    return model, settings


def build_agent(client: str, chart: dict[str, Account], vendors: list[Vendor]) -> Agent[Deps, Coding]:
    agent: Agent[Deps, Coding] = Agent(
        output_type=Coding,
        deps_type=Deps,
        instructions=instructions(client, chart, vendors),
        retries=2,
        defer_model_check=True,
    )

    @agent.tool
    def find_vendor(ctx: RunContext[Deps], name: str) -> list[dict]:
        """Search the vendor history for a name. Returns the 3 closest vendors with a similarity score out of 100."""
        return [m.model_dump() for m in vendor_matches(name, ctx.deps.vendors)]

    @agent.tool
    def search_payments(ctx: RunContext[Deps], amount: str, date_from: str, date_to: str) -> list[dict]:
        """Find statement lines whose amount is within 1.00 of `amount` (either sign), dated between
        date_from and date_to (YYYY-MM-DD). Use it when a receipt says it was paid but no line was matched."""
        try:
            target = abs(Decimal(amount))
            start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        except Exception as exc:
            raise ModelRetry("amount must be a number and dates must be YYYY-MM-DD") from exc
        return [
            {"line_id": line.line_id, "date": line.date.isoformat(), "description": line.description,
             "amount": str(line.amount), "statement": line.statement}
            for line in ctx.deps.lines
            if abs(abs(line.amount) - target) <= 1 and start <= line.date <= end
        ][:10]

    @agent.output_validator
    def check_coding(ctx: RunContext[Deps], coding: Coding) -> Coding:
        account = ctx.deps.chart.get(coding.account_number)
        if account is None:
            raise ModelRetry(f"Account {coding.account_number} is not in the chart of accounts. Choose one that is.")
        allowed = ALLOWED_TYPES.get(coding.treatment)
        if allowed and account.type not in allowed:
            raise ModelRetry(
                f"A {coding.treatment} can't post to {account.number} {account.name} (a {account.type} account). "
                f"Use an account of type: {', '.join(sorted(allowed))}."
            )
        if coding.treatment in OUT_OF_SCOPE and coding.tax_code != "Out of scope":
            raise ModelRetry(f"A {coding.treatment} is 'Out of scope' for HST.")
        if coding.account_number == "7200" and not coding.concerns:
            raise ModelRetry("Account 7200 Miscellaneous needs a concern explaining why no other account fits.")
        return coding

    return agent


def item_prompt(item: Item) -> str:
    """The item as compact JSON for the agent."""
    data = {
        "item_id": item.item_id,
        "date": item.date.isoformat() if item.date else None,
        "description": item.description,
        "amount": str(item.amount),
        "payment": item.payment,
        "receipt_or_bill": item.receipt.model_dump(mode="json") if item.receipt else None,
        "cheque": item.cheque.model_dump(mode="json") if item.cheque else None,
        "statement_line": item.line.model_dump(mode="json", exclude={"holder"}) if item.line else None,
        "vendor_history_matches": [m.model_dump() for m in item.vendor_matches],
        "flags_so_far": [f"{f.code}: {f.reason}" for f in item.flags],
    }
    return "Code this item:\n" + json.dumps(data, indent=1)
