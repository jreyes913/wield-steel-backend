"""Deleting an athlete in small transactions, so DSQL's per-transaction row limit is never hit."""

from __future__ import annotations

import time

from .cascade import delete_lift_tree
from .config import DELETE_ROW_BATCH
from .db import query, transaction


def delete_in_batches(select_sql: str, delete_sql: str, deadline: float, **params) -> bool:
    """Delete the rows select_sql finds, one transaction per DELETE_ROW_BATCH of them.

    delete_sql takes the selected columns as named parameters. False if time ran out.
    """
    rows = query(select_sql, **params)
    for i in range(0, len(rows), DELETE_ROW_BATCH):
        if time.monotonic() > deadline:
            return False
        batch = rows[i:i + DELETE_ROW_BATCH]
        transaction(lambda tx, batch=batch: [tx.query(delete_sql, **row) for row in batch])
    return True


def delete_athlete_data(athlete_id: int, deadline: float) -> bool:
    """Delete an athlete's notes, lifts, assignments, group memberships and record.

    Programs are kept. True when everything is gone. Safe to repeat: every step starts from
    what is still there and the athlete row goes last. The caller checks ownership first.
    """
    if not delete_in_batches(
        "SELECT id FROM workout.athlete_note WHERE athlete_id = :a",
        "DELETE FROM workout.athlete_note WHERE id = :id",
        deadline, a=athlete_id,
    ):
        return False
    for lift in query("SELECT id FROM workout.lift WHERE athlete_id = :a", a=athlete_id):
        if time.monotonic() > deadline:
            return False
        transaction(lambda tx, lift_id=lift["id"]: delete_lift_tree(tx, lift_id))
    if not delete_in_batches(
        "SELECT program_id, athlete_id FROM workout.program_assignment WHERE athlete_id = :a",
        "DELETE FROM workout.program_assignment WHERE program_id = :program_id AND athlete_id = :athlete_id",
        deadline, a=athlete_id,
    ):
        return False
    if not delete_in_batches(
        "SELECT group_id, athlete_id FROM workout.coach_group_member WHERE athlete_id = :a",
        "DELETE FROM workout.coach_group_member WHERE group_id = :group_id AND athlete_id = :athlete_id",
        deadline, a=athlete_id,
    ):
        return False
    if time.monotonic() > deadline:
        return False
    query("DELETE FROM workout.athlete WHERE id = :a", a=athlete_id)
    return True
