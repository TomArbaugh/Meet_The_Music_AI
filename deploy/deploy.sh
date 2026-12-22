#!/usr/bin/env bash
# Build the image, push it to ECR and deploy the stack. You run this; it creates billable AWS resources.
#
#   deploy/deploy.sh you@example.com                 # alert email for the budget warning
#   DOMAIN_NAME=meetthemusic.live CERTIFICATE_ARN=arn:aws:acm:us-east-1:...:certificate/... deploy/deploy.sh you@example.com
#
# Needs: AWS credentials for the account (`aws login`), Docker, python3 and the AWS CLI. Region is us-east-2 because
# this account's organization policy blocks Lambda, ECR and CloudFormation elsewhere.
#
# Secrets (Claude API key, signing secret, origin secret) are kept encrypted in AWS Systems Manager Parameter Store as
# SecureString parameters under /meetthemusic/. They are written from files in a private temporary folder that is deleted
# when the script ends, never put on a command line, and the function reads them itself at start-up.
set -euo pipefail

ALERT_EMAIL="${1:?usage: deploy/deploy.sh <alert-email>}"
APP_REGION="${APP_REGION:-us-east-2}"
BEDROCK_REGION="${BEDROCK_REGION:-us-east-1}"
STACK="meetthemusic"
REPO="meetthemusic"
PREFIX="${SECRETS_PREFIX:-/meetthemusic}"
LLM_PROVIDER="${LLM_PROVIDER:-anthropic}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
REGISTRY="$ACCOUNT.dkr.ecr.$APP_REGION.amazonaws.com"
TAG="$(date +%Y%m%d-%H%M%S)"
IMAGE="$REGISTRY/$REPO:$TAG"

echo "This will, in account $ACCOUNT:"
echo "  - create the ECR repository '$REPO' in $APP_REGION (if missing), push a ~1.8 GB image and delete older ones (only the newest is kept)"
echo "  - store the Claude API key, signing secret and origin secret encrypted under $PREFIX/ in Parameter Store (keeps ones already there)"
echo "  - create/update the CloudFormation stack '$STACK' in $APP_REGION: a 6 GB Lambda, a CloudFront distribution,"
echo "    a log group, a \$${MONTHLY_BUDGET_USD:-10} monthly AWS budget alert to $ALERT_EMAIL and an error alarm"
echo "  - create a small DynamoDB table that keeps the month's model spend (capped at \$${MODEL_BUDGET_USD:-9} a month) and each visitor's day"
echo "    (${VISITOR_MAX_SONGS:-30} songs and \$${VISITOR_MAX_USD:-0.5} of model use per visitor per day)"
echo "  - use the $LLM_PROVIDER model provider (anthropic = Claude Haiku through the Claude API)"
read -r -p "Continue? [y/N] " answer
[[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Cancelled."; exit 1; }

# A private folder for the two short-lived files that carry secrets. Only those files are removed when the script ends.
WORK="$(mktemp -d)"
chmod 700 "$WORK"
cleanup() { rm -f -- "$WORK/value" "$WORK/params.json"; rmdir "$WORK" 2>/dev/null || true; }
trap cleanup EXIT

has_secret() { aws ssm get-parameter --region "$APP_REGION" --name "$PREFIX/$1" >/dev/null 2>&1; }
store_secret() {  # name, file holding the value
  aws ssm put-parameter --region "$APP_REGION" --name "$PREFIX/$1" --type SecureString --overwrite --value "file://$2" >/dev/null
}

# Signing and origin secrets are made once and kept: changing the signing secret would make every saved song ask for a new reading.
for name in signing-secret origin-secret; do
  if ! has_secret "$name"; then
    printf %s "$(openssl rand -hex 32)" > "$WORK/value"
    store_secret "$name" "$WORK/value"
    echo "Created encrypted secret $PREFIX/$name."
  fi
done

if [[ "$LLM_PROVIDER" == "anthropic" ]]; then
  if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
    printf %s "$ANTHROPIC_API_KEY" > "$WORK/value"
    store_secret anthropic-api-key "$WORK/value"
    echo "Stored the Claude API key from your shell, encrypted."
  elif ! has_secret anthropic-api-key; then
    read -r -s -p "Claude API key (typing is hidden; use a key from a workspace with its own spend limit): " KEY
    echo
    [[ -n "$KEY" ]] || { echo "A key is needed for the anthropic provider."; exit 1; }
    printf %s "$KEY" > "$WORK/value"
    unset KEY
    store_secret anthropic-api-key "$WORK/value"
    echo "Stored the Claude API key, encrypted."
  else
    echo "Keeping the Claude API key already stored at $PREFIX/anthropic-api-key."
  fi
fi

# CloudFront needs the origin secret as plain text in its header setting, so it goes in as a hidden stack parameter, from a private file.
ORIGIN_SECRET="$(aws ssm get-parameter --region "$APP_REGION" --name "$PREFIX/origin-secret" --with-decryption --query Parameter.Value --output text)" \
ALERT_EMAIL="$ALERT_EMAIL" PREFIX="$PREFIX" LLM_PROVIDER="$LLM_PROVIDER" BEDROCK_REGION="$BEDROCK_REGION" IMAGE="$IMAGE" \
python3 - "$WORK/params.json" <<'PY'
import json, os, sys
e = os.environ.get
params = {
    "ImageUri": e("IMAGE"), "OriginSecret": e("ORIGIN_SECRET"), "SecretsPrefix": e("PREFIX"), "AlertEmail": e("ALERT_EMAIL"),
    "BedrockRegion": e("BEDROCK_REGION"), "LlmProvider": e("LLM_PROVIDER"),
    "MonthlyBudgetUsd": e("MONTHLY_BUDGET_USD") or "10", "MonthlyModelBudgetUsd": e("MODEL_BUDGET_USD") or "9",
    "VisitorMaxSongs": e("VISITOR_MAX_SONGS") or "30", "VisitorMaxUsd": e("VISITOR_MAX_USD") or "0.5",
    "MaxUploadMb": e("MAX_UPLOAD_MB") or "5", "Embeddings": e("EMBEDDINGS") or "off",
    "DomainName": e("DOMAIN_NAME") or "", "CertificateArn": e("CERTIFICATE_ARN") or "",
    "SoggyNotesUrl": e("SOGGY_NOTES_URL") or "https://soggynotes.com",
}
json.dump([f"{k}={v}" for k, v in params.items()], open(sys.argv[1], "w"))
PY
chmod 600 "$WORK/params.json"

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
  --parameter-overrides "file://$WORK/params.json"

aws cloudformation describe-stacks --region "$APP_REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output text
echo
echo "Next: add the SiteUrl above to Soggy Notes' VITE_ALLOWED_PARENT_ORIGINS so the pop-up can play."
