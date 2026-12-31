"""Excel files, built when asked for and returned as base64 inside the usual JSON, so the
browser reads them like any other answer and no CORS or API setting has to change."""

from __future__ import annotations

import base64

from ..auth import own_program
from ..config import EXPORT_MAX_ATHLETES, EXPORT_MAX_BASE64, EXPORT_MAX_ROWS
from ..conversion import current_unit
from ..db import query
from ..estimates import load_from_percent, recent_estimates
from ..responses import HttpError, respond
from ..rows import display_name
from ..validation import require_fields, to_date, to_id_list, to_int
from ..workbooks import program_workbook, safe_name, unique, zipped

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
