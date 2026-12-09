"""CLI: python -m taxi_agents run --file path/to/file.parquet"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime

from . import rules
from .graph import build_graph
from .trace import Trace


def run(file_path: str, out_dir: str = "runs", llm_review: bool = True,
        builder_model=None, checker_model=None) -> tuple[dict, str]:
    trace = Trace(file_path)
    graph = build_graph(trace, builder_model=builder_model, checker_model=checker_model, llm_review=llm_review)
    try:
        state = graph.invoke({"file_path": file_path, "attempts": 0},
                             config={"recursion_limit": rules.RECURSION_LIMIT})
        result = state["result"]
    except Exception as e:  # incl. GraphRecursionError: a bound was hit
        state = {}
        code = "STEP_LIMIT" if "recursion" in type(e).__name__.lower() else "AGENT_ERROR"
        result = {"status": "REFUSE", "refusal": {"code": code, "detail": f"{type(e).__name__}: {e}"}}

    stem = os.path.splitext(os.path.basename(file_path))[0]
    run_dir = os.path.join(out_dir, f"{stem}_{datetime.now():%Y%m%d_%H%M%S}")
    os.makedirs(run_dir, exist_ok=True)
    if result["status"] != "REFUSE":
        with open(os.path.join(run_dir, "output.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["day", "payment_type", "payment_type_name", "trips", "revenue"])
            w.writeheader()
            w.writerows(state["build"]["table"])
    if state.get("evidence"):
        with open(os.path.join(run_dir, "evidence.json"), "w") as f:
            json.dump(state["evidence"], f, indent=2, default=str)
    with open(os.path.join(run_dir, "result.json"), "w") as f:
        json.dump(result, f, indent=2, default=str)
    trace.write(os.path.join(run_dir, "trace.json"), result)
    return result, run_dir


def summarize(result: dict, run_dir: str) -> str:
    lines = [f"STATUS: {result['status']}"]
    if result["status"] == "REFUSE":
        r = result["refusal"]
        lines.append(f"REASON: {r['code']} — {r['detail']}")
        lines.append("No answer produced: no answer is better than a wrong one.")
    else:
        lines += [
            f"Month:    {result['month']} ({result['month_source']})",
            f"Revenue:  ${result['revenue_total']:,.2f} over {result['trips_total']:,} trips "
            f"({result['rows']} day x payment-type rows)",
            f"Collected (excl. no charge / dispute / voided): ${result['collected_revenue_excl_codes_3_4_6']:,.2f}",
        ]
        oom = result.get("excluded_out_of_month") or {}
        if oom:
            lines.append(f"Excluded: {oom.get('rows', 0):,} out-of-month rows (${oom.get('revenue', 0):,.2f})")
        for fl in result["flags"]:
            lines.append(f"FLAG {fl['code']}: {fl['detail']}")
        for w in result["warnings"]:
            lines.append(f"warning: {w}")
    lines.append(f"Run directory: {run_dir}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="taxi_agents")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="compute + check revenue by payment type and day for one parquet file")
    r.add_argument("--file", required=True)
    r.add_argument("--out", default="runs")
    r.add_argument("--no-llm-review", action="store_true",
                   help="checker runs deterministic checks only (no LLM review step)")
    a = ap.parse_args(argv)
    result, run_dir = run(a.file, a.out, llm_review=not a.no_llm_review)
    print(summarize(result, run_dir))
    return 0 if result["status"] != "REFUSE" else 2


if __name__ == "__main__":
    sys.exit(main())
