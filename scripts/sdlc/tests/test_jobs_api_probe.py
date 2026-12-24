"""Offline tests for the Jobs API stack-test probe (scripts/sdlc/jobs_api_probe.py).

The probe's assertions are pure functions over the responses the in-VPC Lambda
returns, so they are tested here against the response shapes the handler in
src/lambda/api_handler/index.py produces, and against the shapes it produced
before its server errors carried a fixed message (which must fail). The
orchestration is tested with fake AWS clients: it must always delete what it
created, and report a teardown leftover as a failure.
"""

import io
import json
import zipfile
from pathlib import Path

import jobs_api_probe as jap
import jobs_api_probe_handler as handler_mod
import pytest

pytestmark = pytest.mark.unit

JOB_ID = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
UNKNOWN_ID = "0f0f0f0f-1111-2222-3333-444444444444"
REQUEST_ID = "9e8d7c6b-5a49-3827-1605-f4e3d2c1b0a9"
ACCOUNT = "123456789012"


def _resp(name, status, body):
    return {"name": name, "status": status, "body": json.dumps(body)}


def _good_first():
    return [
        _resp(
            "create job",
            200,
            {
                "jobId": JOB_ID,
                "upload": {
                    "uploadUrl": "https://bucket.s3.amazonaws.com/",
                    "expiresInSeconds": 3600,
                    "requiredHeaders": {
                        "key": f"jobs/{JOB_ID}/{jap.PROBE_FILE_NAME}",
                        "Content-Type": "application/zip",
                        "policy": "eyJ...",
                        "x-amz-signature": "abc",
                    },
                },
            },
        ),
        _resp(
            "unknown job",
            404,
            {"statusCode": 404, "message": f"Job {UNKNOWN_ID} not found"},
        ),
        _resp("non-zip file", 400, {"statusCode": 400, "message": jap.NON_ZIP_MESSAGE}),
        _resp(
            "server error",
            500,
            {
                "statusCode": 500,
                "message": f"Internal server error (request id: {REQUEST_ID})",
            },
        ),
        _resp("no token", 401, {"message": "Unauthorized"}),
    ]


def _good_second():
    return [
        _resp(
            "get job",
            200,
            {
                "jobId": JOB_ID,
                "status": "PENDING_UPLOAD",
                "timestamps": {"createdAt": "x", "updatedAt": "x"},
                "files": {},
            },
        )
    ]


def _failures(first, second):
    return {
        name: err
        for name, err in jap.evaluate(first, second, UNKNOWN_ID, ACCOUNT)
        if err
    }


def _replace(responses, name, response):
    return [response if r["name"] == name else r for r in responses]


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


def test_first_requests_cover_every_check_but_the_get():
    names = [r["name"] for r in jap.first_requests(UNKNOWN_ID)]
    assert names == [
        "create job",
        "unknown job",
        "non-zip file",
        "server error",
        "no token",
    ]
    by_name = {r["name"]: r for r in jap.first_requests(UNKNOWN_ID)}
    assert by_name["no token"]["auth"] is False
    assert by_name["unknown job"]["path"] == f"/jobs/{UNKNOWN_ID}"


def test_the_server_error_request_exceeds_the_dynamodb_item_limit():
    """The 500 is a real failed PutItem only if the record is over 400 KB."""
    body = next(
        r["body"] for r in jap.first_requests(UNKNOWN_ID) if r["name"] == "server error"
    )
    source = json.loads(body)["metadata"]["source"]
    assert len(source.encode()) > 400 * 1024
    assert json.loads(body)["fileName"].endswith(".zip")


# --------------------------------------------------------------------------- #
# Assertions
# --------------------------------------------------------------------------- #


def test_the_documented_answers_pass():
    assert _failures(_good_first(), _good_second()) == {}


