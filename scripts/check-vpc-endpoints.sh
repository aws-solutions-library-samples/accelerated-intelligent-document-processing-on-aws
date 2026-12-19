#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# check-vpc-endpoints.sh
#
# Checks which IDP-required VPC Interface Endpoints already exist in a VPC,
# then prints the exact `aws cloudformation deploy` command that creates only
# the MISSING ones — avoiding DNS conflicts on pre-existing endpoints.
#
# Usage:
#   ./scripts/check-vpc-endpoints.sh \
#     --vpc-id <vpc-id> \
#     --stack-name <idp-stack-name> \
#     --endpoints-stack-name <endpoints-stack-name> \
#     [--subnet-ids <subnet1,subnet2>] \
#     [--region <region>] \
#     [--profile <aws-profile>] \
#     [--optional-endpoints <sns,servicequotas,...>] \
#     [--lambda-egress-rule <none|https-to-endpoints>]
#
# --lambda-egress-rule sets the endpoints template's LambdaSecurityGroupEgressRule,
# which has no default. Omitted, the script chooses: on a new stack "none" when the
# Lambda SG already allows outbound HTTPS, otherwise "https-to-endpoints"; on an
# existing stack it keeps the stored value, and for a stack created before the
# parameter existed it keeps the rule the stack already owns unless the group has
# an outbound HTTPS rule of its own.
#
# If --subnet-ids is omitted, the script reads LambdaSubnetIds from the IDP stack.
# If --endpoints-stack-name is omitted, defaults to "<stack-name>-VPCEndpoints".
#
# Example:
#   ./scripts/check-vpc-endpoints.sh \
#     --vpc-id vpc-0f42ddb124c806ba1 \
#     --stack-name IDP-PRIVATE
#
# Output:
#   A ready-to-run aws cloudformation deploy command — copy and paste to deploy.

set -euo pipefail

# ──────────────────────────────────────────────────────────
# Defaults
# ──────────────────────────────────────────────────────────
VPC_ID=""
IDP_STACK_NAME=""
ENDPOINTS_STACK_NAME=""
SUBNET_IDS=""
REGION="${AWS_DEFAULT_REGION:-us-east-1}"
PROFILE=""
OPTIONAL_REQUESTED=""
EGRESS_RULE_REQUESTED=""

# ──────────────────────────────────────────────────────────
# Parse arguments
# ──────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --vpc-id)              VPC_ID="$2";                shift 2 ;;
    --stack-name)          IDP_STACK_NAME="$2";        shift 2 ;;
    --endpoints-stack-name) ENDPOINTS_STACK_NAME="$2"; shift 2 ;;
    --subnet-ids)          SUBNET_IDS="$2";            shift 2 ;;
    --region)              REGION="$2";                shift 2 ;;
    --profile)             PROFILE="$2";               shift 2 ;;
    --optional-endpoints)  OPTIONAL_REQUESTED="$2";    shift 2 ;;
    --lambda-egress-rule)  EGRESS_RULE_REQUESTED="$2"; shift 2 ;;
    -h|--help)
      sed -n '/^# Usage:/,/^#$/p' "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Run with --help for usage." >&2
      exit 1
      ;;
  esac
done

# ──────────────────────────────────────────────────────────
# Validate required args
# ──────────────────────────────────────────────────────────
if [[ -z "$VPC_ID" || -z "$IDP_STACK_NAME" ]]; then
  echo "Error: --vpc-id and --stack-name are required." >&2
  echo "Run with --help for usage." >&2
  exit 1
fi

case "$EGRESS_RULE_REQUESTED" in
  ""|none|https-to-endpoints) ;;
  *)
    echo "Error: --lambda-egress-rule must be none or https-to-endpoints, not: $EGRESS_RULE_REQUESTED" >&2
    exit 1
    ;;
esac

[[ -z "$ENDPOINTS_STACK_NAME" ]] && ENDPOINTS_STACK_NAME="${IDP_STACK_NAME}-VPCEndpoints"

# Build AWS CLI flags
AWS_FLAGS="--region $REGION"
[[ -n "$PROFILE" ]] && AWS_FLAGS="$AWS_FLAGS --profile $PROFILE"

