# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Call the private Jobs REST API from inside its VPC, for the ``jobsapi`` stack test.

The Jobs API (``EnableJobsApi=true``) is a PRIVATE API Gateway whose resource
policy admits only traffic from the stack's execute-api VPC endpoint, so neither
CodeBuild nor a developer machine can reach it. This module deploys a throwaway
Lambda (``jobs_api_probe_handler.py``) into the stack's own private subnets with
the stack's Lambda security group, invokes it with a fixed list of requests,
asserts on what came back, and deletes the Lambda and its role.

Authorization follows the API's own model, a Cognito client-credentials bearer
token for the stack's ``ApiAppClient`` (see docs/govcloud-batch-api.md). The
token is minted here, from outside the VPC, because the Cognito token endpoint
is public and the private subnets need not reach it; it is passed to the probe
in the invoke payload and never printed. The API does not use IAM
authorization, so the probe's role grants no ``execute-api`` permission: it
holds only what Lambda needs to attach the function to the VPC.

The requests, and what each one proves:

* ``POST /jobs`` for a ``.zip`` returns 200 with a job id and a presigned upload
  whose key is ``jobs/<job id>/<file name>``. Nothing is uploaded, so no
  document is processed and the job stays ``PENDING_UPLOAD``.
* ``GET /jobs/<that id>`` returns 200 with status ``PENDING_UPLOAD``, which
  also proves the job-ownership check admits the client that created the job.
* ``GET /jobs/<random id>`` returns 404 with the documented body.
* ``POST /jobs`` for a non-zip file returns 400 with the handler's own message.
* ``POST /jobs`` whose ``metadata.source`` makes the job record larger than
  DynamoDB's item limit fails in ``PutItem``. That is a real failed AWS call,
  triggered without touching any data, and the answer must be the fixed
  ``Internal server error (request id: <id>)`` body, carrying none of the
  underlying error's text, no ARN and no account id.
* ``GET /jobs/<id>`` with no token returns 401 from the Cognito authorizer.

