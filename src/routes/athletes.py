"""The coach's athletes: the list, one athlete, the roster, and deleting an athlete.

An athlete is a record that belongs to one coach; they never sign in. Archiving hides one from
the roster and pickers and keeps everything.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timezone

from ..auth import own_athlete
from ..config import DELETE_TIME_BUDGET_SECONDS, MAIN_EXERCISE_DAYS
from ..db import query
from ..deletion import delete_athlete_data
from ..responses import HttpError, respond
from ..roster import athlete_stats, days_ago, recent_bests
from ..rows import display_name, update_row
from ..validation import (
    not_negative, optional, path_id, require_fields, to_bool, to_date, to_int, to_name, to_text,
)

ATHLETE_FIELDS = {
    "first_name": (to_name, True),
    "last_name":  (to_name, False),
    "dob":        (to_date, False),
    "gender":     (to_name, False),
    "height":     (not_negative(to_int), False),
}

# Subset rows as src/roster.py wants them, plus athlete_id.
_STATS_SUBSETS = """
    SELECT l.athlete_id, l.id AS lift_id, l.date, sub.exercise_id, e.name AS exercise_name,
           sub.reps, sub.rir, sub.weight, sub.target_reps
      FROM workout.athlete a
      JOIN workout.lift l ON l.athlete_id = a.id
      JOIN workout.exercise_set s ON s.lift_id = l.id
      JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
      JOIN workout.exercise e ON e.id = sub.exercise_id
