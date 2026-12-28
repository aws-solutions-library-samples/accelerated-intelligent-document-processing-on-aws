# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for scripts/pii_tokenize_live_check.py.

Every AWS call goes through injected fakes. What these prove is the check's own
logic: the profile it builds, how it scans artifacts, how it judges the tokenized
and restored fields, and that it cleans up whatever happens. Whether the tokenizer
works against real Textract and Comprehend is what the live run answers.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pii_tokenize_live_check as m  # noqa: E402

pytestmark = pytest.mark.unit

TOKENIZER = "arn:aws:lambda:us-west-2:123456789012:function:tok"
TOKENS = {
    "EmployeeName": "[PII_NAME_0001]",
    "SSN": "[PII_SSN_0001]",
    "Email": "[PII_EMAIL_0001]",
    "HomeStreet": "[PII_ADDRESS_0001]",
    "HomeCity": "[PII_CITY_0001]",
    "HomeState": "[PII_STATE_0001]",
    "HomeZip": "[PII_ZIP_0001]",
    "BranchOffice1": "[PII_ADDRESS_0002]",
    "BranchOffice2": "[PII_ADDRESS_0003]",
}


# ------------------------------------------------------------------- profile


def test_the_profile_runs_the_tokenizer_at_all_three_points_and_fails_closed():
    config = m.build_profile(TOKENIZER)
    hooks = [
        config["preprocessing"],
        config["ocr"]["postHook"][0],
        config["postprocessing"],
    ]
    for hook in hooks:
        assert hook["arn"] == TOKENIZER
        assert hook["featureId"] == "pii-anonymizer"
        assert hook["onError"] == "fail"
    assert config["preprocessing"]["enabled"] and config["postprocessing"]["enabled"]
    assert config["value_protection"] == {
        "enabled": True,
        "arn": TOKENIZER,
        "featureId": "pii-anonymizer",
    }
    assert config["use_aws_blueprints"] is False
    assert config["ocr"]["backend"] == "textract"
    assert config["classification"]["modality"]["images"] is False
    assert config["hitl"] == {"enabled": False}, "a document in review never completes"


def test_the_profile_turns_on_both_extra_detection_passes_and_not_misread_matching():
    args = {
        a["key"]: a["value"]
        for a in m.build_profile(TOKENIZER)["ocr"]["postHook"][0]["args"]
    }
    assert args["detect_on_parsed_text"] == "true"
    assert args["detect_on_confidence_text"] == "true"
    assert "match_misread_names" not in args, "a generated page has no handwriting"
    assert set(args["detection_methods"].split(",")) == {"comprehend", "regex"}


def test_the_class_has_one_field_per_synthetic_value():
    properties = m.build_profile(TOKENIZER)["classes"][0]["properties"]
    assert set(properties) == {v.field for v in m.VALUES}


def test_the_profile_settings_are_ones_the_tokenizer_accepts():
    sys.path.insert(0, str(m.EXTENSION_DIR / "tokenizer"))
    from pii_tokenize.settings import parse_settings

    hook = m.build_profile(TOKENIZER)["ocr"]["postHook"][0]
    settings = parse_settings({a["key"]: a["value"] for a in hook["args"]})
    assert settings.detect_on_parsed_text and settings.detect_on_confidence_text
    assert not settings.match_misread_names


# ------------------------------------------------------------------ document


def test_the_document_renders_as_a_one_page_pdf(tmp_path):
    path = tmp_path / "doc.pdf"
    m.render_document(path)
    data = path.read_bytes()
    assert data.startswith(b"%PDF")
    assert (
        data.count(b"/Type /Page\n")
        + data.count(b"/Type /Page ")
        + data.count(b"/Type/Page")
        >= 1
    )


# -------------------------------------------------------------------- leaks


@pytest.mark.parametrize(
    ("text", "field"),
    [
        ("... ABERNATHY ...", "EmployeeName"),
        ('{"t": "Marisol"}', "EmployeeName"),
        ("Quennell", "EmployeeName"),
        ("219-09-9999", "SSN"),
        ("219099999", "SSN"),
        ("mail M.Abernathy@Example.com", "Email"),
        ("2006 upton drive", "HomeStreet"),
        ("Henderson", "HomeCity"),
        ("| NV | 99.1 |", "HomeState"),
        ("zip 89052.", "HomeZip"),
        ("740 Larkspur Lane", "BranchOffice1"),
        ("918 Brindle Court", "BranchOffice2"),
    ],
)
def test_each_value_is_found_wherever_it_survives(text, field):
    assert any(f.startswith(field + ":") for f in m.find_leaks(text))


