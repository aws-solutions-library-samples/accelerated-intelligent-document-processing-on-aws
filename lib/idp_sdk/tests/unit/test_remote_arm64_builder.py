# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The CodeBuild remote arm64 builder, against botocore Stubbers.

``idp_sdk/_core/remote_arm64_builder.py`` creates (or finds and reuses) a log group,
an IAM role and a CodeBuild project in the publishing account, runs one build per
image, streams its log, and downloads and checks the result. Every AWS call is
stubbed here, in order, so a test fails on any call the code makes that it does not
expect, and on any it expected but the code did not make.
"""

import datetime
import hashlib
import io
import json
import re
from pathlib import Path

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from idp_sdk._core import remote_arm64_builder as rab
from idp_sdk._core.images import BuildError, remote

pytestmark = pytest.mark.unit

ACCOUNT = "123456789012"
REGION = "us-west-2"
BUCKET = "artifacts-123456789012-us-west-2"
NAME = "idp-publish-arm64"
ROLE = f"{NAME}-{REGION}"
GROUP = f"/aws/codebuild/{NAME}"
GROUP_ARN = f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{GROUP}"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
TAGS = {rab.TAG_KEY: NAME, "idp:created-by": "idp-publish"}
BUILD_ID = f"{NAME}:0123-abcd"


class Clients:
    """One stubbed client per service, and the builder that uses them."""

    def __init__(self, partition="aws"):
        session = boto3.session.Session(
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="EXAMPLEKEYEXAMPLEKEYEXAMPLEKEYEXAMPLEKEY",
            region_name=REGION,
        )
        self.clients = {
            s: session.client(s, region_name=REGION)
            for s in ("logs", "iam", "codebuild", "s3")
        }
        self.stubs = {s: Stubber(c) for s, c in self.clients.items()}
        self.sleeps: list[float] = []
        self.now = [0.0]
        self.partition = partition
        self.identity_calls = 0
        # The transfer manager's upload_file and download_file run their own
        # concurrent part calls, which a Stubber's ordered queue cannot describe;
        # they are recorded fakes, and every other S3 call is stubbed.
        self.uploads: list[tuple] = []
        self.downloads: list[tuple] = []
        self.download_bytes = TAR
        s3 = self.clients["s3"]
        s3.upload_file = self._upload
        s3.download_file = self._download
        self.clients["sts"] = self

    def get_caller_identity(self):
        self.identity_calls += 1
        return {
            "Account": ACCOUNT,
            "Arn": f"arn:{self.partition}:sts::{ACCOUNT}:assumed-role/r/s",
        }

    def _upload(self, filename, bucket, key, ExtraArgs=None):  # noqa: N803 - boto3's
        self.uploads.append((bucket, key, ExtraArgs, Path(filename).read_bytes()))

    def _download(self, bucket, key, filename, ExtraArgs=None):  # noqa: N803 - boto3's
        self.downloads.append((bucket, key, ExtraArgs))
        Path(filename).write_bytes(self.download_bytes)

    def builder(self, **kwargs):
        kwargs.setdefault("environ", {})
        return rab.CodeBuildArm64Builder(
            REGION,
            BUCKET,
            clients=self.clients,
            sleep=self._sleep,
            clock=lambda: self.now[0],
            **kwargs,
        )

    def _sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now[0] += seconds

    def __getattr__(self, service):
        return self.__dict__["stubs"][service]

    def __enter__(self):
        for stub in self.stubs.values():
            stub.activate()
        return self

    def __exit__(self, *exc):
        for stub in self.stubs.values():
            stub.deactivate()
        if exc[0] is None:
            for stub in self.stubs.values():
                stub.assert_no_pending_responses()


def _tags_list(tags, key="Key", value="Value"):
    return [{key: k, value: v} for k, v in tags.items()]


def _role(tags=None):
    return {
        "Role": {
            "Path": "/",
            "RoleName": ROLE,
            "RoleId": "AROAEXAMPLEEXAMPLE",
            "Arn": ROLE_ARN,
            "CreateDate": datetime.datetime(2026, 12, 18),
            "Tags": _tags_list(TAGS if tags is None else tags),
        }
    }


def expect_fresh_setup(c: Clients, propagation_retries=0):
    c.logs.add_response("create_log_group", {}, {"logGroupName": GROUP, "tags": TAGS})
    c.logs.add_response(
        "put_retention_policy",
        {},
        {"logGroupName": GROUP, "retentionInDays": rab.LOG_RETENTION_DAYS},
    )
    c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
    c.iam.add_response(
        "create_role",
        _role(),
        {
            "RoleName": ROLE,
            "AssumeRolePolicyDocument": ANY,
            "Description": ANY,
            "MaxSessionDuration": 3600,
            "Tags": _tags_list(TAGS),
        },
    )
    expect_role_policies(c)
    c.codebuild.add_response("batch_get_projects", {"projects": []}, {"names": [NAME]})
    for _ in range(propagation_retries):
        c.codebuild.add_client_error(
            "create_project",
            "InvalidInputException",
            "CodeBuild is not authorized to perform: sts:AssumeRole on role",
        )
    c.codebuild.add_response("create_project", {"project": {"name": NAME}}, ANY_PROJECT)


ANY_PROJECT = {
    k: ANY
    for k in (
        "name",
        "description",
        "source",
        "artifacts",
        "environment",
        "serviceRole",
        "timeoutInMinutes",
        "queuedTimeoutInMinutes",
        "logsConfig",
        "tags",
    )
}


def expect_role_policies(c: Clients, kms_rules=None):
    expect_bucket_encryption(c, kms_rules)
    c.iam.add_response(
        "update_assume_role_policy", {}, {"RoleName": ROLE, "PolicyDocument": ANY}
    )
    c.iam.add_response(
        "put_role_policy",
        {},
        {"RoleName": ROLE, "PolicyName": "logs", "PolicyDocument": ANY},
    )
    c.iam.add_response(
        "put_role_policy",
        {},
        {"RoleName": ROLE, "PolicyName": ANY, "PolicyDocument": ANY},
    )


def expect_bucket_encryption(c: Clients, rules=None):
    """The bucket's default encryption: SSE-S3 unless ``rules`` says otherwise."""
    c.s3.add_response(
        "get_bucket_encryption",
        {
            "ServerSideEncryptionConfiguration": {
                "Rules": rules
                or [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
            }
        },
        {"Bucket": BUCKET},
    )


def expect_reuse(c: Clients):
    c.logs.add_client_error("create_log_group", "ResourceAlreadyExistsException")
    c.logs.add_response(
        "list_tags_for_resource", {"tags": TAGS}, {"resourceArn": GROUP_ARN}
    )
    c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
    c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
    expect_role_policies(c)
    c.codebuild.add_response(
        "batch_get_projects",
        {"projects": [{"name": NAME, "tags": _tags_list(TAGS, "key", "value")}]},
        {"names": [NAME]},
    )
    update = {k: v for k, v in ANY_PROJECT.items() if k != "tags"}
    c.codebuild.add_response("update_project", {"project": {"name": NAME}}, update)


ANY_RETENTION = {"logGroupName": GROUP, "retentionInDays": rab.LOG_RETENTION_DAYS}


# --------------------------------------------------------------------------- #
# Create, reuse, and never touching what is not ours
# --------------------------------------------------------------------------- #


def test_a_first_build_creates_the_log_group_role_and_project():
    with Clients() as c:
        expect_fresh_setup(c)
        logged: list[str] = []
        c.builder().ensure(logged.append)
    assert any("created IAM role" in line for line in logged)
    assert any("created CodeBuild project" in line for line in logged)


def test_a_new_role_that_is_not_yet_assumable_is_retried():
    with Clients() as c:
        expect_fresh_setup(c, propagation_retries=2)
        c.builder().ensure(lambda _l: None)
    assert c.sleeps == [rab.ROLE_PROPAGATION_SECONDS] * 2


def test_a_second_publish_reuses_and_updates_what_exists():
    with Clients() as c:
        expect_reuse(c)
        logged: list[str] = []
        builder = c.builder()
        builder.ensure(logged.append)
        builder.ensure(logged.append)  # once per builder: no second round of calls
    assert not any("created" in line for line in logged)


def test_a_role_created_concurrently_by_another_publish_is_used():
    with Clients() as c:
        c.logs.add_response(
            "create_log_group", {}, {"logGroupName": GROUP, "tags": TAGS}
        )
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
        c.iam.add_client_error(
            "create_role", "EntityAlreadyExists", http_status_code=409
        )
        c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
        expect_role_policies(c)
        c.codebuild.add_response(
            "batch_get_projects", {"projects": []}, {"names": [NAME]}
        )
        c.codebuild.add_client_error("create_project", "ResourceAlreadyExistsException")
        c.codebuild.add_response(
            "batch_get_projects",
            {"projects": [{"name": NAME, "tags": _tags_list(TAGS, "key", "value")}]},
            {"names": [NAME]},
        )
        c.codebuild.add_response("update_project", {"project": {"name": NAME}}, None)
        c.builder().ensure(lambda _l: None)


def test_a_log_group_of_that_name_not_created_here_is_left_alone():
    with Clients() as c:
        c.logs.add_client_error("create_log_group", "ResourceAlreadyExistsException")
        c.logs.add_response(
            "list_tags_for_resource",
            {"tags": {"team": "x"}},
            {"resourceArn": GROUP_ARN},
        )
        with pytest.raises(
            BuildError, match="log group .* was not created by the remote"
        ):
            c.builder().ensure(lambda _l: None)
    # No retention change, no IAM call, no CodeBuild call (the Stubber would fail).


def test_a_role_of_that_name_not_created_here_is_left_alone():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_response("get_role", _role(tags={}), {"RoleName": ROLE})
        with pytest.raises(BuildError, match=f"IAM role {ROLE} already exists"):
            c.builder().ensure(lambda _l: None)


def test_a_project_of_that_name_not_created_here_is_left_alone():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
        expect_role_policies(c)
        c.codebuild.add_response(
            "batch_get_projects", {"projects": [{"name": NAME, "tags": []}]}, None
        )
        with pytest.raises(BuildError, match="IDP_REMOTE_ARM64_BUILDER_NAME"):
            c.builder().ensure(lambda _l: None)


def test_a_denied_create_names_the_permissions_and_the_alternatives():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
        c.iam.add_client_error("create_role", "AccessDenied", http_status_code=403)
        with pytest.raises(BuildError) as raised:
            c.builder().ensure(lambda _l: None)
    message = str(raised.value)
    for text in (
        "iam:CreateRole",
        "codebuild:StartBuild",
        "IDP_SKIP_DOCKERFILE_IMAGES=1",
        # The remedy that needs no IAM write at all.
        rab.ROLE_VARIABLE,
        "iam-roles/publisher",
        rab.BOUNDARY_VARIABLE,
    ):
        assert text in message


@pytest.mark.parametrize("name", ["1bad", "has space", "x" * 41, ""])
def test_a_bad_name_is_refused_before_any_call(name):
    with pytest.raises(BuildError, match="must start with a letter"):
        rab.CodeBuildArm64Builder(REGION, BUCKET, name=name or " ", environ={})


def test_the_name_and_compute_type_come_from_the_environment():
    builder = rab.CodeBuildArm64Builder(
        REGION,
        BUCKET,
        environ={
            rab.NAME_VARIABLE: "rab-test",
            rab.COMPUTE_VARIABLE: "BUILD_GENERAL1_XLARGE",
        },
    )
    assert (builder.name, builder.role_name, builder.log_group) == (
        "rab-test",
        f"rab-test-{REGION}",
        "/aws/codebuild/rab-test",
    )
    assert builder.compute_type == "BUILD_GENERAL1_XLARGE"


# --------------------------------------------------------------------------- #
# Least privilege
# --------------------------------------------------------------------------- #


def _actions(policy):
    found = []
    for statement in policy["Statement"]:
        actions = statement["Action"]
        found += [actions] if isinstance(actions, str) else actions
    return found


@pytest.mark.parametrize("partition", ["aws", "aws-us-gov"])
def test_the_role_reaches_only_its_log_group_and_its_staging_prefix(partition):
    with Clients(partition) as c:
        builder = c.builder()
        trust = builder.trust_policy()
        logs = builder.logs_policy()
        staging = builder.staging_policy()

    (statement,) = trust["Statement"]
    assert statement["Principal"] == {"Service": "codebuild.amazonaws.com"}
    assert statement["Condition"]["StringEquals"] == {"aws:SourceAccount": ACCOUNT}
    assert statement["Condition"]["ArnLike"] == {
        "aws:SourceArn": f"arn:{partition}:codebuild:{REGION}:{ACCOUNT}:project/{NAME}"
    }

    group = f"arn:{partition}:logs:{REGION}:{ACCOUNT}:log-group:{GROUP}"
    assert logs["Statement"][0]["Resource"] == [group, f"{group}:*"]
    assert sorted(_actions(logs)) == ["logs:CreateLogStream", "logs:PutLogEvents"]

    prefix = f"arn:{partition}:s3:::{BUCKET}/{rab.STAGING_PREFIX}"
    assert {s["Action"]: s["Resource"] for s in staging["Statement"]} == {
        "s3:GetObject": f"{prefix}/*/input/*",
        "s3:PutObject": f"{prefix}/*/output/*",
    }
    every = _actions(logs) + _actions(staging)
    assert not [a for a in every if a.split(":")[0] in ("ecr", "kms", "iam", "sts")]
    assert not [a for a in every if "*" in a]
    assert all(s["Effect"] == "Allow" for s in logs["Statement"] + staging["Statement"])


def test_each_bucket_gets_its_own_policy_so_publishes_do_not_overwrite_each_other():
    a = rab.CodeBuildArm64Builder(REGION, "bucket-a", environ={})
    b = rab.CodeBuildArm64Builder(REGION, "bucket-b", environ={})
    assert a.staging_policy_name() != b.staging_policy_name()
    assert a.staging_policy_name().startswith("staging-")


def test_the_project_is_privileged_arm64_with_no_source_or_artifacts():
    builder = rab.CodeBuildArm64Builder(REGION, BUCKET, environ={})
    definition = builder.project_definition(ROLE_ARN)
    environment = definition["environment"]
    assert environment["type"] == "ARM_CONTAINER"
    assert environment["image"] == rab.BUILD_IMAGE
    assert environment["image"].endswith(":3.0")
    assert environment["privilegedMode"] is True
    assert definition["source"] == {"type": "NO_SOURCE", "buildspec": remote.BUILDSPEC}
    assert definition["artifacts"] == {"type": "NO_ARTIFACTS"}
    assert definition["logsConfig"]["cloudWatchLogs"]["groupName"] == GROUP
    assert definition["timeoutInMinutes"] == rab.MAX_BUILD_MINUTES == 2160


# --------------------------------------------------------------------------- #
# One build
# --------------------------------------------------------------------------- #


def _request(tmp_path, timeout=600):
    context = tmp_path / "ctx"
    context.mkdir(exist_ok=True)
    (context / "Dockerfile").write_text("FROM x\n")
    return remote.RemoteBuildRequest(
        key="f/decider",
        context=context,
        contexts={},
        command=("docker", "buildx", "build", str(remote.REMOTE_CONTEXT)),
        buildkit_image="docker.io/moby/buildkit:v0.35.2@sha256:" + "a" * 64,
        timeout_minutes=timeout,
    )


TAR = b"an oci tarball's bytes"


def _result_json(**changes):
    document = {
        "schemaVersion": 1,
        "tarSha256": hashlib.sha256(TAR).hexdigest(),
        "tarBytes": len(TAR),
        "manifestDigest": "sha256:" + "d" * 64,
        "buildkitVersion": "v0.35.2",
    }
    document.update(changes)
    return json.dumps(document).encode()


def _body(data: bytes):
    return StreamingBody(io.BytesIO(data), len(data))


def _build(status, phases=None, complete=True, stream="stream-1"):
    build = {
        "id": BUILD_ID,
        "buildComplete": complete,
        "buildStatus": status,
        "logs": {"groupName": GROUP, **({"streamName": stream} if stream else {})},
        "startTime": datetime.datetime(2026, 12, 18, 10, 0, 0),
        "endTime": datetime.datetime(2026, 12, 18, 10, 9, 30),
    }
    if phases is not None:
        build["phases"] = phases
    return {"builds": [build]}


def expect_upload_and_start(c: Clients, minutes):
    c.codebuild.add_response(
        "start_build",
        {"build": {"id": BUILD_ID}},
        {
            "projectName": NAME,
            "timeoutInMinutesOverride": minutes,
            "environmentVariablesOverride": ANY,
        },
    )


def expect_logs(c: Clients, lines, token="t1"):
    """One poll of the log tail: a page of events (ids 0, 1, ...)."""
    c.logs.add_response(
        "filter_log_events",
        {
            "events": [
                {"eventId": f"e{i}", "timestamp": 1000 + i, "message": m + "\n"}
                for i, m in enumerate(lines)
            ]
        },
        {"logGroupName": GROUP, "logStreamNames": ["stream-1"], "startTime": ANY},
    )


def expect_quiet_logs(c: Clients, token="t1"):
    """A poll that finds nothing new."""
    c.logs.add_response(
        "filter_log_events",
        {"events": []},
        {"logGroupName": GROUP, "logStreamNames": ["stream-1"], "startTime": ANY},
    )


def expect_cleanup(c: Clients):
    c.s3.add_response(
        "delete_objects",
        {},
        {
            "Bucket": BUCKET,
            "Delete": {"Objects": ANY, "Quiet": True},
            "ExpectedBucketOwner": ACCOUNT,
        },
    )


def expect_download(c: Clients, result=None, tar=TAR):
    c.s3.add_response(
        "get_object",
        {"Body": _body(result or _result_json())},
        {"Bucket": BUCKET, "Key": ANY, "ExpectedBucketOwner": ACCOUNT},
    )
    c.download_bytes = tar


def _ready(builder):
    builder._ready = True  # the setup calls are covered above
    return builder


def test_a_build_streams_its_log_downloads_and_checks_the_image(tmp_path):
    output = tmp_path / "image.oci.tar"
    logged: list[str] = []
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response(
            "batch_get_builds",
            _build("IN_PROGRESS", complete=False),
            {"ids": [BUILD_ID]},
        )
        expect_logs(c, ["#1 building", "#2 RUN make"])
        c.codebuild.add_response("batch_get_builds", _build("SUCCEEDED"), None)
        expect_quiet_logs(c)
        expect_quiet_logs(c)
        expect_download(c)
        expect_cleanup(c)
        result = builder.build(_request(tmp_path), output, logged.append)

    assert output.read_bytes() == TAR
    assert result.build_id == BUILD_ID
    assert result.manifest_digest == "sha256:" + "d" * 64
    assert result.details["buildSeconds"] == 570
    assert "  [codebuild f/decider] #2 RUN make" in logged
    assert any(f"CodeBuild build {BUILD_ID} started" in line for line in logged)
    assert c.sleeps == [rab.POLL_SECONDS]


@pytest.mark.parametrize(("asked", "sent"), [(600, 600), (1, 5), (5000, 2160)])
def test_the_build_timeout_is_the_images_within_codebuilds_limits(
    tmp_path, asked, sent
):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, sent)
        c.codebuild.add_response(
            "batch_get_builds", _build("FAILED", stream=None), None
        )
        expect_cleanup(c)
        with pytest.raises(BuildError):
            builder.build(
                _request(tmp_path, asked), tmp_path / "o.tar", lambda _l: None
            )


