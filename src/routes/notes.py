"""The coach's private notes about an athlete, optionally attached to one of their lifts."""

from __future__ import annotations

from ..auth import own_athlete, own_lift, own_note
from ..db import Tx, query, transaction
from ..responses import HttpError, respond
from ..undo import rows_of, save_copy
from ..validation import optional, path_id, require_fields, to_int, to_name

MAX_NOTE = 4000

_NOTES = """
    SELECT n.id, n.athlete_id, n.lift_id, l.date AS lift_date, n.body, n.created_at, n.updated_at
      FROM workout.athlete_note n
      LEFT JOIN workout.lift l ON l.id = n.lift_id
"""


def _note(note_id: int) -> dict:
    return query(_NOTES + " WHERE n.id = :id", id=note_id)[0]


def athlete_notes(athlete_id: int) -> list[dict]:
    """Newest first."""
    return query(_NOTES + " WHERE n.athlete_id = :a ORDER BY n.created_at DESC, n.id DESC", a=athlete_id)


def list_notes(req):
    athlete_id = path_id(req)
    own_athlete(athlete_id, req["coach_id"])
    return respond(200, athlete_notes(athlete_id))


def create_note(req):
    athlete_id = path_id(req)
    me = req["coach_id"]
    own_athlete(athlete_id, me)
    body = req["body"]
    require_fields(body, "body")
    text = to_name(body["body"], "body", MAX_NOTE)
    lift_id = optional(to_int, body.get("lift_id"), "lift_id")
    if lift_id is not None and own_lift(lift_id, me)["athlete_id"] != athlete_id:
        raise HttpError(404, "Lift not found")
    [row] = query(
        """INSERT INTO workout.athlete_note (coach_id, athlete_id, lift_id, body, created_at, updated_at)
           VALUES (:me, :a, :lift, :body, now(), now()) RETURNING id""",
        me=me, a=athlete_id, lift=lift_id, body=text,
    )
    return respond(201, _note(row["id"]))


def update_note(req):
    note_id = path_id(req)
    own_note(note_id, req["coach_id"])
    require_fields(req["body"], "body")
    query(
        "UPDATE workout.athlete_note SET body = :body, updated_at = now() WHERE id = :id",
        body=to_name(req["body"]["body"], "body", MAX_NOTE), id=note_id,
    )
    return respond(200, _note(note_id))


def delete_note(req):
    note_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        note = own_note(note_id, me, tx)
        rows = {"athlete_note": rows_of(tx, "athlete_note", "id", note_id)}
        undo_id = save_copy(tx, me, "note", rows, note["athlete_id"])
        tx.query("DELETE FROM workout.athlete_note WHERE id = :id", id=note_id)
        return undo_id

    return respond(200, {"deleted": note_id, "undo_id": transaction(work)})