@pytest.mark.parametrize(
    "text",
    [
        "[PII_NAME_0001] [PII_CITY_0001] [PII_STATE_0001] [PII_ZIP_0001]",
        '{"Confidence": 0.89052, "Id": "4f2c-NVx"}',
        "environment Envoy nvme",
        "1219-09-99990",
        "Hendersonville",
    ],
)
def test_tokens_and_unrelated_text_are_not_leaks(text):
    assert m.find_leaks(text) == []


def test_token_types_reads_the_type_of_each_token():
    assert m.token_types("[PII_ADDRESS_0001], [PII_CITY_0002]") == ["ADDRESS", "CITY"]
    assert m.token_types("Henderson") == []


# ------------------------------------------------------------- fake account


class FakeS3:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.puts = []
        self.deleted = []
        self.deleted_buckets = []

    def put_object(self, Bucket, Key, Body, Metadata):
        self.puts.append((Bucket, Key, Metadata))

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise KeyError(f"NoSuchKey {Key}")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)].encode())}

    def delete_object(self, Bucket, Key):
        self.deleted.append((Bucket, Key))

    def delete_objects(self, Bucket, Delete):
        self.deleted.extend((Bucket, o["Key"]) for o in Delete["Objects"])

    def delete_bucket(self, Bucket):
        self.deleted_buckets.append(Bucket)

    def get_paginator(self, name):
        s3 = self

        class Pages:
            def paginate(self, Bucket, Prefix=""):
                keys = [
                    k for (b, k) in s3.objects if b == Bucket and k.startswith(Prefix)
                ]
                if name == "list_object_versions":
                    return [{"Versions": [{"Key": k, "VersionId": "v1"} for k in keys]}]
                return [{"Contents": [{"Key": k} for k in keys]}]

        return Pages()


class FakeCfn:
    def __init__(self, stacks):
        self.stacks = stacks
        self.deleted = []

    def describe_stacks(self, StackName):
        if StackName not in self.stacks:
            raise RuntimeError(f"Stack with id {StackName} does not exist")
        outputs = {k: v for k, v in self.stacks[StackName].items() if k != "_stack"}
        body = {
            "Outputs": [{"OutputKey": k, "OutputValue": v} for k, v in outputs.items()]
        }
        body.update(self.stacks[StackName].get("_stack", {}))
        return {"Stacks": [body]}

    def describe_stack_resource(self, StackName, LogicalResourceId):
        return {
            "StackResourceDetail": {
                "PhysicalResourceId": f"phys-{LogicalResourceId}".lower()
            }
        }

    def delete_stack(self, StackName):
        self.deleted.append(StackName)

    def get_waiter(self, name):
        class Waiter:
            def wait(self, StackName):
                return None

        return Waiter()


HOST = {"S3InputBucketName": "in", "S3OutputBucketName": "out"}


def extension(version=None):
    return {
        "PiiTokenizerFunctionArn": TOKENIZER,
        "RestrictedBucketName": "restricted",
        "InstalledVersion": version or m.checkout_version(),
    }


def section_objects(key, tokenized=None, restored=None, extra=None):
    tokenized = TOKENS if tokenized is None else tokenized
    restored = {v.field: v.printed for v in m.VALUES} if restored is None else restored
    objects = {
        ("out", f"{key}/pages/1/result.json"): json.dumps(
            {"text": " ".join(TOKENS.values())}
        ),
        ("out", f"{key}/pages/1/image.jpg"): "Abernathy (binary, not scanned)",
        ("out", f"{key}/sections/1/result.json"): json.dumps(
            {"inference_result": tokenized}
        ),
        ("restricted", f"detokenized/{key}/sections/1/result.json"): json.dumps(
            {"inference_result": restored}
        ),
    }
    objects.update(extra or {})
    return objects


