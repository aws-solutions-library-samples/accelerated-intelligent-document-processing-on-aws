# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``client.batch.process_test_set``: starting a test run of a stored test set.

It invokes two Lambda functions the stack's API-resolver nested stack owns, the
test-set resolver (optional, so every failure of it is reported and not raised) and
the test runner (required), then lists the test set's input files as the run's
document ids. ``idp-cli process --test-set`` prints what it reports through
``progress``; ``lib/idp_cli_pkg/tests/test_test_set_start_output.py`` holds that
output.

**The Lambda payload is the contract with the deployed backend**: a renamed key, a
string where an integer belongs or an omitted field is not a crash, it is a run that
quietly ignores the parameter it was given. So payloads are asserted as parsed JSON,
whole, including which optional fields are absent.

The Lambda client is a hand-written fake, because ``moto`` cannot run a function
without a container, and the CloudFormation client is a fake standing for a stack
``IDP`` whose API-resolver nested stack owns the function names a test gives it; the
real ``api_resolver_function`` reads it. The fake Lambda client refuses
``get_paginator``, so a lookup that lists the account's functions fails (#2894). S3 is
a real ``moto`` bucket, including the listing past one page, where ``moto`` truncates at
1000 keys and returns a continuation token exactly as S3 does.
"""

import io
import json
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from idp_sdk import TEST_SET_PROGRESS_EVENTS, IDPClient
from idp_sdk.exceptions import IDPProcessingError, IDPResourceNotFoundError

STACK = "IDP"
BUCKET = "idp-test-set-bucket"
RESOLVER = "IDP-APIRESOLVERSTACK-1A2B-TestSetResolverFunction-xyz"
RUNNER = "IDP-APIRESOLVERSTACK-1A2B-TestRunnerFunction-xyz"
NESTED = (
    "arn:aws:cloudformation:us-east-1:123456789012:stack/"
    "IDP-APIRESOLVERSTACK-1A2B/11111111-2222-3333-4444-555555555555"
)


def client_error(code, message, operation="DescribeStackResource"):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


class FakeCloudFormation:
    """``DescribeStackResource`` for a stack and its API-resolver nested stack."""

    def __init__(self, names, error=None, stack=STACK):
        self.names = names
        self.error = error
        self.stack = stack
        self.calls = []

    def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
        self.calls.append((StackName, LogicalResourceId))
        if self.error is not None:
            raise self.error
        if StackName == self.stack and LogicalResourceId == "APIRESOLVERSTACK":
            return {"StackResourceDetail": {"PhysicalResourceId": NESTED}}
        if StackName == NESTED:
            for name in self.names:
                if f"-{LogicalResourceId}-" in name:
                    return {"StackResourceDetail": {"PhysicalResourceId": name}}
        raise client_error("ValidationError", f"{LogicalResourceId} does not exist")


def response(payload, status=200, function_error=None):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    out = {"StatusCode": status, "Payload": io.BytesIO(body)}
    if function_error:
        out["FunctionError"] = function_error
    return out


class FakeLambda:
    """Records each invocation; answers the resolver and the runner separately."""

    def __init__(self, resolver=None, runner=None):
        self.resolver = resolver
        self.runner = runner
        self.invocations = []

    def get_paginator(self, operation_name):
        raise AssertionError(f"get_paginator({operation_name!r}) lists the account")

    def invoke(self, FunctionName, Payload):  # noqa: N803
        self.invocations.append((FunctionName, json.loads(Payload)))
        if "TestSetResolverFunction" in FunctionName:
            if isinstance(self.resolver, Exception):
                raise self.resolver
            return self.resolver or response({"testSets": []})
        return self.runner or response({"testRunId": "run-1", "filesCount": 2})

    def payload_for(self, function_name):
        return next(p for name, p in self.invocations if name == function_name)


@pytest.fixture
def aws():
    """A moto S3 bucket and a factory that installs the fake Lambda and CFN clients."""
    with mock_aws():
        real_client = boto3.client
        s3 = real_client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        state = {}

        def client(service_name, *args, **kwargs):
            if service_name == "lambda":
                return state["lambda"]
            if service_name == "cloudformation":
                return state["cfn"]
            return real_client(service_name, *args, **kwargs)

        def install(functions=(RESOLVER, RUNNER), cfn=None, **lambda_kwargs):
            state["lambda"] = FakeLambda(**lambda_kwargs)
            state["cfn"] = cfn or FakeCloudFormation(list(functions))
            return state["lambda"]

        install()
        with patch("boto3.client", side_effect=client):
            state["s3"] = s3
            state["install"] = install
            yield state


def put_inputs(s3, *names):
    for name in names:
        s3.put_object(Bucket=BUCKET, Key=f"set1/input/{name}", Body=b"%PDF")


def start(resources=None, stack=STACK, **kwargs):
    """``process_test_set("set1", **kwargs)`` on a client for ``stack``; events too."""
    events = []
    client = IDPClient(stack_name=stack, region="us-east-1")
    with patch.object(
        IDPClient,
        "_get_stack_resources",
        return_value=resources if resources is not None else {"TestSetBucket": BUCKET},
    ):
        result = client.batch.process_test_set(
            "set1", progress=lambda e, d: events.append((e, d)), **kwargs
        )
    return result, events


# ------------------------------------------------------------------ the runner payload


@pytest.mark.unit
def test_only_the_test_set_id_is_sent_when_nothing_else_is_given(aws):
    fake = aws["install"]()
    put_inputs(aws["s3"], "a.pdf", "b.pdf")

    result, _ = start()

    assert fake.payload_for(RUNNER) == {"arguments": {"input": {"testSetId": "set1"}}}
    assert result.batch_id == "run-1"
    assert result.documents_queued == 2
    assert sorted(result.document_ids) == ["run-1/a.pdf", "run-1/b.pdf"]
    assert result.source == "test-set:set1"


@pytest.mark.unit
def test_every_optional_field_reaches_the_payload_and_the_revision_is_an_int(aws):
    fake = aws["install"]()

    start(
        context="quarterly regression",
        number_of_files=2,
        config_version="v3",
        config_revision="7",
    )

    sent = fake.payload_for(RUNNER)["arguments"]["input"]
    assert sent == {
        "testSetId": "set1",
        "context": "quarterly regression",
        "numberOfFiles": 2,
        "configVersion": "v3",
        "configRevision": 7,
    }
    assert isinstance(sent["configRevision"], int)


@pytest.mark.unit
def test_config_profile_is_an_alias_of_config_version(aws):
    fake = aws["install"]()
    start(config_profile="tuned")
    assert fake.payload_for(RUNNER)["arguments"]["input"]["configVersion"] == "tuned"


@pytest.mark.unit
def test_revision_zero_and_zero_files_are_sent_and_empty_strings_are_not(aws):
    """Revision 0 and a limit of 0 are values; an empty version or context is not."""
    fake = aws["install"]()

    _, events = start(
        context="", config_version="", config_revision=0, number_of_files=0
    )

    assert fake.payload_for(RUNNER)["arguments"]["input"] == {
        "testSetId": "set1",
        "numberOfFiles": 0,
        "configRevision": 0,
    }
    assert ("run_starting", {"test_set": "set1", "number_of_files": 0}) in events


@pytest.mark.unit
@pytest.mark.parametrize(
    ("stored", "warned"),
    [(False, True), (True, False), (None, False)],
    ids=["no-stored-labels", "stored-labels", "unknown"],
)
def test_a_pinned_version_is_sent_and_one_with_no_stored_labels_is_reported(
    aws, stored, warned
):
    """``testSetVersion`` is the field the web UI's ``startTestRun`` sends (#2951).
    A version with no stored labels is scored against the current labels while the
    run records the version, so it is reported before the run starts, as the web
    UI's run form says it; an answer that does not say leaves the run unreported."""
    fake = aws["install"]()
    versions = [] if stored is None else [{"version": 3, "hasStoredLabels": stored}]
    original = fake.invoke

    def invoke(FunctionName, Payload):  # noqa: N803 - boto3 parameter name
        if json.loads(Payload).get("info", {}).get("fieldName") == "getTestSetVersions":
            fake.invocations.append((FunctionName, json.loads(Payload)))
            return response(versions)
        return original(FunctionName=FunctionName, Payload=Payload)

    fake.invoke = invoke
    put_inputs(aws["s3"], "a.pdf")

    _, events = start(test_set_version=3)

    assert fake.payload_for(RUNNER)["arguments"]["input"] == {
        "testSetId": "set1",
        "testSetVersion": 3,
    }
    asked = [p["info"]["fieldName"] for name, p in fake.invocations if name == RESOLVER]
    assert asked == ["getTestSets", "getTestSetVersions"]
    reported = [d for e, d in events if e == "no_stored_labels"]
    assert bool(reported) is warned
    if warned:
        assert set(reported[0]) == set(TEST_SET_PROGRESS_EVENTS["no_stored_labels"])
        assert reported[0]["test_set_version"] == 3
        names = [e for e, _ in events]
        assert names.index("no_stored_labels") < names.index("run_starting")


