"""The same handler and routes against a real Aurora DSQL cluster, in a scratch schema.

Skipped unless both are set:
    DSQL_TEST_ENDPOINT   a cluster endpoint that is NOT production (use staging)
    DSQL_TEST_SCHEMA     a schema name for these tests, never "workout"
Credentials come from the AWS CLI (`aws login`). The tables in that schema are dropped and
created again on every run, from tests/dsql_schema.sql, and every test starts from empty
tables. Nothing outside that schema is touched. This is what covers DSQL's own behaviour: its SQL dialect, identity
columns, timestamptz defaults, schema changes, optimistic-concurrency retries and indexes.
"""

import os
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from src import db
from src.config import RATE_LIMIT_MAX

from .conftest import Caller, add_athlete, add_lift, add_program, ok, subsets_of
from .test_undo import DELETES, build
from .dsql_helpers import connect, ddl
from .dsql_helpers import tables as tables_in

ENDPOINT = os.environ.get("DSQL_TEST_ENDPOINT", "")
SCHEMA = os.environ.get("DSQL_TEST_SCHEMA", "")
TESTS = Path(__file__).parent

pytestmark = pytest.mark.skipif(
    not (ENDPOINT and SCHEMA), reason="set DSQL_TEST_ENDPOINT and DSQL_TEST_SCHEMA to run against DSQL"
)


def statements() -> list[str]:
    text = (TESTS / "dsql_schema.sql").read_text().replace("workout.", f"{SCHEMA}.")
    out = []
    for stmt in re.split(r";\n", text + "\n"):
        stmt = "\n".join(l for l in stmt.splitlines() if not l.startswith("--")).strip().rstrip(";")
        if stmt:
            out.append(stmt)
    return out


def build_schema(conn) -> list[str]:
    """Drop whatever is in the scratch schema and create the tables in dsql_schema.sql."""
    ddl(conn, f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    for table in tables_in(conn, SCHEMA):
        ddl(conn, f"DROP TABLE {SCHEMA}.{table}")
    for stmt in statements():
        ddl(conn, stmt)
    return tables_in(conn, SCHEMA)


@pytest.fixture(scope="module")
def conn():
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", SCHEMA) or SCHEMA == "workout":
        pytest.exit(f"DSQL_TEST_SCHEMA must be a plain scratch name, not {SCHEMA!r}", returncode=2)
    if ENDPOINT == os.environ.get("DSQL_ENDPOINT"):
        pytest.exit("DSQL_TEST_ENDPOINT is the production endpoint", returncode=2)
    # conftest sets dummy AWS keys so imports work offline; the CLI needs the real login.
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("AWS_") and os.environ[k] == "test"}
    try:
        c = connect(ENDPOINT, "us-east-2")
    finally:
        os.environ.update(saved)
    yield c
    c.close()


@pytest.fixture(scope="module")
def tables(conn):
    return build_schema(conn)


@pytest.fixture
def real_db(fake_db, conn, tables, monkeypatch):
    """Send the handler's queries to DSQL (the SQLite stand-in is switched off)."""
    monkeypatch.setattr(db, "get_conn", lambda: conn)
    monkeypatch.setattr(db, "DB_SCHEMA", SCHEMA)
    for t in tables:
        conn.run(f"DELETE FROM {SCHEMA}.{t}")
    conn.run(f"INSERT INTO {SCHEMA}.muscle_group (id, name) OVERRIDING SYSTEM VALUE VALUES (1, 'Chest')")
    conn.run(f"INSERT INTO {SCHEMA}.exercise (id, name, muscle_group_id) OVERRIDING SYSTEM VALUE "
             "VALUES (1, 'Bench Press', 1), (2, 'Incline Press', 1)")


def count(conn, table):
    return conn.run(f"SELECT COUNT(*) FROM {SCHEMA}.{table}")[0][0]


