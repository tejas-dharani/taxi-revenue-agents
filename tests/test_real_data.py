"""Ground truth on real TLC files. Skipped if ./data is missing (run scripts/download_data.sh)."""

import os

import pytest
from conftest import DATA, ScriptedModel, reference

from taxi_agents.__main__ import run

GROUND_TRUTH = {
    # file: (pickup col, month start, month end, trips, revenue)
    "yellow_tripdata_2024-01": ("tpep_pickup_datetime", "2024-01-01", "2024-02-01", 2_964_606, 79_455_941.50),
    "yellow_tripdata_2025-01": ("tpep_pickup_datetime", "2025-01-01", "2025-02-01", 3_475_204, 89_004_415.50),
    "green_tripdata_2024-01": ("lpep_pickup_datetime", "2024-01-01", "2024-02-01", 56_549, 1_266_885.01),
    "green_tripdata_2025-01": ("lpep_pickup_datetime", "2025-01-01", "2025-02-01", 48_283, 1_092_872.88),
}


@pytest.mark.parametrize("name", GROUND_TRUTH)
def test_ground_truth(name, tmp_path):
    path = os.path.join(DATA, f"{name}.parquet")
    if not os.path.exists(path):
        pytest.skip(f"{path} not downloaded")
    pickup, start, end, trips, revenue = GROUND_TRUTH[name]
    builder = ScriptedModel([("submit_answer", {"sql": reference(pickup, start, end)})])
    result, _ = run(path, str(tmp_path), llm_review=False, builder_model=builder)
    assert result["status"] in ("ACCEPT", "ACCEPT_WITH_FLAGS")
    assert result["trips_total"] == trips
    assert result["revenue_total"] == revenue  # exact: one SUM, rounded once
    assert result["revenue_sum_of_rounded_cells"] == pytest.approx(revenue, abs=0.005 * result["rows"])
    if name == "yellow_tripdata_2025-01":
        assert "OUTLIER_ROWS" in [f["code"] for f in result["flags"]]