"""


def public_athlete(row: dict) -> dict:
    """An athlete as the API returns them."""
    return {
        "id": row["id"],
        "name": display_name(row),
        "first_name": row["first_name"],
        "last_name": row["last_name"],
        "dob": row["dob"],
        "gender": row["gender"],
        "height": row["height"],
        "archived": row["archived_at"] is not None,
    }


def _by_name(athlete: dict) -> tuple:
    return (athlete["name"].lower(), athlete["id"])


def today_of(req) -> date:
    """The coach's date. The browser sends ?today=, since the server's clock is in UTC."""
    server = datetime.now(timezone.utc).date()
    value = req["query"].get("today")
    if not value:
        return server
    today = to_date(value, "today")
    if abs((today - server).days) > 1:
        raise HttpError(400, "today must be within a day of the server's date")
    return today


def list_athletes(req):
    """Every athlete, archived ones included (marked), by name."""
    rows = query(
        """SELECT id, first_name, last_name, username, dob, gender, height, archived_at
             FROM workout.athlete WHERE coach_id = :me""",
        me=req["coach_id"],
    )
    return respond(200, sorted((public_athlete(r) for r in rows), key=_by_name))


def create_athlete(req):
    body = req["body"]
    require_fields(body, "first_name")
    values = {
        column: (convert(body.get(column), column) if required else optional(convert, body.get(column), column))
        for column, (convert, required) in ATHLETE_FIELDS.items()
    }
    [row] = query(
        """INSERT INTO workout.athlete (coach_id, first_name, last_name, dob, gender, height)
           VALUES (:me, :first_name, :last_name, :dob, :gender, :height)
           RETURNING id, first_name, last_name, username, dob, gender, height, archived_at""",
        me=req["coach_id"], **values,
    )
    return respond(201, public_athlete(row))


def get_athlete(req):
    """One athlete with their key numbers and recent bests."""
    athlete = own_athlete(path_id(req), req["coach_id"])
    today = today_of(req)
    [last] = query(
        "SELECT MAX(date) AS last FROM workout.lift WHERE athlete_id = :a AND date <= :today",
        a=athlete["id"], today=today,
    )
    start = days_ago(today, MAIN_EXERCISE_DAYS)
    lift_dates = [r["date"] for r in query(
        "SELECT date FROM workout.lift WHERE athlete_id = :a AND date >= :start AND date <= :today",
        a=athlete["id"], start=start, today=today,
    )]
    rows = query(
        _STATS_SUBSETS + " WHERE a.id = :a AND l.date >= :start AND l.date <= :today",
        a=athlete["id"], start=start, today=today,
    )
    return respond(200, {
        **public_athlete(athlete),
        "stats": athlete_stats(today, last["last"], lift_dates, rows),
        "recent_bests": recent_bests(today, rows),
    })


def update_athlete(req):
    athlete_id = path_id(req)
    me = req["coach_id"]
    own_athlete(athlete_id, me)
    body = dict(req["body"])
    has_archived = "archived" in body
    if has_archived:
        archived = to_bool(body.pop("archived"), "archived")
        # Keep the first date it was archived on if it already is.
        if archived:
            query(
                "UPDATE workout.athlete SET archived_at = COALESCE(archived_at, now()) WHERE id = :id",
                id=athlete_id,
            )
        else:
            query("UPDATE workout.athlete SET archived_at = NULL WHERE id = :id", id=athlete_id)
    if body or not has_archived:
        update_row("athlete", athlete_id, body, ATHLETE_FIELDS)
    return respond(200, public_athlete(own_athlete(athlete_id, me)))


def delete_athlete(req):
    """Delete an athlete and their lifts, notes, assignments and group memberships.

    {confirm: "<the athlete's name>"}. Programs stay. Answers 202 {done: false} when the time
    budget ran out: send the same request again.
    """
    athlete_id = path_id(req)
    athlete = own_athlete(athlete_id, req["coach_id"])
    confirm = to_text(req["body"].get("confirm"), "confirm")
    if " ".join(confirm.split()).lower() != " ".join(display_name(athlete).split()).lower():
        raise HttpError(400, "Type the athlete's name exactly to confirm")
    deadline = time.monotonic() + DELETE_TIME_BUDGET_SECONDS
    if not delete_athlete_data(athlete_id, deadline):
        return respond(202, {"done": False, "message": "Still deleting; send the same request again"})
    return respond(200, {"done": True})


# ---------- Roster ----------

def roster(req):
    """One entry per active athlete, flagged athletes first, from a fixed number of queries."""
    me = req["coach_id"]
    today = today_of(req)
    start = days_ago(today, MAIN_EXERCISE_DAYS)
    athletes = query(
        """SELECT id, first_name, last_name, username, dob, gender, height, archived_at
             FROM workout.athlete WHERE coach_id = :me AND archived_at IS NULL""",
        me=me,
    )
    last = {r["athlete_id"]: r["last"] for r in query(
        """SELECT l.athlete_id, MAX(l.date) AS last FROM workout.athlete a
             JOIN workout.lift l ON l.athlete_id = a.id
            WHERE a.coach_id = :me AND a.archived_at IS NULL AND l.date <= :today
            GROUP BY l.athlete_id""",
        me=me, today=today,
    )}
    lift_dates: dict[int, list] = {}
    for r in query(
        """SELECT l.athlete_id, l.date FROM workout.athlete a
             JOIN workout.lift l ON l.athlete_id = a.id
            WHERE a.coach_id = :me AND a.archived_at IS NULL AND l.date >= :start AND l.date <= :today""",
        me=me, start=start, today=today,
    ):
        lift_dates.setdefault(r["athlete_id"], []).append(r["date"])
    subsets: dict[int, list] = {}
    for r in query(
        _STATS_SUBSETS + """ WHERE a.coach_id = :me AND a.archived_at IS NULL
                               AND l.date >= :start AND l.date <= :today""",
        me=me, start=start, today=today,
    ):
        subsets.setdefault(r["athlete_id"], []).append(r)

    out = [
        {
            "athlete": public_athlete(a),
            "stats": athlete_stats(today, last.get(a["id"]), lift_dates.get(a["id"], []), subsets.get(a["id"], [])),
        }
        for a in athletes
    ]
    out.sort(key=lambda e: (not e["stats"]["flags"], _by_name(e["athlete"])))
    return respond(200, out)
