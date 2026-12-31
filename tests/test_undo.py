"""Undo: every kind of delete puts back exactly what was there."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from .conftest import add_athlete, add_lift, add_program, ok, subsets_of


def snapshot(sql) -> dict:
    """Every row of every table that holds the coach's data."""
    names = [r[0] for r in sql("SELECT name FROM workout.sqlite_master WHERE type = 'table'")]
    return {
        t: sorted(sql(f"SELECT * FROM workout.{t}"), key=repr)
        for t in names if t not in ("deleted_item", "rate_limit", "sqlite_sequence")
    }


def copies(sql) -> int:
    return sql("SELECT COUNT(*) FROM workout.deleted_item")[0][0]


def build(coach):
    """One of everything, with the links a restore has to get right."""
    athlete = add_athlete(coach, "Ann")
    other = add_athlete(coach, "Bo")
    program, day = add_program(coach, sets=3, rir=2, percent_1rm=70)
    ok(coach.put(f"/programs/{program}/athletes", {"athlete_ids": [athlete, other]}))
    lift = ok(coach.post(f"/athletes/{athlete}/lifts",
                         {"date": "2026-01-05", "body_weight": 80.5, "program_day_id": day}), 201)["id"]
    detail = ok(coach.get(f"/lifts/{lift}"))
    ok(coach.post(f"/sets/{detail['sets'][0]['id']}/subsets",
                  {"exercise_id": 2, "position": 2, "reps": 6, "rir": 1, "weight": 62.5}), 201)
    note = ok(coach.post(f"/athletes/{athlete}/notes", {"body": "sore knee", "lift_id": lift}), 201)["id"]
    group = ok(coach.post("/coach-groups", {"name": "Team", "athlete_ids": [athlete, other]}), 201)["id"]
    detail = ok(coach.get(f"/lifts/{lift}"))
    planned = ok(coach.get(f"/programs/{program}"))["days"][0]["sets"]
    return {
        "athlete": athlete, "other": other, "program": program, "day": day, "lift": lift, "note": note,
        "group": group, "sets": [s["id"] for s in detail["sets"]], "subset": subsets_of(detail)[0]["id"],
        "psets": [s["id"] for s in planned], "psubset": planned[0]["subsets"][0]["id"],
    }


DELETES = {
    "one set": lambda c, i: c.delete(f"/sets/{i['sets'][0]}"),
    "several sets": lambda c, i: c.post(f"/lifts/{i['lift']}/sets/delete", {"set_ids": i["sets"]}),
    "one exercise": lambda c, i: c.delete(f"/subsets/{i['subset']}"),
    "session": lambda c, i: c.delete(f"/lifts/{i['lift']}"),
    "note": lambda c, i: c.delete(f"/notes/{i['note']}"),
    "planned set": lambda c, i: c.delete(f"/program-sets/{i['psets'][0]}"),
    "planned sets": lambda c, i: c.post(f"/program-days/{i['day']}/sets/delete", {"set_ids": i["psets"]}),
    "planned exercise": lambda c, i: c.delete(f"/program-subsets/{i['psubset']}"),
    "program day": lambda c, i: c.delete(f"/program-days/{i['day']}"),
    "program": lambda c, i: c.delete(f"/programs/{i['program']}"),
    "group": lambda c, i: c.delete(f"/coach-groups/{i['group']}"),
}


@pytest.mark.parametrize("kind", DELETES)
def test_undo_restores_exactly_what_was_deleted(make_coach, sql, kind):
    coach = make_coach()
    ids = build(coach)
    before = snapshot(sql)
    deleted = ok(DELETES[kind](coach, ids))
    assert snapshot(sql) != before and copies(sql) == 1
    ok(coach.post(f"/undo/{deleted['undo_id']}"))
    assert snapshot(sql) == before
    assert copies(sql) == 0
    assert coach.post(f"/undo/{deleted['undo_id']}")[0] == 404  # used
    assert snapshot(sql) == before


@pytest.mark.parametrize("kind", DELETES)
def test_another_coach_cannot_undo(make_coach, sql, kind):
    owner, other = make_coach("owner"), make_coach("other")
    deleted = ok(DELETES[kind](owner, build(owner)))
    after = snapshot(sql)
    assert other.post(f"/undo/{deleted['undo_id']}")[0] == 404
    assert snapshot(sql) == after and copies(sql) == 1


def test_unknown_and_badly_formed_ids_are_404(make_coach):
    coach = make_coach()
    for undo_id in (str(uuid.uuid4()), "-" * 36, "1"):
        assert coach.post(f"/undo/{undo_id}")[0] == 404


def age(sql, undo_id, hours):
    then = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    sql("UPDATE workout.deleted_item SET deleted_at = :then WHERE id = :id", then=then, id=undo_id)


def test_a_copy_lasts_24_hours_and_is_erased_at_the_next_delete(make_coach, sql):
    coach, other = make_coach("a"), make_coach("b")
    ids, theirs = build(coach), build(other)
    old = ok(coach.delete(f"/notes/{ids['note']}"))["undo_id"]
    their_old = ok(other.delete(f"/notes/{theirs['note']}"))["undo_id"]
    age(sql, old, 25)
    age(sql, their_old, 25)
    code, body = coach.post(f"/undo/{old}")
    assert code == 409 and "24 hours" in body["error"]
    ok(coach.delete(f"/coach-groups/{ids['group']}"))
    left = [r[0] for r in sql("SELECT id FROM workout.deleted_item")]
    assert old not in left and their_old in left and len(left) == 2


def refused(coach, undo_id, sql, words):
    before = snapshot(sql)
    code, body = coach.post(f"/undo/{undo_id}")
    assert code == 409 and words in body["error"], (code, body)
    assert snapshot(sql) == before and copies(sql) >= 1  # kept, to be tried again


