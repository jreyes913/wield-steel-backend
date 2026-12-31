"""Logged workouts: an athlete's lifts, their sets and subsets, planned sets and results.

A subset has two groups of values. reps, rir and weight are what was performed. target_reps,
target_rir and target_weight are what was planned, copied from a program day when it was
applied; later changes to the program never touch them.
"""

from __future__ import annotations

from datetime import timedelta

from ..auth import own_athlete, own_lift, own_program_day, own_set, own_subset
from ..cascade import delete_lift_tree, delete_set_tree
from ..config import E1RM_LOOKBACK_DAYS, MAX_RESULTS
from ..db import Tx, query, transaction
from ..responses import HttpError, respond
from ..roster import as_date, best_e1rm
from ..rows import assert_exists, display_name, public_lift, update_row
from ..undo import lift_rows, rows_of, save_copy, set_rows
from ..validation import (
    not_negative, optional, path_id, require_fields, to_date, to_float, to_int, to_set_ids,
    validate_subsets,
)

SUBSET_FIELDS = {
    "exercise_id": (to_int, True),
    "position":    (to_int, True),
    "reps":        (to_int, False),
    "rir":         (to_int, False),
    "weight":      (to_float, False),
}

BODY_WEIGHT = not_negative(to_float)

RESULT_FIELDS = {
    "reps":   not_negative(to_int),
    "rir":    not_negative(to_int),
    "weight": not_negative(to_float),
}


def _previous_sets(lift: dict, exercise_id: int) -> dict | None:
    """The athlete's performed sets of one exercise in their most recent earlier lift with it."""
    found = query(
        """SELECT l.id, l.date FROM workout.lift l
             JOIN workout.exercise_set s ON s.lift_id = l.id
             JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
            WHERE l.athlete_id = :a AND sub.exercise_id = :ex AND sub.reps IS NOT NULL
              AND (l.date < :date OR (l.date = :date AND l.id < :id))
            ORDER BY l.date DESC, l.id DESC
            LIMIT 1""",
        a=lift["athlete_id"], ex=exercise_id, date=lift["date"], id=lift["id"],
    )
    if not found:
        return None
    sets = query(
        """SELECT sub.reps, sub.rir, sub.weight FROM workout.exercise_set s
             JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
            WHERE s.lift_id = :id AND sub.exercise_id = :ex AND sub.reps IS NOT NULL
            ORDER BY s.position, s.id, sub.position, sub.id""",
        id=found[0]["id"], ex=exercise_id,
    )
    return {"exercise_id": exercise_id, "lift_id": found[0]["id"], "date": found[0]["date"], "sets": sets}


def lift_sets(lift_id: int) -> list[dict]:
    """A lift's sets and subsets nested, in position order."""
    rows = query(
        """SELECT s.id AS set_id, s.position AS set_position,
                  sub.id AS subset_id, sub.position AS subset_position,
                  sub.reps, sub.rir, sub.weight,
                  sub.target_reps, sub.target_rir, sub.target_weight,
                  e.id AS exercise_id, e.name AS exercise_name
             FROM workout.exercise_set s
             LEFT JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
             LEFT JOIN workout.exercise e ON e.id = sub.exercise_id
            WHERE s.lift_id = :id
            ORDER BY s.position, s.id, sub.position, sub.id""",
        id=lift_id,
    )
    sets: dict[int, dict] = {}
    for r in rows:
        s = sets.setdefault(
            r["set_id"], {"id": r["set_id"], "position": r["set_position"], "subsets": []}
        )
        if r["subset_id"] is not None:
            s["subsets"].append({
                "id": r["subset_id"],
                "position": r["subset_position"],
                "exercise": {"id": r["exercise_id"], "name": r["exercise_name"]},
                **{k: r[k] for k in ("reps", "rir", "weight", "target_reps", "target_rir", "target_weight")},
            })
    return list(sets.values())


