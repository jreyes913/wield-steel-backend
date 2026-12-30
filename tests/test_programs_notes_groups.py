"""Program assignments, private notes and coach groups."""

from .conftest import add_athlete, add_lift, add_program, ok


def test_assignments_are_replaced_and_listed(make_coach, sql):
    coach = make_coach()
    a, b = add_athlete(coach, "A"), add_athlete(coach, "B")
    program, day = add_program(coach)
    url = f"/programs/{program}/athletes"
    assert ok(coach.put(url, {"athlete_ids": [b, a, a]})) == {"athlete_ids": sorted([a, b])}
    assert ok(coach.get("/programs"))[0]["athlete_ids"] == sorted([a, b])
    assert ok(coach.get(f"/programs/{program}"))["athlete_ids"] == sorted([a, b])
    ok(coach.put(url, {"athlete_ids": [b]}))
    assert ok(coach.get(f"/athletes/{a}/programs")) == []
    [got] = ok(coach.get(f"/athletes/{b}/programs"))
    assert got["days"] == [{"id": day, "name": "Day 1"}]
    assert coach.put(url, {"athlete_ids": ["1"]})[0] == 400
    ok(coach.delete(f"/programs/{program}"))
    assert sql("SELECT COUNT(*) FROM workout.program_assignment")[0][0] == 0


def test_notes(make_coach):
    coach = make_coach()
    a, b = add_athlete(coach, "A"), add_athlete(coach, "B")
    lift = add_lift(coach, a)
    other_lift = add_lift(coach, b)
    url = f"/athletes/{a}/notes"
    general = ok(coach.post(url, {"body": "knee"}), 201)
    on_lift = ok(coach.post(url, {"body": "tired", "lift_id": lift}), 201)
    assert on_lift["lift_date"] == "2026-01-05" and general["lift_id"] is None
    assert coach.post(url, {"body": "x", "lift_id": other_lift})[0] == 404  # another athlete's lift
    assert coach.post(url, {"body": " "})[0] == 400
    assert coach.post(url, {"body": "x" * 4001})[0] == 400
    assert ok(coach.put(f"/notes/{general['id']}", {"body": "knee better"}))["body"] == "knee better"
    ok(coach.delete(f"/lifts/{lift}"))  # the note stays, no longer tied to a lift
    notes = ok(coach.get(url))
    assert {(n["body"], n["lift_id"]) for n in notes} == {("knee better", None), ("tired", None)}
    ok(coach.delete(f"/notes/{general['id']}"))
    assert len(ok(coach.get(url))) == 1
    assert ok(coach.get(f"/athletes/{b}/notes")) == []


def test_groups(make_coach):
    coach = make_coach()
    a, b = add_athlete(coach, "A"), add_athlete(coach, "B")
    group = ok(coach.post("/coach-groups", {"name": "Power", "athlete_ids": [a]}), 201)
    url = f"/coach-groups/{group['id']}"
    assert ok(coach.put(url, {"athlete_ids": [b, a, b]}))["athlete_ids"] == sorted([a, b])
    assert ok(coach.put(url, {"name": "Lifters"}))["name"] == "Lifters"
    assert ok(coach.get("/coach-groups")) == [{"id": group["id"], "name": "Lifters", "athlete_ids": sorted([a, b])}]
    assert coach.post("/coach-groups", {"name": "lifters"})[0] == 409
    assert coach.post("/coach-groups", {"name": "x" * 41})[0] == 400
    assert coach.put(url, {})[0] == 400
    ok(coach.delete(url))
    assert ok(coach.get("/coach-groups")) == []
    assert len(ok(coach.get("/athletes"))) == 2
