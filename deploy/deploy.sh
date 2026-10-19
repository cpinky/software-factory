#!/usr/bin/env bash
# End-to-end deploy: ECR repo -> IAM execution role -> build/push ARM64 image
# -> create or update the AgentCore Runtime.
#
# Requires: aws cli (configured), docker with buildx, python3 + boto3.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

if [ -f "$PROJECT_ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$PROJECT_ROOT/.env"
  set +a
fi

: "${AWS_REGION:?set AWS_REGION in .env or the environment}"
# create_runtime.py needs boto3: prefer the project's venv over the system python.
PYTHON="${PYTHON:-python3}"
[ -x "$PROJECT_ROOT/.venv/bin/python" ] && PYTHON="$PROJECT_ROOT/.venv/bin/python"
ECR_REPOSITORY="${ECR_REPOSITORY:-cloudagent}"
AGENT_RUNTIME_NAME="${AGENT_RUNTIME_NAME:-cloudagent}"
IAM_ROLE_NAME="${IAM_ROLE_NAME:-CloudAgentRuntimeRole}"
GITHUB_TOKEN_SECRET_ID="${GITHUB_TOKEN_SECRET_ID:-cloudagent/github-token}"

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
ECR_URI="${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPOSITORY}"

echo "==> Account: $ACCOUNT_ID   Region: $AWS_REGION"

echo "==> Ensuring ECR repository '$ECR_REPOSITORY'"
aws ecr describe-repositories --repository-names "$ECR_REPOSITORY" --region "$AWS_REGION" >/dev/null 2>&1 \
  || aws ecr create-repository --repository-name "$ECR_REPOSITORY" --region "$AWS_REGION" >/dev/null

echo "==> Logging in to ECR"
aws ecr get-login-password --region "$AWS_REGION" \
  | docker login --username AWS --password-stdin "${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

echo "==> Ensuring IAM execution role '$IAM_ROLE_NAME'"
TRUST_POLICY=$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
    "Action": "sts:AssumeRole",
    "Condition": {"StringEquals": {"aws:SourceAccount": "${ACCOUNT_ID}"}}
  }]
}
JSON
)

PERMISSION_POLICY=$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "BedrockModelAccess",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": "*"
    },
    {
      "Sid": "ECRAuth",
      "Effect": "Allow",
      "Action": "ecr:GetAuthorizationToken",
      "Resource": "*"
    },
    {
      "Sid": "ECRPull",
      "Effect": "Allow",
      "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
      "Resource": "arn:aws:ecr:${AWS_REGION}:${ACCOUNT_ID}:repository/${ECR_REPOSITORY}"
    },
    {
      "Sid": "Logs",
      "Effect": "Allow",
      "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"],
      "Resource": "arn:aws:logs:${AWS_REGION}:${ACCOUNT_ID}:log-group:/aws/bedrock-agentcore/*"
    },
    {
      "Sid": "Tracing",
      "Effect": "Allow",
      "Action": ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "cloudwatch:PutMetricData"],
      "Resource": "*"
    },
    {
      "Sid": "GitHubSecret",
      "Effect": "Allow",
      "Action": "secretsmanager:GetSecretValue",
      "Resource": "arn:aws:secretsmanager:${AWS_REGION}:${ACCOUNT_ID}:secret:${GITHUB_TOKEN_SECRET_ID}*"
    }
  ]
}
JSON
)

if aws iam get-role --role-name "$IAM_ROLE_NAME" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "$IAM_ROLE_NAME" --policy-document "$TRUST_POLICY"
else
  aws iam create-role --role-name "$IAM_ROLE_NAME" --assume-role-policy-document "$TRUST_POLICY" >/dev/null
fi
aws iam put-role-policy --role-name "$IAM_ROLE_NAME" --policy-name "CloudAgentRuntimePermissions" --policy-document "$PERMISSION_POLICY"
ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${IAM_ROLE_NAME}"
echo "==> Role ready: $ROLE_ARN"
echo "    (waiting a few seconds for IAM propagation)"
sleep 10

echo "==> Building and pushing ARM64 image"
docker buildx inspect cloudagent-builder >/dev/null 2>&1 || docker buildx create --name cloudagent-builder --use
docker buildx build --builder cloudagent-builder --platform linux/arm64 \
  -t "${ECR_URI}:latest" -f "$PROJECT_ROOT/Dockerfile" "$PROJECT_ROOT" --push

echo "==> Creating/updating AgentCore Runtime"
AWS_REGION="$AWS_REGION" \
AGENT_RUNTIME_NAME="$AGENT_RUNTIME_NAME" \
CONTAINER_URI="${ECR_URI}:latest" \
ROLE_ARN="$ROLE_ARN" \
GITHUB_TOKEN_SECRET_ID="$GITHUB_TOKEN_SECRET_ID" \
BEDROCK_MODEL_ID="${BEDROCK_MODEL_ID:-}" \
GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-}" \
GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-}" \
IDLE_TIMEOUT_SECONDS="${IDLE_TIMEOUT_SECONDS:-900}" \
MAX_LIFETIME_SECONDS="${MAX_LIFETIME_SECONDS:-28800}" \
PLATFORM_VERSION="${PLATFORM_VERSION:-V2}" \
  "$PYTHON" "$SCRIPT_DIR/create_runtime.py"
