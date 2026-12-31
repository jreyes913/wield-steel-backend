"""The invitation message (invite_email/lambda_function.py)."""

from invite_email.lambda_function import lambda_handler


def event(source):
    return {
        "triggerSource": source,
        "request": {"userAttributes": {"email": "new.coach@example.com"}, "usernameParameter": "{username}", "codeParameter": "{####}"},
        "response": {"emailSubject": None, "emailMessage": None},
    }


def test_invitation_has_what_cognito_needs():
    out = lambda_handler(event("CustomMessage_AdminCreateUser"), None)
    message = out["response"]["emailMessage"]
    assert "{username}" in message and "{####}" in message
    assert "Email: <b>new.coach@example.com</b>" in message and "Username" not in message
    assert "Account ID (you don't need this to sign in): {username}" in message
    assert "www.wieldsteel.com" in message and "first athlete" in message
    assert "coach" in out["response"]["emailSubject"]


def test_other_messages_are_left_to_cognito():
    out = lambda_handler(event("CustomMessage_ForgotPassword"), None)
    assert out["response"] == {"emailSubject": None, "emailMessage": None}
