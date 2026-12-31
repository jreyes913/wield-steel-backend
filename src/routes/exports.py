"""Excel files, built when asked for and returned as base64 inside the usual JSON, so the
browser reads them like any other answer and no CORS or API setting has to change."""

from __future__ import annotations

import base64
from datetime import datetime, timezone

from ..auth import own_program
from ..config import EXPORT_MAX_ATHLETES, EXPORT_MAX_BASE64, EXPORT_MAX_ROWS
from ..conversion import CM_PER_IN, KG_PER_LB, current_unit
from ..db import query
from ..estimates import load_from_percent, recent_estimates
from ..responses import HttpError, respond
from ..roster import as_date
from ..rows import display_name
from ..validation import optional, require_fields, to_date, to_id_list, to_int
from ..workbooks import data_workbook, program_workbook, safe_name, unique, zipped

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NO_UNIT = "Choose kg or lb on Profile first."


def _unit(me: int) -> str:
    unit = current_unit(me)
    if unit is None:
        raise HttpError(409, NO_UNIT)
    return unit


def _athletes(me: int, ids: list[int]) -> list[dict]:
    """The coach's athletes with these ids, in the order asked. 404 if any one isn't theirs."""
    if not ids:
        raise HttpError(400, "Choose at least one athlete")
    mine = {r["id"]: r for r in query(
        """SELECT id, first_name, last_name, dob, gender, height, archived_at
             FROM workout.athlete WHERE coach_id = :me""", me=me)}
    if any(i not in mine for i in ids):
        raise HttpError(404, "Athlete not found")
    return [mine[i] for i in ids]


def _file(name: str, content_type: str, data: bytes, **extra):
    encoded = base64.b64encode(data).decode()
    if len(encoded) > EXPORT_MAX_BASE64:
        raise HttpError(413, "That file is too big to download. Choose fewer athletes or a shorter range.")
    return respond(200, {"filename": name, "content_type": content_type, "data": encoded, **extra})


# ---------- Program workbooks ----------

def _plan(program_id: int) -> list[dict]:
    """The program's days, sets and planned exercises in order."""
    rows = query(
        """SELECT pl.id AS day_id, pl.name AS day_name, ps.id AS set_id, ps.position AS set_position,
                  pss.id AS subset_id, pss.reps, pss.rir, pss.weight, pss.percent_1rm,
                  e.id AS exercise_id, e.name AS exercise_name
             FROM workout.program_lift pl
             JOIN workout.program_exercise_set ps ON ps.program_lift_id = pl.id
             JOIN workout.program_exercise_subset pss ON pss.program_exercise_set_id = ps.id
             JOIN workout.exercise e ON e.id = pss.exercise_id
            WHERE pl.program_id = :id
            ORDER BY pl.id, ps.position, ps.id, pss.position, pss.id""",
        id=program_id,
    )
    days: dict[int, dict] = {}
    sets: dict[int, dict] = {}
    for r in rows:
        day = days.setdefault(r["day_id"], {"name": r["day_name"], "sets": []})
        if r["set_id"] not in sets:
            sets[r["set_id"]] = {"id": r["set_id"], "position": r["set_position"], "exercises": []}
            day["sets"].append(sets[r["set_id"]])
        sets[r["set_id"]]["exercises"].append(r)
    return list(days.values())


def _for_athlete(days: list[dict], estimates: dict, unit: str, missing: set[str]) -> list[dict]:
    """The plan with this athlete's weights. Names of exercises with no estimate go in missing."""
    def exercise(planned: dict) -> dict:
        weight, note, blank = planned["weight"], None, False
        percent = planned["percent_1rm"]
        if percent is not None:
            weight = load_from_percent(estimates.get(planned["exercise_id"]), percent, unit)
            blank = weight is None
            note = f"{percent:g}% of 1RM"
            if blank:
                note = f"No 1RM estimate: {note}"
                missing.add(planned["exercise_name"])
        return {
            "exercise_id": planned["exercise_id"], "name": planned["exercise_name"],
            "reps": planned["reps"], "rir": planned["rir"],
            "weight": None if weight is None else round(weight, 2), "note": note, "missing": blank,
        }

    return [{"name": day["name"], "sets": [
        {**s, "exercises": [exercise(x) for x in s["exercises"]]} for s in day["sets"]
    ]} for day in days]


