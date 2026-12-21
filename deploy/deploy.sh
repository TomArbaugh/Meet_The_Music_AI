#!/usr/bin/env bash
# Build the image, push it to ECR and deploy the stack. You run this; it creates billable AWS resources.
#
#   deploy/deploy.sh you@example.com                 # alert email for the budget warning
#   DOMAIN_NAME=meetthemusic.live CERTIFICATE_ARN=arn:aws:acm:us-east-1:...:certificate/... deploy/deploy.sh you@example.com
#
# Needs: AWS credentials for the account (`aws login`), Docker, and the AWS CLI. Region is us-east-2 because this
# account's organization policy blocks Lambda, ECR and CloudFormation elsewhere; Bedrock is still called in us-east-1.
set -euo pipefail

ALERT_EMAIL="${1:?usage: deploy/deploy.sh <alert-email>}"
APP_REGION="${APP_REGION:-us-east-2}"
BEDROCK_REGION="${BEDROCK_REGION:-us-east-1}"
STACK="meetthemusic"
REPO="meetthemusic"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
REGISTRY="$ACCOUNT.dkr.ecr.$APP_REGION.amazonaws.com"
TAG="$(date +%Y%m%d-%H%M%S)"
IMAGE="$REGISTRY/$REPO:$TAG"

echo "This will, in account $ACCOUNT:"
echo "  - create the ECR repository '$REPO' in $APP_REGION (if missing), push a ~1.8 GB image and delete older ones (only the newest is kept)"
echo "  - create/update the CloudFormation stack '$STACK' in $APP_REGION: a 6 GB Lambda, a CloudFront distribution,"
echo "    a log group, a \$${MONTHLY_BUDGET_USD:-10} monthly budget alert to $ALERT_EMAIL and an error alarm"
echo "  - create a small DynamoDB table that keeps the month's model spend (capped at \$${MODEL_BUDGET_USD:-9} a month)"
echo "  - use the ${LLM_PROVIDER:-anthropic} model provider (anthropic = Claude Haiku through the Claude API)"
read -r -p "Continue? [y/N] " answer
[[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Cancelled."; exit 1; }

# Secrets live in deploy/.secrets (not printed, readable only by you) so they stay the same across deploys:
# changing the signing secret would make every saved piece ask for a new photo reading.
SECRETS="$HERE/.secrets"
if [[ ! -f "$SECRETS" ]]; then
  umask 077
  { echo "SIGNING_SECRET=$(openssl rand -hex 32)"; echo "ORIGIN_SECRET=$(openssl rand -hex 24)"; } > "$SECRETS"
  echo "Made new secrets in deploy/.secrets (keep that file; do not share it)."
fi
# shellcheck disable=SC1090
source "$SECRETS"

LLM_PROVIDER="${LLM_PROVIDER:-anthropic}"
if [[ "$LLM_PROVIDER" == "anthropic" && -z "${ANTHROPIC_API_KEY:-}" ]]; then
  read -r -s -p "Claude API key (typing is hidden; use a key from a workspace with its own spend limit): " ANTHROPIC_API_KEY; echo
  [[ -n "$ANTHROPIC_API_KEY" ]] || { echo "A key is needed for the anthropic provider."; exit 1; }
fi

aws ecr describe-repositories --region "$APP_REGION" --repository-names "$REPO" >/dev/null 2>&1 \
  || aws ecr create-repository --region "$APP_REGION" --repository-name "$REPO" --image-scanning-configuration scanOnPush=true >/dev/null

# Keep only the newest image: older ones are deleted by ECR (within about a day), so old deploys don't pile up at $0.10 per GB-month.
aws ecr put-lifecycle-policy --region "$APP_REGION" --repository-name "$REPO" --lifecycle-policy-text '{"rules":[{"rulePriority":1,"description":"keep only the newest image","selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":1},"action":{"type":"expire"}}]}' >/dev/null

aws ecr get-login-password --region "$APP_REGION" | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
docker build --platform linux/arm64 -t "$IMAGE" "$ROOT"
docker push "$IMAGE"

aws cloudformation deploy --region "$APP_REGION" --stack-name "$STACK" \
  --template-file "$HERE/template.yaml" \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides \
    "ImageUri=$IMAGE" "SigningSecret=$SIGNING_SECRET" "OriginSecret=$ORIGIN_SECRET" "AlertEmail=$ALERT_EMAIL" \
    "BedrockRegion=$BEDROCK_REGION" "MonthlyBudgetUsd=${MONTHLY_BUDGET_USD:-10}" \
    "DomainName=${DOMAIN_NAME:-}" "CertificateArn=${CERTIFICATE_ARN:-}" \
    "SoggyNotesUrl=${SOGGY_NOTES_URL:-https://soggynotes.com}" \
    "LlmProvider=$LLM_PROVIDER" "AnthropicApiKey=${ANTHROPIC_API_KEY:-}" \
    "MonthlyModelBudgetUsd=${MODEL_BUDGET_USD:-9}" "Embeddings=${EMBEDDINGS:-off}"

aws cloudformation describe-stacks --region "$APP_REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output text
echo
echo "Next: add the SiteUrl above to Soggy Notes' VITE_ALLOWED_PARENT_ORIGINS so the pop-up can play."