The one job record the first request writes expires through the table's TTL
(``DataRetentionInDays``); on a self-deployed stack it goes with the stack.
"""

import base64
import io
import json
import re
import secrets
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, WaiterError

#: The file name the probe asks to upload. It is never uploaded.
PROBE_FILE_NAME = "stacktest-probe.zip"

#: Bytes of ``metadata.source`` in the server-error request. DynamoDB refuses an
#: item over 400 KB, and the handler stores the metadata on the job record, so
#: this makes ``PutItem`` fail with a ValidationException.
OVERSIZE_METADATA_BYTES = 410_000

#: The message the handler returns for a non-zip file name (docs/govcloud-batch-api.md).
NON_ZIP_MESSAGE = "Unsupported file type. Only .zip files are supported"

#: The fixed 500 message, with the Lambda request id (a UUID) it must carry.
SERVER_ERROR_MESSAGE = re.compile(
    r"^Internal server error \(request id: "
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\)$"
)

#: Text that would show an error body carrying the underlying failure. The
#: DynamoDB message for an oversized item contains "Item size"; the others are
#: what a library error or a traceback would carry.
LEAK_MARKERS = (
    "arn:",
    "Item size",
    "DynamoDB",
    "ValidationException",
    "botocore",
    "Traceback",
    "Put item failed",
)

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

_HANDLER_FILE = Path(__file__).resolve().parent / "jobs_api_probe_handler.py"

#: Seconds to keep retrying CreateFunction while a new role propagates in IAM.
ROLE_PROPAGATION_TIMEOUT_SECONDS = 120
#: Every client but the invoke's: adaptive client-side rate limiting and ten
#: retries (eleven attempts), so an account-wide throttle
#: (TooManyRequestsException, Throttling) delays the probe rather than failing
#: it. A waiter does not retry a throttled poll itself, so its client must.
THROTTLE_RETRY_CONFIG = Config(retries={"max_attempts": 10, "mode": "adaptive"})


# --------------------------------------------------------------------------- #
# Requests and their assertions (pure; unit-tested offline)
# --------------------------------------------------------------------------- #


def first_requests(unknown_job_id):
    """Requests that need nothing from a previous response."""
    oversize = json.dumps(
        {
            "fileName": PROBE_FILE_NAME,
            "metadata": {"source": "x" * OVERSIZE_METADATA_BYTES},
        }
    )
    return [
        {
            "name": "create job",
            "method": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": PROBE_FILE_NAME}),
        },
        {"name": "unknown job", "method": "GET", "path": f"/jobs/{unknown_job_id}"},
        {
            "name": "non-zip file",
            "method": "POST",
            "path": "/jobs",
            "body": json.dumps({"fileName": "stacktest-probe.pdf"}),
        },
        {"name": "server error", "method": "POST", "path": "/jobs", "body": oversize},
        {
            "name": "no token",
            "method": "GET",
            "path": f"/jobs/{unknown_job_id}",
            "auth": False,
        },
    ]


def second_requests(job_id):
    """Requests that read the job the first batch created."""
    return [{"name": "get job", "method": "GET", "path": f"/jobs/{job_id}"}]


def _json(response):
    try:
        return json.loads(response.get("body") or "")
    except ValueError:
        return None


def _describe(response):
    if response is None:
        return "no response"
    if response.get("transport_error"):
        return f"transport error {response['transport_error']}"
    body = response.get("body") or ""
    return f"HTTP {response.get('status')} body={body[:300]!r}"


def leaks(body, account_id):
    """Return the markers of an underlying error found in an error body."""
    found = [m for m in LEAK_MARKERS if m.lower() in (body or "").lower()]
    if account_id and account_id in (body or ""):
        found.append("the account id")
    return found


def created_job_id(response):
    """The job id of a successful create, or None."""
    doc = _json(response or {})
    if response and response.get("status") == 200 and isinstance(doc, dict):
        job_id = doc.get("jobId")
        if isinstance(job_id, str) and _UUID.match(job_id):
            return job_id
    return None


def _check_create(response):
    doc = _json(response)
    if response.get("status") != 200 or not isinstance(doc, dict):
        return "expected HTTP 200 with a JSON body"
    job_id = created_job_id(response)
    if not job_id:
        return f"jobId is not a UUID: {doc.get('jobId')!r}"
    upload = doc.get("upload")
    if not isinstance(upload, dict):
        return "no upload object"
    url = upload.get("uploadUrl")
    if not isinstance(url, str) or not url.startswith("https://"):
        return f"uploadUrl is not an https URL: {url!r}"
    expires = upload.get("expiresInSeconds")
    if not isinstance(expires, int) or expires <= 0:
        return f"expiresInSeconds is not a positive integer: {expires!r}"
    fields = upload.get("requiredHeaders")
    if not isinstance(fields, dict):
        return "no requiredHeaders object"
    expected_key = f"jobs/{job_id}/{PROBE_FILE_NAME}"
    if fields.get("key") != expected_key:
        return f"upload key is {fields.get('key')!r}, expected {expected_key!r}"
    if fields.get("Content-Type") != "application/zip":
        return f"upload Content-Type is {fields.get('Content-Type')!r}"
    for field in ("policy", "x-amz-signature"):
        if not fields.get(field):
            return f"presigned upload has no {field!r} field"
    return None


def _check_get(response, job_id):
    doc = _json(response)
    if response.get("status") != 200 or not isinstance(doc, dict):
        return "expected HTTP 200 with a JSON body"
    if doc.get("jobId") != job_id:
        return f"jobId is {doc.get('jobId')!r}, expected {job_id!r}"
    if doc.get("status") != "PENDING_UPLOAD":
        return f"status is {doc.get('status')!r}, expected 'PENDING_UPLOAD'"
    return None


def _check_exact(response, status, expected_body):
    if response.get("status") != status or _json(response) != expected_body:
        return f"expected HTTP {status} with body {json.dumps(expected_body)}"
    return None


def _check_server_error(response):
    doc = _json(response)
    if response.get("status") != 500 or not isinstance(doc, dict):
        return "expected HTTP 500 with a JSON body"
    if set(doc) != {"statusCode", "message"} or doc.get("statusCode") != 500:
        return "expected exactly statusCode=500 and message"
    if not SERVER_ERROR_MESSAGE.match(str(doc.get("message"))):
        return (
            "message is not the fixed 'Internal server error (request id: <uuid>)' text"
        )
    return None


def _check_unauthorized(response):
    if response.get("status") != 401:
        return "expected HTTP 401 from the Cognito authorizer"
    return None


def evaluate(first, second, unknown_job_id, account_id):
    """Assert on the probe's responses; return a list of (name, error-or-None).

    ``first`` and ``second`` are the ``responses`` lists the probe returned for
    ``first_requests`` and ``second_requests`` (``second`` is empty when the
    create failed, and the get is then reported as not run).
    """
    by_name = {r.get("name"): r for r in list(first) + list(second)}
    job_id = created_job_id(by_name.get("create job"))
    checks = [
        ("create job", lambda r: _check_create(r)),
        ("get job", lambda r: _check_get(r, job_id)),
        (
            "unknown job",
            lambda r: _check_exact(
                r,
                404,
                {"statusCode": 404, "message": f"Job {unknown_job_id} not found"},
            ),
        ),
        (
            "non-zip file",
            lambda r: _check_exact(
                r, 400, {"statusCode": 400, "message": NON_ZIP_MESSAGE}
            ),
        ),
        ("server error", _check_server_error),
        ("no token", _check_unauthorized),
    ]
    results = []
    for name, check in checks:
        response = by_name.get(name)
        if response is None:
            results.append((name, "not run (the create failed)"))
            continue
        if response.get("transport_error"):
            results.append((name, _describe(response)))
            continue
        error = check(response)
        if error is None and response.get("status", 0) >= 400:
            found = leaks(response.get("body"), account_id)
            if found:
                error = "error body carries " + ", ".join(found)
        results.append(
            (name, None if error is None else f"{error}; got {_describe(response)}")
        )
    return results


# --------------------------------------------------------------------------- #
# Stack lookups and the token
# --------------------------------------------------------------------------- #


def stack_wiring(cfn, stack_name):
    """Return the Jobs API wiring the probe needs from the stack, or raise."""
    stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    params = {
        p["ParameterKey"]: p.get("ResolvedValue", p.get("ParameterValue", ""))
        for p in stack.get("Parameters", [])
    }
    subnets = params.get("LambdaSubnetIds") or params.get("PrivateSubnetIds") or ""
    wiring = {
        "endpoint": outputs.get("ApiGatewayEndpoint", ""),
        "client_id": outputs.get("ApiClientId", ""),
        "subnet_ids": [s.strip() for s in subnets.split(",") if s.strip()],
        "security_group_id": params.get("LambdaSecurityGroupId", "").strip(),
        "vpce_id": params.get("ApiGatewayVpcEndpointId", "").strip(),
        "boundary_arn": params.get("PermissionsBoundaryArn", "").strip(),
    }
    missing = [k for k, v in wiring.items() if k != "boundary_arn" and not v]
    if missing:
        raise RuntimeError(f"stack {stack_name} lacks the Jobs API wiring: {missing}")
    wiring["user_pool_id"] = cfn.describe_stack_resource(
        StackName=stack_name, LogicalResourceId="ApiUserPool"
    )["StackResourceDetail"]["PhysicalResourceId"]
    return wiring


def target(ec2, endpoint, vpce_id):
    """Return (base URL, extra headers) for reaching the API from the VPC.

    With private DNS on the endpoint, the API's own hostname resolves to it
    inside the VPC. Without it, the request goes to the endpoint's DNS name and
    names the API in ``x-apigw-api-id``, which is API Gateway's documented
    alternative.
    """
    vpce = ec2.describe_vpc_endpoints(VpcEndpointIds=[vpce_id])["VpcEndpoints"][0]
    if vpce.get("PrivateDnsEnabled"):
        return endpoint, {}
    parsed = urllib.parse.urlsplit(endpoint)
    api_id = parsed.netloc.split(".", 1)[0]
    dns = next(
        (e["DnsName"] for e in vpce.get("DnsEntries", []) if e.get("DnsName")), ""
    )
    if not dns:
        raise RuntimeError(f"VPC endpoint {vpce_id} has no DNS name")
    return f"https://{dns}{parsed.path}", {"x-apigw-api-id": api_id}


def mint_token(cognito, user_pool_id, client_id, region, partition):
    """Mint a client-credentials token for the API's app client."""
    secret = cognito.describe_user_pool_client(
        UserPoolId=user_pool_id, ClientId=client_id
    )["UserPoolClient"]["ClientSecret"]
    domain = cognito.describe_user_pool(UserPoolId=user_pool_id)["UserPool"]["Domain"]
    auth = "auth-fips" if partition == "aws-us-gov" else "auth"
    url = f"https://{domain}.{auth}.{region}.amazoncognito.com/oauth2/token"
    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
    data = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "scope": "idp-api/jobs.read idp-api/jobs.write",
        }
    ).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {basic}",
        },
    )
    # The URL is the stack's own Cognito domain.
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310
        token = json.loads(resp.read()).get("access_token")
    if not token:
        raise RuntimeError("the Cognito token endpoint returned no access_token")
    return token