@pytest.mark.parametrize("kind, parent, words", [
    ("one set", "session", "session"),
    ("several sets", "session", "session"),
    ("one exercise", "session", "set this exercise"),
    ("planned set", "program day", "day"),
    ("planned exercise", "program", "set this exercise"),
    ("program day", "program", "program"),
])
def test_nothing_returns_to_a_parent_that_has_gone(make_coach, sql, kind, parent, words):
    coach = make_coach()
    ids = build(coach)
    undo_id = ok(DELETES[kind](coach, ids))["undo_id"]
    ok(DELETES[parent](coach, ids))
    refused(coach, undo_id, sql, words)


def test_a_note_returns_without_the_link_to_a_session_that_has_gone(make_coach):
    coach = make_coach()
    ids = build(coach)
    undo_id = ok(DELETES["note"](coach, ids))["undo_id"]
    ok(DELETES["session"](coach, ids))
    ok(coach.post(f"/undo/{undo_id}"))
    [note] = ok(coach.get(f"/athletes/{ids['athlete']}/notes"))
    assert note["body"] == "sore knee" and note["lift_id"] is None


def test_group_is_refused_when_its_name_is_taken_or_there_are_too_many(make_coach, sql):
    coach = make_coach()
    ids = build(coach)
    undo_id = ok(DELETES["group"](coach, ids))["undo_id"]
    replacement = ok(coach.post("/coach-groups", {"name": "team"}), 201)["id"]
    refused(coach, undo_id, sql, "another group called Team")
    ok(coach.put(f"/coach-groups/{replacement}", {"name": "x"}))
    for i in range(19):
        sql("INSERT INTO workout.coach_group (coach_id, name) VALUES (:c, :n)", c=coach.id, n=f"g{i}")
    refused(coach, undo_id, sql, "most allowed")


@pytest.mark.parametrize("kind", ["one set", "several sets", "one exercise", "session", "note"])
def test_deleting_an_athlete_erases_every_copy_of_their_data(make_coach, sql, kind):
    coach = make_coach()
    ids = build(coach)
    undo_id = ok(DELETES[kind](coach, ids))["undo_id"]
    ok(coach.delete(f"/athletes/{ids['athlete']}", {"confirm": "Ann"}))
    assert copies(sql) == 0
    assert coach.post(f"/undo/{undo_id}")[0] == 404


@pytest.mark.parametrize("kind", ["program", "group"])
def test_program_and_group_copies_forget_a_deleted_athlete(make_coach, sql, kind):
    coach = make_coach()
    ids = build(coach)
    undo_id = ok(DELETES[kind](coach, ids))["undo_id"]
    ok(coach.delete(f"/athletes/{ids['athlete']}", {"confirm": "Ann"}))
    [(data,)] = sql("SELECT data FROM workout.deleted_item")
    assert f'"athlete_id": {ids["athlete"]},' not in data and f'"athlete_id": {ids["athlete"]}}}' not in data
    ok(coach.post(f"/undo/{undo_id}"))
    table = "program_assignment" if kind == "program" else "coach_group_member"
    assert [r[0] for r in sql(f"SELECT athlete_id FROM workout.{table}")].count(ids["athlete"]) == 0
    assert ids["other"] in [r[0] for r in sql(f"SELECT athlete_id FROM workout.{table}")]


@pytest.mark.parametrize("kind", ["program", "group"])
def test_restore_skips_athletes_who_no_longer_exist(make_coach, sql, kind):
    """Even if a copy somehow still named one."""
    coach = make_coach()
    ids = build(coach)
    undo_id = ok(DELETES[kind](coach, ids))["undo_id"]
    sql("DELETE FROM workout.athlete WHERE id = :id", id=ids["athlete"])
    ok(coach.post(f"/undo/{undo_id}"))
    table = "program_assignment" if kind == "program" else "coach_group_member"
    assert [r[0] for r in sql(f"SELECT athlete_id FROM workout.{table}")] == [ids["other"]]


def test_deleting_the_account_erases_all_of_that_coachs_copies(make_coach, sql):
    coach, other = make_coach("a"), make_coach("b")
    ids, theirs = build(coach), build(other)
    for kind in ("note", "program", "group"):
        ok(DELETES[kind](coach, ids))
    ok(DELETES["note"](other, theirs))
    ok(coach.delete("/me", {"confirm": "DELETE"}))
    assert [r[0] for r in sql("SELECT coach_id FROM workout.deleted_item")] == [other.id]


@pytest.mark.parametrize("set_ids, status", [([], 400), (None, 400), ("1", 400), ([999999], 404)])
def test_several_sets_are_all_deleted_or_none(make_coach, sql, set_ids, status):
    coach = make_coach()
    ids = build(coach)
    before = snapshot(sql)
    for path in (f"/lifts/{ids['lift']}/sets/delete", f"/program-days/{ids['day']}/sets/delete"):
        assert coach.post(path, {"set_ids": set_ids})[0] == status
    mixed = [ids["sets"][0], 999999]
    assert coach.post(f"/lifts/{ids['lift']}/sets/delete", {"set_ids": mixed})[0] == 404
    assert snapshot(sql) == before and copies(sql) == 0


def test_a_delete_that_cannot_be_copied_deletes_nothing(make_coach, sql, monkeypatch):
    coach = make_coach()
    ids = build(coach)
    before = snapshot(sql)
    monkeypatch.setattr("src.undo.MAX_COPY_CHARS", 100)
    for kind in DELETES:
        code, body = DELETES[kind](coach, ids)
        assert code == 409 and "too much" in body["error"], kind
    assert snapshot(sql) == before and copies(sql) == 0