def test_a_server_error_carrying_the_underlying_message_fails():
    """The shape the handler returned before its 500s became a fixed message."""
    first = _replace(
        _good_first(),
        "server error",
        _resp(
            "server error",
            500,
            {
                "statusCode": 500,
                "message": "Put item failed: Item size has exceeded the maximum "
                "allowed size",
            },
        ),
    )
    failures = _failures(first, _good_second())
    assert set(failures) == {"server error"}
    assert "fixed" in failures["server error"]


def test_a_server_error_with_no_request_id_fails():
    first = _replace(
        _good_first(),
        "server error",
        _resp(
            "server error", 500, {"statusCode": 500, "message": "Internal server error"}
        ),
    )
    assert set(_failures(first, _good_second())) == {"server error"}


def test_api_gateways_502_is_not_the_handlers_500():
    first = _replace(
        _good_first(),
        "server error",
        _resp("server error", 502, {"message": "Internal server error"}),
    )
    assert set(_failures(first, _good_second())) == {"server error"}


@pytest.mark.parametrize(
    "leaked",
    [
        "arn:aws:dynamodb:us-east-1:123456789012:table/idp-x",
        f"account {ACCOUNT}",
    ],
)
def test_an_error_body_naming_an_arn_or_the_account_fails(leaked):
    first = _replace(
        _good_first(),
        "unknown job",
        _resp("unknown job", 404, {"statusCode": 404, "message": leaked}),
    )
    assert "unknown job" in _failures(first, _good_second())


def test_a_wrong_status_for_unknown_job_fails():
    first = _replace(
        _good_first(),
        "unknown job",
        _resp("unknown job", 403, {"message": "Forbidden"}),
    )
    assert "unknown job" in _failures(first, _good_second())


def test_the_non_zip_message_must_be_the_handlers_own():
    first = _replace(
        _good_first(),
        "non-zip file",
        _resp(
            "non-zip file",
            400,
            {
                "statusCode": 400,
                "message": "The request could not be processed (request id: x)",
            },
        ),
    )
    assert "non-zip file" in _failures(first, _good_second())


def test_an_unauthenticated_call_must_be_refused():
    first = _replace(
        _good_first(), "no token", _resp("no token", 404, {"statusCode": 404})
    )
    assert "no token" in _failures(first, _good_second())


def test_a_create_whose_upload_key_is_elsewhere_fails():
    good = json.loads(_good_first()[0]["body"])
    good["upload"]["requiredHeaders"]["key"] = f"other/{JOB_ID}/x.zip"
    first = _replace(_good_first(), "create job", _resp("create job", 200, good))
    assert "create job" in _failures(first, _good_second())


def test_a_get_that_is_not_pending_upload_fails():
    second = [_resp("get job", 404, {"statusCode": 404, "message": "nope"})]
    assert "get job" in _failures(_good_first(), second)


def test_a_failed_create_reports_the_get_as_not_run():
    first = _replace(
        _good_first(),
        "create job",
        _resp("create job", 500, {"message": "Internal server error"}),
    )
    failures = _failures(first, [])
    assert "create job" in failures
    assert failures["get job"].startswith("not run")


def test_a_transport_error_fails_the_check():
    first = _replace(
        _good_first(),
        "no token",
        {"name": "no token", "status": None, "body": "", "transport_error": "URLError"},
    )
    assert "URLError" in _failures(first, _good_second())["no token"]


# --------------------------------------------------------------------------- #
# Reaching the API from the VPC
# --------------------------------------------------------------------------- #


class _FakeEc2:
    def __init__(self, private_dns=True, enis=None):
        self.private_dns = private_dns
        self.enis = enis or []
        self.deleted = []

    def describe_vpc_endpoints(self, VpcEndpointIds):
        return {
            "VpcEndpoints": [
                {
                    "PrivateDnsEnabled": self.private_dns,
                    "DnsEntries": [
                        {"DnsName": "vpce-1-a.execute-api.us-east-1.vpce.amazonaws.com"}
                    ],
                }
            ]
        }

    def describe_network_interfaces(self, Filters):
        return {"NetworkInterfaces": self.enis}

    def delete_network_interface(self, NetworkInterfaceId):
        self.deleted.append(NetworkInterfaceId)


