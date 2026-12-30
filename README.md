# wield-steel-backend

Wield Steel API, for a coach evaluating their athletes: a single AWS Lambda (`wield-steel-backend`, Python 3.13, x86_64, us-east-2)
behind API Gateway (HTTP API, Cognito auth), backed by Aurora DSQL.
See the docstring at the top of `lambda_function.py` for the endpoint list.

## Layout

- `lambda_function.py` — Lambda entry point (handler: `lambda_function.handler`); re-exports `src.app.handler`
- `src/` — the API package (routes, auth, database, validation)
- `requirements.txt` — pinned dependencies, bundled into the deployment zip
- `requirements-dev.txt` — test-only dependencies (`pytest`); never bundled
- `tests/` — pytest suite
- `deploy.sh` — builds `build/wield-steel-backend.zip` and uploads it to Lambda

## Deploy

Requires the AWS CLI with valid credentials (`aws login`) and `zip`.

```bash
./deploy.sh            # build + update the Lambda's code
./deploy.sh --build    # build only
```

## Coaches and athletes

A **coach** signs in (`workout.coach`). An **athlete** is a record that belongs to one coach
(`workout.athlete.coach_id`) and never signs in. Every request is checked against the signed-in
coach's id, and anything belonging to someone else is 404.

Signing in never creates a coach. A Cognito user with no `workout.coach` row (including anyone
who used to log their own training) gets `403 {"error": "This account isn't set up as a
coach"}`.

### Adding a coach

Create their Cognito user (sign-up is admin-only), find its `sub`, then in the DSQL query editor
pick an id no coach uses yet and insert the row:

```bash
aws cognito-idp admin-get-user --user-pool-id <pool> --username <user> \
  --query "UserAttributes[?Name=='sub'].Value" --output text
```

```sql
SELECT id FROM workout.coach ORDER BY id;          -- ids already taken
INSERT INTO workout.coach (id, cognito_sub, first_name, last_name)
VALUES (<unused id>, '<sub>', 'First', 'Last');
```

The first coach's id is the athlete id they had before the change (the migration does this), so
their old `coach_group` and `rate_limit` rows still match.

## Data

| Table | What it holds |
|---|---|
| `coach` | `id` (not generated), `cognito_sub`, name |
| `athlete` | `coach_id`, name, `dob`, `gender`, `height`, `archived_at`. `cognito_sub` and `username` are empty for athletes added by the coach |
| `lift` | one session: `athlete_id`, `date`, `body_weight`, and `program_lift_id` / `program_name` / `program_day_name` if it came from a program day |
| `exercise_set`, `exercise_subset` | sets; a subset has `reps`, `rir`, `weight` (performed) and `target_reps`, `target_rir`, `target_weight` (planned) |
| `program`, `program_lift`, `program_exercise_set`, `program_exercise_subset` | the coach's templates (`program.coach_id`); a planned subset has `reps`, `rir` and `weight` or `percent_1rm` |
| `program_assignment` | which athletes have which program |
| `athlete_note` | the coach's private notes, optionally on a lift |
| `coach_group`, `coach_group_member` | the coach's groups of athletes |

The DDL is in `tests/dsql_schema.sql`. Aurora DSQL has no foreign keys, so the code checks
references and deletes children itself.

**Planned and performed.** Applying a program day copies the plan into the `target_*` columns and
leaves `reps`, `rir` and `weight` empty, so an unfinished set never counts as done. A percentage
of 1RM becomes a weight using the athlete's best estimated 1RM in the 90 days before the lift
(empty if there is none). Later program edits never change a logged lift.

**Roster numbers** are worked out in `src/roster.py` (no database access) from a fixed number of
queries. Thresholds are in `src/config.py`. Completion can't see sessions that were skipped
entirely, because programs have no schedule.

### Old tables and columns

Nothing was dropped when the app became coach-only. These are no longer read and can go in a
later job, together with `tests/dsql_schema_before_coach_only.sql`: tables `friendship`,
`coaching` and `migration_log`; columns `program.is_public`, `program.assigned_by`,
`program.source_program_id`, `athlete.cognito_sub` and `athlete.username`; and the leftover
program rows with `source_program_id` set (and no `coach_id`).

## Migrating an older database

`scripts/migrate_coach_only.py` turns the old one-account-per-athlete database into this shape.
Run it with the venv (see "Running the tests") and `aws login`:

```bash
python scripts/migrate_coach_only.py <cluster endpoint> <coach's username>           # dry run
python scripts/migrate_coach_only.py <cluster endpoint> <coach's username> --apply
```

The dry run changes nothing and lists who the coach gets and which accounts stay unlinked (add
any with `--include <username>`). `--apply` first saves every table as JSON to
`~/wield-steel-backups/` (`--backup-dir` to change it; never inside the repo), then adds the new
tables and columns and moves the data. It deletes nothing and is safe to run again. Run it
before deploying the new code, and once more after, to pick up anything logged in between.

**Rollback.** The migration only adds to the schema and relaxes constraints, so the previous
Lambda package still runs against it. Save it before deploying:
`curl -o previous.zip "$(aws lambda get-function --function-name wield-steel-backend --query Code.Location --output text)"`,
and restore with `aws lambda update-function-code --zip-file fileb://previous.zip`.

## Account export, athlete export and deletion

`GET /me/export` returns everything the coach holds. `GET /athletes/{id}/export` returns one
athlete's profile, lifts, assigned programs, groups and the coach's notes about them.

`DELETE /athletes/{id} {confirm: "<athlete's name>"}` deletes that athlete's lifts, notes,
assignments, group memberships and record; programs stay. `DELETE /me {confirm: "DELETE"}` does
the same for all the coach's athletes, then programs, groups, the coach row and the Cognito user.
Both run in small transactions because DSQL limits the rows one transaction can change. After 20
seconds they answer `202 {done: false}`; send the same request again until `200 {done: true}`.
If the database part of `DELETE /me` succeeds but Cognito fails, it answers 502 and says the data
is already gone.

