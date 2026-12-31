"""Invite a coach: their Cognito sign-in and their workout.coach row.

    python -m scripts.add_coach --env staging --email a@b.com --first Ann --last Lee           # dry run
    python -m scripts.add_coach --env staging --email a@b.com --first Ann --last Lee --apply

Safe to run again after any failure: an existing sign-in or row is reused, and only creating the
sign-in (or --resend) sends an invitation. Needs the AWS CLI signed in (`aws login`).
"""

from __future__ import annotations

import argparse
import ssl
import sys

import boto3
import pg8000.native as pg
from botocore.exceptions import ClientError

REGION = "us-east-2"
ENVIRONMENTS = {
    "staging": {"pool": "us-east-2_XDQcri7AS", "cluster": "rvugtya5xyrzoy6uyuixxhewia"},
    "production": {"pool": "us-east-2_LAaNM8OAn", "cluster": "p5uf2zm2ofkryaqk4vcqss3hka"},
}
ATTEMPTS = 3  # a DSQL conflict, or another run taking the same id


def find_sub(cognito, pool: str, email: str) -> str | None:
    try:
        user = cognito.admin_get_user(UserPoolId=pool, Username=email)
    except ClientError as err:
        if err.response["Error"]["Code"] == "UserNotFoundException":
            return None
        raise
    return next(a["Value"] for a in user["UserAttributes"] if a["Name"] == "sub")


def invite(cognito, pool: str, email: str, resend: bool = False) -> None:
    extra = {"MessageAction": "RESEND"} if resend else {
        "UserAttributes": [{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}]}
    try:
        cognito.admin_create_user(UserPoolId=pool, Username=email, DesiredDeliveryMediums=["EMAIL"], **extra)
    except ClientError as err:
        if resend or err.response["Error"]["Code"] != "UsernameExistsException":
            raise


def has_row(db, sub: str) -> bool:
    return bool(db.run("SELECT id FROM workout.coach WHERE cognito_sub = :sub", sub=sub))


def insert_row(db, sub: str, first: str, last: str) -> None:
    """Add the coach under the next free id, unless their row is already there."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            db.run("BEGIN")
            if not has_row(db, sub):
                [[next_id]] = db.run("SELECT COALESCE(MAX(id), 0) + 1 FROM workout.coach")
                db.run("INSERT INTO workout.coach (id, cognito_sub, first_name, last_name) "
                       "VALUES (:id, :sub, :first, :last)", id=next_id, sub=sub, first=first, last=last)
            db.run("COMMIT")
            return
        except Exception:
            db.run("ROLLBACK")
            if attempt == ATTEMPTS:
                raise


def add_coach(cognito, db, pool: str, email: str, first: str, last: str,
              apply: bool = False, resend: bool = False, say=print) -> None:
    sub = find_sub(cognito, pool, email)
    row = sub is not None and has_row(db, sub)
    say(f"Sign-in: {'exists' if sub else 'to create (sends the invitation)'}")
    say(f"Coach row: {'exists' if row else 'to add'}")
    if resend:
        say("Invitation: to send again" if sub else "Invitation: sent when the sign-in is created")
    if not apply:
        say("Dry run; nothing changed. Add --apply to do it.")
        return
    created = sub is None
    if created:
        invite(cognito, pool, email)
        sub = find_sub(cognito, pool, email)
    insert_row(db, sub, first, last)
    if resend and not created:
        invite(cognito, pool, email, resend=True)  # Cognito refuses once they have signed in
    say("Done.")


def connect(cluster: str):
    host = f"{cluster}.dsql.{REGION}.on.aws"
    token = boto3.client("dsql", region_name=REGION).generate_db_connect_admin_auth_token(
        Hostname=host, Region=REGION)
    return pg.Connection(user="admin", password=token, host=host, port=5432, database="postgres",
                         ssl_context=ssl.create_default_context(), timeout=30)


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description="Invite a coach.")
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--email", required=True)
    parser.add_argument("--first", required=True)
    parser.add_argument("--last", required=True)
    parser.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    parser.add_argument("--resend", action="store_true", help="send the invitation again")
    args = parser.parse_args(argv)
    env = ENVIRONMENTS[args.env]
    add_coach(boto3.client("cognito-idp", region_name=REGION), connect(env["cluster"]), env["pool"],
              args.email.strip(), args.first.strip(), args.last.strip(), args.apply, args.resend)


if __name__ == "__main__":
    main(sys.argv[1:])
