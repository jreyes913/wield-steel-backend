"""The coach's programs (templates) and which athletes they are assigned to.

A program has days, days have sets, sets have subsets. A planned exercise has reps and may have
a target RIR and either a target weight or a percentage of 1RM. Applying a day to a lift copies
these as targets (src/routes/lifts.py), so editing a program never changes a logged lift.
"""

from __future__ import annotations

from ..auth import (
    own_athlete, own_program, own_program_day, own_program_set, own_program_subset,
)
from ..cascade import delete_program_day_tree, delete_program_set_tree, delete_program_tree
from ..db import Tx, query, transaction
from ..responses import HttpError, respond
from ..rows import assert_exists, update_row
from ..undo import day_rows, program_rows, program_set_rows, rows_of, save_copy
from ..validation import (
    not_negative, optional, path_id, require_fields, to_date, to_float, to_id_list, to_int, to_name,
    to_set_ids, validate_subsets,
)

PROGRAM_FIELDS = {
    "name":       (to_name, True),
    "start_date": (to_date, False),
    "end_date":   (to_date, False),
}


def _percent(value, field: str) -> float:
    number = to_float(value, field)
    if not 0 < number <= 200:
        raise HttpError(400, f"{field} must be more than 0 and at most 200")
    return number


# The plan's values on a subset, besides which exercise and where.
PLAN_FIELDS = {
    "reps":        not_negative(to_int),
    "rir":         not_negative(to_int),
    "weight":      not_negative(to_float),
    "percent_1rm": _percent,
}
PROGRAM_SUBSET_FIELDS = {
    "exercise_id": (to_int, True),
    "position":    (to_int, True),
    **{name: (convert, False) for name, convert in PLAN_FIELDS.items()},
}
ONE_LOAD = "Give a target weight or a percentage of 1RM, not both"


def _program_detail(program: dict) -> dict:
    """A program with its days, sets and subsets nested, in order."""
    rows = query(
        """SELECT pl.id AS day_id, pl.name AS day_name,
                  ps.id AS set_id, ps.position AS set_position,
                  pss.id AS subset_id, pss.position AS subset_position,
                  pss.reps, pss.rir, pss.weight, pss.percent_1rm,
                  e.id AS exercise_id, e.name AS exercise_name
             FROM workout.program_lift pl
             LEFT JOIN workout.program_exercise_set ps ON ps.program_lift_id = pl.id
             LEFT JOIN workout.program_exercise_subset pss ON pss.program_exercise_set_id = ps.id
             LEFT JOIN workout.exercise e ON e.id = pss.exercise_id
            WHERE pl.program_id = :id
            ORDER BY pl.id, ps.position, ps.id, pss.position, pss.id""",
        id=program["id"],
    )
    days: dict[int, dict] = {}
    sets: dict[int, dict] = {}
    for r in rows:
        day = days.setdefault(r["day_id"], {"id": r["day_id"], "name": r["day_name"], "sets": []})
        if r["set_id"] is None:
            continue
        if r["set_id"] not in sets:
            sets[r["set_id"]] = {"id": r["set_id"], "position": r["set_position"], "subsets": []}
            day["sets"].append(sets[r["set_id"]])
        if r["subset_id"] is not None:
            sets[r["set_id"]]["subsets"].append({
                "id": r["subset_id"],
                "position": r["subset_position"],
                "exercise": {"id": r["exercise_id"], "name": r["exercise_name"]},
                **{k: r[k] for k in PLAN_FIELDS},
            })
    return {**program, "days": list(days.values())}


def _assigned(program_id: int) -> list[int]:
    rows = query(
        "SELECT athlete_id FROM workout.program_assignment WHERE program_id = :id ORDER BY athlete_id",
        id=program_id,
    )
    return [r["athlete_id"] for r in rows]


# ---------- Programs ----------

def list_programs(req):
    me = req["coach_id"]
    rows = query(
        "SELECT id, name, start_date, end_date FROM workout.program WHERE coach_id = :me ORDER BY id DESC",
        me=me,
    )
    assigned: dict[int, list[int]] = {}
    for r in query(
        "SELECT program_id, athlete_id FROM workout.program_assignment WHERE coach_id = :me ORDER BY athlete_id",
        me=me,
    ):
        assigned.setdefault(r["program_id"], []).append(r["athlete_id"])
    return respond(200, [{**r, "athlete_ids": assigned.get(r["id"], [])} for r in rows])