def test_a_build_that_completed_unsuccessfully_is_not_stopped(tmp_path):
    """Seen live: a failed build was 'stopped' after it had already completed."""
    calls: list[str] = []
    with Clients() as c:
        c.clients["codebuild"].meta.events.register(
            "before-call.codebuild.*",
            lambda model, **_: calls.append(model.name),
        )
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response(
            "batch_get_builds", _build("FAILED", stream=None), None
        )
        expect_cleanup(c)
        logged: list[str] = []
        with pytest.raises(BuildError, match="ended FAILED"):
            builder.build(_request(tmp_path), tmp_path / "o.tar", logged.append)
    assert "StopBuild" not in calls
    assert not any("stopped CodeBuild" in line for line in logged)


def test_a_failed_build_names_its_id_phase_and_last_log_lines(tmp_path):
    phases = [
        {"phaseType": "SUBMITTED", "phaseStatus": "SUCCEEDED"},
        {
            "phaseType": "BUILD",
            "phaseStatus": "FAILED",
            "contexts": [
                {"statusCode": "COMMAND_EXECUTION_ERROR", "message": "exit 139"}
            ],
        },
    ]
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response("batch_get_builds", _build("FAILED", phases), None)
        expect_logs(c, ["converting the model", "Segmentation fault"])
        expect_quiet_logs(c)
        expect_cleanup(c)
        with pytest.raises(BuildError) as raised:
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)
    message = str(raised.value)
    assert f"CodeBuild build {BUILD_ID} of image f/decider ended FAILED" in message
    assert "in phase BUILD (exit 139)" in message
    assert "Segmentation fault" in message
    assert f"group {GROUP}, stream stream-1" in message


