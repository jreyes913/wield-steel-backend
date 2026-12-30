"""Athlete records: fields, archiving, export and deletion."""

from src.routes import athletes

from .conftest import add_athlete, add_lift, add_program, ok


def count(sql, table, where="1=1"):
    return sql(f"SELECT COUNT(*) FROM workout.{table} WHERE {where}")[0][0]


def test_create_update_and_validate(make_coach):
    coach = make_coach()
    assert coach.post("/athletes", {})[0] == 400
    assert coach.post("/athletes", {"first_name": "  "})[0] == 400
    assert coach.post("/athletes", {"first_name": "A", "dob": "soon"})[0] == 400
    made = ok(coach.post("/athletes", {"first_name": " Ann ", "dob": "2010-04-01", "height": 64}), 201)
    assert (made["name"], made["dob"], made["height"], made["archived"]) == ("Ann", "2010-04-01", 64, False)
    url = f"/athletes/{made['id']}"
    assert ok(coach.put(url, {"last_name": "Lee", "gender": "Female"}))["name"] == "Ann Lee"
    assert coach.put(url, {"first_name": None})[0] == 400
    assert coach.put(url, {})[0] == 400


def test_archiving_hides_from_the_roster_and_is_reversible(make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    add_lift(coach, athlete)
    assert ok(coach.put(f"/athletes/{athlete}", {"archived": True}))["archived"] is True
    assert ok(coach.get("/roster")) == []
    assert [a["archived"] for a in ok(coach.get("/athletes"))] == [True]
    assert len(ok(coach.get(f"/athletes/{athlete}/lifts"))) == 1
    ok(coach.put(f"/athletes/{athlete}", {"archived": False}))
    assert len(ok(coach.get("/roster"))) == 1


def everything_for(coach, name):
    athlete = add_athlete(coach, name, last_name="Lee")
    program, day = add_program(coach, name=name)
    ok(coach.put(f"/programs/{program}/athletes", {"athlete_ids": [athlete]}))
    lift = add_lift(coach, athlete)
    ok(coach.post(f"/athletes/{athlete}/notes", {"body": f"note on {name}", "lift_id": lift}), 201)
    ok(coach.post(f"/athletes/{athlete}/notes", {"body": "general"}), 201)
    ok(coach.post("/coach-groups", {"name": name, "athlete_ids": [athlete]}), 201)
    return athlete


def test_delete_athlete_removes_their_data_but_not_programs(make_coach, sql):
    coach = make_coach()
    ann, bob = everything_for(coach, "Ann"), everything_for(coach, "Bob")
    assert coach.delete(f"/athletes/{ann}", {})[0] == 400
    assert coach.delete(f"/athletes/{ann}", {"confirm": "Ann"})[0] == 400
    assert coach.delete(f"/athletes/{ann}", {"confirm": " ann  LEE "}) == (200, {"done": True})
    assert coach.get(f"/athletes/{ann}")[0] == 404
    for table in ("lift", "athlete_note", "program_assignment", "coach_group_member"):
        assert count(sql, table, f"athlete_id = {ann}") == 0, table
        assert count(sql, table, f"athlete_id = {bob}") > 0, table
    assert count(sql, "exercise_set") == 1 and count(sql, "exercise_subset") == 1
    assert count(sql, "program") == 2 and count(sql, "coach_group") == 2


def test_delete_athlete_in_rounds_when_out_of_time(make_coach, sql, monkeypatch):
    coach = make_coach()
    athlete = everything_for(coach, "Ann")
    add_lift(coach, athlete)
    ticks = iter(range(1000))
    monkeypatch.setattr(athletes.time, "monotonic",
                        lambda: next(ticks) * (athletes.DELETE_TIME_BUDGET_SECONDS / 2.5))
    code, body = coach.delete(f"/athletes/{athlete}", {"confirm": "Ann Lee"})
    assert (code, body["done"]) == (202, False)
    assert count(sql, "athlete") == 1  # the record goes last
    monkeypatch.setattr(athletes.time, "monotonic", lambda: 0.0)
    assert coach.delete(f"/athletes/{athlete}", {"confirm": "Ann Lee"}) == (200, {"done": True})
    assert count(sql, "athlete") == count(sql, "lift") == 0


def test_athlete_export_has_their_data_only(make_coach):
    coach = make_coach()
    ann = everything_for(coach, "Ann")
    everything_for(coach, "Bob")
    data = ok(coach.get(f"/athletes/{ann}/export"))
    assert data["profile"]["name"] == "Ann Lee"
    assert data["lifts"][0]["sets"][0]["subsets"][0]["weight"] == 225
    assert [p["name"] for p in data["assigned_programs"]] == ["Ann"] and data["groups"] == ["Ann"]
    assert len(data["notes"]) == 2
    assert "Bob" not in str(data) and "sub" not in data["profile"]
