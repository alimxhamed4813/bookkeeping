"""Part 2 agent, live: calls DeepSeek V4.1 Flash through OpenRouter (about $0.03 a run).

Skipped by default. Run with:  uv run pytest -m live

Uses the hand-checked Part 1 CSVs as input, so a failure here is the agent's, not the OCR's.
"""

import os
from pathlib import Path

import pytest

from bookkeeping.agent.evaluate import read, score
from bookkeeping.agent.run import main

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("OPENROUTER_API_KEY"), reason="needs OPENROUTER_API_KEY"),
]


def test_live_run_meets_the_bar(tmp_path):
    assert main([
        "--client", str(ROOT / "part_two_materials"),
        "--statements",
        str(ROOT / "examples" / "Sample Statement 1 - Maple Northern Bank chequing.pdf"),
        str(ROOT / "examples" / "Sample Statement 2 - Lakeshore Trust business credit card.pdf"),
        "--receipts", str(TESTS / "expected_outputs" / "receipts.csv"),
        "--cheques", str(TESTS / "expected_outputs" / "cheques.csv"),
        "-o", str(tmp_path),
    ]) == 0
    result = score(read(tmp_path / "entries.csv"), read(TESTS / "expected_part2" / "entries.csv"))
    # The bar: nothing the agent lets through unreviewed is wrong, and nothing that must be checked slips past.
    assert result["unflagged_but_wrong"] == []
    assert result["missed_flags"] == []
    assert result["missed_reviews"] == []
    assert result["coding_errors"] == {}