def test_a_downloaded_image_with_other_bytes_is_refused(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response(
            "batch_get_builds", _build("SUCCEEDED", stream=None), None
        )
        expect_download(c, tar=b"x" * len(TAR))
        expect_cleanup(c)
        with pytest.raises(
            BuildError, match=f"build {BUILD_ID}: the downloaded image hashes"
        ):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)


def test_a_succeeded_build_without_a_result_names_the_build(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response(
            "batch_get_builds", _build("SUCCEEDED", stream=None), None
        )
        c.s3.add_client_error("get_object", "NoSuchKey", http_status_code=404)
        expect_cleanup(c)
        with pytest.raises(
            BuildError, match=f"build {BUILD_ID} succeeded but its result"
        ):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)


def test_a_build_that_outlives_the_wait_is_stopped_and_named(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT, poll_seconds=7000))
        expect_upload_and_start(c, 30)
        for _ in range(2):
            c.codebuild.add_response(
                "batch_get_builds",
                _build("IN_PROGRESS", complete=False, stream=None),
                None,
            )
        c.codebuild.add_response(
            "stop_build", {"build": {"id": BUILD_ID}}, {"id": BUILD_ID}
        )
        expect_cleanup(c)
        logged: list[str] = []
        with pytest.raises(
            BuildError, match=f"build {BUILD_ID} of f/decider did not finish"
        ):
            builder.build(_request(tmp_path, 30), tmp_path / "o.tar", logged.append)
    assert any(f"stopped CodeBuild build {BUILD_ID}" in line for line in logged)


