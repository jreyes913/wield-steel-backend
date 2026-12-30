"""GET/PUT /me — the signed-in coach. Only the name can be changed."""

from ..db import query
from ..responses import respond
from ..rows import update_row
from ..validation import to_name


def get_me(req):
    [me] = query(
        "SELECT id, first_name, last_name FROM workout.coach WHERE id = :me", me=req["coach_id"]
    )
    return respond(200, me)


def update_me(req):
    update_row("coach", req["coach_id"], req["body"], {
        "first_name": (to_name, False),
        "last_name":  (to_name, False),
    })
    return get_me(req)
