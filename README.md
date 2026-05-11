# Secure Serverless Ingestion API

## Problem Statement

We need a small API that accepts JSON, validates it, and stores it safely. The API should not be open to anonymous writes, and the deployment should be repeatable through infrastructure as code.

The optional extra is a weekly summary file with the current database item count. This solution includes that summary path while keeping the design small, reviewable, and practical.

## High Level Approach

We are using AWS SAM to deploy a simple serverless application:

1. API Gateway receives `POST /records`.
2. A Lambda authorizer checks a bearer token stored in Secrets Manager.
3. The ingest Lambda validates the JSON body and writes to DynamoDB.
4. EventBridge runs a weekly summary Lambda.
5. The summary Lambda counts DynamoDB records and writes a JSON file to S3.

We provide two equivalent implementations:

- `aws/node-sam` for Node.js 22 (ESM)
- `aws/python-sam` for Python 3.12

## Thinking Process

We start with the smallest architecture that meets the requirements: one API, one table, one write Lambda, one summary Lambda, and one token-based authorizer.

The main goal is to keep the solution easy to operate. We handle security where it matters, but we avoid extra moving parts unless they clearly improve the solution.

## Deployment Shape

We expose a few deployment parameters:

- `AWS_REGION`: AWS region, default is `eu-central-1`.
- `AWS_DEPLOY_PROFILE`: AWS CLI profile used for deployment.
- `STACK_NAME`: CloudFormation stack name.
- `API_BEARER_TOKEN`: bearer token required by the API.
- `BUCKET_SALT`: short suffix to make the S3 bucket name globally unique.
- `ReservedConcurrencyEnabled`: enables Lambda concurrency caps.
- `EnablePointInTimeRecovery`: enables DynamoDB point-in-time recovery.
- `RetainPersistentResources`: keeps the KMS key, secret, table, and bucket on stack deletion.
- `CostCenter`, `DataClassification`, `ManagedBy`: governance tag values applied to every taggable resource (see the template for defaults). The `Project` tag tracks `ProjectName` directly.

We use these resources:

- HTTP API instead of REST API because this is a simple JSON ingestion endpoint.
- Lambda authorizer because it keeps authentication small and self-contained.
- Secrets Manager for the bearer token, not source code or environment plaintext.
- DynamoDB on-demand table for simple serverless persistence.
- S3 bucket for summary files with public access blocked, versioning, KMS encryption, TLS-only policy, and lifecycle cleanup.
- One customer-managed KMS key for DynamoDB, S3, and Secrets Manager.
- Separate IAM roles for each Lambda to keep permissions narrow.
- Explicit CloudWatch log groups so retention is controlled.
- EventBridge schedule for the weekly summary job.

We intentionally do not include:

- No WAF because this is a small API. We would add WAF through CloudFront or REST API for public production traffic.
- No REST API because HTTP API is simpler and enough for this use case.
- No VPC because these Lambdas only call AWS managed services and do not need private network access.
- No Cognito or OIDC because a bearer token is enough for this setup.
- No X-Ray, DLQs, alarms, aliases, or custom domains. Nice to have, not needed here.

## Deployment Prerequisites

- AWS account access with permissions to deploy the stack.
- AWS CLI configured.
- AWS SAM CLI installed.
- `jq` for parsing stack outputs during deploy verification and teardown.
- `openssl` to generate the bearer token and the bucket-name suffix.
- Docker Desktop running for SAM builds (optional).

The Lambdas run on AWS-managed runtimes (Node.js 22 / Python 3.12); no local language toolchain is required to deploy.

## Steps To Deploy

We first choose one implementation:

```bash
cd aws/node-sam
```

or:

```bash
cd aws/python-sam
```

We then set the deployment values. The `Environment` parameter flows into both the stack name and resource names, so we drive both from one shell variable to keep them in sync:

```bash
export ENVIRONMENT=dev                          # or staging, prod, etc.
export AWS_REGION=eu-central-1
export AWS_DEPLOY_PROFILE=default
export STACK_NAME="secure-ingest-${ENVIRONMENT}-node"   # match the suffix to your chosen flavor (-node or -python)
export API_BEARER_TOKEN="$(openssl rand -hex 32)"
export BUCKET_SALT="$(openssl rand -hex 3)"
```

We build and deploy:

```bash
sam build

sam deploy \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_DEPLOY_PROFILE" \
  --capabilities CAPABILITY_NAMED_IAM \
  --resolve-s3 \
  --no-confirm-changeset \
  --no-fail-on-empty-changeset \
  --parameter-overrides \
    ProjectName=secure-ingest \
    Environment="$ENVIRONMENT" \
    BucketNameSalt="$BUCKET_SALT" \
    ApiBearerToken="$API_BEARER_TOKEN" \
    ReservedConcurrencyEnabled=false
```

We set `ReservedConcurrencyEnabled=false` so the stack also works in constrained AWS accounts (new / sandbox accounts whose Lambda concurrency ceiling is too low to permit per-function reservations would otherwise fail with an `AccountConcurrencyLimitExceeded` style error). Use `true` when Lambda reserved concurrency is available.

After deployment, the API URL is in the `ApiEndpoint` stack output.

## Verifying Ingestion

We can verify the API end to end with two curl calls. The `API_BEARER_TOKEN` env var is already set from the deploy step; we just need the API URL. We pull it from the stack outputs:

```bash
export API_ENDPOINT=$(aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
  --query 'Stacks[0].Outputs[?OutputKey==`ApiEndpoint`].OutputValue' --output text)
```

Authenticated POST (expect HTTP 201 with a `recordId` in the response body):