def test_an_interrupted_wait_stops_the_build_and_removes_the_staged_objects(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response(
            "batch_get_builds", _build("IN_PROGRESS", complete=False, stream=None), None
        )
        c.codebuild.add_response("stop_build", {"build": {"id": BUILD_ID}}, None)
        expect_cleanup(c)

        def interrupt(_seconds):
            raise KeyboardInterrupt

        builder._sleep = interrupt
        with pytest.raises(KeyboardInterrupt):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)


def test_a_denied_start_names_the_permissions(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        c.codebuild.add_client_error("start_build", "AccessDeniedException")
        expect_cleanup(c)
        with pytest.raises(BuildError, match="codebuild:StartBuild"):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)


def test_a_staged_object_is_named_by_the_image_and_a_fresh_token(tmp_path):
    seen = {}
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        c.codebuild.add_client_error("start_build", "AccessDeniedException")
        c.s3.add_response("delete_objects", {}, None)

        def record(params, **_):
            if "Delete" in params:
                seen["keys"] = [o["Key"] for o in params["Delete"]["Objects"]]

        c.clients["s3"].meta.events.register(
            "provide-client-params.s3.DeleteObjects", record
        )
        with pytest.raises(BuildError):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)
    (input_key, tar_key, result_key) = seen["keys"]
    assert input_key.startswith(f"{rab.STAGING_PREFIX}/f-decider-")
    assert input_key.endswith("/input/build-input.tar.gz")
    assert tar_key.endswith("/output/image.oci.tar")
    assert result_key.endswith("/output/result.json")


def test_a_log_stream_not_yet_created_is_waited_for_quietly(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        expect_upload_and_start(c, 600)
        c.codebuild.add_response("batch_get_builds", _build("FAILED"), None)
        c.logs.add_client_error("filter_log_events", "ResourceNotFoundException")
        c.logs.add_client_error("filter_log_events", "ResourceNotFoundException")
        expect_cleanup(c)
        with pytest.raises(BuildError, match="no log lines were read"):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)


# --------------------------------------------------------------------------- #
# Teardown
# --------------------------------------------------------------------------- #


