"""GET/PUT /me — the signed-in coach — and changing the unit their numbers are stored in."""

import time

from .. import conversion
from ..config import DELETE_TIME_BUDGET_SECONDS
from ..db import query
from ..responses import HttpError, respond
from ..rows import update_row
from ..validation import optional, require_fields, to_bool, to_name, to_weight_unit


def get_me(req):
    [me] = query(
        "SELECT id, first_name, last_name, weight_unit FROM workout.coach WHERE id = :me",
        me=req["coach_id"],
    )
    running = conversion.job(req["coach_id"])
    return respond(200, {**me, "converting": running["to_unit"] if running else None})


def update_me(req):
    body = req["body"]
    if "weight_unit" in body:
        unit = optional(to_weight_unit, body["weight_unit"], "weight_unit")
        have = conversion.current_unit(req["coach_id"])
        # A unit already chosen changes only through POST /me/weight-unit, which converts.
        if have is not None and unit != have:
            raise HttpError(409, "To change your unit, reload the page and use Change unit on Profile.")
    update_row("coach", req["coach_id"], body, {
        "first_name": (to_name, False),
        "last_name":  (to_name, False),
        "weight_unit": (to_weight_unit, False),
    })
    return get_me(req)


def get_weight_unit(req):
    """The unit, and how many stored numbers changing it would convert."""
    me = req["coach_id"]
    return respond(200, {"weight_unit": conversion.current_unit(me), **conversion.counts(me)})


def change_weight_unit(req):
    """{to, convert, confirm?}. 200 {done: true}, or 202 {done: false} to send it again.

    convert true changes the stored numbers. convert false says they were in `to` all along and
    changes only the label; confirm must then repeat `to`.
    """
    me = req["coach_id"]
    body = req["body"]
    require_fields(body, "to", "convert")
    to_unit = to_weight_unit(body["to"], "to")
    deadline = time.monotonic() + DELETE_TIME_BUDGET_SECONDS
    done = conversion.start(me, to_unit, to_bool(body["convert"], "convert"), body.get("confirm"))
    if not done and not conversion.run(me, deadline):
        return respond(202, {"done": False, "message": "Still converting; send the same request again"})
    return respond(200, {"done": True, "weight_unit": to_unit})