@pytest.mark.unit
def test_a_failed_resolver_lookup_leaves_the_pinned_run_unwarned_and_started(aws):
    """The stored-labels probe is advisory: when the resolver cannot be looked up
    the run still starts, pinned, and nothing claims the version has no labels."""

    class ResolverLookupFails(FakeCloudFormation):
        def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
            if LogicalResourceId == "TestSetResolverFunction":
                raise client_error("Throttling", "Rate exceeded")
            return super().describe_stack_resource(StackName, LogicalResourceId)

    fake = aws["install"](cfn=ResolverLookupFails([RESOLVER, RUNNER]))
    put_inputs(aws["s3"], "a.pdf")

    result, events = start(test_set_version=3)

    assert result.batch_id == "run-1"
    assert fake.payload_for(RUNNER)["arguments"]["input"]["testSetVersion"] == 3
    assert [name for name, _ in fake.invocations] == [RUNNER]
    assert "no_stored_labels" not in [e for e, _ in events]


@pytest.mark.unit
@pytest.mark.parametrize("value", [0, True, "3"])
def test_a_version_that_cannot_exist_is_refused_before_any_call(aws, value):
    from idp_sdk.exceptions import IDPConfigurationError

    fake = aws["install"]()
    with pytest.raises(IDPConfigurationError, match="positive integer"):
        start(test_set_version=value)
    assert fake.invocations == []