def test_session_from_plan_to_results(real_db, make_coach):
    coach = make_coach()
    athlete = add_athlete(coach, "Ann", dob="2000-01-31", height=64)
    today = date.today()
    add_lift(coach, athlete, (today - timedelta(7)).isoformat(), sets=((5, 1, 200),), body_weight=140)
    program, day = add_program(coach, sets=2, reps=5, rir=2, percent_1rm=80)
    ok(coach.put(f"/programs/{program}/athletes", {"athlete_ids": [athlete]}))
    lift = ok(coach.post(f"/athletes/{athlete}/lifts",
                         {"date": today.isoformat(), "program_day_id": day}), 201)
    got = ok(coach.get(f"/lifts/{lift['id']}"))
    assert [s["target_weight"] for s in subsets_of(got)] == [192, 192]
    assert got["previous"][0]["sets"] == [{"reps": 5, "rir": 1, "weight": 200}]
    a, b = subsets_of(got)
    ok(coach.put(f"/lifts/{lift['id']}/results", {"subsets": [
        {"id": a["id"], "reps": 5, "rir": 2, "weight": 192.5},
        {"id": b["id"], "reps": None, "rir": None, "weight": 192.5},
    ]}))
    [entry] = ok(coach.get("/roster"))
    stats = entry["stats"]
    assert (stats["performed_sets"], stats["planned_sets"], stats["sessions_7d"]) == (1, 2, 1)
    assert stats["last_session"] == today.isoformat() and stats["flags"] == ["low_completion"]
    assert ok(coach.get(f"/athletes/{athlete}"))["recent_bests"][0]["top_weight"] == 200
    assert ok(coach.get(f"/athletes/{athlete}/progress/body-weight"))[0]["body_weight"] == 140
    assert len(ok(coach.get(f"/athletes/{athlete}/progress/strength", query={"exercise_id": "1"}))["days"]) == 2
    assert ok(coach.get(f"/athletes/{athlete}/programs"))[0]["days"][0]["id"] == day


def test_notes_groups_exports_and_deletes(real_db, make_coach, conn):
    coach = make_coach()
    athlete = add_athlete(coach, "Ann")
    program, _ = add_program(coach)
    ok(coach.put(f"/programs/{program}/athletes", {"athlete_ids": [athlete]}))
    lift = add_lift(coach, athlete)
    note = ok(coach.post(f"/athletes/{athlete}/notes", {"body": "knee", "lift_id": lift}), 201)
    ok(coach.put(f"/notes/{note['id']}", {"body": "knee ok"}))
    group = ok(coach.post("/coach-groups", {"name": "G", "athlete_ids": [athlete]}), 201)
    ok(coach.put(f"/coach-groups/{group['id']}", {"name": "H"}))
    ok(coach.put(f"/athletes/{athlete}", {"archived": True}))
    ok(coach.put(f"/athletes/{athlete}", {"archived": False}))
    assert ok(coach.get(f"/athletes/{athlete}/export"))["notes"][0]["body"] == "knee ok"
    assert ok(coach.get("/me/export"))["groups"] == [{"name": "H", "athletes": ["Ann"]}]
    assert coach.delete(f"/athletes/{athlete}", {"confirm": "Ann"}) == (200, {"done": True})
    for table in ("athlete", "lift", "athlete_note", "program_assignment", "coach_group_member"):
        assert count(conn, table) == 0, table
    add_athlete(coach, "Bob")
    assert coach.delete("/me", {"confirm": "DELETE"}) == (200, {"done": True})
    for table in ("coach", "athlete", "program", "program_lift", "coach_group", "request_limit"):
        assert count(conn, table) == 0, table


def test_no_coach_row_is_403(real_db, conn):
    assert Caller("sub-nobody", "nobody").get("/athletes")[0] == 403
    assert count(conn, "coach") == 0 and count(conn, "athlete") == 0


def test_rate_limit(real_db, make_coach):
    coach = make_coach()
    for i in range(RATE_LIMIT_MAX):
        assert coach.post("/coach-groups", {"name": f"g{i}"})[0] == 201
    assert coach.post("/coach-groups", {"name": "one more"})[0] == 429


