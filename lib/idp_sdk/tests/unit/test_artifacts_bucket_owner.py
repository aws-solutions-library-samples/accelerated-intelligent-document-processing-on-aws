# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The publish flow confirms that this account owns its default artifacts bucket.

``idp-cli publish`` (and ``deploy --from-code``, which runs it) uses
``idp-accelerator-artifacts-<account>-<region>`` unless ``--bucket-basename``
names another bucket. That name does not by itself establish which account owns a
bucket that already exists, so every request the publisher makes to it carries
``ExpectedBucketOwner``, and the owner is confirmed with an owner-checked
``HeadBucket`` before each tool that uploads with its own client (``sam package``,
``aws s3 sync``, the Terraform translator). Issue #2327.

``moto`` does not enforce ``ExpectedBucketOwner`` (a foreign owner id is accepted),
so these tests assert on the request parameters, through a botocore event recorder
or a ``Stubber`` whose ``expected_params`` include it, and the refusal is a stubbed
403, which is how S3 answers an owner mismatch.
"""

from __future__ import annotations

import boto3
import botocore.session
import pytest
from boto3.s3.transfer import TransferConfig
from botocore.stub import Stubber
from moto import mock_aws

import idp_sdk.operations.publish as pub
from idp_sdk import IDPClient
from idp_sdk._core import publish as core_publish
from idp_sdk._core import s3_security
from idp_sdk._core.publish import IDPPublisher
from idp_sdk._core.s3_security import (
    BucketNotOwnedError,
    bind_expected_bucket_owner,
    confirm_bucket_owner,
    default_bucket_owner,
)
from idp_sdk.exceptions import IDPStackError

ACCOUNT = "123456789012"  # moto's default account
OTHER = "210987654321"
REGION = "us-west-2"
BUCKET = f"idp-accelerator-artifacts-{ACCOUNT}-{REGION}"


def _s3_operations_taking_the_owner():
    """S3 operations whose input has both ``Bucket`` and ``ExpectedBucketOwner``,
    read from the botocore service model rather than listed by hand."""
    model = botocore.session.get_session().get_service_model("s3")
    names = [
        name
        for name in model.operation_names
        if {"Bucket", "ExpectedBucketOwner"}
        <= set(model.operation_model(name).input_shape.members)
    ]
    return model, names


def _record_requests(client):
    """Record the final parameters of every request ``client`` makes.

    ``before-parameter-build`` is emitted after ``provide-client-params``, so it
    sees what the owner binding added."""
    seen = []

    def record(params, model, **_):
        seen.append((model.name, dict(params)))

    client.meta.events.register("before-parameter-build.s3.*", record)
    return seen


def _forbidden(stubber, method, **expected):
    stubber.add_client_error(
        method,
        service_error_code="403",
        service_message="Forbidden",
        http_status_code=403,
        expected_params=expected,
    )


class TestBindExpectedBucketOwner:
    def test_every_operation_that_accepts_the_owner_gets_it_for_the_bound_bucket(
        self, aws_credentials
    ):
        model, names = _s3_operations_taking_the_owner()
        # An empty derivation would make the loop below vacuous.
        assert len(names) > 50, names
        client = boto3.client("s3", region_name=REGION)
        bind_expected_bucket_owner(client, BUCKET, ACCOUNT)
        for name in names:
            op = model.operation_model(name)
            mine = {"Bucket": BUCKET}
            other = {"Bucket": "someone-elses-bucket"}
            for params in (mine, other):
                client.meta.events.emit(
                    f"provide-client-params.s3.{name}", params=params, model=op
                )
            assert mine.get("ExpectedBucketOwner") == ACCOUNT, name
            assert "ExpectedBucketOwner" not in other, name

    def test_an_operation_without_the_parameter_is_left_alone(self, aws_credentials):
        model, _ = _s3_operations_taking_the_owner()
        client = boto3.client("s3", region_name=REGION)
        bind_expected_bucket_owner(client, BUCKET, ACCOUNT)
        params = {"Bucket": BUCKET}
        client.meta.events.emit(
            "provide-client-params.s3.CreateBucket",
            params=params,
            model=model.operation_model("CreateBucket"),
        )
        assert params == {"Bucket": BUCKET}

    def test_transfers_and_paginators_carry_the_owner_on_every_request(
        self, aws_credentials, tmp_path
    ):
        body = tmp_path / "big.bin"
        body.write_bytes(b"x" * (6 * 1024 * 1024))
        with mock_aws():
            client = boto3.client("s3", region_name=REGION)
            client.create_bucket(
                Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
            )
            bind_expected_bucket_owner(client, BUCKET, ACCOUNT)
            seen = _record_requests(client)
            # A multipart upload, a download, a listing and an ACL change: the
            # shapes the publisher uses.
            client.upload_file(
                str(body),
                BUCKET,
                "k/big.bin",
                Config=TransferConfig(multipart_threshold=5 * 1024 * 1024),
            )
            # A ranged download of moto's multipart object fails its checksum
            # under moto, so the download reads a single-part object.
            client.put_object(Bucket=BUCKET, Key="k/small.txt", Body=b"x")
            client.download_file(BUCKET, "k/small.txt", str(tmp_path / "back.txt"))
            for _page in client.get_paginator("list_objects_v2").paginate(
                Bucket=BUCKET, Prefix="k/"
            ):
                pass
            client.head_object(Bucket=BUCKET, Key="k/big.bin")

        ops = {name for name, _ in seen}
        assert {
            "CreateMultipartUpload",
            "UploadPart",
            "CompleteMultipartUpload",
            "PutObject",
            "ListObjectsV2",
            "HeadObject",
            "GetObject",
        } <= ops, ops
        for name, params in seen:
            assert params.get("ExpectedBucketOwner") == ACCOUNT, (name, params)


class TestConfirmBucketOwner:
    def test_a_403_is_reported_as_not_owned_naming_the_bucket(self, aws_credentials):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        _forbidden(stubber, "head_bucket", Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)
        with stubber, pytest.raises(BucketNotOwnedError) as exc:
            confirm_bucket_owner(client, BUCKET, ACCOUNT)
        assert BUCKET in str(exc.value)
        assert f"not owned by this account ({ACCOUNT})" in str(exc.value)

    def test_the_owner_of_the_bucket_passes(self, aws_credentials):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        stubber.add_response(
            "head_bucket", {}, {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}
        )
        with stubber:
            confirm_bucket_owner(client, BUCKET, ACCOUNT)
        stubber.assert_no_pending_responses()

    def test_any_other_error_is_raised_unchanged(self, aws_credentials):
        from botocore.exceptions import ClientError

        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        stubber.add_client_error(
            "head_bucket",
            service_error_code="404",
            http_status_code=404,
            expected_params={"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT},
        )
        with stubber, pytest.raises(ClientError) as exc:
            confirm_bucket_owner(client, BUCKET, ACCOUNT)
        assert not isinstance(exc.value, BucketNotOwnedError)

    def test_a_client_without_an_event_system_is_left_alone(self):
        bind_expected_bucket_owner(object(), BUCKET, ACCOUNT)


class TestDefaultBucketOwner:
    class _Sts:
        def __init__(self, account):
            self.account, self.calls = account, 0

        def get_caller_identity(self):
            self.calls += 1
            return {"Account": self.account}

    def test_this_accounts_default_bucket_must_be_owned_by_it(self):
        sts = self._Sts(ACCOUNT)
        assert default_bucket_owner(BUCKET, REGION, sts_client=sts) == ACCOUNT

    def test_a_named_bucket_has_no_rule_and_costs_no_sts_call(self):
        sts = self._Sts(ACCOUNT)
        assert (
            default_bucket_owner(f"my-artifacts-{REGION}", REGION, sts_client=sts)
            is None
        )
        assert sts.calls == 0

    def test_another_accounts_default_name_is_treated_as_a_named_bucket(self):
        other = f"idp-accelerator-artifacts-{OTHER}-{REGION}"
        assert default_bucket_owner(other, REGION, account_id=ACCOUNT) is None


def _publisher(client, *, owner=ACCOUNT):
    publisher = IDPPublisher()
    publisher.region = REGION
    publisher.bucket = BUCKET
    publisher.s3_client = client
    publisher.expected_bucket_owner = owner
    return publisher


class TestSetupArtifactsBucket:
    def test_a_bucket_owned_by_another_account_stops_the_run(self, aws_credentials):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        _forbidden(stubber, "head_bucket", Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)
        publisher = _publisher(client)
        # Any further call (a create_bucket under another name included) would
        # raise from the Stubber rather than pass.
        with stubber, pytest.raises(SystemExit) as exit_info:
            publisher.setup_artifacts_bucket(expected_owner=ACCOUNT)
        assert exit_info.value.code == 1
        assert publisher.fatal_error and BUCKET in publisher.fatal_error
        assert "not owned by this account" in publisher.fatal_error

    def test_an_owned_bucket_is_reused_with_the_owner_on_its_policy_calls(
        self, aws_credentials
    ):
        """The caller who owns the bucket sees the same calls as before, each
        carrying the owner."""
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        stubber.add_response(
            "head_bucket", {}, {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}
        )
        stubber.add_client_error(
            "get_bucket_policy",
            service_error_code="NoSuchBucketPolicy",
            http_status_code=404,
            expected_params={"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT},
        )
        stubber.add_response(
            "put_bucket_policy",
            {},
            {
                "Bucket": BUCKET,
                "Policy": s3_security.json.dumps(
                    s3_security.enforce_ssl_only_policy(BUCKET, REGION)
                ),
                "ExpectedBucketOwner": ACCOUNT,
            },
        )
        with stubber:
            _publisher(client).setup_artifacts_bucket(expected_owner=ACCOUNT)
        stubber.assert_no_pending_responses()

    def test_a_missing_bucket_is_created_and_then_addressed_with_the_owner(
        self, aws_credentials
    ):
        with mock_aws():
            client = boto3.client("s3", region_name=REGION)
            seen = _record_requests(client)
            _publisher(client).setup_artifacts_bucket(expected_owner=ACCOUNT)
            assert client.get_bucket_versioning(Bucket=BUCKET)["Status"] == "Enabled"
        by_op = {name: params for name, params in seen}
        assert "ExpectedBucketOwner" not in by_op["CreateBucket"]
        for name in ("HeadBucket", "PutBucketVersioning", "PutBucketPolicy"):
            assert by_op[name].get("ExpectedBucketOwner") == ACCOUNT, name


class TestRunAppliesTheRule:
    """``run`` decides the rule from the caller's account before the bucket step."""

    def _run(self, monkeypatch, basename):
        recorded = {}

        def check_parameters(self, _args):
            self.bucket_basename, self.prefix, self.region = basename, "p", REGION

        def setup_environment(self):
            self.bucket = f"{self.bucket_basename}-{self.region}"

        def setup_artifacts_bucket(self, expected_owner=None):
            recorded["expected_owner"] = expected_owner
            recorded["attribute"] = self.expected_bucket_owner
            raise KeyboardInterrupt  # stop the run here

        class Sts:
            def get_caller_identity(self):
                return {"Account": ACCOUNT}

        for name, fn in {
            "check_parameters": check_parameters,
            "setup_environment": setup_environment,
            "setup_artifacts_bucket": setup_artifacts_bucket,
            "_prepare_for_build_at_start": lambda self: None,
            "apply_mirror_settings": lambda self: None,
            "check_prerequisites": lambda self: None,
            "_validate_python_linting": lambda self: True,
        }.items():
            monkeypatch.setattr(IDPPublisher, name, fn)
        publisher = IDPPublisher()
        publisher.sts_client = Sts()
        with pytest.raises(SystemExit):
            publisher.run([basename, "p", REGION])
        return recorded

    def test_the_default_bucket_is_checked_against_the_callers_account(
        self, monkeypatch
    ):
        recorded = self._run(monkeypatch, f"idp-accelerator-artifacts-{ACCOUNT}")
        assert recorded == {"expected_owner": ACCOUNT, "attribute": ACCOUNT}

    def test_a_named_bucket_is_used_as_before(self, monkeypatch):
        recorded = self._run(monkeypatch, "my-artifacts")
        assert recorded == {"expected_owner": None, "attribute": None}


