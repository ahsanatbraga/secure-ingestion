"""Weekly summary Lambda."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os

import boto3

LOGGER = logging.getLogger()
LOGGER.setLevel(logging.INFO)

# Module-scope client reuse across warm invocations.
DYNAMODB_CLIENT = boto3.client("dynamodb")
S3_CLIENT = boto3.client("s3")

# Fail fast at cold start if env wiring is missing
TABLE_NAME = os.environ.get("TABLE_NAME")
SUMMARY_BUCKET_NAME = os.environ.get("SUMMARY_BUCKET_NAME")

if not TABLE_NAME:
    raise RuntimeError("TABLE_NAME is not configured")
if not SUMMARY_BUCKET_NAME:
    raise RuntimeError("SUMMARY_BUCKET_NAME is not configured")


def handler(event: dict | None = None, _context=None) -> dict:
    """Count table records and write a summary file to S3."""
    event = event or {}
    now = dt.datetime.now(dt.timezone.utc)
    item_count = count_table_items()
    summary = {
        "generatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tableName": TABLE_NAME,
        "itemCount": item_count,
        "countSource": "scan-count",
        # EventBridge sets event["source"] = "aws.events"; manual aws lambda invoke does not.
        "schedule": "weekly" if event.get("source") == "aws.events" else "manual",
    }

    key = summary_file_key(now)

    write_summary_file(key, summary)

    log("info", message="summary_written", key=key, itemCount=item_count)
    return {"key": key, **summary}


def log(level: str, **fields: object) -> None:
    """Emit a single-line JSON log entry."""
    LOGGER.log(getattr(logging, level.upper()), json.dumps({"level": level.upper(), **fields}))


def summary_file_key(generated_at: dt.datetime) -> str:
    """Return the S3 key for a generated summary."""
    safe = generated_at.strftime("%Y-%m-%dT%H-%M-%SZ")

    return (
        f"summaries/year={generated_at:%Y}/month={generated_at:%m}"
        f"/day={generated_at:%d}/summary-{safe}.json"
    )


# Paginated Scan with Select=COUNT instead of approximate DescribeTable.ItemCount
# (refreshed ~every 6h). Each scan page caps at ~1MB of internal work even when
# only counts are returned, hence the pagination loop.
def count_table_items() -> int:
    """Count DynamoDB table items with a paginated scan."""
    count = 0
    exclusive_start_key = None

    while True:
        kwargs = {"TableName": TABLE_NAME, "Select": "COUNT"}

        if exclusive_start_key is not None:
            kwargs["ExclusiveStartKey"] = exclusive_start_key

        response = DYNAMODB_CLIENT.scan(**kwargs)
        count += response.get("Count", 0)
        exclusive_start_key = response.get("LastEvaluatedKey")

        if exclusive_start_key is None:
            return count


def write_summary_file(key: str, summary: dict) -> None:
    """Write the summary JSON document to S3."""
    S3_CLIENT.put_object(
        Bucket=SUMMARY_BUCKET_NAME,
        Key=key,
        Body=json.dumps(summary, indent=2).encode("utf-8"),
        ContentType="application/json",
    )
