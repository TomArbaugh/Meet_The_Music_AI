#!/usr/bin/env bash
# Build the image, push it to ECR and deploy the stack. You run this; it creates billable AWS resources.
#
#   deploy/deploy.sh you@example.com                 # alert email for the budget warning
#   DOMAIN_NAME=meetthemusic.live CERTIFICATE_ARN=arn:aws:acm:us-east-1:...:certificate/... deploy/deploy.sh you@example.com
#
# Needs: AWS credentials for the account (`aws login`), Docker, python3 and the AWS CLI. Region is us-east-2 because
# this account's organization policy blocks Lambda, ECR and CloudFormation elsewhere.
#
# There is no Claude API key: the function signs in to Claude as its own AWS role (workload identity federation). The script asks for four IDs from
# the Claude Console the first time; they are not secret, and later deploys keep them.
# The signing secret is kept encrypted in AWS Systems Manager Parameter Store as a SecureString parameter under /meetthemusic/. It is written from a
# file in a private temporary folder that is deleted when the script ends, never put on a command line, and the function reads it itself at start-up.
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
echo "  - store the signing secret encrypted under $PREFIX/ in Parameter Store (keeps the one already there)"
echo "  - create/update the CloudFormation stack '$STACK' in $APP_REGION: a 3 GB Lambda, a CloudFront distribution,"
echo "    a log group, a \$${MONTHLY_BUDGET_USD:-10} monthly AWS budget alert to $ALERT_EMAIL and an error alarm"
echo "  - create a small DynamoDB table that keeps the month's model spend (capped at \$${MODEL_BUDGET_USD:-9} a month) and each visitor's day"
echo "    (${VISITOR_MAX_SONGS:-30} songs and \$${VISITOR_MAX_USD:-0.5} of model use per visitor per day)"
echo "  - keep the site awake with a visit every 5 minutes, and switch it off for the rest of the month if Lambda costs \$${LAMBDA_CAP_USD:-15}"
echo "  - use the $LLM_PROVIDER model provider (anthropic = Claude Haiku through the Claude API, signed in to as the role meetthemusic-app)"

