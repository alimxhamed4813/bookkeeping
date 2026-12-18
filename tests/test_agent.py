"""Part 2 agent, offline: no network, no cost.

The model is replaced by PydanticAI's FunctionModel, so these tests check everything around it:
building items, matching receipts to statement lines, duplicates, HST math, flags, the confidence
gate, the output validator and the scorer.
"""

import asyncio
import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from bookkeeping.agent.coding_agent import Deps, build_agent
from bookkeeping.agent.evaluate import read, score, stability
from bookkeeping.agent.load import (
    find_client_files, load_chart, load_cheques, load_duplicates, load_receipts, load_statements, load_vendors,
)
from bookkeeping.agent.match import build_items, split_by_holder, vendor_matches
from bookkeeping.agent.models import Coding, Item, Receipt, ReceiptItem
from bookkeeping.agent.rules import hst_amounts, make_entry
from bookkeeping.agent.run import code_items, write_outputs

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
KEY_PATH = TESTS / "expected_part2" / "entries.csv"
# Pinecrest's own documents: its card statement and the receipts. Statement 1 is another business's
# (Harbourview Landscaping), and the cheques carry nothing that ties them to Pinecrest.
STATEMENTS = [ROOT / "examples" / "Sample Statement 2 - Lakeshore Trust business credit card.pdf"]
OTHER_BUSINESS_STATEMENT = ROOT / "examples" / "Sample Statement 1 - Maple Northern Bank chequing.pdf"


@pytest.fixture(scope="module")
def setup():
    chart_path, vendors_path, client = find_client_files(ROOT / "part_two_materials")
    chart, vendors = load_chart(chart_path), load_vendors(vendors_path)
    # Both have a text layer: no OCR needed. Harbourview's statement is set aside, but kept as evidence.
    statements, other = split_by_holder(load_statements([OTHER_BUSINESS_STATEMENT, *STATEMENTS], chart), client)
    part1 = TESTS / "expected_outputs"
    items = build_items(
        statements,
        load_receipts(part1 / "receipts.csv"), load_duplicates(part1 / "receipt_duplicates.csv"),
        [], {},
        vendors, client, other_statements=other,
    )
    return client, chart, vendors, statements, items


@pytest.fixture(scope="module")
def key():
    return read(KEY_PATH)


# --------------------------------------------------------------------------- loading


def test_client_files_and_statement_accounts(setup):
    client, chart, vendors, statements, _ = setup
    assert client == "Pinecrest Bakery Inc"
    assert len(chart) == 33 and len(vendors) == 17
    assert [(s.kind, s.account, s.holder) for s in statements] == [("card", "1010", "PINECREST BAKERY INC.")]
    assert [len(s.lines) for s in statements] == [18]


def test_vendor_matching_ignores_statement_prefixes(setup):
    _, _, vendors, _, _ = setup
    assert vendor_matches("PARKING - GREEN P #4421", vendors)[0].vendor == "GREEN P"
    assert vendor_matches("POS PURCHASE - FUEL STOP 33", vendors)[0].score == 100
    assert vendor_matches("PREAUTH DEBIT - CITY HYDRO", vendors)[0].score < 90


# --------------------------------------------------------------------------- items and matching


def test_items_are_exactly_the_answer_keys(setup, key):
    items = {i.item_id: i for i in setup[4]}
    assert sorted(items) == sorted(key)
    for item_id, row in key.items():
        assert items[item_id].sources == row["sources"].replace("CHQ-", ""), item_id


def test_receipts_match_their_statement_lines(setup):
    items = {i.item_id: i for i in setup[4]}
    assert items["R11"].line.description == "PARKING - GREEN P #4421"  # fuzzy vendor match
    assert items["R16"].line is None and items["R16"].payment.startswith("not paid")


def test_debit_receipts_outside_the_period_are_held_for_review(setup):
    items = {i.item_id: i for i in setup[4]}
    for receipt_id, line_id in (("R05", "1000-06"), ("R06", "1000-19"), ("R12", "1000-02"), ("R13", "1000-14")):
        item = items[receipt_id]
        assert item.held and item.not_posted and item.line is None
        assert [(f.code, f.severity) for f in item.flags] == [("OUT_OF_PERIOD", "review")]
        assert "06/09/2026 to 05/10/2026" in item.flags[0].reason
        assert line_id in item.flags[0].reason and "HARBOURVIEW LANDSCAPING LTD." in item.flags[0].reason


