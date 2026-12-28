#!/usr/bin/env bash
# Creates the VPC endpoints for a GenAI IDP VPC-only deployment (pipeline mode: Textract + Bedrock).
# Usage: ./create_vpc_endpoints.sh --vpc-id vpc-xxx --subnet-ids subnet-a,subnet-b --security-group-id sg-xxx --region us-gov-west-1
#
# It needs no IDP stack, so it is the tool that creates, before the stack, the
# endpoints the image bootstrap calls during the stack's create and every update:
# s3 (gateway), ecr.api, cloudformation, lambda and kms. The bootstrap's calls are
# read from its source and checked against these lists by
# scripts/tests/test_vpc_endpoint_parameter_coverage.py.
#
# The endpoint lists below are checked against scripts/vpc_endpoint_inventory.yaml,
# the maintained list of every service the function code calls, by
# scripts/tests/test_vpc_endpoint_inventory.py. Add a service there first.
set -euo pipefail

# Gateway endpoints (no subnet/SG needed — attached to route tables)
GATEWAY_ENDPOINTS=(
  "s3"
  "dynamodb"
)

# Interface endpoints created by default (pipeline mode: Textract + Bedrock)
INTERFACE_ENDPOINTS=(
  "sqs"
  "states"
  "lambda"
  "logs"
  "monitoring"
  "kms"
  "ssm"
  "sts"
  "bedrock-runtime"
  "textract"
  "events"
  # The image bootstrap writes the release's images into the stack's ECR
  # repository through ECR's layer-upload API. ecr.dkr is not used, and Lambda
  # pulls each function's image outside the VPC.
  "ecr.api"
  # The image bootstrap's preflight reads the stack status and ListImports.
  "cloudformation"
  "glue"
)

# Interface endpoints created only when named with --with. Each is needed only when
# the feature that calls it runs in the VPC without an egress route; the inventory
# names the functions behind each one.
OPTIONAL_INTERFACE_ENDPOINTS=(
  "execute-api"
  "ssmmessages"
  "ec2messages"
  "secretsmanager"
  "athena"
  "sns"
  "servicequotas"
  "tagging"
  "bedrock-data-automation"
  "bedrock-data-automation-runtime"
  "bedrock"
  "bedrock-agent"
  "bedrock-agent-runtime"
  "bedrock-agentcore-control"
  "bedrock-agentcore"
  "rds-data"
  "sagemaker.runtime"
  "wafv2"
  "xray"
  "s3vectors"
)

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Required:
  --vpc-id              VPC ID
  --subnet-ids          Comma-separated private subnet IDs
  --security-group-id   Security group ID (must allow inbound 443 from either: VPC CIDR or SG of resource using vpce)
  --region              AWS region

Optional:
  --with LIST           Comma-separated optional interface endpoints to create as well
                        (repeatable). One of:
                        ${OPTIONAL_INTERFACE_ENDPOINTS[*]}
  --dry-run             Print commands without executing
  --help                Show this help
EOF
  exit 1
}

# Parse args
VPC_ID="" SUBNET_IDS="" SG_ID="" REGION="" DRY_RUN=false
WITH_ENDPOINTS=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --vpc-id)           VPC_ID="$2"; shift 2;;
    --subnet-ids)       SUBNET_IDS="$2"; shift 2;;
    --security-group-id) SG_ID="$2"; shift 2;;
    --region)           REGION="$2"; shift 2;;
    --with)
      IFS=',' read -r -a requested <<< "$2"
      for svc in "${requested[@]}"; do
        [[ -z "$svc" ]] && continue
        known=false
        # A default endpoint is accepted too; it is created either way.
        for opt in "${OPTIONAL_INTERFACE_ENDPOINTS[@]}" "${INTERFACE_ENDPOINTS[@]}"; do
          [[ "$svc" == "$opt" ]] && known=true
        done
        if ! $known; then
          echo "Error: --with $svc is not an interface endpoint this script offers"
          usage
        fi
        WITH_ENDPOINTS+=("$svc")
      done
      shift 2;;
    --dry-run)          DRY_RUN=true; shift;;
    --help)             usage;;
    *)                  echo "Unknown option: $1"; usage;;
  esac
