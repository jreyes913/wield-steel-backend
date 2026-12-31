"""Count rows whose parent is missing, for every link in `workout`. Read-only; prints counts only.

    python -m scripts.check_orphans <cluster endpoint>

DSQL has no foreign keys here, so the code keeps these links itself. Exits 1 if any is broken.
"""

from __future__ import annotations

import sys

from .readonly import connect

# (child table, child column, parent table)
LINKS = [
    ("athlete", "coach_id", "coach"), ("program", "coach_id", "coach"),
    ("exercise", "muscle_group_id", "muscle_group"),
    ("lift", "athlete_id", "athlete"),
    ("exercise_set", "lift_id", "lift"),
    ("exercise_subset", "exercise_set_id", "exercise_set"), ("exercise_subset", "exercise_id", "exercise"),
    ("program_lift", "program_id", "program"),
    ("program_exercise_set", "program_lift_id", "program_lift"),
    ("program_exercise_subset", "program_exercise_set_id", "program_exercise_set"),
    ("program_exercise_subset", "exercise_id", "exercise"),
    ("program_assignment", "program_id", "program"), ("program_assignment", "athlete_id", "athlete"),
    ("program_assignment", "coach_id", "coach"),
    ("coach_group", "coach_id", "coach"),
    ("coach_group_member", "group_id", "coach_group"), ("coach_group_member", "athlete_id", "athlete"),
    ("coach_group_member", "coach_id", "coach"),
    ("athlete_note", "coach_id", "coach"), ("athlete_note", "athlete_id", "athlete"),
    ("athlete_note", "lift_id", "lift"),
    ("rate_limit", "athlete_id", "coach"),  # the column holds a coach id
    ("deleted_item", "coach_id", "coach"), ("deleted_item", "athlete_id", "athlete"),
]
# Links that must agree about who owns what.
MISMATCHES = {
    "assignment coach differs from the program's or athlete's":
        """FROM workout.program_assignment x JOIN workout.program p ON p.id = x.program_id
           JOIN workout.athlete a ON a.id = x.athlete_id
           WHERE COALESCE(x.coach_id <> p.coach_id, TRUE) OR COALESCE(x.coach_id <> a.coach_id, TRUE)""",
    "group member coach differs from the group's or athlete's":
        """FROM workout.coach_group_member x JOIN workout.coach_group g ON g.id = x.group_id
           JOIN workout.athlete a ON a.id = x.athlete_id
           WHERE COALESCE(x.coach_id <> g.coach_id, TRUE) OR COALESCE(x.coach_id <> a.coach_id, TRUE)""",
    "note coach differs from the athlete's":
        """FROM workout.athlete_note x JOIN workout.athlete a ON a.id = x.athlete_id
           WHERE COALESCE(x.coach_id <> a.coach_id, TRUE)""",
    "note's lift belongs to another athlete":
        """FROM workout.athlete_note x JOIN workout.lift l ON l.id = x.lift_id WHERE l.athlete_id <> x.athlete_id""",
}
# Expected after a program day is deleted: logged lifts keep the id and the copied names.
EXPECTED = [("lift", "program_lift_id", "program_lift")]

def orphans(query, child, column, parent) -> int:
    return query(f"""SELECT COUNT(*) FROM workout.{child} c LEFT JOIN workout.{parent} p ON p.id = c.{column}
                        WHERE c.{column} IS NOT NULL AND p.id IS NULL""")[0][0]

def report(query) -> tuple[list[str], int]:
    """The lines to print and the number of broken rows."""
    lines, broken = [], 0
    for child, column, parent in LINKS:
        n = orphans(query, child, column, parent)
        broken += n
        lines.append(f"{n:6}  {child}.{column} -> {parent}")
    for label, tail in MISMATCHES.items():
        n = query("SELECT COUNT(*) " + tail)[0][0]
        broken += n
        lines.append(f"{n:6}  {label}")
    for child, column, parent in EXPECTED:
        n = orphans(query, child, column, parent)
        lines.append(f"{n:6}  (expected, not counted) {child}.{column} -> deleted {parent}")
    return lines, broken


def main(endpoint: str) -> int:
    lines, broken = report(connect(endpoint))
    print("\n".join(lines))
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
