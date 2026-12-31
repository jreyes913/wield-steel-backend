"""athlete.coach_id and program.coach_id are nullable. A row with no owner reaches nobody."""

from .conftest import add_athlete, ok


def test_an_ownerless_row_reaches_no_coach(make_coach, sql):
    coach = make_coach()
    mine = add_athlete(coach, "Mine")
    sql("INSERT INTO workout.athlete (id, first_name) VALUES (500, 'Nobody')")
    sql("INSERT INTO workout.program (id, name) VALUES (600, 'Orphan')")
    sql("INSERT INTO workout.program_lift (id, program_id, name) VALUES (700, 600, 'Day')")
    sql("INSERT INTO workout.program_assignment (program_id, athlete_id, coach_id, assigned_at) "
        "VALUES (600, :a, 0, '2026-01-01')", a=mine)

    for path in ("/athletes/500", "/athletes/500/export", "/athletes/500/lifts", "/programs/600"):
        assert coach.get(path)[0] == 404, path
    assert coach.delete("/athletes/500", {"confirm": "Nobody"})[0] == 404
    assert coach.delete("/programs/600")[0] == 404
    lift = ok(coach.post(f"/athletes/{mine}/lifts", {"date": "2026-01-05"}), 201)["id"]
    assert coach.post(f"/lifts/{lift}/apply", {"program_day_id": 700})[0] == 404
    for path in ("/athletes", "/roster", "/programs", "/me/export", f"/athletes/{mine}/export",
                 f"/athletes/{mine}/programs"):
        body = str(ok(coach.get(path)))
        assert "Nobody" not in body and "Orphan" not in body, path