def _lift_detail(lift: dict, me: int) -> dict:
    """A lift with its sets, who it belongs to, and what they did last time."""
    sets = lift_sets(lift["id"])
    exercises = dict.fromkeys(sub["exercise"]["id"] for s in sets for sub in s["subsets"])
    previous = [p for p in (_previous_sets(lift, ex) for ex in exercises) if p]
    athlete = own_athlete(lift["athlete_id"], me)
    return {
        **public_lift(lift),
        "athlete": {"id": athlete["id"], "name": display_name(athlete)},
        "sets": sets,
        "previous": previous,
    }


# ---------- Lifts ----------

def list_athlete_lifts(req):
    athlete_id = path_id(req)
    own_athlete(athlete_id, req["coach_id"])
    rows = query(
        "SELECT * FROM workout.lift WHERE athlete_id = :a ORDER BY date DESC, id DESC",
        a=athlete_id,
    )
    return respond(200, [public_lift(r) for r in rows])


def create_lift(req):
    """Log a session: {date, body_weight?, program_day_id?}.

    With program_day_id the day is applied in the same transaction, so a failure leaves
    no empty lift behind.
    """
    athlete_id = path_id(req)
    me = req["coach_id"]
    own_athlete(athlete_id, me)
    body = req["body"]
    require_fields(body, "date")
    lift_date = to_date(body["date"])
    body_weight = optional(BODY_WEIGHT, body.get("body_weight"), "body_weight")
    day_id = optional(to_int, body.get("program_day_id"), "program_day_id")

    def work(tx: Tx):
        [row] = tx.query(
            """INSERT INTO workout.lift (date, athlete_id, body_weight_decimal)
               VALUES (:date, :a, :bw) RETURNING *""",
            date=lift_date, a=athlete_id, bw=body_weight,
        )
        if day_id is None:
            return public_lift(row)
        return public_lift(_apply(tx, row, day_id, me))

    return respond(201, transaction(work))


def get_lift(req):
    me = req["coach_id"]
    return respond(200, _lift_detail(own_lift(path_id(req), me), me))


def update_lift(req):
    lift_id = path_id(req)
    own_lift(lift_id, req["coach_id"])
    body = dict(req["body"])
    if "body_weight" in body:  # checked under the API's name, stored in the newer column
        body["body_weight_decimal"] = optional(BODY_WEIGHT, body.pop("body_weight"), "body_weight")
    row = update_row("lift", lift_id, body, {
        "date":                (to_date, True),
        "body_weight_decimal": (to_float, False),
    })
    return respond(200, public_lift(row))


def delete_lift(req):
    lift_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        lift = own_lift(lift_id, me, tx)
        rows, note_ids = lift_rows(tx, lift_id)
        undo_id = save_copy(tx, me, "lift", rows, lift["athlete_id"], note_ids=note_ids)
        delete_lift_tree(tx, lift_id)
        return undo_id

    return respond(200, {"deleted": lift_id, "undo_id": transaction(work)})


# ---------- Sets and subsets in a lift ----------

def _insert_subset(tx: Tx, set_id: int, sub: dict) -> dict:
    exercise_id = to_int(sub["exercise_id"], "exercise_id")
    assert_exists("exercise", exercise_id, tx)
    return tx.query(
        """INSERT INTO workout.exercise_subset
             (exercise_set_id, exercise_id, position, reps, rir, weight)
           VALUES (:set_id, :ex, :pos, :reps, :rir, :weight) RETURNING *""",
        set_id=set_id,
        ex=exercise_id,
        pos=to_int(sub["position"], "position"),
        reps=optional(to_int, sub.get("reps"), "reps"),
        rir=optional(to_int, sub.get("rir"), "rir"),
        weight=optional(to_float, sub.get("weight"), "weight"),
    )[0]


def add_set_to_lift(req):
    lift_id = path_id(req)
    body = req["body"]
    require_fields(body, "position")
    position = to_int(body["position"], "position")
    subsets = validate_subsets(body.get("subsets"))

    def work(tx: Tx):
        own_lift(lift_id, req["coach_id"], tx)
        [new_set] = tx.query(
            """INSERT INTO workout.exercise_set (lift_id, position)
               VALUES (:lift_id, :pos) RETURNING *""",
            lift_id=lift_id,
            pos=position,
        )
        saved = [_insert_subset(tx, new_set["id"], sub) for sub in subsets]
        return {**new_set, "subsets": saved}

    return respond(201, transaction(work))