# -------------------------------------------------------------- finding the functions


@pytest.mark.unit
def test_both_functions_are_read_from_the_stacks_nested_stack(aws):
    cfn = FakeCloudFormation([RESOLVER, RUNNER])
    fake = aws["install"](cfn=cfn)

    start()

    assert cfn.calls == [
        (STACK, "APIRESOLVERSTACK"),
        (NESTED, "TestSetResolverFunction"),
        (STACK, "APIRESOLVERSTACK"),
        (NESTED, "TestRunnerFunction"),
    ]
    assert [name for name, _ in fake.invocations] == [RESOLVER, RUNNER]


@pytest.mark.unit
def test_a_stack_name_override_is_the_stack_the_functions_are_read_from(aws):
    cfn = FakeCloudFormation([RESOLVER, RUNNER], stack="OTHER")
    aws["install"](cfn=cfn)
    events = []
    client = IDPClient(stack_name=STACK, region="us-east-1")
    with patch.object(
        IDPClient, "_get_stack_resources", return_value={"TestSetBucket": BUCKET}
    ):
        client.batch.process_test_set(
            "set1", stack_name="OTHER", progress=lambda e, d: events.append(e)
        )
    assert {stack for stack, _ in cfn.calls} == {"OTHER", NESTED}


@pytest.mark.unit
def test_a_missing_runner_is_a_resource_not_found_error(aws):
    fake = aws["install"](functions=(RESOLVER,))

    with pytest.raises(
        IDPResourceNotFoundError, match="TestRunnerFunction not found for stack IDP"
    ):
        start()

    assert [name for name, _ in fake.invocations] == [RESOLVER]


@pytest.mark.unit
def test_a_failed_runner_lookup_is_raised_rather_than_reported_as_absence(aws):
    """ "TestRunnerFunction not found" would send the user looking for a function the
    stack has."""
    cfn = FakeCloudFormation(
        [RUNNER], error=client_error("AccessDenied", "not allowed")
    )
    fake = aws["install"](cfn=cfn)

    with pytest.raises(IDPProcessingError, match="not allowed"):
        start()

    assert fake.invocations == []


@pytest.mark.unit
def test_the_runner_is_not_confused_with_the_resolver(aws):
    fake = aws["install"](functions=(RESOLVER, RUNNER))
    start()
    assert fake.invocations[-1][0] == RUNNER


# ----------------------------------------------------------------- runner failures


@pytest.mark.unit
def test_a_function_error_payload_names_its_type_and_message(aws):
    aws["install"](
        runner=response(
            {
                "errorMessage": "Config version v9 does not exist",
                "errorType": "ValidationError",
            },
            function_error="Unhandled",
        )
    )

    with pytest.raises(IDPProcessingError) as caught:
        start()

    assert str(caught.value) == (
        "Test runner execution failed (ValidationError): "
        "Config version v9 does not exist"
    )


@pytest.mark.unit
def test_a_non_200_status_is_an_error(aws):
    aws["install"](runner=response({"ok": True}, status=429))
    with pytest.raises(
        IDPProcessingError, match="Test runner invocation failed with status 429"
    ):
        start()


