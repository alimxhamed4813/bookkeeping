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
1001,2026-08-04,Northside Aggregates Inc,1250.00,One thousand two hundred fifty and 00/100,Gravel delivery Jul 28,Maple Northern Bank,"100 Maple Avenue, Anytown, ON L0L 0L1"
```

**`receipts.csv`** has one row per receipt. Each line item gets a pair of columns:

```csv
receipt_number,vendor,location,date,item_1,item_1_amount,item_2,item_2_amount,subtotal,tax,tax_amount,total,paid_by,note
R01,FLOURWORKS SUPPLY CO,"Mississauga, ON",2026-09-06,Bread flour 25kg,447.40,Yeast and bakery sundries,298.26,745.66,HST 13%,96.94,842.60,Visa ending 0000 (approved),
```

Values are cleaned up:
- Dates are written as `YYYY-MM-DD` and amounts as plain numbers such as `1250.00`.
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

For every item, the agent suggests:
- the account and HST treatment;
- whether it's an expense (paid), a bill (unpaid), a refund, a transfer between the client's own
  accounts, and so on.

It also matches receipts to statement lines, sets duplicates aside, and explains each suggestion.
Anything it is unsure about is flagged for review. The client is Pinecrest Bakery Inc (invented),
whose chart of accounts and vendor history are in [`part_two_materials/`](part_two_materials/).

### How to run

```bash
uv run agent --client part_two_materials \
  --statements "examples/Sample Statement 1 - Maple Northern Bank chequing.pdf" \
               "examples/Sample Statement 2 - Lakeshore Trust business credit card.pdf" \
  --receipts part_one_examples/part_one_reciepts \
  --cheques part_one_examples/part_one_cheques
```

```
Coding 51 items for Pinecrest Bakery Inc with deepseek/deepseek-v4.1-flash (coreweave) ...
Coded 51 items in 44s for $0.0235 (18 ready to post, 33 need review).
```

| Option | Meaning |
|---|---|
| `--client` | Folder with the `... Chart of Accounts.csv` and `... Vendor History.csv` files. The client's name comes from the file names. |
| `--statements` | Statement PDFs, or folders of them. A card statement posts to the chart's Credit Card account, a bank statement to its Bank account. |
| `--receipts`, `--cheques` | A folder of documents (Part 1's `capture.py` runs on it first), or a `receipts.csv` / `cheques.csv` from an earlier capture. |
| `-o` | Output folder. Default: `output/part2`. |
| `--reasoning` | The model's reasoning effort: `none`, `minimal`, `low` (default), `medium`, `high`. |
| `--max-cost` | Stop coding new items once a run has spent this many USD. Default: 0.50. |

Statement 3 is left out of the example because it belongs to a different business and matches none of Pinecrest's documents.

### What it writes (in `output/part2/`)

- **`entries.csv`**: one row per item.
  - `sources`, e.g. `R01 + 1010-01`, a receipt matched to the first line of the card statement.
  - `treatment`, `account`, `tax_code`.
  - `amount`, `hst` (claimable) and `net`, signed: money out is negative.
  - `bank_account`: the account the money moved through. A bill uses 2000 Accounts Payable.
  - `confidence`, `needs_review`, `flags`, `explanation`.
- **`review.csv`**: the items a person must look at, each with its reasons. Items that only need
  a receipt from the client come last.
- **`run_report.json`**: model, provider, prompt version, flags by type, total cost and cost per
  item, time per item, and tokens.
- **`traces.jsonl`**: every message and tool call per item, for checking why the agent decided what it did.

### How it works

Code does everything that has one right answer. The model only makes the judgment calls.

1. **Build items** ([`match.py`](src/bookkeeping/agent/match.py)). Statements are read in the
   brief format; receipts and cheques come from Part 1.
   - Duplicates are set aside, so they can't use up a statement line.
   - A receipt is matched to a statement line when all of these hold:
     - the amounts are exactly equal;
     - the line is dated within 3 days before to 7 days after the receipt;
     - the vendor names are similar (fuzzy, so `PARKING - GREEN P #4421` matches `GREEN P`);
     - the payment method agrees: "Visa" looks on the card statement, "Debit" on the bank statement.
   - A matched pair becomes one item. Each leftover statement line is an item of its own.
