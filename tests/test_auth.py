"""Who may call at all, and whose data they reach."""

import re

from src.routes import ROUTES

from .conftest import Caller, add_athlete, add_lift, add_program, ok, subsets_of


def all_counts(sql):
    tables = [r[0] for r in sql("SELECT name FROM workout.sqlite_master WHERE type = 'table'")]
    return {t: sql(f"SELECT COUNT(*) FROM workout.{t}")[0][0] for t in tables}


def test_signed_in_without_a_coach_row_gets_403_and_creates_nothing(make_coach, sql):
    make_coach()
    former = Caller("sub-former-athlete", "former")
    before = all_counts(sql)
    for method, _, _, pattern in ROUTES:
        path = pattern.replace("{id}", "1").replace("{undo_id}", "00000000-0000-0000-0000-000000000000")
        code, body = former.call(method, path, {})
        assert (code, body) == (403, {"error": "This account isn't set up as a coach"}), (method, pattern)
    assert all_counts(sql) == before


def test_not_signed_in_is_401():
    from src.app import handler
    event = {"rawPath": "/me", "requestContext": {"http": {"method": "GET"}}}
    assert handler(event, None)["statusCode"] == 401


def build_everything(coach):
    athlete = add_athlete(coach)
    program, day = add_program(coach)
    ok(coach.put(f"/programs/{program}/athletes", {"athlete_ids": [athlete]}))
    lift = add_lift(coach, athlete)
    detail = ok(coach.get(f"/lifts/{lift}"))
    program_detail = ok(coach.get(f"/programs/{program}"))
    pset = program_detail["days"][0]["sets"][0]
    note = ok(coach.post(f"/athletes/{athlete}/notes", {"body": "private"}), 201)["id"]
    group = ok(coach.post("/coach-groups", {"name": "G", "athlete_ids": [athlete]}), 201)["id"]
    return {
        "athlete": athlete, "program": program, "day": day, "lift": lift,
        "set": detail["sets"][0]["id"], "subset": subsets_of(detail)[0]["id"],
        "pset": pset["id"], "psubset": pset["subsets"][0]["id"], "note": note, "group": group,
    }


# Which of the things above each {id} route takes, and a body that would be accepted from the owner.
BODIES = {
    ("PUT", "/athletes/{id}"): {"first_name": "Stolen"},
    ("DELETE", "/athletes/{id}"): {"confirm": "Ann"},
    ("POST", "/athletes/{id}/lifts"): {"date": "2026-02-01"},
    ("POST", "/athletes/{id}/notes"): {"body": "hi"},
    ("PUT", "/notes/{id}"): {"body": "hi"},
    ("PUT", "/lifts/{id}"): {"date": "2026-02-01"},
    ("POST", "/lifts/{id}/sets"): {"position": 2},
    ("POST", "/lifts/{id}/apply"): {"program_day_id": 1},
    ("PUT", "/lifts/{id}/results"): {"subsets": [{"id": 1, "reps": 1, "rir": 1, "weight": 1}]},
    ("POST", "/sets/{id}/subsets"): {"exercise_id": 1, "position": 2},
    ("PUT", "/subsets/{id}"): {"reps": 1},
    ("PUT", "/programs/{id}"): {"name": "Stolen"},
    ("PUT", "/programs/{id}/athletes"): {"athlete_ids": []},
    ("POST", "/programs/{id}/days"): {"name": "x"},
    ("PUT", "/program-days/{id}"): {"name": "x"},
    ("POST", "/program-days/{id}/sets"): {"position": 2},
    ("POST", "/program-sets/{id}/subsets"): {"exercise_id": 1, "position": 2},
    ("PUT", "/program-subsets/{id}"): {"reps": 1},
    ("PUT", "/coach-groups/{id}"): {"name": "Stolen"},
    ("POST", "/lifts/{id}/sets/delete"): {"set_ids": [1]},
    ("POST", "/program-days/{id}/sets/delete"): {"set_ids": [1]},
}
PREFIXES = {
    "/athletes": "athlete", "/notes": "note", "/lifts": "lift", "/sets": "set", "/subsets": "subset",
    "/programs": "program", "/program-days": "day", "/program-sets": "pset",
    "/program-subsets": "psubset", "/coach-groups": "group",
}


def test_another_coach_gets_404_on_every_route_that_takes_an_id(make_coach, sql):
    owner, other = make_coach("owner"), make_coach("other")
    ids = build_everything(owner)
    before = all_counts(sql)
    checked = 0
    for method, _, _, pattern in ROUTES:
        if "{id}" not in pattern:
            continue
        prefix = re.match(r"/[a-z-]+", pattern).group()
        path = pattern.replace("{id}", str(ids[PREFIXES[prefix]]))
        query = {"exercise_id": "1"} if pattern.endswith("/strength") else None
        code, body = other.call(method, path, BODIES.get((method, pattern)), query=query)
        assert code == 404, (method, pattern, code, body)
        checked += 1
    assert checked == sum("{id}" in r[3] for r in ROUTES) > 30
    after = all_counts(sql)
    after.pop("rate_limit"), before.pop("rate_limit")
    assert after == before
    # And nothing of the owner's shows up in the other coach's lists.
    for path in ("/athletes", "/roster", "/programs", "/coach-groups"):
        assert ok(other.get(path)) == [], path
    assert ok(other.get("/me/export"))["athletes"] == []


def test_another_coachs_ids_in_a_body_are_refused(make_coach):
    owner, other = make_coach("owner"), make_coach("other")
    theirs = build_everything(owner)
    mine = build_everything(other)
    assert other.post(f"/lifts/{mine['lift']}/apply", {"program_day_id": theirs["day"]})[0] == 404
    assert other.post(f"/athletes/{mine['athlete']}/lifts",
                      {"date": "2026-02-01", "program_day_id": theirs["day"]})[0] == 404
    assert other.put(f"/programs/{mine['program']}/athletes", {"athlete_ids": [theirs["athlete"]]})[0] == 404
    assert other.put(f"/coach-groups/{mine['group']}", {"athlete_ids": [theirs["athlete"]]})[0] == 404
    assert other.post("/coach-groups", {"name": "H", "athlete_ids": [theirs["athlete"]]})[0] == 404
    assert other.post(f"/athletes/{mine['athlete']}/notes",
                      {"body": "x", "lift_id": theirs["lift"]})[0] == 404
    assert other.put(f"/lifts/{mine['lift']}/results",
                     {"subsets": [{"id": theirs["subset"], "reps": 1, "rir": 1, "weight": 1}]})[0] == 404
    # The lift that failed to be created left nothing behind.
    assert len(ok(other.get(f"/athletes/{mine['athlete']}/lifts"))) == 1
    assert ok(owner.get(f"/athletes/{theirs['athlete']}/programs"))[0]["id"] == theirs["program"]


def test_me_is_the_coach_and_only_their_own_settings_change(make_coach):
    coach = make_coach("Coach")
    assert ok(coach.get("/me")) == {"id": coach.id, "first_name": "Coach", "last_name": None, "weight_unit": None, "converting": None}
    assert ok(coach.put("/me", {"last_name": "Carter"}))["last_name"] == "Carter"
    assert coach.put("/me", {"username": "x"})[0] == 400
