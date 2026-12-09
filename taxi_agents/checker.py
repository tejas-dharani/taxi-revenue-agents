"""Checker agent: independently verifies the output table.

Independence, by construction:
- Input is `CheckerInput` = file path + rules + output table. Nothing else exists
  in its scope: no builder SQL, messages, reasoning, or profile.
- Imports only `rules` (the shared contract) and generic tools. It re-derives the
  month and pickup column itself rather than reusing the builder side's profile.
- Opens its own DuckDB connection; all its SQL is written here, not by the builder.
- Deterministic checks decide REJECT. The LLM review can only add a flag or refuse;
  it can never turn a failed check into a pass, nor trigger a retry.
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import os
import re
from datetime import date
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict

from . import rules
from .agent_loop import Done, StepLimit, run_loop, tool_spec
from .tools import VIEW, columns_of, open_file, run_sql


class OutputRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: str
    payment_type: int | None
    payment_type_name: str
    trips: int
    revenue: float


class CheckerInput(BaseModel):
    """Everything the checker is allowed to see."""
    model_config = ConfigDict(extra="forbid")
    file_path: str
    rules: str
    output_table: list[OutputRow]


def _check(name, gating, passed, expected, actual, detail=""):
    return {"name": name, "gating": gating, "passed": bool(passed),
            "expected": expected, "actual": actual, "detail": detail}


def deterministic_checks(inp: CheckerInput, con, log: Callable[[dict], None]) -> dict:
    sql = lambda q: run_sql(con, q, agent="checker", log=log)["rows"]  # noqa: E731
    table = [r.model_dump() for r in inp.output_table]
    cols = columns_of(con)
    pickup = next(c for c in rules.PICKUP_COLUMNS if c in cols)
    rev, pt = rules.REVENUE_COLUMN, rules.PAYMENT_COLUMN

    # Month: own derivation (file name, else modal pickup month).
    m = re.search(r"(\d{4})-(\d{2})", os.path.basename(inp.file_path))
    if m and 1 <= int(m.group(2)) <= 12:
        ym, month_source = f"{m.group(1)}-{m.group(2)}", "file_name"
    else:
        ym = sql(f"SELECT strftime({pickup}, '%Y-%m') FROM {VIEW} WHERE {pickup} IS NOT NULL "
                 f"GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1")[0][0]
        month_source = "inferred_from_data"
    y, mo = int(ym[:4]), int(ym[5:7])
    start, end = date(y, mo, 1), date(y + (mo == 12), mo % 12 + 1, 1)
    in_month = f"{pickup} >= DATE '{start}' AND {pickup} < DATE '{end}'"

    checks, flags, warnings = [], [], []

    # 1. grand total
    exp_total = sql(f"SELECT ROUND(COALESCE(SUM({rev}), 0), 2) FROM {VIEW} WHERE {in_month}")[0][0]
    act_total = round(sum(r["revenue"] for r in table), 2)
    tol = max(rules.CENT, 0.005 * len(table))  # per-cell rounding can add up to half a cent per cell
    checks.append(_check("grand_total", True, abs(exp_total - act_total) <= tol, exp_total, act_total,
                         f"in-month SUM({rev}); tolerance {tol:.2f}"))

    # 2. trip count
    exp_trips = sql(f"SELECT COUNT(*) FROM {VIEW} WHERE {in_month}")[0][0]
    act_trips = sum(r["trips"] for r in table)
    checks.append(_check("trip_count", True, exp_trips == act_trips, exp_trips, act_trips))

    # 3. every cell: one independent GROUP BY over the whole month, compared cell by cell
    index = {(r["day"], r["payment_type"]): r for r in table}
    truth = {(str(d)[:10], None if c is None else int(c)): (n, s) for d, c, n, s in sql(
        f"SELECT CAST({pickup} AS DATE), CAST({pt} AS INTEGER), COUNT(*), ROUND(COALESCE(SUM({rev}), 0), 2) "
        f"FROM {VIEW} WHERE {in_month} GROUP BY 1, 2")}
    mismatches = []
    for key in sorted(truth.keys() & index.keys(), key=str):
        (n, s), out = truth[key], index[key]
        # CENT + epsilon: parallel float sums can land either side of a half-cent
        if n != out["trips"] or abs(s - out["revenue"]) > rules.CENT + 1e-9:
            mismatches.append({"day": key[0], "payment_type": key[1], "expected_trips": n,
                               "actual_trips": out["trips"], "expected_revenue": s,
                               "actual_revenue": out["revenue"]})
    compared = len(truth.keys() & index.keys())
    checks.append(_check("all_cells", True, not mismatches, f"{compared} cells match",
                         f"{compared - len(mismatches)} match",
                         json.dumps({"cells_compared": compared, "mismatches": mismatches[:20]})))

    # 4. dates in month, no duplicates, exact cell coverage
    days_out = sorted({r["day"] for r in table if not (start <= date.fromisoformat(r["day"]) < end)})
    out_keys = [(r["day"], r["payment_type"]) for r in table]
    dupes = len(out_keys) - len(set(out_keys))
    data_keys = set(truth)
    missing = sorted(data_keys - set(out_keys), key=str)
    extra = sorted(set(out_keys) - data_keys, key=str)
    ok4 = not days_out and not dupes and not missing and not extra
    checks.append(_check("cells_in_month_unique_complete", True, ok4,
                         {"month": ym, "cells": len(data_keys)},
                         {"cells": len(out_keys), "days_outside_month": days_out[:5], "duplicates": dupes,
                          "missing_cells": missing[:5], "extra_cells": extra[:5]},
                         f"month from {month_source}"))
    n_days = len({r["day"] for r in table})
    month_days = calendar.monthrange(y, mo)[1]
    if n_days < month_days:
        flags.append({"code": "PARTIAL_MONTH", "detail": f"{n_days} of {month_days} days have trips"})

    # 5. payment codes known (same rule as the gate)
    codes = {c for _, c in data_keys} | {r["payment_type"] for r in table}
    unknown = sorted(c for c in codes if c is not None and c not in rules.PAYMENT_CODES)
    checks.append(_check("payment_codes_known", True, not unknown, sorted(rules.PAYMENT_CODES), unknown,
                         "any non-NULL code outside 0-6 fails"))

    # 6. outliers (informational -> flag)
    big = sql(f"SELECT CAST({pickup} AS DATE), CAST({pt} AS INTEGER), {rev} FROM {VIEW} "
              f"WHERE {in_month} AND ABS({rev}) > {rules.OUTLIER_ABS_AMOUNT} ORDER BY ABS({rev}) DESC")
    n_large = sql(f"SELECT COUNT(*) FROM {VIEW} WHERE {in_month} AND ABS({rev}) > {rules.LARGE_ABS_AMOUNT}")[0][0]
    affected = []
    for d, c, amt in big:
        cell = index.get((str(d)[:10], c))
        share = round(amt / cell["revenue"], 4) if cell and cell["revenue"] else None
        affected.append({"day": str(d)[:10], "payment_type": c, "amount": amt,
                         "cell_revenue": cell["revenue"] if cell else None, "share_of_cell": share})
    checks.append(_check("outliers", False, not big, 0, len(big),
                         json.dumps({"threshold": rules.OUTLIER_ABS_AMOUNT, "rows": affected[:20],
                                     f"rows_over_{int(rules.LARGE_ABS_AMOUNT)}": n_large})))
    if big:
        flags.append({"code": "OUTLIER_ROWS",
                      "detail": f"{len(big)} row(s) with |{rev}| > {rules.OUTLIER_ABS_AMOUNT:,.0f}; "
                                f"kept in revenue. Largest {affected[0]['amount']:,.2f} on {affected[0]['day']} "
                                f"code {affected[0]['payment_type']}",
                      "rows": affected[:20]})

    # 7. code-0 share (informational)
    zero = sum(r["trips"] for r in table if r["payment_type"] == 0)
    checks.append(_check("code_0_share", False, True, None, round(zero / act_trips, 4) if act_trips else 0,
                         "share of trips with payment_type 0 (flex fare / unknown)"))

    # warnings
    null_rows = sum(r["trips"] for r in table if r["payment_type"] is None)
    if null_rows:
        warnings.append(f"{null_rows:,} trips have NULL payment_type (reported as '{rules.NULL_PAYMENT_LABEL}')")
    null_rev = sql(f"SELECT COUNT(*) FROM {VIEW} WHERE {in_month} AND {rev} IS NULL")[0][0]
    if null_rev:
        warnings.append(f"{null_rev:,} in-month rows have NULL {rev} (count in trips, add 0 to revenue)")
    if zero:
        warnings.append(f"{zero / act_trips:.1%} of trips have payment_type 0 (flex fare / unknown)")
    if n_large:
        warnings.append(f"{n_large:,} rows with |{rev}| > {rules.LARGE_ABS_AMOUNT:,.0f}")

    # Headline totals: one SUM over the rows, rounded once (not a sum of rounded cells).
    not_collected = ", ".join(str(c) for c in rules.NOT_COLLECTED_CODES)
    exp_collected = sql(f"SELECT ROUND(COALESCE(SUM({rev}), 0), 2) FROM {VIEW} WHERE {in_month} "
                        f"AND ({pt} IS NULL OR CAST({pt} AS INTEGER) NOT IN ({not_collected}))")[0][0]

    return {"month": ym, "month_source": month_source, "checks": checks, "flags": flags, "warnings": warnings,
            "reconciled_total": exp_total, "reconciled_trips": exp_trips,
            "reconciled_collected": exp_collected}


REVIEW_SYSTEM = f"""You are the CHECKER. An output table was produced by someone else from a parquet file.
You did not see how. Your job: decide whether a reader can act on it.

