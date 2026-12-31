"""POST /undo/{undo_id}: put back something just deleted (see src/undo.py)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from ..auth import (
    own_athlete, own_lift, own_program, own_program_day, own_program_set, own_set,
)
from ..db import Tx, transaction
from ..responses import HttpError, respond
from ..undo import COPY_HOURS, insert_rows
from .groups import MAX_GROUPS, name_taken

NOTHING = "There's nothing to restore. It may have been restored already."


def _parent(check, row_id: int, me: int, tx: Tx, message: str) -> None:
    """The thing it has to go back into must still be there, and be the coach's."""
    try:
        check(row_id, me, tx)
    except HttpError:
        raise HttpError(409, message)


def _mine(tx: Tx, me: int) -> set[int]:
    return {r["id"] for r in tx.query("SELECT id FROM workout.athlete WHERE coach_id = :me", me=me)}


def _prepare(tx: Tx, me: int, kind: str, rows: dict) -> None:
    """Check the rows can go back, and drop the links to things that have since gone."""
    if kind == "sets":
        _parent(own_lift, rows["exercise_set"][0]["lift_id"], me, tx,
                "The session these sets were in has since been deleted, so they can't be restored.")
    elif kind == "subset":
        _parent(own_set, rows["exercise_subset"][0]["exercise_set_id"], me, tx,
                "The set this exercise was in has since been deleted, so it can't be restored.")
    elif kind == "lift":
        _parent(own_athlete, rows["lift"][0]["athlete_id"], me, tx,
                "This athlete has since been deleted, so the session can't be restored.")
    elif kind == "note":
        [note] = rows["athlete_note"]
        _parent(own_athlete, note["athlete_id"], me, tx,
                "This athlete has since been deleted, so the note can't be restored.")
        # A note outlives its session, as a general note about the athlete.
        if note["lift_id"] is not None and not tx.query(
                "SELECT 1 AS ok FROM workout.lift WHERE id = :id", id=note["lift_id"]):
            note["lift_id"] = None
    elif kind == "program":
        mine = _mine(tx, me)
        rows["program_assignment"] = [r for r in rows["program_assignment"] if r["athlete_id"] in mine]
    elif kind == "program_day":
        _parent(own_program, rows["program_lift"][0]["program_id"], me, tx,
                "The program this day was in has since been deleted, so it can't be restored.")
    elif kind == "program_sets":
        _parent(own_program_day, rows["program_exercise_set"][0]["program_lift_id"], me, tx,
                "The day these sets were in has since been deleted, so they can't be restored.")
    elif kind == "program_subset":
        _parent(own_program_set, rows["program_exercise_subset"][0]["program_exercise_set_id"], me, tx,
                "The set this exercise was in has since been deleted, so it can't be restored.")
    elif kind == "group":
        [group] = rows["coach_group"]
        if name_taken(tx, me, group["name"]):
            raise HttpError(409, f"You have another group called {group['name']} now. "
                                 "Rename that one, then try again.")
        if tx.query("SELECT COUNT(*) AS n FROM workout.coach_group WHERE coach_id = :me", me=me)[0]["n"] >= MAX_GROUPS:
            raise HttpError(409, f"You already have {MAX_GROUPS} groups, the most allowed. "
                                 "Delete one, then try again.")
        mine = _mine(tx, me)
        rows["coach_group_member"] = [r for r in rows["coach_group_member"] if r["athlete_id"] in mine]
    else:
        raise HttpError(404, NOTHING)


def _as_time(value) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def undo(req):
    me = req["coach_id"]
    try:
        undo_id = str(uuid.UUID(req["params"]["undo_id"]))
    except ValueError:
        raise HttpError(404, NOTHING)

    def work(tx: Tx):
        found = tx.query(
            "SELECT kind, data, deleted_at FROM workout.deleted_item WHERE id = :id AND coach_id = :me",
            id=undo_id, me=me,
        )
        if not found:
            raise HttpError(404, NOTHING)
        kind = found[0]["kind"]
        if _as_time(found[0]["deleted_at"]) < datetime.now(timezone.utc) - timedelta(hours=COPY_HOURS):
            raise HttpError(409, f"This was deleted more than {COPY_HOURS} hours ago, so it can't be restored.")
        data = json.loads(found[0]["data"])
        rows = data["rows"]
        _prepare(tx, me, kind, rows)
        insert_rows(tx, rows)
        # Notes that lost their link when the session was deleted get it back.
        for note_id in data.get("note_ids", []):
            tx.query(
                """UPDATE workout.athlete_note SET lift_id = :lift
                    WHERE id = :id AND coach_id = :me AND lift_id IS NULL""",
                lift=rows["lift"][0]["id"], id=note_id, me=me,
            )
        tx.query("DELETE FROM workout.deleted_item WHERE id = :id", id=undo_id)
        return {"restored": kind, "rows": {table: len(found) for table, found in rows.items()}}

    return respond(200, transaction(work))
