"""Builder agent: LLM writes SQL, DuckDB computes every number.

The LLM never types a number into the answer. It submits a SQL query; the
system executes it and that result IS the output table.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Callable

from . import rules
from .agent_loop import Done, run_loop, tool_spec
from .tools import VIEW, open_file, run_sql

SYSTEM = f"""You are the BUILDER. You compute a table from a parquet file using SQL (DuckDB dialect).

{rules.RULES_TEXT}
HOW TO WORK
- The file is available as the view `{VIEW}` (all column names lower-case). Only SELECT/WITH queries.
- Call profile_file first. Use run_sql to inspect anything you are unsure of.
- Never compute or type numbers yourself. Your answer is a SQL query: call submit_answer(sql).
  The system runs it and its result is the output, exactly.
- The query must return exactly these columns in order: {', '.join(rules.OUTPUT_COLUMNS)}.
  Cast payment_type to INTEGER. Round revenue with ROUND(SUM(...), 2). Order by day, payment_type.
- You have at most {rules.MAX_STEPS} tool calls.
"""


def _validate(result: dict) -> list[dict]:
    cols = [c.lower() for c in result["columns"]]
    if tuple(cols) != rules.OUTPUT_COLUMNS:
        raise ValueError(f"columns must be {list(rules.OUTPUT_COLUMNS)}, got {cols}")
    if result["row_count"] == 0:
        raise ValueError("query returned zero rows")
    table = []
    for day, pt, trips, revenue in result["rows"]:
        date.fromisoformat(str(day)[:10])
        table.append({
            "day": str(day)[:10],
            "payment_type": None if pt is None else int(pt),
            "payment_type_name": rules.payment_name(pt),
            "trips": int(trips),
            "revenue": round(float(revenue), 2),
        })
    return table


def run_builder(
    file_path: str,
    profile: dict,
    *,
    model,
    log: Callable[[dict], None],
    feedback: list[dict] | None = None,
) -> dict:
    """Returns {"sql": str, "table": [rows]}. Raises StepLimit if it cannot finish."""
    con = open_file(file_path)

    def h_profile(_args):
        return profile

    def h_sql(args):
        return run_sql(con, args["sql"], agent="builder", log=log, max_rows=50)

    def h_submit(args):
        res = run_sql(con, args["sql"], agent="builder", log=log)
        table = _validate(res)
        raise Done({"sql": args["sql"], "table": table})

    specs = [
        tool_spec("profile_file", "Deterministic profile of the file: columns, types, row count, "
                  "payment codes, expected month, out-of-month rows.", {}, []),
        tool_spec("run_sql", f"Run one read-only SELECT against view `{VIEW}`. Returns up to 50 rows.",
                  {"sql": {"type": "string"}}, ["sql"]),
        tool_spec("submit_answer", "Submit the final SQL. Its result becomes the output table.",
                  {"sql": {"type": "string"}}, ["sql"]),
    ]
    user = f"File: {file_path}\nBuild the revenue-by-payment-type-and-day table."
    if feedback:
        user += ("\n\nA previous attempt was REJECTED by an independent checker. Failed acceptance checks "
                 "(see ACCEPTANCE above) and what your table showed:\n" + json.dumps(feedback, indent=2, default=str))
    try:
        return run_loop(model, agent="builder", system=SYSTEM, user=user, specs=specs,
                        handlers={"profile_file": h_profile, "run_sql": h_sql, "submit_answer": h_submit},
                        max_steps=rules.MAX_STEPS, log=log, final_tool="submit_answer")
    finally:
        con.close()