def create_program(req):
    body = req["body"]
    require_fields(body, "name")
    [row] = query(
        """INSERT INTO workout.program (coach_id, name, start_date, end_date)
           VALUES (:me, :name, :start, :end) RETURNING id, name, start_date, end_date""",
        me=req["coach_id"],
        name=to_name(body["name"], "name"),
        start=optional(to_date, body.get("start_date"), "start_date"),
        end=optional(to_date, body.get("end_date"), "end_date"),
    )
    return respond(201, {**row, "athlete_ids": []})


def get_program(req):
    program = own_program(path_id(req), req["coach_id"])
    return respond(200, {**_program_detail(program), "athlete_ids": _assigned(program["id"])})


def update_program(req):
    program_id = path_id(req)
    own_program(program_id, req["coach_id"])
    update_row("program", program_id, req["body"], PROGRAM_FIELDS)
    program = own_program(program_id, req["coach_id"])
    return respond(200, {**program, "athlete_ids": _assigned(program_id)})


def delete_program(req):
    """Delete a program and its assignments. Lifts already logged from it keep their targets."""
    program_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        own_program(program_id, me, tx)
        undo_id = save_copy(tx, me, "program", program_rows(tx, program_id))
        delete_program_tree(tx, program_id)
        return undo_id

    return respond(200, {"deleted": program_id, "undo_id": transaction(work)})


# ---------- Assignments ----------

def set_athletes(req):
    """{athlete_ids}: replace who the program is assigned to."""
    program_id = path_id(req)
    me = req["coach_id"]
    require_fields(req["body"], "athlete_ids")
    ids = to_id_list(req["body"]["athlete_ids"])

    def work(tx: Tx):
        own_program(program_id, me, tx)
        mine = {r["id"] for r in tx.query("SELECT id FROM workout.athlete WHERE coach_id = :me", me=me)}
        if any(i not in mine for i in ids):
            raise HttpError(404, "Athlete not found")
        have = {r["athlete_id"] for r in tx.query(
            "SELECT athlete_id FROM workout.program_assignment WHERE program_id = :p", p=program_id)}
        for athlete_id in have - set(ids):
            tx.query(
                "DELETE FROM workout.program_assignment WHERE program_id = :p AND athlete_id = :a",
                p=program_id, a=athlete_id,
            )
        for athlete_id in ids:
            if athlete_id not in have:  # keep the date on the ones already assigned
                tx.query(
                    """INSERT INTO workout.program_assignment (program_id, athlete_id, coach_id, assigned_at)
                       VALUES (:p, :a, :me, now())""",
                    p=program_id, a=athlete_id, me=me,
                )
        return {"athlete_ids": sorted(ids)}

    return respond(200, transaction(work))


def list_athlete_programs(req):
    """The programs assigned to one athlete, each with its days' ids and names."""
    athlete_id = path_id(req)
    own_athlete(athlete_id, req["coach_id"])
    programs = query(
        """SELECT p.id, p.name, p.start_date, p.end_date FROM workout.program_assignment pa
             JOIN workout.program p ON p.id = pa.program_id
            WHERE pa.athlete_id = :a AND p.coach_id = :me
            ORDER BY p.id DESC""",
        a=athlete_id, me=req["coach_id"],
    )
    days: dict[int, list] = {}
    for r in query(
        """SELECT pl.id, pl.name, pl.program_id FROM workout.program_assignment pa
             JOIN workout.program_lift pl ON pl.program_id = pa.program_id
            WHERE pa.athlete_id = :a
            ORDER BY pl.id""",
        a=athlete_id,
    ):
        days.setdefault(r["program_id"], []).append({"id": r["id"], "name": r["name"]})
    return respond(200, [{**p, "days": days.get(p["id"], [])} for p in programs])


# ---------- Program days ----------

def add_program_day(req):
    program_id = path_id(req)
    body = req["body"]
    require_fields(body, "name")
    own_program(program_id, req["coach_id"])
    [row] = query(
        """INSERT INTO workout.program_lift (program_id, name)
           VALUES (:pid, :name) RETURNING *""",
        pid=program_id,
        name=to_name(body["name"], "name"),
    )
    return respond(201, row)


def update_program_day(req):
    day_id = path_id(req)
    own_program_day(day_id, req["coach_id"])
    return respond(200, update_row("program_lift", day_id, req["body"], {"name": (to_name, True)}))