def export_program(req):
    """{program_id, athlete_ids, today}: one athlete gives an .xlsx, several a .zip of them."""
    me = req["coach_id"]
    body = req["body"]
    require_fields(body, "program_id", "athlete_ids", "today")
    today = to_date(body["today"], "today")
    ids = to_id_list(body["athlete_ids"])
    program = own_program(to_int(body["program_id"], "program_id"), me)
    athletes = _athletes(me, ids)
    assigned = {r["athlete_id"] for r in query(
        "SELECT athlete_id FROM workout.program_assignment WHERE program_id = :p", p=program["id"])}
    if any(i not in assigned for i in ids):
        raise HttpError(404, "Athlete not found")
    if len(athletes) > EXPORT_MAX_ATHLETES:
        raise HttpError(413, f"Choose at most {EXPORT_MAX_ATHLETES} athletes at a time.")
    unit = _unit(me)
    days = _plan(program["id"])
    if not days:
        raise HttpError(409, "This program has no sets yet. Add some first.")
    rows = len(athletes) * sum(len(s["exercises"]) for d in days for s in d["sets"])
    if rows > EXPORT_MAX_ROWS:
        raise HttpError(413, f"That's {rows:,} rows; the most is {EXPORT_MAX_ROWS:,}. Choose fewer athletes.")

    needs_estimates = any(x["percent_1rm"] is not None for d in days for s in d["sets"] for x in s["exercises"])
    files, missing, used = [], [], set()
    for athlete in athletes:
        name = display_name(athlete)
        estimates = recent_estimates(query, athlete["id"], today) if needs_estimates else {}
        blanks: set[str] = set()
        data = program_workbook(name, program["name"], unit, _for_athlete(days, estimates, unit, blanks))
        file_name = unique(safe_name(f"{program['name']} - {name}", 100), used) + ".xlsx"
        files.append((file_name, data))
        missing += [{"athlete": name, "exercise": exercise} for exercise in sorted(blanks)]

    if len(files) == 1:
        return _file(files[0][0], XLSX, files[0][1], missing=missing)
    return _file(f"{safe_name(program['name'])}.zip", "application/zip", zipped(files), missing=missing)


# ---------- Training data ----------

DATA_FILE = "wield-steel-training-data.xlsx"  # fixed, so a Power Query path keeps working
MAX_DATA_ATHLETES = 500

_WHERE = "l.athlete_id = :a AND l.date >= :start AND l.date <= :end"
_PERFORMED = f"""FROM workout.lift l
     JOIN workout.exercise_set s ON s.lift_id = l.id
     JOIN workout.exercise_subset sub ON sub.exercise_set_id = s.id
     JOIN workout.exercise e ON e.id = sub.exercise_id
     LEFT JOIN workout.muscle_group mg ON mg.id = e.muscle_group_id
    WHERE {_WHERE} AND sub.reps IS NOT NULL"""


def _both(name: str, value, unit: str) -> dict:
    """A weight as name_kg and name_lb. The coach's own is what is stored."""
    other = "lb" if unit == "kg" else "kg"
    if value is None:
        return {f"{name}_kg": None, f"{name}_lb": None}
    factor = KG_PER_LB if unit == "lb" else 1 / KG_PER_LB
    return {f"{name}_{unit}": round(value, 4), f"{name}_{other}": round(value * factor, 2)}


def _heights(value, unit: str) -> dict:
    if value is None:
        return {"height_cm": None, "height_in": None}
    if unit == "kg":
        return {"height_cm": value, "height_in": round(value / CM_PER_IN, 2)}
    return {"height_cm": round(value * CM_PER_IN, 2), "height_in": value}


def _day(value):
    return None if value is None else as_date(value)