{rules.RULES_TEXT}
Deterministic checks have ALREADY PASSED (results below). You may run your own SQL against view `{VIEW}`
(lower-case columns, SELECT/WITH only) to look for anything they would miss: e.g. a cell that looks
implausible, a day with oddly few trips, data that does not look like a taxi month.

The flags and warnings in the check results are ALREADY shown to the reader. Do not restate them,
and do not restate the revenue definition (NULL payment rows, out-of-month exclusion, netting, etc.).

Then call submit_verdict:
- "accept": the expected outcome when you find nothing material beyond what is already reported.
- "flag": you found a NEW, MATERIAL issue: suspicious rows totalling at least ${rules.FLAG_MIN_USD:,.0f}
  AND at least {rules.FLAG_MIN_CELL_SHARE:.0%} of the (day, payment_type) cell they sit in, verified with SQL.
  A few odd rows in small cells are normal in taxi data; below that bar, accept.
  One sentence per reason, with the numbers.
- "refuse": you found concrete SQL evidence that the table would mislead the reader in a way a caveat
  cannot fix. Cite the query result in reasons. Do not refuse on taste.
You have at most {rules.MAX_STEPS} tool calls. Never compute numbers in your head; use SQL.
"""


def _table_csv(table: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(table[0]))
    w.writeheader()
    w.writerows(table)
    return buf.getvalue()


def llm_review(inp: CheckerInput, det: dict, con, *, model, log) -> dict:
    def h_sql(args):
        return run_sql(con, args["sql"], agent="checker", log=log, max_rows=50)

    def h_verdict(args):
        v = args.get("verdict")
        if v not in ("accept", "flag", "refuse"):
            raise ValueError("verdict must be accept | flag | refuse")
        raise Done({"verdict": v, "reasons": list(args.get("reasons") or [])})

    specs = [
        tool_spec("run_sql", f"Run one read-only SELECT against view `{VIEW}`. Returns up to 50 rows.",
                  {"sql": {"type": "string"}}, ["sql"]),
        tool_spec("submit_verdict", "Final verdict.",
                  {"verdict": {"type": "string", "enum": ["accept", "flag", "refuse"]},
                   "reasons": {"type": "array", "items": {"type": "string"}}}, ["verdict", "reasons"]),
    ]
    table = [r.model_dump() for r in inp.output_table]
    user = (f"File: {inp.file_path}\n\nOUTPUT TABLE (csv):\n{_table_csv(table)}\n"
            f"DETERMINISTIC CHECK RESULTS:\n{json.dumps(det, indent=1, default=str)[:12000]}")
    return run_loop(model, agent="checker", system=REVIEW_SYSTEM, user=user, specs=specs,
                    handlers={"run_sql": h_sql, "submit_verdict": h_verdict},
                    max_steps=rules.MAX_STEPS, log=log, final_tool="submit_verdict")


Verdict = Literal["ACCEPT", "ACCEPT_WITH_FLAGS", "REJECT", "REFUSE"]


def run_checker(inp: CheckerInput, *, model, log: Callable[[dict], None]) -> dict:
    """Returns evidence dict with `verdict`. model=None skips the LLM review."""
    con = open_file(inp.file_path)
    try:
        det = deterministic_checks(inp, con, log)
        failed = [c for c in det["checks"] if c["gating"] and not c["passed"]]
        ev = {**det, "llm_review": None, "refusal": None}
        if failed:
            ev["verdict"] = "REJECT"
            ev["failed_checks"] = [{k: c[k] for k in ("name", "expected", "actual")} for c in failed]
            return ev
        ev["verdict"] = "ACCEPT_WITH_FLAGS" if det["flags"] else "ACCEPT"
        if model is None:
            ev["llm_review"] = {"verdict": "skipped", "reasons": ["no model configured for review"]}
            return ev
        try:
            review = llm_review(inp, det, con, model=model, log=log)
        except StepLimit as e:
            ev["verdict"], ev["refusal"] = "REFUSE", {"code": "STEP_LIMIT", "detail": str(e)}
            return ev
        ev["llm_review"] = review
        if review["verdict"] == "flag":
            ev["verdict"] = "ACCEPT_WITH_FLAGS"
            ev["flags"].append({"code": "CHECKER_FLAG", "detail": "; ".join(review["reasons"])})
        elif review["verdict"] == "refuse":
            ev["verdict"] = "REFUSE"
            ev["refusal"] = {"code": "CHECKER_REFUSED", "detail": "; ".join(review["reasons"])}
        return ev
    finally:
        con.close()