ENDPOINT = "https://abc123.execute-api.us-east-1.amazonaws.com/beta"


def test_target_uses_the_api_hostname_with_private_dns():
    assert jap.target(_FakeEc2(True), ENDPOINT, "vpce-1") == (ENDPOINT, {})


def test_target_names_the_api_in_a_header_without_private_dns():
    url, headers = jap.target(_FakeEc2(False), ENDPOINT, "vpce-1")
    assert url == "https://vpce-1-a.execute-api.us-east-1.vpce.amazonaws.com/beta"
    assert headers == {"x-apigw-api-id": "abc123"}


class _FakeCfn:
    def __init__(self, outputs, params):
        self.outputs, self.params = outputs, params

    def describe_stacks(self, StackName):
        return {
            "Stacks": [
                {
                    "Outputs": [
                        {"OutputKey": k, "OutputValue": v}
                        for k, v in self.outputs.items()
                    ],
                    "Parameters": [
                        {"ParameterKey": k, "ParameterValue": v}
                        for k, v in self.params.items()
                    ],
                }
            ]
        }

    def describe_stack_resource(self, StackName, LogicalResourceId):
        assert LogicalResourceId == "ApiUserPool"
        return {"StackResourceDetail": {"PhysicalResourceId": "us-east-1_pool"}}


_PARAMS = {
    "PrivateSubnetIds": "subnet-a, subnet-b",
    "LambdaSubnetIds": "",
    "LambdaSecurityGroupId": "sg-1",
    "ApiGatewayVpcEndpointId": "vpce-1",
    "PermissionsBoundaryArn": "",
}


def test_stack_wiring_reads_outputs_and_parameters():
    cfn = _FakeCfn({"ApiGatewayEndpoint": ENDPOINT, "ApiClientId": "client"}, _PARAMS)
    wiring = jap.stack_wiring(cfn, "idp-s")
    assert wiring["subnet_ids"] == ["subnet-a", "subnet-b"]
    assert wiring["security_group_id"] == "sg-1"
    assert wiring["user_pool_id"] == "us-east-1_pool"
    assert wiring["boundary_arn"] == ""


def test_stack_wiring_refuses_a_stack_without_the_jobs_api():
    cfn = _FakeCfn({}, _PARAMS)
    with pytest.raises(RuntimeError, match="endpoint"):
        jap.stack_wiring(cfn, "idp-s")


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


class _FakeProbe:
    instances = []

    def __init__(self, session, stack_name, wiring, fail_create=False, leftovers=()):
        self.name = "idp-jobsprobe-test"
        self.fail_create = fail_create
        self.leftovers = list(leftovers)
        self.events = []
        self.deleted = False
        _FakeProbe.instances.append(self)

    def create(self):
        if self.fail_create:
            raise RuntimeError("CreateFunction denied")

    def invoke(self, event):
        self.events.append(event)
        names = [r["name"] for r in event["requests"]]
        if names == ["get job"]:
            return _good_second()
        first = _good_first()
        unknown = event["requests"][1]["path"].rsplit("/", 1)[-1]
        return _replace(
            first,
            "unknown job",
            _resp(
                "unknown job",
                404,
                {"statusCode": 404, "message": f"Job {unknown} not found"},
            ),
        )

    def delete(self):
        self.deleted = True
        return self.leftovers


class _FakeSession:
    region_name = "us-east-1"

    def client(self, name, **kwargs):
        if name == "sts":
            return type(
                "S",
                (),
                {
                    "get_caller_identity": lambda self: {
                        "Account": ACCOUNT,
                        "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/r/s",
                    }
                },
            )()
        if name == "cloudformation":
            return _FakeCfn(
                {"ApiGatewayEndpoint": ENDPOINT, "ApiClientId": "client"}, _PARAMS
            )
        if name == "ec2":
            return _FakeEc2(True)
        return object()


