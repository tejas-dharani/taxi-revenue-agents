import ast
import os

import duckdb
import pytest
from conftest import ScriptedModel, reference

from taxi_agents import checker as checker_mod
from taxi_agents import rules
from taxi_agents.checker import CheckerInput, run_checker
from taxi_agents.tools import open_file


def true_table(path, **kw):
    con = open_file(path)
    rows = con.execute(reference(**kw)).fetchall()
    return [{"day": str(d), "payment_type": pt, "payment_type_name": rules.payment_name(pt),
             "trips": n, "revenue": float(r)} for d, pt, n, r in rows]


def check(path, table, model=None):
    inp = CheckerInput(file_path=path, rules=rules.RULES_TEXT, output_table=table)
    return run_checker(inp, model=model, log=lambda e: None)


def test_correct_table_accepted_with_outlier_flag(yellow_file):
    ev = check(yellow_file, true_table(yellow_file))
    assert ev["verdict"] == "ACCEPT_WITH_FLAGS"
    assert {f["code"] for f in ev["flags"]} == {"OUTLIER_ROWS", "PARTIAL_MONTH"}
    assert all(c["passed"] for c in ev["checks"] if c["gating"])
    assert ev["reconciled_total"] == pytest.approx(10.5 + 20.25 + 7 - 5 + 9000 + 3.33 + 24)


def test_wrong_cell_value_rejected(yellow_file):
    t = true_table(yellow_file)
    t[0]["revenue"] += 1.00
    ev = check(yellow_file, t)
    assert ev["verdict"] == "REJECT"
    assert "grand_total" in [c["name"] for c in ev["failed_checks"]]


def test_compensating_error_caught_by_cells(yellow_file):
    # totals still match, but two cells are wrong in opposite directions
    t = true_table(yellow_file)
    t[0]["revenue"] += 5.0
    t[-1]["revenue"] -= 5.0
    ev = check(yellow_file, t)
    assert ev["verdict"] == "REJECT"
    assert "all_cells" in [c["name"] for c in ev["failed_checks"]]


def test_compensating_error_in_middle_cells_caught(yellow_file):
    # neither the largest nor the smallest cell: sampling could miss this, the full comparison cannot
    t = true_table(yellow_file)
    mid = sorted(range(len(t)), key=lambda i: t[i]["revenue"])[1:-1]
    t[mid[0]]["revenue"] += 0.02
    t[mid[-1]]["revenue"] -= 0.02
    ev = check(yellow_file, t)
    assert ev["verdict"] == "REJECT"
    [failed] = [c for c in ev["failed_checks"] if c["name"] == "all_cells"]
    assert failed["actual"] == f"{len(t) - 2} match"


def test_every_cell_compared(yellow_file):
    t = true_table(yellow_file)
    ev = check(yellow_file, t)
    [c] = [c for c in ev["checks"] if c["name"] == "all_cells"]
    assert c["passed"] and c["expected"] == f"{len(t)} cells match"


def test_headline_totals_are_rounded_once(yellow_file):
    ev = check(yellow_file, true_table(yellow_file))
    # collected excludes codes 3/4/6: the 9000.00 dispute row
    assert ev["reconciled_collected"] == pytest.approx(ev["reconciled_total"] - 9000.00)


def test_missing_row_rejected(yellow_file):
    ev = check(yellow_file, true_table(yellow_file)[1:])
    assert ev["verdict"] == "REJECT"


def test_duplicate_row_rejected(yellow_file):
    t = true_table(yellow_file)
    t.append(dict(t[0], trips=0, revenue=0.0))
    ev = check(yellow_file, t)
    assert ev["verdict"] == "REJECT"
    assert "cells_in_month_unique_complete" in [c["name"] for c in ev["failed_checks"]]


def test_out_of_month_rows_included_rejected(yellow_file):
    ev = check(yellow_file, true_table(yellow_file, start="2023-12-01"))
    assert ev["verdict"] == "REJECT"


