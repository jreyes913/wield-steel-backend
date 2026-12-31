"""Test setup: runs the real handler against an in-memory SQLite stand-in for DSQL.

SQLite understands the plain SQL this API uses (named :params, RETURNING, JOINs, a
second schema attached as "workout"). Only get_conn() is replaced, so the real
query(), transaction() and every route run unchanged. SQL that only DSQL or
PostgreSQL accepts is not covered here (see "Running the tests" in the README).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime

import pytest

# boto3 clients are created when src is imported; dummy credentials keep that offline.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-2")

from src import auth, db  # noqa: E402
from src.app import handler  # noqa: E402

sqlite3.register_adapter(date, lambda d: d.isoformat())
sqlite3.register_adapter(datetime, lambda d: d.isoformat())

SCHEMA = """
CREATE TABLE workout.coach (id INTEGER PRIMARY KEY AUTOINCREMENT, cognito_sub TEXT UNIQUE NOT NULL,
  first_name TEXT, last_name TEXT, weight_unit TEXT);
CREATE TABLE workout.athlete (id INTEGER PRIMARY KEY AUTOINCREMENT,
  first_name TEXT, last_name TEXT, dob TEXT, gender TEXT, height INTEGER,
  coach_id INTEGER, archived_at TEXT);
CREATE TABLE workout.muscle_group (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);
CREATE TABLE workout.exercise (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, muscle_group_id INTEGER,
  difficulty REAL, complexity TEXT);
CREATE TABLE workout.lift (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, athlete_id INTEGER, body_weight INTEGER,
  program_lift_id INTEGER, program_name TEXT, program_day_name TEXT, body_weight_decimal REAL);
CREATE TABLE workout.exercise_set (id INTEGER PRIMARY KEY AUTOINCREMENT, lift_id INTEGER, position INTEGER);
CREATE TABLE workout.exercise_subset (id INTEGER PRIMARY KEY AUTOINCREMENT, exercise_set_id INTEGER,
  exercise_id INTEGER, position INTEGER, reps INTEGER, rir INTEGER, weight REAL,
  target_reps INTEGER, target_rir INTEGER, target_weight REAL);
CREATE TABLE workout.program (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
  start_date TEXT, end_date TEXT, coach_id INTEGER);
CREATE TABLE workout.program_lift (id INTEGER PRIMARY KEY AUTOINCREMENT, program_id INTEGER, name TEXT);
CREATE TABLE workout.program_exercise_set (id INTEGER PRIMARY KEY AUTOINCREMENT, program_lift_id INTEGER, position INTEGER);
CREATE TABLE workout.program_exercise_subset (id INTEGER PRIMARY KEY AUTOINCREMENT, program_exercise_set_id INTEGER,
  exercise_id INTEGER, position INTEGER, reps INTEGER, rir INTEGER, weight REAL, percent_1rm REAL);
CREATE TABLE workout.program_assignment (program_id INTEGER, athlete_id INTEGER, coach_id INTEGER,
  assigned_at TEXT, PRIMARY KEY (program_id, athlete_id));