# --------------------------------------------------------------------------- #
# The throwaway Lambda
# --------------------------------------------------------------------------- #


def _zip_handler():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.py", _HANDLER_FILE.read_text(encoding="utf-8"))
    return buf.getvalue()


def _role_documents():
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "lambda.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
    # What Lambda needs to attach a function to a VPC (the actions of the
    # AWSLambdaVPCAccessExecutionRole managed policy). EC2 does not scope
    # DescribeNetworkInterfaces, and the ENI ids do not exist yet, so the
    # resource is "*". No logs permission: the probe returns everything in its
    # invoke response, and without one Lambda creates no log group to leak.
    vpc_access = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": [
                    "ec2:CreateNetworkInterface",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeSubnets",
                    "ec2:DeleteNetworkInterface",
                    "ec2:AssignPrivateIpAddresses",
                    "ec2:UnassignPrivateIpAddresses",
                ],
                "Resource": "*",
            }
        ],
    }
    return trust, vpc_access


class Probe:
    """Create, invoke and delete the throwaway Lambda and its role."""

    def __init__(self, session, stack_name, wiring, name=None):
        # The account is shared with the primary suite and the other probes, so its
        # IAM and Lambda control-plane calls can be throttled; ride that out the way
        # codebuild_deployment's _THROTTLE_RETRY_CONFIG does. Only the invoke stays at
        # one attempt: it runs the probe's requests, and a retry would send them twice.
        self.iam = session.client("iam", config=THROTTLE_RETRY_CONFIG)
        self.lam = session.client("lambda", config=THROTTLE_RETRY_CONFIG)
        self.lam_invoke = session.client(
            "lambda",
            config=Config(read_timeout=180, retries={"total_max_attempts": 1}),
        )
        self.ec2 = session.client("ec2", config=THROTTLE_RETRY_CONFIG)
        self.stack_name = stack_name
        self.wiring = wiring
        # idp-* is the prefix the CI role may create roles and functions under.
        self.name = name or f"idp-jobsprobe-{secrets.token_hex(4)}"
        self.role_created = False
        self.function_created = False

    def create(self):
        trust, vpc_access = _role_documents()
        role_kwargs = {
            "RoleName": self.name,
            "AssumeRolePolicyDocument": json.dumps(trust),
            "Description": f"Jobs API stack-test probe for {self.stack_name}",
            "Tags": [{"Key": "idp:stacktest", "Value": self.stack_name}],
        }
        if self.wiring.get("boundary_arn"):
            role_kwargs["PermissionsBoundary"] = self.wiring["boundary_arn"]
        try:
            role_arn = self.iam.create_role(**role_kwargs)["Role"]["Arn"]
        except ClientError as e:
            # A retried CreateRole whose first attempt landed meets its own role;
            # the name is this probe's random one, so the role is ours.
            if e.response.get("Error", {}).get("Code") != "EntityAlreadyExists":
                raise
            role_arn = self.iam.get_role(RoleName=self.name)["Role"]["Arn"]
        self.role_created = True
        self.iam.put_role_policy(
            RoleName=self.name,
            PolicyName="vpc-access",
            PolicyDocument=json.dumps(vpc_access),
        )
        code = _zip_handler()
        deadline = time.monotonic() + ROLE_PROPAGATION_TIMEOUT_SECONDS
        while True:
            try:
                self.lam.create_function(
                    FunctionName=self.name,
                    Runtime="python3.12",
                    Role=role_arn,
                    Handler="index.handler",
                    Code={"ZipFile": code},
                    Timeout=120,
                    MemorySize=256,
                    VpcConfig={
                        "SubnetIds": self.wiring["subnet_ids"],
                        "SecurityGroupIds": [self.wiring["security_group_id"]],
                    },
                    Description=f"Jobs API stack-test probe for {self.stack_name}",
                    Tags={"idp:stacktest": self.stack_name},
                )
                break
            except ClientError as e:
                code_name = e.response.get("Error", {}).get("Code")
                # A retried CreateFunction whose first attempt landed meets the
                # function it made: it exists, so record it for the teardown.
                if code_name == "ResourceConflictException":
                    break
                # A new role is not usable by Lambda until IAM has propagated it.
                if code_name != "InvalidParameterValueException" or (
                    time.monotonic() > deadline
                ):
                    raise
                time.sleep(5)
        self.function_created = True
        self.lam.get_waiter("function_active_v2").wait(FunctionName=self.name)

    def invoke(self, event):
        resp = self.lam_invoke.invoke(
            FunctionName=self.name,
            InvocationType="RequestResponse",
            Payload=json.dumps(event).encode("utf-8"),
        )
        payload = resp["Payload"].read().decode("utf-8", "replace")
        if resp.get("FunctionError"):
            raise RuntimeError(f"probe Lambda failed: {payload[:500]}")
        return json.loads(payload).get("responses", [])

    def delete(self):
        """Delete what this probe created; return a list of what could not go."""
        problems = []
        if self.function_created:
            try:
                # Detaching from the VPC first lets Lambda release the function's
                # network interfaces while the role it uses to do so still exists.
                self.lam.update_function_configuration(
                    FunctionName=self.name,
                    VpcConfig={"SubnetIds": [], "SecurityGroupIds": []},
                )
                self.lam.get_waiter("function_updated_v2").wait(FunctionName=self.name)
            except (ClientError, WaiterError) as e:
                problems.append(f"detaching Lambda {self.name} from the VPC: {e}")
            try:
                self.lam.delete_function(FunctionName=self.name)
            except ClientError as e:
                problems.append(f"Lambda function {self.name}: {e}")
        if self.role_created:
            try:
                self.iam.delete_role_policy(RoleName=self.name, PolicyName="vpc-access")
                self.iam.delete_role(RoleName=self.name)
            except ClientError as e:
                problems.append(f"IAM role {self.name}: {e}")
        problems.extend(self.sweep_enis())
        return problems

    def sweep_enis(self):
        """Delete this probe's detached network interfaces.

        Lambda shares one network interface per subnet and security group
        across every function using that pair, and the probe uses the stack's
        own pair, so it normally creates none and this finds nothing. An
        interface named after the probe that is still in use may be serving the
        stack's functions, so it is reported on stdout and left alone; one that
        is detached is deleted, and a failed delete is a leftover.
        """
        problems = []
        try:
            enis = self.ec2.describe_network_interfaces(
                Filters=[
                    {
                        "Name": "description",
                        "Values": [f"AWS Lambda VPC ENI-{self.name}*"],
                    }
                ]
            ).get("NetworkInterfaces", [])
        except ClientError as e:
            return [f"listing the probe's network interfaces: {e}"]
        for eni in enis:
            eni_id = eni["NetworkInterfaceId"]
            if eni.get("Status") != "available":
                print(
                    f"   Note: network interface {eni_id} named after the probe is "
                    f"{eni.get('Status')}; left for Lambda, which shares it"
                )
                continue
            try:
                self.ec2.delete_network_interface(NetworkInterfaceId=eni_id)
            except ClientError as e:
                problems.append(f"network interface {eni_id}: {e}")
        return problems


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def run(stack_name, session=None, probe_factory=Probe):
    """Exercise the deployed Jobs API from its VPC; return a validator result."""
    session = session or boto3.session.Session()
    region = session.region_name
    identity = session.client("sts", config=THROTTLE_RETRY_CONFIG).get_caller_identity()
    account_id = identity["Account"]
    partition = identity["Arn"].split(":")[1]
    wiring = stack_wiring(
        session.client("cloudformation", config=THROTTLE_RETRY_CONFIG), stack_name
    )
    base_url, headers = target(
        session.client("ec2", config=THROTTLE_RETRY_CONFIG),
        wiring["endpoint"],
        wiring["vpce_id"],
    )
    token = mint_token(
        session.client("cognito-idp", config=THROTTLE_RETRY_CONFIG),
        wiring["user_pool_id"],
        wiring["client_id"],
        region,
        partition,
    )

    probe = probe_factory(session, stack_name, wiring)
    unknown_job_id = str(uuid.uuid4())
    first, second, error = [], [], None
    try:
        print(f"   Creating probe Lambda {probe.name} in {wiring['subnet_ids']}...")
        probe.create()
        event = {"base_url": base_url, "headers": headers, "token": token}
        first = probe.invoke({**event, "requests": first_requests(unknown_job_id)})
        job_id = created_job_id(
            next((r for r in first if r.get("name") == "create job"), None)
        )
        if job_id:
            second = probe.invoke({**event, "requests": second_requests(job_id)})
    except Exception as e:  # noqa: BLE001 - reported as the result, after teardown
        error = f"{type(e).__name__}: {e}"
    finally:
        leftovers = probe.delete()

    results = evaluate(first, second, unknown_job_id, account_id) if not error else []
    for name, problem in results:
        print(
            f"   {'PASS' if problem is None else 'FAIL'}  {name}"
            + (f": {problem}" if problem else "")
        )
    passed = sum(1 for _, problem in results if problem is None)
    summary = f"{passed}/{len(results)} PASS"
    failures = [f"{name}: {problem}" for name, problem in results if problem]
    if error:
        failures.insert(0, f"the probe did not run: {error}")
    if leftovers:
        failures.append("probe teardown left " + "; ".join(leftovers))
    return {
        "success": not failures,
        "jobs_api_checks": summary if results else "not run",
        "checks": [{"name": n, "error": p} for n, p in results],
        **({"error": " | ".join(failures)} if failures else {}),
    }