class TestExternalUploaders:
    """``sam package`` and ``aws s3 sync`` cannot take the parameter, so the owner
    is confirmed immediately before each runs, and a refusal means it never runs."""

    def _refusing_client(self):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        _forbidden(stubber, "head_bucket", Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)
        return client, stubber

    def test_sam_package_does_not_run_on_a_bucket_this_account_does_not_own(
        self, aws_credentials, tmp_path, monkeypatch
    ):
        client, stubber = self._refusing_client()
        publisher = _publisher(client)
        publisher.prefix_and_version = "p/1.0"
        commands = []

        def fake_run(self, cmd, *_a, **_k):
            commands.append(cmd[:2])
            return True, ""

        monkeypatch.setattr(IDPPublisher, "run_subprocess_with_logging", fake_run)
        monkeypatch.setattr(IDPPublisher, "_delete_checksum_file", lambda *_: None)
        (tmp_path / "template.yaml").write_text("Resources: {}\n")
        with stubber, pytest.raises(SystemExit):
            publisher.build_and_package_template(str(tmp_path), force_rebuild=True)
        assert ["sam", "build"] in commands
        assert ["sam", "package"] not in commands
        assert "sam package" in (publisher.fatal_error or "")

    def test_sam_package_runs_after_the_owner_is_confirmed(
        self, aws_credentials, tmp_path, monkeypatch
    ):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        stubber.add_response(
            "head_bucket", {}, {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}
        )
        publisher = _publisher(client)
        publisher.prefix_and_version = "p/1.0"
        commands = []

        def fake_run(self, cmd, *_a, **_k):
            commands.append(cmd[:2])
            return True, ""

        monkeypatch.setattr(IDPPublisher, "run_subprocess_with_logging", fake_run)
        (tmp_path / "template.yaml").write_text("Resources: {}\n")
        with stubber:
            publisher.build_and_package_template(str(tmp_path), force_rebuild=True)
        stubber.assert_no_pending_responses()
        assert ["sam", "package"] in commands

    def test_the_config_library_sync_does_not_run_on_a_bucket_not_owned(
        self, aws_credentials, tmp_path, monkeypatch
    ):
        client, stubber = self._refusing_client()
        publisher = _publisher(client)
        publisher.prefix_and_version = "p/1.0"
        (tmp_path / "config_library").mkdir()
        (tmp_path / "config_library" / "c.yaml").write_text("a: 1\n")
        monkeypatch.chdir(tmp_path)
        ran = []
        monkeypatch.setattr(
            core_publish.subprocess, "run", lambda *a, **k: ran.append(a) or None
        )
        with stubber, pytest.raises(SystemExit):
            publisher.upload_config_library()
        assert ran == []

    def test_no_check_is_made_for_a_named_bucket(self, aws_credentials):
        """With no ownership rule there is no extra request at all: a Stubber with
        nothing queued raises on any call."""
        client = boto3.client("s3", region_name=REGION)
        with Stubber(client):
            _publisher(client, owner=None).confirm_bucket_owner_before_external_upload(
                "sam package"
            )


