"""Workout Tracker API — one Lambda, many endpoints.

Runs behind API Gateway (HTTP API) and talks to Aurora DSQL.

Environment variables (set in the Lambda console):
    DSQL_ENDPOINT   e.g. abc123.dsql.us-east-2.on.aws
    COGNITO_USER_POOL_ID   e.g. us-east-2_LAaNM8OAn (DELETE /me removes the sign-in; the
                    role needs cognito-idp:AdminDeleteUser on that pool)
    ORIGIN_SECRET   optional. Value CloudFront sends in the X-Origin-Verify header; a wrong
                    value gets 403 (OPTIONS is exempt)
    ORIGIN_SECRET_REQUIRED   "true" to also refuse requests with no such header, which
                    closes the direct execute-api address
    AWS_REGION      set automatically by Lambda

Every request must come through API Gateway with a valid Cognito login. The caller's identity
is read from the token, never from the request body.

The app is for a coach evaluating their athletes. A coach signs in (workout.coach). An athlete
is a record that belongs to one coach and never signs in. Every request is limited to the
signed-in coach's own athletes, programs, groups and notes; anything else is 404, so other ids
aren't revealed. A signed-in user with no coach row gets 403 and nothing is created for them
(coaches are added by hand, see README).

It is also run on a schedule by EventBridge with {"source": "wield-steel.maintenance"}, which
is not an API request (src/maintenance.py).

Endpoints
---------
Coach
    GET    /me                          {id, first_name, last_name, weight_unit, converting}
    PUT    /me                          {first_name?, last_name?, weight_unit?}  weight_unit only
                                        sets a first unit; 409 once there is one
    GET    /me/weight-unit              {weight_unit, weights, body_weights, heights}: how many
                                        numbers a change would convert
    POST   /me/weight-unit              {to, convert, confirm?}  convert every stored number, or
                                        (convert false, confirm = to) only relabel. 202 until done.
                                        Until then every other change is 409. A change that sends a
                                        weight_unit other than the coach's is 409 too
    GET    /me/export                   everything you hold as JSON; never cognito_sub
    DELETE /me                          {confirm: "DELETE"}  every athlete, program and group, then
                                        your coach row and sign-in. 200 {done: true} when finished,
                                        202 {done: false} to send the same request again

Athletes
    GET    /roster                      one entry per active athlete with key numbers and flags,
                                        flagged first; optional ?today=YYYY-MM-DD
    GET    /athletes                    every athlete, archived ones marked
    POST   /athletes                    {first_name, last_name?, dob?, gender?, height?}
    GET    /athletes/{id}               profile, stats and recent bests; optional ?today=
    PUT    /athletes/{id}               {first_name?, last_name?, dob?, gender?, height?, archived?}
    DELETE /athletes/{id}               {confirm: "<their name>"}  lifts, notes, assignments and
                                        group memberships too, not programs; 202 as for DELETE /me
    GET    /athletes/{id}/export        everything held about them
    GET    /athletes/{id}/lifts         newest first
    POST   /athletes/{id}/lifts         {date, body_weight?, program_day_id?}  body_weight may have
                                        decimals, and can't be negative
    GET    /athletes/{id}/programs      assigned programs, with their days
    GET    /athletes/{id}/progress/body-weight   optional ?start=YYYY-MM-DD&end=YYYY-MM-DD
    GET    /athletes/{id}/progress/strength      ?exercise_id=1, optional start/end
    GET    /athletes/{id}/notes         newest first
    POST   /athletes/{id}/notes         {body, lift_id?}
    PUT    /notes/{id}                  {body}
    DELETE /notes/{id}

Undo. Every DELETE below, and DELETE /notes/{id}, answers {deleted, undo_id}.
    POST   /undo/{undo_id}              puts it back with the same ids; once, for 24 hours. 404 if
                                        unknown, used or not yours; 409 if it can't go back.
                                        Deleting an athlete or account can't be undone

Excel files. Each answers {filename, content_type, data: base64}. A coach needs a unit first.
    POST   /exports/program             {program_id, athlete_ids, today}  one workbook per
                                        athlete (several in a .zip), plus missing: the % 1RM
                                        weights left blank for lack of an estimate
    POST   /exports/data                {athlete_ids, start, end, today?}  flat named tables of
                                        performed sets, sessions, athletes and body weight

Reference data (shared by everyone)
    GET    /muscle-groups
    GET    /exercises

Logged workouts
    GET    /lifts/{id}                  sets and subsets, the athlete's name, and per exercise
                                        their sets from the most recent earlier lift
    PUT    /lifts/{id}                  {date?, body_weight?}
    DELETE /lifts/{id}                  deletes the lift, its sets and subsets
    POST   /lifts/{id}/sets             {position, subsets: [{exercise_id, position, reps?, rir?, weight?}]}
    POST   /lifts/{id}/apply            {program_day_id}  the plan goes into target_reps, target_rir
                                        and target_weight; reps, rir and weight stay empty. 409 if
                                        the lift already follows a different day
    PUT    /lifts/{id}/results          {subsets: [{id, reps, rir, weight}]}  all saved or none
    POST   /lifts/{id}/sets/delete      {set_ids}  several of its sets, all or none, one undo_id
    DELETE /sets/{id}                   deletes the set and its subsets
    POST   /sets/{id}/subsets           {exercise_id, position, reps?, rir?, weight?}
    PUT    /subsets/{id}                {exercise_id?, position?, reps?, rir?, weight?}
    DELETE /subsets/{id}

Programs (templates). A program has days, days have sets, sets have subsets.
    GET    /programs                    your programs, each with athlete_ids
    POST   /programs                    {name, start_date?, end_date?}
    GET    /programs/{id}               the full tree: days -> sets -> subsets, and athlete_ids
    PUT    /programs/{id}               {name?, start_date?, end_date?}
    DELETE /programs/{id}               everything under it and its assignments; logged lifts
                                        keep their targets and program names
    PUT    /programs/{id}/athletes      {athlete_ids}  replaces the assignments
    POST   /programs/{id}/days          {name}
    PUT    /program-days/{id}           {name}
    DELETE /program-days/{id}
    POST   /program-days/{id}/sets      {position, subsets: [{exercise_id, position, reps?, rir?,
                                        weight?, percent_1rm?}]}  weight or percent_1rm, not both
    POST   /program-days/{id}/sets/delete  {set_ids}  as for a lift's sets
    DELETE /program-sets/{id}
    POST   /program-sets/{id}/subsets   one subset, as above
    PUT    /program-subsets/{id}        any of the subset fields
    DELETE /program-subsets/{id}

Coach groups
    GET    /coach-groups                [{id, name, athlete_ids}]
    POST   /coach-groups                {name, athlete_ids?}
    PUT    /coach-groups/{id}           {name?, athlete_ids?}
    DELETE /coach-groups/{id}

CORS allows GET, POST, PUT and DELETE only, so don't add PATCH routes.

Limits and logging
------------------
Per coach, at most 20 attempts per hour (answered with 429) on POST /coach-groups. Attempts
are rows in workout.request_limit (see README). Every request logs one JSON line: event, method,
route pattern, status, coach_id, duration_ms. Never bodies, emails or tokens.

Notes on Aurora DSQL
--------------------
* No foreign keys: parents are checked before inserting children, and
  deletes remove children first, inside one transaction.
* Queries are kept to simple shapes (plain JOINs, one-row lookups, deletes
  by a single id) because DSQL rejects some PostgreSQL query forms.

Code layout (src/)
------------------
    app.py          handler: auth check, routing, rate limits, error handling, request log
    throttle.py     per-coach attempt limits (workout.request_limit)
    logs.py         log_event(): one JSON object per log line
    routes/         one module per endpoint group, plus the ROUTES table
    undo.py         copies of what was deleted, kept 24 hours
    auth.py         caller identity and ownership checks
    db.py           DSQL connection, query(), transaction()
    rows.py         assert_exists(), update_row()
    cascade.py      child-first deletes
    strength.py     1RM / intensity / load / volume math
    roster.py       the numbers on the roster and athlete pages (no database access)
    deletion.py     deleting an athlete in small transactions
    validation.py   input converters (to_int, to_date, ...)
    responses.py    HttpError, respond(), parse_body()
    config.py       environment variables and constants

Handler setting in Lambda: lambda_function.handler
"""

from src.app import handler

__all__ = ["handler"]