@pytest.fixture
def no_token(monkeypatch):
    monkeypatch.setattr(jap, "mint_token", lambda *a, **k: "tok")
    _FakeProbe.instances.clear()


def test_run_passes_and_tears_down(no_token):
    res = jap.run("idp-s", session=_FakeSession(), probe_factory=_FakeProbe)
    assert res["success"] is True, res
    assert res["jobs_api_checks"] == "6/6 PASS"
    probe = _FakeProbe.instances[0]
    assert probe.deleted
    assert probe.events[0]["token"] == "tok"
    assert probe.events[1]["requests"] == jap.second_requests(JOB_ID)


def test_run_tears_down_when_create_fails(no_token):
    def factory(*a):
        return _FakeProbe(*a, fail_create=True)

    res = jap.run("idp-s", session=_FakeSession(), probe_factory=factory)
    assert res["success"] is False
    assert "did not run" in res["error"]
    assert _FakeProbe.instances[0].deleted


def test_run_fails_on_a_teardown_leftover(no_token):
    def factory(*a):
        return _FakeProbe(*a, leftovers=["IAM role idp-jobsprobe-test: denied"])

    res = jap.run("idp-s", session=_FakeSession(), probe_factory=factory)
    assert res["success"] is False
    assert "teardown left" in res["error"]
    assert res["jobs_api_checks"] == "6/6 PASS"


def test_sweep_deletes_available_enis_and_leaves_in_use_ones():
    probe = jap.Probe.__new__(jap.Probe)
    probe.name = "idp-jobsprobe-x"
    probe.ec2 = _FakeEc2(
        enis=[
            {"NetworkInterfaceId": "eni-1", "Status": "available"},
            {"NetworkInterfaceId": "eni-2", "Status": "in-use"},
        ]
    )
    problems = probe.sweep_enis()
    assert probe.ec2.deleted == ["eni-1"]
    # An in-use interface may be the one the stack's own functions share.
    assert problems == []


# --------------------------------------------------------------------------- #
# The in-VPC handler
# --------------------------------------------------------------------------- #


def test_the_deployed_zip_is_the_handler_file():
    with zipfile.ZipFile(io.BytesIO(jap._zip_handler())) as zf:
        assert zf.namelist() == ["index.py"]
        source = zf.read("index.py").decode()
    assert "def handler(event, context)" in source


class _FakeHttpResponse:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_handler_relays_status_and_body_and_omits_the_token_when_asked(monkeypatch):
    sent = []

    def fake_urlopen(req, timeout):
        sent.append(req)
        if req.get_method() == "GET":
            raise handler_mod.urllib.error.HTTPError(
                req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"message":"x"}')
            )
        return _FakeHttpResponse(200, b'{"jobId":"j"}')

    monkeypatch.setattr(handler_mod.urllib.request, "urlopen", fake_urlopen)
    out = handler_mod.handler(
        {
            "base_url": "https://api.example/beta/",
            "token": "tok",
            "headers": {"x-apigw-api-id": "abc"},
            "requests": [
                {"name": "a", "method": "POST", "path": "/jobs", "body": "{}"},
                {"name": "b", "method": "GET", "path": "/jobs/1", "auth": False},
            ],
        },
        None,
    )
    assert out["responses"] == [
        {"name": "a", "status": 200, "body": '{"jobId":"j"}'},
        {"name": "b", "status": 401, "body": '{"message":"x"}'},
    ]
    assert sent[0].full_url == "https://api.example/beta/jobs"
    assert sent[0].get_header("Authorization") == "Bearer tok"
    assert sent[0].get_header("X-apigw-api-id") == "abc"
    assert sent[1].get_header("Authorization") is None


