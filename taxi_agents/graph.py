"""LangGraph wiring.

profile -> gate -+-> report (REFUSE)
                 +-> build -> check -+-> report (ACCEPT / ACCEPT_WITH_FLAGS / REFUSE)
                                     +-> build (REJECT, at most MAX_RETRIES times)
                                     +-> report (REJECT after retries -> REFUSE CHECKER_REJECTED)

The only thing that flows builder -> checker is the output table (CheckerInput).
The only thing that flows checker -> builder is the list of failed checks.
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from . import rules
from .agent_loop import StepLimit, make_model
from .builder import run_builder
from .checker import CheckerInput, run_checker
from .profile import profile_file
from .trace import Trace


class RunState(TypedDict, total=False):
    file_path: str
    profile: dict
    refusal: dict | None
    attempts: int
    build: dict          # {"sql", "table"} — never passed to the checker as a whole
    feedback: list[dict]
    evidence: dict
    result: dict


def build_graph(trace: Trace, *, builder_model=None, checker_model=None, llm_review: bool = True):
    models: dict[str, Any] = {"builder": builder_model, "checker": checker_model}

    def get_model(role: str):
        if models[role] is None:
            env = "MODEL" if role == "builder" else "CHECKER_MODEL"
            models[role], name = make_model(env)
            trace.log({"kind": "model", "agent": role, "model": name})
        return models[role]

    def n_profile(s: RunState) -> RunState:
        profile, refusal = profile_file(s["file_path"])
        trace.node("profile", profile=profile)
        return {"profile": profile, "refusal": refusal and refusal.__dict__}

    def n_gate(s: RunState) -> RunState:
        trace.node("schema_gate", decision="refuse" if s["refusal"] else "pass", refusal=s["refusal"])
        return {}

    def n_build(s: RunState) -> RunState:
        attempt = s.get("attempts", 0) + 1
        trace.node("build", attempt=attempt, feedback=s.get("feedback"))
        try:
            out = run_builder(s["file_path"], s["profile"], model=get_model("builder"), log=trace.log,
                              feedback=s.get("feedback"))
        except StepLimit as e:
            return {"attempts": attempt, "refusal": {"code": "STEP_LIMIT", "detail": str(e)}}
        except Exception as e:  # model/API failure: refuse, never guess
            return {"attempts": attempt, "refusal": {"code": "AGENT_ERROR", "detail": f"{type(e).__name__}: {e}"}}
        trace.log({"kind": "builder_output", "sql": out["sql"], "rows": len(out["table"])})
        return {"attempts": attempt, "build": out}

    def n_check(s: RunState) -> RunState:
        # The handoff: ONLY file path, rules and the table. No SQL, no messages, no profile.
        inp = CheckerInput(file_path=s["file_path"], rules=rules.RULES_TEXT, output_table=s["build"]["table"])
        trace.node("check", input_fields=sorted(CheckerInput.model_fields), rows=len(inp.output_table))
        try:
            ev = run_checker(inp, model=get_model("checker") if llm_review else None, log=trace.log)
        except Exception as e:
            return {"refusal": {"code": "AGENT_ERROR", "detail": f"checker: {type(e).__name__}: {e}"}}
        trace.log({"kind": "checker_verdict", "verdict": ev["verdict"],
                   "checks": {c["name"]: c["passed"] for c in ev["checks"]},
                   "flags": [f["code"] for f in ev["flags"]], "llm_review": ev.get("llm_review")})
        update: RunState = {"evidence": ev}
        if ev["verdict"] == "REJECT":
            if s["attempts"] <= rules.MAX_RETRIES:
                # Which checks failed and what the builder's own table showed; never the checker's
                # expected values, so the builder can't tune its SQL toward the checker's numbers.
                update["feedback"] = [{"check": c["name"], "your_table": c["actual"]} for c in ev["failed_checks"]]
            else:
                update["refusal"] = {"code": "CHECKER_REJECTED",
                                     "detail": f"still failing after {rules.MAX_RETRIES} retry: "
                                               + ", ".join(c["name"] for c in ev["failed_checks"])}
        elif ev["verdict"] == "REFUSE":
            update["refusal"] = ev["refusal"]
        return update

    def n_report(s: RunState) -> RunState:
        p, ev = s.get("profile", {}), s.get("evidence") or {}
        if s.get("refusal"):
            result = {"status": "REFUSE", "refusal": s["refusal"]}
        else:
            table = s["build"]["table"]
            # Headline totals are one SUM over the rows, rounded once (the checker's reconciled
            # figures), not a sum of per-cell rounded values, which drifts by a few cents.
            result = {
                "status": ev["verdict"],
                "month": ev["month"], "month_source": ev["month_source"],
                "revenue_total": ev["reconciled_total"],
                "revenue_sum_of_rounded_cells": round(sum(r["revenue"] for r in table), 2),
                "trips_total": sum(r["trips"] for r in table),
                "collected_revenue_excl_codes_3_4_6": ev["reconciled_collected"],
                "rows": len(table),
                "flags": ev["flags"], "warnings": ev["warnings"],
            }
        result["attempts"] = s.get("attempts", 0)
        result["excluded_out_of_month"] = p.get("out_of_month")
        result["file_kind"] = p.get("kind")
        trace.node("report", status=result["status"], refusal=result.get("refusal"))
        return {"result": result}

    g = StateGraph(RunState)
    for name, fn in [("profile", n_profile), ("schema_gate", n_gate), ("build", n_build),
                     ("check", n_check), ("report", n_report)]:
        g.add_node(name, fn)
    g.set_entry_point("profile")
    g.add_edge("profile", "schema_gate")
    g.add_conditional_edges("schema_gate", lambda s: "report" if s["refusal"] else "build")
    g.add_conditional_edges("build", lambda s: "report" if s.get("refusal") else "check")
    g.add_conditional_edges("check", lambda s: "build" if (s.get("evidence") or {}).get("verdict") == "REJECT"
                            and not s.get("refusal") and s.get("feedback") and s["attempts"] <= rules.MAX_RETRIES
                            else "report")
    g.add_edge("report", END)
    return g.compile()