def delete_program_day(req):
    day_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        own_program_day(day_id, me, tx)
        undo_id = save_copy(tx, me, "program_day", day_rows(tx, day_id))
        delete_program_day_tree(tx, day_id)
        return undo_id

    return respond(200, {"deleted": day_id, "undo_id": transaction(work)})


# ---------- Program sets and subsets ----------

def _insert_program_subset(tx: Tx, set_id: int, sub: dict) -> dict:
    exercise_id = to_int(sub["exercise_id"], "exercise_id")
    assert_exists("exercise", exercise_id, tx)
    plan = {name: optional(convert, sub.get(name), name) for name, convert in PLAN_FIELDS.items()}
    if plan["weight"] is not None and plan["percent_1rm"] is not None:
        raise HttpError(400, ONE_LOAD)
    return tx.query(
        """INSERT INTO workout.program_exercise_subset
             (program_exercise_set_id, exercise_id, position, reps, rir, weight, percent_1rm)
           VALUES (:set_id, :ex, :pos, :reps, :rir, :weight, :percent_1rm) RETURNING *""",
        set_id=set_id,
        ex=exercise_id,
        pos=to_int(sub["position"], "position"),
        **plan,
    )[0]


def add_program_set(req):
    day_id = path_id(req)
    body = req["body"]
    require_fields(body, "position")
    position = to_int(body["position"], "position")
    subsets = validate_subsets(body.get("subsets"))

    def work(tx: Tx):
        own_program_day(day_id, req["coach_id"], tx)
        [new_set] = tx.query(
            """INSERT INTO workout.program_exercise_set (program_lift_id, position)
               VALUES (:day_id, :pos) RETURNING *""",
            day_id=day_id,
            pos=position,
        )
        saved = [_insert_program_subset(tx, new_set["id"], sub) for sub in subsets]
        return {**new_set, "subsets": saved}

    return respond(201, transaction(work))


def _delete_program_sets(tx: Tx, me: int, set_ids: list[int]) -> str:
    """Delete sets already known to be the coach's, keeping one copy of them all."""
    undo_id = save_copy(tx, me, "program_sets", program_set_rows(tx, set_ids))
    for set_id in set_ids:
        delete_program_set_tree(tx, set_id)
    return undo_id


def delete_program_set(req):
    set_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        own_program_set(set_id, me, tx)
        return _delete_program_sets(tx, me, [set_id])

    return respond(200, {"deleted": set_id, "undo_id": transaction(work)})


def delete_program_sets(req):
    """{set_ids}: several sets of one program day, all deleted or none."""
    day_id = path_id(req)
    me = req["coach_id"]
    set_ids = to_set_ids(req["body"].get("set_ids"))

    def work(tx: Tx):
        own_program_day(day_id, me, tx)
        mine = {r["id"] for r in rows_of(tx, "program_exercise_set", "program_lift_id", day_id)}
        if not mine.issuperset(set_ids):
            raise HttpError(404, "Program set not found")
        return _delete_program_sets(tx, me, set_ids)

    return respond(200, {"deleted": set_ids, "undo_id": transaction(work)})


def add_program_subset(req):
    set_id = path_id(req)
    body = req["body"]
    require_fields(body, "exercise_id", "position")

    def work(tx: Tx):
        own_program_set(set_id, req["coach_id"], tx)
        return _insert_program_subset(tx, set_id, body)

    return respond(201, transaction(work))


def update_program_subset(req):
    subset_id = path_id(req)
    body = req["body"]
    current = own_program_subset(subset_id, req["coach_id"])
    if body.get("exercise_id") is not None:
        assert_exists("exercise", to_int(body["exercise_id"], "exercise_id"))
    # Whatever is sent, merged with what is there, must not end up with both loads.
    merged = {k: body[k] if k in body else current[k] for k in ("weight", "percent_1rm")}
    if merged["weight"] is not None and merged["percent_1rm"] is not None:
        raise HttpError(400, ONE_LOAD)
    return respond(200, update_row("program_exercise_subset", subset_id, body, PROGRAM_SUBSET_FIELDS))


def delete_program_subset(req):
    subset_id = path_id(req)
    me = req["coach_id"]

    def work(tx: Tx):
        own_program_subset(subset_id, me, tx)
        rows = {"program_exercise_subset": rows_of(tx, "program_exercise_subset", "id", subset_id)}
        undo_id = save_copy(tx, me, "program_subset", rows)
        tx.query("DELETE FROM workout.program_exercise_subset WHERE id = :id", id=subset_id)
        return undo_id

    return respond(200, {"deleted": subset_id, "undo_id": transaction(work)})
