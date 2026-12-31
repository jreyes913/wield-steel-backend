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
- `invite_email/` — the Lambda that writes the coach invitation (see "Invitation email")
- `scripts/` — run by hand; not deployed
- `deploy.sh` — builds `build/wield-steel-backend.zip` and uploads it to Lambda

## Deploy

Requires the AWS CLI with valid credentials (`aws login`).

```bash
./deploy.sh            # build + update the Lambda's code
./deploy.sh --build    # build only
```

## Coaches and athletes

A **coach** signs in (`workout.coach`). An **athlete** is a record that belongs to one coach
(`workout.athlete.coach_id`) and never signs in. Every request is checked against the signed-in
coach's id, and anything belonging to someone else is 404.

Signing in never creates a coach. A Cognito user with no `workout.coach` row gets
`403 {"error": "This account isn't set up as a coach"}`.

### Adding a coach

Sign-up is admin-only. This creates the Cognito sign-in (which emails the invitation) and the
`workout.coach` row. It is a dry run until you add `--apply`, and safe to run again after a failure.

```bash
python -m scripts.add_coach --env staging --email <email> --first <first> --last <last>
```

`--resend` sends the invitation again; invitations expire after 7 days, and Cognito refuses once
they have signed in.

## Data

| Table | What it holds |
|---|---|
| `coach` | `id` (not generated), `cognito_sub`, name, `weight_unit` (`kg`, `lb` or null: the unit every weight and height is stored in) |
| `athlete` | `coach_id`, name, `dob`, `gender`, `height`, `archived_at` |
| `lift` | one session: `athlete_id`, `date`, `body_weight_decimal` (the API's `body_weight`), and `program_lift_id` / `program_name` / `program_day_name` if it came from a program day |
| `exercise_set`, `exercise_subset` | sets; a subset has `reps`, `rir`, `weight` (performed) and `target_reps`, `target_rir`, `target_weight` (planned) |
| `program`, `program_lift`, `program_exercise_set`, `program_exercise_subset` | the coach's templates (`program.coach_id`); a planned subset has `reps`, `rir` and `weight` or `percent_1rm` |
| `program_assignment` | which athletes have which program |
| `athlete_note` | the coach's private notes, optionally on a lift |
| `coach_group`, `coach_group_member` | the coach's groups of athletes |
| `deleted_item` | what was just deleted, as JSON, for undo: `id` (uuid), `coach_id`, `athlete_id` (null for programs and groups), `kind`, `data`, `deleted_at` |

DSQL can't change a column's type, so decimal body weights live in `body_weight_decimal`. The old
integer column `lift.body_weight` is no longer read or written; dropping it is a later job.

The DDL is in `tests/dsql_schema.sql`. Aurora DSQL has no foreign keys, so the code checks
references and deletes children itself.

**Planned and performed.** Applying a program day copies the plan into the `target_*` columns and
leaves `reps`, `rir` and `weight` empty, so an unfinished set never counts as done. A percentage
of 1RM becomes a weight using the athlete's best estimated 1RM in the 90 days before the lift
(empty if there is none). Later program edits never change a logged lift.

**The roster** shows each athlete's last session and flags anyone with none in 10 days
(`src/roster.py`, `INACTIVE_DAYS` in `src/config.py`), from a fixed number of queries.

## Changing the weight unit

`POST /me/weight-unit` converts every stored weight, body weight and height (`src/conversion.py`),
in transactions of 500 rows with a cursor in `unit_conversion`, so it can be resumed and no row is
converted twice. Other changes are refused until it finishes, and undo copies are erased. Free text
and files already downloaded keep the old unit. Schema changes are in `migrations/`; run them before
deploying the code that needs them.

## Excel exports

`src/routes/exports.py` chooses the data and checks ownership (every athlete id, before anything is
read); `src/workbooks.py` writes the files with XlsxWriter. Files travel as base64 inside JSON, so no
API or CORS setting is involved. Limits are in `src/config.py`. A % of 1RM is turned into a weight by
`src/estimates.py`, shared with applying a program day, and rounded to 2.5 kg or 5 lb.

The data workbook's table and column names are a contract (`TABLES` in `src/workbooks.py`), because
coaches' formulas depend on them: only add columns, at the end. Every weight and height appears in both
units, so changing the coach's unit never renames a column.

## Undo

Each delete route copies the rows into `deleted_item` in the same transaction as the delete
(`src/undo.py`), and `POST /undo/{undo_id}` inserts them again with their original ids. A copy
lasts 24 hours: older ones are refused, and are erased when that coach next deletes something
and by the nightly upkeep, because DSQL has no expiry. Deleting an athlete erases every copy holding their data (and takes
them out of copied programs and groups); deleting an account erases all of the coach's copies.

A transaction may change about 3,000 rows. A session or program of 1,000 sets deletes and restores
(tried on staging); at 1,600 sets the delete answers 409 and nothing changes.

```sql
CREATE TABLE workout.deleted_item (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  coach_id   bigint NOT NULL,
  athlete_id bigint,
  kind       text NOT NULL,
  data       text NOT NULL,
  deleted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ASYNC deleted_item_coach_idx ON workout.deleted_item (coach_id);
CREATE INDEX ASYNC deleted_item_athlete_idx ON workout.deleted_item (athlete_id);
```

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

**Rate limit.** Attempts are rows in `workout.request_limit` (`migrations/002_request_limit.sql`).
Old rows are deleted whenever that coach's counter is read, and by the nightly upkeep; DSQL has no
TTL. Which routes are limited is in `src/throttle.py`, and the limits in `src/config.py`. The older
`rate_limit` table is no longer written, and can be dropped in a later release.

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

**Nightly upkeep.** An EventBridge rule invokes the backend Lambda every 5 minutes from 04:00 to
05:55 UTC with `{"source": "wield-steel.maintenance"}` (`src/maintenance.py`). It erases expired undo
copies and rate-limit attempts, and keeps the cluster awake for the 05:00 backup: AWS Backup can't
back up an idle DSQL cluster. Set up once:

```bash
R=us-east-2
FN=$(aws lambda get-function --region $R --function-name wield-steel-backend --query Configuration.FunctionArn --output text)
RULE=$(aws events put-rule --region $R --name wield-steel-maintenance \
  --schedule-expression 'cron(0/5 4-5 * * ? *)' --query RuleArn --output text)
aws lambda add-permission --region $R --function-name wield-steel-backend --statement-id maintenance \
  --action lambda:InvokeFunction --principal events.amazonaws.com --source-arn $RULE
aws events put-targets --region $R --rule wield-steel-maintenance \
  --targets "[{\"Id\":\"backend\",\"Arn\":\"$FN\",\"Input\":\"{\\\"source\\\":\\\"wield-steel.maintenance\\\"}\"}]"
```

## Backups

AWS Backup plan `wield-steel-daily` backs the production cluster up at 05:00 UTC and keeps 35 days in
`wield-steel-vault`. Point-in-time recovery (35 days) is a second way back (it needs a current AWS CLI):

```bash
aws dsql update-cluster --region us-east-2 --identifier <cluster> \
  --recovery-period-in-days 35
aws dsql get-cluster --region us-east-2 --identifier <cluster> --query recoveryDetails
```

The rule `wield-steel-backup-failed` emails the alerts topic when a backup job fails. The topic's
access policy needs a statement that lets `events.amazonaws.com` call `sns:Publish`.

```bash
aws events put-rule --region us-east-2 --name wield-steel-backup-failed --event-pattern \
  '{"source":["aws.backup"],"detail-type":["Backup Job State Change"],"detail":{"state":["FAILED","ABORTED","EXPIRED"]}}'
aws events put-targets --region us-east-2 --rule wield-steel-backup-failed \
  --targets Id=alerts,Arn=arn:aws:sns:us-east-2:<account>:wield-steel-alerts
```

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

## Invitation email

`invite_email/lambda_function.py` is the code of the Lambda `custom-email-invite` (Python 3.13,
handler `lambda_function.lambda_handler`, role `custom-email-invite-role`, which only writes
logs). The user pool calls it to write the email a new coach gets from `admin-create-user`.
`deploy.sh` doesn't touch it. To update it (needs `zip`):

```bash
(cd invite_email && zip -q /tmp/invite.zip lambda_function.py)
aws lambda update-function-code --region us-east-2 --function-name custom-email-invite \
  --zip-file fileb:///tmp/invite.zip
```

## Releasing and rolling back

Additions ship backend first; removals ship frontend first, and the backend removal waits one
release, because an open tab keeps running the old frontend.

1. Run the new files in `migrations/`, one statement per transaction, before the code that needs them.
2. Staging: `FUNCTION_NAME=wield-steel-backend-staging ./deploy.sh`, and try it with made-up data.
3. Production: `./deploy.sh`, then tag what you deployed: `git tag release-$(date +%F) && git push --tags`
   (add `.2` for a second release in a day).

**Roll back the backend:** `git checkout <last good tag> && ./deploy.sh`.
**Roll back the frontend** (in its repository): `git revert <commit> && git push`, or redeploy an old
build in the Amplify console. Neither undoes environment variables, IAM, Lambda settings, schema or data.

## Restoring from a backup

This has not been run yet. It creates a cluster holding real personal data, so delete it afterwards.

```bash
R=us-east-2
aws backup list-recovery-points-by-backup-vault --region $R --backup-vault-name wield-steel-vault \
  --query 'RecoveryPoints[].[CreationDate,Status,RecoveryPointArn]' --output text
aws backup start-restore-job --region $R --recovery-point-arn <arn> \
  --iam-role-arn arn:aws:iam::<account>:role/wield-steel-backup-role \
  --metadata '{"regionalConfig":"[{\"region\":\"us-east-2\",\"isDeletionProtectionEnabled\":false}]"}'
aws backup describe-restore-job --region $R --restore-job-id <id>   # until COMPLETED
python -m scripts.check_schema  <new-id>.dsql.us-east-2.on.aws      # expect: no differences
python -m scripts.check_orphans <new-id>.dsql.us-east-2.on.aws      # expect: all 0
# compare table row counts with production, then:
aws dsql delete-cluster --region $R --identifier <new-id>
```

Nothing uses the restored cluster unless `DSQL_ENDPOINT` is changed. A point-in-time restore uses
`aws dsql create-cluster --source` instead.

## Database checks

Both only read (`BEGIN READ ONLY`, SELECT only) and print no personal data. They need `aws login`.

```bash
python -m scripts.check_schema  <cluster>.dsql.us-east-2.on.aws   # schema against tests/dsql_schema.sql
python -m scripts.check_orphans <cluster>.dsql.us-east-2.on.aws   # rows whose parent is missing
```

## Running the tests

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest
```

The tests call the real Lambda handler against an in-memory SQLite database that stands in for
DSQL (`tests/conftest.py` replaces only `get_conn()`), so they need no AWS access and never touch
the `workout` schema. They cover sign-in without a coach row, another coach's ids on every route,
planned and performed work, the roster, units, undo, deletion and export and rate limits.
SQLite is not DSQL, so `tests/test_real_dsql.py` runs the main flows against a real cluster. It is skipped unless both variables are set:

```bash
DSQL_TEST_ENDPOINT=<staging cluster endpoint> DSQL_TEST_SCHEMA=wield_test python -m pytest tests/test_real_dsql.py
```

Use the staging cluster, never production; the run refuses the production endpoint and the name
`workout`. It needs `aws login` credentials (it asks the AWS CLI for a DSQL token), and drops and
recreates the tables in the scratch schema (`wield_test`) each run. Keep
`tests/dsql_schema.sql` in step with production. Row limits per transaction are not tested there (see "Undo").
`requirements-dev.txt` is not read by `deploy.sh`, so the Lambda package is unchanged.