# ──────────────────────────────────────────────────────────
# Helper: check if an endpoint service already exists in the VPC
# Returns 0 (true) if found, 1 (false) if not
# ──────────────────────────────────────────────────────────
endpoint_exists() {
  local service_suffix="$1"
  local full_service="com.amazonaws.${REGION}.${service_suffix}"
  local count
  count=$(aws ec2 describe-vpc-endpoints $AWS_FLAGS \
    --filters \
      "Name=vpc-id,Values=${VPC_ID}" \
      "Name=service-name,Values=${full_service}" \
    --query 'length(VpcEndpoints[?State!=`deleted`])' \
    --output text 2>/dev/null || echo "0")
  [[ "$count" -gt 0 ]]
}

# ──────────────────────────────────────────────────────────
# Get Lambda SG from IDP stack output
# ──────────────────────────────────────────────────────────
echo "🔍 Checking IDP stack outputs from: $IDP_STACK_NAME" >&2
LAMBDA_SG=$(aws cloudformation describe-stacks $AWS_FLAGS \
  --stack-name "$IDP_STACK_NAME" \
  --query "Stacks[0].Outputs[?OutputKey=='LambdaVpcSecurityGroupId'].OutputValue" \
  --output text 2>/dev/null || true)

if [[ -z "$LAMBDA_SG" || "$LAMBDA_SG" == "None" ]]; then
  echo "Error: Could not read LambdaVpcSecurityGroupId from stack '$IDP_STACK_NAME'." >&2
  echo "Make sure the stack is CREATE_COMPLETE and ApiGatewayVisibility=PRIVATE." >&2
  exit 1
fi
echo "   Lambda SG: $LAMBDA_SG" >&2

# ──────────────────────────────────────────────────────────
# Get subnet IDs (from arg or from IDP stack params)
# ──────────────────────────────────────────────────────────
if [[ -z "$SUBNET_IDS" ]]; then
  echo "🔍 Reading LambdaSubnetIds from IDP stack parameters..." >&2
  SUBNET_IDS=$(aws cloudformation describe-stacks $AWS_FLAGS \
    --stack-name "$IDP_STACK_NAME" \
    --query "Stacks[0].Parameters[?ParameterKey=='LambdaSubnetIds'].ParameterValue" \
    --output text 2>/dev/null || true)
  if [[ -z "$SUBNET_IDS" || "$SUBNET_IDS" == "None" ]]; then
    echo "Error: Could not read LambdaSubnetIds from stack '$IDP_STACK_NAME'." >&2
    echo "Pass --subnet-ids manually." >&2
    exit 1
  fi
fi
echo "   Subnets: $SUBNET_IDS" >&2

# ──────────────────────────────────────────────────────────
# Interface endpoint services
#   Required by the IDP application:
#     execute-api (the private API Gateway REST API the Web UI calls — and the
#       UI itself when WebUIHosting=APIGateway; a PRIVATE deployment is
#       unreachable without it),
#     sqs, states, kms, logs,
#     monitoring (CloudWatch — DashboardMerger custom resource),
#     bedrock-runtime, ssm (Lambda→SSM Parameter Store),
#     secretsmanager, lambda, events, athena,
#     cloudformation (the image bootstrap's preflight: stack status, ListImports),
#     ecr.api (the image bootstrap writes the images through the layer-upload API),
#     textract (OCR pattern — ocr/service.py calls Textract),
#     sts (BDA pattern — bda/bda_service.py calls STS AssumeRole)
#   2 required only for SSM Session Manager testing bastion:
#     ssmmessages, ec2messages
#
# Deliberately NOT checked: appsync-api and appsync. AWS AppSync has been removed
# from the solution, so neither endpoint is required. vpc-endpoints.yaml still
# declares CreateAppSyncApiEndpoint / CreateAppSyncControlEndpoint so an older
# parameter file keeps deploying, but both default to "false" — checking for them
# here would report "missing — will create" for endpoints this script's own
# deploy command never creates.
# ──────────────────────────────────────────────────────────
declare -A ENDPOINTS=(
  [CreateExecuteApiEndpoint]="execute-api"
  [CreateSqsEndpoint]="sqs"
  [CreateStatesEndpoint]="states"
  [CreateKmsEndpoint]="kms"
  [CreateLogsEndpoint]="logs"
  [CreateMonitoringEndpoint]="monitoring"
  [CreateBedrockRuntimeEndpoint]="bedrock-runtime"
  [CreateSsmEndpoint]="ssm"
  [CreateSsmMessagesEndpoint]="ssmmessages"
  [CreateEc2MessagesEndpoint]="ec2messages"
  [CreateSecretsManagerEndpoint]="secretsmanager"
  [CreateLambdaEndpoint]="lambda"
  [CreateCloudFormationEndpoint]="cloudformation"
  [CreateEcrApiEndpoint]="ecr.api"
  [CreateEventsEndpoint]="events"
  [CreateAthenaEndpoint]="athena"
  [CreateTextractEndpoint]="textract"
  [CreateStsEndpoint]="sts"
)

