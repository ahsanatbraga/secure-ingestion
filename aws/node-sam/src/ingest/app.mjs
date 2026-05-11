import { randomUUID } from "node:crypto";
import { DynamoDBClient, PutItemCommand } from "@aws-sdk/client-dynamodb";

// Module-scope client reuse across warm invocations.
const dynamodbClient = new DynamoDBClient({});

// Fail fast at cold start if env wiring is missing — better than a per-request 500.
const TABLE_NAME = process.env.TABLE_NAME;

if (!TABLE_NAME) {
  throw new Error("TABLE_NAME is not configured");
}

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const ALLOWED_FIELDS = ["name", "email", "message"];

export async function handler(event) {
  const requestId = event?.requestContext?.requestId ?? "unknown";
  let payload;

  try {
    payload = readPayload(event);
  } catch (error) {
    log("warn", { message: "validation_failed", requestId, reason: error.message });
    return jsonResponse(400, { message: "Invalid request body" });
  }

  const record = {
    recordId: randomUUID(),
    createdAt: new Date().toISOString(),
    requestId,
    ...payload
  };

  try {
    await saveRecord(record);
    log("info", { message: "record_created", requestId, recordId: record.recordId });
    return jsonResponse(201, { recordId: record.recordId, createdAt: record.createdAt });
  } catch (error) {
    log("error", { message: "record_write_failed", requestId, errorName: error.name ?? "Error" });
    return jsonResponse(500, { message: "Internal server error" });
  }
}

function log(level, fields) {
  console[level](JSON.stringify({ level: level.toUpperCase(), ...fields }));
}

function readPayload(event) {
  const body = parseJsonBody(event);

  return validateRecord(body);
}

function jsonResponse(statusCode, body) {
  return {
    statusCode,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff"
    },
    body: JSON.stringify(body)
  };
}

function parseJsonBody(event) {
  if (!event?.body) throw new Error("missing_body");

  const raw = event.isBase64Encoded
    ? Buffer.from(event.body, "base64").toString("utf8")
    : event.body;

  try {
    return JSON.parse(raw);
  } catch {
    throw new Error("invalid_json");
  }
}

function validateRecord(input) {
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw new Error("body_must_be_object");
  }

  if (Object.keys(input).some((key) => !ALLOWED_FIELDS.includes(key))) {
    throw new Error("unknown_field");
  }

  const name = requiredString(input.name, "name", 100);
  const email = requiredEmail(input.email, 254);
  const message = requiredString(input.message, "message", 1000);

  if (!EMAIL_PATTERN.test(email)) throw new Error("invalid_email");

  return { name, email, message };
}

function requiredString(value, fieldName, maxLength) {
  if (typeof value !== "string") throw new Error(`${fieldName}_must_be_string`);

  const valueToSave = value.trim();

  if (!valueToSave) throw new Error(`${fieldName}_required`);
  if (valueToSave.length > maxLength) throw new Error(`${fieldName}_too_long`);

  return valueToSave;
}

// Lowercase before length-checking. For non-ASCII inputs case-folding can change byte
// length, so the bound has to apply to the canonical form that gets stored.
function requiredEmail(value, maxLength) {
  if (typeof value !== "string") throw new Error("email_must_be_string");

  const canonical = value.trim().toLowerCase();

  if (!canonical) throw new Error("email_required");
  if (canonical.length > maxLength) throw new Error("email_too_long");

  return canonical;
}

async function saveRecord(record) {
  await dynamodbClient.send(new PutItemCommand({
    TableName: TABLE_NAME,
    Item: {
      recordId: { S: record.recordId },
      createdAt: { S: record.createdAt },
      name: { S: record.name },
      email: { S: record.email },
      message: { S: record.message },
      requestId: { S: record.requestId }
    },
    // Defends against the vanishingly small chance of a UUID collision and
    // against accidental overwrites if the same recordId is ever reused.
    ConditionExpression: "attribute_not_exists(recordId)"
  }));
}