def test_out_of_period_needs_only_the_clients_statements(setup):
    client, chart, vendors, statements, _ = setup
    receipts = load_receipts(TESTS / "expected_outputs" / "receipts.csv")
    r05 = next(i for i in build_items(statements, receipts, {}, [], {}, vendors, client) if i.item_id == "R05")
    assert r05.held and "Harbourview" not in r05.flags[0].reason.title()  # no other statement given: period only


def test_debit_receipts_with_no_statements_at_all_are_noted_not_held(setup):
    client, _, vendors, _, _ = setup
    receipts = load_receipts(TESTS / "expected_outputs" / "receipts.csv")
    r05 = next(i for i in build_items([], receipts, {}, [], {}, vendors, client) if i.item_id == "R05")
    assert not r05.held and [(f.code, f.severity) for f in r05.flags] == [("PAYMENT_UNCONFIRMED", "note")]


def test_duplicates_and_sign_mismatch_are_flagged(setup):
    items = {i.item_id: i for i in setup[4]}
    assert items["R02"].duplicate_of == "R01" and items["R02"].line is None  # doesn't consume R01's line
    assert items["R15"].duplicate_of == "R06"
    assert [f.code for f in items["R08"].flags] == ["SIGN_MISMATCH"]
    assert items["R08"].amount == Decimal("32.50")


def test_statement_in_another_business_name_is_set_aside(setup):
    client, chart, vendors, _, _ = setup
    statements = load_statements([OTHER_BUSINESS_STATEMENT, *STATEMENTS], chart)
    kept, skipped = split_by_holder(statements, client)
    assert [s.holder for s in kept] == ["PINECREST BAKERY INC."]
    assert [s.holder for s in skipped] == ["HARBOURVIEW LANDSCAPING LTD."]

    # If it is included anyway (--include-other-businesses), every one of its lines is flagged.
    items = build_items(skipped, [], {}, [], {}, vendors, client)
    assert len(items) == 20
    assert all(any(f.code == "ENTITY_MISMATCH" for f in i.flags) for i in items)


def test_cheques_post_from_the_chequing_account(setup):
    client, chart, vendors, _, _ = setup
    cheques = load_cheques(TESTS / "expected_outputs" / "cheques.csv")
    items = build_items([], [], {}, cheques, {}, vendors, client)
    assert [i.item_id for i in items] == [f"CHQ-{n}" for n in range(1001, 1011)]
    coding = Coding(treatment="expense", account_number="6300", tax_code="Exempt", confidence="low",
                    concerns=["new vendor"], explanation="x")
    assert make_entry(items[4], coding, chart).bank_account == "1000"


# --------------------------------------------------------------------------- HST math


def _item(amount, tax=None, receipt=True):
    r = Receipt(
        number="X1", vendor="V", location="", date=date(2026, 1, 1),
        items=[ReceiptItem(description="a", amount=Decimal("100.00"))], subtotal=Decimal("100.00"),
        tax_label="HST 13%", tax_amount=Decimal(tax) if tax else None, total=Decimal("113.00"), paid_by="", note="",
    )
    return Item(item_id="X1", date=date(2026, 1, 1), description="V", amount=Decimal(amount),
                receipt=r if receipt else None, payment="")


@pytest.mark.parametrize(
    "amount, tax, receipt, code, hst, net",
    [
        ("-113.00", "13.00", True, "HST 13%", "-13.00", "-100.00"),  # from the receipt's tax line
        ("-215.40", None, False, "HST 13%", "-24.78", "-190.62"),  # estimated: 13/113
        ("32.50", "3.74", True, "HST 13%", "3.74", "28.76"),  # a refund keeps its sign
        ("-113.00", "13.00", True, "HST 50%", "-6.50", "-106.50"),  # meals: half claimable
        ("-6.99", None, False, "Exempt", "0.00", "-6.99"),
        ("1500.00", None, False, "Out of scope", "0.00", "1500.00"),
    ],
)
def test_hst_amounts(amount, tax, receipt, code, hst, net):
    got = hst_amounts(_item(amount, tax, receipt), code)
    assert got == (Decimal(hst), Decimal(net))


# --------------------------------------------------------------------------- the whole pipeline, with a scripted model


def _oracle_coding(row: dict) -> dict:
    """What a perfect agent would answer, per the answer key."""
    if row["score_coding"] == "yes":
        return {"treatment": row["treatment"], "account_number": row["account"], "tax_code": row["tax_code"],
                "confidence": "low" if row["must_review"] == "yes" else "high",
                "concerns": [], "explanation": row["rationale"]}
    # Not scored in the key: any valid, cautious answer.
    account = {"income": "4200", "other": "7200"}.get(row["treatment"], "7200")
    return {"treatment": row["treatment"], "account_number": account, "tax_code": "Exempt", "confidence": "low",
            "concerns": ["Unclear item; a bookkeeper should decide."], "explanation": row["rationale"]}


