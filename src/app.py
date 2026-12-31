"""Lambda entry point: auth check, routing, rate limits, error handling and request logging."""

from __future__ import annotations

import hmac
import logging
import time

from . import config, conversion, maintenance, throttle
from .auth import claims_from_event, current_coach_id
from .db import pg_code
from .logs import log_event
from .responses import HttpError, parse_body, respond
from .routes import ROUTES
from .undo import TOO_LARGE

log = logging.getLogger()

ROW_LIMIT = "54000"  # SQLSTATE program_limit_exceeded


def _dispatch(event: dict, method: str, path: str, seen: dict) -> dict:
    """Route one request. `seen` collects the route pattern and coach id for the log line."""
    try:
        claims = claims_from_event(event)  # 401 if not signed in
        path_matched = False
        for route_method, regex, fn, pattern in ROUTES:
            match = regex.match(path)
            if not match:
                continue
            path_matched = True
            if route_method == method:
                seen["route"] = pattern
                coach_id = current_coach_id(claims)
                seen["coach_id"] = coach_id
                body = parse_body(event)
                conversion.guard(coach_id, method, pattern, body)
                action = throttle.action_for(method, pattern)
                if action:
                    throttle.check(coach_id, action)  # 429 when over the limit
                return fn({
                    "coach_id": coach_id,
                    "claims": claims,
                    "params": match.groupdict(),
                    "query": event.get("queryStringParameters") or {},
                    "body": body,
                })
        if path_matched:
            return respond(405, {"error": f"{method} not allowed on {path}"})
        return respond(404, {"error": f"No route for {method} {path}"})
    except HttpError as err:
        return respond(err.status, {"error": str(err)})
    except (ValueError, TypeError) as err:
        return respond(400, {"error": f"Bad input: {err}"})
    except Exception as err:
        # DSQL limits how much one transaction may change. Nothing was changed.
        if pg_code(err) == ROW_LIMIT:
            return respond(409, {"error": TOO_LARGE})
        log.exception("Unhandled error")
        return respond(500, {"error": "Internal server error"})


def _from_cloudfront(event: dict) -> bool:
    """False when the request skipped CloudFront (and so the WAF) and must be refused."""
    if not config.ORIGIN_SECRET:
        return True
    sent = (event.get("headers") or {}).get(config.ORIGIN_HEADER)
    if sent is None:
        return not config.ORIGIN_SECRET_REQUIRED
    return hmac.compare_digest(sent.encode(), config.ORIGIN_SECRET.encode())


def handler(event, context):
    if event.get("source") == maintenance.EVENT_SOURCE:
        return maintenance.run()

    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")

    # Browser CORS preflight. Browsers never attach the token to it, so it must
    # be answered before the sign-in check. API Gateway adds the CORS
    # headers itself from the API's CORS settings.
    if method == "OPTIONS":
        return {"statusCode": 204}

    if not _from_cloudfront(event):
        log_event("origin_check_failed", method=method)
        return respond(403, {"error": "Forbidden"})

    started = time.monotonic()
    seen: dict = {}
    response = _dispatch(event, method, path, seen)
    # One line per request. Only the route pattern (never the raw path with ids), the
    # status and the coach id: no bodies, emails or tokens.
    log_event(
        "request",
        method=method,
        route=seen.get("route", "unmatched"),
        status=response["statusCode"],
        coach_id=seen.get("coach_id"),
        duration_ms=round((time.monotonic() - started) * 1000),
    )
    return response