# Optional interface endpoints: vpc-endpoints.yaml creates them only when their
# parameter is "true", so they are checked only when named with
# --optional-endpoints (by service short name). Each is needed only when the
# feature that calls it runs in the VPC without an egress route;
# scripts/vpc_endpoint_inventory.yaml names the functions behind each one.
declare -A OPTIONAL_ENDPOINTS=(
  [CreateGlueEndpoint]="glue"
  [CreateSnsEndpoint]="sns"
  [CreateServiceQuotasEndpoint]="servicequotas"
  [CreateTaggingEndpoint]="tagging"
  [CreateBedrockDataAutomationEndpoint]="bedrock-data-automation"
  [CreateBedrockDataAutomationRuntimeEndpoint]="bedrock-data-automation-runtime"
  [CreateBedrockEndpoint]="bedrock"
  [CreateBedrockAgentEndpoint]="bedrock-agent"
  [CreateBedrockAgentRuntimeEndpoint]="bedrock-agent-runtime"
  [CreateBedrockAgentCoreControlEndpoint]="bedrock-agentcore-control"
  [CreateBedrockAgentCoreEndpoint]="bedrock-agentcore"
  [CreateRdsDataEndpoint]="rds-data"
  [CreateSageMakerRuntimeEndpoint]="sagemaker.runtime"
  [CreateWafv2Endpoint]="wafv2"
  [CreateXrayEndpoint]="xray"
  [CreateS3VectorsEndpoint]="s3vectors"
)