def test_handler_reports_a_transport_error(monkeypatch):
    def fake_urlopen(req, timeout):
        raise OSError("no route")

    monkeypatch.setattr(handler_mod.urllib.request, "urlopen", fake_urlopen)
    out = handler_mod.handler(
        {
            "base_url": "https://x",
            "requests": [{"name": "a", "method": "GET", "path": "/"}],
        },
        None,
    )
    assert out["responses"][0]["status"] is None
    assert "no route" in out["responses"][0]["transport_error"]


class _Waiter:
    def wait(self, **kwargs):
        return None


class _FakeIam:
    def __init__(self):
        self.calls = []

    def create_role(self, **kwargs):
        self.calls.append(("create_role", kwargs))
        return {"Role": {"Arn": f"arn:aws:iam::{ACCOUNT}:role/{kwargs['RoleName']}"}}

    def put_role_policy(self, **kwargs):
        self.calls.append(("put_role_policy", kwargs))

    def delete_role_policy(self, **kwargs):
        self.calls.append(("delete_role_policy", kwargs))

    def delete_role(self, **kwargs):
        self.calls.append(("delete_role", kwargs))


class _FakeLambda:
    def __init__(self, propagation_failures=1):
        self.propagation_failures = propagation_failures
        self.calls = []

    def create_function(self, **kwargs):
        from botocore.exceptions import ClientError

        self.calls.append(("create_function", kwargs))
        if self.propagation_failures:
            self.propagation_failures -= 1
            raise ClientError(
                {
                    "Error": {
                        "Code": "InvalidParameterValueException",
                        "Message": "The role defined for the function cannot be "
                        "assumed by Lambda.",
                    }
                },
                "CreateFunction",
            )

    def update_function_configuration(self, **kwargs):
        self.calls.append(("update_function_configuration", kwargs))

    def delete_function(self, **kwargs):
        self.calls.append(("delete_function", kwargs))

    def get_waiter(self, name):
        return _Waiter()


class _ClientSession:
    def __init__(self):
        self.clients = {"iam": _FakeIam(), "lambda": _FakeLambda(), "ec2": _FakeEc2()}

    def client(self, name, **kwargs):
        return self.clients[name]


def test_probe_lifecycle_uses_the_boundary_retries_propagation_and_cleans_up(
    monkeypatch,
):
    monkeypatch.setattr(jap.time, "sleep", lambda s: None)
    session = _ClientSession()
    wiring = {
        "subnet_ids": ["subnet-a"],
        "security_group_id": "sg-1",
        "boundary_arn": f"arn:aws:iam::{ACCOUNT}:policy/idp-boundary",
    }
    probe = jap.Probe(session, "idp-s", wiring, name="idp-jobsprobe-t")
    probe.create()
    iam, lam = session.clients["iam"], session.clients["lambda"]
    role = dict(iam.calls)["create_role"]
    assert role["PermissionsBoundary"] == wiring["boundary_arn"]
    policy = json.loads(dict(iam.calls)["put_role_policy"]["PolicyDocument"])
    actions = policy["Statement"][0]["Action"]
    assert all(a.startswith("ec2:") for a in actions)
    creates = [c for c in lam.calls if c[0] == "create_function"]
    assert len(creates) == 2  # one refusal while the role propagated, then success
    assert creates[-1][1]["VpcConfig"] == {
        "SubnetIds": ["subnet-a"],
        "SecurityGroupIds": ["sg-1"],
    }

    assert probe.delete() == []
    names = [c[0] for c in lam.calls]
    # Detached from the VPC before it is deleted, and the role goes last.
    assert names[-2:] == ["update_function_configuration", "delete_function"]
    assert [c[0] for c in iam.calls][-2:] == ["delete_role_policy", "delete_role"]


