"""HTTP API Lambda authorizer."""
from __future__ import annotations

import json
import logging
import os

import boto3

LOGGER = logging.getLogger()
LOGGER.setLevel(logging.INFO)

# Module-scope client reuse across warm invocations.
secrets_client = boto3.client("secretsmanager")

# Fail fast at cold start if env wiring is missing — better than a per-request 500.
TOKEN_SECRET_ARN = os.environ.get("TOKEN_SECRET_ARN")

if not TOKEN_SECRET_ARN:
    raise RuntimeError("TOKEN_SECRET_ARN is not configured")


def handler(event: dict, _context=None) -> dict:
    """Authorize an HTTP API request."""
    provided_token = get_bearer_token(event)

    if provided_token is None:
        log("warning", message="auth_denied", reason="missing_or_malformed_header")
        return authorizer_response(False, "unauthorized")

    try:
        expected_token = read_expected_token()
        is_authorized = provided_token == expected_token

        log("info", message="auth_allowed" if is_authorized else "auth_denied")
        return authorizer_response(is_authorized, "authorized" if is_authorized else "unauthorized")
    except Exception as error:  # noqa: BLE001 - deny on auth failures
        # Deny on any token-fetch failure rather than 500 - never leak whether
        # the secret backend is reachable or how it's configured.
        log("error", message="auth_error", errorName=type(error).__name__)
        return authorizer_response(False, "unauthorized")


def log(level: str, **fields: object) -> None:
    """Emit a single-line JSON log entry."""
    LOGGER.log(getattr(logging, level.upper()), json.dumps({"level": level.upper(), **fields}))


def get_bearer_token(event: dict) -> str | None:
    """Return the bearer token from the request headers."""
    headers = event.get("headers") or {}
    header = headers.get("authorization") or headers.get("Authorization")

    if not isinstance(header, str):
        return None

    if not header.lower().startswith("bearer "):
        return None

    token = header[len("Bearer ") :].strip()
    return token or None


# Always hits Secrets Manager. API Gateway's authoriser cache (ReauthorizeEvery)
# absorbs ~99% of calls before they reach this Lambda, so this is the cold/fan-out
# path only — no in-Lambda token cache is needed.
def read_expected_token() -> str:
    """Read the configured bearer token from Secrets Manager."""
    response = secrets_client.get_secret_value(SecretId=TOKEN_SECRET_ARN)
    secret_string = response.get("SecretString")

    if not secret_string:
        raise RuntimeError("API token secret has no SecretString")

    payload = json.loads(secret_string)
    token = payload.get("token")

    if not isinstance(token, str) or not token:
        raise RuntimeError("API token secret is missing token")

    return token


def authorizer_response(is_authorized: bool, reason: str) -> dict:
    """Build the HTTP API Lambda authorizer response."""
    return {"isAuthorized": is_authorized, "context": {"reason": reason}}
