"""Exports (the coach's everything, or one athlete) and deleting the coach's account."""

from __future__ import annotations

import time

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ..auth import forget_coach, own_athlete
from ..cascade import delete_program_tree
from ..config import AWS_REGION, COGNITO_USER_POOL_ID, DELETE_TIME_BUDGET_SECONDS
from ..db import Tx, query, transaction
from ..deletion import delete_athlete_data, delete_copies
from ..responses import HttpError, respond
from ..rows import display_name
from ..validation import path_id, to_text
from .athletes import public_athlete
from .groups import coach_groups
from .notes import athlete_notes

_cognito = boto3.client("cognito-idp", region_name=AWS_REGION)


# ---------- Export ----------

def _export_lifts(athlete_id: int) -> list[dict]:
    """All of an athlete's lifts with sets and subsets nested, using one query."""
    rows = query(
        """SELECT l.id AS lift_id, l.date, l.body_weight_decimal AS body_weight, l.program_name, l.program_day_name,
                  s.id AS set_id, s.position AS set_position,
                  sub.id AS subset_id, sub.position AS subset_position,
                  sub.reps, sub.rir, sub.weight,
                  sub.target_reps, sub.target_rir, sub.target_weight, e.name AS exercise_name
             FROM workout.lift l
             LEFT JOIN workout.exercise_set s ON s.lift_id = l.id
             LEFT JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
             LEFT JOIN workout.exercise e ON e.id = sub.exercise_id
            WHERE l.athlete_id = :a
            ORDER BY l.date DESC, l.id DESC, s.position, s.id, sub.position, sub.id""",
        a=athlete_id,
    )
    lifts: dict[int, dict] = {}
    sets: dict[int, dict] = {}
    for r in rows:
        lift = lifts.setdefault(r["lift_id"], {
            **{k: r[k] for k in ("date", "body_weight", "program_name", "program_day_name")},
            "id": r["lift_id"], "sets": [],
        })
        if r["set_id"] is None:
            continue
        if r["set_id"] not in sets:
            sets[r["set_id"]] = {"id": r["set_id"], "position": r["set_position"], "subsets": []}
            lift["sets"].append(sets[r["set_id"]])
        if r["subset_id"] is not None:
            sets[r["set_id"]]["subsets"].append({
                "id": r["subset_id"], "position": r["subset_position"], "exercise": r["exercise_name"],
                **{k: r[k] for k in ("reps", "rir", "weight", "target_reps", "target_rir", "target_weight")},
            })
    return list(lifts.values())


def _export_programs(me: int) -> list[dict]:
    """All the coach's programs with days, sets and subsets nested, and who has each."""
    rows = query(
        """SELECT p.id AS program_id, p.name AS program_name, p.start_date, p.end_date,
                  pl.id AS day_id, pl.name AS day_name,
                  ps.id AS set_id, ps.position AS set_position,
                  pss.id AS subset_id, pss.position AS subset_position,
                  pss.reps, pss.rir, pss.weight, pss.percent_1rm, e.name AS exercise_name
             FROM workout.program p
             LEFT JOIN workout.program_lift pl ON pl.program_id = p.id
             LEFT JOIN workout.program_exercise_set ps ON ps.program_lift_id = pl.id
             LEFT JOIN workout.program_exercise_subset pss ON pss.program_exercise_set_id = ps.id
             LEFT JOIN workout.exercise e ON e.id = pss.exercise_id
            WHERE p.coach_id = :me
            ORDER BY p.id DESC, pl.id, ps.position, ps.id, pss.position, pss.id""",
        me=me,
    )
    programs: dict[int, dict] = {}
    days: dict[int, dict] = {}
    sets: dict[int, dict] = {}
    for r in rows:
        program = programs.setdefault(r["program_id"], {
            "id": r["program_id"], "name": r["program_name"],
            "start_date": r["start_date"], "end_date": r["end_date"], "days": [],
        })
        if r["day_id"] is None:
            continue
        if r["day_id"] not in days:
            days[r["day_id"]] = {"id": r["day_id"], "name": r["day_name"], "sets": []}
            program["days"].append(days[r["day_id"]])
        if r["set_id"] is None:
            continue
        if r["set_id"] not in sets:
            sets[r["set_id"]] = {"id": r["set_id"], "position": r["set_position"], "subsets": []}
            days[r["day_id"]]["sets"].append(sets[r["set_id"]])
        if r["subset_id"] is not None:
            sets[r["set_id"]]["subsets"].append({
                "id": r["subset_id"], "position": r["subset_position"], "exercise": r["exercise_name"],
                **{k: r[k] for k in ("reps", "rir", "weight", "percent_1rm")},
            })
    return list(programs.values())


def _athlete_document(row: dict) -> dict:
    """One athlete's profile, lifts and the coach's notes about them."""
    profile = public_athlete(row)
    profile.pop("id")
    return {
        "profile": profile,
        "lifts": _export_lifts(row["id"]),
        "notes": [
            {k: n[k] for k in ("lift_date", "body", "created_at", "updated_at")}
            for n in athlete_notes(row["id"])
        ],
    }


