"""The program workbook: the file is opened and read back."""

import base64
import io
import zipfile
from datetime import date

import openpyxl
import pytest

from src.estimates import load_from_percent

from .conftest import add_athlete, add_lift, add_program, ok, subsets_of

TODAY = "2026-03-10"


def setup(coach, names=("Ann",), unit="kg", **plan):
    if unit:
        ok(coach.put("/me", {"weight_unit": unit}))
    ids = [add_athlete(coach, name) for name in names]
    program, day = add_program(coach, **({"reps": 5, "weight": 100} | plan))
    ok(coach.put(f"/programs/{program}/athletes", {"athlete_ids": ids}))
    return ids, program, day


def export(coach, program, ids):
    return coach.post("/exports/program", {"program_id": program, "athlete_ids": ids, "today": TODAY})


def book(data: bytes):
    return openpyxl.load_workbook(io.BytesIO(data))


def files(body) -> dict[str, bytes]:
    archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(body["data"])))
    return {name: archive.read(name) for name in archive.namelist()}


def test_one_athlete_gets_one_workbook_laid_out_to_print(make_coach):
    coach = make_coach()
    ids, program, _ = setup(coach, unit="lb")
    body = ok(export(coach, program, ids))
    assert body["filename"] == "Push - Ann.xlsx" and body["missing"] == []
    sheet = book(base64.b64decode(body["data"]))["Day 1"]
    assert sheet["A1"].value == "Ann · Push · Day 1"
    assert [c.value for c in sheet[3]][:5] == ["Set", "Exercise", "Reps", "RIR", "Target (lb)"]
    assert [c.value for c in sheet[4]][:8] == [1, "Bench Press", 5, None, 100, None, None, None]
    assert sheet.print_title_rows == "$1:$3"
    assert sheet.print_area == "'Day 1'!$A$1:$I$4"


def test_a_superset_is_one_merged_set_and_a_page_never_splits_it(make_coach):
    coach = make_coach()
    ids, program, day = setup(coach)
    for position in range(2, 40):
        ok(coach.post(f"/program-days/{day}/sets", {"position": position, "subsets": [
            {"exercise_id": 1, "position": 1, "reps": 5}, {"exercise_id": 2, "position": 2, "reps": 8},
        ]}), 201)
    sheet = book(base64.b64decode(ok(export(coach, program, ids))["data"]))["Day 1"]
    merged = [(r.min_row, r.max_row) for r in sheet.merged_cells.ranges]
    assert (5, 6) in merged and len(merged) == 38
    assert sheet["B5"].value == "B1 Bench Press" and sheet["B6"].value == "B2 Incline Press"
    breaks = [b.id for b in sheet.row_breaks.brk]
    assert breaks
    assert all(not (first <= b < last) for b in breaks for first, last in merged)


def test_percentages_match_what_the_app_applies(make_coach):
    coach = make_coach()
    ids, program, day = setup(coach, weight=None, percent_1rm=70)
    add_lift(coach, ids[0], "2026-03-01", sets=((5, 1, 100),))
    lift = ok(coach.post(f"/athletes/{ids[0]}/lifts", {"date": TODAY, "program_day_id": day}), 201)
    applied = subsets_of(ok(coach.get(f"/lifts/{lift['id']}")))[0]["target_weight"]
    sheet = book(base64.b64decode(ok(export(coach, program, ids))["data"]))["Day 1"]
    assert sheet["E4"].value == applied == 85  # 120 x 70% = 84, to the nearest 2.5


def test_without_an_estimate_the_weight_is_blank_and_says_so(make_coach):
    coach = make_coach()
    ids, program, _ = setup(coach, weight=None, percent_1rm=80)
    body = ok(export(coach, program, ids))
    assert body["missing"] == [{"athlete": "Ann", "exercise": "Bench Press"}]
    sheet = book(base64.b64decode(body["data"]))["Day 1"]
    assert sheet["E4"].value is None and sheet["I4"].value == "No 1RM estimate: 80% of 1RM"
    assert sheet["E4"].fill.fgColor.rgb.endswith("FFE699")


def test_several_athletes_make_a_zip_with_distinct_safe_names(make_coach):
    coach = make_coach()
    ids, program, _ = setup(coach, names=("Ann", "ann", "=1+1/..\\x"))
    body = ok(export(coach, program, ids))
    assert body["filename"] == "Push.zip"
    found = files(body)
    assert list(found) == ["Push - Ann.xlsx", "Push - ann (2).xlsx", "Push - =1+1 .. x.xlsx"]
    title = book(found["Push - =1+1 .. x.xlsx"])["Day 1"]["A1"]
    assert title.data_type == "s"


def test_text_is_never_a_formula_and_day_names_become_sheet_names(make_coach):
    coach = make_coach()
    ids, program, day = setup(coach, names=("=HYPERLINK(1)",))
    ok(coach.put(f"/program-days/{day}", {"name": "=Legs [a]/b: a very long day name indeed \x07"}))
    workbook = book(base64.b64decode(ok(export(coach, program, ids))["data"]))
    [sheet] = workbook.worksheets
    assert len(sheet.title) <= 31 and not set("[]:/") & set(sheet.title)
    assert sheet["A1"].data_type == "s" and sheet["A1"].value.startswith("=HYPERLINK(1)")


def test_any_athlete_who_is_not_yours_or_not_assigned_stops_everything(make_coach):
    coach, other = make_coach("a"), make_coach("b")
    ids, program, _ = setup(coach)
    theirs = add_athlete(other, "Zed")
    unassigned = add_athlete(coach, "Bo")
    for bad in (theirs, unassigned, 999):
        code, body = export(coach, program, ids + [bad])
        assert code == 404 and "data" not in body
    assert export(other, program, [theirs])[0] == 404  # nor another coach's program


def test_no_unit_no_sets_and_too_many(make_coach, monkeypatch):
    coach = make_coach()
    ids, program, _ = setup(coach, unit=None)
    assert export(coach, program, ids) == (409, {"error": "Choose kg or lb on Profile first."})
    ok(coach.put("/me", {"weight_unit": "kg"}))
    empty = ok(coach.post("/programs", {"name": "Empty"}), 201)["id"]
    ok(coach.put(f"/programs/{empty}/athletes", {"athlete_ids": ids}))
    assert export(coach, empty, ids)[0] == 409
    monkeypatch.setattr("src.routes.exports.EXPORT_MAX_ATHLETES", 0)
    assert export(coach, program, ids)[0] == 413
    assert export(coach, program, [])[0] == 400


@pytest.mark.parametrize("e1rm, percent, unit, expected", [
    (100, 82, "kg", 82.5), (101, 80, "kg", 80), (227, 80, "lb", 180), (100, 81.67, None, 81.67),
    (None, 80, "kg", None),
])
def test_rounding(e1rm, percent, unit, expected):
    assert load_from_percent(e1rm, percent, unit) == expected