def test_delete_removes_only_what_it_tagged():
    with Clients() as c:
        c.codebuild.add_response(
            "batch_get_projects",
            {"projects": [{"name": NAME, "tags": _tags_list(TAGS, "key", "value")}]},
            {"names": [NAME]},
        )
        c.codebuild.add_response("delete_project", {}, {"name": NAME})
        c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
        c.iam.add_response(
            "list_role_policies",
            {"PolicyNames": ["logs", "staging-x"], "IsTruncated": False},
            {"RoleName": ROLE},
        )
        c.iam.add_response(
            "delete_role_policy", {}, {"RoleName": ROLE, "PolicyName": "logs"}
        )
        c.iam.add_response(
            "delete_role_policy", {}, {"RoleName": ROLE, "PolicyName": "staging-x"}
        )
        c.iam.add_response("delete_role", {}, {"RoleName": ROLE})
        c.logs.add_response(
            "list_tags_for_resource", {"tags": TAGS}, {"resourceArn": GROUP_ARN}
        )
        c.logs.add_response("delete_log_group", {}, {"logGroupName": GROUP})
        removed = c.builder().delete(lambda _l: None)
    assert removed == [
        f"CodeBuild project {NAME}",
        f"IAM role {ROLE}",
        f"log group {GROUP}",
    ]


def test_delete_refuses_a_foreign_role_and_deletes_nothing_after_it():
    with Clients() as c:
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.iam.add_response("get_role", _role(tags={"owner": "someone"}), None)
        with pytest.raises(BuildError, match="left alone") as raised:
            c.builder().delete(lambda _l: None)
    # A role the publisher-role template created is the likely foreign one.
    assert rab.ROLE_VARIABLE in str(raised.value)


def test_delete_with_nothing_there_removes_nothing():
    with Clients() as c:
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
        c.logs.add_client_error("list_tags_for_resource", "ResourceNotFoundException")
        assert c.builder().delete(lambda _l: None) == []


def test_delete_can_sweep_staged_objects_left_by_an_interrupted_publish():
    with Clients() as c:
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
        c.logs.add_client_error("list_tags_for_resource", "ResourceNotFoundException")
        c.s3.add_response(
            "list_objects_v2",
            {
                "Contents": [{"Key": f"{rab.STAGING_PREFIX}/k/input/x"}],
                "IsTruncated": False,
            },
            {"Bucket": BUCKET, "Prefix": f"{rab.STAGING_PREFIX}/"},
        )
        c.s3.add_response(
            "delete_objects",
            {},
            {
                "Bucket": BUCKET,
                "Delete": {
                    "Objects": [{"Key": f"{rab.STAGING_PREFIX}/k/input/x"}],
                    "Quiet": True,
                },
            },
        )
        c.s3.add_response(
            "list_multipart_uploads",
            {
                "Uploads": [
                    {
                        "Key": f"{rab.STAGING_PREFIX}/k/output/image.oci.tar",
                        "UploadId": "u1",
                    }
                ],
                "IsTruncated": False,
            },
            {"Bucket": BUCKET, "Prefix": f"{rab.STAGING_PREFIX}/"},
        )
        c.s3.add_response(
            "abort_multipart_upload",
            {},
            {
                "Bucket": BUCKET,
                "Key": f"{rab.STAGING_PREFIX}/k/output/image.oci.tar",
                "UploadId": "u1",
            },
        )
        removed = c.builder().delete(lambda _l: None, sweep_bucket=True)
    assert removed == [
        f"1 staged objects in s3://{BUCKET}",
        f"1 unfinished staged uploads in s3://{BUCKET}",
    ]


def _sweep_prelude(c):
    c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
    c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
    c.logs.add_client_error("list_tags_for_resource", "ResourceNotFoundException")
    c.s3.add_response(
        "list_objects_v2",
        {
            "Contents": [{"Key": f"{rab.STAGING_PREFIX}/k/input/x"}],
            "IsTruncated": False,
        },
        None,
    )


def test_a_sweep_that_s3_refuses_is_an_error_not_a_report():
    with Clients() as c:
        _sweep_prelude(c)
        c.s3.add_client_error("delete_objects", "AccessDenied", http_status_code=403)
        with pytest.raises(BuildError, match="could not delete staged objects"):
            c.builder().delete(lambda _l: None, sweep_bucket=True)


def test_a_sweep_with_a_key_s3_did_not_delete_names_it():
    with Clients() as c:
        _sweep_prelude(c)
        c.s3.add_response(
            "delete_objects",
            {
                "Errors": [
                    {"Key": "idp-remote-arm64-builds/k/input/x", "Code": "AccessDenied"}
                ]
            },
            None,
        )
        with pytest.raises(
            BuildError, match="1 staged object.*k/input/x: AccessDenied"
        ):
            c.builder().delete(lambda _l: None, sweep_bucket=True)


# --------------------------------------------------------------------------- #
# Permissions boundary, policy size, staging token, stop failures
# --------------------------------------------------------------------------- #

BOUNDARY = f"arn:aws:iam::{ACCOUNT}:policy/required-boundary"


def test_a_new_role_gets_the_permissions_boundary_asked_for():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
        role = _role()
        role["Role"]["PermissionsBoundary"] = {
            "PermissionsBoundaryType": "Policy",
            "PermissionsBoundaryArn": BOUNDARY,
        }
        c.iam.add_response(
            "create_role",
            role,
            {
                "RoleName": ROLE,
                "AssumeRolePolicyDocument": ANY,
                "Description": ANY,
                "MaxSessionDuration": 3600,
                "Tags": _tags_list(TAGS),
                "PermissionsBoundary": BOUNDARY,
            },
        )
        expect_role_policies(c)
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.codebuild.add_response("create_project", {"project": {"name": NAME}}, None)
        c.builder(environ={rab.BOUNDARY_VARIABLE: BOUNDARY}).ensure(lambda _l: None)


def test_an_existing_role_is_given_the_boundary_when_it_lacks_it():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
        c.iam.add_response(
            "put_role_permissions_boundary",
            {},
            {"RoleName": ROLE, "PermissionsBoundary": BOUNDARY},
        )
        expect_role_policies(c)
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.codebuild.add_response("create_project", {"project": {"name": NAME}}, None)
        c.builder(permissions_boundary=BOUNDARY).ensure(lambda _l: None)


@pytest.mark.parametrize("value", ["not-an-arn", "arn:aws:iam::1:role/x"])
def test_a_boundary_that_is_not_a_policy_arn_is_refused(value):
    with pytest.raises(BuildError, match="IDP_REMOTE_ARM64_PERMISSIONS_BOUNDARY"):
        rab.CodeBuildArm64Builder(
            REGION, BUCKET, environ={rab.BOUNDARY_VARIABLE: value}
        )