Needs, set by the owner: env var `COGNITO_USER_POOL_ID`, and `cognito-idp:AdminDeleteUser` on
the pool for the Lambda's role.

Lambda configuration (env vars `DSQL_ENDPOINT` and `COGNITO_USER_POOL_ID`, IAM role, API Gateway
routes) is managed in the AWS console and is not changed by `deploy.sh`.
Note that `aws lambda update-function-configuration --environment` replaces the whole variable
map, so always include every variable (`DSQL_ENDPOINT`, `COGNITO_USER_POOL_ID`, `ORIGIN_SECRET`,
`ORIGIN_SECRET_REQUIRED`).

**Closing the execute-api bypass.** The CloudFront origin sends a secret header
`X-Origin-Verify`; the Lambda compares it with env var `ORIGIN_SECRET` (`src/app.py`). With
`ORIGIN_SECRET_REQUIRED=true` a request without the header gets 403, so calling the
`execute-api` address directly (which skips the WAF) fails. `OPTIONS` preflights are exempt.
To rotate: deploy with the new secret in `ORIGIN_SECRET` and `ORIGIN_SECRET_REQUIRED` unset,
change the CloudFront header, then set `ORIGIN_SECRET_REQUIRED=true` again.

## Limits, logging and monitoring

**Rate limit table (owner runs this first).** Without it the limits are skipped (a
`rate_limit_table_missing` line is logged):

```sql
CREATE TABLE workout.rate_limit (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  athlete_id bigint NOT NULL,
  action     text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ASYNC rate_limit_lookup ON workout.rate_limit (athlete_id, action, created_at);
```

`athlete_id` holds the coach's id (the column is from before the app was coach-only). Only
`POST /exercises` and `POST /coach-groups` are limited. Old rows are deleted whenever that
coach's counter is read; DSQL has no TTL. Limits are in `src/config.py`
(`RATE_LIMIT_MAX`, `RATE_LIMIT_WINDOW_MINUTES`).

**Logs.** Each request writes `{"event":"request","method","route","status","coach_id",
"duration_ms"}` (route is the pattern, such as `/lifts/{id}`). A failed database connection
writes `{"event":"dsql_connect_failed","error":"<ExceptionName>"}`. For the CloudWatch metric
filter on the Lambda's log group use the pattern `{ $.event = "dsql_connect_failed" }`, and for
server errors `{ $.event = "request" && $.status >= 500 }`.

**WAF alarm.** An organization policy denies creating alarms in us-east-1, where the CloudFront
WAF reports `BlockedRequests` (reading it is allowed). So the Lambda `wield-steel-waf-metric`
(`monitoring/waf_blocked_requests.py`, run every 5 minutes by the EventBridge rule of the same
name, role `wield-steel-waf-metric-role`) copies the previous 5-minute total into
`WieldSteel/WafBlockedRequests` in us-east-2, and the alarm `waf-blocked-requests` (100 or more
in 5 minutes, a placeholder threshold) emails the alerts topic. Update the code with
`zip f.zip waf_blocked_requests.py` and `aws lambda update-function-code`; `deploy.sh` does not
touch it. It only reads us-east-1 and creates nothing there.

**Staging.** `deploy.sh` reads `FUNCTION_NAME` and `AWS_REGION`, so a staging Lambda is deployed with
`FUNCTION_NAME=wield-steel-backend-staging ./deploy.sh`. Staging needs its own DSQL cluster
(`DSQL_ENDPOINT`), Cognito pool (`COGNITO_USER_POOL_ID`) and HTTP API pointing at that Lambda; a
second stage on the production API would still call the production Lambda. Never copy real user
data into it.

Staging as built (us-east-2, 2026-11-04): DSQL cluster `rvugtya5xyrzoy6uyuixxhewia` (deletion
protection off), Cognito pool `us-east-2_XDQcri7AS` (client `483euju4s3l5fhf6l2gp9i715a`),
Lambda `wield-steel-backend-staging` with its own role, HTTP API `iev40if5y5` (CORS allows
localhost and the Amplify `staging` branch), and the Amplify branch `staging`. The schema was
rebuilt from production and only the shared `muscle_group` and `exercise` rows were copied.
Staging has no `ORIGIN_SECRET`, so its execute-api address is open. Add testers with
`aws cognito-idp admin-create-user` (sign-up is admin-only there too).

## Running the tests

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest
```

The tests call the real Lambda handler against an in-memory SQLite database that stands in for
DSQL (`tests/conftest.py` replaces only `get_conn()`), so they need no AWS access and never touch
the `workout` schema. They cover sign-in without a coach row, another coach's ids on every route,
planned and performed work, the roster numbers, deletion and export, rate limits and the
migration. SQLite is not DSQL, so `tests/test_real_dsql.py` runs the main flows and the migration
against a real cluster. It is skipped unless both variables are set:

```bash
DSQL_TEST_ENDPOINT=<staging cluster endpoint> DSQL_TEST_SCHEMA=wield_test python -m pytest tests/test_real_dsql.py
```

Use the staging cluster, never production; the run refuses the production endpoint and the name
`workout`. It needs `aws login` credentials (it asks the AWS CLI for a DSQL token), and drops and
recreates the tables in the scratch schemas (`wield_test`, `wield_test_migrate`) each run. Keep
`tests/dsql_schema.sql` in step with production. Row limits per transaction are still not tested.
`requirements-dev.txt` is not read by `deploy.sh`, so the Lambda package is unchanged.