CREATE TABLE workout.athlete_note (id INTEGER PRIMARY KEY AUTOINCREMENT, coach_id INTEGER, athlete_id INTEGER,
  lift_id INTEGER, body TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE workout.coach_group (id INTEGER PRIMARY KEY AUTOINCREMENT, coach_id INTEGER, name TEXT);
CREATE TABLE workout.coach_group_member (group_id INTEGER, coach_id INTEGER, athlete_id INTEGER,
  PRIMARY KEY (group_id, athlete_id));
CREATE TABLE workout.unit_conversion (coach_id INTEGER PRIMARY KEY, to_unit TEXT NOT NULL, step TEXT NOT NULL,
  last_id INTEGER NOT NULL, started_at TEXT NOT NULL);
CREATE TABLE workout.rate_limit (id INTEGER PRIMARY KEY AUTOINCREMENT, athlete_id INTEGER, action TEXT, created_at TEXT);
CREATE TABLE workout.request_limit (id INTEGER PRIMARY KEY AUTOINCREMENT, coach_id INTEGER, action TEXT, created_at TEXT);
CREATE TABLE workout.deleted_item (id TEXT PRIMARY KEY, coach_id INTEGER NOT NULL, athlete_id INTEGER,
  kind TEXT NOT NULL, data TEXT NOT NULL, deleted_at TEXT NOT NULL);
INSERT INTO workout.muscle_group (id, name) VALUES (1, 'Chest');
INSERT INTO workout.exercise (id, name, muscle_group_id) VALUES (1, 'Bench Press', 1);
INSERT INTO workout.exercise (id, name, muscle_group_id) VALUES (2, 'Incline Press', 1);
"""


class FakeConn:
    """The few bits of a pg8000 connection that src/db.py uses."""

    def __init__(self, schema: str = SCHEMA):
        self._db = sqlite3.connect(":memory:", isolation_level=None)
        self._db.create_function("now", 0, lambda: datetime.now().isoformat())
        self._db.execute("ATTACH DATABASE ':memory:' AS workout")
        self._db.executescript(schema)
        self.columns: list[dict] = []
        self.statements = 0

    def run(self, sql, **params):
        self.statements += 1
        cur = self._db.execute(sql, params)
        self.columns = [{"name": d[0]} for d in cur.description or []]
        return cur.fetchall() if cur.description else None

    def close(self):
        pass


class FakeCognito:
    """Records admin_delete_user calls; set .error to make it fail."""

    def __init__(self):
        self.deleted: list[str] = []
        self.error: Exception | None = None

    def admin_delete_user(self, UserPoolId, Username):
        if self.error:
            raise self.error
        self.deleted.append(Username)


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(db, "get_conn", lambda: conn)
    monkeypatch.setattr(auth, "_coach_cache", {})
    cognito = FakeCognito()
    monkeypatch.setattr("src.routes.account._cognito", cognito)
    conn.cognito = cognito
    return conn


@pytest.fixture
def sql(fake_db):
    """Run raw SQL against the fake database (for setting up and checking rows)."""
    return fake_db.run


class Caller:
    """One signed-in Cognito user making API calls through the real handler."""

    def __init__(self, sub: str, username: str, coach_id: int | None = None):
        self.sub = sub
        self.username = username
        self.id = coach_id

    def call(self, method, path, body=None, query=None):
        event = {
            "rawPath": path,
            "requestContext": {
                "http": {"method": method},
                "authorizer": {"jwt": {"claims": {"sub": self.sub, "username": self.username}}},
            },
            "queryStringParameters": query,
            "body": None if body is None else json.dumps(body),
        }
        out = handler(event, None)
        return out["statusCode"], json.loads(out["body"]) if out.get("body") else None

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None):
        return self.call("POST", path, body)

    def put(self, path, body=None):
        return self.call("PUT", path, body)

    def delete(self, path, body=None):
        return self.call("DELETE", path, body)


@pytest.fixture
def make_coach():
    """A coach, added by hand the way the README describes."""
    count = 0

    def make(username: str = "coach") -> Caller:
        nonlocal count
        count += 1
        coach_id = 9000 + count
        db.query(
            "INSERT INTO workout.coach (id, cognito_sub, first_name) VALUES (:id, :sub, :name)",
            id=coach_id, sub=f"sub-{count}", name=username,
        )
        return Caller(f"sub-{count}", username, coach_id)

    return make


# ---------- Building data through the API ----------

def ok(result, status=200):
    code, body = result
    assert code == status, (code, body)
    return body


def add_athlete(coach: Caller, first_name: str = "Ann", **fields) -> int:
    return ok(coach.post("/athletes", {"first_name": first_name, **fields}), 201)["id"]


def add_lift(coach: Caller, athlete_id: int, day: str = "2026-01-05", sets=((5, 2, 225),),
             exercise_id: int = 1, **fields) -> int:
    """A lift with one set per (reps, rir, weight)."""
    lift = ok(coach.post(f"/athletes/{athlete_id}/lifts", {"date": day, **fields}), 201)
    for i, (reps, rir, weight) in enumerate(sets):
        ok(coach.post(f"/lifts/{lift['id']}/sets", {"position": i + 1, "subsets": [
            {"exercise_id": exercise_id, "position": 1, "reps": reps, "rir": rir, "weight": weight},
        ]}), 201)
    return lift["id"]


def add_program(coach: Caller, sets: int = 1, name: str = "Push", **plan) -> tuple[int, int]:
    """(program id, day id): one day holding `sets` sets of one exercise each."""
    program = ok(coach.post("/programs", {"name": name}), 201)
    day = ok(coach.post(f"/programs/{program['id']}/days", {"name": "Day 1"}), 201)
    subset = {"exercise_id": 1, "position": 1, "reps": 8, **plan}
    for i in range(sets):
        ok(coach.post(f"/program-days/{day['id']}/sets", {"position": i + 1, "subsets": [subset]}), 201)
    return program["id"], day["id"]


def subsets_of(lift: dict) -> list[dict]:
    return [sub for s in lift["sets"] for sub in s["subsets"]]