```bash
curl -i -X POST "$API_ENDPOINT" \
  -H "Authorization: Bearer $API_BEARER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"Jane Doe","email":"jane@example.com","message":"Hello"}'
```

Unauthenticated POST (expect HTTP 401):

```bash
curl -i -X POST "$API_ENDPOINT" \
  -H "Content-Type: application/json" \
  -d '{"name":"Jane Doe","email":"jane@example.com","message":"Hello"}'
```

The stored record is visible in the DynamoDB console (table name is in the `RecordsTableName` stack output), or via the CLI:

```bash
TABLE_NAME=$(aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
  --query 'Stacks[0].Outputs[?OutputKey==`RecordsTableName`].OutputValue' --output text)

aws dynamodb scan --table-name "$TABLE_NAME" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE"
```

## Decommissioning Or Cleanup

Teardown is three steps: empty the versioned summary bucket, delete the stack, and force-delete the secret. The CMK is scheduled with a 7-day deletion window automatically by the stack delete (set via `KmsPendingWindowInDays` in the template).

We pull the bucket name and secret ARN from the stack outputs first:

```bash
OUTPUTS=$(aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
  --query 'Stacks[0].Outputs' --output json)

SUMMARY_BUCKET=$(echo "$OUTPUTS" | jq -r '.[] | select(.OutputKey=="SummaryBucketName") | .OutputValue')
SECRET_ARN=$(echo "$OUTPUTS"     | jq -r '.[] | select(.OutputKey=="ApiTokenSecretArn") | .OutputValue')
```

We empty the versioned bucket. Versioning is on, so we remove current objects, noncurrent versions, and delete markers separately:

```bash
aws s3 rm "s3://$SUMMARY_BUCKET/" --recursive \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE"

VERSIONS=$(aws s3api list-object-versions --bucket "$SUMMARY_BUCKET" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
  --query '{Objects: Versions[?Key!=null].{Key:Key,VersionId:VersionId}}' --output json)
if [ "$(echo "$VERSIONS" | jq '.Objects')" != "null" ]; then
  aws s3api delete-objects --bucket "$SUMMARY_BUCKET" \
    --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
    --delete "$VERSIONS"
fi

MARKERS=$(aws s3api list-object-versions --bucket "$SUMMARY_BUCKET" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
  --query '{Objects: DeleteMarkers[?Key!=null].{Key:Key,VersionId:VersionId}}' --output json)
if [ "$(echo "$MARKERS" | jq '.Objects')" != "null" ]; then
  aws s3api delete-objects --bucket "$SUMMARY_BUCKET" \
    --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" \
    --delete "$MARKERS"
fi
```

We delete the stack and wait for it to finish (typically 1–3 minutes):

```bash
aws cloudformation delete-stack \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE"

aws cloudformation wait stack-delete-complete \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE"
```

We force-delete the Secrets Manager secret to skip its default recovery window:

```bash
aws secretsmanager delete-secret \
  --secret-id "$SECRET_ARN" \
  --force-delete-without-recovery \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE"
```

We confirm everything is gone:

```bash
aws cloudformation describe-stacks \
  --stack-name "$STACK_NAME" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" 2>&1 | head -1
# expected: "Stack with id ... does not exist"

aws s3api list-buckets --profile "$AWS_DEPLOY_PROFILE" \
  --query "Buckets[?Name=='$SUMMARY_BUCKET']"
# expected: []

aws secretsmanager describe-secret \
  --secret-id "$SECRET_ARN" \
  --region "$AWS_REGION" --profile "$AWS_DEPLOY_PROFILE" 2>&1 | head -1
# expected: "Secrets Manager can't find the specified secret"
```

That's it. The CMK is already in the 7-day pending-deletion window from the stack delete; AWS finalises it automatically. The above three checks assume `RetainPersistentResources=false` (the default); with retention on, the bucket / secret / table / KMS key survive the stack delete and need to be cleaned up by hand.

## CI/CD Approach

The infrastructure is split into two stacks with independent deployment lifecycles. The platform stack (KMS key, Secrets Manager secret, DynamoDB table, S3 bucket) has its own CodePipeline with stricter approval gates. The app stack (Lambdas, API Gateway, IAM, log groups) is what ships continuously. Both stacks use `sam build` and `sam deploy` as the build and deployment mechanism, with each environment getting its own pipeline instance and IAM role. Before any merge lands, pre-commit hooks and gitleaks run to catch secrets and bad config at the source.

App stack deployments to dev and staging are triggered by branch pushes to their respective branches. Production is triggered exclusively by a signed, semantically versioned git annotated tag, so nothing reaches prod without an explicit promotion signal. Builds happen per environment which is the right model here since the SAM package output is environment-specific (S3 URIs, parameter overrides, IAM ARNs all differ per env).

Traffic shifting is handled natively by CodeDeploy via SAM's `DeploymentPreference`. Every deploy publishes a new immutable Lambda version, and API Gateway and EventBridge always invoke via the `live` alias, so the shift is transparent to consumers. Hot-path functions (authorizer, ingest) use a canary strategy with CloudWatch alarms wired in; if error rates spike, CodeDeploy flips the alias back automatically. The batch summary function gets `AllAtOnce` since there's no live consumer to protect. Reserved concurrency is configured per environment to reflect actual account limits. Multi-region and cross-account deployments are out of scope.

## A Note on Authorship

The Lambda functions and SAM templates in this repository were written with Claude as a coding assistant. All design choices, architectural decisions, security posturing, and implementation details were driven and directed by me, Claude translated those decisions into code.
