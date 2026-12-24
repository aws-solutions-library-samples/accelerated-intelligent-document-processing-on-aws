# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Tests for the Test Studio test-set helpers in `idp_cli.cli`.

These module-level private functions sit between `idp-cli process --test-set` and the
deployed stack:

* `_invoke_test_set_resolver` finds the API-resolver Lambda in the stack's own
  resources and invokes it to make the backend notice a newly-uploaded test set folder.
* `_manifest_has_baselines` is a predicate over a manifest file.
* `_create_test_set_from_manifest` builds a test set folder from a manifest, with
  `_clear_s3_prefix` emptying the prefix first and `_copy_s3_baseline` bringing over a
  baseline held in S3.

Starting a test run (the resolver, the test runner and the document-id listing) is
the SDK's `client.batch.process_test_set`, tested in
`lib/idp_sdk/tests/unit/test_process_test_set.py`; what `process --test-set` prints
while it runs is pinned in `test_test_set_start_output.py`.

Two things shaped these tests. The first is that **the Lambda payload is the contract
with the deployed backend**: a renamed key, a string where an integer belongs or an
omitted field is not a crash, it is a run that quietly ignores the parameter it was
given — a `--config-revision` that is not pinned, or a `--number-of-files` that is
ignored so the whole test set is processed. So the payloads are asserted as parsed
JSON, field by field, including which optional fields are *absent*.

The second is that all four Lambda failure modes are handled differently by the two
invoking helpers, and none of them was exercised before. A non-200 `StatusCode`, an
`errorMessage` in an otherwise-successful response, a payload that is not JSON at all,
and a successful-but-empty result each get their own test against each helper. The
resolver degrades to a warning for all of them because its work is optional; the
runner raises, because a test run that did not start must not be monitored as though
it had. Where the handling is missing — `FunctionError` is never read, and an empty
result reaches a bare subscript — that is pinned as the current behaviour with a
docstring saying what the user sees.