class _RecordingSession:
    """Records how each client is built; one fake object per client built."""

    def __init__(self):
        self.built = []

    def client(self, name, **kwargs):
        fake = type(f"_Fake_{name}", (), {})()
        self.built.append((name, kwargs, fake))
        return fake


def _retries(kwargs):
    config = kwargs.get("config")
    return dict(config.retries) if config is not None else {}


def test_control_plane_clients_ride_out_a_throttle_and_the_invoke_is_never_retried():
    """The account is shared with the primary suite and the other probes, and its
    Lambda and IAM control-plane rates are account-wide: a single-attempt
    create_function failed a weekly run with TooManyRequestsException before the
    probe sent a request. The control-plane clients retry adaptively; the invoke,
    which carries the probe's requests, keeps one attempt so they are never sent
    twice."""
    session = _RecordingSession()
    probe = jap.Probe(session, "idp-s", {}, name="idp-jobsprobe-t")
    by_object = {id(fake): (name, kwargs) for name, kwargs, fake in session.built}

    for attr in ("iam", "lam"):
        name, kwargs = by_object[id(getattr(probe, attr))]
        retries = _retries(kwargs)
        assert retries.get("mode") == "adaptive", (attr, retries)
        assert retries.get("max_attempts", 0) >= 10, (attr, retries)

    name, kwargs = by_object[id(probe.lam_invoke)]
    assert name == "lambda"
    assert _retries(kwargs) == {"total_max_attempts": 1}
    assert probe.lam_invoke is not probe.lam


def test_the_probe_invokes_through_the_single_attempt_client():
    calls = []

    class _Invoker:
        def invoke(self, **kwargs):
            calls.append(kwargs["FunctionName"])
            return {"Payload": io.BytesIO(b'{"responses": []}')}

    probe = jap.Probe(_RecordingSession(), "idp-s", {}, name="idp-jobsprobe-t")
    probe.lam_invoke = _Invoker()
    assert probe.invoke({}) == []
    assert calls == ["idp-jobsprobe-t"]


class _InvokeOnly:
    """The single-attempt client: anything but invoke is a control-plane call on it."""

    def __init__(self):
        self.calls = []

    def invoke(self, **kwargs):
        self.calls.append(kwargs["FunctionName"])
        return {"Payload": io.BytesIO(b'{"responses": []}')}


class _TwoLambdaSession:
    """Separate fakes for the retrying and the single-attempt Lambda clients."""

    def __init__(self, control=None):
        self.control = control or _FakeLambda(propagation_failures=0)
        self.invoker = _InvokeOnly()
        self.clients = {"iam": _FakeIam(), "ec2": _FakeEc2()}

    def client(self, name, **kwargs):
        if name != "lambda":
            return self.clients[name]
        single = _retries(kwargs) == {"total_max_attempts": 1}
        return self.invoker if single else self.control


def test_every_control_plane_call_goes_through_the_retrying_client(monkeypatch):
    """The incident's shape: a control-plane call on the single-attempt client fails
    on the first throttle. The single-attempt fake has only invoke, so create, wait,
    detach or delete routed to it raises here."""
    monkeypatch.setattr(jap.time, "sleep", lambda s: None)
    session = _TwoLambdaSession()
    probe = jap.Probe(session, "idp-s", {"subnet_ids": ["s"], "security_group_id": "g"})
    probe.create()
    probe.invoke({})
    assert probe.delete() == []
    assert [c[0] for c in session.control.calls] == [
        "create_function",
        "update_function_configuration",
        "delete_function",
    ]
    assert session.invoker.calls == [probe.name]


