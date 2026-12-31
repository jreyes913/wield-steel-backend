"""Changing the unit converts the stored numbers once, and only the coach's own."""

import pytest

from src import conversion

from .conftest import add_athlete, add_lift, add_program, ok, subsets_of


def build(coach, unit="lb"):
    athlete = add_athlete(coach, "Ann", height=73)
    lift = add_lift(coach, athlete, body_weight=181.5, sets=((5, 2, 225), (8, 1, 0)))
    program, day = add_program(coach, weight=135)
    add_program(coach, percent_1rm=80, name="Percent")
    planned = ok(coach.post(f"/athletes/{athlete}/lifts", {"date": "2026-01-06", "program_day_id": day}), 201)
    if unit:
        ok(coach.put("/me", {"weight_unit": unit}))
    return athlete, lift, program, planned["id"]


def numbers(coach, ids):
    athlete, lift, program, planned = ids
    logged = ok(coach.get(f"/lifts/{lift}"))
    return (
        [s["weight"] for s in subsets_of(logged)], logged["body_weight"],
        subsets_of(ok(coach.get(f"/lifts/{planned}")))[0]["target_weight"],
        ok(coach.get(f"/programs/{program}"))["days"][0]["sets"][0]["subsets"][0]["weight"],
        ok(coach.get(f"/athletes/{athlete}"))["height"],
    )


def change(coach, to, **body):
    return coach.post("/me/weight-unit", {"to": to, "convert": True, **body})


def test_converting_changes_every_number_of_this_coach_only(make_coach, sql):
    coach, other = make_coach("a"), make_coach("b")
    ids, theirs = build(coach), build(other)
    untouched = numbers(other, theirs)
    assert ok(coach.get("/me/weight-unit")) == {
        "weight_unit": "lb", "weights": 4, "body_weights": 1, "heights": 1}

    assert ok(change(coach, "kg")) == {"done": True, "weight_unit": "kg"}

    weights, body, target, planned, height = numbers(coach, ids)
    assert weights == [102.0583, 0] and body == 82.3270 and target == planned == 61.2350
    assert height == 185
    assert numbers(other, theirs) == untouched
    assert ok(coach.get("/me"))["weight_unit"] == "kg"
    assert sql("SELECT percent_1rm FROM workout.program_exercise_subset WHERE percent_1rm IS NOT NULL")[0][0] == 80


def test_switching_back_and_forth_shows_the_same_numbers(make_coach):
    coach = make_coach()
    ids = build(coach)
    for _ in range(20):
        ok(change(coach, "kg"))
        ok(change(coach, "lb"))
    weights, body, target, planned, height = numbers(coach, ids)
    assert [round(w, 2) for w in weights] == [225, 0]
    assert (round(body, 2), round(target, 2), round(planned, 2), height) == (181.5, 135, 135, 73)


@pytest.mark.parametrize("stop_after", range(1, 9))
def test_a_stopped_conversion_resumes_without_converting_twice(make_coach, monkeypatch, stop_after):
    coach = make_coach()
    ids = build(coach)
    monkeypatch.setattr(conversion, "BATCH", 1)
    real, calls = conversion._batch, []

    def stop(tx, me):
        calls.append(1)
        if len(calls) > stop_after:
            raise RuntimeError("stopped")
        return real(tx, me)

    monkeypatch.setattr(conversion, "_batch", stop)
    assert change(coach, "kg")[0] == 500
    assert ok(coach.get("/me"))["converting"] == "kg"
    monkeypatch.setattr(conversion, "_batch", real)

    ok(change(coach, "kg"))

    assert numbers(coach, ids) == ([102.0583, 0], 82.3270, 61.2350, 61.2350, 185)


def test_out_of_time_answers_202_and_blocks_other_changes(make_coach, monkeypatch):
    coach = make_coach()
    ids = build(coach)
    monkeypatch.setattr("src.routes.profile.DELETE_TIME_BUDGET_SECONDS", -1)
    code, body = change(coach, "kg")
    assert code == 202 and body["done"] is False
    code, body = coach.post("/athletes", {"first_name": "Bo"})
    assert code == 409 and "converted" in body["error"]
    assert change(coach, "lb")[0] == 409
    monkeypatch.setattr("src.routes.profile.DELETE_TIME_BUDGET_SECONDS", 20)
    ok(change(coach, "kg"))
    assert numbers(coach, ids)[1] == 82.3270


def test_undo_copies_are_erased(make_coach):
    coach = make_coach()
    _, lift, _, _ = build(coach)
    undo = ok(coach.delete(f"/lifts/{lift}"))["undo_id"]
    ok(change(coach, "kg"))
    assert coach.post(f"/undo/{undo}")[0] == 404


def test_relabelling_needs_confirmation_and_changes_no_number(make_coach):
    coach = make_coach()
    ids = build(coach)
    before = numbers(coach, ids)
    assert coach.post("/me/weight-unit", {"to": "kg", "convert": False})[0] == 400
    ok(coach.post("/me/weight-unit", {"to": "kg", "convert": False, "confirm": "kg"}))
    assert numbers(coach, ids) == before and ok(coach.get("/me"))["weight_unit"] == "kg"


def test_a_first_unit_is_only_declared(make_coach):
    coach = make_coach()
    ids = build(coach, unit=None)
    before = numbers(coach, ids)
    ok(change(coach, "kg"))
    assert numbers(coach, ids) == before


def test_a_screen_showing_the_old_unit_cannot_save(make_coach):
    coach = make_coach()
    _, lift, _, _ = build(coach)
    ok(change(coach, "kg"))
    code, body = coach.put(f"/lifts/{lift}", {"body_weight": 180, "weight_unit": "lb"})
    assert code == 409 and "Reload" in body["error"]
    ok(coach.put(f"/lifts/{lift}", {"body_weight": 80, "weight_unit": "kg"}))
    ok(coach.put(f"/lifts/{lift}", {"body_weight": 80}))  # an older frontend sends none
