"""Coach groups: the coach's own way to sort athletes (for example "Powerlifting" or "Beginners"),
used to filter the roster and the program assignment list. An athlete can be in several.
"""

from __future__ import annotations

from ..db import Tx, query, transaction
from ..responses import HttpError, respond
from ..undo import rows_of, save_copy
from ..validation import path_id, require_fields, to_id_list, to_text

MAX_GROUPS = 20
MAX_GROUP_NAME = 40


def coach_groups(me: int) -> list[dict]:
    """My groups as {id, name, athlete_ids}, by name."""
    groups = query("SELECT id, name FROM workout.coach_group WHERE coach_id = :me", me=me)
    members: dict[int, list[int]] = {}
    for r in query("SELECT group_id, athlete_id FROM workout.coach_group_member WHERE coach_id = :me", me=me):
        members.setdefault(r["group_id"], []).append(r["athlete_id"])
    groups.sort(key=lambda g: g["name"].lower())
    return [{"id": g["id"], "name": g["name"], "athlete_ids": sorted(members.get(g["id"], []))} for g in groups]


def _group_name(body: dict) -> str:
    name = to_text(body["name"], "name")
    if len(name) > MAX_GROUP_NAME:
        raise HttpError(400, f"A group name can be at most {MAX_GROUP_NAME} characters")
    return name


def _member_ids(tx: Tx, me: int, raw) -> list[int]:
    """Check a list of athlete ids: each must be one of my athletes. Returns it without repeats."""
    ids = to_id_list(raw)
    mine = {r["id"] for r in tx.query("SELECT id FROM workout.athlete WHERE coach_id = :me", me=me)}
    if any(i not in mine for i in ids):
        raise HttpError(404, "Athlete not found")
    return ids


def name_taken(tx: Tx, me: int, name: str, except_id: int | None = None) -> bool:
    rows = tx.query(
        "SELECT id FROM workout.coach_group WHERE coach_id = :me AND lower(name) = lower(:name)",
        me=me, name=name,
    )
    return any(r["id"] != except_id for r in rows)


def _set_members(tx: Tx, me: int, group_id: int, ids: list[int]) -> None:
    tx.query("DELETE FROM workout.coach_group_member WHERE group_id = :g", g=group_id)
    for athlete_id in ids:
        tx.query(
            "INSERT INTO workout.coach_group_member (group_id, coach_id, athlete_id) VALUES (:g, :me, :a)",
            g=group_id, me=me, a=athlete_id,
        )


def create_group(req):
    """New group; the body may also list its athlete_ids."""
    me = req["coach_id"]
    body = req["body"]
    require_fields(body, "name")
    name = _group_name(body)

    def work(tx: Tx):
        ids = _member_ids(tx, me, body.get("athlete_ids", []))
        if tx.query("SELECT COUNT(*) AS n FROM workout.coach_group WHERE coach_id = :me", me=me)[0]["n"] >= MAX_GROUPS:
            raise HttpError(422, f"You can have at most {MAX_GROUPS} groups")
        if name_taken(tx, me, name):
            raise HttpError(409, "You already have a group with that name")
        [row] = tx.query(
            "INSERT INTO workout.coach_group (coach_id, name) VALUES (:me, :name) RETURNING id",
            me=me, name=name,
        )
        _set_members(tx, me, row["id"], ids)
        return {"id": row["id"], "name": name, "athlete_ids": sorted(ids)}

    return respond(201, transaction(work))


def update_group(req):
    """Rename a group and/or replace its athletes (send only what changed)."""
    me = req["coach_id"]
    group_id = path_id(req)
    body = req["body"]
    if "name" not in body and "athlete_ids" not in body:
        raise HttpError(400, "Send at least one of: name, athlete_ids")

    def work(tx: Tx):
        rows = tx.query("SELECT id, name FROM workout.coach_group WHERE id = :g AND coach_id = :me", g=group_id, me=me)
        if not rows:
            raise HttpError(404, "Group not found")
        name = rows[0]["name"]
        if "name" in body:
            name = _group_name(body)
            if name_taken(tx, me, name, except_id=group_id):
                raise HttpError(409, "You already have a group with that name")
            tx.query("UPDATE workout.coach_group SET name = :name WHERE id = :g", name=name, g=group_id)
        if "athlete_ids" in body:
            _set_members(tx, me, group_id, _member_ids(tx, me, body["athlete_ids"]))
        return {"id": group_id, "name": name,
                "athlete_ids": sorted(r["athlete_id"] for r in tx.query(
                    "SELECT athlete_id FROM workout.coach_group_member WHERE group_id = :g", g=group_id))}

    return respond(200, transaction(work))


def delete_group(req):
    """Delete a group. The athletes stay; only the grouping goes."""
    me = req["coach_id"]
    group_id = path_id(req)

    def work(tx: Tx):
        if not tx.query("SELECT 1 AS ok FROM workout.coach_group WHERE id = :g AND coach_id = :me", g=group_id, me=me):
            raise HttpError(404, "Group not found")
        undo_id = save_copy(tx, me, "group", {
            "coach_group": rows_of(tx, "coach_group", "id", group_id),
            "coach_group_member": rows_of(tx, "coach_group_member", "group_id", group_id),
        })
        tx.query("DELETE FROM workout.coach_group_member WHERE group_id = :g", g=group_id)
        tx.query("DELETE FROM workout.coach_group WHERE id = :g", g=group_id)
        return undo_id

    return respond(200, {"deleted": group_id, "undo_id": transaction(work)})


def list_groups(req):
    return respond(200, coach_groups(req["coach_id"]))
