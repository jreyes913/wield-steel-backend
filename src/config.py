"""Settings read from the environment, plus fixed constants."""

import os

DSQL_ENDPOINT = os.environ.get("DSQL_ENDPOINT", "")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-2")
COGNITO_USER_POOL_ID = os.environ.get("COGNITO_USER_POOL_ID", "")
# Only the real-DSQL tests change this (tests/test_real_dsql.py): every `workout.` in a query
# is rewritten to this schema. In the deployed Lambda it is always "workout".
DB_SCHEMA = "workout"

# Shared secret that CloudFront adds to every request it forwards (header below), so calls
# straight to the execute-api address, which skip the WAF, can be refused. When
# ORIGIN_SECRET is empty the check is off; when set, a wrong header is always refused and
# a missing one only when ORIGIN_SECRET_REQUIRED is "true" (lets the rollout be staged).
ORIGIN_SECRET = os.environ.get("ORIGIN_SECRET", "")
ORIGIN_SECRET_REQUIRED = os.environ.get("ORIGIN_SECRET_REQUIRED", "").lower() == "true"
ORIGIN_HEADER = "x-origin-verify"

# DSQL closes connections after 1 hour; recycle well before that.
MAX_CONN_AGE_SECONDS = 50 * 60
SERIALIZATION_FAILURE = "40001"  # DSQL optimistic-concurrency conflict -> retry

# API Gateway cuts an HTTP API request off after 30 seconds. DELETE /me stops after this
# many and asks the caller to repeat it, so a big account never hits that wall mid-batch.
DELETE_TIME_BUDGET_SECONDS = 20
# Small rows (notes, assignments, group memberships) deleted per transaction. Each row also
# changes index entries, and DSQL limits the rows one transaction can change (3,000).
DELETE_ROW_BATCH = 200
# The scheduled upkeep stops after this many seconds and leaves the rest for its next run.
MAINTENANCE_TIME_BUDGET_SECONDS = 20

# At most this many attempts per coach, per kind of action, in this many minutes (429 after).
RATE_LIMIT_MAX = 20
# Higher for exports: a coach may make one sheet per athlete.
RATE_LIMITS = {"export-program": 60, "export-data": 60}
RATE_LIMIT_WINDOW_MINUTES = 60

# ---------- Roster numbers (src/roster.py) ----------
SESSIONS_WINDOW_DAYS = 7        # "sessions in the last 7 days"
MAIN_EXERCISE_DAYS = 56         # main exercise: logged on the most days in this window
PERIOD_DAYS = 28                # trend compares the last 28 days with the 28 before; completion uses 28
INACTIVE_DAYS = 10              # flag "inactive": no lift in this many days, or none ever
DECLINING_PCT = -5.0            # flag "declining": trend at or below this
LOW_COMPLETION_PCT = 80.0       # flag "low_completion": completion below this

# A percentage of 1RM becomes a weight using the best estimate from this many days before the lift.
E1RM_LOOKBACK_DAYS = 90

# PUT /lifts/{id}/results saves in one transaction, so cap the sets it takes.
MAX_RESULTS = 500

# A weight worked out from a percentage of 1RM is rounded to this, by the coach's unit.
LOAD_STEP = {"kg": 2.5, "lb": 5.0}

# ---------- Excel exports ----------
EXPORT_MAX_ATHLETES = 50        # program workbooks in one request
EXPORT_MAX_ROWS = 25_000        # rows of sets in one request, to finish well inside 30 seconds
# Lambda's response limit is 6 MB and the file travels as base64 inside JSON.
EXPORT_MAX_BASE64 = 5_500_000