class Account:
    """A fake account: a host, optionally the extension, and what processing writes."""

    def __init__(self, ext=None, state="COMPLETED", objects=None, install_version=None):
        stacks = {"host": HOST}
        if ext is not None:
            stacks["host-feature-pii-anonymizer"] = ext
        self.cfn = FakeCfn(stacks)
        self.s3 = FakeS3()
        self.state = state
        self.objects_for = objects or section_objects
        self.calls = []
        self.identities = []
        self.install_version = install_version

    def deps(self):
        def install(host, region, basename, identity):
            self.calls.append("install")
            self.identities.append(identity)
            self.cfn.stacks["host-feature-pii-anonymizer"] = extension(
                self.install_version
            )

        def status(stack, region, key):
            self.s3.objects.update(self.objects_for(key))
            return self.state, "" if self.state == "COMPLETED" else "boom"

        return m.Deps(
            client=lambda service, region: {"cloudformation": self.cfn, "s3": self.s3}[
                service
            ],
            install=install,
            upload_profile=lambda *a: self.calls.append(("upload_profile", a[2])),
            delete_profile=lambda *a: self.calls.append(("delete_profile", a[2])),
            document_status=status,
            delete_document=lambda *a: self.calls.append(("delete_document", a[2])),
            render=lambda path: path.write_bytes(b"%PDF-1.4"),
            sleep=lambda s: None,
            rand=lambda: "t1",
        )


def run(account, **kwargs):
    report = m.Report()
    code = m.LiveCheck("host", "us-west-2", account.deps(), report, **kwargs).run()
    return code, {c.name: c for c in report.checks}


# -------------------------------------------------------------------- runs


def test_a_clean_run_passes_and_removes_what_it_created():
    account = Account(ext=extension())
    code, checks = run(account)
    assert code == 0
    assert [c.outcome for c in checks.values()] == ["PASS"] * 4
    key = "pii-tokenize-live-t1/employee-transfer-record.pdf"
    assert account.s3.puts == [("in", key, {"config-version": "pii-tokenize-live-t1"})]
    assert ("delete_document", key) in account.calls
    assert ("delete_profile", "pii-tokenize-live-t1") in account.calls
    assert (
        "restricted",
        f"detokenized/{key}/sections/1/result.json",
    ) in account.s3.deleted
    assert "install" not in account.calls and account.cfn.deleted == []


def test_a_value_left_in_an_artifact_fails_and_names_where():
    leaked = lambda key: section_objects(  # noqa: E731
        key,
        extra={
            (
                "out",
                f"{key}/pages/1/textConfidence.json",
            ): '{"text": "| Abernathy | 99.0 |"}'
        },
    )
    code, checks = run(Account(ext=extension(), objects=leaked))
    assert code == 1
    check = checks["no-value-in-output-artifacts"]
    assert check.outcome == "FAIL"
    assert (
        "pages/1/textConfidence.json" in check.detail and "EmployeeName" in check.detail
    )


def test_two_streets_merged_into_a_city_fail_the_token_type_check():
    merged = dict(TOKENS, BranchOffice2="[PII_CITY_0002]")
    code, checks = run(
        Account(ext=extension(), objects=lambda k: section_objects(k, tokenized=merged))
    )
    assert code == 1
    assert "BranchOffice2 holds CITY, not ADDRESS" in checks["tokenized-fields"].detail


def test_a_field_without_a_token_fails():
    raw = dict(TOKENS, SSN="219-09-9999")
    code, checks = run(
        Account(ext=extension(), objects=lambda k: section_objects(k, tokenized=raw))
    )
    assert code == 1
    assert "SSN holds no token" in checks["tokenized-fields"].detail


def test_a_wrong_restored_value_fails():
    restored = {v.field: v.printed for v in m.VALUES} | {"HomeCity": "2006 Upton Drive"}
    code, checks = run(
        Account(
            ext=extension(), objects=lambda k: section_objects(k, restored=restored)
        )
    )
    assert code == 1
    assert "HomeCity" in checks["restored-fields"].detail


def test_a_missing_restored_result_fails():
    def objects(key):
        found = section_objects(key)
        del found[("restricted", f"detokenized/{key}/sections/1/result.json")]
        return found

    code, checks = run(Account(ext=extension(), objects=objects))
    assert code == 1 and checks["restored-fields"].outcome == "FAIL"


def test_a_failed_document_fails_and_still_cleans_up():
    account = Account(ext=extension(), state="FAILED")
    code, checks = run(account)
    assert code == 1
    assert checks["document-completes"].outcome == "FAIL"
    assert ("delete_profile", "pii-tokenize-live-t1") in account.calls
    assert any(c[0] == "delete_document" for c in account.calls if isinstance(c, tuple))


