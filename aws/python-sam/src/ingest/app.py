"""HTTP API ingest Lambda. Validates POST /records and stores it in DynamoDB."""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import re
import uuid

import boto3

LOGGER = logging.getLogger()
LOGGER.setLevel(logging.INFO)

# Module-scope client reuse across warm invocations.
DYNAMODB_CLIENT = boto3.client("dynamodb")

# Fail fast at cold start if env wiring is missing — better than a per-request 500.
TABLE_NAME = os.environ.get("TABLE_NAME")

if not TABLE_NAME:
    raise RuntimeError("TABLE_NAME is not configured")

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
ALLOWED_FIELDS = ["name", "email", "message"]


def handler(event: dict, _context=None) -> dict:
    """Validate the request body and save a record to DynamoDB."""
    request_id = (event.get("requestContext") or {}).get("requestId", "unknown")

    try:
        payload = read_payload(event)
    except ValueError as error:
        log("warning", message="validation_failed", requestId=request_id, reason=str(error))
        return json_response(400, {"message": "Invalid request body"})

    record_id = str(uuid.uuid4())
    created_at = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    record = {"recordId": record_id, "createdAt": created_at, "requestId": request_id, **payload}

    try:
        save_record(record)
        log("info", message="record_created", requestId=request_id, recordId=record_id)
        return json_response(201, {"recordId": record_id, "createdAt": created_at})
    except Exception as error:  # noqa: BLE001 - keep API errors generic
        log("error", message="record_write_failed", requestId=request_id, errorName=type(error).__name__)
        return json_response(500, {"message": "Internal server error"})


def log(level: str, **fields: object) -> None:
    """Emit a single-line JSON log entry."""
    LOGGER.log(getattr(logging, level.upper()), json.dumps({"level": level.upper(), **fields}))


def read_payload(event: dict) -> dict:
    """Read and validate the request body."""
    body = parse_json_body(event)

    return validate_record(body)


def json_response(status_code: int, body: dict) -> dict:
    """Return a JSON HTTP API response."""
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
        "body": json.dumps(body),
    }


def parse_json_body(event: dict) -> object:
    """Parse the API Gateway request body as JSON."""
    body = event.get("body")

    if not body:
        raise ValueError("missing_body")

    raw = base64.b64decode(body).decode("utf-8") if event.get("isBase64Encoded") else body

    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError("invalid_json") from error


def validate_record(payload: object) -> dict:
    """Validate and normalize an ingest record."""
    if not isinstance(payload, dict):
        raise ValueError("body_must_be_object")

    if any(key not in ALLOWED_FIELDS for key in payload):
        raise ValueError("unknown_field")

    name = required_string(payload.get("name"), "name", 100)
    email = required_email(payload.get("email"), 254)
    message = required_string(payload.get("message"), "message", 1000)

    if not EMAIL_PATTERN.match(email):
        raise ValueError("invalid_email")

    return {"name": name, "email": email, "message": message}


def required_string(value: object, field_name: str, max_length: int) -> str:
    """Return a trimmed required string field."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name}_must_be_string")

    value_to_save = value.strip()

    if not value_to_save:
        raise ValueError(f"{field_name}_required")
    if len(value_to_save) > max_length:
        raise ValueError(f"{field_name}_too_long")

    return value_to_save


# Lowercase before length-checking. For non-ASCII inputs case-folding can change byte
# length, so the bound has to apply to the canonical form that gets stored.
def required_email(value: object, max_length: int) -> str:
    """Return a trimmed lowercase email field."""
    if not isinstance(value, str):
        raise ValueError("email_must_be_string")

    canonical = value.strip().lower()

    if not canonical:
        raise ValueError("email_required")
    if len(canonical) > max_length:
        raise ValueError("email_too_long")

    return canonical


def save_record(record: dict) -> None:
    """Save the record to DynamoDB."""
    DYNAMODB_CLIENT.put_item(
        TableName=TABLE_NAME,
        Item={
            "recordId": {"S": record["recordId"]},
            "createdAt": {"S": record["createdAt"]},
            "name": {"S": record["name"]},
            "email": {"S": record["email"]},
            "message": {"S": record["message"]},
            "requestId": {"S": record["requestId"]},
        },
        # Defends against the vanishingly small chance of a UUID collision and
        # against accidental overwrites if the same recordId is ever reused.
        ConditionExpression="attribute_not_exists(recordId)",
    )