# What the site was last deployed with, by the stack's name for it (empty if there is none).
saved() { aws cloudformation describe-stacks --region "$APP_REGION" --stack-name "$STACK" --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue | [0]" --output text 2>/dev/null | grep -v '^None$' || true; }

# The domain is kept from the last deploy unless another is given. DOMAIN_NAME= (empty) takes it off.
DOMAIN_NAME="${DOMAIN_NAME-$(saved DomainName)}"
CERTIFICATE_ARN="${CERTIFICATE_ARN-$(saved CertificateArn)}"
[[ -z "$DOMAIN_NAME" ]] || echo "  - serve the site at https://$DOMAIN_NAME"

# The Phoenix demo the page links to (deploy/phoenix/setup.sh). Kept from the last deploy too; OBSERVABILITY_URL= (empty) takes the link off.
OBSERVABILITY_URL="${OBSERVABILITY_URL-$(saved ObservabilityUrl)}"
[[ -z "$OBSERVABILITY_URL" ]] || echo "  - link to the Phoenix demo at $OBSERVABILITY_URL"

# Private Phoenix copies for visitors who ask (deploy/phoenix/setup.sh makes the server and the key). Kept too; PRIVATE_PHOENIX_URL= takes the button off.
PRIVATE_PHOENIX_URL="${PRIVATE_PHOENIX_URL-$(saved PrivatePhoenixUrl)}"
[[ -z "$PRIVATE_PHOENIX_URL" ]] || echo "  - offer visitors a private Phoenix at $PRIVATE_PHOENIX_URL"

# The Claude sign-in. Checked first, before anything is built or made.
RULE="${FEDERATION_RULE_ID:-}" ORG="${CLAUDE_ORGANIZATION_ID:-}" SERVICE="${SERVICE_ACCOUNT_ID:-}" WORKSPACE="${WORKSPACE_ID:-}"
if [[ "$LLM_PROVIDER" == "anthropic" ]]; then
  if ! ISSUER="$(aws iam get-outbound-web-identity-federation-info --query IssuerIdentifier --output text 2>/dev/null)"; then
    echo "AWS can't vouch for the site yet. Turn that on once for this account, then run this again:"
    echo "  aws iam enable-outbound-web-identity-federation"
    exit 1
  fi
  echo
  echo "The Claude Console (Workload identity) must have:"
  echo "  issuer    $ISSUER"
  echo "  role      arn:aws:iam::$ACCOUNT:role/meetthemusic-app"
  ask_id() {  # variable, the stack's name for it, what to call it, the shape it has
    local value="${!1}"
    [[ -n "$value" ]] || value="$(saved "$2")"
    while true; do
      [[ -n "$value" ]] || read -r -p "$3: " value
      # A paste can carry invisible characters: the terminal's own paste marks, spaces, quotes. None of them belongs in an ID.
      value="$(printf %s "$value" | LC_ALL=C sed -e $'s/\x1b\\[[0-9;]*[~A-Za-z]//g' -e 's/[^A-Za-z0-9_-]//g')"
      [[ "$value" =~ $4 ]] && break
      echo "  That isn't the $3: it has ${#value} characters and starts with \"${value:0:5}\". Try again, or press Control-C to stop."
      value=""
    done
    printf -v "$1" %s "$value"
  }
  ask_id RULE FederationRuleId "federation rule ID (fdrl_...)" '^fdrl_[A-Za-z0-9]+$'
  ask_id SERVICE ServiceAccountId "service account ID (svac_...)" '^svac_[A-Za-z0-9]+$'
  ask_id ORG OrganizationId "organization ID (a UUID)" '^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$'
  ask_id WORKSPACE WorkspaceId "workspace ID (wrkspc_..., or: default)" '^(wrkspc_[A-Za-z0-9]+|default)$'
fi

read -r -p "Continue? [y/N] " answer
[[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Cancelled."; exit 1; }

# A private folder for the short-lived file that carries a secret, the settings, and Docker's sign-in to ECR. Removed when the script ends.
WORK="$(mktemp -d)"
chmod 700 "$WORK"
cleanup() { rm -f -- "$WORK/value" "$WORK/params.json"; rm -rf -- "$WORK/docker"; rmdir "$WORK" 2>/dev/null || true; }
trap cleanup EXIT

has_secret() { aws ssm get-parameter --region "$APP_REGION" --name "$PREFIX/$1" >/dev/null 2>&1; }
store_secret() {  # name, file holding the value
  aws ssm put-parameter --region "$APP_REGION" --name "$PREFIX/$1" --type SecureString --overwrite --value "file://$2" >/dev/null
}

# The signing secret is made once and kept: changing it would make every saved song ask for a new reading.
for name in signing-secret; do
  if ! has_secret "$name"; then
    printf %s "$(openssl rand -hex 32)" > "$WORK/value"
    store_secret "$name" "$WORK/value"
    echo "Created encrypted secret $PREFIX/$name."
  fi
done

# The stack's settings, none of them secret.
ALERT_EMAIL="$ALERT_EMAIL" PREFIX="$PREFIX" LLM_PROVIDER="$LLM_PROVIDER" BEDROCK_REGION="$BEDROCK_REGION" IMAGE="$IMAGE" \
RULE="$RULE" ORG="$ORG" SERVICE="$SERVICE" WORKSPACE="$WORKSPACE" DOMAIN_NAME="$DOMAIN_NAME" CERTIFICATE_ARN="$CERTIFICATE_ARN" OBSERVABILITY_URL="$OBSERVABILITY_URL" PRIVATE_PHOENIX_URL="$PRIVATE_PHOENIX_URL" \
python3 - "$WORK/params.json" <<'PY'
import json, os, sys
e = os.environ.get
params = {
    "ImageUri": e("IMAGE"), "SecretsPrefix": e("PREFIX"),
    "FederationRuleId": e("RULE"), "OrganizationId": e("ORG"), "ServiceAccountId": e("SERVICE"), "WorkspaceId": e("WORKSPACE"), "AlertEmail": e("ALERT_EMAIL"),
    "BedrockRegion": e("BEDROCK_REGION"), "LlmProvider": e("LLM_PROVIDER"),
    "MonthlyBudgetUsd": e("MONTHLY_BUDGET_USD") or "10", "MonthlyModelBudgetUsd": e("MODEL_BUDGET_USD") or "9",
    "LambdaCapUsd": e("LAMBDA_CAP_USD") or "15",
    "VisitorMaxSongs": e("VISITOR_MAX_SONGS") or "30", "VisitorMaxUsd": e("VISITOR_MAX_USD") or "0.5",
    "MaxUploadMb": e("MAX_UPLOAD_MB") or "5", "Embeddings": e("EMBEDDINGS") or "onnx",
    "DomainName": e("DOMAIN_NAME") or "", "CertificateArn": e("CERTIFICATE_ARN") or "",
    "ObservabilityUrl": e("OBSERVABILITY_URL") or "",
    "PrivatePhoenixUrl": e("PRIVATE_PHOENIX_URL") or "",
    "SoggyNotesUrl": e("SOGGY_NOTES_URL") or "https://www.soggynotes.com",
}
json.dump([f"{k}={v}" for k, v in params.items()], open(sys.argv[1], "w"))
PY
chmod 600 "$WORK/params.json"

aws ecr describe-repositories --region "$APP_REGION" --repository-names "$REPO" >/dev/null 2>&1 \
  || aws ecr create-repository --region "$APP_REGION" --repository-name "$REPO" --image-scanning-configuration scanOnPush=true >/dev/null

# Keep only the newest image: older ones are deleted by ECR (within about a day), so old deploys don't pile up at $0.10 per GB-month.
aws ecr put-lifecycle-policy --region "$APP_REGION" --repository-name "$REPO" --lifecycle-policy-text '{"rules":[{"rulePriority":1,"description":"keep only the newest image","selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":1},"action":{"type":"expire"}}]}' >/dev/null

# Docker gets its own settings folder for this run. Your ~/.docker settings aren't used or changed: they may name a password helper that isn't
# installed (Docker Desktop's), and the 12-hour ECR sign-in is deleted with the folder instead of being kept.
DOCKER_HOST="${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}"
mkdir -m 700 "$WORK/docker"
export DOCKER_HOST DOCKER_CONFIG="$WORK/docker"
export BUILDX_NO_DEFAULT_ATTESTATIONS=1   # Lambda refuses an image that carries build attestations

aws ecr get-login-password --region "$APP_REGION" | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
docker build --platform linux/arm64 -t "$IMAGE" "$ROOT"
docker push "$IMAGE"

# A first launch that failed leaves an empty record, with everything in it already removed by AWS. It has to go before the stack can be made again.
if [[ "$(aws cloudformation describe-stacks --region "$APP_REGION" --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null)" == "ROLLBACK_COMPLETE" ]]; then
  echo "Clearing the empty record of the launch that failed..."
  aws cloudformation delete-stack --region "$APP_REGION" --stack-name "$STACK"
  aws cloudformation wait stack-delete-complete --region "$APP_REGION" --stack-name "$STACK"
fi

aws cloudformation deploy --region "$APP_REGION" --stack-name "$STACK" \
  --template-file "$HERE/template.yaml" \
  --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides "file://$WORK/params.json"

aws cloudformation describe-stacks --region "$APP_REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[].[OutputKey,OutputValue]" --output text
echo
echo "Next: add the SiteUrl above to Soggy Notes' VITE_ALLOWED_PARENT_ORIGINS so the pop-up can play."
echo "Then check it: python3 deploy/check_live.py <SiteUrl>"
