#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# Tear down a TEST deployment of the Seller Entitlement Service, including the
# resources the template deliberately RETAINS.
#
# Why this script has to exist
# ---------------------------
# `TokenSigningKey` and `ActivationsTable` are `DeletionPolicy: Retain`, and that
# is correct for production: destroying the key invalidates every issued token and
# makes previously-issued ones unverifiable, and the roster is a record of who
# your customers are. `DeletionPolicy` takes a literal — it cannot be `Fn::If`'d —
# so the same policy applies to a throwaway test stack.
#
# Consequence: `delete-stack` alone leaves a KMS key and a DynamoDB table behind
# on EVERY test run. KMS keys cannot be deleted immediately (7–30 day pending
# window), so repeated runs accumulate keys, and each carries a monthly charge.
# This script deletes the stack and then explicitly cleans up what it retained.
#
# ONLY run this against a stack you know is a test deployment. It is destructive
# and it will schedule deletion of a signing key.
#
# Usage:
#   tests/teardown_test_stack.sh --stack-name idp-seller-entitlement-citest \
#       [--region us-east-1] [--pending-window-days 7] [--yes]

set -uo pipefail

STACK_NAME=""
REGION="us-east-1"
PENDING_DAYS=7
ASSUME_YES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stack-name) STACK_NAME="$2"; shift 2 ;;
    --region) REGION="$2"; shift 2 ;;
    --pending-window-days) PENDING_DAYS="$2"; shift 2 ;;
    --yes) ASSUME_YES=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
ok()   { echo -e "${GREEN}✓${NC} $*"; }
warn() { echo -e "${YELLOW}!${NC} $*"; }
die()  { echo -e "${RED}✗ $*${NC}" >&2; exit 1; }

[[ -n "$STACK_NAME" ]] || die "--stack-name is required"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"

# Refuse to run against anything that doesn't look like a test stack. The whole
# point of Retain is that production keys are not casually destroyed, so this
# script must not be the thing that destroys one.
case "$STACK_NAME" in
  *test*|*citest*|*ci-*|*-tmp|*scratch*) ;;
  *) die "'$STACK_NAME' does not look like a test stack (expected 'test', 'citest',
  'ci-', '-tmp' or 'scratch' in the name).

  This script SCHEDULES DELETION OF A SIGNING KEY. Destroying a production key
  invalidates every token ever issued and makes previously-issued ones
  unverifiable. If you really mean to delete a production deployment, do it by
  hand and deliberately." ;;
esac

echo "Stack:  $STACK_NAME"
echo "Region: $REGION"

# Capture the retained physical ids BEFORE deleting the stack — afterwards the
# stack's resource list is gone and the orphans become hard to find.
KEY_ID="$(aws cloudformation describe-stack-resource \
  --stack-name "$STACK_NAME" --logical-resource-id TokenSigningKey \
  --region "$REGION" --query 'StackResourceDetail.PhysicalResourceId' \
  --output text 2>/dev/null)" || KEY_ID=""
TABLE_NAME="$(aws cloudformation describe-stack-resource \
  --stack-name "$STACK_NAME" --logical-resource-id ActivationsTable \
  --region "$REGION" --query 'StackResourceDetail.PhysicalResourceId' \
  --output text 2>/dev/null)" || TABLE_NAME=""
# The stack's id: once deleted, the stack answers only by id, and its resource
# list is what says which API Gateway CloudWatch role it retained.
STACK_ID="$(aws cloudformation describe-stacks --stack-name "$STACK_NAME" \
  --region "$REGION" --query 'Stacks[0].StackId' --output text 2>/dev/null)" \
  || STACK_ID=""
# The REST API id names the execution-log group; capture it while the stack
# still knows it.
API_ID="$(aws cloudformation describe-stack-resource \
  --stack-name "$STACK_NAME" --logical-resource-id ActivationApi \
  --region "$REGION" --query 'StackResourceDetail.PhysicalResourceId' \
  --output text 2>/dev/null)" || API_ID=""

