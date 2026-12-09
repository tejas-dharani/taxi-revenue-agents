# Sample runs

Real runs with builder = `anthropic:claude-opus-5-5`, checker review = `openai:gpt-6.2-sol`.
Each folder has `result.json` (status and totals), `trace.json` (every node, LLM turn and SQL query),
and, unless refused, `output.csv` (the answer) and `evidence.json` (what the checker accepted it on).

| Folder | Status | What it shows |
|---|---|---|
| `accepted_green_2024-07/` | `ACCEPT` | **A clean pass** on a file never used in development (different type and month). $1,282,849.82 over 51,811 trips; every gating check passes, all 155 cells match, and the LLM review found nothing material. 26 out-of-month rows ($1,192.65) are excluded and reported. |
| `flagged_green_2025-01/` | `ACCEPT_WITH_FLAGS` | A different **type and month** from the yellow 2024-01 file this was built against. $1,092,872.88 over 48,283 trips; all gating checks pass, every one of 154 cells matches. The LLM review adds one flag: in five "not recorded" cells, trips with no itemised congestion surcharge total $2.75–$3.50 more than their recorded charges (41–55% of those cells). The number is unchanged; the caveat is passed to the reader. |
| `flagged_yellow_2025-01/` | `ACCEPT_WITH_FLAGS` | `OUTLIER_ROWS` flags one $863,380.37 dispute trip (99.5% of the Jan 20 dispute cell). The review adds three clusters of zero-mileage, same-zone, few-second dispute / no-charge records, each over 25% of its cell. |
| `flagged_yellow_2024-01/` | `ACCEPT_WITH_FLAGS` | **The LLM review catching what the thresholds miss:** four zero-distance, zero-duration "no charge" records on Jan 20 are $13,500 of that cell's $18,203.28 (74%). The two $5,000 rows sit exactly *on* the `> $5,000` outlier threshold, so the deterministic check passed them. |
| `refuse_fhv_2024-01/` | `REFUSE` `NO_PAYMENT_TYPE` | FHV has no `payment_type` or amount columns. Refused at the schema gate in 0.1 s, before any LLM call. |
| `unseen_yellow_2015-01/` | `ACCEPT_WITH_FLAGS` | A file never used in development. $192,496,041.64 over 12,741,035 trips; `OUTLIER_ROWS` flags one **$3,950,611.60** card trip (49% of its cell). Shows the rounding point: the checker's one-`SUM` total is .64, the 126 rounded cells in `output.csv` add to .62 (`revenue_sum_of_rounded_cells`), and the headline reports .64. |
| `unseen_refuse_yellow_2009-01/` | `REFUSE` `UNSUPPORTED_SCHEMA` | Pre-2011 yellow schema (text payment codes, text timestamps). Refused at the gate rather than guessing a text-to-code mapping. |

Every answered run passed all gating checks on the first attempt, with every cell matching an
independent recomputation. Totals match ground truth computed with a separate hand-written query:
yellow 2024-01 $79,455,941.50 / 2,964,606 trips; yellow 2025-01 $89,004,415.50 / 3,475,204 trips;
green 2025-01 $1,092,872.88 / 48,283 trips; yellow 2015-01 $192,496,041.64 / 12,741,035 trips.

**LLM flags vary between runs.** The numbers and gating checks are deterministic; the review's caveats
are not. An earlier run of green 2025-01 came back as a clean `ACCEPT`. These runs contain no
checker reject → builder retry; that path is exercised by `tests/test_graph.py`
(`test_reject_then_retry_then_accept`, `test_rejected_twice_refuses`).

Where to look in `evidence.json`: `checks[]` gives each check's expected vs actual (the
`all_cells` detail lists how many cells were compared and any mismatches); `flags[]` lists the affected rows;
`llm_review` gives the reviewer's verdict and reasons. The SQL behind each claim is in `trace.json`.

## Blind runs on files never used during development

Files under `../data_unseen/`, run with no code changes once the system was finished. Totals compared
with an independent hand-written query. Only the three rows with a folder were re-run with the current
checker (full cell comparison, totals rounded once); the others are from the earlier version, which
sampled cells, and their totals are shown as the independent query gives them.

| File | Result | Matches independent SQL |
|---|---|---|
| green 2024-07 → `accepted_green_2024-07/` | `ACCEPT` $1,282,849.82 / 51,811 trips | ✅ exact |
| green 2015-03 | `ACCEPT_WITH_FLAGS` $25,109,620.85 / 1,722,574 trips (one $5,660 outlier) | ✅ exact |
| yellow 2019-06 | `ACCEPT_WITH_FLAGS` $138,310,815.41 / 6,971,026 trips ($347,035 outlier) | ✅ (earlier version reported .42, a sum of rounded cells) |
| yellow 2015-01 → `unseen_yellow_2015-01/` | `ACCEPT_WITH_FLAGS` $192,496,041.64 / 12,741,035 trips (one **$3,950,611.60** trip) | ✅ exact |
| yellow 2009-01 → `unseen_refuse_yellow_2009-01/` | `REFUSE UNSUPPORTED_SCHEMA` (text payment codes, text timestamps) | ✅ correct refusal |
| HVFHV 2024-02 | `REFUSE NO_PAYMENT_TYPE` | ✅ correct refusal |
| green 2024-07 renamed `test.parquet` | month inferred from data as 2024-07; same total | ✅ |
| green 2024-07 renamed `…2024-08` | `REFUSE MONTH_MISMATCH` | ✅ correct refusal |
