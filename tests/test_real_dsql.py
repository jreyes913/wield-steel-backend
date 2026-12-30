"""The same handler and routes against a real Aurora DSQL cluster, in a scratch schema.

Skipped unless both are set:
    DSQL_TEST_ENDPOINT   a cluster endpoint that is NOT production (use staging)
    DSQL_TEST_SCHEMA     a schema name for these tests, never "workout"
Credentials come from the AWS CLI (`aws login`). The tables in that schema (and in
<schema>_migrate, for the migration) are dropped and created again on every run, from
tests/dsql_schema.sql, and every test starts from empty tables. Nothing outside those two
schemas is touched. This is what covers DSQL's own behaviour: its SQL dialect, identity
columns, timestamptz defaults, schema changes, optimistic-concurrency retries and indexes.
"""

import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from src import db
from src.config import RATE_LIMIT_MAX

from .conftest import Caller, add_athlete, add_lift, add_program, ok, subsets_of

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import migrate_coach_only as migration  # noqa: E402

ENDPOINT = os.environ.get("DSQL_TEST_ENDPOINT", "")
SCHEMA = os.environ.get("DSQL_TEST_SCHEMA", "")
TESTS = Path(__file__).parent

pytestmark = pytest.mark.skipif(
    not (ENDPOINT and SCHEMA), reason="set DSQL_TEST_ENDPOINT and DSQL_TEST_SCHEMA to run against DSQL"
)


def statements(file: str, schema: str) -> list[str]:
    text = (TESTS / file).read_text().replace("workout.", f"{schema}.")
    out = []
    for stmt in re.split(r";\n", text + "\n"):
        stmt = "\n".join(l for l in stmt.splitlines() if not l.startswith("--")).strip().rstrip(";")
        if stmt:
            out.append(stmt)
    return out


def build_schema(conn, schema: str, file: str) -> list[str]:
    """Drop whatever is in the scratch schema and create the tables in `file`."""
    database = migration.Database(conn, schema)
    database.ddl(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for table in database.tables():
        database.ddl(f"DROP TABLE {schema}.{table}")
    for stmt in statements(file, schema):
        database.ddl(stmt)
    return database.tables()


@pytest.fixture(scope="module")
def conn():
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", SCHEMA) or SCHEMA == "workout":
        pytest.exit(f"DSQL_TEST_SCHEMA must be a plain scratch name, not {SCHEMA!r}", returncode=2)
    if ENDPOINT == os.environ.get("DSQL_ENDPOINT"):
        pytest.exit("DSQL_TEST_ENDPOINT is the production endpoint", returncode=2)
    # conftest sets dummy AWS keys so imports work offline; the CLI needs the real login.
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("AWS_") and os.environ[k] == "test"}
    try:
        c = migration.connect(ENDPOINT, "us-east-2")
    finally:
        os.environ.update(saved)
    yield c
    c.close()


@pytest.fixture(scope="module")
def tables(conn):
    return build_schema(conn, SCHEMA, "dsql_schema.sql")


@pytest.fixture
def real_db(fake_db, conn, tables, monkeypatch):
    """Send the handler's queries to DSQL (the SQLite stand-in is switched off)."""
    monkeypatch.setattr(db, "get_conn", lambda: conn)
    monkeypatch.setattr(db, "DB_SCHEMA", SCHEMA)
    for t in tables:
        conn.run(f"DELETE FROM {SCHEMA}.{t}")
    conn.run(f"INSERT INTO {SCHEMA}.muscle_group (id, name) OVERRIDING SYSTEM VALUE VALUES (1, 'Chest')")
    conn.run(f"INSERT INTO {SCHEMA}.exercise (id, name, muscle_group_id) OVERRIDING SYSTEM VALUE "
             "VALUES (1, 'Bench Press', 1)")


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
    for table in ("coach", "athlete", "program", "program_lift", "coach_group", "rate_limit"):
        assert count(conn, table) == 0, table


def test_no_coach_row_is_403(real_db, conn):
    assert Caller("sub-nobody", "nobody").get("/athletes")[0] == 403
    assert count(conn, "coach") == 0 and count(conn, "athlete") == 0


def test_rate_limit(real_db, make_coach):
    coach = make_coach()
    for i in range(RATE_LIMIT_MAX):
        assert coach.post("/coach-groups", {"name": f"g{i}"})[0] == 201
    assert coach.post("/coach-groups", {"name": "one more"})[0] == 429


def test_migration_from_the_old_schema_twice(conn, tmp_path, fake_db, monkeypatch):
    schema = f"{SCHEMA}_migrate"
    build_schema(conn, schema, "dsql_schema_before_coach_only.sql")
    s = schema
    conn.run(f"""INSERT INTO {s}.athlete (id, cognito_sub, username) VALUES
        (101, 'sub-coach', 'boss'), (102, 'sub-2', 'ann'), (103, 'sub-3', 'stranger')""")
    conn.run(f"""INSERT INTO {s}.coaching (coach_id, athlete_id, status) VALUES
        (101, 102, 'accepted')""")
    conn.run(f"INSERT INTO {s}.lift (id, date, athlete_id) VALUES (201, '2026-01-01', 102), (202, '2026-01-02', 103)")
    conn.run(f"INSERT INTO {s}.exercise_set (id, lift_id, position) VALUES (301, 201, 1)")
    conn.run(f"""INSERT INTO {s}.exercise_subset (id, exercise_set_id, exercise_id, position, reps, weight)
        VALUES (401, 301, 1, 1, 5, 100)""")
    conn.run(f"""INSERT INTO {s}.program (id, athlete_id, name, assigned_by, source_program_id) VALUES
        (501, 101, 'Strength', NULL, NULL), (502, 102, 'Strength', 101, 501), (503, 102, 'Mine', NULL, NULL)""")
    database = migration.Database(conn, schema)
    for run in ("one", "two"):
        migration.migrate(database, "boss", [], True, tmp_path / run)
    rows = lambda sql: [list(r) for r in conn.run(sql.replace("{s}", s))]
    assert rows("SELECT id, cognito_sub, first_name FROM {s}.coach") == [[101, "sub-coach", "boss"]]
    assert rows("SELECT id, coach_id FROM {s}.athlete ORDER BY id") == [[101, 101], [102, 101], [103, None]]
    assert rows("SELECT program_id, athlete_id FROM {s}.program_assignment ORDER BY 1") == [[501, 102], [503, 102]]
    assert rows("SELECT name, coach_id FROM {s}.program ORDER BY id") == [
        ["Strength", 101], ["Strength", None], ["Mine (ann)", 101]]

    # The app works on the migrated schema, including rows with the new optional columns.
    monkeypatch.setattr(db, "get_conn", lambda: conn)
    monkeypatch.setattr(db, "DB_SCHEMA", schema)
    coach = Caller("sub-coach", "boss", 101)
    assert [a["name"] for a in ok(coach.get("/athletes"))] == ["ann", "boss"]
    assert len(ok(coach.get("/athletes/102/lifts"))) == 1
    assert subsets_of(ok(coach.get("/lifts/201")))[0]["weight"] == 100
    made = ok(coach.post("/athletes", {"first_name": "New"}), 201)
    ok(coach.post("/programs", {"name": "After"}), 201)
    ok(coach.post(f"/athletes/{made['id']}/notes", {"body": "hi"}), 201)
    ok(coach.get("/roster"))
