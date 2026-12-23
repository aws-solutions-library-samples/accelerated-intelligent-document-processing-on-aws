#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
deploy-vpc-endpoints.py

Cross-platform script (Windows, macOS, Linux) that:
  1. Reads LambdaSubnetIds and LambdaVpcSecurityGroupId from the IDP stack
  2. Checks which of the required VPC Interface Endpoints already exist
  3. Deploys only the MISSING ones via CloudFormation, and updates the
     endpoints stack when the IDP stack's Lambda security group has changed
     since it was deployed (so the endpoint security group admits the group
     the functions now use)
  4. Waits for the deployment to complete and reports the result

Usage:
    python scripts/deploy-vpc-endpoints.py \\
        --vpc-id <vpc-id> \\
        --stack-name IDP-PRIVATE \\
        [--endpoints-stack-name IDP-PRIVATE-VPCEndpoints] \\
        [--subnet-ids subnet-a,subnet-b] \\
        [--region us-east-1] \\
        [--profile <aws-profile>] \\
        [--optional-endpoints sns,servicequotas] \\
        [--lambda-egress-rule none|https-to-endpoints] \\
        [--dry-run]

Requirements:
    pip install boto3
    (boto3 is already required by publish.py)
"""

import argparse
import sys
import time

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

# The Interface endpoint services for an IDP private deployment
# (ApiGatewayVisibility=PRIVATE): those the application requires, plus
# ssmmessages/ec2messages, which are only needed for an SSM Session Manager
# bastion. Maps CFN parameter name → AWS service suffix.
#
# NOTE: Cognito endpoints (cognito-idp, cognito-identity) are intentionally
# NOT included. The IDP stack creates a Cognito domain (Hosted UI / Managed Login)
# which is incompatible with PrivateLink — AWS blocks all cognito-idp VPC endpoint
# calls when a domain is configured. Cognito auth traffic must flow through the
# NAT gateway to the public Cognito service instead.
#
# NOTE: appsync-api / appsync are deliberately absent. AWS AppSync has been
# removed from the solution, so neither endpoint is required. vpc-endpoints.yaml
# still declares CreateAppSyncApiEndpoint / CreateAppSyncControlEndpoint so an
# older parameter file keeps deploying, but both default to "false"; listing them
# here would report them as "missing — will create" when this script never
# creates them.
REQUIRED_ENDPOINTS = {
    # The private API Gateway REST API the Web UI calls — and the UI itself when
    # WebUIHosting=APIGateway. A PRIVATE deployment is unreachable without it.
    "CreateExecuteApiEndpoint":      "execute-api",
    "CreateSqsEndpoint":             "sqs",
    "CreateStatesEndpoint":          "states",
    "CreateKmsEndpoint":             "kms",
    "CreateLogsEndpoint":            "logs",
    "CreateBedrockRuntimeEndpoint":  "bedrock-runtime",
    "CreateSsmEndpoint":             "ssm",
    "CreateSsmMessagesEndpoint":     "ssmmessages",
    "CreateEc2MessagesEndpoint":     "ec2messages",
    "CreateSecretsManagerEndpoint":  "secretsmanager",
    "CreateLambdaEndpoint":          "lambda",
    # The image bootstrap's preflight reads the stack status and ListImports.
    "CreateCloudFormationEndpoint":  "cloudformation",
    # The image bootstrap writes the images through ECR's layer-upload API.
    "CreateEcrApiEndpoint":          "ecr.api",
    "CreateEventsEndpoint":          "events",
    "CreateAthenaEndpoint":          "athena",
    # OCR pattern: ocr/service.py calls Textract API
    "CreateTextractEndpoint":        "textract",
    # BDA pattern: bda/bda_service.py and bda/blueprint_optimizer.py call STS AssumeRole
    "CreateStsEndpoint":             "sts",
    # CloudWatch Metrics & Dashboards — workflow_tracker publishes custom metrics,
    # dashboard_merger manages CloudWatch dashboards
    "CreateMonitoringEndpoint":      "monitoring",
}

# Interface endpoints vpc-endpoints.yaml offers but creates only when asked
# (parameter default "false"), named with --optional-endpoints by their service
# short name. Each is needed only when the feature that calls the service runs in
# the VPC without an egress route; scripts/vpc_endpoint_inventory.yaml names the
# functions behind each one, and the tests check both maps against it.
OPTIONAL_ENDPOINTS = {
    "CreateGlueEndpoint":                          "glue",
    "CreateSnsEndpoint":                           "sns",
    "CreateServiceQuotasEndpoint":                 "servicequotas",
    "CreateTaggingEndpoint":                       "tagging",
    "CreateBedrockDataAutomationEndpoint":         "bedrock-data-automation",
    "CreateBedrockDataAutomationRuntimeEndpoint":  "bedrock-data-automation-runtime",
    "CreateBedrockEndpoint":                       "bedrock",
    "CreateBedrockAgentEndpoint":                  "bedrock-agent",
    "CreateBedrockAgentRuntimeEndpoint":           "bedrock-agent-runtime",
    "CreateBedrockAgentCoreControlEndpoint":       "bedrock-agentcore-control",
    "CreateBedrockAgentCoreEndpoint":              "bedrock-agentcore",
    "CreateRdsDataEndpoint":                       "rds-data",
    "CreateSageMakerRuntimeEndpoint":              "sagemaker.runtime",
    "CreateWafv2Endpoint":                         "wafv2",
    "CreateXrayEndpoint":                          "xray",
    "CreateS3VectorsEndpoint":                     "s3vectors",
}

# vpc-endpoints.yaml's LambdaSecurityGroupEgressRule has no default. Creating the
# outbound rule it controls makes CloudFormation revoke the Lambda SG's default
# allow-all outbound rules, and removing that rule from a stack that already has it
# can leave the group with no outbound rule at all, so a fresh deploy and an update
# need different answers. choose_egress_rule() picks one.
EGRESS_RULE_PARAM = "LambdaSecurityGroupEgressRule"
EGRESS_RULE_VALUES = ("none", "https-to-endpoints")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Deploy IDP VPC Endpoints — skips any that already exist.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--vpc-id", required=True, help="VPC ID where IDP is deployed")
    parser.add_argument("--stack-name", required=True, help="Name of the IDP CloudFormation stack")
    parser.add_argument(
        "--endpoints-stack-name",
        help="Name for the VPC endpoints stack (default: <stack-name>-VPCEndpoints)",
    )
    parser.add_argument(
        "--subnet-ids",
        help="Comma-separated subnet IDs (auto-read from IDP stack if omitted)",
    )
    parser.add_argument(
        "--route-table-ids",
        help="Comma-separated route table IDs for S3/DynamoDB Gateway endpoints (free). "
             "When provided, creates S3 and DynamoDB Gateway endpoints in addition to "
             "Interface endpoints. Get the route table ID from your VPC stack outputs.",
    )
    parser.add_argument("--region", default=None, help="AWS region (default: from AWS config)")
    parser.add_argument("--profile", default=None, help="AWS CLI profile name")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check and print what would be deployed without actually deploying",
    )
    parser.add_argument(
        "--optional-endpoints",
        default="",
        help="Comma-separated optional interface endpoints to create as well, by "
             "service short name (for example sns,servicequotas,cloudformation). "
             f"One of: {', '.join(sorted(OPTIONAL_ENDPOINTS.values()))}. Once created "
             "by this stack, an optional endpoint is kept on later runs that do not "
             "name it.",
    )
    parser.add_argument(
        "--lambda-egress-rule",
        choices=EGRESS_RULE_VALUES,
        default=None,
        help="Value for the endpoints template's LambdaSecurityGroupEgressRule, which "
             "has no default. Omitted, the script chooses: on a new stack 'none' when "
             "the Lambda SG already allows outbound HTTPS, otherwise "
             "'https-to-endpoints'; on an existing stack the stored value; and for a "
             "stack created before the parameter existed, the rule the stack already "
             "owns is kept unless the group has an outbound HTTPS rule of its own.",
    )
    args = parser.parse_args()
    by_service = {service: param for param, service in OPTIONAL_ENDPOINTS.items()}
    requested = [s.strip() for s in args.optional_endpoints.split(",") if s.strip()]
    unknown = sorted(set(requested) - set(by_service))
    if unknown:
        parser.error(
            f"--optional-endpoints: not an optional endpoint: {', '.join(unknown)}"
        )
    args.optional_params = {by_service[s]: s for s in requested}
    return args


def get_boto3_session(profile, region):
    kwargs = {}
    if profile:
        kwargs["profile_name"] = profile
    if region:
        kwargs["region_name"] = region
    return boto3.Session(**kwargs)


def get_stack_output(cf_client, stack_name, output_key):
    """Read a single Output value from a CloudFormation stack."""
    resp = cf_client.describe_stacks(StackName=stack_name)
    outputs = resp["Stacks"][0].get("Outputs", [])
    for o in outputs:
        if o["OutputKey"] == output_key:
            return o["OutputValue"]
    return None


def get_stack_parameter(cf_client, stack_name, param_key):
    """Read a single Parameter value from a CloudFormation stack."""
    resp = cf_client.describe_stacks(StackName=stack_name)
    params = resp["Stacks"][0].get("Parameters", [])
    for p in params:
        if p["ParameterKey"] == param_key:
            return p.get("ParameterValue", "")
    return None


def describe_endpoints_stack(cf_client, stack_name):
    """Return ``(status, {parameter: value})`` for the endpoints stack, or ``None``.

    ``None`` means the stack does not exist (for example, because the endpoints
    were created outside this script).
    """
    try:
        resp = cf_client.describe_stacks(StackName=stack_name)
    except ClientError as e:
        if "does not exist" in str(e):
            return None
        raise
    stack = resp["Stacks"][0]
    params = {
        p["ParameterKey"]: p.get("ParameterValue", "")
        for p in stack.get("Parameters", [])
    }
    return stack["StackStatus"], params


def endpoint_exists(ec2_client, vpc_id, region, service_suffix):
    """Return True if an active endpoint for the service already exists in the VPC."""
    full_service = f"com.amazonaws.{region}.{service_suffix}"
    resp = ec2_client.describe_vpc_endpoints(
        Filters=[
            {"Name": "vpc-id", "Values": [vpc_id]},
            {"Name": "service-name", "Values": [full_service]},
        ]
    )
    active = [e for e in resp["VpcEndpoints"] if e["State"] != "deleted"]
    return len(active) > 0


def allows_https_out(ec2_client, group_id):
    """Whether the group has an outbound rule admitting TCP 443 to 0.0.0.0/0.

    Returns None when the rules cannot be read.
    """
    try:
        groups = ec2_client.describe_security_groups(GroupIds=[group_id])["SecurityGroups"]
        rules = groups[0].get("IpPermissionsEgress", [])
    except (ClientError, IndexError, KeyError):
        return None
    for rule in rules:
        proto = str(rule.get("IpProtocol"))
        covers = proto == "-1" or (
            proto in ("tcp", "6")
            and rule.get("FromPort", 0) <= 443 <= rule.get("ToPort", 65535)
        )
        # IPv4 only: the template's endpoints have IPv4 addresses, which a rule
        # to ::/0 does not reach.
        anywhere = any(r.get("CidrIp") == "0.0.0.0/0" for r in rule.get("IpRanges", []))
        if covers and anywhere:
            return True
    return False


def choose_egress_rule(requested, stack_exists, previous, https_out, group_id):
    """Pick LambdaSecurityGroupEgressRule.

    ``previous`` is the stack's stored value, or None when the stack has no such
    parameter. Returns ``(value, reason)``; a value of None means "keep the stored
    value" (UsePreviousValue).
    """
    if requested:
        return requested, "as requested with --lambda-egress-rule"
    if stack_exists and previous is not None:
        return None, f"the stack's current value ({previous}) is kept"
    if stack_exists and https_out:
        return "none", (
            f"the stack predates this parameter and owns an outbound rule on {group_id}; "
            "the group has an outbound HTTPS rule of its own, so the stack's rule is "
            "removed and nothing else changes"
        )
    if stack_exists:
        return "https-to-endpoints", (
            f"the stack predates this parameter and owns an outbound rule on {group_id}; "
            "removing it could leave the group with no outbound rule, so it is kept"
        )
    if https_out:
        return "none", f"{group_id} already allows outbound HTTPS, so it is left unchanged"
    if https_out is False:
        return "https-to-endpoints", (
            f"{group_id} has no outbound HTTPS rule, so the functions need this one to "
            "reach the endpoints (it has no IPv4 allow-all rule to lose; CloudFormation "
            "would still revoke an IPv6 allow-all rule)"
        )
    return "none", (
        f"the outbound rules of {group_id} could not be read, so it is left unchanged; "
        "if it restricts outbound traffic, re-run with --lambda-egress-rule "
        "https-to-endpoints"
    )


def report_egress_rule(
    args, ec2_client, lambda_sg, region, endpoints_stack_name, stack_exists,
    previous_params, deploying=True,
):  # fmt: skip
    """Choose LambdaSecurityGroupEgressRule, print the choice and its consequences.

    Returns the value to send, or None for UsePreviousValue. With ``deploying``
    false nothing will be sent, so the command that applies the value is printed.
    """
    https_out = allows_https_out(ec2_client, lambda_sg)
    previous_rule = previous_params.get(EGRESS_RULE_PARAM)
    egress_rule, reason = choose_egress_rule(
        args.lambda_egress_rule, stack_exists, previous_rule, https_out, lambda_sg
    )
    print(f"\n🔐 {EGRESS_RULE_PARAM}={egress_rule or '<UsePreviousValue>'}: {reason}.")
    profile = f" --profile {args.profile}" if args.profile else ""
    deploy_cmd = (
        f"        aws cloudformation deploy --stack-name {endpoints_stack_name} \\\n"
        f"          --template-file scripts/vpc-endpoints.yaml --region {region}{profile} \\\n"
        f"          --parameter-overrides {EGRESS_RULE_PARAM}="
    )
    legacy = stack_exists and previous_rule is None
    if not deploying and legacy and egress_rule == "https-to-endpoints":
        print("   Nothing needs applying: the stack already has this rule, and CloudFormation")
        print("   records the value at the next update that changes something.")
    elif not deploying and egress_rule is not None:
        print("   Nothing is deployed on this run, so this value is NOT applied. To apply it")
        print("   (the stack's other parameters keep their values):")
        print(deploy_cmd + egress_rule)
    if args.lambda_egress_rule == "https-to-endpoints" and https_out and not (
        stack_exists and previous_rule in (None, "https-to-endpoints")
    ):
        print(f"   ⚠️  {lambda_sg} already allows outbound HTTPS. Adding this rule makes")
        print("      CloudFormation revoke the group's default allow-all outbound rules, so")
        print("      its functions lose every other destination, including a NAT or proxy.")
    stack_owns_rule = stack_exists and previous_rule in (None, "https-to-endpoints")
    if stack_owns_rule and egress_rule == "none" and not https_out:
        print(f"   ⚠️  This update deletes the stack's outbound rule on {lambda_sg}, and the")
        print("      group has no outbound HTTPS rule of its own, so it can be left with no")
        print("      outbound rule at all. Add the outbound rules you want to the group first.")
    # Only a stack created before the parameter existed: one that stores
    # https-to-endpoints was given that value on purpose.
    if legacy and egress_rule != "none":
        print("   ℹ️  When this stack created that rule, CloudFormation removed the group's")
        print("      default allow-all outbound rules if it had them, and deleting the stack")
        print("      removes the rule. To give the group back its own outbound rules, add")
        print("      them, for example")
        print(f"        aws ec2 authorize-security-group-egress --group-id {lambda_sg} "
              f"--region {region}{profile} \\")
        print("          --ip-permissions 'IpProtocol=-1,IpRanges=[{CidrIp=0.0.0.0/0}]'")
        print("      (and 'IpProtocol=-1,Ipv6Ranges=[{CidrIpv6=::/0}]' if it had an IPv6 rule),")
        print("      then switch the stack to none (its other parameters keep their values):")
        print(deploy_cmd + "none")
    return egress_rule


def wait_for_stack(cf_client, stack_name, target_status="CREATE_COMPLETE"):
    """Poll until the stack reaches a terminal status."""
    terminal_states = {
        "CREATE_COMPLETE", "CREATE_FAILED", "ROLLBACK_COMPLETE",
        "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE",
        "DELETE_COMPLETE", "DELETE_FAILED",
    }
    print(f"⏳ Waiting for stack '{stack_name}' to reach {target_status}...")
    dots = 0
    while True:
        try:
            resp = cf_client.describe_stacks(StackName=stack_name)
            status = resp["Stacks"][0]["StackStatus"]
        except ClientError as e:
            if "does not exist" in str(e):
                if target_status == "DELETE_COMPLETE":
                    # A deleted stack stops being describable: that is success.
                    print()
                    return True
                print(f"\n❌ Stack '{stack_name}' does not exist.")
                return False
            raise
        if status in terminal_states:
            print()  # newline after dots
            return status == target_status
        print(".", end="", flush=True)
        dots += 1
        if dots % 30 == 0:
            print(f" [{status}]")
        time.sleep(10)


def main():
    args = parse_args()

    endpoints_stack_name = args.endpoints_stack_name or f"{args.stack_name}-VPCEndpoints"

    # ── Set up boto3 session ──────────────────────────────────────────────
    try:
        session = get_boto3_session(args.profile, args.region)
        region = args.region or session.region_name or "us-east-1"
        ec2 = session.client("ec2", region_name=region)
        cf = session.client("cloudformation", region_name=region)
    except NoCredentialsError:
        print("❌ No AWS credentials found. Configure with 'aws configure' or set environment variables.")
        sys.exit(1)

    # ── Read Lambda SG from IDP stack ────────────────────────────────────
    print(f"🔍 Reading IDP stack outputs from: {args.stack_name}")
    try:
        lambda_sg = get_stack_output(cf, args.stack_name, "LambdaVpcSecurityGroupId")
    except ClientError as e:
        print(f"❌ Could not read stack '{args.stack_name}': {e}")
        print("   Make sure the stack is CREATE_COMPLETE and ApiGatewayVisibility=PRIVATE.")
        sys.exit(1)

    if not lambda_sg:
        print(f"❌ Output 'LambdaVpcSecurityGroupId' not found in stack '{args.stack_name}'.")
        print("   Make sure ApiGatewayVisibility=PRIVATE was set when the stack was created.")
        sys.exit(1)
    print(f"   Lambda SG: {lambda_sg}")

    # ── Auto-lookup VPC CIDR ──────────────────────────────────────────────
    # The endpoint security group must also allow inbound HTTPS from the VPC
    # CIDR so that browsers running inside the VPC (WorkSpaces, VPN clients,
    # bastions) can reach the execute-api Interface Endpoint directly.
    print(f"🔍 Looking up VPC CIDR for {args.vpc_id}...")
    try:
        vpc_resp = ec2.describe_vpcs(VpcIds=[args.vpc_id])
        vpc_cidr = vpc_resp["Vpcs"][0]["CidrBlock"]
    except ClientError as e:
        print(f"❌ Could not look up VPC CIDR for '{args.vpc_id}': {e}")
        sys.exit(1)
    print(f"   VPC CIDR:  {vpc_cidr}")

    # ── Read subnet IDs ───────────────────────────────────────────────────
    subnet_ids = args.subnet_ids
    if not subnet_ids:
        print("🔍 Reading LambdaSubnetIds from IDP stack parameters...")
        subnet_ids = get_stack_parameter(cf, args.stack_name, "LambdaSubnetIds")
    if not subnet_ids:
        print("❌ Could not determine subnet IDs. Pass --subnet-ids explicitly.")
        sys.exit(1)

    # ── Check each endpoint ───────────────────────────────────────────────
    print(f"\n🔍 Checking existing VPC endpoints in {args.vpc_id} (region: {region})...\n")

    skip_params = {}    # CFN param name → "false"
    create_list = []    # service suffixes to create
    skip_list = []      # service suffixes to skip
    create_params = []  # CFN param names to set to "true"

    for param, service in sorted(REQUIRED_ENDPOINTS.items()):
        full = f"com.amazonaws.{region}.{service}"
        if endpoint_exists(ec2, args.vpc_id, region, service):
            print(f"   ✅ {full:<50} already exists — will skip")
            skip_params[param] = "false"
            skip_list.append(service)
        else:
            print(f"   ➕ {full:<50} missing — will create")
            create_list.append(service)
            create_params.append(param)

    enable_params = []  # optional CFN params to pass as "true"
    for param, service in sorted(args.optional_params.items()):
        full = f"com.amazonaws.{region}.{service}"
        if endpoint_exists(ec2, args.vpc_id, region, service):
            print(f"   ✅ {full:<50} already exists — will skip (optional)")
            skip_list.append(service)
        else:
            print(f"   ➕ {full:<50} missing — will create (optional)")
            enable_params.append(param)
            create_list.append(service)

    # ── Warn if Cognito endpoints exist (they break login) ───────────────
    cognito_found = []
    for service in ("cognito-idp", "cognito-identity"):
        if endpoint_exists(ec2, args.vpc_id, region, service):
            cognito_found.append(service)
            full = f"com.amazonaws.{region}.{service}"
            print(f"   ⚠️  {full:<50} detected — will break login!")
    if cognito_found:
        print("\n⚠️  WARNING: Cognito VPC endpoints detected in this VPC!")
        print("   AWS blocks PrivateLink access when the User Pool has a domain configured.")
        print("   Login will fail with:")
        print('     "PrivateLink access is disabled for the user pool that has ManagedLogin configured"')
        print("   Fix: delete the cognito-idp and cognito-identity VPC endpoints from this VPC.\n")

    print(f"\n📊 Summary: {len(create_list)} to create, {len(skip_list)} already exist")

    # ── Check the endpoint security group's Lambda source ────────────────
    # The endpoint security group admits HTTPS from the Lambda security group
    # passed as LambdaSecurityGroupId. When the IDP stack's
    # LambdaVpcSecurityGroupId output has changed since this stack was last
    # deployed (an upgrade from 0.6.18 or earlier moves every function onto
    # the group you supply), the ingress rule still names the old group, so
    # the endpoints stack is updated even when no endpoint is missing.
    existing = describe_endpoints_stack(cf, endpoints_stack_name)
    sg_drift = False
    if existing is not None and existing[0] != "ROLLBACK_COMPLETE":
        previous_sg = existing[1].get("LambdaSecurityGroupId")
        if previous_sg is not None and previous_sg != lambda_sg:
            sg_drift = True
            print(
                f"\n🔁 Endpoint security group admits {previous_sg}, but the IDP stack's "
                f"Lambda security group is now {lambda_sg} — will update "
                f"'{endpoints_stack_name}'."
            )
    elif (existing is None or existing[0] == "ROLLBACK_COMPLETE") and not create_list:
        print(
            f"\nℹ️  No usable stack named '{endpoints_stack_name}' exists (none, or one "
            "in ROLLBACK_COMPLETE), so the endpoints were created elsewhere. Make sure "
            "their security group admits "
            f"{lambda_sg} on port 443."
        )

    if not create_list and not sg_drift:
        # Nothing to deploy, but an existing stack may still own an outbound rule on
        # the Lambda SG, and this is the run an operator of such a stack makes.
        if existing is not None and existing[0] != "ROLLBACK_COMPLETE":
            report_egress_rule(
                args, ec2, lambda_sg, region, endpoints_stack_name, True, existing[1],
                deploying=False,
            )  # fmt: skip
        print("\n✅ All required VPC endpoints already exist. Nothing to deploy.")
        sys.exit(0)

    # ── Deploy ────────────────────────────────────────────────────────────
    print(f"\n🚀 Deploying VPC endpoints stack: {endpoints_stack_name}")

    # Read template from local file
    template_path = "scripts/vpc-endpoints.yaml"
    try:
        with open(template_path, "r") as f:
            template_body = f.read()
    except FileNotFoundError:
        print(f"❌ Template not found: {template_path}")
        print("   Run this script from the repository root directory.")
        sys.exit(1)

    # Check if stack already exists (must happen before building parameters below)
    stack_exists = False
    previous_params = {}
    if existing is not None:
        existing_status, previous_params = existing
        if existing_status == "ROLLBACK_COMPLETE":
            if args.dry_run:
                print("   Stack is in ROLLBACK_COMPLETE — would delete before re-creating.")
            else:
                print("   Stack is in ROLLBACK_COMPLETE — deleting before re-creating...")
                cf.delete_stack(StackName=endpoints_stack_name)
                wait_for_stack(cf, endpoints_stack_name, "DELETE_COMPLETE")
            previous_params = {}
        else:
            stack_exists = True

    # ── Build CFN parameters ──────────────────────────────────────────────
    keep_subnets = stack_exists and not args.subnet_ids and "SubnetIds" in previous_params
    if keep_subnets:
        print(
            f"   Subnets:   {previous_params['SubnetIds']} (kept from "
            f"'{endpoints_stack_name}'; pass --subnet-ids to move the endpoints)"
        )
    else:
        print(f"   Subnets:   {subnet_ids}")
    parameters = [
        {"ParameterKey": "IDPStackName",           "ParameterValue": args.stack_name},
        {"ParameterKey": "VpcId",                  "ParameterValue": args.vpc_id},
        # An update keeps the subnets the endpoints were deployed in, which may
        # be dedicated endpoint subnets given with --subnet-ids on the first run,
        # unless --subnet-ids is given again; LambdaSubnetIds is only the default
        # for a new stack. Moving every endpoint's ENIs is not a side effect a
        # re-run for the security group should have.
        (
            {"ParameterKey": "SubnetIds", "UsePreviousValue": True}
            if keep_subnets
            else {"ParameterKey": "SubnetIds", "ParameterValue": subnet_ids}
        ),
        {"ParameterKey": "LambdaSecurityGroupId",  "ParameterValue": lambda_sg},
        {"ParameterKey": "VpcCidr",                "ParameterValue": vpc_cidr},
    ]
    if args.route_table_ids:
        parameters.append({"ParameterKey": "RouteTableIds", "ParameterValue": args.route_table_ids})
        print(f"   Route Tables: {args.route_table_ids} (will create S3 + DynamoDB Gateway endpoints)")
    # IMPORTANT: For UPDATE operations, never pass CreateXxx=false for endpoints
    # that are already managed by the stack — CloudFormation would DELETE them.
    # Instead, use UsePreviousValue=true so existing resources are retained.
    # For CREATE operations (new stack), pass "false" explicitly so they are skipped.
    # A parameter the existing stack predates (CreateEcrApiEndpoint on a stack
    # deployed from an older template) has no previous value, and CloudFormation
    # refuses UsePreviousValue for it; the endpoint exists outside this stack, so
    # "false" is right.
    for param in skip_params:
        if stack_exists and param in previous_params:
            parameters.append({"ParameterKey": param, "UsePreviousValue": True})
        else:
            parameters.append({"ParameterKey": param, "ParameterValue": "false"})
    # A missing endpoint is created even if an earlier run recorded its flag as
    # "false" (the endpoint existed then and has since been deleted).
    for param in create_params:
        parameters.append({"ParameterKey": param, "ParameterValue": "true"})
    # Optional endpoints this run asked for and that are missing are enabled.
    # Optional endpoints default to "false", so on an UPDATE an omitted one would
    # be deleted if an earlier run enabled it; the loop below keeps the stack's
    # previous value for it, and a parameter the stack predates has no previous
    # value, so its default is right.
    for param in sorted(OPTIONAL_ENDPOINTS):
        if param in enable_params:
            parameters.append({"ParameterKey": param, "ParameterValue": "true"})
    # ── Lambda SG outbound rule ───────────────────────────────────────────
    egress_rule = report_egress_rule(
        args, ec2, lambda_sg, region, endpoints_stack_name, stack_exists, previous_params
    )
    if egress_rule is None:
        parameters.append({"ParameterKey": EGRESS_RULE_PARAM, "UsePreviousValue": True})
    else:
        parameters.append({"ParameterKey": EGRESS_RULE_PARAM, "ParameterValue": egress_rule})

    # On update, keep every other parameter the stack already has (for example
    # RouteTableIds, EnvironmentTag and the optional endpoint flags) rather than
    # letting it fall back to the template default, which for RouteTableIds
    # would delete the gateway endpoints.
    if stack_exists:
        named = {p["ParameterKey"] for p in parameters}
        for key in sorted(previous_params):
            if key not in named:
                parameters.append({"ParameterKey": key, "UsePreviousValue": True})

    # ── Dry run ───────────────────────────────────────────────────────────
    if args.dry_run:
        print("\n🔍 DRY RUN — would deploy with these parameters:")
        for p in parameters:
            print(f"   {p['ParameterKey']}={p.get('ParameterValue', '<UsePreviousValue>')}")
        print(f"\nStack: {endpoints_stack_name}")
        print("Run without --dry-run to deploy.")
        sys.exit(0)

    try:
        if stack_exists:
            print("   Stack exists — updating...")
            cf.update_stack(
                StackName=endpoints_stack_name,
                TemplateBody=template_body,
                Parameters=parameters,
                Capabilities=["CAPABILITY_IAM"],
            )
            target_status = "UPDATE_COMPLETE"
        else:
            print("   Creating new stack...")
            cf.create_stack(
                StackName=endpoints_stack_name,
                TemplateBody=template_body,
                Parameters=parameters,
                Capabilities=["CAPABILITY_IAM"],
            )
            target_status = "CREATE_COMPLETE"
    except ClientError as e:
        if "No updates are to be performed" in str(e):
            print("✅ Stack is already up to date. No changes needed.")
            sys.exit(0)
        print(f"❌ Failed to deploy stack: {e}")
        sys.exit(1)

    # ── Wait for completion ───────────────────────────────────────────────
    success = wait_for_stack(cf, endpoints_stack_name, target_status)

    if success:
        print("✅ VPC endpoints deployed successfully!")
        print("\nEndpoints created:")
        for svc in create_list:
            print(f"   • com.amazonaws.{region}.{svc}")
        if skip_list:
            print("\nEndpoints skipped (already existed):")
            for svc in skip_list:
                print(f"   • com.amazonaws.{region}.{svc}")
    else:
        # Show failure reason
        try:
            events = cf.describe_stack_events(StackName=endpoints_stack_name)["StackEvents"]
            failed = [e for e in events if "FAILED" in e.get("ResourceStatus", "")]
            if failed:
                print("\nFailure reasons:")
                for e in failed[:5]:
                    print(f"   {e['LogicalResourceId']}: {e.get('ResourceStatusReason', 'unknown')}")
        except Exception:
            pass
        print("\n❌ Deployment failed. Check the CloudFormation console for details.")
        sys.exit(1)


if __name__ == "__main__":
    main()
