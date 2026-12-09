from conftest import YELLOW_ROWS, write_parquet

from taxi_agents.profile import profile_file


def gate(path):
    p, r = profile_file(path)
    return p, (r.code if r else None)


def test_yellow_passes_and_counts_out_of_month(yellow_file):
    p, code = gate(yellow_file)
    assert code is None
    assert p["kind"] == "yellow"
    assert p["out_of_month"] == {"rows": 1, "revenue": 99.0}
    assert p["month_source"] == "file_name"


def test_fhv_refused(tmp_path):
    f = write_parquet(tmp_path / "fhv_tripdata_2024-01.parquet",
                      "SELECT 'B001' dispatching_base_num, TIMESTAMP '2024-01-01' pickup_datetime")
    assert gate(f)[1] == "NO_PAYMENT_TYPE"


def test_hvfhv_refused(tmp_path):
    f = write_parquet(tmp_path / "fhvhv_tripdata_2024-01.parquet",
                      "SELECT 'HV0003' hvfhs_license_num, TIMESTAMP '2024-01-01' pickup_datetime, "
                      "10.0 base_passenger_fare")
    assert gate(f)[1] == "NO_PAYMENT_TYPE"


def test_pre2011_yellow_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2009-01.parquet",
                      "SELECT TIMESTAMP '2009-01-01' \"Trip_Pickup_DateTime\", 'CASH' \"Payment_Type\", "
                      "10.0 \"Total_Amt\"")
    assert gate(f)[1] == "UNSUPPORTED_SCHEMA"


def test_double_payment_type_accepted(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      f"SELECT tpep_pickup_datetime, CAST(payment_type AS DOUBLE) payment_type, total_amount "
                      f"FROM ({YELLOW_ROWS})")
    assert gate(f)[1] is None


def test_fractional_payment_type_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      "SELECT TIMESTAMP '2024-01-01' tpep_pickup_datetime, 1.5 payment_type, 1.0 total_amount")
    assert gate(f)[1] == "UNSUPPORTED_SCHEMA"


def test_text_payment_type_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      "SELECT TIMESTAMP '2024-01-01' tpep_pickup_datetime, 'CARD' payment_type, 1.0 total_amount")
    assert gate(f)[1] == "UNSUPPORTED_SCHEMA"


def test_no_month_in_name_infers_from_data(tmp_path):
    f = write_parquet(tmp_path / "test.parquet",
                      f"SELECT tpep_pickup_datetime, payment_type, total_amount FROM ({YELLOW_ROWS})")
    p, code = gate(f)
    assert code is None
    assert (p["expected_month"], p["month_source"]) == ("2024-01", "inferred_from_data")


def test_name_month_disagrees_with_data(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-03.parquet",
                      f"SELECT tpep_pickup_datetime, payment_type, total_amount FROM ({YELLOW_ROWS})")
    assert gate(f)[1] == "MONTH_MISMATCH"


def test_too_many_out_of_month_rows(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      "SELECT * FROM (VALUES (TIMESTAMP '2024-01-05', 1, 1.0), (TIMESTAMP '2024-01-06', 1, 1.0), "
                      "(TIMESTAMP '2024-01-07', 1, 1.0), (TIMESTAMP '2024-02-07', 1, 1.0)) "
                      "t(tpep_pickup_datetime, payment_type, total_amount)")
    assert gate(f)[1] == "MONTH_MISMATCH"


def test_unknown_payment_code_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      f"SELECT tpep_pickup_datetime, payment_type, total_amount FROM ({YELLOW_ROWS}) "
                      "UNION ALL SELECT TIMESTAMP '2024-01-03', 7, 1.0")
    assert gate(f)[1] == "UNKNOWN_PAYMENT_CODES"


def test_too_many_null_payment_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      "SELECT TIMESTAMP '2024-01-01' + INTERVAL (i) MINUTE tpep_pickup_datetime, "
                      "CASE WHEN i % 2 = 0 THEN NULL ELSE 1 END payment_type, 1.0 total_amount FROM range(10) r(i)")
    assert gate(f)[1] == "TOO_MANY_NULL_PAYMENT"


def test_renamed_revenue_column_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      "SELECT TIMESTAMP '2024-01-01' tpep_pickup_datetime, 1 payment_type, 1.0 total")
    assert gate(f)[1] == "NO_REVENUE_COLUMN"


def test_empty_file_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      "SELECT TIMESTAMP '2024-01-01' tpep_pickup_datetime, 1 payment_type, 1.0 total_amount LIMIT 0")
    assert gate(f)[1] == "EMPTY_FILE"


def test_not_a_parquet_file_refused(tmp_path):
    f = tmp_path / "yellow_tripdata_2024-01.parquet"
    f.write_text("not parquet")
    assert gate(str(f))[1] == "UNREADABLE_FILE"


def test_missing_file_refused(tmp_path):
    assert gate(str(tmp_path / "nope.parquet"))[1] == "FILE_NOT_FOUND"


def test_timezone_aware_pickup_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      f"SELECT CAST(tpep_pickup_datetime AS TIMESTAMPTZ) tpep_pickup_datetime, payment_type, "
                      f"total_amount FROM ({YELLOW_ROWS})")
    assert gate(f)[1] == "UNSUPPORTED_SCHEMA"


def test_nan_payment_type_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      f"SELECT tpep_pickup_datetime, CAST(payment_type AS DOUBLE) payment_type, total_amount "
                      f"FROM ({YELLOW_ROWS}) UNION ALL SELECT TIMESTAMP '2024-01-03', 'nan'::DOUBLE, 1.0")
    assert gate(f)[1] == "NON_FINITE_VALUES"


def test_nan_total_amount_refused(tmp_path):
    f = write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                      f"SELECT tpep_pickup_datetime, payment_type, CAST(total_amount AS DOUBLE) total_amount "
                      f"FROM ({YELLOW_ROWS}) UNION ALL SELECT TIMESTAMP '2024-01-03', 1, 'nan'::DOUBLE")
    assert gate(f)[1] == "NON_FINITE_VALUES"
