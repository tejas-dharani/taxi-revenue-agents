import os

import duckdb
import pytest
from langchain_core.messages import AIMessage

DATA = os.path.join(os.path.dirname(__file__), "..", "data")


def write_parquet(path, select_sql):
    duckdb.sql(f"COPY ({select_sql}) TO '{path}' (FORMAT parquet)")
    return str(path)


YELLOW_ROWS = """
SELECT * FROM (VALUES
  (TIMESTAMP '2024-01-01 08:00', 1, 10.50),
  (TIMESTAMP '2024-01-01 09:00', 1, 20.25),
  (TIMESTAMP '2024-01-01 10:00', 2, 7.00),
  (TIMESTAMP '2024-01-02 11:00', 1, -5.00),
  (TIMESTAMP '2024-01-02 12:00', 4, 9000.00),
  (TIMESTAMP '2024-01-31 23:59', 0, 3.33),
  (TIMESTAMP '2023-12-31 23:59', 1, 99.00)
) t(tpep_pickup_datetime, payment_type, total_amount)
UNION ALL  -- 24 ordinary cash trips so out-of-month share stays under 5%
SELECT TIMESTAMP '2024-01-15 12:00' + INTERVAL (i) MINUTE, 2, 1.00 FROM range(24) r(i)
"""


@pytest.fixture
def yellow_file(tmp_path):
    # 30 in-month rows, 1 out-of-month row, one >$5,000 outlier
    return write_parquet(tmp_path / "yellow_tripdata_2024-01.parquet",
                         f"SELECT tpep_pickup_datetime, CAST(payment_type AS BIGINT) payment_type, "
                         f"CAST(total_amount AS DOUBLE) total_amount, 1.0 AS fare_amount FROM ({YELLOW_ROWS})")


REFERENCE_SQL = """
SELECT CAST({pickup} AS DATE) AS day, CAST(payment_type AS INTEGER) AS payment_type,
       COUNT(*) AS trips, ROUND(SUM(total_amount), 2) AS revenue
FROM trips
WHERE {pickup} >= DATE '{start}' AND {pickup} < DATE '{end}'
GROUP BY 1, 2 ORDER BY 1, 2
"""


class ScriptedModel:
    """Stands in for an LLM: returns pre-written tool calls in order."""

    def __init__(self, script):
        self.script = list(script)
        self.seen = []  # every message list it was invoked with

    def bind_tools(self, _specs):
        return self

    def invoke(self, messages):
        self.seen.append(list(messages))
        name, args = self.script.pop(0)
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"c{len(self.seen)}"}])


def submit(sql):
    return ("submit_answer", {"sql": sql})


def reference(pickup="tpep_pickup_datetime", start="2024-01-01", end="2024-02-01"):
    return REFERENCE_SQL.format(pickup=pickup, start=start, end=end)
