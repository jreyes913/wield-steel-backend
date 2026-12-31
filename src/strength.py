"""Strength math: the estimated 1RM. No database access."""

from __future__ import annotations


def estimate_1rm(weight: float, reps: int, rir: int | None) -> float | None:
    """Estimated one-rep max from a set. Only sets with RIR below 6 qualify."""
    if rir is None or rir >= 6:
        return None
    divisor = 30 if rir <= 3 else 40
    return weight * (1 + (reps + rir) / divisor)
