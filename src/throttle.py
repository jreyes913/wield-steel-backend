"""Per-coach limits on the routes that can be abused.

Each attempt is one row in workout.request_limit. Rows older than the window are deleted
whenever that coach and action are checked (DSQL has no TTL). Attempts count even when
they fail validation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import RATE_LIMIT_MAX, RATE_LIMIT_WINDOW_MINUTES, RATE_LIMITS
from .db import query
from .responses import HttpError

# (method, route pattern) -> action name.
THROTTLED = {
    ("POST", "/coach-groups"): "coach-group",
    ("POST", "/exports/program"): "export-program",
    ("POST", "/exports/data"): "export-data",
}


def action_for(method: str, pattern: str) -> str | None:
    """The throttle action a request counts against, or None if it isn't limited."""
    return THROTTLED.get((method, pattern))


def check(coach_id: int, action: str) -> None:
    """Record an attempt, or raise 429 if the coach has made too many in the window."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
    query(
        """DELETE FROM workout.request_limit
            WHERE coach_id = :me AND action = :action
              AND created_at < :cutoff""",
        me=coach_id, action=action, cutoff=cutoff,
    )
    [row] = query(
        "SELECT COUNT(*) AS n FROM workout.request_limit WHERE coach_id = :me AND action = :action",
        me=coach_id, action=action,
    )
    if row["n"] >= RATE_LIMITS.get(action, RATE_LIMIT_MAX):
        raise HttpError(429, "Too many attempts. Please try again later.")
    query(
        "INSERT INTO workout.request_limit (coach_id, action, created_at) VALUES (:me, :action, now())",
        me=coach_id, action=action,
    )