def test_a_role_at_the_inline_policy_size_limit_names_the_delete_command():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
        c.iam.add_response("update_assume_role_policy", {}, None)
        c.iam.add_response("put_role_policy", {}, None)
        expect_bucket_encryption(c)
        c.iam.add_client_error("put_role_policy", "LimitExceeded", http_status_code=409)
        with pytest.raises(BuildError, match="size limit.*remote_arm64_builder delete"):
            c.builder().ensure(lambda _l: None)


def test_the_staging_token_is_unguessable(tmp_path):
    seen = {}
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        c.codebuild.add_client_error("start_build", "AccessDeniedException")
        c.s3.add_response("delete_objects", {}, None)

        def record(params, **_):
            if "Delete" in params:
                seen["key"] = params["Delete"]["Objects"][0]["Key"]

        c.clients["s3"].meta.events.register(
            "provide-client-params.s3.DeleteObjects", record
        )
        with pytest.raises(BuildError):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)
    token = seen["key"].split("/")[1]
    assert re.fullmatch(r"f-decider-[0-9a-f]{32}", token), token


def test_a_build_that_cannot_be_stopped_says_it_may_still_be_running(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT, poll_seconds=7000))
        expect_upload_and_start(c, 30)
        for _ in range(2):
            c.codebuild.add_response(
                "batch_get_builds",
                _build("IN_PROGRESS", complete=False, stream=None),
                None,
            )
        c.codebuild.add_client_error("stop_build", "AccessDeniedException")
        expect_cleanup(c)
        logged: list[str] = []
        with pytest.raises(BuildError, match="did not finish.*stopping it"):
            builder.build(_request(tmp_path, 30), tmp_path / "o.tar", logged.append)
    assert any(
        f"could not stop CodeBuild build {BUILD_ID}, which may still be running" in line
        for line in logged
    )


def test_the_delete_command_reports_a_refusal(monkeypatch, capsys):
    class Refusing:
        name = NAME

        def __init__(self, *a, **k):
            pass

        def delete(self, **_k):
            raise BuildError("the IAM role x already exists and was not created by it")

    monkeypatch.setattr(rab, "CodeBuildArm64Builder", Refusing)
    assert rab.main(["delete", "--region", REGION]) == 1
    assert "not created by it" in capsys.readouterr().err


def test_the_delete_command_says_when_there_is_nothing(monkeypatch, capsys):
    class Empty:
        name = NAME

        def __init__(self, *a, **k):
            self.kwargs = k

        def delete(self, **_k):
            return []

    monkeypatch.setattr(rab, "CodeBuildArm64Builder", Empty)
    assert rab.main(["delete", "--region", REGION, "--bucket", BUCKET]) == 0
    assert "nothing to remove" in capsys.readouterr().out


def test_delete_checks_every_tag_before_deleting_anything():
    """A foreign role refuses the delete with the (ours) project still in place."""
    with Clients() as c:
        c.codebuild.add_response(
            "batch_get_projects",
            {"projects": [{"name": NAME, "tags": _tags_list(TAGS, "key", "value")}]},
            None,
        )
        c.iam.add_response("get_role", _role(tags={"owner": "someone"}), None)
        # No delete_project is queued: the Stubber fails if it is called.
        with pytest.raises(BuildError, match="left alone"):
            c.builder().delete(lambda _l: None)


def test_an_aws_managed_policy_is_accepted_as_a_boundary():
    arn = "arn:aws:iam::aws:policy/PowerUserAccess"
    builder = rab.CodeBuildArm64Builder(
        REGION, BUCKET, environ={rab.BOUNDARY_VARIABLE: arn}
    )
    assert builder.permissions_boundary == arn


def test_a_denied_role_create_suggests_the_boundary_variable():
    with Clients() as c:
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_client_error("get_role", "NoSuchEntity", http_status_code=404)
        c.iam.add_client_error("create_role", "AccessDenied", http_status_code=403)
        with pytest.raises(BuildError, match=rab.BOUNDARY_VARIABLE):
            c.builder().ensure(lambda _l: None)


def test_the_own_account_owner_is_resolved_from_the_credentials():
    with Clients() as c:
        builder = c.builder(expected_bucket_owner=rab.OWN_ACCOUNT)
        assert builder._s3_extra() == {"ExpectedBucketOwner": ACCOUNT}


def test_cancel_from_another_thread_stops_a_waiting_build(tmp_path):
    """The engine runs build() on a worker thread, where an interrupt never
    arrives, and calls cancel() from the interrupted thread instead."""
    import threading
    import time

    with Clients() as c:
        builder = _ready(
            rab.CodeBuildArm64Builder(
                REGION,
                BUCKET,
                clients=c.clients,
                expected_bucket_owner=ACCOUNT,
                environ={},
                poll_seconds=600,  # the real event wait, interrupted by cancel()
            )
        )
        expect_upload_and_start(c, 600)
        c.codebuild.add_response(
            "batch_get_builds",
            _build("IN_PROGRESS", complete=False, stream=None),
            None,
        )
        c.codebuild.add_response(
            "stop_build", {"build": {"id": BUILD_ID}}, {"id": BUILD_ID}
        )
        expect_cleanup(c)
        logged: list[str] = []
        outcome: dict = {}

        def run():
            try:
                builder.build(_request(tmp_path), tmp_path / "o.tar", logged.append)
            except BuildError as error:
                outcome["error"] = str(error)

        worker = threading.Thread(target=run)
        worker.start()
        deadline = time.monotonic() + 30
        while not any("started" in line for line in logged):
            assert time.monotonic() < deadline, logged
            time.sleep(0.05)
        began = time.monotonic()
        builder.cancel()
        worker.join(30)
        assert not worker.is_alive()
        assert time.monotonic() - began < 10  # woke at once, not after 600 s
    assert "was cancelled" in outcome["error"]
    assert any(f"stopped CodeBuild build {BUILD_ID}" in line for line in logged)


def test_a_cancel_during_the_upload_starts_no_build(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))

        def upload_then_cancel(*args, **kwargs):
            c._upload(*args, **kwargs)
            builder.cancel()

        c.clients["s3"].upload_file = upload_then_cancel
        expect_cleanup(c)  # and no start_build: the Stubber fails if it is called
        with pytest.raises(BuildError, match="was cancelled"):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)
    assert len(c.uploads) == 1