def everything(conn, tables):
    """Every row the coach holds, column by column."""
    return {
        t: sorted(conn.run(f"SELECT * FROM {SCHEMA}.{t}"), key=repr)
        for t in tables if t not in ("deleted_item", "rate_limit", "request_limit")
    }


def test_undo_restores_every_kind_with_its_original_ids(real_db, make_coach, conn, tables):
    coach = make_coach()
    ids = build(coach)
    before = everything(conn, tables)
    for kind, delete in DELETES.items():
        deleted = ok(delete(coach, ids))
        assert everything(conn, tables) != before, kind
        ok(coach.post(f"/undo/{deleted['undo_id']}"))
        assert everything(conn, tables) == before, kind
        assert coach.post(f"/undo/{deleted['undo_id']}")[0] == 404, kind
    assert count(conn, "deleted_item") == 0
    # New rows still get ids of their own after old ones have been put back.
    add_athlete(coach, "Cy")
    add_lift(coach, ids["athlete"], "2026-03-01")


def test_copies_expire_and_go_with_the_athlete_and_the_account(real_db, make_coach, conn):
    coach = make_coach()
    ids = build(coach)
    old = ok(DELETES["note"](coach, ids))["undo_id"]
    conn.run(f"UPDATE {SCHEMA}.deleted_item SET deleted_at = now() - interval '25 hours'")
    assert coach.post(f"/undo/{old}")[0] == 409
    ok(DELETES["session"](coach, ids))
    assert count(conn, "deleted_item") == 1
    program = ok(DELETES["program"](coach, ids))["undo_id"]
    assert coach.delete(f"/athletes/{ids['athlete']}", {"confirm": "Ann"}) == (200, {"done": True})
    assert count(conn, "deleted_item") == 1  # the program, without her
    ok(coach.post(f"/undo/{program}"))
    assert [r[0] for r in conn.run(f"SELECT athlete_id FROM {SCHEMA}.program_assignment")] == [ids["other"]]
    ok(DELETES["group"](coach, ids))
    assert coach.delete("/me", {"confirm": "DELETE"}) == (200, {"done": True})
    assert count(conn, "deleted_item") == 0


def test_decimal_body_weight_and_unit(real_db, make_coach):
    coach = make_coach()
    athlete = add_athlete(coach)
    for i, weight in enumerate((80.5, 80.3, 181)):
        lift = add_lift(coach, athlete, f"2026-01-0{i + 1}", body_weight=weight)
        assert ok(coach.get(f"/lifts/{lift}"))["body_weight"] == weight
    assert [p["body_weight"] for p in ok(coach.get(f"/athletes/{athlete}/progress/body-weight"))] == [80.5, 80.3, 181]
    assert coach.put(f"/lifts/{lift}", {"body_weight": -1})[0] == 400
    assert ok(coach.put("/me", {"weight_unit": "lb"}))["weight_unit"] == "lb"
    assert coach.put("/me", {"weight_unit": "st"})[0] == 400


def test_converting_more_rows_than_one_transaction_holds(real_db, make_coach, conn):
    coach = make_coach()
    athlete = add_athlete(coach, height=73)
    lift = add_lift(coach, athlete, body_weight=181.5)
    set_id = conn.run(f"SELECT id FROM {SCHEMA}.exercise_set")[0][0]
    for start in range(0, 3500, 500):
        conn.run(f"""INSERT INTO {SCHEMA}.exercise_subset (exercise_set_id, exercise_id, position, reps, weight)
                     SELECT {set_id}, 1, n, 5, 225 FROM generate_series({start + 2}, {start + 501}) AS n""")
    ok(coach.put("/me", {"weight_unit": "lb"}))
    while coach.post("/me/weight-unit", {"to": "kg", "convert": True})[0] == 202:
        pass
    [row] = conn.run(f"SELECT COUNT(*), MIN(weight), MAX(weight) FROM {SCHEMA}.exercise_subset")
    assert row[0] == 3501 and row[1] == row[2]
    assert ok(coach.get(f"/lifts/{lift}"))["body_weight"] == 82.327
