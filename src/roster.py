"""The numbers a coach sees about each athlete. No database access.

The routes load the rows (a fixed number of queries, whatever the number of athletes) and
pass them here. Thresholds and windows are in config.py. "Performed" means reps is filled in:
planned sets that were never done have targets but no reps.

A subset row is {lift_id, date, exercise_id, exercise_name, reps, rir, weight, target_reps}.
Lifts dated after `today` are ignored.
"""

from __future__ import annotations

from datetime import date, timedelta

from .config import (
    DECLINING_PCT, INACTIVE_DAYS, LOW_COMPLETION_PCT, MAIN_EXERCISE_DAYS, PERIOD_DAYS,
    SESSIONS_WINDOW_DAYS,
)
from .strength import estimate_1rm


def as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def days_ago(today: date, days: int) -> date:
    """The first day of a window of `days` days ending today."""
    return today - timedelta(days=days - 1)


def _performed(row: dict) -> bool:
    return row["reps"] is not None


def _e1rm(row: dict) -> float | None:
    if row["weight"] is None or row["reps"] is None:
        return None
    return estimate_1rm(float(row["weight"]), int(row["reps"]), row["rir"])


def best_e1rm(rows: list[dict]) -> float | None:
    estimates = [e for e in map(_e1rm, rows) if e is not None]
    return max(estimates) if estimates else None


def main_exercise(today: date, rows: list[dict]) -> dict | None:
    """The exercise performed on the most days in the window.

    Ties go to the one done most recently, then the one with more sets, then by name.
    """
    start = days_ago(today, MAIN_EXERCISE_DAYS)
    seen: dict[int, dict] = {}
    for r in rows:
        day = as_date(r["date"])
        if not (start <= day <= today) or not _performed(r):
            continue
        e = seen.setdefault(r["exercise_id"], {"name": r["exercise_name"], "days": set(), "sets": 0})
        e["days"].add(day)
        e["sets"] += 1
    if not seen:
        return None
    exercise_id, e = min(
        seen.items(),
        key=lambda item: (
            -len(item[1]["days"]), -max(item[1]["days"]).toordinal(), -item[1]["sets"], item[1]["name"],
        ),
    )
    return {"id": exercise_id, "name": e["name"]}


def trend_pct(today: date, rows: list[dict], exercise_id: int) -> float | None:
    """Change in best estimated 1RM: the last period against the one before. None if either is empty."""
    recent_start = days_ago(today, PERIOD_DAYS)
    earlier_start = recent_start - timedelta(days=PERIOD_DAYS)
    mine = [r for r in rows if r["exercise_id"] == exercise_id]
    recent = best_e1rm([r for r in mine if recent_start <= as_date(r["date"]) <= today])
    earlier = best_e1rm([r for r in mine if earlier_start <= as_date(r["date"]) < recent_start])
    if recent is None or not earlier:
        return None
    return (recent - earlier) / earlier * 100


def completion(today: date, rows: list[dict]) -> tuple[int, int]:
    """(planned sets performed, planned sets) over the last period.

    Only sets copied from a program count (target_reps). Skipped sessions can't be seen,
    because programs have no schedule.
    """
    start = days_ago(today, PERIOD_DAYS)
    planned = [r for r in rows if r["target_reps"] is not None and start <= as_date(r["date"]) <= today]
    return sum(1 for r in planned if _performed(r)), len(planned)


def athlete_stats(today: date, last_session, lift_dates: list, rows: list[dict]) -> dict:
    """Everything on one roster line.

    last_session: date of the athlete's newest lift up to today, or None.
    lift_dates:   dates of their lifts in (at least) the last week, one per lift.
    rows:         their subset rows from (at least) the last MAIN_EXERCISE_DAYS days.
    """
    last = as_date(last_session) if last_session else None
    week_start = days_ago(today, SESSIONS_WINDOW_DAYS)
    main = main_exercise(today, rows)
    trend = trend_pct(today, rows, main["id"]) if main else None
    done, planned = completion(today, rows)
    completion_pct = done / planned * 100 if planned else None
    # Flags go by the rounded figures the coach sees (and -5% exactly isn't -4.9999...).
    trend = None if trend is None else round(trend, 1)
    completion_pct = None if completion_pct is None else round(completion_pct, 1)

    flags = []
    if last is None or (today - last).days >= INACTIVE_DAYS:
        flags.append("inactive")
    if trend is not None and trend <= DECLINING_PCT:
        flags.append("declining")
    if completion_pct is not None and completion_pct < LOW_COMPLETION_PCT:
        flags.append("low_completion")

    return {
        "last_session": last,
        "days_since_last": (today - last).days if last else None,
        "sessions_7d": sum(1 for d in lift_dates if week_start <= as_date(d) <= today),
        "main_exercise": main,
        "trend_pct": trend,
        "completion_pct": completion_pct,
        "planned_sets": planned,
        "performed_sets": done,
        "flags": flags,
    }


def recent_bests(today: date, rows: list[dict]) -> list[dict]:
    """Per exercise performed in the window: best estimated 1RM and heaviest set.

    Most-trained first, so the first few are what a progress report charts.
    """
    start = days_ago(today, MAIN_EXERCISE_DAYS)
    found: dict[int, dict] = {}
    for r in rows:
        day = as_date(r["date"])
        if not (start <= day <= today) or not _performed(r):
            continue
        e = found.setdefault(r["exercise_id"], {
            "exercise": {"id": r["exercise_id"], "name": r["exercise_name"]}, "days": set(),
            "best_e1rm": None, "e1rm_date": None, "top_weight": None, "top_reps": None, "top_date": None,
        })
        e["days"].add(day)
        estimate = _e1rm(r)
        if estimate is not None and (e["best_e1rm"] is None or estimate > e["best_e1rm"]):
            e["best_e1rm"], e["e1rm_date"] = estimate, day
        if r["weight"] is not None:
            weight, reps = float(r["weight"]), r["reps"]
            if e["top_weight"] is None or (weight, reps) > (e["top_weight"], e["top_reps"]):
                e["top_weight"], e["top_reps"], e["top_date"] = weight, reps, day
    out = sorted(found.values(), key=lambda e: (-len(e["days"]), e["exercise"]["name"]))
    for e in out:
        e["days"] = len(e["days"])
        if e["best_e1rm"] is not None:
            e["best_e1rm"] = round(e["best_e1rm"], 2)
    return out