def test_the_delete_sweep_requires_the_bucket_to_be_this_accounts(monkeypatch):
    made = {}

    class Recording:
        name = NAME

        def __init__(self, *args, **kwargs):
            made["kwargs"] = kwargs

        def delete(self, **_k):
            return []

    monkeypatch.setattr(rab, "CodeBuildArm64Builder", Recording)
    rab.main(["delete", "--region", REGION, "--bucket", BUCKET])
    assert made["kwargs"]["expected_bucket_owner"] == rab.OWN_ACCOUNT
    rab.main(["delete", "--region", REGION])
    assert made["kwargs"]["expected_bucket_owner"] is None


def test_a_cancelled_builder_starts_no_new_build(tmp_path):
    with Clients() as c:
        builder = _ready(c.builder(expected_bucket_owner=ACCOUNT))
        builder.cancel()
        with pytest.raises(BuildError, match="was cancelled"):
            builder.build(_request(tmp_path), tmp_path / "o.tar", lambda _l: None)


# --------------------------------------------------------------------------- #
# A bucket encrypted with a customer managed key; private ECR images
# --------------------------------------------------------------------------- #

KEY_ARN = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab"


def _staging_document(c: Clients) -> dict:
    """The staging policy the builder put, read back from the stubbed call."""
    seen = {}

    def record(params, **_):
        if params.get("PolicyName", "").startswith("staging-"):
            seen["doc"] = json.loads(params["PolicyDocument"])

    c.clients["iam"].meta.events.register(
        "provide-client-params.iam.PutRolePolicy", record
    )
    return seen


def _ensure_existing(c: Clients, rules) -> None:
    c.logs.add_response("create_log_group", {}, None)
    c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
    c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
    expect_role_policies(c, rules)
    c.codebuild.add_response(
        "batch_get_projects",
        {"projects": [{"name": NAME, "tags": _tags_list(TAGS, "key", "value")}]},
        None,
    )
    c.codebuild.add_response("update_project", {"project": {"name": NAME}}, None)


def _kms_rule(key):
    return [
        {
            "ApplyServerSideEncryptionByDefault": {
                "SSEAlgorithm": "aws:kms",
                "KMSMasterKeyID": key,
            }
        }
    ]


def test_a_bucket_with_a_customer_key_grants_that_key_through_s3_only():
    with Clients() as c:
        seen = _staging_document(c)
        _ensure_existing(c, _kms_rule(KEY_ARN))
        c.builder().ensure(lambda _l: None)
    (statement,) = [
        s for s in seen["doc"]["Statement"] if s["Sid"].startswith("UseTheBucketKey")
    ]
    assert statement["Resource"] == KEY_ARN
    assert sorted(statement["Action"]) == ["kms:Decrypt", "kms:GenerateDataKey"]
    assert statement["Condition"] == {
        "StringEquals": {"kms:ViaService": f"s3.{REGION}.amazonaws.com"}
    }


def test_a_key_named_by_alias_is_resolved_to_its_arn():
    with Clients() as c:
        c.clients["kms"] = _FakeKms({"alias/rab-bucket": KEY_ARN})
        seen = _staging_document(c)
        _ensure_existing(c, _kms_rule("alias/rab-bucket"))
        c.builder().ensure(lambda _l: None)
    assert any(s.get("Resource") == KEY_ARN for s in seen["doc"]["Statement"])


class _FakeKms:
    def __init__(self, arns):
        self.arns = arns

    def describe_key(self, KeyId):  # noqa: N803 - boto3's
        return {"KeyMetadata": {"Arn": self.arns[KeyId]}}


@pytest.mark.parametrize(
    "rules",
    [
        [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}],
        # aws:kms with no key named is the AWS managed aws/s3 key: no grant needed.
        [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}],
    ],
)
def test_a_bucket_without_a_customer_key_gets_no_kms_grant(rules):
    with Clients() as c:
        seen = _staging_document(c)
        _ensure_existing(c, rules)
        c.builder().ensure(lambda _l: None)
    assert not [s for s in seen["doc"]["Statement"] if "kms:Decrypt" in str(s)]


def test_an_unreadable_bucket_encryption_is_said_and_grants_nothing():
    with Clients() as c:
        seen = _staging_document(c)
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.iam.add_response("get_role", _role(), {"RoleName": ROLE})
        c.s3.add_client_error(
            "get_bucket_encryption", "AccessDenied", http_status_code=403
        )
        c.iam.add_response("update_assume_role_policy", {}, None)
        c.iam.add_response("put_role_policy", {}, None)
        c.iam.add_response("put_role_policy", {}, None)
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.codebuild.add_response("create_project", {"project": {"name": NAME}}, None)
        logged: list[str] = []
        c.builder().ensure(logged.append)
    assert any("could not read the encryption" in line for line in logged)
    assert len(seen["doc"]["Statement"]) == 2


ECR = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"


def test_a_build_pulling_from_private_ecr_may_pull_exactly_those_repositories(tmp_path):
    request = remote.RemoteBuildRequest(
        key="f/decider",
        context=tmp_path,
        contexts={},
        command=(
            "docker",
            "buildx",
            "build",
            "--build-arg",
            f"BASE={ECR}/rab-ecr-public/lambda/python:3.12-arm64@sha256:" + "a" * 64,
            "--build-arg",
            "MODEL=o/m",
            str(remote.REMOTE_CONTEXT),
        ),
        buildkit_image=f"{ECR}/rab-mirror/moby/buildkit:v0.35.2@sha256:" + "b" * 64,
        timeout_minutes=10,
    )
    images = request.ecr_images()
    assert [i[3] for i in images] == [
        "rab-ecr-public/lambda/python",
        "rab-mirror/moby/buildkit",
    ]
    with Clients() as c:
        builder = c.builder()
        document = builder.registry_policy(images)
        c.iam.add_response(
            "put_role_policy",
            {},
            {"RoleName": ROLE, "PolicyName": ANY, "PolicyDocument": ANY},
        )
        builder._grant_registries(images, lambda _l: None)
    pull = document["Statement"][1]
    assert pull["Resource"] == [
        f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/rab-ecr-public/lambda/python",
        f"arn:aws:ecr:{REGION}:{ACCOUNT}:repository/rab-mirror/moby/buildkit",
    ]
    assert (
        "ecr:PutImage" not in pull["Action"]
        and "ecr:InitiateLayerUpload" not in pull["Action"]
    )
    assert document["Statement"][0] == {
        "Sid": "SignInToTheRegistry",
        "Effect": "Allow",
        "Action": "ecr:GetAuthorizationToken",
        "Resource": "*",
    }