def _delete_sets(tx: Tx, me: int, athlete_id: int, set_ids: list[int]) -> str:
    """Delete sets already known to be the coach's, keeping one copy of them all."""
    undo_id = save_copy(tx, me, "sets", set_rows(tx, set_ids), athlete_id)
    for set_id in set_ids:
        delete_set_tree(tx, set_id)
    return undo_id


def delete_set(req):
    set_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        lift = own_lift(own_set(set_id, me, tx)["lift_id"], me, tx)
        return _delete_sets(tx, me, lift["athlete_id"], [set_id])

    return respond(200, {"deleted": set_id, "undo_id": transaction(work)})


def delete_sets(req):
    """{set_ids}: several sets of one session, all deleted or none."""
    lift_id = path_id(req)
    me = req["coach_id"]
    set_ids = to_set_ids(req["body"].get("set_ids"))

    def work(tx: Tx):
        lift = own_lift(lift_id, me, tx)
        mine = {r["id"] for r in rows_of(tx, "exercise_set", "lift_id", lift_id)}
        if not mine.issuperset(set_ids):
            raise HttpError(404, "Set not found")
        return _delete_sets(tx, me, lift["athlete_id"], set_ids)

    return respond(200, {"deleted": set_ids, "undo_id": transaction(work)})


def add_subset_to_set(req):
    set_id = path_id(req)
    body = req["body"]
    require_fields(body, "exercise_id", "position")

    def work(tx: Tx):
        own_set(set_id, req["coach_id"], tx)
        return _insert_subset(tx, set_id, body)

    return respond(201, transaction(work))


def update_subset(req):
    subset_id = path_id(req)
    body = req["body"]
    own_subset(subset_id, req["coach_id"])
    if body.get("exercise_id") is not None:
        assert_exists("exercise", to_int(body["exercise_id"], "exercise_id"))
    return respond(200, update_row("exercise_subset", subset_id, body, SUBSET_FIELDS))


def delete_subset(req):
    subset_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        exercise_set = own_set(own_subset(subset_id, me, tx)["exercise_set_id"], me, tx)
        lift = own_lift(exercise_set["lift_id"], me, tx)
        rows = {"exercise_subset": rows_of(tx, "exercise_subset", "id", subset_id)}
        undo_id = save_copy(tx, me, "subset", rows, lift["athlete_id"])
        tx.query("DELETE FROM workout.exercise_subset WHERE id = :id", id=subset_id)
        return undo_id

    return respond(200, {"deleted": subset_id, "undo_id": transaction(work)})


# ---------- Planned work: apply a program day ----------

def _target_weight(tx: Tx, lift: dict, planned: dict, cache: dict) -> float | None:
    """The plan's weight, or its share of the best estimated 1RM before the lift's date."""
    if planned["percent_1rm"] is None:
        return planned["weight"]
    exercise_id = planned["exercise_id"]
    if exercise_id not in cache:
        day = as_date(lift["date"])
        cache[exercise_id] = best_e1rm(tx.query(
            """SELECT sub.weight, sub.reps, sub.rir FROM workout.lift l
                 JOIN workout.exercise_set s ON s.lift_id = l.id
                 JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
                WHERE l.athlete_id = :a AND sub.exercise_id = :ex
                  AND l.date >= :start AND l.date < :day
                  AND sub.weight IS NOT NULL AND sub.reps IS NOT NULL""",
            a=lift["athlete_id"], ex=exercise_id,
            start=day - timedelta(days=E1RM_LOOKBACK_DAYS), day=day,
        ))
    if cache[exercise_id] is None:
        return None  # no estimate: leave the weight to the coach
    return round(cache[exercise_id] * planned["percent_1rm"] / 100, 2)


