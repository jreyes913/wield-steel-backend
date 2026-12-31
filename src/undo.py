"""Short-lived copies of what a coach deletes, so that it can be restored.

A delete route reads the rows it is about to remove and saves them here, in the same
transaction, so there is never a delete without its copy. POST /undo/{id} puts the rows back
with their original ids. A copy can be used once, for COPY_HOURS. DSQL has no automatic
expiry, so older ones are refused and are erased when that coach's next copy is saved.

Athletes and accounts are never copied: deleting them is permanent (see deletion.py, which
also erases the copies that hold their data).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from .db import Tx
from .responses import HttpError, json_default

COPY_HOURS = 24
# DSQL's largest text value is 1 MiB. Far above any real program or session.
MAX_COPY_CHARS = 1_000_000
TOO_LARGE = "That's too much to delete at once. Delete part of it first, then try again."

# The tables a copy can hold, parents before children: the order rows go back in.
TABLES = (
    "lift", "exercise_set", "exercise_subset",
    "program", "program_lift", "program_exercise_set", "program_exercise_subset", "program_assignment",
    "coach_group", "coach_group_member",
    "athlete_note",
)


def rows_of(tx: Tx, table: str, column: str, value: int) -> list[dict]:
    """Every column of the rows that are about to be deleted. Names come from this package only."""
    return tx.query(f"SELECT * FROM workout.{table} WHERE {column} = :value", value=value)


def set_rows(tx: Tx, set_ids: list[int]) -> dict:
    """Sets of a lift, with their exercises."""
    rows = {"exercise_set": [], "exercise_subset": []}
    for set_id in set_ids:
        rows["exercise_set"] += rows_of(tx, "exercise_set", "id", set_id)
        rows["exercise_subset"] += rows_of(tx, "exercise_subset", "exercise_set_id", set_id)
    return rows


def program_set_rows(tx: Tx, set_ids: list[int]) -> dict:
    rows = {"program_exercise_set": [], "program_exercise_subset": []}
    for set_id in set_ids:
        rows["program_exercise_set"] += rows_of(tx, "program_exercise_set", "id", set_id)
        rows["program_exercise_subset"] += rows_of(
            tx, "program_exercise_subset", "program_exercise_set_id", set_id)
    return rows


# Whole sessions, days and programs are read with one query per table, not one per set,
# which on a very large one would take much of the request's 30 seconds.

def lift_rows(tx: Tx, lift_id: int) -> tuple[dict, list[int]]:
    """A session's rows, and the ids of the notes on it (they stay, but lose the link)."""
    lift = rows_of(tx, "lift", "id", lift_id)
    for row in lift:
        row.pop("body_weight", None)  # unused and due to be dropped; a copy mustn't need it
    rows = {
        "lift": lift,
        "exercise_set": rows_of(tx, "exercise_set", "lift_id", lift_id),
        "exercise_subset": tx.query(
            """SELECT sub.* FROM workout.exercise_subset sub
                 JOIN workout.exercise_set s ON s.id = sub.exercise_set_id
                WHERE s.lift_id = :value""",
            value=lift_id),
    }
    notes = [r["id"] for r in rows_of(tx, "athlete_note", "lift_id", lift_id)]
    return rows, notes


def day_rows(tx: Tx, day_id: int) -> dict:
    return {
        "program_lift": rows_of(tx, "program_lift", "id", day_id),
        "program_exercise_set": rows_of(tx, "program_exercise_set", "program_lift_id", day_id),
        "program_exercise_subset": tx.query(
            """SELECT sub.* FROM workout.program_exercise_subset sub
                 JOIN workout.program_exercise_set s ON s.id = sub.program_exercise_set_id
                WHERE s.program_lift_id = :value""",
            value=day_id),
    }


def program_rows(tx: Tx, program_id: int) -> dict:
    return {
        "program": rows_of(tx, "program", "id", program_id),
        "program_lift": rows_of(tx, "program_lift", "program_id", program_id),
        "program_exercise_set": tx.query(
            """SELECT s.* FROM workout.program_exercise_set s
                 JOIN workout.program_lift d ON d.id = s.program_lift_id
                WHERE d.program_id = :value""",
            value=program_id),
        "program_exercise_subset": tx.query(
            """SELECT sub.* FROM workout.program_exercise_subset sub
                 JOIN workout.program_exercise_set s ON s.id = sub.program_exercise_set_id
                 JOIN workout.program_lift d ON d.id = s.program_lift_id
                WHERE d.program_id = :value""",
            value=program_id),
        "program_assignment": rows_of(tx, "program_assignment", "program_id", program_id),
    }


def save_copy(tx: Tx, coach_id: int, kind: str, rows: dict, athlete_id: int | None = None,
              **extra) -> str:
    """Keep what is being deleted. Returns the id to restore it with."""
    data = json.dumps({"rows": rows, **extra}, default=json_default)
    if len(data) > MAX_COPY_CHARS:
        raise HttpError(409, TOO_LARGE)
    now = datetime.now(timezone.utc)
    tx.query(
        "DELETE FROM workout.deleted_item WHERE coach_id = :me AND deleted_at < :cutoff",
        me=coach_id, cutoff=now - timedelta(hours=COPY_HOURS),
    )
    undo_id = str(uuid.uuid4())
    tx.query(
        """INSERT INTO workout.deleted_item (id, coach_id, athlete_id, kind, data, deleted_at)
           VALUES (:id, :me, :athlete, :kind, :data, :now)""",
        id=undo_id, me=coach_id, athlete=athlete_id, kind=kind, data=data, now=now,
    )
    return undo_id


def insert_rows(tx: Tx, rows: dict) -> None:
    """Put copied rows back exactly as they were, ids included."""
    for table in TABLES:
        for row in rows.get(table, []):
            columns = ", ".join(row)
            values = ", ".join(f":{column}" for column in row)
            tx.query(f"INSERT INTO workout.{table} ({columns}) VALUES ({values})", **row)