# Resolve --optional-endpoints service names to their parameters.
OPTIONAL_PARAMS=""
for WANTED in ${OPTIONAL_REQUESTED//,/ }; do
  FOUND=""
  for PARAM in "${!OPTIONAL_ENDPOINTS[@]}"; do
    [[ "${OPTIONAL_ENDPOINTS[$PARAM]}" == "$WANTED" ]] && FOUND="$PARAM"
  done
  if [[ -z "$FOUND" ]]; then
    echo "Error: --optional-endpoints: not an optional endpoint: $WANTED" >&2
    echo "One of: $(printf '%s\n' "${OPTIONAL_ENDPOINTS[@]}" | sort | tr '\n' ' ')" >&2
    exit 1
  fi
  OPTIONAL_PARAMS="$OPTIONAL_PARAMS $FOUND"
done

# ──────────────────────────────────────────────────────────
# Check each endpoint
# ──────────────────────────────────────────────────────────
echo "" >&2
echo "🔍 Checking existing VPC endpoints in $VPC_ID..." >&2
echo "" >&2

SKIP_PARAMS=""
ENABLE_PARAMS=""
SKIP_COUNT=0
CREATE_COUNT=0

# Does the endpoints stack already exist? If it does, an endpoint found in the VPC
# may be one this stack created, and passing its parameter as "false" would make
# CloudFormation DELETE it on the update. `aws cloudformation deploy` keeps the
# previous value of every parameter not overridden, so on an update the command
# names only the endpoints to switch on.
ENDPOINTS_STACK_STATUS=$(aws cloudformation describe-stacks $AWS_FLAGS \
  --stack-name "$ENDPOINTS_STACK_NAME" \
  --query 'Stacks[0].StackStatus' --output text 2>/dev/null) || ENDPOINTS_STACK_STATUS=""
ENDPOINTS_STACK_EXISTS=false
if [[ -n "$ENDPOINTS_STACK_STATUS" && "$ENDPOINTS_STACK_STATUS" != "None" \
      && "$ENDPOINTS_STACK_STATUS" != "ROLLBACK_COMPLETE" ]]; then
  ENDPOINTS_STACK_EXISTS=true
  echo "   Endpoints stack $ENDPOINTS_STACK_NAME exists ($ENDPOINTS_STACK_STATUS): existing parameter values are kept." >&2
fi

# Sort for deterministic output
for PARAM in $(echo "${!ENDPOINTS[@]}" | tr ' ' '\n' | sort); do
  SERVICE="${ENDPOINTS[$PARAM]}"
  if endpoint_exists "$SERVICE"; then
    printf "   %-35s ✅ already exists — will skip\n" "com.amazonaws.<region>.$SERVICE" >&2
    $ENDPOINTS_STACK_EXISTS || SKIP_PARAMS="$SKIP_PARAMS $PARAM=false"
    ((SKIP_COUNT++)) || true
  else
    printf "   %-35s ➕ missing — will create\n" "com.amazonaws.<region>.$SERVICE" >&2
    # On an existing stack its stored value may be "false" (an earlier run found
    # the endpoint elsewhere), and deploy would keep that, so switch it on.
    $ENDPOINTS_STACK_EXISTS && ENABLE_PARAMS="$ENABLE_PARAMS $PARAM=true"
    ((CREATE_COUNT++)) || true
  fi
done

# Optional endpoints: an existing one needs no parameter (its default is "false");
# a missing one is switched on.
for PARAM in $(echo "$OPTIONAL_PARAMS" | tr ' ' '\n' | sort -u); do
  SERVICE="${OPTIONAL_ENDPOINTS[$PARAM]}"
  if endpoint_exists "$SERVICE"; then
    printf "   %-35s ✅ already exists — will skip (optional)\n" "com.amazonaws.<region>.$SERVICE" >&2
    ((SKIP_COUNT++)) || true
  else
    printf "   %-35s ➕ missing — will create (optional)\n" "com.amazonaws.<region>.$SERVICE" >&2
    ENABLE_PARAMS="$ENABLE_PARAMS $PARAM=true"
    ((CREATE_COUNT++)) || true
  fi
done

echo "" >&2
echo "📊 Summary: $CREATE_COUNT to create, $SKIP_COUNT already exist" >&2
echo "" >&2


# ──────────────────────────────────────────────────────────
# LambdaSecurityGroupEgressRule — whether the endpoints stack adds an outbound
# rule to the Lambda SG. The template gives it no default: creating that rule
# makes CloudFormation revoke the group's default allow-all outbound rules, and
# removing it from a stack that already has it can leave the group with no
# outbound rule at all, so a fresh deploy and an update need different answers.
# ──────────────────────────────────────────────────────────
EGRESS_RULES=$(aws ec2 describe-security-groups $AWS_FLAGS \
  --group-ids "$LAMBDA_SG" \
  --query 'SecurityGroups[0].IpPermissionsEgress' \
  --output json 2>/dev/null) || EGRESS_RULES=""

# "true" when an outbound rule admits TCP 443 to 0.0.0.0/0, "false" when none
# does, "unknown" when the rules could not be read.
LAMBDA_HTTPS_OUT=$(printf '%s' "$EGRESS_RULES" | python3 -c '
import json, sys
def https(rule):
    proto = str(rule.get("IpProtocol"))
    if proto == "-1":
        return True
    return proto in ("tcp", "6") and rule.get("FromPort", 0) <= 443 <= rule.get("ToPort", 65535)
rules = json.load(sys.stdin)
# IPv4 only: the endpoints have IPv4 addresses, which ::/0 does not reach.
def anywhere(rule):
    return any(x.get("CidrIp") == "0.0.0.0/0" for x in rule.get("IpRanges", []))
print("true" if any(https(r) and anywhere(r) for r in rules) else "false")
' 2>/dev/null) || LAMBDA_HTTPS_OUT="unknown"

PREVIOUS_EGRESS_RULE=""
if $ENDPOINTS_STACK_EXISTS; then
  PREVIOUS_EGRESS_RULE=$(aws cloudformation describe-stacks $AWS_FLAGS \
    --stack-name "$ENDPOINTS_STACK_NAME" \
    --query "Stacks[0].Parameters[?ParameterKey=='LambdaSecurityGroupEgressRule'].ParameterValue" \
    --output text 2>/dev/null) || PREVIOUS_EGRESS_RULE=""
  [[ "$PREVIOUS_EGRESS_RULE" == "None" ]] && PREVIOUS_EGRESS_RULE=""
fi

# EGRESS_RULE empty means "omit it": deploy keeps an existing stack's stored value.
EGRESS_RULE=""
STACK_OWNS_RULE=false
if $ENDPOINTS_STACK_EXISTS && [[ -z "$PREVIOUS_EGRESS_RULE" || "$PREVIOUS_EGRESS_RULE" == "https-to-endpoints" ]]; then
  STACK_OWNS_RULE=true
fi
if [[ -n "$EGRESS_RULE_REQUESTED" ]]; then
  EGRESS_RULE="$EGRESS_RULE_REQUESTED"
  EGRESS_REASON="as requested with --lambda-egress-rule"
elif $ENDPOINTS_STACK_EXISTS && [[ -n "$PREVIOUS_EGRESS_RULE" ]]; then
  EGRESS_REASON="the stack's current value ($PREVIOUS_EGRESS_RULE) is kept"
elif $ENDPOINTS_STACK_EXISTS && [[ "$LAMBDA_HTTPS_OUT" == "true" ]]; then
  EGRESS_RULE="none"
  EGRESS_REASON="the stack predates this parameter and owns an outbound rule on $LAMBDA_SG; the group has an outbound HTTPS rule of its own, so the stack's rule is removed and nothing else changes"
elif $ENDPOINTS_STACK_EXISTS; then
  EGRESS_RULE="https-to-endpoints"
  EGRESS_REASON="the stack predates this parameter and owns an outbound rule on $LAMBDA_SG; removing it could leave the group with no outbound rule, so it is kept"
elif [[ "$LAMBDA_HTTPS_OUT" == "true" ]]; then
  EGRESS_RULE="none"
  EGRESS_REASON="$LAMBDA_SG already allows outbound HTTPS, so it is left unchanged"
elif [[ "$LAMBDA_HTTPS_OUT" == "false" ]]; then
  EGRESS_RULE="https-to-endpoints"
  EGRESS_REASON="$LAMBDA_SG has no outbound HTTPS rule, so the functions need this one to reach the endpoints (it has no IPv4 allow-all rule to lose; CloudFormation would still revoke an IPv6 allow-all rule)"
else
  EGRESS_RULE="none"
  EGRESS_REASON="the outbound rules of $LAMBDA_SG could not be read, so it is left unchanged; if it restricts outbound traffic, re-run with --lambda-egress-rule https-to-endpoints"
fi
echo "🔐 LambdaSecurityGroupEgressRule=${EGRESS_RULE:-<unchanged>}: $EGRESS_REASON." >&2
if [[ "$EGRESS_RULE_REQUESTED" == "https-to-endpoints" && "$LAMBDA_HTTPS_OUT" == "true" ]] && ! $STACK_OWNS_RULE; then
  echo "   ⚠️  $LAMBDA_SG already allows outbound HTTPS. Adding this rule makes" >&2
  echo "      CloudFormation revoke the group's default allow-all outbound rules, so" >&2
  echo "      its functions lose every other destination, including a NAT or proxy." >&2
fi
if $STACK_OWNS_RULE && [[ "$EGRESS_RULE" == "none" && "$LAMBDA_HTTPS_OUT" != "true" ]]; then
  echo "   ⚠️  This update deletes the stack's outbound rule on $LAMBDA_SG, and the group has no" >&2
  echo "      outbound HTTPS rule of its own, so it can be left with no outbound rule at all." >&2
  echo "      Add the outbound rules you want to the group before running the command." >&2
fi
# Only a stack created before the parameter existed: one that stores
# https-to-endpoints was given that value on purpose.
if $ENDPOINTS_STACK_EXISTS && [[ -z "$PREVIOUS_EGRESS_RULE" && "$EGRESS_RULE" != "none" ]]; then
  echo "   ℹ️  When this stack created that rule, CloudFormation removed the group's default" >&2
  echo "      allow-all outbound rules if it had them, and deleting the stack removes the rule." >&2
  echo "      To give the group back its own outbound rules, add them, for example" >&2
  echo "        aws ec2 authorize-security-group-egress --group-id $LAMBDA_SG --region $REGION${PROFILE:+ --profile $PROFILE} \\" >&2
  echo "          --ip-permissions 'IpProtocol=-1,IpRanges=[{CidrIp=0.0.0.0/0}]'" >&2
  echo "      (and 'IpProtocol=-1,Ipv6Ranges=[{CidrIpv6=::/0}]' if it had an IPv6 rule)," >&2
  echo "      then switch the stack to none (its other parameters keep their values):" >&2
  echo "        aws cloudformation deploy --stack-name $ENDPOINTS_STACK_NAME \\" >&2
  echo "          --template-file scripts/vpc-endpoints.yaml --region $REGION${PROFILE:+ --profile $PROFILE} \\" >&2
  echo "          --parameter-overrides LambdaSecurityGroupEgressRule=none" >&2
fi
echo "" >&2
if [[ "$CREATE_COUNT" -eq 0 ]]; then
  if $ENDPOINTS_STACK_EXISTS && [[ -z "$PREVIOUS_EGRESS_RULE" && "$EGRESS_RULE" == "https-to-endpoints" ]]; then
    echo "   Nothing needs applying: the stack already has this rule, and CloudFormation" >&2
    echo "   records the value at the next update that changes something." >&2
    echo "" >&2
  elif $ENDPOINTS_STACK_EXISTS && [[ -n "$EGRESS_RULE" ]]; then
    echo "   Nothing is deployed on this run, so LambdaSecurityGroupEgressRule=$EGRESS_RULE is NOT applied." >&2
    echo "   To apply it (the stack's other parameters keep their values):" >&2
    echo "        aws cloudformation deploy --stack-name $ENDPOINTS_STACK_NAME \\" >&2
    echo "          --template-file scripts/vpc-endpoints.yaml --region $REGION${PROFILE:+ --profile $PROFILE} \\" >&2
    echo "          --parameter-overrides LambdaSecurityGroupEgressRule=$EGRESS_RULE" >&2
    echo "" >&2
  fi
  echo "✅ All required VPC endpoints already exist. No deployment needed." >&2
  exit 0
fi

# ──────────────────────────────────────────────────────────
# Build and print the deploy command
# ──────────────────────────────────────────────────────────
echo "📋 Run this command to deploy the missing endpoints:" >&2
echo "" >&2

PROFILE_FLAG=""
[[ -n "$PROFILE" ]] && PROFILE_FLAG=$' \\\n  --profile '"$PROFILE"

# The VPC's primary CIDR. vpc-endpoints.yaml declares VpcCidr with no Default — it
# feeds the endpoint security group's ingress and egress rules — so a printed command
# omitting it is rejected with "Parameters: [VpcCidr] must have values" and creates
# nothing. Looked up rather than left as a placeholder so the command can be pasted
# as printed. Falls back to a visible placeholder if the lookup is not permitted.
VPC_CIDR=$(aws ec2 describe-vpcs $AWS_FLAGS \
  --vpc-ids "$VPC_ID" \
  --query 'Vpcs[0].CidrBlock' --output text 2>/dev/null) || VPC_CIDR=""
[[ -z "$VPC_CIDR" || "$VPC_CIDR" == "None" ]] && VPC_CIDR="<vpc-primary-cidr>"

# Build parameter-overrides string
CONT=$' \\\n    '
PARAM_OVERRIDES="IDPStackName=$IDP_STACK_NAME${CONT}"
PARAM_OVERRIDES+="VpcId=$VPC_ID${CONT}"
PARAM_OVERRIDES+="VpcCidr=$VPC_CIDR${CONT}"
PARAM_OVERRIDES+="SubnetIds=$SUBNET_IDS${CONT}"
PARAM_OVERRIDES+="LambdaSecurityGroupId=$LAMBDA_SG"
[[ -n "$EGRESS_RULE" ]] && PARAM_OVERRIDES+="${CONT}LambdaSecurityGroupEgressRule=$EGRESS_RULE"

for PARAM in $SKIP_PARAMS $ENABLE_PARAMS; do
  PARAM_OVERRIDES+="${CONT}$PARAM"
done

cat <<EOF
aws cloudformation deploy \\
  --stack-name ${ENDPOINTS_STACK_NAME} \\
  --template-file scripts/vpc-endpoints.yaml \\
  --capabilities CAPABILITY_IAM \\
  --region ${REGION}${PROFILE_FLAG} \\
  --parameter-overrides \\
    ${PARAM_OVERRIDES}
EOF

# ──────────────────────────────────────────────────────────
# Check Lambda SG egress rules
# ──────────────────────────────────────────────────────────
echo "" >&2
echo "🔍 Checking Lambda SG ($LAMBDA_SG) egress rules..." >&2

if [[ "$LAMBDA_HTTPS_OUT" == "true" ]]; then
  echo "   ✅ Lambda SG allows outbound HTTPS to 0.0.0.0/0 — VPC endpoints and Gateway endpoints reachable" >&2
else
  if [[ "$LAMBDA_HTTPS_OUT" == "unknown" ]]; then
    echo "   ⚠️  Could not read the Lambda SG's egress rules" >&2
  else
    echo "   ⚠️  Lambda SG has RESTRICTED egress (no outbound HTTPS rule to 0.0.0.0/0)" >&2
  fi
  echo "" >&2
  if [[ "$EGRESS_RULE" == "https-to-endpoints" || ( -z "$EGRESS_RULE" && "$PREVIOUS_EGRESS_RULE" == "https-to-endpoints" ) ]]; then
    echo "   The vpc-endpoints.yaml stack adds egress to the VPC endpoints SG." >&2
  else
    echo "   The vpc-endpoints.yaml stack does not add egress to the VPC endpoints SG" >&2
    echo "   (LambdaSecurityGroupEgressRule=none); the group needs its own outbound HTTPS rule." >&2
  fi
  echo "   You ALSO need egress to S3 and DynamoDB Gateway endpoint prefix lists." >&2
  echo "   After deploying the endpoints stack, run:" >&2
  echo "" >&2
  # Get prefix list IDs for S3 and DynamoDB
  S3_PL=$(aws ec2 describe-prefix-lists $AWS_FLAGS \
    --filters "Name=prefix-list-name,Values=com.amazonaws.${REGION}.s3" \
    --query 'PrefixLists[0].PrefixListId' --output text 2>/dev/null || echo "pl-UNKNOWN")
  DYNAMO_PL=$(aws ec2 describe-prefix-lists $AWS_FLAGS \
    --filters "Name=prefix-list-name,Values=com.amazonaws.${REGION}.dynamodb" \
    --query 'PrefixLists[0].PrefixListId' --output text 2>/dev/null || echo "pl-UNKNOWN")
  echo "   aws ec2 authorize-security-group-egress --group-id $LAMBDA_SG \\" >&2
  echo "     --ip-permissions IpProtocol=tcp,FromPort=443,ToPort=443,PrefixListIds=[{PrefixListId=$S3_PL,Description=\"S3 Gateway\"}] \\" >&2
  echo "     --region $REGION" >&2
  echo "" >&2
  echo "   aws ec2 authorize-security-group-egress --group-id $LAMBDA_SG \\" >&2
  echo "     --ip-permissions IpProtocol=tcp,FromPort=443,ToPort=443,PrefixListIds=[{PrefixListId=$DYNAMO_PL,Description=\"DynamoDB Gateway\"}] \\" >&2
  echo "     --region $REGION" >&2
  echo "" >&2
fi
