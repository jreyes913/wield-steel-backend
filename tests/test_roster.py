"""The roster line (src/roster.py, no database) and GET /roster."""

from datetime import date, timedelta

from src.roster import athlete_stats

from .conftest import add_athlete, add_lift, add_program, ok

TODAY = date(2026, 6, 30)


def test_an_athlete_with_nothing():
    assert athlete_stats(TODAY, None) == {"last_session": None, "days_since_last": None, "flags": ["inactive"]}


def test_inactive_after_ten_days():
    assert athlete_stats(TODAY, TODAY - timedelta(9))["flags"] == []
    assert athlete_stats(TODAY, TODAY - timedelta(10))["flags"] == ["inactive"]


# ---------- The endpoint ----------

def today():
    return date.today().isoformat()


def test_roster_lists_active_athletes_flagged_first(make_coach):
    coach = make_coach()
    fine = add_athlete(coach, "Aaron")
    idle = add_athlete(coach, "Zed")
    gone = add_athlete(coach, "Gone")
    ok(coach.put(f"/athletes/{gone}", {"archived": True}))
    add_lift(coach, fine, today())
    entries = ok(coach.get("/roster"))
    assert [e["athlete"]["id"] for e in entries] == [idle, fine]
    assert entries[0]["stats"]["flags"] == ["inactive"] and entries[0]["stats"]["last_session"] is None
    assert entries[1]["stats"] == {"last_session": today(), "days_since_last": 0, "flags": []}
    one = ok(coach.get(f"/athletes/{fine}"))
    assert one["stats"] == entries[1]["stats"]


def test_roster_uses_the_same_number_of_queries_for_any_number_of_athletes(make_coach, fake_db):
    coach = make_coach()

    def queries():
        fake_db.statements = 0
        ok(coach.get("/roster"))
        return fake_db.statements

    _, day = add_program(coach)
    add_lift(coach, add_athlete(coach, "a"), today())
    few = queries()
    for name in "bcdefg":
        athlete = add_athlete(coach, name)
        add_lift(coach, athlete, today())
        ok(coach.post(f"/athletes/{athlete}/lifts", {"date": today(), "program_day_id": day}), 201)
    assert queries() == few


def test_today_comes_from_the_browser_within_a_day(make_coach):
    coach = make_coach()
    yesterday = (date.today() - timedelta(1)).isoformat()
    assert coach.get("/roster", query={"today": yesterday})[0] == 200
    assert coach.get("/roster", query={"today": "2001-01-01"})[0] == 400