class TestPublishOperation:
    def test_build_uploads_the_variant_templates_with_the_owner(
        self, aws_credentials, tmp_path, monkeypatch
    ):
        """The headless and GovCloud templates ``build`` uploads after the
        publisher has run go to the same bucket under the same rule."""
        sam_dir = tmp_path / ".aws-sam"
        sam_dir.mkdir()
        (sam_dir / "idp-main.yaml").write_text("Resources: {}\n")

        def fake_run(self, _args):
            self.expected_bucket_owner = ACCOUNT

        def fake_transform(self, *, source_template, output_path, **_k):
            with open(output_path, "w") as f:
                f.write("Resources: {}\n")
            return pub.TemplateTransformResult(
                success=True, input_path=source_template, output_path=output_path
            )

        monkeypatch.setattr(IDPPublisher, "run", fake_run)
        monkeypatch.setattr(
            pub.PublishOperation, "transform_template_headless", fake_transform
        )
        monkeypatch.setattr(
            pub.PublishOperation, "transform_template_govcloud", fake_transform
        )
        seen = []
        real_client = boto3.client

        def recording_client(service, *a, **k):
            client = real_client(service, *a, **k)
            if service == "s3":
                client.meta.events.register(
                    "before-parameter-build.s3.*",
                    lambda params, model, **_: seen.append((model.name, dict(params))),
                )
            return client

        with mock_aws():
            real_client("s3", region_name=REGION).create_bucket(
                Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
            )
            monkeypatch.setattr(boto3, "client", recording_client)
            result = IDPClient(region=REGION).publish.build(
                source_dir=str(tmp_path),
                bucket=f"idp-accelerator-artifacts-{ACCOUNT}",
                region=REGION,
                headless=True,
                govcloud=True,
                no_validate=True,
                lint=False,
            )
        assert result.success, result.error
        puts = [params for name, params in seen if name == "PutObject"]
        assert {p["Key"] for p in puts} == {
            "idp-cli/idp-headless.yaml",
            "idp-cli/idp-govcloud.yaml",
        }
        for params in puts:
            assert params["ExpectedBucketOwner"] == ACCOUNT, params

    def test_publish_terraform_refuses_a_bucket_not_owned(
        self, aws_credentials, tmp_path, monkeypatch
    ):
        stubbed = boto3.client("s3", region_name=REGION)
        stubber = Stubber(stubbed)
        _forbidden(stubber, "head_bucket", Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)
        real_client = boto3.client
        monkeypatch.setattr(
            boto3,
            "client",
            lambda service, *a, **k: (
                stubbed if service == "s3" else real_client(service, *a, **k)
            ),
        )
        with mock_aws(), stubber:
            with pytest.raises(IDPStackError, match="not owned by this account"):
                IDPClient(region=REGION).publish.publish_terraform(
                    source_dir=str(tmp_path),
                    bucket=BUCKET,
                    prefix="idp-cli",
                    region=REGION,
                    version="1.0.0",
                )
            # No download, no translation, no upload.
            stubber.assert_no_pending_responses()

    def test_build_reports_the_refusal_to_an_sdk_caller(
        self, aws_credentials, tmp_path, monkeypatch
    ):
        def refuse(self, _args):
            self.fatal_error = str(BucketNotOwnedError(BUCKET, ACCOUNT))
            raise SystemExit(1)

        monkeypatch.setattr(IDPPublisher, "run", refuse)
        result = IDPClient(region=REGION).publish.build(
            source_dir=str(tmp_path), bucket="b", region=REGION
        )
        assert not result.success
        error = result.error or ""
        assert BUCKET in error and "not owned by this account" in error


