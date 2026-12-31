"""Scheduled upkeep, run by an EventBridge rule rather than by an API request (see README).

DSQL has no expiry, so this erases undo copies and rate-limit attempts that are past their
time, for every coach, including one who never comes back. The connection it makes also wakes
an idle cluster, which AWS Backup can't back up.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .config import MAINTENANCE_TIME_BUDGET_SECONDS, RATE_LIMIT_WINDOW_MINUTES
from .deletion import delete_in_batches
from .logs import log_event
from .undo import COPY_HOURS

# The `source` of the event the rule sends. An API Gateway event never has a top-level
# `source`, so a request from outside can't start this.
EVENT_SOURCE = "wield-steel.maintenance"


def run() -> dict:
    """Erase what has expired. Safe to repeat; whatever doesn't fit is left for the next run."""
    now = datetime.now(timezone.utc)
    deadline = time.monotonic() + MAINTENANCE_TIME_BUDGET_SECONDS
    done = True
    for table, column, age in (
        ("deleted_item", "deleted_at", timedelta(hours=COPY_HOURS)),
        ("request_limit", "created_at", timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)),
        ("rate_limit", "created_at", timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)),  # until dropped
    ):
        done = delete_in_batches(
            f"SELECT id FROM workout.{table} WHERE {column} < :cutoff",
            f"DELETE FROM workout.{table} WHERE id = :id",
            deadline, cutoff=now - age,
        ) and done
    log_event("maintenance", done=done)
    return {"done": done}