def test_a_stale_extension_is_not_measured_without_install():
    account = Account(ext=extension("0.0.1"))
    code, checks = run(account)
    assert code == 2
    assert "pass --install" in checks["aborted"].detail
    assert not any(
        c[0] == "upload_profile" for c in account.calls if isinstance(c, tuple)
    )


def test_no_extension_and_no_install_cannot_run():
    code, checks = run(Account(ext=None))
    assert code == 2 and "not installed" in checks["aborted"].detail


def test_install_then_uninstall_removes_the_stack_and_its_retained_buckets():
    account = Account(ext=None)
    code, _ = run(account, install=True, uninstall=True)
    assert code == 0
    assert "install" in account.calls
    assert account.cfn.deleted == ["host-feature-pii-anonymizer"]
    assert sorted(account.s3.deleted_buckets) == [
        "phys-restrictedbucket",
        "phys-restrictedbucketaccesslogs",
    ]


def test_uninstall_never_removes_an_extension_this_run_did_not_install():
    account = Account(ext=extension("0.0.1"))
    code, _ = run(account, install=True, uninstall=True)
    assert code == 0, "an upgrade of an existing extension is measured"
    assert "install" in account.calls
    assert account.cfn.deleted == [] and account.s3.deleted_buckets == []


def test_an_install_that_lands_another_version_is_refused():
    account = Account(ext=None, install_version="0.0.1")
    code, checks = run(account, install=True)
    assert code == 2 and "not " + m.checkout_version() in checks["aborted"].detail


def test_a_report_with_no_checks_is_not_a_pass():
    assert m.Report().exit_code() == 2


def test_keep_removes_nothing_and_still_reports(capsys):
    account = Account(ext=None)
    code, checks = run(account, install=True, uninstall=True, keep=True)
    assert "host-feature-pii-anonymizer" in capsys.readouterr().out, (
        "a kept extension stack must be named, or nobody tears it down"
    )
    assert code == 0 and len(checks) == 4
    assert not any(
        isinstance(c, tuple) and c[0] in ("delete_document", "delete_profile")
        for c in account.calls
    )
    assert account.s3.deleted == [] and account.cfn.deleted == []


def test_main_parses_the_flags_and_prints_the_tally(capsys):
    account = Account(ext=extension())
    code = m.main(
        ["--stack-name", "host", "--region", "us-west-2", "--keep"], deps=account.deps()
    )
    assert code == 0
    assert "4/4 PASS" in capsys.readouterr().out


def test_main_needs_a_region(monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    with pytest.raises(SystemExit):
        m.parse_args(["--stack-name", "host"])


def test_the_install_uses_the_hosts_service_role_and_boundary():
    """CI deploys the host with a CloudFormation service role; the CodeBuild role
    that runs the check cannot create the feature's resources itself, so the
    install must use the same role and its permissions boundary."""
    account = Account(ext=None)
    account.cfn.stacks["host"] = {
        **HOST,
        "_stack": {
            "RoleARN": "arn:aws:iam::123456789012:role/idp-run-iam-Service",
            "Parameters": [
                {
                    "ParameterKey": "PermissionsBoundaryArn",
                    "ParameterValue": "arn:aws:iam::123456789012:policy/idp-boundary",
                }
            ],
        },
    }
    code, _ = run(account, install=True)
    assert code == 0
    assert account.identities == [
        m.HostIdentity(
            role_arn="arn:aws:iam::123456789012:role/idp-run-iam-Service",
            permissions_boundary_arn="arn:aws:iam::123456789012:policy/idp-boundary",
        )
    ]


def test_a_host_without_a_service_role_installs_with_the_callers_identity():
    account = Account(ext=None)
    code, _ = run(account, install=True)
    assert code == 0 and account.identities == [m.HostIdentity()]


def test_the_cli_command_carries_the_role_and_boundary(monkeypatch):
    ran = []
    monkeypatch.setattr(m.subprocess, "run", lambda command, check: ran.append(command))
    m._default_install(
        "host",
        "us-east-1",
        None,
        m.HostIdentity(role_arn="arn:role", permissions_boundary_arn="arn:boundary"),
    )
    command = ran[0]
    assert command[command.index("--role-arn") + 1] == "arn:role"
    assert command[command.index("--permissions-boundary-arn") + 1] == "arn:boundary"
    m._default_install("host", "us-east-1", None, m.HostIdentity())
    assert "--role-arn" not in ran[1] and "--permissions-boundary-arn" not in ran[1]
