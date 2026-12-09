# taxi-revenue-agents

Two agents compute **revenue by payment type and day** from one NYC TLC trip-record parquet file.
A **builder** produces the table; an independent **checker** verifies it. The run ends in
`ACCEPT`, `ACCEPT_WITH_FLAGS` or `REFUSE`. When the file doesn't look like what this was built
against, it refuses with a reason code instead of guessing.

## Run it (≈ 5 minutes)

Requires Python 3.11+ (built and tested on 3.12) and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env              # add ANTHROPIC_API_KEY (one key runs both agents)
uv sync                           # or: pip install -r requirements.txt
./scripts/download_data.sh        # ~127 MB: yellow + green 2024-01 / 2025-01, fhv 2024-01

uv run python -m taxi_agents run --file data/yellow_tripdata_2024-01.parquet
```

Any file path works; the month is read from the file name (`YYYY-MM`) or, if absent, inferred
from the data and recorded as an assumption.

Exit code: `0` = answer produced, `2` = refused. Each run writes `runs/<file>_<timestamp>/`:

| File | Contents |
|---|---|
| `output.csv` | the answer: `day, payment_type, payment_type_name, trips, revenue` (only if not refused) |
| `evidence.json` | every check the checker ran: name, expected, actual, pass/fail, flags, warnings |
| `result.json` | status, totals, collected-revenue subtotal, excluded out-of-month rows, refusal reason. Totals are one `SUM` over the rows rounded once, so they can differ by a few cents from adding up the rounded cells in `output.csv` (`revenue_sum_of_rounded_cells`) |
| `trace.json` | every node, LLM turn, tool call and SQL query (with timing), and the final verdict |

Tests need no API key (the LLM is replaced by a scripted stand-in); real-data ground-truth tests
are skipped unless `data/` is present:

```bash
uv run pytest -q
```

## How it works

```
profile ─► schema_gate ─┬─► REFUSE ──────────────────────────────► report
 (no LLM)    (no LLM)   └─► build ─► check ─┬─► ACCEPT / ACCEPT_WITH_FLAGS ─► report
                          (LLM+SQL) (SQL+LLM)├─► REFUSE ──────────────────────► report
                                             └─► REJECT ─► build (once), then REFUSE CHECKER_REJECTED
```

- **Profile + gate** (`profile.py`, deterministic): detects file type from columns, checks types,
  month, payment codes, NULL share. FHV/HVFHV, pre-2011 yellow, renamed columns, empty, wrong-month,
  unknown-code, NaN/Inf-valued and time-zone-aware-timestamp files are refused here with a specific
  reason code.
- **Builder** (`builder.py`): LLM explores the file with SQL and submits a final SQL query. The
  system runs that query; its result *is* the output. The LLM never types a number.
- **Checker** (`checker.py`): receives only `CheckerInput{file_path, rules, output_table}` and
  recomputes with its own SQL. Gating checks (total, count, every cell value, cell coverage,
  payment codes) decide `REJECT`; the builder is told which checks failed, never the checker's
  expected values. An LLM review then may add a flag or refuse, but never trigger a retry or override
  a failed check. Its prompt tells it to flag only issues ≥ $1,000 and ≥ 25% of a cell (an
  instruction, not enforced in code).
- **Models**: `MODEL` (builder) and `CHECKER_MODEL` (checker review) in `.env`. By default both use
  `MODEL`, so one Anthropic key is enough. The sample runs set `CHECKER_MODEL=openai:gpt-6.2-sol`
  (plus `uv sync --extra openai`): different providers, fewer shared blind spots. Any LangChain
  `provider:model` string works.
- **Bounds**: 12 tool calls per agent per attempt, then one wrap-up turn in which only the final
  tool is offered; 1 retry; LangGraph recursion limit 25. Any bound hit → `REFUSE STEP_LIMIT`.

## Revenue definition

**Revenue = `SUM(total_amount)`** by pickup date, pickups inside the file's month only.
`total_amount` is what the passenger was charged (fare, surcharges, taxes, tolls, card tips).
Negative rows (refunds/corrections) are netted, not dropped. Every payment code, including NULL,
gets its own rows, so the table reconciles exactly to the in-month file total. A "collected"
subtotal excluding codes 3/4/6 (no charge / dispute / voided) is reported alongside.
Defence and known gaps are in [NOTE.md](NOTE.md).

## Assumptions (one line each)

- Revenue is `total_amount`; cash tips are not recorded in the data, so cash revenue is understated.
- Day = pickup date in the file's local (NYC) timestamps; out-of-month rows are excluded and counted.
- Yellow and green are supported; FHV and HVFHV are refused (no `payment_type`).
- Rows with `|total_amount| > $5,000` are kept but flagged; the number is never silently changed.

## Sample runs

See [`sample_runs/`](sample_runs/README.md): a clean `ACCEPT` on unseen green 2024-07; green 2025-01
(a type and month this was not built against), yellow 2024-01 and 2025-01, an unseen yellow 2015-01,
all accepted with flags; and two refusals (FHV 2024-01, pre-2011 yellow 2009-01). Each has output (unless refused), evidence and trace.
The reject → retry path is covered by `tests/test_graph.py`.

## Layout

```
taxi_agents/
  __main__.py   CLI + run-directory writer
  graph.py      LangGraph wiring, retry/refusal routing
  profile.py    deterministic profile + schema gate
  builder.py    builder agent
  checker.py    checker agent (imports only rules + generic tools)
  agent_loop.py generic bounded tool-calling loop
  tools.py      read-only DuckDB tools (no taxi knowledge)
  rules.py      revenue definition, codes, thresholds, bounds (the only taxi-specific file)
  trace.py      JSON trace
```
