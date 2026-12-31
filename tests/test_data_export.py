"""The training data workbook: table and column names, values and ownership."""

import base64
import io
from datetime import datetime

import openpyxl

from src.config import RATE_LIMITS

from .conftest import add_athlete, add_lift, add_program, ok, subsets_of

# Written out in full on purpose: coaches' formulas depend on these names.
CONTRACT = {
    "tblAthletes": "athlete_id athlete_name first_name last_name date_of_birth gender height_cm height_in archived",
    "tblSessions": "session_id athlete_id athlete_name session_date program_name program_day_name "
                   "body_weight_kg body_weight_lb performed_entries",
    "tblSets": "entry_id set_id session_id athlete_id athlete_name session_date set_number exercise_order "
               "exercise_id exercise_name muscle_group program_name program_day_name reps rir weight_kg "
               "weight_lb target_reps target_rir target_weight_kg target_weight_lb",
    "tblBodyWeight": "session_id athlete_id athlete_name session_date body_weight_kg body_weight_lb",
}


def export(coach, ids, start="2026-01-01", end="2026-12-31"):
    return coach.post("/exports/data", {"athlete_ids": ids, "start": start, "end": end})


def tables(body) -> dict[str, list[dict]]:
    book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(body["data"])))
    found = {}
    for sheet in book.worksheets:
        for name, ref in sheet.tables.items():
            header, *rows = [[c.value for c in row] for row in sheet[ref]]
            found[name] = [dict(zip(header, r)) for r in rows]
            assert header == CONTRACT[name].split()
    assert set(found) == set(CONTRACT)
    return found


def coach_with(make_coach, unit="lb", **athlete):
    coach = make_coach()
    ok(coach.put("/me", {"weight_unit": unit}))
    return coach, add_athlete(coach, "Ann", **athlete)


def test_real_dates_and_numbers_in_both_units(make_coach):
    coach, ann = coach_with(make_coach, height=73, dob="2000-01-31")
    add_lift(coach, ann, "2026-03-01", sets=((5, 2, 225),), body_weight=180)
    body = ok(export(coach, [ann]))
    assert body["filename"] == "wield-steel-training-data.xlsx" and (body["sets"], body["athletes"]) == (1, 1)
    found = tables(body)
    [row] = found["tblSets"]
    assert row["session_date"] == datetime(2026, 3, 1)
    assert (row["weight_lb"], row["weight_kg"], row["reps"], row["muscle_group"]) == (225, 102.06, 5, "Chest")
    [athlete] = found["tblAthletes"]
    assert (athlete["height_in"], athlete["height_cm"], athlete["archived"]) == (73, 185.42, False)
    assert found["tblBodyWeight"][0]["body_weight_kg"] == 81.65


def test_planned_but_not_performed_is_left_out(make_coach):
    coach, ann = coach_with(make_coach)
    _, day = add_program(coach, sets=2, weight=100)
    lift = ok(coach.post(f"/athletes/{ann}/lifts", {"date": "2026-03-01", "program_day_id": day}), 201)
    assert export(coach, [ann]) == (409, {"error": "Nothing was logged in those dates."})
    first = subsets_of(ok(coach.get(f"/lifts/{lift['id']}")))[0]
    ok(coach.put(f"/lifts/{lift['id']}/results",
                 {"subsets": [{"id": first["id"], "reps": 0, "rir": None, "weight": None}]}))
    found = tables(ok(export(coach, [ann])))
    [row] = found["tblSets"]
    assert row["reps"] == 0 and row["weight_kg"] is None and row["target_weight_lb"] == 100
    assert found["tblSessions"][0]["performed_entries"] == 1
    assert found["tblBodyWeight"] == [dict.fromkeys(CONTRACT["tblBodyWeight"].split())]


def test_dates_and_ids_are_checked(make_coach):
    coach, ann = coach_with(make_coach)
    other = make_coach("b")
    theirs = add_athlete(other, "Zed")
    add_lift(coach, ann, "2026-03-01")
    assert export(coach, [ann], "2025-01-01", "2025-02-01")[0] == 409
    assert export(coach, [ann], "2026-03-02", "2026-03-01")[0] == 400
    for bad in (theirs, 999):
        code, body = export(coach, [ann, bad])
        assert code == 404 and "data" not in body


def test_text_stays_text_and_same_names_stay_apart(make_coach):
    coach = make_coach()
    ok(coach.put("/me", {"weight_unit": "kg"}))
    ids = [add_athlete(coach, "=SUM(A1)", gender="=2"), add_athlete(coach, "=SUM(A1)")]
    for athlete in ids:
        add_lift(coach, athlete)
    body = ok(export(coach, ids))
    book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(body["data"])))
    assert not any(cell.data_type == "f" for sheet in book for row in sheet for cell in row)
    assert [r["athlete_id"] for r in tables(body)["tblAthletes"]] == ids


def test_over_the_limit_says_how_far(make_coach, monkeypatch):
    coach, ann = coach_with(make_coach)
    add_lift(coach, ann, sets=((5, 2, 100), (5, 2, 100)))
    monkeypatch.setattr("src.routes.exports.EXPORT_MAX_ROWS", 1)
    code, body = export(coach, [ann])
    assert code == 413 and "2 rows" in body["error"]


def test_no_unit_is_refused(make_coach):
    coach = make_coach()
    ann = add_athlete(coach)
    assert export(coach, [ann])[0] == 409


def test_exports_have_their_own_higher_limit(make_coach):
    coach, ann = coach_with(make_coach)
    codes = [export(coach, [ann])[0] for _ in range(RATE_LIMITS["export-data"] + 1)]
    assert codes[-2:] == [409, 429]
