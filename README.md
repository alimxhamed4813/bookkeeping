# riipen-bookkeeping

Turns bookkeeping documents into clean CSV rows, the way tools like Hubdoc and Dext do, then
suggests how to record each item in the books.

| Part | What it covers | Command |
|---|---|---|
| [Starter task](#starter-task-bank-and-credit-card-statements) | Bank and credit card statement PDFs, including scans | `uv run bookkeeping statement.pdf` |
| [Part 1](#part-1-cheques-and-receipts) | Handwritten cheques and printed receipts, with duplicate detection | `uv run capture.py cheque FOLDER` |
| [Part 2](#part-2-the-coding-agent) | An agent that suggests the account and HST treatment for every item, matches receipts to statement lines, and flags what needs review | `uv run agent --client part_two_materials ...` |

## Setup

1. Install [uv](https://docs.astral.sh/uv/). It installs the Python packages on the first run.
2. Put an [OpenRouter](https://openrouter.ai) API key in a file called `.env` in the project folder:

   ```
   OPENROUTER_API_KEY=sk-or-...
   ```

   `.env` is in `.gitignore`, so the key is never committed. Two things use it:
   - **OCR** of scanned statements, receipts and cheques: Mistral OCR reads the page, and
     DeepSeek V4.1 Flash turns the text into fields. About $0.002 per page.
   - **The Part 2 agent**: DeepSeek V4.1 Flash, with the provider pinned to CoreWeave at
     $0.13 / $0.59 per million input / output tokens.

   Text-based statement PDFs don't need the key.

OCR results are cached in `.cache/ocr/`, keyed by each file's contents and the exact request.
Re-running on the same documents is free and gives the same answer. To force fresh OCR, delete
the folder or set `BOOKKEEPING_OCR_CACHE=0`.

To run the tests (no network or cost, except OCR of samples that aren't cached yet):

```bash
uv run pytest
```

The live agent test calls the model and costs about $0.03:

```bash
uv run pytest -m live
```

## Starter task: bank and credit card statements

Converts the transaction table in a bank or credit card statement PDF into a CSV. Scanned
statements are read with OCR. Before the file is written, the tool checks that the rows add up to
the statement's balances. The sample statements are in [`examples/`](examples/).

### Usage

```bash
uv run bookkeeping path/to/statement.pdf
```

This writes `path/to/statement.csv`, next to the PDF. Use `-o` to choose another location:

```bash
uv run bookkeeping path/to/statement.pdf -o output/statement.csv
```

For example:

```bash
uv run bookkeeping "examples/Sample Statement 2 - Lakeshore Trust business credit card.pdf"
```

```
Wrote 18 rows to examples/Sample Statement 2 - Lakeshore Trust business credit card.csv
Totals check out: every balance on the statement matches the rows.
```

| Exit code | Meaning |
|---|---|
| `0` | The CSV was written and the totals check out (or the statement has no balances to check). |
| `1` | No CSV was written: the file is missing or isn't a readable PDF, no table was found, or OCR is needed but `OPENROUTER_API_KEY` isn't set. |
| `2` | The CSV was written, but the rows don't add up to the statement's balances. The warnings say which rows. |

### Output formats

**The default is the Week 1 brief's format:**

```csv
Date,Description,Amount
06/09/2026,FLOURWORKS SUPPLY CO,-842.60
09/09/2026,PAYMENT - THANK YOU,1500.00
15/09/2026,RETURN - PACKAGING PLUS INC,32.50
```

- **Dates** are `DD/MM/YYYY`. A date printed without a year takes its year from the statement
  period, so on a Dec 2025–Jan 2026 statement `Dec 16` becomes `16/12/2025` and `Jan 02` becomes
  `02/01/2026`.
- **Amounts:** money in is positive, money out is negative. On credit cards, purchases and fees
  are negative, and payments and returns (`CR`) are positive. The transaction date is used, not the
  posted date.
- **Transactions only:** opening, closing and balance-forward rows are left out.
- **Description:** the transaction's main line only. A wrapped second line, such as a city or
  `USD 49.99 @ 1.371874`, is left out.

The expected files for the three samples are in [`tests/expected_brief/`](tests/expected_brief/).

**`--format table`** writes a faithful copy of the statement's table instead. This was the default
for the Week 1 hand-in, and differs from the brief as follows:

| Week 1 brief (now the default) | `--format table` |
|---|---|
| Three columns: `Date, Description, Amount` | The statement's own columns, e.g. `Date, Description, Withdrawals ($), Deposits ($), Balance ($)` |
| Date as `DD/MM/YYYY` on every row | Dates as the bank prints them (`Dec 16`, `SEP 06`, `2026-08-04`), some without a year |
| One amount: money in positive, money out negative | Separate withdrawal and deposit (debit and credit) columns, unsigned; card credits marked `CR` |
| Credit card: use the transaction date | Both the transaction and posted dates |
| Transactions only | Opening, closing and balance-forward rows included, and wrapped lines joined to the description |

The expected table-format files are in [`tests/expected/`](tests/expected/).

### How it works

1. **Read the page.**
   - PDFs with a text layer are read directly with `pdfplumber`
     ([`pdf_lines.py`](src/bookkeeping/pdf_lines.py)), as lines of words, each with its position.
   - Scans have no text layer, so they go to Mistral OCR through OpenRouter
     ([`ocr.py`](src/bookkeeping/ocr.py)), which returns the table as markdown.
2. **Rebuild the table** ([`table.py`](src/bookkeeping/table.py)). The header row is the first
   line that names at least three known columns (Date, Description, Withdrawals, Debit, Credit,
   Balance, Amount, and so on).
   - **Text layer:** words below the header are placed into columns by position. Amounts are
     right-aligned under their header; text starts under its column.
   - **OCR:** the markdown table's cells are used directly.

   Either way, no bank-specific templates are needed: all three samples use the same code.
3. **Check the totals** ([`validate.py`](src/bookkeeping/validate.py)).
   - On running-balance statements, every row must satisfy: previous balance − money out + money in = printed balance.
   - On credit cards: previous balance + charges − credits = new balance.
   - If a row's amount disagrees with its balance, but the balances on both sides of it agree with
     each other, the amount was misread. The tool corrects the cell and prints a warning.
     Anything that can't be explained is reported, and the exit code is 2.
4. **Convert and write** ([`normalize.py`](src/bookkeeping/normalize.py),
   [`pipeline.py`](src/bookkeeping/pipeline.py)), and print a summary ([`cli.py`](src/bookkeeping/cli.py)).

### Tests

The starter task has 103 tests:

- **Expected output** ([`tests/test_brief_format.py`](tests/test_brief_format.py),
  [`tests/test_sample_statements.py`](tests/test_sample_statements.py)). Each sample PDF is run
  through the CLI, the same way a user would run it, in both formats. The output must match the
  hand-written CSVs exactly.
- **Integrity** ([`tests/integrity.py`](tests/integrity.py)). An independent arithmetic and
  structure checker. It runs on the real output and on the expected CSVs too, to catch typos in
  the expected files. Each expected brief file must also tie to its statement's balances.
- **Table rebuilding** ([`tests/test_table.py`](tests/test_table.py)). Synthetic pages and synthetic
  OCR markdown cover header grouping, column placement, wrapped descriptions, `CR` markers,
  multi-page tables, and skipping page furniture.
- **Validation** ([`tests/test_validate.py`](tests/test_validate.py)). Covers misread correction,
  an amount in the wrong column, unexplainable mismatches and card totals.
- **CLI and parsing** ([`tests/test_cli.py`](tests/test_cli.py),
  [`tests/test_parsing.py`](tests/test_parsing.py)). Covers output locations, error cases, exit
  codes, and amount and date recognition.

## Part 1: cheques and receipts

[`capture.py`](capture.py) reads a folder of cheques or receipts, writes one clean row per
document to a CSV, and lists any duplicates in a second CSV. It needs the `OPENROUTER_API_KEY`
from [Setup](#setup).

### How to run

```bash
uv run capture.py cheque part_one_examples/part_one_cheques -o output
```

```bash
uv run capture.py receipt part_one_examples/part_one_reciepts -o output
```

The arguments are:

1. **File type**: `cheque` or `receipt`.
2. **Location**: one file, or a folder of files (PDF, PNG or JPG).
3. **`-o` / `--output-dir`** (optional): the folder for the CSVs. The default is `output/`.

On the samples, uncached:

| Documents | Time | Cost |
|---|---|---|
| 16 receipts | about 11 seconds | $0.036 |
| 10 cheques | about 20 seconds | $0.038 |

The script prints its OCR cost at the end.

### How documents are read

Each document goes to OpenRouter. Mistral OCR reads the page, and DeepSeek V4.1 Flash fills in the
fields as JSON.

- **Receipts:** a PNG is converted to a one-page PDF first, because Mistral OCR runs on PDFs.
- **Cheques:** Mistral OCR reads the printed text and most of the handwriting, but it skips the
  handwritten cheque number. A second, image-only request reads that number.
- **Neutral filename:** each document is sent as `document.pdf`. With the real filename
  (`Cheque_1002.pdf`), the model read the cheque number from the name instead of the page.

### What it writes

| File type | Rows | Duplicates |
|---|---|---|
| `cheque` | `cheques.csv` | `cheque_duplicates.csv` |
| `receipt` | `receipts.csv` | `receipt_duplicates.csv` |

**`cheques.csv`** has one row per cheque:

```csv
cheque_number,date,payee,amount,amount_in_words,memo,bank,bank_address
1001,04/08/2026,Northside Aggregates Inc,1250.00,One thousand two hundred fifty and 00/100,Gravel delivery Jul 28,Maple Northern Bank,"100 Maple Avenue, Anytown, ON L0L 0L1"
```

**`receipts.csv`** has one row per receipt. Each line item gets a pair of columns:

```csv
receipt_number,vendor,location,date,item_1,item_1_amount,item_2,item_2_amount,subtotal,tax,tax_amount,total,paid_by,note
R01,FLOURWORKS SUPPLY CO,"Mississauga, ON",06/09/2026,Bread flour 25kg,447.40,Yeast and bakery sundries,298.26,745.66,HST 13%,96.94,842.60,Visa ending 0000 (approved),
```

Values are cleaned up:
- Dates are written as `DD/MM/YYYY`, Go Fig's style from the Week 1 brief, and amounts as plain numbers such as `1250.00`.
- Names and memos are kept as written, without trailing punctuation.
- An unpaid invoice has an empty `paid_by` and its wording in `note` (e.g. `INVOICE - amount due in 30 days`).

**The duplicates files** have one row per duplicate, naming the earlier document it repeats:

```csv
receipt_number,duplicate_of,reason
R02,R01,"Same vendor, date, items and total"
R15,R06,"Same vendor, date, items and total"
```

- A receipt is a duplicate when its vendor, date, line items and total all match an earlier receipt.
- A cheque is a duplicate when its cheque number, or its payee, date and amount, match an earlier cheque.
- The sample cheques contain no duplicates, so `cheque_duplicates.csv` has only its header row.

### Checks the script makes

The script prints a warning whenever one of these checks fails or changes a value:

- **Receipts**: the line items must add up to the subtotal, and subtotal + tax must equal the total.
- **Cheque amounts**: the amount is read twice, from the figures box and from the amount in words.
  If the two disagree, the script says so. When only the cents differ, it keeps the figures.
- **Cheque years**: OCR sometimes misreads a handwritten year (`26` as `2008` or `76`). A date more
  than a year away from the rest of the batch is given the nearest plausible year. On the
  samples, this corrects cheques 1008 and 1010.

### Tests

```bash
uv run pytest tests/test_part_one.py
```

The tests run `capture.py` on the sample folders and compare its CSVs with the hand-written ones in
[`tests/expected_outputs/`](tests/expected_outputs/).

- **Receipts**: all 16 rows and both duplicate pairs match.
- **Cheques**: 7 of the 10 rows match exactly. Dates, amounts, cheque numbers and bank details are
  correct on all 10. The other 3 each have one handwritten field that is misread, and are marked
  as known failures:

| Cheque | Field | Written | Read as |
|---|---|---|---|
| 1002 | payee | Bayview Equipment Rental Ltd | Bay View Equipment Rental Ltd |
| 1007 | payee | Ridgeway Printing Inc | Ridgeway Printing Co (on some runs) |
| 1008 | memo | PPE Stock | PDE Stack |

Mistral OCR itself isn't fully repeatable: two reads of the same cheque 1007 gave "Inc" and
"Co". The cache pins the first reading, so the tests are repeatable.

## Part 2: the coding agent

For every item, the agent:
- suggests the account and HST treatment;
- records paid items as expenses and unpaid items as bills;
- matches receipts to bank and card lines;
- explains each suggestion;
- flags anything it is unsure about for review.

### Architecture

```
statement PDFs ─────► starter-task reader ─► brief lines ──┐
receipts, cheques ──► Part 1 capture.py ───► CSVs ─────────┼─► match ─► agent (one call per item) ─► rules ─► entries.csv
chart of accounts + vendor history ────────────────────────┘                                                review.csv
```

| Step | Code | What it does |
|---|---|---|
| Load | [`load.py`](src/bookkeeping/agent/load.py) | Reads the chart of accounts, vendor history, statements and Part 1 CSVs |
| Match | [`match.py`](src/bookkeeping/agent/match.py) | Skips statements issued to another business. Sets duplicates aside. Matches each receipt to its statement line: same amount, close date, similar vendor name, and card or bank as the receipt says. Holds out a paid receipt dated outside every one of the client's statement periods. |
| Agent | [`coding_agent.py`](src/bookkeeping/agent/coding_agent.py), prompt in [`coding_v2.md`](src/bookkeeping/agent/prompts/coding_v2.md) | One model call per item. It chooses the treatment, account and tax code, and explains why. A validator sends back answers that break the chart's rules. |
| Rules | [`rules.py`](src/bookkeeping/agent/rules.py) | Computes the HST amounts and raises the remaining flags. Any review flag, or an agent that isn't highly confident, holds the item for review. |
| Commands | [`run.py`](src/bookkeeping/agent/run.py), [`evaluate.py`](src/bookkeeping/agent/evaluate.py) | `agent` codes the items; `agent-eval` scores them against an answer key |

**What "flagged" means:** a flag is a reason, attached to an item, that a person should look at
it. Each flag has a code (in the `flags` column of `entries.csv`) and a plain-English reason (in
`review.csv`). There are three kinds:

| Kind | Effect | Codes |
|---|---|---|
| Review | Holds the item: it is **sent to review** instead of being ready to post | `DUPLICATE`, `OUT_OF_PERIOD` (a paid receipt dated outside the client's statement period; not posted), `SIGN_MISMATCH` (receipt says purchase, card line says return), `NEW_VENDOR`, `MISC_ACCOUNT` (coded to 7200), `AGENT_CONCERN` (the agent raised a concern and isn't highly confident), `ENTITY_MISMATCH` (only with `--include-other-businesses`), plus `AMBIGUOUS_MATCH`, `PAYMENT_NOT_FOUND`, `HISTORY_CONFLICT` and `ARITHMETIC`, which never came up on the samples |
| Documents | The item can still post; ask the client for the receipt | `RECEIPT_MISSING` (HST claimed with no receipt) |
| Note | Shown, but changes nothing | `PAYMENT_UNCONFIRMED` (receipt says it was paid, but no statement with a period was provided at all), `AGENT_NOTE` (a concern from a highly confident agent) |

An item is sent to review (`needs_review` = yes) if it has any review flag, or if the agent isn't
highly confident. Everything else is ready to post.

**Dependencies:**
- `OPENROUTER_API_KEY` in `.env` (see [Setup](#setup)).
- The model is DeepSeek V4.1 Flash through OpenRouter, pinned to the CoreWeave provider.
- Python packages: `pydantic-ai-slim`, `rapidfuzz` and `python-dotenv`, installed by uv.
- Folders of receipts or cheques are first read with Part 1's OCR.

### Running

```bash
uv run agent --client part_two_materials \
  --statements "examples/Sample Statement 1 - Maple Northern Bank chequing.pdf" \
               "examples/Sample Statement 2 - Lakeshore Trust business credit card.pdf" \
  --receipts part_one_examples/part_one_reciepts
```

Statement 1 is Harbourview's, so it is skipped. It is passed only as evidence: when a held-out
receipt matches one of its lines, the review reason says so.

- `--client`: the folder holding the chart of accounts and vendor history CSVs.
- `--receipts`, `--cheques`: a folder of documents, or a CSV from `capture.py`.
- `--include-other-businesses`: code statements issued to another business anyway, with every line flagged.
- `-o`: the output folder. Default: `output/part2`.
- `--reasoning`: `none`, `low` (default) or `medium`.

The output folder gets four files:
- `entries.csv`: every item with its coding, amounts, flags and explanation.
- `review.csv`: only the items a person must check, with the reasons.
- `run_report.json`: cost, timing, and any statements skipped.
- `traces.jsonl`: everything the model saw and answered.

To score a run against the answer key:

```bash
uv run agent-eval output/part2/entries.csv
```

### Results on the Pinecrest Bakery materials

The client's chart of accounts (33 accounts) and vendor history (17 vendors) are in
[`part_two_materials/`](part_two_materials/).

Each sample set was given for its own task, so a document only counts as Pinecrest's if something
on it ties it to Pinecrest:

| Document | Evidence | Used |
|---|---|---|
| Statement 2 (card) | Issued to **Pinecrest Bakery Inc.**, card ending 0000 | Yes |
| Receipts R01–R16 | "Visa ending 0000" matches the card; the vendor history describes them ("receipts show fuel and tax lines", "bill not paid yet") | Yes |
| Statement 1 (bank) | Issued to **Harbourview Landscaping Ltd** at Maple Northern Bank; Pinecrest's chart says its bank is TD | No |
| Statement 3 (bank) | Issued to Northgate Auto Repair | No |
| Cheques 1001–1010 | Nothing names the business that wrote them; three banks, none TD; no payee in the vendor history | No |

The agent skips a statement issued to another business by itself, with a warning. A cheque doesn't
show who wrote it, so the agent can't check that: leave cheques out unless they're the client's.

So the chart and history were applied to Pinecrest's card statement and the 16 receipts, which
makes **25 items**:
- **18 ready to post:**
  - 8 receipts matched to their card lines;
  - 9 card lines with no receipt;
  - 1 unpaid bill.
- **7 sent to review:**
  - the 2 duplicate receipts;
  - the receipt whose card line is a return;
  - the 4 debit receipts dated outside Pinecrest's statement period, held out of the entries.

To see the items, open the saved copy of one run in [`results/part2/`](results/part2/):
- [`entries.csv`](results/part2/entries.csv): all 25 items. The `needs_review` column is `no` for
  the 18 ready to post and `yes` for the 7 sent to review. Each row also has the agent's coding,
  its flags and its explanation.
- [`review.csv`](results/part2/review.csv): the items a person must act on, each with its reasons.
  It has 11 rows: the 7 sent to review, then 4 ready-to-post card lines (Coffee Roasters, Cloud
  Bakery POS, City Gas & Electric, Telecom) that only need a receipt from the client.
- [`run_report.json`](results/part2/run_report.json): the cost, timing and flag counts for that run.

Runs of your own go to `output/part2/`, which isn't committed.

Scored against my answer key, [`tests/expected_part2/entries.csv`](tests/expected_part2/entries.csv),
over 3 runs:

| Measure | Result |
|---|---|
| Coding accuracy (all 25 items) | 100% in every run |
| Required flags found | 100% in every run |
| Ready-to-post items that were right | 18 of 18 in every run |
| Sent to review unnecessarily | 0 |
| Items whose coding changed between runs | 0 |
| Cost per run (19 items sent to the model) | $0.003–0.006, about $0.0002 per item |
| Time per run | 5 seconds |

### Choices that aren't obvious

Go Fig asked me to keep my own answer key and explain the choices behind it. Each row's
`rationale` column in the key gives the reason for that item; the ones that need explaining are:

| Item | Choice | Why |
|---|---|---|
| R05, R06, R12, R13 (paid by debit) | **Not posted**; sent to review (`OUT_OF_PERIOD`) | They are dated 16/12/2025 to 12/01/2026, outside Pinecrest's statement period (06/09/2026 to 05/10/2026), and each amount matches a line on Harbourview Landscaping's chequing statement. Go Fig chose to hold them out rather than post them as paid from chequing. |
| R02, R15 | Not posted (`DUPLICATE`) | Same vendor, date, items and total as R01 and R06. The first copy posts; the repeat is held so it isn't counted twice. |
| R08 | **Refund** to 5100, HST 3.74 reversed, sent to review | The receipt reads like a sale, but its card line is `RETURN ... CR` (money in). The statement shows what actually happened, so it's coded as a refund, and the mismatch is flagged for a person to confirm. |
| R16 | **Bill** to Accounts Payable (2000), 6800, HST 65.00 | The invoice shows no payment (due in 30 days), so it's a bill, not an expense. The HST is on the invoice, so it's claimed now. |
| 9 card lines with no receipt | Posted; 4 flagged `RECEIPT_MISSING` | Recurring vendors in the history, so they're coded from the history and not held. Where HST is claimed without a receipt, it's estimated as 13/113 of the total and the client is asked for the receipt. |
| SearchCo ads (1010-10) | **Exempt** | The vendor history says Exempt, which overrides account 6000's HST 13% default. Where the history and the account default disagree, the history wins. |
| Foreign transaction fee, interest | Exempt, 6150 and 7000 | Card fees and interest, Exempt in both the chart and the history. |
| Card payments (1010-03, 1010-13) | **Transfer** from chequing (1000), Out of scope | Money moving between Pinecrest's own accounts: not income or an expense, and no HST. |

Tests: [`tests/test_agent.py`](tests/test_agent.py) has 21 offline tests that need no API key. To run
the real model (under a cent), use `uv run pytest -m live`.
