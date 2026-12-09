"""The rules: revenue definition, payment codes, thresholds, bounds.

This is the only taxi-specific file. Both agents import it; it is the shared
contract. The checker imports nothing else from the builder side.
"""

# --- Revenue definition -----------------------------------------------------
REVENUE_COLUMN = "total_amount"  # what the passenger was charged
PICKUP_COLUMNS = ("tpep_pickup_datetime", "lpep_pickup_datetime")  # yellow, green
PAYMENT_COLUMN = "payment_type"

PAYMENT_CODES = {
    0: "flex fare / unknown",
    1: "credit card",
    2: "cash",
    3: "no charge",
    4: "dispute",
    5: "unknown",
    6: "voided trip",
}
NULL_PAYMENT_LABEL = "not recorded"
NOT_COLLECTED_CODES = (3, 4, 6)  # excluded from the "collected revenue" subtotal


def payment_name(code) -> str:
    if code is None:
        return NULL_PAYMENT_LABEL
    return PAYMENT_CODES.get(int(code), f"UNKNOWN CODE {code}")


# --- Thresholds ---------------------------------------------------------------
MONTH_MISMATCH_MAX_SHARE = 0.05   # > 5% rows outside the expected month -> refuse
NULL_PAYMENT_MAX_SHARE = 0.20     # > 20% NULL payment_type -> refuse
OUTLIER_ABS_AMOUNT = 5_000.0      # |total_amount| above this -> flag OUTLIER_ROWS
LARGE_ABS_AMOUNT = 1_000.0        # informational count only
CENT = 0.01                       # per-cell money tolerance
# Checker LLM review may only flag an issue at least this big (both conditions).
FLAG_MIN_USD = 1_000.0
FLAG_MIN_CELL_SHARE = 0.25

# --- Bounds -------------------------------------------------------------------
MAX_STEPS = 12        # tool calls per agent per attempt
MAX_RETRIES = 1       # builder retries after a checker REJECT
RECURSION_LIMIT = 25  # LangGraph super-steps

# --- Output contract ------------------------------------------------------------
# Columns the builder's final SQL must return, in this order.
OUTPUT_COLUMNS = ("day", "payment_type", "trips", "revenue")

RULES_TEXT = f"""\
TASK: revenue by payment type and day for one NYC TLC trip-record parquet file.

DEFINITIONS
- Revenue = SUM({REVENUE_COLUMN}) — what the passenger was charged (fare, surcharges, taxes,
  tolls, card tips). Negative rows are refunds/corrections and are netted, not removed.
- Day = calendar date of the pickup timestamp ({' or '.join(PICKUP_COLUMNS)}).
- Only pickups inside the file's month count. Out-of-month rows are excluded (and counted elsewhere).
- Every {PAYMENT_COLUMN} value gets its own rows, including NULL (label "{NULL_PAYMENT_LABEL}").
  Valid codes: {', '.join(f'{k}={v}' for k, v in PAYMENT_CODES.items())}.
- Nothing is dropped or repaired: the table must reconcile to the in-month file total.

OUTPUT: one row per (day, payment_type) with columns
  day DATE, payment_type INTEGER (NULL allowed), trips BIGINT (row count), revenue (rounded to 2 dp).

ACCEPTANCE
- Grand total and trip count equal an independent recomputation (to the cent / exactly).
- Every (day, payment_type) cell matches an independent recomputation (trips exactly, revenue to the cent).
- Every day is inside the month, no duplicate (day, payment_type) rows, no missing cells.
- All payment codes are in 0-6.
- Rows with |{REVENUE_COLUMN}| > {OUTLIER_ABS_AMOUNT:,.0f} are kept but must be flagged to the reader.
"""