def test_a_create_that_landed_before_its_retry_is_still_torn_down(monkeypatch):
    """With retries, CreateFunction can succeed, lose its response, and meet its own
    function on the retry (ResourceConflictException). The function exists, so the
    probe goes on and its teardown deletes it. The fake conflicts on every call,
    because the probe makes only the one."""
    from botocore.exceptions import ClientError

    class _AlwaysConflicts(_FakeLambda):
        def create_function(self, **kwargs):
            self.calls.append(("create_function", kwargs))
            raise ClientError(
                {"Error": {"Code": "ResourceConflictException", "Message": "exists"}},
                "CreateFunction",
            )

    monkeypatch.setattr(jap.time, "sleep", lambda s: None)
    session = _TwoLambdaSession(control=_AlwaysConflicts(propagation_failures=0))
    probe = jap.Probe(session, "idp-s", {"subnet_ids": ["s"], "security_group_id": "g"})
    probe.create()
    assert probe.function_created
    assert probe.delete() == []
    assert [c[0] for c in session.control.calls][-1] == "delete_function"


def test_a_role_create_that_landed_before_its_retry_is_still_used_and_torn_down(
    monkeypatch,
):
    """With retries, CreateRole can succeed, lose its response, and meet its own role
    on the retry (EntityAlreadyExists). The name is this probe's own, so the probe
    reads the role back, goes on, and deletes it at teardown."""
    from botocore.exceptions import ClientError

    class _ExistsOnce(_FakeIam):
        def create_role(self, **kwargs):
            self.calls.append(("create_role", kwargs))
            raise ClientError(
                {"Error": {"Code": "EntityAlreadyExists", "Message": "exists"}},
                "CreateRole",
            )

        def get_role(self, **kwargs):
            self.calls.append(("get_role", kwargs))
            return {
                "Role": {"Arn": f"arn:aws:iam::{ACCOUNT}:role/{kwargs['RoleName']}"}
            }

    monkeypatch.setattr(jap.time, "sleep", lambda s: None)
    session = _TwoLambdaSession()
    session.clients["iam"] = _ExistsOnce()
    probe = jap.Probe(session, "idp-s", {"subnet_ids": ["s"], "security_group_id": "g"})
    probe.create()
    assert probe.role_created
    created = [c for c in session.control.calls if c[0] == "create_function"]
    assert created[-1][1]["Role"].endswith(f":role/{probe.name}")
    assert probe.delete() == []
    assert [c[0] for c in session.clients["iam"].calls][-1] == "delete_role"


def _attempts_for_one_throttled_call(config, monkeypatch):
    """How many HTTP attempts botocore makes under `config` for a call every
    attempt of which is throttled. Answered locally, so nothing leaves the host."""
    import time

    import botocore.session
    from botocore.awsrequest import AWSResponse

    class _Raw:
        def stream(self, **_kwargs):
            yield b'{"__type":"ThrottlingException","message":"Rate exceeded"}'

    sent = []

    def throttle(request, **_kwargs):
        sent.append(request.url)
        return AWSResponse(
            request.url, 400, {"x-amzn-ErrorType": "ThrottlingException"}, _Raw()
        )

    import botocore.retries.bucket

    # Neither the backoff nor the adaptive mode's client-side rate limiter is
    # under test, only the count, so neither waits.
    monkeypatch.setattr(time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        botocore.retries.bucket.TokenBucket, "acquire", lambda *_a, **_k: True
    )
    client = botocore.session.get_session().create_client(
        "logs",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="fake-secret-key-EXAMPLE",
        config=config,
    )
    client.meta.events.register("before-send", throttle)
    with pytest.raises(Exception, match="Throttling"):
        client.describe_log_groups()
    return len(sent)


def test_the_retry_comment_counts_the_attempts_botocore_makes(monkeypatch):
    """The comment on THROTTLE_RETRY_CONFIG says ten retries, eleven attempts
    (#2788): `max_attempts` in a Config's `retries` counts retries, not attempts."""
    assert (
        _attempts_for_one_throttled_call(jap.THROTTLE_RETRY_CONFIG, monkeypatch) == 11
    )
    source = Path(jap.__file__).read_text(encoding="utf-8")
    assert "ten retries (eleven attempts)" in " ".join(source.replace("#:", "").split())
