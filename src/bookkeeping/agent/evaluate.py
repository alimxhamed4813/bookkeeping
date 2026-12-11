"""`uv run agent-eval`: score an entries.csv against the answer key, and compare repeated runs.

The headline number is **unflagged precision**: of the items the agent did not send for review,
how many are fully right. A bookkeeper only trusts the tool if that is 100%.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

DEFAULT_KEY = Path("tests/expected_part2/entries.csv")
CODING_FIELDS = ["treatment", "account", "tax_code", "amount", "hst", "net", "bank_account"]


def read(path: Path) -> dict[str, dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return {row["item_id"]: row for row in csv.DictReader(f)}


def coding_errors(got: dict, want: dict) -> list[str]:
    """Fields where the output differs from the key, for items whose coding is scored."""
    if want["treatment"] == "not_posted":
        return [] if got["treatment"] == "not_posted" else [f"treatment {got['treatment']!r} (want not_posted)"]
    if want["score_coding"] != "yes":
        return []
    return [f"{field} {got[field]!r} (want {want[field]!r})" for field in CODING_FIELDS if got[field] != want[field]]


def score(entries: dict[str, dict], key: dict[str, dict]) -> dict:
    missing = sorted(set(key) - set(entries))
    extra = sorted(set(entries) - set(key))
    common = [i for i in key if i in entries]

    scored = [i for i in common if key[i]["score_coding"] == "yes" or key[i]["treatment"] == "not_posted"]
    wrong = {i: errs for i in scored if (errs := coding_errors(entries[i], key[i]))}

    required = [(i, code) for i in common for code in key[i]["required_flags"].split()]
    missed_flags = [(i, code) for i, code in required if code not in entries[i]["flags"].split()]

    must_review = [i for i in common if key[i]["must_review"] == "yes"]
    missed_review = [i for i in must_review if entries[i]["needs_review"] != "yes"]
    unflagged = [i for i in common if entries[i]["needs_review"] == "no"]
    unflagged_wrong = [i for i in unflagged if key[i]["must_review"] == "yes" or i in wrong]
    false_review = [i for i in common if key[i]["must_review"] == "no" and entries[i]["needs_review"] == "yes"]

    def pct(part: int, whole: int) -> str:
        return f"{100 * part / whole:.1f}%" if whole else "n/a"

    return {
        "items_in_key": len(key),
        "items_found": len(common),
        "missing_items": missing,
        "extra_items": extra,
        "coding_accuracy": pct(len(scored) - len(wrong), len(scored)),
        "coding_errors": wrong,
        "required_flags_found": pct(len(required) - len(missed_flags), len(required)),
        "missed_flags": [f"{i}: {code}" for i, code in missed_flags],
        "review_recall": pct(len(must_review) - len(missed_review), len(must_review)),
        "missed_reviews": missed_review,
        "unflagged_items": len(unflagged),
        "unflagged_precision": pct(len(unflagged) - len(unflagged_wrong), len(unflagged)),
        "unflagged_but_wrong": unflagged_wrong,
        "sent_to_review_unnecessarily": false_review,
    }


def stability(runs: list[dict[str, dict]]) -> list[str]:
    """Items whose coding or review decision changed between runs."""
    changed = []
    for item_id in sorted(set.intersection(*(set(r) for r in runs))):
        versions = {tuple(r[item_id][f] for f in ("treatment", "account", "tax_code", "needs_review")) for r in runs}
        if len(versions) > 1:
            changed.append(f"{item_id}: " + " vs ".join("/".join(v) for v in sorted(versions)))
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-eval", description="Score agent output against the answer key.")
    parser.add_argument("entries", type=Path, nargs="+", help="entries.csv from one or more runs")
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY, help=f"answer key (default: {DEFAULT_KEY})")
    args = parser.parse_args(argv)

    key = read(args.key)
    runs = [read(p) for p in args.entries]
    results = []
    for path, entries in zip(args.entries, runs):
        result = score(entries, key)
        report = path.with_name("run_report.json")
        if report.exists():
            data = json.loads(report.read_text())
            result["cost_usd"] = data.get("cost_usd")
            result["cost_per_coded_item_usd"] = data.get("cost_per_coded_item_usd")
            result["seconds_per_item_avg"] = data.get("seconds_per_item_avg")
        results.append(result)
        print(f"== {path}")
        for name, value in result.items():
            if value not in ([], {}):
                print(f"  {name}: {json.dumps(value, indent=None) if isinstance(value, (list, dict)) else value}")
    if len(runs) > 1:
        changed = stability(runs)
        print(f"== Repeatability across {len(runs)} runs: {len(changed)} item(s) changed")
        for line in changed:
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
