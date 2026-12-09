# Note: how the work is split, and what the checker cannot catch

## The split

**Gate (no LLM).** A deterministic profile decides whether the file is answerable at all. FHV/HVFHV
(no `payment_type`), pre-2011 yellow (text codes), wrong-month, unknown-code, NaN/Inf, time-zone-aware,
empty and renamed-column files are refused with a reason code. Nothing is guessed.

**Builder (Claude Opus 5.5).** Explores the file with read-only SQL, then submits one query. The system
runs it and the result is the answer, so the LLM never writes a number. Its SQL goes to the trace only.

**Checker (deterministic checks + GPT-6.2 Sol review).** Independent by construction:
- Its only input is `CheckerInput{file_path, rules, output_table}`; extra fields are rejected. Tests
  assert that builder SQL and messages can't be passed and that `checker.py` imports nothing from the
  builder side. It opens its own connection, re-derives the month itself, and all its SQL is hand-written.
- Gating checks: grand total and trip count, every cell's trips and revenue (one independent `GROUP BY`,
  compared cell by cell), exact cell coverage, and payment codes in 0–6. Any failure means `REJECT`. The builder gets back only
  the failed check names and what its own table showed, never the checker's expected values, so it can't tune its SQL toward
  the checker's numbers. It retries once, then the run is refused.
- The LLM review may only **add a flag or refuse** (enforced in code). Its prompt limits flags to issues
  ≥ $1,000 and ≥ 25% of a cell; that bar is an instruction, not code. It cannot trigger a retry or pass a
  failed check, so its noise makes the system more cautious, never less.

In a development run the coverage check rejected a builder table that zero-filled every day × code,
and the retry fixed it (that path is now covered by tests; the final sample runs all passed first
time). The review found four zero-distance "no charge" trips ($13,500, 74% of a cell) whose
$5,000 rows sit exactly on the `> $5,000` outlier threshold. Blind runs on 8 unseen cases (2009–2024,
yellow/green/HVFHV, renamed files) gave totals matching independent SQL or the correct refusal
(`sample_runs/README.md`).

## Why `total_amount`

It's what the passenger was charged, with no NULLs in the files checked. Rebuilding it from components
fails in 14–32% of rows. Negatives (refunds) are netted. Every code, including NULL, gets its own row, so
the table reconciles to the file. A "collected" subtotal (excluding no charge, dispute and voided) sits
beside the total instead of being chosen silently.

## What the checker cannot catch

1. **A wrong definition.** Both agents share `rules.py`; if revenue should exclude tolls, they agree wrongly.
2. **Bad source data that looks plausible.** A mis-keyed $400 fare reconciles perfectly.
3. **Cash tips.** They aren't recorded, so cash revenue is understated.
4. **Code meaning.** Codes 0 and 5 are reported as-is (15.5% of yellow 2025-01 is code 0).
5. **Sub-cent errors.** Cells are compared to the cent, so an error under 1¢ per cell passes. Headline
   totals are one `SUM` rounded once; the cells in `output.csv` are each rounded, so they add up to within
   a few cents of it.
6. **Same-meaning drift.** Correct column names with changed meanings pass the gate.
7. **LLM review noise.** Flags vary between runs, and the review can reach the materiality bar by
   grouping many ordinary rows. Numbers and gating checks never vary; only caveats do.

