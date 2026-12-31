"""The `custom-email-invite` Lambda: writes the invitation Cognito sends to a new coach.

Cognito calls it (Custom message trigger) and sends what it puts in event["response"].
The message must contain both usernameParameter and codeParameter, or Cognito won't use it.
"""


def lambda_handler(event, context):
    if event["triggerSource"] == "CustomMessage_AdminCreateUser":
        req = event["request"]
        name = req["userAttributes"].get("given_name", "there")
        event["response"]["emailSubject"] = "Welcome to Wield Steel — your coach account is ready"
        event["response"]["emailMessage"] = f"""
        <h2>Hi {name},</h2>
        <p>Your Wield Steel coach account has been created. Here are your sign-in details:</p>
        <p>Username: <b>{req['usernameParameter']}</b><br>
           Temporary password: <b>{req['codeParameter']}</b></p>
        <h3>Getting started</h3>
        <ol>
          <li>Sign in at <a href="https://www.wieldsteel.com">www.wieldsteel.com</a> with the temporary password</li>
          <li>Choose a new password when asked</li>
          <li>Add your name on <b>Profile</b></li>
          <li>Add your first athlete on <b>Athletes</b></li>
        </ol>
        """
    return event
