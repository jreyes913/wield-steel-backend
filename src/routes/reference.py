"""Reference data shared by everyone: muscle groups and exercises."""

from ..db import query
from ..responses import respond


def list_muscle_groups(req):
    return respond(200, query("SELECT id, name FROM workout.muscle_group ORDER BY name"))


def list_exercises(req):
    return respond(200, query("SELECT * FROM workout.exercise ORDER BY name"))
