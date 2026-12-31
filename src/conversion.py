"""Changing the coach's weight unit: every stored weight and height is converted, in place.

A job row in workout.unit_conversion says how far it has got. Each transaction converts up to
BATCH rows and moves that cursor in the same commit, so a job that stops partway can be run
again without converting any row twice, and no transaction reaches DSQL's limit of 3,000 rows.
While the row exists, every other change is refused (guard), so nothing is added behind it.

Weights are kept to 4 decimals, which is enough that switching back and forth doesn't change
the number shown at 2. Heights are whole numbers. Free text (notes, names) is left alone.
"""

from __future__ import annotations

import time

from .db import Tx, query, transaction
from .deletion import delete_copies
from .responses import HttpError

KG_PER_LB = 0.45359237
CM_PER_IN = 2.54
BATCH = 500
BUSY = "Your numbers are being converted. Reload the page to finish, then try again."
STALE_UNIT = "Your unit changed since this page was opened. Reload the page."

# Routes that work while a conversion is unfinished.
ALLOWED_WHILE_CONVERTING = {("POST", "/me/weight-unit"), ("DELETE", "/me")}

_MY_SETS = """SELECT s.id FROM workout.exercise_set s
                JOIN workout.lift l ON l.id = s.lift_id
                JOIN workout.athlete a ON a.id = l.athlete_id WHERE a.coach_id = :me"""
_MY_PROGRAM_SETS = """SELECT ps.id FROM workout.program_exercise_set ps
                        JOIN workout.program_lift pl ON pl.id = ps.program_lift_id
                        JOIN workout.program p ON p.id = pl.program_id WHERE p.coach_id = :me"""
_MY_ATHLETES = "SELECT id FROM workout.athlete WHERE coach_id = :me"

# step -> (table, the column and rows that make it the coach's, columns to convert, decimals)
STEPS = {
    "sets":     ("exercise_subset", f"exercise_set_id IN ({_MY_SETS})", ("weight", "target_weight"), 4),
    "programs": ("program_exercise_subset", f"program_exercise_set_id IN ({_MY_PROGRAM_SETS})", ("weight",), 4),
    "lifts":    ("lift", f"athlete_id IN ({_MY_ATHLETES})", ("body_weight_decimal",), 4),
    "athletes": ("athlete", "coach_id = :me", ("height",), 0),
}
_ORDER = list(STEPS)


def job(me: int, db: Tx | None = None) -> dict | None:
    run = db.query if db else query
    rows = run("SELECT to_unit, step, last_id FROM workout.unit_conversion WHERE coach_id = :me", me=me)
    return rows[0] if rows else None


def current_unit(me: int, db: Tx | None = None) -> str | None:
    run = db.query if db else query
    return run("SELECT weight_unit FROM workout.coach WHERE id = :me", me=me)[0]["weight_unit"]


def guard(me: int, method: str, pattern: str, body: dict) -> None:
    """Refuse a change that would mix units: one made during a conversion, or one typed on a
    screen still showing the old unit (the app sends weight_unit with what it saves)."""
    if method == "GET" or (method, pattern) in ALLOWED_WHILE_CONVERTING:
        return
    if job(me):
        raise HttpError(409, BUSY)
    sent = body.get("weight_unit")
    if sent is not None and pattern != "/me" and sent != current_unit(me):
        raise HttpError(409, STALE_UNIT)


def counts(me: int) -> dict:
    """How many stored numbers a conversion would change."""
    def count(step: str, column: str) -> int:
        table, mine, _, _ = STEPS[step]
        return query(f"SELECT COUNT({column}) AS n FROM workout.{table} WHERE {mine}", me=me)[0]["n"]

    return {
        "weights": count("sets", "weight") + count("sets", "target_weight") + count("programs", "weight"),
        "body_weights": count("lifts", "body_weight_decimal"),
        "heights": count("athletes", "height"),
    }


def start(me: int, to_unit: str, convert: bool, confirm: str | None) -> bool:
    """Set the unit, or begin converting to it. True if there is nothing left to do."""
    def work(tx: Tx) -> bool:
        running = job(me, tx)
        if running:
            if running["to_unit"] != to_unit:
                raise HttpError(409, f"A change to {running['to_unit']} has to finish first.")
            return False
        have = current_unit(me, tx)
        if have == to_unit:
            return True
        # With no unit yet the numbers' unit is unknown, so it can only be declared.
        if have is None or not convert:
            if have is not None and confirm != to_unit:
                raise HttpError(400, f"Type {to_unit} to confirm that your numbers are already in {to_unit}")
            tx.query("UPDATE workout.coach SET weight_unit = :unit WHERE id = :me", unit=to_unit, me=me)
            return True
        tx.query(
            """INSERT INTO workout.unit_conversion (coach_id, to_unit, step, last_id, started_at)
               VALUES (:me, :unit, :step, 0, now())""",
            me=me, unit=to_unit, step=_ORDER[0],
        )
        return False

    return transaction(work)


def _factor(step: str, to_unit: str) -> float:
    if step == "athletes":
        return CM_PER_IN if to_unit == "kg" else 1 / CM_PER_IN
    return KG_PER_LB if to_unit == "kg" else 1 / KG_PER_LB


def _batch(tx: Tx, me: int) -> bool:
    """Convert the next rows and move the cursor, in one transaction. True when all are done."""
    at = job(me, tx)
    if not at or at["step"] == "copies":
        return True
    table, mine, columns, decimals = STEPS[at["step"]]
    ids = tx.query(
        f"SELECT id FROM workout.{table} WHERE id > :last AND {mine} ORDER BY id LIMIT {BATCH}",
        last=at["last_id"], me=me,
    )
    step, last = at["step"], 0
    if ids:
        last = ids[-1]["id"]
        changes = ", ".join(
            f"{c} = round(CAST({c} * CAST(:factor AS double precision) AS numeric), {decimals})"
            for c in columns
        )
        tx.query(
            f"UPDATE workout.{table} SET {changes} WHERE id > :after AND id <= :upto AND {mine}",
            factor=_factor(step, at["to_unit"]), after=at["last_id"], upto=last, me=me,
        )
    else:
        position = _ORDER.index(step) + 1
        step = _ORDER[position] if position < len(_ORDER) else "copies"
    tx.query(
        "UPDATE workout.unit_conversion SET step = :step, last_id = :last WHERE coach_id = :me",
        step=step, last=last, me=me,
    )
    return step == "copies"


def run(me: int, deadline: float) -> bool:
    """Carry an unfinished conversion on. True when it is complete, False if time ran out."""
    while not transaction(lambda tx: _batch(tx, me)):
        if time.monotonic() > deadline:
            return False
    # Undo copies hold numbers in the old unit, so they go.
    if not delete_copies("coach_id", me, deadline):
        return False

    def finish(tx: Tx):
        at = job(me, tx)
        if at:
            tx.query("UPDATE workout.coach SET weight_unit = :unit WHERE id = :me", unit=at["to_unit"], me=me)
            tx.query("DELETE FROM workout.unit_conversion WHERE coach_id = :me", me=me)

    transaction(finish)
    return True
