"""Who is calling, and do they own this?

API Gateway's JWT authorizer has already verified the Cognito token before this code runs;
we just read the verified claims it passes along.

A coach signs in (workout.coach). An athlete is a record that belongs to one coach
(workout.athlete.coach_id) and never signs in. Every helper below filters on the calling
coach's id, so anything that isn't theirs returns 404 and other people's ids aren't revealed.

Signing in never creates a coach: people with a Cognito login but no coach row get 403.
Coaches are added by hand (see README).
"""

from __future__ import annotations

import time

from .db import Tx, query, runner
from .responses import HttpError

NOT_A_COACH = "This account isn't set up as a coach"

# sub -> (coach id, time to look it up again). Short, so a container that still holds the
# id of a deleted coach stops writing for them within a minute.
_coach_cache: dict[str, tuple[int, float]] = {}
COACH_CACHE_SECONDS = 60


def claims_from_event(event: dict) -> dict:
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims")
    )
    if not claims or not claims.get("sub"):
        # Only reachable if someone bypasses API Gateway.
        raise HttpError(401, "Not signed in")
    return claims


def current_coach_id(claims: dict) -> int:
    """The caller's coach id. 403 if this sign-in isn't a coach; nothing is ever created."""
    sub = claims["sub"]
    hit = _coach_cache.get(sub)
    if hit and hit[1] > time.monotonic():
        return hit[0]

    rows = query("SELECT id FROM workout.coach WHERE cognito_sub = :sub", sub=sub)
    if not rows:
        raise HttpError(403, NOT_A_COACH)

    _coach_cache[sub] = (rows[0]["id"], time.monotonic() + COACH_CACHE_SECONDS)
    return rows[0]["id"]


def forget_coach(sub: str) -> None:
    """Drop the cached coach id for a Cognito user (used when an account is deleted)."""
    _coach_cache.pop(sub, None)


def _owned(sql: str, row_id: int, me: int, label: str, db: Tx | None) -> dict:
    rows = runner(db)(sql, id=row_id, me=me)
    if not rows:
        raise HttpError(404, f"{label} not found")
    return rows[0]


def own_athlete(athlete_id: int, me: int, db: Tx | None = None) -> dict:
    """One of my athletes (archived ones included). Never returns cognito_sub."""
    return _owned(
        """SELECT id, first_name, last_name, username, dob, gender, height, archived_at
             FROM workout.athlete WHERE id = :id AND coach_id = :me""",
        athlete_id, me, "Athlete", db,
    )


def own_lift(lift_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        """SELECT l.* FROM workout.lift l
             JOIN workout.athlete a ON a.id = l.athlete_id
            WHERE l.id = :id AND a.coach_id = :me""",
        lift_id, me, "Lift", db,
    )


def own_set(set_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        """SELECT s.* FROM workout.exercise_set s
             JOIN workout.lift l ON l.id = s.lift_id
             JOIN workout.athlete a ON a.id = l.athlete_id
            WHERE s.id = :id AND a.coach_id = :me""",
        set_id, me, "Set", db,
    )


def own_subset(subset_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        """SELECT sub.* FROM workout.exercise_subset sub
             JOIN workout.exercise_set s ON s.id = sub.exercise_set_id
             JOIN workout.lift l ON l.id = s.lift_id
             JOIN workout.athlete a ON a.id = l.athlete_id
            WHERE sub.id = :id AND a.coach_id = :me""",
        subset_id, me, "Subset", db,
    )


def own_program(program_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        """SELECT id, name, start_date, end_date FROM workout.program
            WHERE id = :id AND coach_id = :me""",
        program_id, me, "Program", db,
    )


def own_program_day(day_id: int, me: int, db: Tx | None = None) -> dict:
    """A day of one of my programs, with the program's name as program_name."""
    return _owned(
        """SELECT pl.id, pl.program_id, pl.name, p.name AS program_name
             FROM workout.program_lift pl
             JOIN workout.program p ON p.id = pl.program_id
            WHERE pl.id = :id AND p.coach_id = :me""",
        day_id, me, "Program day", db,
    )


def own_program_set(set_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        """SELECT ps.* FROM workout.program_exercise_set ps
             JOIN workout.program_lift pl ON pl.id = ps.program_lift_id
             JOIN workout.program p ON p.id = pl.program_id
            WHERE ps.id = :id AND p.coach_id = :me""",
        set_id, me, "Program set", db,
    )


def own_program_subset(subset_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        """SELECT pss.* FROM workout.program_exercise_subset pss
             JOIN workout.program_exercise_set ps ON ps.id = pss.program_exercise_set_id
             JOIN workout.program_lift pl ON pl.id = ps.program_lift_id
             JOIN workout.program p ON p.id = pl.program_id
            WHERE pss.id = :id AND p.coach_id = :me""",
        subset_id, me, "Program subset", db,
    )


def own_note(note_id: int, me: int, db: Tx | None = None) -> dict:
    return _owned(
        "SELECT * FROM workout.athlete_note WHERE id = :id AND coach_id = :me",
        note_id, me, "Note", db,
    )
