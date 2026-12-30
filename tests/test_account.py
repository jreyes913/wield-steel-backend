"""GET /me/export and DELETE /me."""

import json

from botocore.exceptions import ClientError

from src import auth
from src.routes import account

from .conftest import add_athlete, add_lift, ok
from .test_athletes import count, everything_for

TABLES = ("coach", "athlete", "lift", "exercise_set", "exercise_subset", "program", "program_lift",
          "program_exercise_set", "program_exercise_subset", "program_assignment", "athlete_note",
          "coach_group", "coach_group_member", "rate_limit")


def test_export_has_everything_and_no_sign_in_ids(make_coach):
    coach, other = make_coach("me"), make_coach("other")
    everything_for(coach, "Ann")
    everything_for(other, "Secret")
    data = ok(coach.get("/me/export"))
    assert data["coach"]["first_name"] == "me"
    [ann] = data["athletes"]
    assert ann["profile"]["name"] == "Ann Lee" and len(ann["lifts"]) == 1 and len(ann["notes"]) == 2
    assert data["programs"][0]["assigned_to"] == ["Ann Lee"]
    assert data["programs"][0]["days"][0]["sets"][0]["subsets"][0]["reps"] == 8
    assert data["groups"] == [{"name": "Ann", "athletes": ["Ann Lee"]}]
    text = json.dumps(data)
    assert "cognito_sub" not in text and "sub-" not in text and "Secret" not in text


def test_delete_needs_the_word_DELETE(make_coach, sql, fake_db):
    coach = make_coach()
    everything_for(coach, "Ann")
    for body in ({}, {"confirm": "delete"}, {"confirm": "coach"}):
        assert coach.delete("/me", body)[0] == 400
    assert count(sql, "lift") == 1 and fake_db.cognito.deleted == []


def test_delete_removes_everything_of_mine_and_nothing_else(make_coach, sql, fake_db):
    me, other = make_coach("me"), make_coach("other")
    everything_for(me, "Ann")
    everything_for(me, "Bob")
    everything_for(other, "Cat")
    before = {t: count(sql, t) for t in TABLES}
    assert me.delete("/me", {"confirm": "DELETE"}) == (200, {"done": True})
    assert fake_db.cognito.deleted == ["me"]
    after = {t: count(sql, t) for t in TABLES}
    assert after["coach"] == after["athlete"] == after["lift"] == after["program"] == 1
    assert after["athlete_note"] == 2 and after["coach_group_member"] == 1
    assert all(after[t] <= before[t] for t in TABLES)
    assert me.sub not in auth._coach_cache
    assert me.get("/me")[0] == 403  # the token may still be valid; nothing comes back


def test_delete_in_rounds_when_out_of_time(make_coach, sql, fake_db, monkeypatch):
    coach = make_coach()
    athlete = add_athlete(coach)
    for _ in range(4):
        add_lift(coach, athlete)
    ticks = iter(range(1000))
    monkeypatch.setattr(account.time, "monotonic",
                        lambda: next(ticks) * (account.DELETE_TIME_BUDGET_SECONDS / 3))
    code, body = coach.delete("/me", {"confirm": "DELETE"})
    assert (code, body["done"]) == (202, False)
    assert fake_db.cognito.deleted == [] and count(sql, "coach") == 1
    monkeypatch.setattr(account.time, "monotonic", lambda: 0.0)
    assert coach.delete("/me", {"confirm": "DELETE"}) == (200, {"done": True})
    assert count(sql, "lift") == count(sql, "athlete") == count(sql, "coach") == 0


def test_cognito_failure_is_reported_after_data_is_gone(make_coach, sql, fake_db):
    coach = make_coach()
    fake_db.cognito.error = ClientError({"Error": {"Code": "InternalErrorException"}}, "AdminDeleteUser")
    code, body = coach.delete("/me", {"confirm": "DELETE"})
    assert code == 502 and "data has been deleted" in body["error"]
    assert count(sql, "coach") == 0


def test_cognito_user_already_gone_counts_as_done(make_coach, fake_db):
    coach = make_coach()
    fake_db.cognito.error = ClientError({"Error": {"Code": "UserNotFoundException"}}, "AdminDeleteUser")
    assert coach.delete("/me", {"confirm": "DELETE"}) == (200, {"done": True})
