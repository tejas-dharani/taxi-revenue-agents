"""Generic, read-only SQL tools over one parquet file (no taxi knowledge here).

Each agent opens its OWN connection with `open_file`, so nothing (temp tables,
cached results) is shared between builder and checker.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Callable

import duckdb

VIEW = "trips"

_FORBIDDEN = re.compile(
    r"\b(attach|detach|copy|export|import|install|load|create|insert|update|delete|drop|alter|"
    r"pragma|set|reset|call|checkpoint|vacuum|read_csv|read_json|read_parquet|read_text|"
    r"glob|httpfs)\b",
    re.IGNORECASE,
)


class SQLRejected(ValueError):
    pass


class FileOpenError(RuntimeError):
    pass


def open_file(path: str) -> duckdb.DuckDBPyConnection:
    """Open a parquet file as view `trips`, with column names lower-cased.

    Lower-casing makes `Airport_fee` and `airport_fee` the same column across months.
    """
    con = duckdb.connect(":memory:")
    lit = path.replace("'", "''")
    try:
        cols = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{lit}')").fetchall()
    except duckdb.Error as e:
        raise FileOpenError(f"cannot read parquet: {e}") from e
    lowered = [c[0].lower() for c in cols]
    if len(set(lowered)) != len(lowered):
        raise FileOpenError("column names collide when lower-cased")
    select = ", ".join(f'"{c[0]}" AS "{c[0].lower()}"' for c in cols)
    con.execute(f"CREATE VIEW {VIEW} AS SELECT {select} FROM read_parquet('{lit}')")
    return con


def check_sql(sql: str) -> str:
    s = sql.strip().rstrip(";").strip()
    if ";" in s:
        raise SQLRejected("one statement only")
    if not re.match(r"^(select|with)\b", s, re.IGNORECASE):
        raise SQLRejected("only SELECT / WITH queries are allowed")
    m = _FORBIDDEN.search(s)
    if m:
        raise SQLRejected(f"keyword not allowed: {m.group(0)}; query the `{VIEW}` view")
    return s


def _jsonable(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def run_sql(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    *,
    agent: str,
    log: Callable[[dict], None] | None = None,
    max_rows: int | None = None,
) -> dict:
    """Run one read-only query. Returns {columns, rows, row_count, truncated, ms}."""
    s = check_sql(sql)
    t0 = time.perf_counter()
    cur = con.execute(s)
    columns = [d[0] for d in cur.description]
    rows = [[_jsonable(v) for v in r] for r in cur.fetchall()]
    ms = round((time.perf_counter() - t0) * 1000, 1)
    truncated = max_rows is not None and len(rows) > max_rows
    out = {
        "columns": columns,
        "rows": rows[:max_rows] if truncated else rows,
        "row_count": len(rows),
        "truncated": truncated,
        "ms": ms,
    }
    if log:
        log({"kind": "sql", "agent": agent, "sql": s, "row_count": len(rows), "ms": ms})
    return out


def columns_of(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """{column_name: duckdb_type} of the `trips` view."""
    return {r[0]: r[1] for r in con.execute(f"DESCRIBE {VIEW}").fetchall()}