done

[[ -z "$VPC_ID" || -z "$SUBNET_IDS" || -z "$SG_ID" || -z "$REGION" ]] && { echo "Error: --vpc-id, --subnet-ids, --security-group-id, and --region are required"; usage; }

ALL_INTERFACE=("${INTERFACE_ENDPOINTS[@]}")
for svc in "${WITH_ENDPOINTS[@]+"${WITH_ENDPOINTS[@]}"}"; do
  dup=false
  for have in "${ALL_INTERFACE[@]}"; do
    [[ "$svc" == "$have" ]] && dup=true
  done
  $dup || ALL_INTERFACE+=("$svc")
done

# Get existing endpoints to skip duplicates
echo "Checking existing VPC endpoints in $VPC_ID..."
EXISTING=$(aws ec2 describe-vpc-endpoints \
  --filters "Name=vpc-id,Values=$VPC_ID" \
  --query 'VpcEndpoints[?State!=`deleted`].ServiceName' \
  --output text --region "$REGION" 2>/dev/null | tr '\t' '\n')

# Get route table IDs for gateway endpoints
ROUTE_TABLES=$(aws ec2 describe-route-tables \
  --filters "Name=vpc-id,Values=$VPC_ID" \
  --query 'RouteTables[].RouteTableId' \
  --output text --region "$REGION" | tr '\t' ' ')

created=0 skipped=0 failed=0

run_cmd() {
  if $DRY_RUN; then
    echo "[DRY RUN] $*"
  else
    eval "$@"
  fi
}

# Whole-line, fixed-string match: a substring match would read an existing
# ssmmessages endpoint as ssm, or bedrock-data-automation-runtime as
# bedrock-data-automation, and skip an endpoint that does not exist. No -q: an
# early grep exit would make printf fail under pipefail and read as "absent".
endpoint_exists() {
  printf "%s\n" "$EXISTING" | grep -Fx -- "$1" >/dev/null
}

# Create gateway endpoints
for svc in "${GATEWAY_ENDPOINTS[@]}"; do
  SVC_NAME="com.amazonaws.${REGION}.${svc}"
  if endpoint_exists "$SVC_NAME"; then
    echo "SKIP  (exists) $SVC_NAME"
    ((skipped++)) || true
    continue
  fi
  echo "CREATE gateway  $SVC_NAME"
  if run_cmd aws ec2 create-vpc-endpoint \
    --vpc-id "$VPC_ID" \
    --service-name "$SVC_NAME" \
    --route-table-ids "$ROUTE_TABLES" \
    --vpc-endpoint-type Gateway \
    --region "$REGION" \
    --output text --query 'VpcEndpoint.VpcEndpointId' 2>&1; then
    ((created++)) || true
  else
    echo "  FAILED to create $SVC_NAME"
    ((failed++)) || true
  fi
done

# Create interface endpoints
for svc in "${ALL_INTERFACE[@]}"; do
  SVC_NAME="com.amazonaws.${REGION}.${svc}"
  if endpoint_exists "$SVC_NAME"; then
    echo "SKIP  (exists) $SVC_NAME"
    ((skipped++)) || true
    continue
  fi
  echo "CREATE interface $SVC_NAME"
  if run_cmd aws ec2 create-vpc-endpoint \
    --vpc-id "$VPC_ID" \
    --service-name "$SVC_NAME" \
    --subnet-ids "${SUBNET_IDS//,/ }" \
    --security-group-ids "$SG_ID" \
    --vpc-endpoint-type Interface \
    --private-dns-enabled \
    --region "$REGION" \
    --output text --query 'VpcEndpoint.VpcEndpointId' 2>&1; then
    ((created++)) || true
  else
    echo "  FAILED to create $SVC_NAME"
    ((failed++)) || true
  fi
done

echo ""
echo "Done: $created created, $skipped skipped (already exist), $failed failed"
# A failed endpoint is the one the stack will time out on later, so say so now.
[[ $failed -eq 0 ]] || exit 1
