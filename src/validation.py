"""Turn client input into typed values, or reject it with a 400."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, Callable

from .responses import HttpError


def require_fields(body: dict, *fields: str) -> None:
    missing = [f for f in fields if body.get(f) is None]
    if missing:
        raise HttpError(400, f"Missing field(s): {', '.join(missing)}")


def to_date(value: Any, field: str = "date") -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise HttpError(400, f"{field} must be YYYY-MM-DD")


def to_int(value: Any, field: str = "value") -> int:
    if isinstance(value, bool):
        raise HttpError(400, f"{field} must be a whole number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HttpError(400, f"{field} must be a whole number")
    if not number.is_integer():
        raise HttpError(400, f"{field} must be a whole number")
    return int(number)


def to_float(value: Any, field: str = "value") -> float:
    if isinstance(value, bool):
        raise HttpError(400, f"{field} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HttpError(400, f"{field} must be a number")
    if not math.isfinite(number):
        raise HttpError(400, f"{field} must be a number")
    return number


def to_text(value: Any, field: str = "value") -> str:
    if not isinstance(value, str) or not value.strip():
        raise HttpError(400, f"{field} must be non-empty text")
    return value.strip()


def to_bool(value: Any, field: str = "value") -> bool:
    if not isinstance(value, bool):
        raise HttpError(400, f"{field} must be true or false")
    return value


def to_name(value: Any, field: str = "name", limit: int = 100) -> str:
    text = to_text(value, field)
    if len(text) > limit:
        raise HttpError(400, f"{field} can be at most {limit} characters")
    return text


def not_negative(convert: Callable) -> Callable:
    """A converter that also refuses numbers below zero."""
    def run(value: Any, field: str):
        number = convert(value, field)
        if number < 0:
            raise HttpError(400, f"{field} can't be negative")
        return number
    return run


WEIGHT_UNITS = ("kg", "lb")


def to_weight_unit(value: Any, field: str = "weight_unit") -> str:
    """The unit a coach's weights are in (and with it cm or inches). See src/conversion.py."""
    if value not in WEIGHT_UNITS:
        raise HttpError(400, f"{field} must be kg or lb")
    return value


def to_id_list(value: Any, field: str = "athlete_ids") -> list[int]:
    """A list of ids (whole numbers), without repeats."""
    if not isinstance(value, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in value):
        raise HttpError(400, f"{field} must be a list of ids")
    return list(dict.fromkeys(value))


MAX_SETS_AT_ONCE = 500


def to_set_ids(value: Any) -> list[int]:
    ids = to_id_list(value, "set_ids")
    if not 0 < len(ids) <= MAX_SETS_AT_ONCE:
        raise HttpError(400, f"set_ids must list between 1 and {MAX_SETS_AT_ONCE} sets")
    return ids


def optional(convert: Callable, value: Any, field: str):
    """Convert a value that is allowed to be missing or null."""
    return None if value is None else convert(value, field)


def path_id(req: dict) -> int:
    return int(req["params"]["id"])


def validate_subsets(subsets: Any) -> list[dict]:
    """Check the optional subsets list sent when creating a set."""
    if subsets is None:
        return []
    if not isinstance(subsets, list):
        raise HttpError(400, "subsets must be a list")
    for i, sub in enumerate(subsets):
        if not isinstance(sub, dict) or sub.get("exercise_id") is None or sub.get("position") is None:
            raise HttpError(400, f"subsets[{i}] needs exercise_id and position")
    return subsets
