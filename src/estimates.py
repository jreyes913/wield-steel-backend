"""A planned percentage of 1RM turned into a weight. Applying a program day and the program
workbook both use this, so the app and the printed sheet say the same number."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Callable

from .config import E1RM_LOOKBACK_DAYS, LOAD_STEP
from .strength import estimate_1rm


def best_e1rm(rows: list[dict]) -> float | None:
    """The highest estimate from these sets; None if none of them gives one."""
    estimates = [
        estimate_1rm(float(r["weight"]), int(r["reps"]), r["rir"])
        for r in rows if r["weight"] is not None and r["reps"] is not None
    ]
    return max((e for e in estimates if e is not None), default=None)


def recent_estimates(run: Callable, athlete_id: int, day: date) -> dict[int, float]:
    """Exercise id -> the athlete's best estimated 1RM in the days before `day`."""
    rows = run(
        """SELECT sub.exercise_id, sub.weight, sub.reps, sub.rir FROM workout.lift l
             JOIN workout.exercise_set s ON s.lift_id = l.id
             JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
            WHERE l.athlete_id = :a AND l.date >= :start AND l.date < :day
              AND sub.weight IS NOT NULL AND sub.reps IS NOT NULL""",
        a=athlete_id, start=day - timedelta(days=E1RM_LOOKBACK_DAYS), day=day,
    )
    by_exercise: dict[int, list] = {}
    for r in rows:
        by_exercise.setdefault(r["exercise_id"], []).append(r)
    found = {exercise: best_e1rm(sets) for exercise, sets in by_exercise.items()}
    return {exercise: best for exercise, best in found.items() if best is not None}


def load_from_percent(e1rm: float | None, percent: float, unit: str | None) -> float | None:
    """That share of the estimate, to the nearest plate step; None without an estimate."""
    if e1rm is None:
        return None
    weight = e1rm * percent / 100
    step = LOAD_STEP.get(unit)
    if not step:
        return round(weight, 2)
    return math.floor(weight / step + 0.5) * step
