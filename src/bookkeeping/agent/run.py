from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

import os

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

from pydantic_ai import UsageLimits  # noqa: E402
from pydantic_ai.models import Model

from ..ocr import OcrUnavailableError
from .coding_agent import MODEL_NAME, PROMPT_VERSION, PROVIDER, Deps, build_agent, item_prompt, openrouter_model
from .load import (
    find_client_files, load_chart, load_cheques, load_duplicates, load_receipts, load_statements, load_vendors,
    run_capture,
)
from .match import build_items, split_by_holder
from .models import Entry, Item
from .rules import make_entry

ENTRY_COLUMNS = [
    "item_id", "sources", "date", "description", "treatment", "account", "account_name", "tax_code",
    "amount", "hst", "net", "bank_account", "confidence", "needs_review", "flags", "explanation",
]
PER_ITEM_LIMITS = UsageLimits(request_limit=6, total_tokens_limit=60_000)


async def code_items(
    items: list[Item], agent, deps: Deps, model: Model, settings: dict, concurrency: int, max_cost: Decimal,
) -> tuple[list[Entry], list[dict], dict]:
    semaphore = asyncio.Semaphore(concurrency)
    spent = Decimal(0)
    stats = Counter()
    traces: list[dict] = []

    async def one(item: Item) -> Entry:
        nonlocal spent
        if item.not_posted:
            return make_entry(item, None, deps.chart)
        async with semaphore:
            if spent >= max_cost:
                item.flag("NOT_CODED", f"Skipped: the run's cost cap (${max_cost}) was reached.")
                return make_entry(item, None, deps.chart)
            started = time.monotonic()
            try:
                result = await agent.run(
                    item_prompt(item), deps=deps, model=model, model_settings=settings, usage_limits=PER_ITEM_LIMITS,
                )
            except Exception as exc:
                item.flag("AGENT_ERROR", f"The agent failed on this item ({type(exc).__name__}: {exc}).")
                stats["errors"] += 1
                return make_entry(item, None, deps.chart, seconds=time.monotonic() - started)
            seconds = time.monotonic() - started
            usage = result.usage
            cost = Decimal(str(usage.cost or 0))
            spent += cost
            stats["requests"] += usage.requests
            stats["tool_calls"] += usage.tool_calls
            stats["input_tokens"] += usage.input_tokens
            stats["output_tokens"] += usage.output_tokens
            traces.append({
                "item_id": item.item_id, "seconds": round(seconds, 2), "cost_usd": str(cost),
                "messages": json.loads(result.all_messages_json()),
            })
            return make_entry(item, result.output, deps.chart, cost=cost, seconds=seconds)

    entries = await asyncio.gather(*(one(item) for item in items))
    return list(entries), traces, dict(stats)


