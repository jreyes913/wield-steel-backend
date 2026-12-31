"""The coach's weight unit, and body weight with decimals."""

import pytest

from .conftest import add_athlete, add_lift, ok


def test_weight_unit_is_unset_until_chosen(make_coach, sql):
    coach = make_coach()
    assert ok(coach.get("/me"))["weight_unit"] is None
    assert ok(coach.put("/me", {"weight_unit": "lb"}))["weight_unit"] == "lb"
    assert ok(coach.get("/me/export"))["coach"]["weight_unit"] == "lb"
    assert ok(coach.put("/me", {"first_name": "Sam"}))["weight_unit"] == "lb"
    assert coach.put("/me", {"weight_unit": None})[0] == 409
    assert coach.put("/me", {"weight_unit": "kg"})[0] == 409


@pytest.mark.parametrize("value", ["KG", "stone", "", 1, True, ["kg"]])
def test_other_units_are_refused(make_coach, value):
    coach = make_coach()
    code, body = coach.put("/me", {"weight_unit": value})
    assert code == 400 and "weight_unit" in body["error"]
    assert ok(coach.get("/me"))["weight_unit"] is None


def test_choosing_a_first_unit_changes_no_number(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach, "Ann", height=64)
    lift = add_lift(coach, athlete, body_weight=80.5)
    before = ok(coach.get(f"/lifts/{lift}"))
    ok(coach.put("/me", {"weight_unit": "lb"}))
    assert ok(coach.get(f"/lifts/{lift}")) == before
    assert ok(coach.get(f"/athletes/{athlete}"))["height"] == 64


def test_body_weight_takes_decimals_everywhere(make_coach, sql):
    coach = make_coach()
    athlete = add_athlete(coach)
    lift = add_lift(coach, athlete, body_weight=80.5)
    assert ok(coach.get(f"/lifts/{lift}"))["body_weight"] == 80.5
    assert ok(coach.get(f"/athletes/{athlete}/lifts"))[0]["body_weight"] == 80.5
    assert ok(coach.get(f"/athletes/{athlete}/progress/body-weight"))[0]["body_weight"] == 80.5
    assert ok(coach.get(f"/athletes/{athlete}/export"))["lifts"][0]["body_weight"] == 80.5
    assert ok(coach.put(f"/lifts/{lift}", {"body_weight": "81.25"}))["body_weight"] == 81.25
    assert "body_weight_decimal" not in ok(coach.get(f"/lifts/{lift}"))
    assert ok(coach.put(f"/lifts/{lift}", {"body_weight": None}))["body_weight"] is None
    # The old integer column is left alone.
    assert sql("SELECT body_weight FROM workout.lift")[0][0] is None


@pytest.mark.parametrize("value", [-1, -0.5, "heavy", True, float("inf")])
def test_bad_body_weights_are_refused(make_coach, value):
    coach = make_coach()
    athlete = add_athlete(coach)
    code, body = coach.post(f"/athletes/{athlete}/lifts", {"date": "2026-01-05", "body_weight": value})
    assert code == 400 and body["error"].startswith("body_weight")
    lift = add_lift(coach, athlete, body_weight=80)
    code, body = coach.put(f"/lifts/{lift}", {"body_weight": value})
    assert code == 400 and body["error"].startswith("body_weight")
    assert ok(coach.get(f"/lifts/{lift}"))["body_weight"] == 80