def test_every_external_uploader_in_the_publisher_follows_an_owner_check():
    """Each ``sam package`` / ``aws s3 ...`` command the publisher builds is
    preceded, in the same method, by the owner-checked ``HeadBucket``.

    A source assertion, on purpose, and in addition to the behavioural tests
    above for ``build_and_package_template`` and ``upload_config_library``. The
    third site, ``build_main_template``, cannot be driven offline without a full
    checkout: it computes some twenty directory checksums and rewrites the built
    main template before it reaches ``sam package``. Reading the source also
    covers an uploader added later, which a per-site behavioural test would not.
    """
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(core_publish))
    publisher_cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "IDPPublisher"
    )

    def leading_strings(node):
        return [
            e.value
            for e in node.elts[:3]
            if isinstance(e, ast.Constant) and isinstance(e.value, str)
        ]

    uploaders = []
    for fn in publisher_cls.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        checks = [
            n.lineno
            for n in ast.walk(fn)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "confirm_bucket_owner_before_external_upload"
        ]
        for node in ast.walk(fn):
            if not isinstance(node, ast.List):
                continue
            head = leading_strings(node)
            if head[:2] == ["sam", "package"] or head[:2] == ["aws", "s3"]:
                uploaders.append((fn.name, node.lineno))
                assert any(line < node.lineno for line in checks), (
                    f"{fn.name} builds {head} at line {node.lineno} with no owner "
                    "check before it"
                )
    # The three known sites; an empty or short list would make this vacuous.
    assert {name for name, _ in uploaders} == {
        "build_and_package_template",
        "upload_config_library",
        # The main template's command is built by main_package_command (#2681).
        "main_package_command",
    }, uploaders