def test_checker_input_rejects_builder_fields(yellow_file):
    with pytest.raises(Exception):
        CheckerInput(file_path=yellow_file, rules="r", output_table=[], sql="SELECT 1")
    with pytest.raises(Exception):
        CheckerInput(file_path=yellow_file, rules="r", output_table=[], messages=[])
    assert set(CheckerInput.model_fields) == {"file_path", "rules", "output_table"}


def test_checker_module_imports_nothing_from_builder_side():
    tree = ast.parse(open(checker_mod.__file__).read())
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level for a in n.names}
    assert not imported & {"builder", "profile", "graph"}, imported


def test_llm_review_can_flag(yellow_file):
    m = ScriptedModel([("run_sql", {"sql": "SELECT COUNT(*) FROM trips"}),
                       ("submit_verdict", {"verdict": "flag", "reasons": ["code 4 day dominated by one trip"]})])
    ev = check(yellow_file, true_table(yellow_file), model=m)
    assert ev["verdict"] == "ACCEPT_WITH_FLAGS"
    assert "CHECKER_FLAG" in [f["code"] for f in ev["flags"]]


def test_llm_review_can_refuse(yellow_file):
    m = ScriptedModel([("submit_verdict", {"verdict": "refuse", "reasons": ["evidence ..."]})])
    ev = check(yellow_file, true_table(yellow_file), model=m)
    assert ev["verdict"] == "REFUSE" and ev["refusal"]["code"] == "CHECKER_REFUSED"


def test_llm_review_cannot_reject(yellow_file):
    # "reject" is not a valid review verdict; the model gets an error and must pick a valid one.
    m = ScriptedModel([("submit_verdict", {"verdict": "reject", "reasons": []}),
                       ("submit_verdict", {"verdict": "accept", "reasons": []})])
    ev = check(yellow_file, true_table(yellow_file), model=m)
    assert ev["verdict"] == "ACCEPT_WITH_FLAGS"  # deterministic outlier flag remains


def test_llm_review_cannot_override_failed_check(yellow_file):
    t = true_table(yellow_file)
    t[0]["revenue"] += 1
    m = ScriptedModel([("submit_verdict", {"verdict": "accept", "reasons": []})])
    ev = check(yellow_file, t, model=m)
    assert ev["verdict"] == "REJECT" and m.seen == []  # LLM never even consulted


def test_sql_tool_is_read_only(yellow_file):
    from taxi_agents.tools import SQLRejected, run_sql
    con = open_file(yellow_file)
    for bad in ["DROP VIEW trips", "SELECT 1; DROP VIEW trips", "COPY trips TO 'x.csv'",
                "SELECT * FROM read_csv('/etc/passwd')", "ATTACH 'x.db'"]:
        with pytest.raises(SQLRejected):
            run_sql(con, bad, agent="t")
    assert run_sql(con, "SELECT COUNT(*) FROM trips", agent="t")["rows"] == [[31]]


def test_review_budget_exhausted_gets_one_wrap_up_turn(yellow_file):
    explore = [("run_sql", {"sql": "SELECT COUNT(*) FROM trips"})] * rules.MAX_STEPS
    m = ScriptedModel(explore + [("submit_verdict", {"verdict": "accept", "reasons": []})])
    ev = check(yellow_file, true_table(yellow_file), model=m)
    assert ev["verdict"] == "ACCEPT_WITH_FLAGS"  # not STEP_LIMIT


def test_review_ignoring_wrap_up_still_hits_step_limit(yellow_file):
    m = ScriptedModel([("run_sql", {"sql": "SELECT 1"})] * (rules.MAX_STEPS + 1))
    ev = check(yellow_file, true_table(yellow_file), model=m)
    assert ev["verdict"] == "REFUSE" and ev["refusal"]["code"] == "STEP_LIMIT"


def test_invalid_month_in_name_falls_back_to_data(tmp_path, yellow_file):
    import shutil
    f = str(tmp_path / "yellow_2024-13.parquet")
    shutil.copy(yellow_file, f)
    ev = check(f, true_table(f))
    assert ev["month"] == "2024-01" and ev["month_source"] == "inferred_from_data"