echo "Retained resources to clean up after stack deletion:"
echo "  KMS key:  ${KEY_ID:-<not found>}"
echo "  DDB table: ${TABLE_NAME:-<not found>}"

if [[ $ASSUME_YES -ne 1 ]]; then
  read -r -p "Proceed with deletion? [y/N] " reply
  [[ "$reply" == "y" || "$reply" == "Y" ]] || { echo "Aborted."; exit 1; }
fi

aws cloudformation delete-stack --stack-name "$STACK_NAME" --region "$REGION" \
  || die "delete-stack failed"
echo "Waiting for stack deletion..."
aws cloudformation wait stack-delete-complete --stack-name "$STACK_NAME" \
  --region "$REGION" || warn "wait returned non-zero; check the stack state"
ok "stack deleted"

# The retained ApiGatewayCloudWatchRole, settled the way `idp-cli delete`
# settles a deployment's: kept, with a note, while the Region's API Gateway
# account setting names it; deleted once nothing does. The setting is never
# cleared or moved off a role that exists.
if [[ -n "$STACK_ID" && "$STACK_ID" != "None" ]]; then
  if "$PYTHON" "$HERE/apigw_account_role.py" settle --region "$REGION" \
      --stack-id "$STACK_ID"; then
    ok "settled the retained API Gateway CloudWatch role, if any"
  else
    warn "the retained API Gateway CloudWatch role was not settled (see above)"
  fi
fi

if [[ -n "$TABLE_NAME" && "$TABLE_NAME" != "None" ]]; then
  if aws dynamodb delete-table --table-name "$TABLE_NAME" --region "$REGION" \
      >/dev/null 2>&1; then
    ok "deleted retained DynamoDB table $TABLE_NAME"
  else
    warn "could not delete table $TABLE_NAME (already gone?)"
  fi
fi

if [[ -n "$KEY_ID" && "$KEY_ID" != "None" ]]; then
  # KMS has no immediate delete. The minimum pending window is 7 days; until it
  # elapses the key still exists and still bills.
  if aws kms schedule-key-deletion --key-id "$KEY_ID" \
      --pending-window-in-days "$PENDING_DAYS" --region "$REGION" >/dev/null 2>&1; then
    ok "scheduled KMS key $KEY_ID for deletion in ${PENDING_DAYS} day(s)"
    warn "the key is NOT gone yet — KMS has no immediate delete. Repeated test
  runs will accumulate pending-deletion keys, each of which still bills until the
  window elapses."
  else
    warn "could not schedule deletion of key $KEY_ID (already pending?)"
  fi
fi

# Named log groups. The template gives the access-log and execution-log groups
# fixed names and does NOT retain them, yet the access-log group is present again
# after delete-stack returns — API Gateway re-creates it while flushing buffered
# access logs for the stage that has just gone. Left in place, CloudFormation's
# AWS::EarlyValidation::ResourceExistenceCheck fails the NEXT deploy of this
# stack name at changeset creation (issue #889). Sweep them, idempotently.
sleep 20   # let the post-delete log flush land before we look
for LG in "/aws/apigateway/${STACK_NAME}-activation" \
          "/${STACK_NAME}/lambda/ActivateFunction" \
          ${API_ID:+"API-Gateway-Execution-Logs_${API_ID}/prod"}; do
  CREATED="$(aws logs describe-log-groups --log-group-name-prefix "$LG" \
    --region "$REGION" --query "logGroups[?logGroupName=='$LG'].creationTime" \
    --output text 2>/dev/null)"
  if [[ -n "$CREATED" && "$CREATED" != "None" ]]; then
    if aws logs delete-log-group --log-group-name "$LG" --region "$REGION" \
        >/dev/null 2>&1; then
      ok "deleted leftover log group $LG (created $(date -u -d @$((CREATED/1000)) +%FT%TZ 2>/dev/null || echo "$CREATED"))"
    else
      warn "could not delete log group $LG"
    fi
  fi
done

ok "teardown complete"