@pytest.mark.unit
def test_an_unparseable_payload_is_a_processing_error(aws):
    """A gateway error page in place of JSON fails the call with the parser's message."""
    aws["install"](runner=response(b"<html>502 Bad Gateway</html>"))
    with pytest.raises(IDPProcessingError, match="Expecting value"):
        start()


@pytest.mark.unit
def test_an_empty_result_fails_naming_the_missing_run_id(aws):
    """DEFECT (pinned, not fixed): an empty ``{}`` result fails with ``'testRunId'``.

    The user is told an internal field is missing rather than that the run did not
    start; the verdict (no run is monitored) is right.
    """
    aws["install"](runner=response({}))
    with pytest.raises(IDPProcessingError, match="testRunId"):
        start()


@pytest.mark.unit
def test_the_function_error_header_on_its_own_is_not_read(aws):
    """DEFECT (pinned, not fixed): ``FunctionError`` is not consulted.

    For a handler that raised, it travels with an ``errorMessage`` the payload check
    catches; a handler returning an error shape of its own while Lambda flags the
    invocation is reported as a started run.
    """
    aws["install"](
        runner=response(
            {"testRunId": "run-3", "filesCount": 0, "error": "internal"},
            function_error="Unhandled",
        )
    )
    result, _ = start()
    assert result.batch_id == "run-3"


# --------------------------------------------------------------------- the resolver


@pytest.mark.unit
def test_the_resolver_is_sent_the_get_test_sets_event_and_reports_completion(aws):
    fake = aws["install"]()

    _, events = start()

    assert fake.payload_for(RESOLVER) == {
        "info": {"fieldName": "getTestSets"},
        "arguments": {},
    }
    assert [e for e, _ in events] == [
        "resolver_started",
        "resolver_completed",
        "run_starting",
        "run_started",
    ]


@pytest.mark.unit
def test_a_missing_resolver_is_reported_and_the_run_still_starts(aws):
    fake = aws["install"](functions=(RUNNER,))
    result, events = start()
    assert [name for name, _ in fake.invocations] == [RUNNER]
    assert events[0] == ("resolver_not_found", {})
    assert result.batch_id == "run-1"


@pytest.mark.unit
def test_a_failed_resolver_lookup_is_reported_and_the_run_still_starts(aws):
    """Throttling past the retries must not stop the run before the runner is reached.

    The lookups fail for the resolver only; the runner is found afterwards.
    """

    class FailsOnce(FakeCloudFormation):
        def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
            if not self.calls:
                self.calls.append((StackName, LogicalResourceId))
                raise client_error("Throttling", "Rate exceeded")
            return super().describe_stack_resource(StackName, LogicalResourceId)

    aws["install"](cfn=FailsOnce([RESOLVER, RUNNER]))
    result, events = start()
    assert events[0][0] == "resolver_lookup_failed"
    assert "Rate exceeded" in events[0][1]["error"]
    assert "resolver_started" not in [e for e, _ in events]
    assert result.batch_id == "run-1"


@pytest.mark.parametrize(
    "resolver, event, details",
    [
        (
            response({"errorMessage": "no dynamodb:Scan", "errorType": "AccessDenied"}),
            "resolver_failed",
            {"error_type": "AccessDenied", "error_message": "no dynamodb:Scan"},
        ),
        (
            response({"errorMessage": "boom"}),
            "resolver_failed",
            {"error_type": "Unknown", "error_message": "boom"},
        ),
        (response({}, status=502), "resolver_status", {"status_code": 502}),
        (response({}), "resolver_completed", {}),
    ],
)
@pytest.mark.unit
def test_each_resolver_outcome_is_reported_and_none_stops_the_run(
    aws, resolver, event, details
):
    aws["install"](resolver=resolver)
    result, events = start()
    assert events[:2] == [("resolver_started", {"test_set": "set1"}), (event, details)]
    assert result.batch_id == "run-1"


@pytest.mark.parametrize(
    "resolver",
    [response(b"<html>gateway timeout</html>"), RuntimeError("throttled")],
)
@pytest.mark.unit
def test_a_resolver_that_cannot_be_read_is_reported_as_an_error(aws, resolver):
    aws["install"](resolver=resolver)
    result, events = start()
    assert events[1][0] == "resolver_error"
    assert result.batch_id == "run-1"


# ------------------------------------------------------------------ the document ids