2. **The agent** ([`coding_agent.py`](src/bookkeeping/agent/coding_agent.py), prompt in
   [`prompts/coding_v1.md`](src/bookkeeping/agent/prompts/coding_v1.md)) is one PydanticAI run
   per item.
   - It sees the item's documents, how it was paid, and the closest vendors from the history.
   - It has two lookup tools: `find_vendor` and `search_payments`.
   - It answers with a treatment, account, tax code, confidence, concerns and an explanation.
   - A validator sends back answers that break the rules, with the reason: an account not in
     the chart, an expense posted to a bank account, a transfer charged HST, or 7200
     Miscellaneous with no reason given.
3. **Amounts, flags and the confidence gate** ([`rules.py`](src/bookkeeping/agent/rules.py)).
   - HST comes from the receipt's tax line when there is one, and is otherwise estimated as 13/113
     of the total. For meals, half of the HST is claimable.
   - The flags are below. Any `review` flag caps the confidence at low.
   - The agent can lower confidence but never raise it.
   - An item is ready to post only if it has no `review` flag and the agent is highly confident.

| Flag | Severity | When |
|---|---|---|
| `DUPLICATE` | review | Same document as an earlier one; not posted |
| `SIGN_MISMATCH` | review | The receipt reads like a purchase, but its statement line is money returned |
| `AMBIGUOUS_MATCH`, `PAYMENT_NOT_FOUND` | review | Several lines fit a receipt, or a paid receipt has no line on a statement that covers its date |
| `ENTITY_MISMATCH` | review | The statement is in another business's name |
| `NEW_VENDOR`, `HISTORY_CONFLICT`, `MISC_ACCOUNT` | review | Vendor not in the history; agent disagrees with the history; coded to 7200 |
| `ARITHMETIC` | review | The receipt's lines don't add up |
| `AGENT_CONCERN` | review | The agent raised a concern and is not highly confident |
| `RECEIPT_MISSING` | documents | HST is claimed with no receipt or bill: ask the client for it |
| `AGENT_NOTE` | note | A concern from a highly confident agent; shown, but doesn't hold the item back |

### Results on the samples

The answer key, [`tests/expected_part2/entries.csv`](tests/expected_part2/entries.csv), has 51
items, each with a rationale. It is graded with:

```bash
uv run agent-eval output/part2/entries.csv
```

What is graded:
- the coding of every item whose right answer is clear;
- the flags each item must carry;
- whether each item that must be reviewed was sent to review.

Items with no clear answer (unknown cheques, deposits) are only graded on being flagged. Passing
several `entries.csv` files also reports which items changed between runs.

| Run (reasoning) | Coding accuracy | Required flags | Must-review items sent to review | Ready to post, and right | Cost per item | Time per item |
|---|---|---|---|---|---|---|
| low, run 1 | 100% | 100% | 100% | 18 of 18 | $0.00054 | 4.2 s |
| low, run 2 | 100% | 100% | 100% | 18 of 18 | $0.00048 | 3.9 s |
| low, run 3 | 100% | 100% | 100% | 18 of 18 | $0.00048 | 3.7 s |
| none | 100% | 100% | 100% | 18 of 18 | $0.00029 | 2.0 s |
| medium | 100% | 100% | 100% | 18 of 18 | $0.00045 | 3.3 s |

- **Cost:** a full run of 51 items costs $0.014–0.026.
- **Repeatability:** across the three low-effort runs, 7 items changed their suggested account or
  tax code. All 7 are unclear items (unknown cheques, deposits, the NSF reversal) that every run
  sent to review. No ready-to-post item changed.
- **Caveat:** the sample set is small, so these numbers say the design works, not that the model
  is right 100% of the time.

### Tests

[`tests/test_agent.py`](tests/test_agent.py) has 17 offline tests. The model is replaced by
PydanticAI's `FunctionModel`, so they need no network and cost nothing. They cover:
- loading, vendor matching, building items and matching receipts;
- duplicates, the sign mismatch and the entity mismatch;
- HST math, the output validator, the confidence gate and the scorer.

The main test replays the answer key through the whole pipeline, with a stand-in model that
answers exactly as the key does. The resulting `entries.csv` must score 100%, so everything around
the model is verified.

[`tests/test_agent_live.py`](tests/test_agent_live.py) runs the real model. It is skipped by
default; run it with `uv run pytest -m live`.
