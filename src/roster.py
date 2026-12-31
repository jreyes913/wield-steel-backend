"""What a coach sees about each athlete on the roster. No database access.

The routes load the newest session date for each athlete and pass it here.
"""

from __future__ import annotations

from datetime import date

from .config import INACTIVE_DAYS


def as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def athlete_stats(today: date, last_session) -> dict:
    """Everything on one roster line.

    last_session: date of the athlete's newest lift up to today, or None.
    """
    last = as_date(last_session) if last_session else None
    days = (today - last).days if last else None
    return {
        "last_session": last,
        "days_since_last": days,
        "flags": ["inactive"] if days is None or days >= INACTIVE_DAYS else [],
    }