@pytest.mark.unit
def test_document_ids_are_the_run_id_joined_to_each_input_filename(aws):
    """Only files under ``input/``: not the ``.uploading`` marker, a baseline or a
    folder marker, and a nested key keeps only its basename."""
    aws["install"]()
    s3 = aws["s3"]
    put_inputs(s3, "a.pdf", "2024/jan.pdf")
    for key in ("set1/.uploading", "set1/baseline/a.pdf/result.json", "set1/input/"):
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"")

    result, _ = start()

    assert sorted(result.document_ids) == ["run-1/a.pdf", "run-1/jan.pdf"]


@pytest.mark.unit
def test_a_test_set_over_one_thousand_files_gets_every_document_id(aws):
    """One listing stops at 1000 keys; the last document is only on page two."""
    aws["install"](runner=response({"testRunId": "run-9", "filesCount": 1001}))
    put_inputs(aws["s3"], *(f"doc{i:05d}.pdf" for i in range(1001)))

    result, _ = start()

    assert len(result.document_ids) == 1001
    assert "run-9/doc01000.pdf" in result.document_ids


@pytest.mark.unit
def test_with_a_file_limit_the_ids_are_cut_to_what_the_runner_queued(aws):
    aws["install"](runner=response({"testRunId": "run-1", "filesCount": 2}))
    put_inputs(aws["s3"], *(f"doc{i}.pdf" for i in range(5)))

    result, _ = start(number_of_files=2)

    assert len(result.document_ids) == 2
    assert result.documents_queued == 2


@pytest.mark.unit
def test_without_a_file_limit_every_listed_id_is_kept(aws):
    """The cut is gated on a requested limit, so a smaller ``filesCount`` for another
    reason leaves monitoring waiting on every file, the safer direction."""
    aws["install"](runner=response({"testRunId": "run-1", "filesCount": 1}))
    put_inputs(aws["s3"], "a.pdf", "b.pdf", "c.pdf")

    result, _ = start()

    assert len(result.document_ids) == 3
    assert result.documents_queued == 1


@pytest.mark.unit
def test_a_missing_test_set_bucket_is_raised_before_the_run_starts(aws):
    """Raised after the invoke, it would leave a run going whose id is lost."""
    fake = aws["install"]()
    with pytest.raises(
        IDPResourceNotFoundError, match="TestSetBucket not found in stack resources"
    ):
        start(resources={})
    assert RUNNER not in [name for name, _ in fake.invocations]


@pytest.mark.unit
def test_a_listing_that_fails_is_reported_and_the_started_run_is_returned(aws):
    """The run has started; raising would abandon it, so its id is still returned."""
    aws["install"]()
    result, events = start(resources={"TestSetBucket": "no-such-bucket"})
    assert result.batch_id == "run-1"
    assert result.document_ids == []
    assert events[-1][0] == "document_ids_failed"


# ------------------------------------------------------------------- the events


@pytest.mark.unit
def test_every_reported_event_is_declared_with_the_keys_it_carries(aws):
    aws["install"]()
    _, events = start(number_of_files=1)
    for event, details in events:
        assert set(details) == set(TEST_SET_PROGRESS_EVENTS[event])


@pytest.mark.unit
def test_process_with_a_test_set_starts_the_same_run(aws):
    """``process(test_set=...)`` runs the same path and keeps wrapping its errors."""
    fake = aws["install"](functions=(RESOLVER,))
    client = IDPClient(stack_name=STACK, region="us-east-1")
    processor = type("P", (), {"resources": {"TestSetBucket": BUCKET}})()
    with patch("idp_sdk._core.batch_processor.BatchProcessor", return_value=processor):
        with pytest.raises(IDPProcessingError, match="^Batch processing failed: "):
            client.batch.process(test_set="set1")
    assert [name for name, _ in fake.invocations] == [RESOLVER]


@pytest.mark.unit
def test_detect_test_sets_invokes_only_the_resolver_and_reports_it(aws):
    fake = aws["install"]()
    events = []
    IDPClient(stack_name=STACK, region="us-east-1").batch.detect_test_sets(
        "set1", progress=lambda e, d: events.append(e)
    )
    assert [name for name, _ in fake.invocations] == [RESOLVER]
    assert events == ["resolver_started", "resolver_completed"]


@pytest.mark.unit
def test_detect_test_sets_never_raises(aws):
    """It runs after an upload has succeeded, so a failure is a report only."""
    aws["install"](resolver=RuntimeError("throttled"))
    events = []
    IDPClient(stack_name=STACK, region="us-east-1").batch.detect_test_sets(
        progress=lambda e, d: events.append((e, d))
    )
    assert events[0] == ("resolver_started", {"test_set": None})
    assert events[1][0] == "resolver_error"
