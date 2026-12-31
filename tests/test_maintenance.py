"""The scheduled upkeep: expired copies and attempts are erased, and nothing else."""

import json
from datetime import datetime, timedelta, timezone

from src.app import handler

from .conftest import add_athlete, ok

EVENT = {"source": "wield-steel.maintenance"}


def ago(**delta) -> str:
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def test_expired_rows_are_erased_for_every_coach(make_coach, sql):
    for name, age in (("old", {"hours": 25}), ("new", {"hours": 1})):
        sql("INSERT INTO workout.deleted_item (id, coach_id, kind, data, deleted_at) "
            "VALUES (:id, 1, 'note', '{}', :at)", id=name, at=ago(**age))
    for age in ({"hours": 2}, {"minutes": 1}):
        sql("INSERT INTO workout.rate_limit (athlete_id, action, created_at) VALUES (1, 'x', :at)",
            at=ago(**age))

    assert handler(EVENT, None) == {"done": True}

    assert sql("SELECT id FROM workout.deleted_item") == [("new",)]
    assert sql("SELECT COUNT(*) FROM workout.rate_limit") == [(1,)]


def test_an_api_request_cannot_start_it(make_coach, sql):
    coach = make_coach()
    add_athlete(coach)
    sql("INSERT INTO workout.deleted_item (id, coach_id, kind, data, deleted_at) "
        "VALUES ('old', 1, 'note', '{}', :at)", at=ago(hours=25))
    # A body naming the source is only a body.
    code, _ = coach.post("/athletes", {"first_name": "Bo", **EVENT})
    assert code == 201
    assert sql("SELECT COUNT(*) FROM workout.deleted_item") == [(1,)]