def test_a_line_delivered_late_with_an_earlier_timestamp_is_printed_once():
    """CodeBuild delivers one timestamp's lines in more than one batch; each poll
    re-reads from the last timestamp less a margin and skips ids already printed."""
    import collections

    with Clients() as c:
        builder = c.builder()
        stream = {"logs": {"groupName": GROUP, "streamName": "stream-1"}}
        early = [
            {"eventId": "a", "timestamp": 50_000, "message": "load metadata\n"},
            {"eventId": "b", "timestamp": 50_000, "message": "metadata DONE\n"},
        ]
        late = {"eventId": "c", "timestamp": 50_000, "message": "RUN step\n"}
        c.logs.add_response(
            "filter_log_events",
            {"events": early},
            {"logGroupName": GROUP, "logStreamNames": ["stream-1"], "startTime": 0},
        )
        c.logs.add_response(
            "filter_log_events",
            {"events": [*early, late]},
            {
                "logGroupName": GROUP,
                "logStreamNames": ["stream-1"],
                "startTime": 50_000 - rab.LOG_OVERLAP_MS,
            },
        )
        lines: list[str] = []
        cursor: dict = {}
        tail: collections.deque = collections.deque(maxlen=5)
        builder._tail_logs(stream, cursor, tail, lines.append, "k")
        builder._tail_logs(stream, cursor, tail, lines.append, "k")
    assert lines == [
        "  [codebuild k] load metadata",
        "  [codebuild k] metadata DONE",
        "  [codebuild k] RUN step",
    ]


def test_a_build_with_only_public_images_grants_no_ecr():
    with Clients() as c:
        c.builder()._grant_registries([], lambda _l: None)  # no IAM call queued


# --------------------------------------------------------------------------- #
# A service role created outside the publish (iam-roles/publisher)
# --------------------------------------------------------------------------- #

MANAGED = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"


class _RecordedKms:
    def __init__(self, calls: list[str]):
        self.calls = calls

    def __getattr__(self, name):
        def record(**_):
            self.calls.append(f"kms.{name}")
            return {}

        return record


def _record_iam(c: Clients) -> list[str]:
    """Every call a managed role makes unnecessary: IAM, and the bucket-key lookup
    (s3:GetEncryptionConfiguration, kms:DescribeKey) that only sizes a policy the
    builder would write itself."""
    calls: list[str] = []
    c.clients["iam"].meta.events.register(
        "before-call.iam.*", lambda model, **_: calls.append(model.name)
    )
    c.clients["s3"].meta.events.register(
        "before-call.s3.GetBucketEncryption",
        lambda model, **_: calls.append(model.name),
    )
    c.clients["kms"] = _RecordedKms(calls)
    return calls


def test_with_a_managed_role_the_builder_makes_no_iam_call():
    """The publisher role holds no IAM write; the template made this role."""
    with Clients() as c:
        calls = _record_iam(c)
        seen = {}
        c.clients["codebuild"].meta.events.register(
            "provide-client-params.codebuild.CreateProject",
            lambda params, **_: seen.update(params),
        )
        c.logs.add_response("create_log_group", {}, None)
        c.logs.add_response("put_retention_policy", {}, ANY_RETENTION)
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.codebuild.add_response("create_project", {"project": {"name": NAME}}, None)
        c.builder(environ={rab.ROLE_VARIABLE: MANAGED}).ensure(lambda _l: None)
    assert calls == []
    assert seen["serviceRole"] == MANAGED


def test_with_a_managed_role_ecr_images_are_noted_not_granted(tmp_path):
    ecr = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com"
    request = remote.RemoteBuildRequest(
        key="f/x",
        context=tmp_path,
        contexts={},
        command=("docker", "buildx", "build", str(remote.REMOTE_CONTEXT)),
        buildkit_image=f"{ecr}/mirror/moby/buildkit@sha256:" + "b" * 64,
        timeout_minutes=10,
    )
    (tmp_path / "Dockerfile").write_text("FROM x\n")
    with Clients() as c:
        calls = _record_iam(c)
        builder = _ready(c.builder(role_arn=MANAGED, expected_bucket_owner=ACCOUNT))
        c.codebuild.add_client_error("start_build", "AccessDeniedException")
        expect_cleanup(c)
        logged: list[str] = []
        with pytest.raises(BuildError):
            builder.build(request, tmp_path / "o.tar", logged.append)
    assert calls == []
    assert any(
        "mirror/moby/buildkit" in line and "must allow it" in line for line in logged
    )


def test_with_a_managed_role_a_denied_call_names_no_iam_write():
    with Clients() as c:
        c.logs.add_client_error(
            "create_log_group", "AccessDeniedException", http_status_code=400
        )
        with pytest.raises(BuildError) as raised:
            c.builder(role_arn=MANAGED).ensure(lambda _l: None)
    message = str(raised.value)
    assert rab.ROLE_VARIABLE in message and "iam:PassRole" in message
    for absent in ("iam:CreateRole", "iam:PutRolePolicy", "GetEncryptionConfiguration"):
        assert absent not in message


def test_only_a_foreign_role_gets_the_managed_role_hint():
    with Clients() as c:
        c.logs.add_client_error(
            "create_log_group", "ResourceAlreadyExistsException", http_status_code=400
        )
        c.logs.add_response("list_tags_for_resource", {"tags": {"owner": "x"}}, None)
        with pytest.raises(BuildError, match="left alone") as raised:
            c.builder().ensure(lambda _l: None)
    assert rab.ROLE_VARIABLE not in str(raised.value)


def test_delete_leaves_a_managed_role_alone():
    with Clients() as c:
        calls = _record_iam(c)
        c.codebuild.add_response("batch_get_projects", {"projects": []}, None)
        c.logs.add_client_error("list_tags_for_resource", "ResourceNotFoundException")
        assert c.builder(role_arn=MANAGED).delete(lambda _l: None) == []
    assert calls == []


@pytest.mark.parametrize("value", ["role/x", f"arn:aws:iam::{ACCOUNT}:policy/x"])
def test_a_managed_role_that_is_not_a_role_arn_is_refused(value):
    with pytest.raises(BuildError, match=rab.ROLE_VARIABLE):
        rab.CodeBuildArm64Builder(REGION, BUCKET, environ={rab.ROLE_VARIABLE: value})
