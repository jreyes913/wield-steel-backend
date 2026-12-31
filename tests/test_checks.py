"""The read-only database checks (scripts/)."""

from scripts.check_orphans import report
from scripts.check_schema import SCHEMA_FILE, differences, expected

from .conftest import add_athlete, add_lift


def test_the_schema_check_names_each_kind_of_difference():
    columns, indexes = expected(SCHEMA_FILE.read_text())
    assert differences(columns, indexes, columns, indexes) == []
    have_columns, have_indexes = dict(columns), dict(indexes)
    have_columns["athlete", "nickname"] = ("text", "YES", None, False)
    have_columns["athlete", "height"] = ("bigint", "YES", None, False)
    del have_indexes["athlete", ("coach_id",), False]
    found = "\n".join(differences(columns, indexes, have_columns, have_indexes, ["half_built"]))
    for part in ("athlete.nickname: only in the database", "athlete.height: file", "athlete_coach_idx",
                 "half_built: not valid"):
        assert part in found


def test_the_orphan_check_counts_broken_links_only(make_coach, sql):
    coach = make_coach()
    add_lift(coach, add_athlete(coach))
    query = lambda statement: sql(statement)
    assert report(query)[1] == 0
    sql("UPDATE workout.lift SET program_lift_id = 999")  # a deleted program day is allowed
    assert report(query)[1] == 0
    sql("DELETE FROM workout.lift")
    lines, broken = report(query)
    assert broken == 1 and any("     1  exercise_set.lift_id" in line for line in lines)
