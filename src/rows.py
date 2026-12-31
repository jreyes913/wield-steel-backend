"""Generic row helpers shared by the route handlers."""

from __future__ import annotations

from typing import Any

from .db import Tx, query, runner
from .responses import HttpError


def assert_exists(table: str, row_id: Any, db: Tx | None = None) -> None:
    """DSQL has no foreign keys, so check referenced rows before writing.

    `table` only ever comes from code in this package, never from user input.
    """
    rows = runner(db)(f"SELECT 1 AS ok FROM workout.{table} WHERE id = :id", id=row_id)
    if not rows:
        raise HttpError(400, f"{table} {row_id} does not exist")


def update_row(table: str, row_id: int, body: dict, fields: dict) -> dict:
    """Update only the fields present in the body, then return the row.

    fields maps column name -> (converter, required). A required column can
    be changed but not cleared. Column names come from the fields dicts in
    this package, never from the client.
    """
    updates = {}
    for column, (convert, required) in fields.items():
        if column not in body:
            continue
        value = body[column]
        if value is None:
            if required:
                raise HttpError(400, f"{column} cannot be empty")
            updates[column] = None
        else:
            updates[column] = convert(value, column)
    if not updates:
        names = ", ".join(f.removesuffix("_decimal") for f in fields)
        raise HttpError(400, f"Send at least one of: {names}")

    set_clause = ", ".join(f"{col} = :{col}" for col in updates)
    rows = query(
        f"UPDATE workout.{table} SET {set_clause} WHERE id = :row_id RETURNING *",
        row_id=row_id,
        **updates,
    )
    return rows[0]


def public_lift(row: dict) -> dict:
    """A lift row as the API shows it.

    Body weight is stored in body_weight_decimal, because DSQL can't change a column's type.
    The old integer column body_weight is no longer read or written.
    """
    row = dict(row)
    row["body_weight"] = row.pop("body_weight_decimal")
    return row


def display_name(athlete: dict) -> str:
    """What an athlete is called on screen, in exports and when confirming a delete."""
    name = " ".join(p for p in (athlete.get("first_name"), athlete.get("last_name")) if p)
    return name or f"Athlete {athlete['id']}"