Both functions are found through CloudFormation (`DescribeStackResource` on the root
stack, then on its API-resolver nested stack), never by listing every function in the
account (#2894): the fake Lambda client refuses `get_paginator`, so any test that
reaches a `ListFunctions` scan fails. The fake CloudFormation client stands for a
stack named `IDP` whose API-resolver nested stack owns the function names a test
gives it.

The Lambda client is a hand-written fake rather than `moto`, because the interesting
thing is the request this code sends and the shape of the response it is handed, and
`moto` cannot produce a response from function code without running a container.
Everything S3 (`_get_test_set_document_ids`, `_create_test_set_from_manifest`) runs
against a real `moto` bucket and the objects are read back off it. That includes the
paginated cases: `moto` truncates a listing at 1000 keys and issues a continuation token
exactly as S3 does, so a fixture of 1001 real objects is what the over-one-page tests use
rather than a hand-written double, which would only encode a belief about where the
ceiling is. Note `moto` does **not** enforce the 1000-key limit on `DeleteObjects`, so
the batching of the deletes is asserted from the recorded request parameters instead.
"""

import io
import json
import sys
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

TEST_SET_BUCKET = "idp-test-set-bucket"
RESOLVER_FUNCTION = "IDP-APIRESOLVERSTACK-1A2B-TestSetResolverFunction-xyz"
RUNNER_FUNCTION = "IDP-APIRESOLVERSTACK-1A2B-TestRunnerFunction-xyz"


ROOT_STACK = "IDP"
NESTED_STACK_ARN = (
    "arn:aws:cloudformation:us-east-1:123456789012:stack/"
    "IDP-APIRESOLVERSTACK-1A2B/11111111-2222-3333-4444-555555555555"
)


def validation_error(message):
    from botocore.exceptions import ClientError

    return ClientError(
        {"Error": {"Code": "ValidationError", "Message": message}},
        "DescribeStackResource",
    )


class FakeCloudFormation:
    """`DescribeStackResource` for a root stack `IDP` and its API-resolver nested stack.

    `function_names` are the physical names the nested stack owns; a logical id is
    answered with the one name of `IDP`'s that contains it. A logical id the stack
    does not have is a `ValidationError`, which is what CloudFormation answers.
    `has_nested_stack=False` stands for a stack without the nested stack. `error` is
    raised by every call.
    """

    def __init__(self, function_names, has_nested_stack=True, error=None):
        self._names = [n for n in function_names if n.startswith(f"{ROOT_STACK}-")]
        self._has_nested_stack = has_nested_stack
        self._error = error
        self.calls = []

    def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
        self.calls.append((StackName, LogicalResourceId))
        if self._error is not None:
            raise self._error
        if StackName == ROOT_STACK and LogicalResourceId == "APIRESOLVERSTACK":
            if self._has_nested_stack:
                return {"StackResourceDetail": {"PhysicalResourceId": NESTED_STACK_ARN}}
        elif StackName == NESTED_STACK_ARN:
            for name in self._names:
                if f"-{LogicalResourceId}-" in name:
                    return {"StackResourceDetail": {"PhysicalResourceId": name}}
        raise validation_error(
            f"Resource {LogicalResourceId} does not exist for stack {StackName}"
        )


class FakeLambdaClient:
    """A Lambda client for a stack that owns the function names given.

    The names are flattened from `pages` and handed to the fake CloudFormation client
    `patched_boto3` builds; `get_paginator` raises, because the lookup must never list
    the account's functions.

    `invoke` records the keyword arguments it was called with, so a test can read the
    `FunctionName` and the `Payload` back and assert on the parsed JSON rather than on
    a string. `responses` is consumed in order; the last one repeats, so a test that
    only cares about one invocation does not have to count them.
    """

    def __init__(self, pages, responses=None):
        self.function_names = [name for page in pages for name in page]
        self._responses = list(responses or [])
        self.invocations = []

    def get_paginator(self, operation_name):
        raise AssertionError(
            f"get_paginator({operation_name!r}) called: the function lookup must read "
            "the stack's resources, not list the account's functions (#2894)"
        )

    def invoke(self, **kwargs):
        self.invocations.append(kwargs)
        if not self._responses:
            raise AssertionError("invoke() called with no canned response left")
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]

    @property
    def sent_payload(self):
        """The JSON body of the single invocation, parsed."""
        assert len(self.invocations) == 1, self.invocations
        return json.loads(self.invocations[0]["Payload"])


def lambda_response(payload, status_code=200, function_error=None):
    """Build a response in the shape `Lambda.invoke` returns.

    `payload` is serialised to JSON unless it is already `bytes`, which is how the
    "payload is not JSON" tests inject a body botocore would happily hand back.
    """
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    response = {"StatusCode": status_code, "Payload": io.BytesIO(body)}
    if function_error is not None:
        response["FunctionError"] = function_error
    return response


def patched_boto3(fake_lambda=None, fake_s3=None, fake_cfn=None):
    """Patch `idp_cli.cli.boto3.client` to hand out fakes for named services only.

    Anything not faked is built by the real `boto3`, so a test can put a fake Lambda
    client in front of a genuine moto-backed S3 client in the same call. A fake Lambda
    client brings a fake CloudFormation client owning its function names, unless the
    test passes its own.
    """
    real_client = boto3.client
    fakes = {}
    if fake_lambda is not None:
        fakes["lambda"] = fake_lambda
        fakes["cloudformation"] = fake_cfn or FakeCloudFormation(
            fake_lambda.function_names
        )
    elif fake_cfn is not None:
        fakes["cloudformation"] = fake_cfn
    if fake_s3 is not None:
        fakes["s3"] = fake_s3

    def _client(service_name, **kwargs):
        if service_name in fakes:
            return fakes[service_name]
        return real_client(service_name, **kwargs)

    return patch("idp_cli.cli.boto3.client", side_effect=_client)


def all_keys(s3_client, bucket, prefix=""):
    """Every key under `prefix`, read back through the paginator.

    A bare `list_objects_v2` read-back stops at 1000 keys just as the code under test
    used to, so a test whose fixture is deliberately larger than one page cannot use one
    to check its own result: the assertion would be measured through the same ceiling it
    exists to catch.
    """
    paginator = s3_client.get_paginator("list_objects_v2")
    return {
        obj["Key"]
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix)
        for obj in page.get("Contents", [])
    }


def resources(**overrides):
    """The `resources` dict the helpers are given, with `TestSetBucket` by default."""
    base = {"TestSetBucket": TEST_SET_BUCKET}
    base.update(overrides)
    return base


# ================================================================================
# _invoke_test_set_resolver
# ================================================================================


@pytest.mark.unit
def test_resolver_sends_the_get_test_sets_resolver_event(capsys):
    """The payload is an AppSync-shaped resolver event, and its exact keys matter.

    The deployed Lambda dispatches on `info.fieldName`, so a renamed or nested-wrong
    key produces a successful invocation that does nothing at all — the test set is
    uploaded but never registered in the tracking table, and the CLI still says the
    auto-detection completed. Asserting the parsed payload structure is the only way to
    catch that.
    """
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({"testSets": []})])

    with patched_boto3(fake_lambda=fake):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    assert fake.invocations[0]["FunctionName"] == RESOLVER_FUNCTION
    assert fake.sent_payload == {"info": {"fieldName": "getTestSets"}, "arguments": {}}


@pytest.mark.unit
def test_resolver_reports_success_and_names_the_test_set(capsys):
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({"testSets": []})])

    with patched_boto3(fake_lambda=fake):
        _invoke_test_set_resolver("IDP", "fcc example", None, resources())

    output = capsys.readouterr().out
    assert "Auto-detecting test set: fcc example" in output
    assert "✓ Test set auto-detection completed" in output


@pytest.mark.unit
def test_resolver_reads_the_function_from_the_stacks_nested_stack(capsys):
    """The function is the one the stack's API-resolver nested stack owns.

    Two `DescribeStackResource` calls, root then nested, and no listing of the
    account's functions (the fake Lambda client refuses one). A scan of every function
    in the account throttled in busy accounts and failed the command (#2894).
    """
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({})])
    cfn = FakeCloudFormation([RESOLVER_FUNCTION])

    with patched_boto3(fake_lambda=fake, fake_cfn=cfn):
        _invoke_test_set_resolver("IDP", "set1", None, resources())

    assert cfn.calls == [
        ("IDP", "APIRESOLVERSTACK"),
        (NESTED_STACK_ARN, "TestSetResolverFunction"),
    ]
    assert fake.invocations[0]["FunctionName"] == RESOLVER_FUNCTION


@pytest.mark.unit
def test_resolver_skips_a_stack_without_the_api_resolver_stack(capsys):
    """A stack with no API-resolver nested stack is a skip, as a missing function is."""
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({})])
    cfn = FakeCloudFormation([RESOLVER_FUNCTION], has_nested_stack=False)

    with patched_boto3(fake_lambda=fake, fake_cfn=cfn):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    assert fake.invocations == []
    assert "TestSetResolverFunction not found" in capsys.readouterr().out


@pytest.mark.unit
def test_resolver_turns_a_failed_lookup_into_a_warning(capsys):
    """Registration is best-effort, so a lookup that fails is a warning too.

    Throttling past the retries, or a caller not allowed to describe the stack, must
    not stop the command before the test runner is even reached.
    """
    from botocore.exceptions import ClientError

    from idp_cli.cli import _invoke_test_set_resolver

    throttled = ClientError(
        {"Error": {"Code": "Throttling", "Message": "Rate exceeded"}},
        "DescribeStackResource",
    )
    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({})])
    cfn = FakeCloudFormation([RESOLVER_FUNCTION], error=throttled)

    with patched_boto3(fake_lambda=fake, fake_cfn=cfn):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    assert fake.invocations == []
    output = capsys.readouterr().out
    assert "Could not look up TestSetResolverFunction" in output
    assert "Rate exceeded" in output


@pytest.mark.unit
def test_resolver_missing_function_warns_and_returns_without_invoking(capsys):
    """Registration is best-effort, so a missing resolver is a warning, not a failure."""
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient([[]], [lambda_response({})])

    with patched_boto3(fake_lambda=fake):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    assert fake.invocations == []
    output = capsys.readouterr().out
    assert (
        "Warning: TestSetResolverFunction not found, skipping auto-detection" in output
    )
    assert "✓" not in output


@pytest.mark.unit
def test_resolver_reports_a_function_error_payload_as_a_warning(capsys):
    """AWS returns StatusCode 200 for a handler that raised; the payload carries the error.

    This is the failure mode that actually happens — a permissions error or a bad
    environment variable in the resolver — and the response looks entirely successful
    at the HTTP level. The error type and message both have to reach the user or the
    only symptom is a test set that never appears in the UI.
    """
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient(
        [[RESOLVER_FUNCTION]],
        [
            lambda_response(
                {
                    "errorMessage": "User is not authorized to perform: dynamodb:Scan",
                    "errorType": "AccessDeniedException",
                },
                function_error="Unhandled",
            )
        ],
    )

    with patched_boto3(fake_lambda=fake):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    output = capsys.readouterr().out
    assert "Warning: Test set resolver failed (AccessDeniedException)" in output
    assert "dynamodb:Scan" in output
    assert "✓ Test set auto-detection completed" not in output


@pytest.mark.unit
def test_resolver_names_the_error_type_as_unknown_when_absent(capsys):
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient(
        [[RESOLVER_FUNCTION]], [lambda_response({"errorMessage": "boom"})]
    )

    with patched_boto3(fake_lambda=fake):
        _invoke_test_set_resolver("IDP", "set1", None, resources())

    assert "Test set resolver failed (Unknown): boom" in capsys.readouterr().out


@pytest.mark.unit
def test_resolver_reports_a_non_200_status_as_a_warning(capsys):
    """A throttled or failed invocation warns and names the status code."""
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient(
        [[RESOLVER_FUNCTION]], [lambda_response({}, status_code=502)]
    )

    with patched_boto3(fake_lambda=fake):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    output = capsys.readouterr().out
    assert "Warning: Test set resolver invocation failed with status 502" in output
    assert "✓ Test set auto-detection completed" not in output


@pytest.mark.unit
def test_resolver_survives_a_payload_that_is_not_json(capsys):
    """A non-JSON body is caught by the broad handler and degrades to a warning.

    This happens when a Lambda is misconfigured badly enough to return an HTML error
    page, and the important property is that it does not propagate: the resolver is
    called at the end of `generate-manifest --test-set` after the files are already
    uploaded, so raising here would report a failure for an upload that succeeded.
    """
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient(
        [[RESOLVER_FUNCTION]], [lambda_response(b"<html>gateway timeout</html>")]
    )

    with patched_boto3(fake_lambda=fake):
        assert _invoke_test_set_resolver("IDP", "set1", None, resources()) is None

    assert "Warning: Could not auto-detect test set:" in capsys.readouterr().out


@pytest.mark.unit
def test_resolver_treats_an_empty_result_as_success(capsys):
    """An empty `{}` payload with status 200 is reported as a completed auto-detection.

    Nothing inspects the result, so "the Lambda ran" is the whole of the success test.
    Recorded rather than judged: the resolver's job is a side effect in the tracking
    table, and the CLI has no way to check it from the response. The consequence is
    that a resolver which ran but registered nothing reads as a success here, and the
    missing test set is only noticed later by whoever looks for it in the UI.
    """
    from idp_cli.cli import _invoke_test_set_resolver

    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({})])

    with patched_boto3(fake_lambda=fake):
        _invoke_test_set_resolver("IDP", "set1", None, resources())

    assert "✓ Test set auto-detection completed" in capsys.readouterr().out


@pytest.mark.unit
def test_resolver_builds_its_client_in_the_requested_region():
    """`--region` has to reach the Lambda client or the lookup runs in the wrong region.

    A function list from the wrong region is empty, which this helper reports as
    "not found" — a silently skipped registration rather than an error.
    """
    from idp_cli.cli import _invoke_test_set_resolver
    from idp_sdk import ADAPTIVE_RETRIES

    fake = FakeLambdaClient([[RESOLVER_FUNCTION]], [lambda_response({})])

    with patched_boto3(fake_lambda=fake) as patched:
        _invoke_test_set_resolver("IDP", "set1", "eu-west-2", resources())

    built = {c.args[0]: c.kwargs for c in patched.call_args_list}
    assert set(built) == {"lambda", "cloudformation"}
    for kwargs in built.values():
        # Adaptive retries wait out throttling in an account other automation is
        # also calling, where botocore's default gives up after two retries.
        assert kwargs == {"region_name": "eu-west-2", "config": ADAPTIVE_RETRIES}


# ================================================================================
# _clear_s3_prefix
# ================================================================================


@pytest.mark.unit
def test_clear_s3_prefix_counts_what_s3_says_it_deleted(capsys):
    """A per-key failure inside a 200 response is counted honestly and named.

    `DeleteObjects` answers 200 with a `Deleted` list *and* an `Errors` list: a key a
    bucket policy denies, or one under a legal hold, fails while the rest of the batch
    succeeds. Counting the request instead of the response would report a prefix as
    emptied while objects remain under it — the same harm as the unpaginated listing,
    reached by another route, and the caller's next act is to upload a new test set on
    top of whatever survived.

    `moto` deletes whatever it is asked for and never produces a partial failure, so the
    response here is shaped by a wrapper around a real moto client: the first key is
    deleted for real and the rest come back as `AccessDenied`, in the shape botocore
    returns. Everything else, including the listing, is the real client's.
    """
    from idp_cli.cli import _clear_s3_prefix

    class PartiallyDenyingS3:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def delete_objects(self, Bucket, Delete):
            keys = [obj["Key"] for obj in Delete["Objects"]]
            allowed, denied = keys[:1], keys[1:]
            for key in allowed:
                self._inner.delete_object(Bucket=Bucket, Key=key)
            return {
                "Deleted": [{"Key": key} for key in allowed],
                "Errors": [
                    {
                        "Key": key,
                        "Code": "AccessDenied",
                        "Message": "Access Denied",
                    }
                    for key in denied
                ],
            }

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        for i in range(3):
            s3.put_object(Bucket=TEST_SET_BUCKET, Key=f"set1/{i}.json", Body=b"{}")

        cleared = _clear_s3_prefix(PartiallyDenyingS3(s3), TEST_SET_BUCKET, "set1/")
        remaining = all_keys(s3, TEST_SET_BUCKET)

    assert cleared == 1, "the count must come from the response, not from the request"
    assert len(remaining) == 2
    output = capsys.readouterr().out
    assert "2 object(s) under set1/ could not be deleted" in output
    assert "AccessDenied" in output


# ================================================================================
# _manifest_has_baselines
# ================================================================================


@pytest.mark.unit
def test_manifest_has_baselines_is_true_when_every_row_has_one(tmp_path):
    from idp_cli.cli import _manifest_has_baselines

    manifest = tmp_path / "m.csv"
    manifest.write_text(
        "document_path,baseline_source\ns3://b/a.pdf,s3://x/a/\ns3://b/c.pdf,s3://x/c/\n"
    )

    assert _manifest_has_baselines(str(manifest)) is True


@pytest.mark.unit
def test_manifest_has_baselines_is_true_when_only_some_rows_have_one(tmp_path):
    """The predicate is "any", not "all", and callers should read it that way.

    A manifest where one document in fifty has a baseline reads as a manifest with
    baselines, so the evaluation branch is taken for the whole batch and the other
    forty-nine are processed with nothing to compare against. That is arguably the
    right default — there is something to evaluate — but it is not what the name
    suggests to a reader, so it is pinned explicitly.
    """
    from idp_cli.cli import _manifest_has_baselines

    manifest = tmp_path / "m.csv"
    manifest.write_text(
        "document_path,baseline_source\ns3://b/a.pdf,s3://x/a/\ns3://b/c.pdf,\n"
    )

    assert _manifest_has_baselines(str(manifest)) is True


@pytest.mark.unit
def test_manifest_has_baselines_is_false_when_the_column_is_empty(tmp_path):
    """This is the shape `generate-manifest` writes with no `--baseline-dir`.

    Every cell is empty, which `pandas` reads as NaN, so the predicate is False. The
    round trip matters: the generator's default output must not read as having
    baselines, or every plain batch would take the evaluation path.
    """
    from idp_cli.cli import _manifest_has_baselines

    manifest = tmp_path / "m.csv"
    manifest.write_text("document_path,baseline_source\ns3://b/a.pdf,\ns3://b/c.pdf,\n")

    assert _manifest_has_baselines(str(manifest)) is False


@pytest.mark.unit
def test_manifest_has_baselines_is_false_without_the_column(tmp_path):
    from idp_cli.cli import _manifest_has_baselines

    manifest = tmp_path / "m.csv"
    manifest.write_text("document_path\ns3://b/a.pdf\n")

    assert _manifest_has_baselines(str(manifest)) is False


@pytest.mark.unit
def test_manifest_has_baselines_is_false_for_a_header_only_manifest(tmp_path):
    from idp_cli.cli import _manifest_has_baselines

    manifest = tmp_path / "m.csv"
    manifest.write_text("document_path,baseline_source\n")

    assert _manifest_has_baselines(str(manifest)) is False


@pytest.mark.unit
def test_manifest_has_baselines_reads_a_json_manifest(tmp_path):
    """`.json` switches the reader to `pandas.read_json`; both verdicts are checked."""
    from idp_cli.cli import _manifest_has_baselines

    with_baselines = tmp_path / "with.json"
    with_baselines.write_text(
        json.dumps([{"document_path": "s3://b/a.pdf", "baseline_source": "s3://x/a/"}])
    )
    without = tmp_path / "without.json"
    without.write_text(json.dumps([{"document_path": "s3://b/a.pdf"}]))

    assert _manifest_has_baselines(str(with_baselines)) is True
    assert _manifest_has_baselines(str(without)) is False


@pytest.mark.unit
def test_manifest_has_baselines_is_false_for_a_file_it_cannot_read(tmp_path):
    """DEFECT (pinned, not fixed): every failure is indistinguishable from "no baselines".

    The whole body is wrapped in `except Exception: return False`, so a missing file, a
    permissions error and an unparseable manifest all return the same answer as a
    perfectly valid manifest with an empty baseline column. A caller branching on this
    predicate silently skips evaluation for a manifest it could not read, with nothing
    printed. Three unreadable inputs are checked here — absent, a directory, and a
    manifest whose extension lies about its format — because each takes a different
    route to the same wrong-looking `False`.
    """
    from idp_cli.cli import _manifest_has_baselines

    assert _manifest_has_baselines(str(tmp_path / "absent.csv")) is False

    a_directory = tmp_path / "dir.csv"
    a_directory.mkdir()
    assert _manifest_has_baselines(str(a_directory)) is False

    # A CSV named .json: the extension picks read_json, which cannot read it.
    mislabelled = tmp_path / "actually-csv.json"
    mislabelled.write_text("document_path,baseline_source\ns3://b/a.pdf,s3://x/a/\n")
    assert _manifest_has_baselines(str(mislabelled)) is False


# ================================================================================
# _create_test_set_from_manifest
# ================================================================================


def _manifest_with(tmp_path, rows, name="m.csv"):
    """Write a two-column CSV manifest from `(document_path, baseline_source)` pairs."""
    path = tmp_path / name
    lines = ["document_path,baseline_source"]
    lines.extend(f"{doc},{baseline}" for doc, baseline in rows)
    path.write_text("\n".join(lines) + "\n")
    return path


@pytest.mark.unit
def test_create_test_set_uploads_local_inputs_and_baselines(tmp_path, capsys):
    """The local-file path, read back off the bucket.

    Three things at once: the input lands under `input/`, every file under the baseline
    directory lands under `baseline/<document filename>/` with its relative structure
    preserved, and the `.uploading` marker that keeps the resolver away from a
    half-built folder is gone by the end.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    baseline = tmp_path / "baselines" / "invoice"
    (baseline / "sections" / "1").mkdir(parents=True)
    (baseline / "sections" / "1" / "result.json").write_text("{}")
    (baseline / "summary.json").write_text("{}")

    manifest = _manifest_with(tmp_path, [(doc, baseline)])

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert keys == {
        "set1/input/invoice.pdf",
        "set1/baseline/invoice.pdf/sections/1/result.json",
        "set1/baseline/invoice.pdf/summary.json",
    }
    assert "✓ Test set 'set1' created with 1 files" in capsys.readouterr().out


@pytest.mark.unit
def test_create_test_set_copies_an_s3_source_server_side(tmp_path, api_calls):
    """An `s3://` document is copied, not downloaded and re-uploaded.

    The `CopySource` parameters are the contract: a wrong bucket or a key that still
    carries the `s3://` scheme produces a `NoSuchKey` at run time. They are asserted
    off the recorded request rather than only by reading the destination back, because
    a successful copy does not tell you the source was parsed correctly if both happen
    to be the same bucket.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = _manifest_with(tmp_path, [("s3://source-bucket/docs/invoice.pdf", "")])

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="source-bucket")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        s3.put_object(Bucket="source-bucket", Key="docs/invoice.pdf", Body=b"pdf")

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert keys == {"set1/input/invoice.pdf"}
    copy = api_calls.only("CopyObject")
    # botocore flattens the {"Bucket", "Key"} form into the wire representation before
    # the call is made, so this is the string the service actually receives.
    assert copy.params["CopySource"] == "source-bucket/docs/invoice.pdf"
    assert copy.params["Bucket"] == TEST_SET_BUCKET
    assert copy.params["Key"] == "set1/input/invoice.pdf"


@pytest.mark.unit
def test_create_test_set_raises_without_a_test_set_bucket(tmp_path):
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = _manifest_with(tmp_path, [("s3://b/a.pdf", "")])

    with pytest.raises(ValueError, match="TestSetBucket not found in stack resources"):
        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, {})


@pytest.mark.unit
def test_create_test_set_clears_only_its_own_prefix(tmp_path, capsys):
    """Recreating a test set deletes its previous contents and nothing else.

    A `Prefix` that dropped the trailing slash, or a delete built from a bucket-wide
    listing, would take out a neighbouring test set. The surviving key in another
    prefix is what makes that assertion real.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = _manifest_with(tmp_path, [(doc, "")])

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        s3.put_object(Bucket=TEST_SET_BUCKET, Key="set1/input/stale.pdf", Body=b"old")
        s3.put_object(
            Bucket=TEST_SET_BUCKET, Key="set1/baseline/stale.pdf/r.json", Body=b"{}"
        )
        s3.put_object(Bucket=TEST_SET_BUCKET, Key="set2/input/keep.pdf", Body=b"keep")

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert keys == {"set1/input/invoice.pdf", "set2/input/keep.pdf"}
    assert "Cleared 2 existing test set files" in capsys.readouterr().out


@pytest.mark.unit
def test_create_test_set_clears_every_object_past_the_first_page(
    tmp_path, capsys, api_calls
):
    """Recreating a test set of more than 1000 objects deletes all of them.

    The destructive half of the same unpaginated listing as
    `test_document_ids_covers_a_test_set_over_one_thousand_files`, and the worse half:
    the clear read one `list_objects_v2` response, so re-creating a test set larger than
    one page deleted its first 1000 objects and left the rest in place, orphaned under a
    prefix the caller was told it had emptied — and the very next thing the caller does
    is upload a new test set over it, so the survivors become one set's inputs and
    baselines mixed into another's, which is a wrong evaluation rather than a missing
    one. Fixing the read and not this would have left the more damaging direction.

    1001 stale objects, one manifest row. The assertions are that **no** stale object
    survives — named individually for the lexically last one, which a single listing
    cannot reach — and that every `DeleteObjects` request carried at most 1000 keys,
    which is the other half of the same ceiling: S3 rejects a larger request outright,
    and `moto` does not enforce that, so a test asserting only that the objects are gone
    would pass here against code that fails against the real service.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = _manifest_with(tmp_path, [(doc, "")])

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        for i in range(1001):
            s3.put_object(
                Bucket=TEST_SET_BUCKET, Key=f"set1/stale/{i:05d}.json", Body=b"{}"
            )
        s3.put_object(Bucket=TEST_SET_BUCKET, Key="set2/input/keep.pdf", Body=b"keep")
        before_call = len(api_calls)

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = all_keys(s3, TEST_SET_BUCKET)
        deletes = [
            call
            for call in api_calls[before_call:]
            if call.operation == "DeleteObjects"
        ]

    assert "set1/stale/01000.json" not in keys, (
        "the object beyond the first listing page survived the clear"
    )
    assert not any(key.startswith("set1/stale/") for key in keys)
    assert keys == {"set1/input/invoice.pdf", "set2/input/keep.pdf"}
    assert "Cleared 1001 existing test set files" in capsys.readouterr().out

    assert len(deletes) == 2, [len(d.params["Delete"]["Objects"]) for d in deletes]
    for delete in deletes:
        assert len(delete.params["Delete"]["Objects"]) <= 1000, (
            "DeleteObjects takes at most 1000 keys; a larger request is rejected by S3"
        )


@pytest.mark.unit
def test_create_test_set_places_the_marker_first_and_removes_it_last(
    tmp_path, api_calls
):
    """Ordering of the `.uploading` marker against the document uploads.

    The marker exists so the test set resolver's auto-detection skips a folder that is
    still being filled (issue #193). If it were written after the documents, or removed
    before the last one, the resolver could validate a partial test set and register it
    with the wrong file count.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = _manifest_with(tmp_path, [(doc, "")])

    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(
            Bucket=TEST_SET_BUCKET
        )
        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

    put_keys = [
        call.params["Key"] for call in api_calls if call.operation == "PutObject"
    ]
    assert put_keys == ["set1/.uploading", "set1/input/invoice.pdf"]
    deleted = api_calls.only("DeleteObject")
    assert deleted.params["Key"] == "set1/.uploading"
    operations = api_calls.operations()
    assert operations.index("DeleteObject") > operations.index("PutObject")


@pytest.mark.unit
def test_create_test_set_removes_the_marker_when_an_upload_fails(tmp_path, capsys):
    """A mid-upload failure takes `.uploading` with it (issue #1231 item 5).

    The marker used to be removed by a plain statement after the upload loop, so any
    exception during the loop — a missing local file, a denied `PutObject`, a network
    drop — propagated with the object still in place. The resolver's auto-detection
    skips any folder carrying that marker, so a half-uploaded test set became
    permanently invisible to the backend and stayed invisible after the underlying
    problem was fixed and the files were re-uploaded, because the new run wrote the
    marker again. Only deleting the object by hand recovered it, and nothing said so.

    Both halves are asserted, and they are separate claims. If only the marker were
    checked, a run in which the upload *succeeded* would satisfy the test and it would
    then be measuring nothing: the marker is removed on the success path too. So the
    failure is asserted to have happened as well.

    A manifest naming a local file that does not exist is the cheapest way to reach it;
    the manifest is written directly here rather than through `generate-manifest`,
    which would never emit a path it did not just find.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    missing = tmp_path / "gone.pdf"
    manifest = _manifest_with(tmp_path, [(missing, "")])

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)

        # Half one: the failure really happened. Without this the marker assertion
        # below would also pass on a successful upload.
        with pytest.raises(Exception):
            _create_test_set_from_manifest(
                str(manifest), "set1", "IDP", None, resources()
            )

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    # Half two: the marker is gone, so the resolver can see whatever did arrive.
    assert "set1/.uploading" not in keys, (
        "the upload marker outlived the failure and would hide the test set"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("label", "rows"),
    [
        # One entry per failure path through the block the marker spans. They are
        # parametrised rather than argued about, because the point of the fix is that
        # the removal does not depend on which of them happened -- so the value of the
        # list is that it covers different *statements*, not that it is complete.
        ("a missing local input file", [("{tmp}/gone.pdf", "")]),
        (
            "an s3 input whose source bucket does not exist",
            [("s3://no-such-input-bucket/gone.pdf", "")],
        ),
        (
            "an s3 baseline source whose bucket does not exist",
            [("{tmp}/real.pdf", "s3://no-such-baseline-bucket/gt/")],
        ),
    ],
)
def test_create_test_set_removes_the_marker_on_every_failure_path(
    tmp_path, capsys, label, rows
):
    """The marker survives none of the ways this function can fail.

    `_copy_s3_baseline`'s is the newest of the three: the `s3://` baseline branch used
    to be a local `glob.glob` over an `s3://` string, which matched nothing and raised
    nothing, so a baseline bucket that does not exist was a silent no-op. Now that it
    is a real S3 copy it can raise — a failure path that appeared in this block *after*
    the marker handling was written, which is the argument for a `try`/`finally` over a
    list of cases somebody thought of.

    Each case asserts the failure occurred *and* that the marker is gone. Either alone
    is satisfiable without the other: the marker is removed on the success path too, so
    the marker assertion by itself would pass on a run that never failed.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    (tmp_path / "real.pdf").write_text("pdf")
    resolved = [
        (doc.format(tmp=tmp_path), baseline.format(tmp=tmp_path))
        for doc, baseline in rows
    ]
    # A per-case file name, from the label rather than from `hash()`: `str.__hash__` is
    # salted per process, so a hash-derived name is different on every run and a failure
    # cannot be reproduced from the reported id.
    safe = "".join(character if character.isalnum() else "-" for character in label)
    manifest = _manifest_with(tmp_path, resolved, name=f"{safe}.csv")

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)

        with pytest.raises(Exception):
            _create_test_set_from_manifest(
                str(manifest), "set1", "IDP", None, resources()
            )

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert "set1/.uploading" not in keys, (
        f"the marker outlived {label} and would hide the test set"
    )


@pytest.mark.unit
def test_create_test_set_removes_the_marker_when_the_body_raises_systemexit():
    """`SystemExit` is not an `Exception`, and the marker must not survive one either.

    `_uploading_marker` catches `BaseException` rather than `Exception`, and its docstring
    gives `sys.exit` as the reason. Nothing inside either `with` window calls `sys.exit`
    today, so no invocation of either command reaches this -- which means the claim was
    asserted in three places (the docstring, the commit message and the changelog) and
    measured nowhere: narrowing the catch to `Exception` left the whole suite green.

    The context manager is therefore driven directly with a `SystemExit` from its body.
    That is the narrowest thing that makes the claim real, and it is the shape a future
    refusal placed inside the upload would take.
    """
    from idp_cli.cli import _uploading_marker

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)

        with pytest.raises(SystemExit) as failure:
            with _uploading_marker(s3, TEST_SET_BUCKET, "set1"):
                assert "set1/.uploading" in {
                    obj["Key"]
                    for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get(
                        "Contents", []
                    )
                }, (
                    "the marker must be in place inside the window, or this proves nothing"
                )
                sys.exit(3)

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert failure.value.code == 3, "the exit code must pass through unchanged"
    assert keys == set(), "the marker did not survive the SystemExit"


@pytest.mark.unit
def test_create_test_set_removes_the_marker_when_the_manifest_has_no_document_path(
    tmp_path, capsys
):
    """A manifest missing the `document_path` column fails *after* the marker is placed.

    This is the failure path least like the others: nothing to do with S3 at all, a
    `KeyError` out of `row["document_path"]` on the first iteration. It is here because
    a marker-cleanup guard written around the S3 calls would not have covered it, and
    the `try`/`finally` does.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = tmp_path / "wrong-columns.csv"
    manifest.write_text("path,baseline_source\n/tmp/a.pdf,\n")

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)

        with pytest.raises(KeyError):
            _create_test_set_from_manifest(
                str(manifest), "set1", "IDP", None, resources()
            )

        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert "set1/.uploading" not in keys
    assert keys == set(), "nothing at all should be left under the test set prefix"


@pytest.mark.unit
def test_create_test_set_copies_baselines_from_an_s3_baseline_source(tmp_path, capsys):
    """An `s3://` baseline_source is copied into the test set, directory shape kept.

    That URI is not an exotic input: `generate-manifest --dir ... --test-set ...`
    rewrites every `baseline_source` it emits to
    `s3://<test set bucket>/<set>/baseline/<file>/`, so it is what a manifest produced by
    this CLI and fed back in contains. The baseline step was a local
    `glob.glob(os.path.join(baseline_source, "**", "*"))`, which matches nothing against
    such a value, so the result was a test set with a complete `input/` and an empty
    `baseline/` — nothing for an evaluation to score against — reported as "created with
    1 files", because that count is manifest rows and not uploaded objects.

    The assertion is therefore that **the baseline objects exist at the destination**,
    with the nested path below the source prefix preserved, and that their bodies came
    across. Asserting on the printed output could not tell the two versions apart:
    printing success is exactly what the broken code did.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = _manifest_with(
        tmp_path,
        [
            (
                "s3://source-bucket/docs/invoice.pdf",
                f"s3://{TEST_SET_BUCKET}/other/baseline/invoice.pdf/",
            )
        ],
    )

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="source-bucket")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        s3.put_object(Bucket="source-bucket", Key="docs/invoice.pdf", Body=b"pdf")
        s3.put_object(
            Bucket=TEST_SET_BUCKET,
            Key="other/baseline/invoice.pdf/result.json",
            Body=b'{"a": 1}',
        )
        s3.put_object(
            Bucket=TEST_SET_BUCKET,
            Key="other/baseline/invoice.pdf/sections/1/result.json",
            Body=b'{"b": 2}',
        )
        # A zero-byte key ending in a slash: what a console-created "folder" leaves
        # behind. Copying it would put a key ending in a slash into the test set, so it
        # is skipped, and the count below is what shows that it was.
        s3.put_object(
            Bucket=TEST_SET_BUCKET,
            Key="other/baseline/invoice.pdf/sections/",
            Body=b"",
        )

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = all_keys(s3, TEST_SET_BUCKET, prefix="set1/")
        copied_body = s3.get_object(
            Bucket=TEST_SET_BUCKET, Key="set1/baseline/invoice.pdf/result.json"
        )["Body"].read()

    assert keys == {
        "set1/input/invoice.pdf",
        "set1/baseline/invoice.pdf/result.json",
        "set1/baseline/invoice.pdf/sections/1/result.json",
    }
    assert copied_body == b'{"a": 1}'
    output = capsys.readouterr().out
    assert "Baseline objects uploaded: 2" in output
    assert "Warning" not in output


