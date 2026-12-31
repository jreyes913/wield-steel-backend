"""scripts/add_coach.py, with a pretend Cognito and the stand-in database."""

import pytest
from botocore.exceptions import ClientError

from scripts.add_coach import add_coach


def aws_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "op")


class Cognito:
    def __init__(self):
        self.users, self.invitations, self.fail_after_create = {}, 0, False

    def admin_get_user(self, UserPoolId, Username):
        if Username not in self.users:
            raise aws_error("UserNotFoundException")
        return {"UserAttributes": [{"Name": "sub", "Value": self.users[Username]}]}

    def admin_create_user(self, UserPoolId, Username, MessageAction=None, **_):
        if Username in self.users and MessageAction != "RESEND":
            raise aws_error("UsernameExistsException")
        self.users.setdefault(Username, f"sub-{Username}")
        self.invitations += 1
        if self.fail_after_create:
            self.fail_after_create = False
            raise ConnectionError("lost after the user was made")


class Db:
    def __init__(self, sql):
        self.sql, self.fail = sql, None

    def run(self, statement, **params):
        if self.fail and statement.startswith(self.fail):
            self.fail_times -= 1
            if not self.fail_times:
                self.fail = None
            raise ConnectionError(statement)
        return self.sql(statement, **params)


def coach_rows(sql):
    return sql("SELECT COUNT(*) FROM workout.coach WHERE cognito_sub = 'sub-a@example.test'")[0][0]


def run(cognito, db, **options):
    add_coach(cognito, db, "pool", "a@example.test", "Ann", "Lee", say=lambda line: None, **options)


def test_a_dry_run_changes_nothing(sql):
    cognito = Cognito()
    run(cognito, Db(sql))
    assert cognito.users == {} and coach_rows(sql) == 0


@pytest.mark.parametrize("step", ["create", "insert", "commit"])
def test_running_again_after_a_failure_gives_one_of_each(sql, step):
    cognito, db = Cognito(), Db(sql)
    if step == "create":
        cognito.fail_after_create = True
    else:
        db.fail, db.fail_times = {"insert": "INSERT", "commit": "COMMIT"}[step], 3
    with pytest.raises(ConnectionError):
        run(cognito, db, apply=True)
    run(cognito, db, apply=True)
    run(cognito, db, apply=True)
    assert len(cognito.users) == 1 and cognito.invitations == 1 and coach_rows(sql) == 1


def test_resend_sends_one_more_invitation_only_when_asked(sql):
    cognito, db = Cognito(), Db(sql)
    run(cognito, db, apply=True, resend=True)
    assert cognito.invitations == 1
    run(cognito, db, apply=True, resend=True)
    assert cognito.invitations == 2 and coach_rows(sql) == 1