def export_athlete(req):
    """Everything held about one athlete, for when they ask to see it."""
    row = own_athlete(path_id(req), req["coach_id"])
    programs = query(
        """SELECT p.name, pa.assigned_at FROM workout.program_assignment pa
             JOIN workout.program p ON p.id = pa.program_id
            WHERE pa.athlete_id = :a AND p.coach_id = :me ORDER BY p.id""",
        a=row["id"], me=req["coach_id"],
    )
    groups = [g["name"] for g in coach_groups(req["coach_id"]) if row["id"] in g["athlete_ids"]]
    return respond(200, {**_athlete_document(row), "assigned_programs": programs, "groups": groups})


def export_me(req):
    """Everything the coach holds. Never includes cognito_sub."""
    me = req["coach_id"]
    [coach] = query("SELECT first_name, last_name, weight_unit FROM workout.coach WHERE id = :me", me=me)
    athletes = query(
        """SELECT id, first_name, last_name, dob, gender, height, archived_at
             FROM workout.athlete WHERE coach_id = :me ORDER BY id""",
        me=me,
    )
    names = {a["id"]: display_name(a) for a in athletes}
    assigned: dict[int, list[str]] = {}
    for r in query("SELECT program_id, athlete_id FROM workout.program_assignment WHERE coach_id = :me", me=me):
        assigned.setdefault(r["program_id"], []).append(names.get(r["athlete_id"], ""))
    return respond(200, {
        "coach": coach,
        "athletes": [_athlete_document(a) for a in athletes],
        "programs": [{**p, "assigned_to": sorted(assigned.get(p["id"], []))} for p in _export_programs(me)],
        "groups": [
            {"name": g["name"], "athletes": sorted(names[a] for a in g["athlete_ids"] if a in names)}
            for g in coach_groups(me)
        ],
    })


# ---------- Delete ----------

def _delete_in_batches(me: int, deadline: float) -> bool:
    """Delete the coach's data, one small transaction at a time. True when nothing is left.

    Safe to repeat: every step starts from what is still in the database, and the coach row
    goes last, so a stopped run can simply be started again.
    """
    for athlete in query("SELECT id FROM workout.athlete WHERE coach_id = :me", me=me):
        if time.monotonic() > deadline or not delete_athlete_data(athlete["id"], deadline):
            return False
    for program in query("SELECT id FROM workout.program WHERE coach_id = :me", me=me):
        if time.monotonic() > deadline:
            return False
        transaction(lambda tx, program_id=program["id"]: delete_program_tree(tx, program_id))
    # One transaction per group, since a group can list many athletes.
    for group in query("SELECT id FROM workout.coach_group WHERE coach_id = :me", me=me):
        if time.monotonic() > deadline:
            return False

        def drop_group(tx: Tx, group_id=group["id"]):
            tx.query("DELETE FROM workout.coach_group_member WHERE group_id = :g", g=group_id)
            tx.query("DELETE FROM workout.coach_group WHERE id = :g", g=group_id)

        transaction(drop_group)

    if not delete_copies("coach_id", me, deadline):
        return False
    if time.monotonic() > deadline:
        return False
    # The attempt log (at most a few dozen rows, since old ones are purged on read).
    query("DELETE FROM workout.request_limit WHERE coach_id = :me", me=me)
    query("DELETE FROM workout.unit_conversion WHERE coach_id = :me", me=me)
    query("DELETE FROM workout.coach WHERE id = :me", me=me)
    return True


def _delete_cognito_user(claims: dict) -> None:
    """Remove the sign-in. Already gone counts as done, so a repeat call is harmless."""
    try:
        _cognito.admin_delete_user(
            UserPoolId=COGNITO_USER_POOL_ID,
            Username=claims.get("username") or claims.get("cognito:username") or claims["sub"],
        )
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "UserNotFoundException":
            return
        raise


def delete_me(req):
    """{confirm: "DELETE"}: delete every athlete, program and group, then the coach and sign-in.

    Answers 202 when it needs calling again to finish.
    """
    me = req["coach_id"]
    claims = req["claims"]
    if to_text(req["body"].get("confirm"), "confirm") != "DELETE":
        raise HttpError(400, "Type DELETE to confirm")

    deadline = time.monotonic() + DELETE_TIME_BUDGET_SECONDS
    if not _delete_in_batches(me, deadline):
        return respond(202, {"done": False, "message": "Still deleting; send the same request again"})

    forget_coach(claims["sub"])
    try:
        _delete_cognito_user(claims)
    except (ClientError, BotoCoreError):
        raise HttpError(
            502,
            "Your data has been deleted, but we couldn't remove your sign-in. "
            "Please contact support to finish closing your account.",
        )
    return respond(200, {"done": True})