@pytest.mark.unit
def test_create_test_set_warns_when_a_baseline_source_yields_no_objects(
    tmp_path, capsys
):
    """A baseline source that resolves to nothing is named, rather than passed over.

    Reported per row because the count printed at the end is manifest rows: a test set
    whose `baseline/` came out empty is indistinguishable there from one whose baselines
    all copied, and the consequence — an evaluation with nothing to compare against —
    does not surface until the run is scored. A misspelled prefix and a baseline source
    pointing into the very prefix that was just cleared both land here.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = _manifest_with(
        tmp_path,
        [("s3://source-bucket/docs/invoice.pdf", f"s3://{TEST_SET_BUCKET}/typo/")],
    )

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="source-bucket")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        s3.put_object(Bucket="source-bucket", Key="docs/invoice.pdf", Body=b"pdf")

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = all_keys(s3, TEST_SET_BUCKET, prefix="set1/")

    assert keys == {"set1/input/invoice.pdf"}
    output = capsys.readouterr().out
    assert "Warning: no baseline files found for invoice.pdf" in output
    assert "Baseline objects uploaded: 0" in output


@pytest.mark.unit
def test_create_test_set_copies_a_baseline_source_naming_a_single_object(
    tmp_path, capsys
):
    """A `baseline_source` naming one object copies that object under its own name.

    The URI may name a prefix or a single key — an operator editing a manifest by hand
    writes either — and taking the remainder of the key below the prefix gives the empty
    string in the second case. The basename is used instead, so the baseline lands as
    `baseline/<document>/<object name>` rather than at a key ending in a slash.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = _manifest_with(
        tmp_path,
        [
            (
                "s3://source-bucket/docs/invoice.pdf",
                "s3://source-bucket/gt/invoice.json",
            )
        ],
    )

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="source-bucket")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        s3.put_object(Bucket="source-bucket", Key="docs/invoice.pdf", Body=b"pdf")
        s3.put_object(Bucket="source-bucket", Key="gt/invoice.json", Body=b"{}")

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = all_keys(s3, TEST_SET_BUCKET, prefix="set1/")

    assert keys == {
        "set1/input/invoice.pdf",
        "set1/baseline/invoice.pdf/invoice.json",
    }