def _scripted_model(key: dict, answers: dict | None = None) -> FunctionModel:
    def respond(messages, info: AgentInfo) -> ModelResponse:
        prompt = messages[0].parts[-1].content
        item_id = json.loads(prompt.split("\n", 1)[1])["item_id"]
        args = (answers or {}).get(item_id) or _oracle_coding(key[item_id])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])
    return FunctionModel(respond)


def test_a_perfect_agent_reproduces_the_answer_key(setup, key, tmp_path):
    client, chart, vendors, statements, items = setup
    items = [i.model_copy(deep=True) for i in items]
    agent = build_agent(client, chart, vendors)
    deps = Deps(chart=chart, vendors=vendors, lines=[l for s in statements for l in s.lines])
    entries, traces, _ = asyncio.run(
        code_items(items, agent, deps, _scripted_model(key), {}, concurrency=5, max_cost=Decimal("1"))
    )
    write_outputs(tmp_path, entries, traces, {})
    result = score(read(tmp_path / "entries.csv"), key)
    assert result["missing_items"] == [] and result["extra_items"] == []
    assert result["coding_errors"] == {}
    assert result["missed_flags"] == []
    assert result["missed_reviews"] == []
    assert result["unflagged_but_wrong"] == []
    assert result["sent_to_review_unnecessarily"] == []
    assert result["unflagged_precision"] == "100.0%"
    by_id = {e.item_id: e for e in entries}
    assert by_id["R05"].treatment == "not_posted" and by_id["R05"].needs_review  # held out: outside the period
    assert not any(t["item_id"] == "R05" for t in traces)  # and never sent to the model

    # review.csv: every flagged item, review first, then the missing-receipt follow-ups.
    with (tmp_path / "review.csv").open() as f:
        review = list(csv.DictReader(f))
    assert {r["needs"] for r in review} == {"review", "receipt from client"}
    assert review[0]["needs"] == "review" and review[-1]["needs"] == "receipt from client"


def test_validator_sends_bad_answers_back(setup, key):
    client, chart, vendors, statements, items = setup
    item = next(i for i in items if i.item_id == "1010-17").model_copy(deep=True)
    calls = []

    def respond(messages, info: AgentInfo) -> ModelResponse:
        calls.append(len(messages))
        args = (
            {"treatment": "expense", "account_number": "9999", "tax_code": "Exempt", "confidence": "high",
             "concerns": [], "explanation": "x"}
            if len(calls) == 1 else _oracle_coding(key["1010-17"])
        )
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    agent = build_agent(client, chart, vendors)
    deps = Deps(chart=chart, vendors=vendors)
    entries, _, _ = asyncio.run(code_items([item], agent, deps, FunctionModel(respond), {}, 1, Decimal("1")))
    assert len(calls) == 2  # retried once with the reason
    assert entries[0].account == "6150"


def test_agent_cannot_raise_confidence_past_the_flags(setup, key):
    client, chart, vendors, statements, items = setup
    item = next(i for i in items if i.item_id == "R08").model_copy(deep=True)
    coding = Coding(treatment="refund", account_number="5100", tax_code="HST 13%", confidence="high",
                    concerns=[], explanation="x")
    entry = make_entry(item, coding, chart)
    assert entry.confidence == "low" and entry.needs_review  # SIGN_MISMATCH caps it


# --------------------------------------------------------------------------- scorer


def test_scorer_on_the_key_itself(key):
    entries = {i: {**row, "needs_review": row["must_review"], "flags": row["required_flags"]} for i, row in key.items()}
    result = score(entries, key)
    assert result["coding_accuracy"] == "100.0%" and result["unflagged_precision"] == "100.0%"
    entries["R01"] = {**entries["R01"], "account": "5020"}
    result = score(entries, key)
    assert "R01" in result["coding_errors"] and result["unflagged_but_wrong"] == ["R01"]


def test_stability_reports_changes():
    a = {"X": {"treatment": "expense", "account": "5000", "tax_code": "HST 13%", "needs_review": "no"}}
    b = {"X": {"treatment": "expense", "account": "5020", "tax_code": "HST 13%", "needs_review": "no"}}
    assert stability([a, a]) == []
    assert len(stability([a, b])) == 1
