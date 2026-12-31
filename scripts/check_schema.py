"""Compare tests/dsql_schema.sql with a cluster's `workout` schema. Read-only.

    python -m scripts.check_schema <cluster endpoint>

Exits 1 and lists the differences in columns, types, nullability, defaults and indexes.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from .readonly import connect

SCHEMA_FILE = Path(__file__).parent.parent / "tests" / "dsql_schema.sql"


def expected(text: str) -> tuple[dict, dict]:
    """(columns, indexes) as the file declares them. It reads this file's layout, not any SQL."""
    sql = "\n".join(line for line in text.splitlines() if not line.startswith("--"))
    columns, indexes = {}, {}
    for table, body in re.findall(r"CREATE TABLE IF NOT EXISTS workout\.(\w+) \((.*?)\n\);", sql, re.S):
        key: list[str] = []
        for line in (part.strip().rstrip(",") for part in body.strip().splitlines()):
            primary = re.match(r"PRIMARY KEY \((.*)\)", line)
            if primary:
                key = [c.strip() for c in primary.group(1).split(",")]
                continue
            name, rest = line.split(" ", 1)
            kind = re.match(r"(timestamp with time zone|\w+)", rest).group(1)
            default = None if "GENERATED" in rest else re.search(r"DEFAULT (\S+)", rest)
            columns[table, name] = (kind, "NO" if "NOT NULL" in rest else "YES",
                                    default.group(1) if default else None, "IDENTITY" in rest)
            if "UNIQUE" in rest:
                indexes[table, (name,), True] = f"{table}.{name} unique"
        for name in key:
            kind, _, default, identity = columns[table, name]
            columns[table, name] = (kind, "NO", default, identity)
        indexes[table, tuple(key), True] = f"{table} primary key"
    for unique, name, table, cols in re.findall(
            r"CREATE (UNIQUE )?INDEX ASYNC IF NOT EXISTS (\w+) ON workout\.(\w+) \(([^)]*)\)", sql):
        indexes[table, tuple(c.strip() for c in cols.split(",")), bool(unique)] = name
    return columns, indexes


def actual(query) -> tuple[dict, dict, list[str]]:
    """(columns, indexes, names of indexes that aren't valid) from the database's catalogs."""
    columns = {
        (table, column): (kind, nullable, default, identity == "YES")
        for table, column, kind, nullable, default, identity in query(
            """SELECT table_name, column_name, data_type, is_nullable, column_default, is_identity
                 FROM information_schema.columns WHERE table_schema = 'workout'""")
    }
    indexes = {}
    for table, name, ddl in query(
            "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'workout'"):
        cols = re.search(r"\((.*?)\)", ddl).group(1)
        indexes[table, tuple(c.split()[0].strip('"') for c in cols.split(",")), "UNIQUE" in ddl] = name
    invalid = [r[0] for r in query(
        """SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
             JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'workout' AND NOT i.indisvalid""")]
    return columns, indexes, invalid


def differences(want_columns, want_indexes, have_columns, have_indexes, invalid=()) -> list[str]:
    def plain(column):  # the database writes 'x'::text where the file says 'x'
        kind, nullable, default, identity = column
        return kind, nullable, default and default.split("::")[0], identity

    found = []
    for key in sorted(want_columns.keys() | have_columns.keys()):
        want, have = want_columns.get(key), have_columns.get(key)
        if want is None or have is None:
            found.append(f"column {'.'.join(key)}: only in the {'file' if have is None else 'database'}")
        elif plain(want) != plain(have):
            found.append(f"column {'.'.join(key)}: file {want}, database {have}")
    for key in sorted(want_indexes.keys() | have_indexes.keys()):
        if key not in have_indexes:
            found.append(f"index {want_indexes[key]} {key}: only in the file")
        elif key not in want_indexes:
            found.append(f"index {have_indexes[key]} {key}: only in the database")
    return found + [f"index {name}: not valid" for name in invalid]


def main(endpoint: str) -> int:
    found = differences(*expected(SCHEMA_FILE.read_text()), *actual(connect(endpoint)))
    print("\n".join(found) or "No differences")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
