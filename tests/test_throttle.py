"""Per-coach limits on abusable routes, and the request log line."""

import json
import logging

from src.config import RATE_LIMIT_MAX


def new_exercise(coach):
    return coach.post("/exercises", {"name": "Curl", "muscle_group_id": 1})


def test_new_exercises_are_limited_per_coach(make_coach):
    a, b = make_coach("a"), make_coach("b")
    for _ in range(RATE_LIMIT_MAX):
        assert new_exercise(a)[0] == 201
    code, body = new_exercise(a)
    assert code == 429 and "Too many" in body["error"]
    assert new_exercise(b)[0] == 201  # others are unaffected


def test_old_attempts_expire_and_are_deleted(make_coach, sql):
    a = make_coach()
    for _ in range(RATE_LIMIT_MAX):
        sql("INSERT INTO workout.rate_limit (athlete_id, action, created_at) "
            "VALUES (:me, 'exercise', '2000-01-01T00:00:00')", me=a.id)
    assert new_exercise(a)[0] == 201
    assert sql("SELECT COUNT(*) FROM workout.rate_limit WHERE athlete_id = :me", me=a.id)[0][0] == 1


def test_request_log_has_route_status_and_no_secrets(make_coach, caplog):
    a = make_coach()
    with caplog.at_level(logging.INFO):
        a.put("/lifts/123", {"date": "2026-01-01"})
    lines = [json.loads(r.message) for r in caplog.records if r.message.startswith("{")]
    entry = [line for line in lines if line["event"] == "request"][-1]
    assert entry["route"] == "/lifts/{id}" and entry["status"] == 404 and entry["coach_id"] == a.id
    assert set(entry) == {"event", "method", "route", "status", "coach_id", "duration_ms"}
