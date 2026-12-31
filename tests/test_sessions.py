"""Planned and performed work: applying a program day, saving results, last results."""

from .conftest import add_athlete, add_lift, add_program, ok, subsets_of


def log(coach, athlete, day_id, date="2026-03-10"):
    return ok(coach.post(f"/athletes/{athlete}/lifts", {"date": date, "program_day_id": day_id}), 201)


def detail(coach, lift_id):
    return ok(coach.get(f"/lifts/{lift_id}"))


def result(sub, reps=8, rir=2, weight=100):
    return {"id": sub["id"], "reps": reps, "rir": rir, "weight": weight}


def test_apply_puts_the_plan_in_targets_and_leaves_results_empty(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    _, day = add_program(coach, sets=2, reps=5, rir=2, weight=200)
    lift = log(coach, athlete, day)
    assert (lift["program_lift_id"], lift["program_name"], lift["program_day_name"]) == (day, "Push", "Day 1")
    subs = subsets_of(detail(coach, lift["id"]))
    assert len(subs) == 2
    for sub in subs:
        assert (sub["target_reps"], sub["target_rir"], sub["target_weight"]) == (5, 2, 200)
        assert (sub["reps"], sub["rir"], sub["weight"]) == (None, None, None)
    # Unfinished sets don't count as done anywhere.
    day_range = {"start": "2000-01-01", "end": "2100-01-01"}
    assert coach.post("/exports/data", {"athlete_ids": [athlete], **day_range})[0] == 409


def test_targets_do_not_follow_the_program(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    program, day = add_program(coach, reps=5, weight=200)
    lift = log(coach, athlete, day)
    planned = ok(coach.get(f"/programs/{program}"))["days"][0]["sets"][0]["subsets"][0]
    ok(coach.put(f"/program-subsets/{planned['id']}", {"reps": 12, "weight": 50}))
    ok(coach.put(f"/programs/{program}", {"name": "Renamed"}))
    ok(coach.delete(f"/programs/{program}"))
    after = detail(coach, lift["id"])
    assert (after["program_name"], after["program_day_name"]) == ("Push", "Day 1")
    assert [(s["target_reps"], s["target_weight"]) for s in subsets_of(after)] == [(5, 200)]


def test_a_second_program_day_is_409(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    _, day = add_program(coach)
    _, other_day = add_program(coach, name="Pull")
    lift = log(coach, athlete, day)
    assert coach.post(f"/lifts/{lift['id']}/apply", {"program_day_id": other_day})[0] == 409
    assert len(detail(coach, lift["id"])["sets"]) == 1
    ok(coach.post(f"/lifts/{lift['id']}/apply", {"program_day_id": day}), 201)  # the same day again
    assert len(detail(coach, lift["id"])["sets"]) == 2


def test_percentage_weights_use_the_best_estimate_of_the_last_90_days(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    add_lift(coach, athlete, "2025-12-09", sets=((10, 0, 500),))   # 91 days before: too old
    add_lift(coach, athlete, "2025-12-10", sets=((5, 1, 200),))    # 90 days before: 240
    add_lift(coach, athlete, "2026-02-01", sets=((3, 0, 200), (8, 8, 400)))  # 220; RIR 8 doesn't count
    add_lift(coach, athlete, "2026-03-10", sets=((10, 0, 500),))   # the same day isn't "before"
    add_lift(coach, athlete, "2026-03-11", sets=((10, 0, 500),))   # later
    _, day = add_program(coach, percent_1rm=75)
    lift = log(coach, athlete, day)
    assert [s["target_weight"] for s in subsets_of(detail(coach, lift["id"]))] == [180.0]


def test_percentage_with_no_estimate_leaves_the_weight_empty(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    _, day = add_program(coach, reps=5, percent_1rm=80)
    lift = log(coach, athlete, day)
    assert [(s["target_reps"], s["target_weight"]) for s in subsets_of(detail(coach, lift["id"]))] == [(5, None)]


def test_weight_and_percentage_together_are_refused(make_coach):
    coach = make_coach()
    _, day = add_program(coach, weight=100)
    subset = {"exercise_id": 1, "position": 1, "weight": 100, "percent_1rm": 70}
    assert coach.post(f"/program-days/{day}/sets", {"position": 9, "subsets": [subset]})[0] == 400
    program = ok(coach.get("/programs"))[0]["id"]
    planned = ok(coach.get(f"/programs/{program}"))["days"][0]["sets"][0]
    assert len(ok(coach.get(f"/programs/{program}"))["days"][0]["sets"]) == 1  # nothing half-saved
    sub = planned["subsets"][0]["id"]
    assert coach.put(f"/program-subsets/{sub}", {"percent_1rm": 70})[0] == 400  # weight is still there
    assert ok(coach.put(f"/program-subsets/{sub}", {"percent_1rm": 70, "weight": None}))["weight"] is None
    assert coach.put(f"/program-subsets/{sub}", {"weight": 5})[0] == 400
    assert coach.put(f"/program-subsets/{sub}", {"percent_1rm": 0})[0] == 400


def test_results_save_together_and_can_clear(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    _, day = add_program(coach, sets=2)
    lift = log(coach, athlete, day)
    a, b = subsets_of(detail(coach, lift["id"]))
    saved = ok(coach.put(f"/lifts/{lift['id']}/results", {"subsets": [result(a), result(b, None, None, None)]}))
    assert [(s["reps"], s["weight"], s["target_reps"]) for s in subsets_of(saved)] == [(8, 100, 8), (None, None, 8)]


def test_results_reject_another_lifts_ids_and_save_nothing(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    _, day = add_program(coach)
    one, two = log(coach, athlete, day), log(coach, athlete, day, "2026-03-12")
    mine, = subsets_of(detail(coach, one["id"]))
    theirs, = subsets_of(detail(coach, two["id"]))
    url = f"/lifts/{one['id']}/results"
    assert coach.put(url, {"subsets": [result(mine), result(theirs)]})[0] == 404
    assert coach.put(url, {"subsets": [result(mine), result(mine)]})[0] == 400
    assert coach.put(url, {"subsets": [{"id": mine["id"], "reps": 5}]})[0] == 400
    assert coach.put(url, {"subsets": [result(mine, reps=-1)]})[0] == 400
    assert coach.put(url, {"subsets": []})[0] == 400
    for lift in (one, two):
        assert subsets_of(detail(coach, lift["id"]))[0]["reps"] is None


def test_lift_shows_who_it_is_for_and_their_last_results(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach, "Ann", last_name="Lee")
    add_lift(coach, athlete, "2026-01-01", sets=((5, 2, 100),))
    last = add_lift(coach, athlete, "2026-02-01", sets=((5, 1, 110), (4, 0, 115)))
    _, day = add_program(coach)
    log(coach, athlete, day, "2026-02-15")  # planned but never done: not a "last result"
    add_lift(coach, add_athlete(coach, "Bob"), "2026-02-20", sets=((1, 0, 999),))
    today = add_lift(coach, athlete, "2026-03-01", sets=((1, 0, 120),))
    got = detail(coach, today)
    assert got["athlete"] == {"id": athlete, "name": "Ann Lee"}
    assert got["previous"] == [{
        "exercise_id": 1, "lift_id": last, "date": "2026-02-01",
        "sets": [{"reps": 5, "rir": 1, "weight": 110}, {"reps": 4, "rir": 0, "weight": 115}],
    }]
