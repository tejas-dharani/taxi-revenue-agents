import json
import os

from conftest import ScriptedModel, reference, submit

from taxi_agents import rules
from taxi_agents.__main__ import run

WRONG_SQL = reference(start="2023-12-01")  # forgets the in-month filter


def test_end_to_end_accept(yellow_file, tmp_path):
    builder = ScriptedModel([("profile_file", {}), submit(reference())])
    result, run_dir = run(yellow_file, str(tmp_path / "runs"), llm_review=False, builder_model=builder)
    assert result["status"] == "ACCEPT_WITH_FLAGS"
    assert result["trips_total"] == 30
    assert result["collected_revenue_excl_codes_3_4_6"] == round(10.5 + 20.25 + 7 - 5 + 3.33 + 24, 2)
    assert set(os.listdir(run_dir)) == {"output.csv", "evidence.json", "result.json", "trace.json"}
    trace = json.load(open(os.path.join(run_dir, "trace.json")))
    kinds = {e["kind"] for e in trace["events"]}
    assert {"node", "sql", "llm", "checker_verdict"} <= kinds


def test_reject_then_retry_then_accept(yellow_file, tmp_path):
    builder = ScriptedModel([submit(WRONG_SQL), submit(reference())])
    checker = ScriptedModel([("submit_verdict", {"verdict": "accept", "reasons": []})])
    result, _ = run(yellow_file, str(tmp_path), builder_model=builder, checker_model=checker)
    assert result["status"] == "ACCEPT_WITH_FLAGS" and result["attempts"] == 2
    # builder's retry prompt carries the failed checks...
    retry_prompt = builder.seen[1][1].content
    assert "REJECTED" in retry_prompt and "grand_total" in retry_prompt
    # ...but not the checker's expected numbers (true in-month total is 9060.08, 30 trips)
    assert "9060.08" not in retry_prompt and '"expected"' not in retry_prompt
    # ...and the checker never saw builder SQL or messages
    checker_text = " ".join(str(m.content) for m in checker.seen[0])
    assert "2023-12-01" not in checker_text and "submit_answer" not in checker_text


def test_rejected_twice_refuses(yellow_file, tmp_path):
    builder = ScriptedModel([submit(WRONG_SQL), submit(WRONG_SQL)])
    result, run_dir = run(yellow_file, str(tmp_path), llm_review=False, builder_model=builder)
    assert result["status"] == "REFUSE"
    assert result["refusal"]["code"] == "CHECKER_REJECTED"
    assert "output.csv" not in os.listdir(run_dir)


def test_builder_step_limit_refuses(yellow_file, tmp_path):
    builder = ScriptedModel([("run_sql", {"sql": "SELECT 1"})] * (rules.MAX_STEPS + 5))
    result, _ = run(yellow_file, str(tmp_path), llm_review=False, builder_model=builder)
    assert result["refusal"]["code"] == "STEP_LIMIT"


def test_bad_submission_is_returned_to_builder(yellow_file, tmp_path):
    builder = ScriptedModel([submit("SELECT 1 AS x"), submit(reference())])
    result, _ = run(yellow_file, str(tmp_path), llm_review=False, builder_model=builder)
    assert result["status"] == "ACCEPT_WITH_FLAGS" and result["attempts"] == 1


def test_gate_refusal_needs_no_llm(tmp_path):
    from conftest import write_parquet
    f = write_parquet(tmp_path / "fhv_tripdata_2024-01.parquet",
                      "SELECT 'B001' dispatching_base_num, TIMESTAMP '2024-01-01' pickup_datetime")
    result, _ = run(f, str(tmp_path / "runs"))  # no models configured: must not be needed
    assert result["refusal"]["code"] == "NO_PAYMENT_TYPE"
