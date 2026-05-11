import { SecretsManagerClient, GetSecretValueCommand } from "@aws-sdk/client-secrets-manager";

// Module-scope client reuse across warm invocations.
const secretsClient = new SecretsManagerClient({});

// Fail fast if env variable is missing.
const TOKEN_SECRET_ARN = process.env.TOKEN_SECRET_ARN;

if (!TOKEN_SECRET_ARN) {
  throw new Error("TOKEN_SECRET_ARN is not configured");
}

export async function handler(event) {
  const providedToken = getBearerToken(event);

  if (!providedToken) {
    log("warn", { message: "auth_denied", reason: "missing_or_malformed_header" });
    return authorizerResponse(false, "unauthorized");
  }

  try {
    const expectedToken = await readExpectedToken();
    const isAuthorized = providedToken === expectedToken;

    log("info", { message: isAuthorized ? "auth_allowed" : "auth_denied" });
    return authorizerResponse(isAuthorized, isAuthorized ? "authorized" : "unauthorized");
  } catch (error) {
    // Deny on any token-fetch failure rather than 500 - never leak whether
    // the secret backend is reachable or how it's configured.
    log("error", { message: "auth_error", errorName: error.name ?? "Error" });
    return authorizerResponse(false, "unauthorized");
  }
}

function log(level, fields) {
  console[level](JSON.stringify({ level: level.toUpperCase(), ...fields }));
}

function getBearerToken(event) {
  const header = event?.headers?.authorization || event?.headers?.Authorization;

  if (typeof header !== "string") return null;

  if (!header.toLowerCase().startsWith("bearer ")) return null;

  const token = header.slice("Bearer ".length).trim();

  return token || null;
}

// Always hits Secrets Manager. API Gateway's authoriser cache (ReauthorizeEvery)
// absorbs ~99% of calls before they reach this Lambda, so this is the cold/fan-out
// path only — no in-Lambda token cache is needed.
async function readExpectedToken() {
  const result = await secretsClient.send(new GetSecretValueCommand({ SecretId: TOKEN_SECRET_ARN }));

  if (!result.SecretString) {
    throw new Error("API token secret has no SecretString");
  }

  const { token } = JSON.parse(result.SecretString);

  if (typeof token !== "string" || token.length === 0) {
    throw new Error("API token secret is missing token");
  }

  return token;
}

function authorizerResponse(isAuthorized, reason) {
  return { isAuthorized, context: { reason } };
}