def write_outputs(out: Path, entries: list[Entry], traces: list[dict], report: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)

    def row(e: Entry) -> list[str]:
        return [
            e.item_id, e.sources, e.date, e.description, e.treatment, e.account, e.account_name, e.tax_code,
            e.amount, e.hst, e.net, e.bank_account, e.confidence, "yes" if e.needs_review else "no",
            " ".join(f.code for f in e.flags), e.explanation,
        ]

    with (out / "entries.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(ENTRY_COLUMNS)
        writer.writerows(row(e) for e in entries)

    flagged = [e for e in entries if e.needs_review or any(f.severity == "documents" for f in e.flags)]
    flagged.sort(key=lambda e: (not e.needs_review, e.item_id))
    with (out / "review.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["item_id", "description", "amount", "suggested", "needs", "reasons"])
        for e in flagged:
            suggested = f"{e.treatment} {e.account} {e.account_name} ({e.tax_code})".strip() if e.account else e.treatment
            needs = "review" if e.needs_review else "receipt from client"
            writer.writerow([e.item_id, e.description, e.amount, suggested, needs, " | ".join(f.reason for f in e.flags)])

    (out / "run_report.json").write_text(json.dumps(report, indent=1, default=str))
    with (out / "traces.jsonl").open("w", encoding="utf-8") as f:
        for trace in sorted(traces, key=lambda t: t["item_id"]):
            f.write(json.dumps(trace) + "\n")


def gather_inputs(args) -> tuple[list[Path], Path | None, Path | None, Path | None, Path | None]:
    pdfs: list[Path] = []
    for path in args.statements or []:
        pdfs.extend(sorted(path.glob("*.pdf")) if path.is_dir() else [path])

    def part_one(kind: str, path: Path | None) -> tuple[Path | None, Path | None]:
        if path is None:
            return None, None
        if path.is_dir():
            folder = run_capture(kind, path, args.output / "part1")
            return folder / f"{kind}s.csv", folder / f"{kind}_duplicates.csv"
        return path, path.with_name(f"{kind}_duplicates.csv")

    receipts_csv, receipt_dups = part_one("receipt", args.receipts)
    cheques_csv, cheque_dups = part_one("cheque", args.cheques)
    return pdfs, receipts_csv, receipt_dups, cheques_csv, cheque_dups


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent",
        description="Suggest the account and HST treatment for every item, match receipts to statement "
        "lines, and flag anything uncertain for review.",
    )
    parser.add_argument("--client", type=Path, required=True, help="folder with the chart of accounts and vendor history CSVs")
    parser.add_argument("--statements", type=Path, nargs="*", help="statement PDFs, or folders of them")
    parser.add_argument("--receipts", type=Path, help="folder of receipts/bills, or a receipts.csv from capture.py")
    parser.add_argument("--cheques", type=Path, help="folder of cheques, or a cheques.csv from capture.py")
    parser.add_argument("-o", "--output", type=Path, default=Path("output/part2"), help="output folder (default: output/part2)")
    parser.add_argument("--reasoning", default="low", choices=["none", "minimal", "low", "medium", "high"],
                        help="the model's reasoning effort (default: low)")
    parser.add_argument("--include-other-businesses", action="store_true",
                        help="code statements issued to another business anyway, flagging every line (default: skip them)")
    parser.add_argument("--concurrency", type=int, default=5, help="items coded at once (default: 5)")
    parser.add_argument("--max-cost", type=Decimal, default=Decimal("0.50"), help="stop coding new items past this many USD (default: 0.50)")
    args = parser.parse_args(argv)

    try:
        chart_path, vendors_path, client = find_client_files(args.client)
        chart, vendors = load_chart(chart_path), load_vendors(vendors_path)
        pdfs, receipts_csv, receipt_dups, cheques_csv, cheque_dups = gather_inputs(args)
        statements = load_statements(pdfs, chart)
        receipts = load_receipts(receipts_csv) if receipts_csv else []
        cheques = load_cheques(cheques_csv) if cheques_csv else []
        model, settings = openrouter_model(args.reasoning)
    except (FileNotFoundError, RuntimeError, OcrUnavailableError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    statements, skipped = split_by_holder(statements, client)
    if args.include_other_businesses:
        statements += skipped
    else:
        for s in skipped:
            print(f"Warning: skipped {Path(s.path).name}: it is issued to {s.holder}, not {client}. "
                  f"Use --include-other-businesses to code it anyway.", file=sys.stderr)
    for s in statements:
        if s.reconciles is False:
            print(f"Warning: {Path(s.path).name} does not reconcile; its lines may be wrong.", file=sys.stderr)

    items = build_items(
        statements, receipts, load_duplicates(receipt_dups) if receipt_dups else {},
        cheques, load_duplicates(cheque_dups) if cheque_dups else {}, vendors, client,
        other_statements=[] if args.include_other_businesses else skipped,
    )
    agent = build_agent(client, chart, vendors)
    deps = Deps(chart=chart, vendors=vendors, lines=[line for s in statements for line in s.lines])

    print(f"Coding {len(items)} items for {client} with {MODEL_NAME} ({PROVIDER}) ...", flush=True)
    started = time.monotonic()
    entries, traces, stats = asyncio.run(
        code_items(items, agent, deps, model, settings, args.concurrency, args.max_cost)
    )
    elapsed = time.monotonic() - started

    coded = [e for e in entries if e.cost_usd > 0]
    total_cost = sum((e.cost_usd for e in entries), Decimal(0))
    report = {
        "client": client,
        "model": MODEL_NAME, "provider": PROVIDER, "prompt_version": PROMPT_VERSION, "reasoning": args.reasoning,
        "items": len(entries),
        "coded_by_agent": len(coded),
        "needs_review": sum(e.needs_review for e in entries),
        "ready_to_post": sum(not e.needs_review for e in entries),
        "flags": dict(Counter(f.code for e in entries for f in e.flags)),
        "cost_usd": f"{total_cost:.5f}",
        "cost_per_coded_item_usd": f"{total_cost / len(coded):.5f}" if coded else "0",
        "seconds_total": round(elapsed, 1),
        "seconds_per_item_avg": round(sum(e.seconds for e in coded) / len(coded), 2) if coded else 0,
        "seconds_per_item_max": round(max((e.seconds for e in coded), default=0), 2),
        **stats,
        "statements_skipped": [] if args.include_other_businesses else [
            {"file": Path(s.path).name, "holder": s.holder} for s in skipped],
        "statements": [{"file": Path(s.path).name, "holder": s.holder, "account": s.account, "lines": len(s.lines),
                        "reconciles": s.reconciles} for s in statements],
    }
    write_outputs(args.output, entries, traces, report)

    print(f"Coded {len(entries)} items in {elapsed:.0f}s for ${total_cost:.4f} "
          f"({report['ready_to_post']} ready to post, {report['needs_review']} need review).")
    print(f"Wrote {args.output / 'entries.csv'}, review.csv, run_report.json and traces.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