def _apply(tx: Tx, lift: dict, day_id: int, me: int) -> dict:
    """Copy a program day into a lift as targets. reps, rir and weight stay empty."""
    day = own_program_day(day_id, me, tx)
    if lift["program_lift_id"] is not None and lift["program_lift_id"] != day_id:
        raise HttpError(409, "This session already follows a different program day")
    [row] = tx.query(
        """UPDATE workout.lift
              SET program_lift_id = :day, program_name = :program, program_day_name = :name
            WHERE id = :id RETURNING *""",
        day=day_id, program=day["program_name"], name=day["name"], id=lift["id"],
    )
    # Append after any sets already in the lift so positions don't collide.
    position = tx.query(
        "SELECT COALESCE(MAX(position), 0) AS max_pos FROM workout.exercise_set WHERE lift_id = :id",
        id=lift["id"],
    )[0]["max_pos"]
    estimates: dict = {}
    for template in tx.query(
        "SELECT id FROM workout.program_exercise_set WHERE program_lift_id = :id ORDER BY position, id",
        id=day_id,
    ):
        position += 1
        [new_set] = tx.query(
            "INSERT INTO workout.exercise_set (lift_id, position) VALUES (:lift_id, :pos) RETURNING id",
            lift_id=lift["id"], pos=position,
        )
        for planned in tx.query(
            """SELECT exercise_id, position, reps, rir, weight, percent_1rm
                 FROM workout.program_exercise_subset
                WHERE program_exercise_set_id = :id ORDER BY position, id""",
            id=template["id"],
        ):
            tx.query(
                """INSERT INTO workout.exercise_subset
                     (exercise_set_id, exercise_id, position, target_reps, target_rir, target_weight)
                   VALUES (:set_id, :ex, :pos, :reps, :rir, :weight)""",
                set_id=new_set["id"], ex=planned["exercise_id"], pos=planned["position"],
                reps=planned["reps"], rir=planned["rir"],
                weight=_target_weight(tx, lift, planned, estimates),
            )
    return row


def apply_program_day(req):
    lift_id = path_id(req)
    body = req["body"]
    require_fields(body, "program_day_id")
    day_id = to_int(body["program_day_id"], "program_day_id")
    me = req["coach_id"]

    def work(tx: Tx):
        return _apply(tx, own_lift(lift_id, me, tx), day_id, me)

    lift = transaction(work)
    return respond(201, _lift_detail(lift, me))


# ---------- Performed work ----------

def save_results(req):
    """{subsets: [{id, reps, rir, weight}]}: what was performed, all saved or none.

    Every id must belong to this lift. reps, rir and weight are each replaced (null clears).
    """
    lift_id = path_id(req)
    me = req["coach_id"]
    subsets = req["body"].get("subsets")
    if not isinstance(subsets, list) or not subsets:
        raise HttpError(400, "subsets must be a non-empty list")
    if len(subsets) > MAX_RESULTS:
        raise HttpError(400, f"At most {MAX_RESULTS} sets at a time")
    results = []
    for i, sub in enumerate(subsets):
        if not isinstance(sub, dict) or not {"id", *RESULT_FIELDS} <= sub.keys():
            raise HttpError(400, f"subsets[{i}] needs id, reps, rir and weight")
        results.append({
            "id": to_int(sub["id"], "id"),
            **{f: optional(convert, sub[f], f) for f, convert in RESULT_FIELDS.items()},
        })
    if len({r["id"] for r in results}) != len(results):
        raise HttpError(400, "Each set may appear only once")

    def work(tx: Tx):
        own_lift(lift_id, me, tx)
        mine = {r["id"] for r in tx.query(
            """SELECT sub.id FROM workout.exercise_set s
                 JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
                WHERE s.lift_id = :id""",
            id=lift_id,
        )}
        if any(r["id"] not in mine for r in results):
            raise HttpError(404, "Subset not found")
        for r in results:
            tx.query(
                "UPDATE workout.exercise_subset SET reps = :reps, rir = :rir, weight = :weight WHERE id = :id",
                **r,
            )

    transaction(work)
    return respond(200, _lift_detail(own_lift(lift_id, me), me))