@pytest.mark.unit
def test_create_test_set_does_not_draw_in_a_sibling_prefix(tmp_path, capsys):
    """A key sharing the leading characters of the source prefix is not a member of it.

    `s3://bucket/gt/inv` listed as a raw `Prefix` also returns `gt/inv2/other.json`,
    which belongs to a different document — copying it would file another document's
    baseline under this one and store it at the mangled key `.../inv/2/other.json`. The
    source prefix is matched at a path boundary, so only the intended document's
    baseline comes across; an exact object match is still honoured, which is what the
    single-object case above relies on.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    manifest = _manifest_with(
        tmp_path,
        [("s3://source-bucket/docs/invoice.pdf", "s3://source-bucket/gt/inv")],
    )

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="source-bucket")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        s3.put_object(Bucket="source-bucket", Key="docs/invoice.pdf", Body=b"pdf")
        s3.put_object(Bucket="source-bucket", Key="gt/inv/result.json", Body=b"{}")
        s3.put_object(Bucket="source-bucket", Key="gt/inv2/other.json", Body=b"{}")

        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())

        keys = all_keys(s3, TEST_SET_BUCKET, prefix="set1/")

    assert keys == {
        "set1/input/invoice.pdf",
        "set1/baseline/invoice.pdf/result.json",
    }
    assert "Baseline objects uploaded: 1" in capsys.readouterr().out


@pytest.mark.unit
def test_create_test_set_skips_an_empty_baseline_cell(tmp_path):
    """An empty `baseline_source` reads as NaN and is skipped without error."""
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = _manifest_with(tmp_path, [(doc, "")])

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())
        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert keys == {"set1/input/invoice.pdf"}


@pytest.mark.unit
def test_create_test_set_handles_a_manifest_with_no_baseline_column(tmp_path):
    """A one-column manifest is accepted; the `in row` guard covers the missing column."""
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = tmp_path / "m.csv"
    manifest.write_text(f"document_path\n{doc}\n")

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())
        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert keys == {"set1/input/invoice.pdf"}


@pytest.mark.unit
def test_create_test_set_reads_a_json_manifest(tmp_path, capsys):
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps([{"document_path": str(doc)}]))

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        _create_test_set_from_manifest(str(manifest), "set1", "IDP", None, resources())
        keys = {
            obj["Key"]
            for obj in s3.list_objects_v2(Bucket=TEST_SET_BUCKET).get("Contents", [])
        }

    assert keys == {"set1/input/invoice.pdf"}
    assert "created with 1 files" in capsys.readouterr().out


@pytest.mark.unit
def test_create_test_set_raises_when_the_marker_cannot_be_deleted(tmp_path, capsys):
    """A marker that cannot be removed after a complete upload is an error, not a warning.

    Same shape as the `generate-manifest` case. A bucket policy allowing `s3:PutObject`
    but not `s3:DeleteObject` leaves the `.uploading` marker in place, and the resolver
    skips any folder carrying it — so the test set is complete in S3 and invisible to
    the backend. That used to be a yellow warning followed by "created with 1 files"
    and a normal return, which is the one outcome a caller cannot act on: the state is
    unrecoverable without deleting that object, and the report said it worked.

    It now raises, and the message has to name the object to delete, because that is
    the only recovery. Both are asserted: an exception with an unhelpful message would
    leave the user where they started.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = _manifest_with(tmp_path, [(doc, "")])

    class NoDeleteObject:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def delete_object(self, **kwargs):
            raise RuntimeError("AccessDenied: s3:DeleteObject")

    real_client = boto3.client

    with mock_aws():
        real_client("s3", region_name="us-east-1").create_bucket(Bucket=TEST_SET_BUCKET)
        fake_s3 = NoDeleteObject(real_client("s3", region_name="us-east-1"))

        with patched_boto3(fake_s3=fake_s3), pytest.raises(RuntimeError) as failure:
            _create_test_set_from_manifest(
                str(manifest), "set1", "IDP", None, resources()
            )

        keys = {
            obj["Key"]
            for obj in real_client("s3", region_name="us-east-1")
            .list_objects_v2(Bucket=TEST_SET_BUCKET)
            .get("Contents", [])
        }

    message = str(failure.value)
    assert f"s3://{TEST_SET_BUCKET}/set1/.uploading" in message, message
    assert "invisible to the backend" in message, message
    assert "AccessDenied: s3:DeleteObject" in message, (
        "the underlying cause has to survive into the message"
    )

    output = capsys.readouterr().out
    assert "created with 1 files" not in output, (
        "success must not be reported for a test set the backend cannot see"
    )

    # The marker really is still there -- the delete failed -- and the input really did
    # arrive, so the raise is about visibility and not about a failed upload.
    assert keys == {"set1/.uploading", "set1/input/invoice.pdf"}, keys


@pytest.mark.unit
def test_create_test_set_warns_but_continues_when_it_cannot_clear(tmp_path, capsys):
    """A listing failure on the clear step is a warning; the upload still proceeds.

    Reached here by pointing at a bucket that does not exist, so both the list and the
    later put fail. The property being pinned is that the clear step alone does not
    abort — it is a tidy-up, and a brand-new test set has nothing to clear.
    """
    from idp_cli.cli import _create_test_set_from_manifest

    doc = tmp_path / "invoice.pdf"
    doc.write_text("pdf")
    manifest = _manifest_with(tmp_path, [(doc, "")])

    with mock_aws():
        with pytest.raises(Exception):
            _create_test_set_from_manifest(
                str(manifest), "set1", "IDP", None, {"TestSetBucket": "no-such-bucket"}
            )

    assert "Warning: Could not clear existing files:" in capsys.readouterr().out
