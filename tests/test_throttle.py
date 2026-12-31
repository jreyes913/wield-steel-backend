"""Per-coach limits on abusable routes, and the request log line."""

import json
import logging

from src.config import RATE_LIMIT_MAX


def new_group(coach, name="G"):
    return coach.post("/coach-groups", {"name": name})


def test_new_groups_are_limited_per_coach(make_coach):
    a, b = make_coach("a"), make_coach("b")
    for i in range(RATE_LIMIT_MAX):
        assert new_group(a, f"g{i}")[0] == 201
    code, body = new_group(a, "one more")
    assert code == 429 and "Too many" in body["error"]
    assert new_group(b)[0] == 201  # others are unaffected


def test_old_attempts_expire_and_are_deleted(make_coach, sql):
    a = make_coach()
    for _ in range(RATE_LIMIT_MAX):
        sql("INSERT INTO workout.request_limit (coach_id, action, created_at) "
            "VALUES (:me, 'coach-group', '2000-01-01T00:00:00')", me=a.id)
    assert new_group(a)[0] == 201
    assert sql("SELECT COUNT(*) FROM workout.request_limit WHERE coach_id = :me", me=a.id)[0][0] == 1


def test_request_log_has_route_status_and_no_secrets(make_coach, caplog):
    a = make_coach()
    with caplog.at_level(logging.INFO):
        a.put("/lifts/123", {"date": "2026-01-01"})
    lines = [json.loads(r.message) for r in caplog.records if r.message.startswith("{")]
    entry = [line for line in lines if line["event"] == "request"][-1]
    assert entry["route"] == "/lifts/{id}" and entry["status"] == 404 and entry["coach_id"] == a.id
    assert set(entry) == {"event", "method", "route", "status", "coach_id", "duration_ms"}
