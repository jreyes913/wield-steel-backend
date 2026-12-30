"""The roster numbers (src/roster.py, no database) and GET /roster."""

from datetime import date, timedelta

from src.roster import athlete_stats, recent_bests

from .conftest import add_athlete, add_lift, add_program, ok

TODAY = date(2026, 6, 30)


def row(days_back, weight=100.0, reps=5, rir=0, exercise=1, target=None, lift=None):
    return {
        "lift_id": lift or days_back, "date": TODAY - timedelta(days=days_back),
        "exercise_id": exercise, "exercise_name": f"Ex {exercise}",
        "weight": weight, "reps": reps, "rir": rir, "target_reps": target,
    }


def stats(rows, last=None, lift_dates=None):
    dates = lift_dates if lift_dates is not None else sorted({r["date"] for r in rows})
    return athlete_stats(TODAY, last or (max(dates) if dates else None), dates, rows)


def test_an_athlete_with_nothing():
    assert athlete_stats(TODAY, None, [], []) == {
        "last_session": None, "days_since_last": None, "sessions_7d": 0, "main_exercise": None,
        "trend_pct": None, "completion_pct": None, "planned_sets": 0, "performed_sets": 0,
        "flags": ["inactive"],
    }


def test_inactive_after_ten_days():
    assert stats([row(9)])["flags"] == []
    assert stats([row(10)])["flags"] == ["inactive"]


def test_sessions_in_the_last_seven_days_count_lifts():
    dates = [TODAY, TODAY, TODAY - timedelta(6), TODAY - timedelta(7)]
    assert stats([], lift_dates=dates)["sessions_7d"] == 3


def test_main_exercise_is_the_one_done_on_most_days():
    rows = [row(1, exercise=1), row(1, exercise=1), row(1, exercise=1),
            row(2, exercise=2), row(3, exercise=2),
            row(56, exercise=3), row(57, exercise=3), row(58, exercise=3),  # 56+ days ago don't count
            row(4, exercise=4, reps=None, target=5), row(5, exercise=4, reps=None, target=5),
            row(6, exercise=4, reps=None, target=5)]  # planned, never done
    assert stats(rows)["main_exercise"] == {"id": 2, "name": "Ex 2"}


def test_trend_compares_the_last_28_days_with_the_28_before():
    got = stats([row(0, weight=90), row(28, weight=100), row(55, weight=80)])
    assert got["trend_pct"] == -10.0 and "declining" in got["flags"]
    assert stats([row(0, weight=96), row(28, weight=100)])["flags"] == []
    assert stats([row(0, weight=95), row(28, weight=100)])["flags"] == ["declining"]  # -5 exactly
    assert stats([row(0), row(27)])["trend_pct"] is None      # nothing before
    assert stats([row(28), row(40)])["trend_pct"] is None     # nothing recent
    assert stats([row(0, rir=None), row(28)])["trend_pct"] is None  # no estimate without RIR


def test_completion_counts_planned_sets_of_the_last_28_days():
    rows = [row(1, target=5), row(1, target=5), row(1, target=5), row(1, reps=None, target=5),
            row(1),                          # not planned
            row(28, reps=None, target=5)]    # too old
    got = stats(rows)
    assert (got["performed_sets"], got["planned_sets"], got["completion_pct"]) == (3, 4, 75.0)
    assert got["flags"] == ["low_completion"]
    assert stats([row(1, target=5)] * 4 + [row(1, reps=None, target=5)])["flags"] == []  # 80%
    assert stats([row(1)])["completion_pct"] is None


def test_future_lifts_are_ignored():
    rows = [row(-3, weight=500, target=5)]
    got = athlete_stats(TODAY, None, [TODAY + timedelta(3)], rows)
    assert (got["sessions_7d"], got["main_exercise"], got["planned_sets"]) == (0, None, 0)


def test_recent_bests():
    rows = [row(1, weight=100, reps=5), row(2, weight=120, reps=1), row(3, weight=50, exercise=2)]
    first, second = recent_bests(TODAY, rows)
    assert first["exercise"]["id"] == 1 and first["days"] == 2
    assert (first["top_weight"], first["top_reps"]) == (120, 1)
    assert first["best_e1rm"] == 124.0 and first["e1rm_date"] == TODAY - timedelta(2)
    assert second["days"] == 1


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
    assert entries[1]["stats"]["flags"] == [] and entries[1]["stats"]["sessions_7d"] == 1
    assert entries[1]["stats"]["main_exercise"] == {"id": 1, "name": "Bench Press"}
    one = ok(coach.get(f"/athletes/{fine}"))
    assert one["stats"] == entries[1]["stats"] and one["recent_bests"][0]["top_weight"] == 225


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