def _training_rows(athletes: list[dict], start, end, unit: str) -> dict[str, list[dict]]:
    data: dict[str, list[dict]] = {"Athletes": [], "Sessions": [], "Sets": [], "Body weight": []}
    for athlete in athletes:
        who = {"athlete_id": athlete["id"], "athlete_name": display_name(athlete)}
        span = {"a": athlete["id"], "start": start, "end": end}
        data["Athletes"].append({
            **who, "first_name": athlete["first_name"], "last_name": athlete["last_name"],
            "date_of_birth": _day(athlete["dob"]), "gender": athlete["gender"],
            "archived": athlete["archived_at"] is not None, **_heights(athlete["height"], unit),
        })
        performed: dict[int, int] = {}
        for r in query(
            f"""SELECT sub.id AS entry_id, s.id AS set_id, l.id AS session_id, l.date AS session_date,
                       s.position AS set_number, sub.position AS exercise_order, e.id AS exercise_id,
                       e.name AS exercise_name, mg.name AS muscle_group, l.program_name, l.program_day_name,
                       sub.reps, sub.rir, sub.weight, sub.target_reps, sub.target_rir, sub.target_weight
                  {_PERFORMED}
                 ORDER BY l.date, l.id, s.position, s.id, sub.position, sub.id""", **span,
        ):
            performed[r["session_id"]] = performed.get(r["session_id"], 0) + 1
            data["Sets"].append({
                **r, **who, "session_date": as_date(r["session_date"]),
                **_both("weight", r.pop("weight"), unit),
                **_both("target_weight", r.pop("target_weight"), unit),
            })
        for lift in query(
            f"""SELECT l.id, l.date, l.program_name, l.program_day_name, l.body_weight_decimal
                  FROM workout.lift l WHERE {_WHERE} ORDER BY l.date, l.id""", **span,
        ):
            body = lift["body_weight_decimal"]
            if lift["id"] not in performed and body is None:
                continue  # nothing was done or measured
            session = {**who, "session_id": lift["id"], "session_date": as_date(lift["date"]),
                       **_both("body_weight", body, unit)}
            data["Sessions"].append({
                **session, "program_name": lift["program_name"],
                "program_day_name": lift["program_day_name"],
                "performed_entries": performed.get(lift["id"], 0),
            })
            if body is not None:
                data["Body weight"].append(session)
    return data


def export_data(req):
    """{athlete_ids, start, end}: flat tables of what was performed, for pivot tables."""
    me = req["coach_id"]
    body = req["body"]
    require_fields(body, "athlete_ids", "start", "end")
    start, end = to_date(body["start"], "start"), to_date(body["end"], "end")
    if start > end:
        raise HttpError(400, "The first date must not be after the last")
    athletes = _athletes(me, to_id_list(body["athlete_ids"]))
    if len(athletes) > MAX_DATA_ATHLETES:
        raise HttpError(413, f"Choose at most {MAX_DATA_ATHLETES} athletes at a time.")
    unit = _unit(me)

    # Counted before anything is built.
    rows = 0
    for athlete in athletes:
        [found] = query(f"SELECT COUNT(*) AS n {_PERFORMED}", a=athlete["id"], start=start, end=end)
        rows += found["n"]
    if rows > EXPORT_MAX_ROWS:
        raise HttpError(413, f"That's {rows:,} rows of sets; the most is {EXPORT_MAX_ROWS:,}. "
                             "Choose fewer athletes or a shorter range.")

    data = _training_rows(athletes, start, end, unit)
    if not data["Sessions"]:
        raise HttpError(409, "Nothing was logged in those dates.")
    names = ", ".join(display_name(a) for a in athletes)
    about = [
        ("Wield Steel", "Training data"),
        ("Made on", str(optional(to_date, body.get("today"), "today") or datetime.now(timezone.utc).date())),
        ("Sessions from", start.isoformat()),
        ("Sessions to", end.isoformat()),
        ("Athletes", names),
        ("Left out", "Sets that were planned but not performed, and your notes."),
        ("Units", f"You record in {unit}. The other unit is converted and rounded to 2 decimals."),
        ("tblAthletes", "One row per athlete."),
        ("tblSessions", "One row per session with a performed set or a body weight."),
        ("tblSets", "One row per exercise performed in a set. A superset has one set_id on several rows."),
        ("tblBodyWeight", "One row per body weight."),
        ("Joining", "athlete_id, session_id and set_id link the tables."),
        ("Format version", "1"),
    ]
    return _file(DATA_FILE, XLSX, data_workbook(about, data),
                 sets=len(data["Sets"]), athletes=len(athletes))
