"""Deterministic profiling + schema gate. No LLM.

The gate decides whether the file looks like what we built against. If not, it
refuses with a specific reason code instead of letting an agent guess.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date

from . import rules
from .tools import FileOpenError, columns_of, open_file

INTEGER_TYPES = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT",
                 "USMALLINT", "UINTEGER", "UBIGINT"}
FLOAT_TYPES = {"FLOAT", "DOUBLE", "REAL"}


@dataclass
class Refusal:
    code: str
    detail: str


def month_bounds(ym: str) -> tuple[date, date]:
    y, m = int(ym[:4]), int(ym[5:7])
    start = date(y, m, 1)
    end = date(y + (m == 12), m % 12 + 1, 1)
    return start, end


def month_from_name(path: str) -> str | None:
    m = re.search(r"(\d{4})-(\d{2})", os.path.basename(path))
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{m.group(1)}-{m.group(2)}"
    return None


def detect_kind(cols: dict[str, str]) -> str:
    c = set(cols)
    if "hvfhs_license_num" in c:
        return "hvfhv"
    if "dispatching_base_num" in c and rules.PAYMENT_COLUMN not in c:
        return "fhv"
    if "trip_pickup_datetime" in c or "total_amt" in c:
        return "yellow_pre2011"
    if "tpep_pickup_datetime" in c:
        return "yellow"
    if "lpep_pickup_datetime" in c:
        return "green"
    return "unknown"


def profile_file(path: str) -> tuple[dict, Refusal | None]:
    """Return (profile, refusal_or_None). Profile is JSON-serialisable."""
    p: dict = {"file": path, "file_size_bytes": os.path.getsize(path) if os.path.exists(path) else None}
    if not os.path.exists(path):
        return p, Refusal("FILE_NOT_FOUND", f"{path} does not exist")
    try:
        con = open_file(path)
    except FileOpenError as e:
        return p, Refusal("UNREADABLE_FILE", str(e))

    cols = columns_of(con)
    p["columns"] = cols
    kind = detect_kind(cols)
    p["kind"] = kind
    p["row_count"] = con.execute("SELECT COUNT(*) FROM trips").fetchone()[0]

    # --- schema signature ---
    if kind in ("fhv", "hvfhv"):
        return p, Refusal("NO_PAYMENT_TYPE",
                          f"{kind.upper()} file: no payment_type column, so revenue by payment type "
                          "cannot be computed (and we will not infer it)")
    if kind == "yellow_pre2011":
        return p, Refusal("UNSUPPORTED_SCHEMA",
                          "pre-2011 yellow schema (Trip_Pickup_DateTime / Total_Amt / text Payment_Type); "
                          "we will not guess a text-to-code mapping")
    if rules.PAYMENT_COLUMN not in cols:
        return p, Refusal("NO_PAYMENT_TYPE", "no payment_type column")
    if rules.REVENUE_COLUMN not in cols:
        return p, Refusal("NO_REVENUE_COLUMN", f"no {rules.REVENUE_COLUMN} column")
    pickup = next((c for c in rules.PICKUP_COLUMNS if c in cols), None)
    if pickup is None:
        return p, Refusal("NO_PICKUP_TIME", f"none of {rules.PICKUP_COLUMNS} present")
    p["pickup_column"] = pickup

    pt_type = cols[rules.PAYMENT_COLUMN].upper()
    if not cols[pickup].upper().startswith("TIMESTAMP"):
        return p, Refusal("UNSUPPORTED_SCHEMA", f"{pickup} is {cols[pickup]}, expected TIMESTAMP")
    if "TIME ZONE" in cols[pickup].upper():
        # The day would depend on this machine's time zone setting; TLC files are local wall-clock time.
        return p, Refusal("UNSUPPORTED_SCHEMA",
                          f"{pickup} is {cols[pickup]}; expected local (time-zone-naive) TIMESTAMP")
    if not (cols[rules.REVENUE_COLUMN].upper() in FLOAT_TYPES | INTEGER_TYPES
            or cols[rules.REVENUE_COLUMN].upper().startswith("DECIMAL")):
        return p, Refusal("UNSUPPORTED_SCHEMA",
                          f"{rules.REVENUE_COLUMN} is {cols[rules.REVENUE_COLUMN]}, expected numeric")
    if not (pt_type in INTEGER_TYPES | FLOAT_TYPES or pt_type.startswith("DECIMAL")):
        return p, Refusal("UNSUPPORTED_SCHEMA",
                          f"payment_type is {cols[rules.PAYMENT_COLUMN]} (text codes?); expected numeric codes")

    if p["row_count"] == 0:
        return p, Refusal("EMPTY_FILE", "file has zero rows")

    # --- value profile ---
    pt, rev = rules.PAYMENT_COLUMN, rules.REVENUE_COLUMN
    r = con.execute(f"""
        SELECT COUNT(*) FILTER (WHERE {pickup} IS NULL),
               COUNT(*) FILTER (WHERE {pt} IS NULL),
               COUNT(*) FILTER (WHERE {rev} IS NULL),
               COUNT(*) FILTER (WHERE {pt} IS NOT NULL AND {pt} <> FLOOR({pt})),
               MIN({pickup}), MAX({pickup}), MIN({rev}), MAX({rev}),
               COUNT(*) FILTER (WHERE NOT isfinite(CAST({pt} AS DOUBLE))),
               COUNT(*) FILTER (WHERE NOT isfinite(CAST({rev} AS DOUBLE)))
        FROM trips""").fetchone()
    p["nulls"] = {pickup: r[0], pt: r[1], rev: r[2]}
    p["pickup_range"] = [str(r[4]), str(r[5])]
    p["revenue_range"] = [r[6], r[7]]
    p["non_finite"] = {pt: r[8], rev: r[9]}
    # NaN / Inf: no code meaning and no summable amount. Checked before the whole-number test,
    # because NaN = NaN in DuckDB and would slip through it.
    if r[8] or r[9]:
        return p, Refusal("NON_FINITE_VALUES",
                          f"NaN/Inf values: {r[8]:,} in {pt}, {r[9]:,} in {rev}; refusing rather than "
                          "guessing what they mean")
    if r[3]:
        return p, Refusal("UNSUPPORTED_SCHEMA", f"{r[3]} payment_type values are not whole numbers")

    codes = con.execute(f"SELECT CAST({pt} AS INTEGER), COUNT(*) FROM trips GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall()
    p["payment_codes"] = {("NULL" if c is None else str(c)): n for c, n in codes}

    months = con.execute(f"""
        SELECT strftime({pickup}, '%Y-%m') m, COUNT(*) n FROM trips
        WHERE {pickup} IS NOT NULL GROUP BY 1 ORDER BY n DESC, m LIMIT 5""").fetchall()
    p["top_pickup_months"] = {m: n for m, n in months}
    modal = months[0][0] if months else None

    name_month = month_from_name(path)
    if name_month:
        p["expected_month"], p["month_source"] = name_month, "file_name"
    else:
        p["expected_month"], p["month_source"] = modal, "inferred_from_data"
    p["modal_data_month"] = modal

    start, end = month_bounds(p["expected_month"])
    out = con.execute(f"""
        SELECT COUNT(*), COALESCE(SUM({rev}), 0) FROM trips
        WHERE {pickup} IS NULL OR {pickup} < DATE '{start}' OR {pickup} >= DATE '{end}'""").fetchone()
    p["out_of_month"] = {"rows": out[0], "revenue": round(out[1], 2)}
    con.close()

    # --- gate on values ---
    if name_month and modal != name_month:
        return p, Refusal("MONTH_MISMATCH",
                          f"file name says {name_month} but most pickups are in {modal}")
    if out[0] / p["row_count"] > rules.MONTH_MISMATCH_MAX_SHARE:
        return p, Refusal("MONTH_MISMATCH",
                          f"{out[0]:,} of {p['row_count']:,} rows ({out[0] / p['row_count']:.1%}) are outside "
                          f"{p['expected_month']} (limit {rules.MONTH_MISMATCH_MAX_SHARE:.0%})")
    unknown = {k: v for k, v in p["payment_codes"].items()
               if k != "NULL" and int(k) not in rules.PAYMENT_CODES}
    if unknown:
        return p, Refusal("UNKNOWN_PAYMENT_CODES",
                          f"payment_type codes outside 0-6: {unknown}; refusing rather than guessing their meaning")
    null_pt = p["nulls"][pt]
    if null_pt / p["row_count"] > rules.NULL_PAYMENT_MAX_SHARE:
        return p, Refusal("TOO_MANY_NULL_PAYMENT",
                          f"{null_pt / p['row_count']:.1%} of rows have NULL payment_type "
                          f"(limit {rules.NULL_PAYMENT_MAX_SHARE:.0%})")
    return p, None
