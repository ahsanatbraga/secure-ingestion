import { DynamoDBClient, ScanCommand } from "@aws-sdk/client-dynamodb";
import { S3Client, PutObjectCommand } from "@aws-sdk/client-s3";

// Module-scope client reuse across warm invocations.
const dynamodbClient = new DynamoDBClient({});
const s3Client = new S3Client({});

// Fail fast at cold start if env variables are missing
const TABLE_NAME = process.env.TABLE_NAME;
const SUMMARY_BUCKET_NAME = process.env.SUMMARY_BUCKET_NAME;

if (!TABLE_NAME) throw new Error("TABLE_NAME is not configured");
if (!SUMMARY_BUCKET_NAME) throw new Error("SUMMARY_BUCKET_NAME is not configured");

export async function handler(event = {}) {
  const now = new Date();
  const itemCount = await countTableItems();
  const summary = {
    generatedAt: now.toISOString(),
    tableName: TABLE_NAME,
    itemCount,
    countSource: "scan-count",
    // EventBridge sets event.source = "aws.events"; manual `aws lambda invoke` does not.
    schedule: event.source === "aws.events" ? "weekly" : "manual"
  };

  const key = summaryFileKey(now);

  await writeSummaryFile(key, summary);

  log("info", { message: "summary_written", key, itemCount });
  return { key, ...summary };
}

function log(level, fields) {
  console[level](JSON.stringify({ level: level.toUpperCase(), ...fields }));
}

function summaryFileKey(date) {
  const iso = date.toISOString();
  const [day] = iso.split("T");
  const [year, month, dayOfMonth] = day.split("-");
  const safeTimestamp = iso.replace(/:/g, "-").replace(/\.\d{3}Z$/, "Z");

  return `summaries/year=${year}/month=${month}/day=${dayOfMonth}/summary-${safeTimestamp}.json`;
}

// Paginated Scan with Select=COUNT instead of approximate DescribeTable.ItemCount
// (refreshed ~every 6h). Each scan page caps at ~1MB of internal work even when
// only counts are returned, hence the pagination loop.
async function countTableItems() {
  let count = 0;
  let exclusiveStartKey;

  do {
    const response = await dynamodbClient.send(new ScanCommand({
      TableName: TABLE_NAME,
      Select: "COUNT",
      ExclusiveStartKey: exclusiveStartKey
    }));
    count += response.Count ?? 0;
    exclusiveStartKey = response.LastEvaluatedKey;
  } while (exclusiveStartKey);

  return count;
}

async function writeSummaryFile(key, summary) {
  await s3Client.send(new PutObjectCommand({
    Bucket: SUMMARY_BUCKET_NAME,
    Key: key,
    Body: JSON.stringify(summary, null, 2),
    ContentType: "application/json"
  }));
}
