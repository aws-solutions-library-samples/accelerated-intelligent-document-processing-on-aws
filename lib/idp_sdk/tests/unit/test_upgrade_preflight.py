# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The in-place upgrade pre-flight (``idp_sdk._core.upgrade``) and ``restore_shims``.

CloudFormation is stubbed with botocore's ``Stubber`` where the order of calls is
fixed; Lambda, whose tag reads run in parallel, is a small fake that keeps state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from idp_common.cfn import upgrade_shim
from idp_sdk._core import upgrade

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
STACK = "idp"
ROOT_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp/0f0e"  # arn-partition-ok: a test fixture
NESTED_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp-PATTERNSTACK-X/1a2b"  # arn-partition-ok: a test fixture
BASE_LAYER = "arn:aws:lambda:us-east-1:123456789012:layer:idp-idp-common-base:3"  # arn-partition-ok: a test fixture
SHIM_LAYER = "arn:aws:lambda:us-east-1:123456789012:layer:idp-idp-upgrade-shim:1"  # arn-partition-ok: a test fixture


class FakeLambda:
    def __init__(self) -> None:
        self.functions: Dict[str, Dict[str, Any]] = {}
        self.tags: Dict[str, Dict[str, str]] = {}
        self.enforce: set = set()
        self.updates: List[Dict[str, Any]] = []
        self.layer_versions = {1, 2}

    def delete_layer_version(self, LayerName, VersionNumber):  # noqa: N803 - boto3's names
        assert LayerName == "idp-idp-upgrade-shim"
        self.layer_versions.discard(VersionNumber)

    def add(
        self,
        name,
        stack_id,
        logical_id,
        handler="index.handler",
        layers=(),
        package="Zip",
        runtime="python3.12",
    ):
        arn = f"arn:aws:lambda:us-east-1:123456789012:function:{name}"  # arn-partition-ok: a test fixture
        config = {"FunctionName": name, "FunctionArn": arn, "PackageType": package}
        if package == "Zip":
            config.update(
                Handler=handler, Runtime=runtime, Layers=[{"Arn": a} for a in layers]
            )
        self.functions[name] = config
        self.tags[arn] = {
            "aws:cloudformation:stack-id": stack_id,
            "aws:cloudformation:logical-id": logical_id,
        }

    def get_paginator(self, name):
        fake = self
        if name == "list_layer_versions":

            class _L:
                def paginate(self, LayerName):  # noqa: N803 - boto3's names
                    yield {
                        "LayerVersions": [
                            {"Version": v} for v in sorted(fake.layer_versions)
                        ]
                    }

            return _L()
        assert name == "list_functions"

        class _P:
            def paginate(self):
                yield {"Functions": [dict(c) for c in fake.functions.values()]}

        return _P()

    def list_tags(self, Resource):  # noqa: N803 - boto3's names
        return {"Tags": self.tags[Resource]}

    def get_function_code_signing_config(self, FunctionName):  # noqa: N803
        if FunctionName in self.enforce:
            return {"CodeSigningConfigArn": "csc", "FunctionName": FunctionName}
        return {"FunctionName": FunctionName}

    def get_code_signing_config(self, CodeSigningConfigArn):  # noqa: N803
        return {
            "CodeSigningConfig": {
                "CodeSigningPolicies": {"UntrustedArtifactOnDeployment": "Enforce"}
            }
        }

    def update_function_configuration(self, **kwargs):
        self.updates.append(kwargs)
        config = self.functions[kwargs["FunctionName"]]
        config["Handler"] = kwargs["Handler"]
        config["Layers"] = [{"Arn": a} for a in kwargs["Layers"]]
        return {}

    def get_function_configuration(self, FunctionName):  # noqa: N803
        return dict(self.functions[FunctionName], LastUpdateStatus="Successful")


def _cfn():
    return boto3.client(
        "cloudformation",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # nosec B106 - AWS's documented example key
    )


def _summary(lid, rtype, physical, status="UPDATE_COMPLETE"):
    return {
        "LogicalResourceId": lid,
        "PhysicalResourceId": physical,
        "ResourceType": rtype,
        "ResourceStatus": status,
        "LastUpdatedTimestamp": "2026-12-18T00:00:00Z",
    }


def _stub_stack(stub, status="UPDATE_COMPLETE", description="IDP (v0.6.18)"):
    stub.add_response(
        "describe_stacks",
        {
            "Stacks": [
                {
                    "StackName": STACK,
                    "StackId": ROOT_ID,
                    "StackStatus": status,
                    "Description": description,
                    "CreationTime": "2026-12-01T00:00:00Z",
                }
            ]
        },
        {"StackName": STACK},
    )


def _stub_imports(stub, exports, importers=None):
    importers = importers or {}
    for export in exports:
        if export in importers:
            stub.add_response(
                "list_imports", {"Imports": importers[export]}, {"ExportName": export}
            )
        else:
            stub.add_client_error(
                "list_imports",
                service_error_code="ValidationError",
                service_message=f"Export '{export}' is not imported by any stack.",
                expected_params={"ExportName": export},
            )


def _stub_walk(stub):
    stub.add_response(
        "list_stack_resources",
        {
            "StackResourceSummaries": [
                _summary("PATTERNSTACK", "AWS::CloudFormation::Stack", NESTED_ID)
            ]
        },
        {"StackName": ROOT_ID},
    )
    stub.add_response(
        "list_stack_resources",
        {
            "StackResourceSummaries": [
                _summary("BDAOCRProjectFunction", "AWS::Lambda::Function", "x")
            ]
        },
        {"StackName": NESTED_ID},
    )


EXPORTS = [f"{STACK}-RegisterFeatureFunctionArn"]


def _facts(**extra):
    base = dict(
        version=(0, 7, 0),
        changing_exports=list(EXPORTS),
        targets=["UpdateConfigurationFunction", "PATTERNSTACK/BDAOCRProjectFunction"],
        pass_delete_logical_ids=["CodeBuildRun"],
        has_neutraliser=True,
    )
    base.update(extra)
    return upgrade.TemplateFacts(**base)


@pytest.fixture
def lam():
    fake = FakeLambda()
    fake.add(
        "idp-UpdateConfigurationFunction-A",
        ROOT_ID,
        "UpdateConfigurationFunction",
        layers=[BASE_LAYER],
    )
    fake.add("idp-PATTERNSTACK-X-BDAOCRProjectF-B", NESTED_ID, "BDAOCRProjectFunction")
    fake.add("idp-QueueSender-C", ROOT_ID, "QueueSender")
    fake.add(
        "idpx-UpdateConfigurationFunction-D", "arn:other", "UpdateConfigurationFunction"
    )
    return fake


def _run(
    lam,
    facts=None,
    status="UPDATE_COMPLETE",
    description="IDP (v0.6.18)",
    importers=None,
    walk=True,
):
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub, status, description)
        _stub_imports(stub, (facts or _facts()).changing_exports, importers)
        if walk:
            _stub_walk(stub)
        plan = upgrade.check(cfn, lam, STACK, facts or _facts())
        stub.assert_no_pending_responses()
    return plan


def test_a_supported_stack_with_old_functions_is_an_upgrade(lam):
    plan = _run(lam)
    assert plan.ok, plan.refusals
    assert plan.is_upgrade
    assert [f.identity for f in plan.to_shim] == [
        "PATTERNSTACK/BDAOCRProjectFunction",
        "UpdateConfigurationFunction",
    ]
    text = "\n".join(plan.lines())
    assert "v0.6.18" not in text and "0.6.18" in text and "0.7.0" in text
    assert "CodeBuildRun" in text


def test_an_already_upgraded_stack_is_not_an_upgrade(lam):
    for config in lam.functions.values():
        config["PackageType"] = "Image"
    plan = _run(lam)
    assert plan.ok and not plan.is_upgrade


def test_an_importer_of_a_changing_export_is_refused(lam):
    plan = _run(lam, importers={EXPORTS[0]: ["idp-feature-pii-anonymizer"]})
    assert not plan.ok
    assert "idp-feature-pii-anonymizer" in plan.refusals[0]
    assert EXPORTS[0] in plan.refusals[0]


def test_an_extension_importer_is_told_to_update_the_extension_first(lam):
    plan = _run(lam, importers={EXPORTS[0]: ["idp-feature-pii-anonymizer"]})
    (refusal,) = plan.refusals
    assert "Update the extension stack idp-feature-pii-anonymizer" in refusal
    assert "not published" not in refusal
    assert "not an extension" not in refusal


def test_another_importer_is_told_to_remove_its_import(lam):
    plan = _run(
        lam,
        importers={EXPORTS[0]: ["customer-stack", "idp-feature-sample-feature"]},
    )
    (refusal,) = plan.refusals
    assert "customer-stack is not an extension stack" in refusal
    # The value to hardcode is the one the export takes after the upgrade.
    assert "function:idp-fp-register-feature" in refusal
    assert "names a function the upgrade deletes" in refusal
    assert "Update the extension stack idp-feature-sample-feature" in refusal
    # Named after another main stack, it is not this one's extension.
    plan = _run(lam, importers={EXPORTS[0]: ["idpx-feature-pii-anonymizer"]})
    assert "idpx-feature-pii-anonymizer is not an extension stack" in plan.refusals[0]


def test_a_leftover_shim_is_refused_with_the_remedy(lam):
    lam.functions["idp-QueueSender-C"]["Handler"] = (
        "idp_upgrade_shim." + upgrade_shim.encode("index.handler")
    )
    plan = _run(lam)
    assert not plan.ok
    assert "restore-shims --stack-name idp" in plan.refusals[0]
    assert [f.name for f in plan.shimmed] == ["idp-QueueSender-C"]


def test_a_target_with_five_layers_is_refused(lam):
    lam.functions["idp-UpdateConfigurationFunction-A"]["Layers"] = [
        {"Arn": f"l{i}"} for i in range(5)
    ]
    plan = _run(lam)
    assert not plan.ok and "already has 5 layers" in plan.refusals[0]


def test_a_target_with_enforced_code_signing_is_refused(lam):
    lam.enforce.add("idp-PATTERNSTACK-X-BDAOCRProjectF-B")
    plan = _run(lam)
    assert not plan.ok and "enforces signatures" in plan.refusals[0]


def test_a_non_python_target_is_a_note(lam):
    lam.functions["idp-UpdateConfigurationFunction-A"]["Runtime"] = "java21"
    plan = _run(lam)
    assert plan.ok and any("java21" in n for n in plan.notes)


@pytest.mark.parametrize(
    "status", ["UPDATE_ROLLBACK_FAILED", "UPDATE_IN_PROGRESS", "ROLLBACK_COMPLETE"]
)
def test_a_stack_that_cannot_start_an_update_is_refused(lam, status):
    plan = _run(lam, status=status)
    assert not plan.ok and status in plan.refusals[0]


@pytest.mark.parametrize(
    "description, refused",
    [
        ("IDP (v0.5.15)", True),
        ("IDP (v0.5.16)", False),
        ("IDP (v0.6.18)", False),
        ("IDP (v0.6.19.dev2)", False),
        ("IDP (v0.7.0.dev1)", False),
    ],
)
def test_the_supported_release_floor(lam, description, refused):
    plan = _run(lam, description=description)
    assert (not plan.ok) is refused, plan.refusals


def test_a_development_build_reads_as_its_release():
    """A stack built from ``develop`` reports ``v<next>.devN``; the pre-flight
    reads it as that release, so it is above the supported floor and newer than
    the last published release rather than older than it."""
    version = upgrade.parse_version(
        "AWS GenAI IDP Accelerator (uksb-r8evguc4p9) (SO9027) (v0.7.0.dev1)"
    )
    assert version is not None
    assert version == (0, 7, 0)
    assert version >= tuple(int(p) for p in upgrade.SUPPORTED_FROM.split("."))
    assert version >= (0, 6, 14)
    assert version > (0, 6, 18)


@pytest.mark.parametrize(
    "deployed, target, backwards",
    [
        ("IDP (v0.6.18)", (0, 7, 0), False),
        ("IDP (v0.7.0.dev1)", (0, 7, 0), False),
        ("IDP (v0.7.0.dev1)", (0, 6, 18), True),
    ],
)
def test_moving_back_a_release_is_noted(lam, deployed, target, backwards):
    plan = _run(lam, facts=_facts(version=target), description=deployed)
    noted = any("older than the deployed release" in n for n in plan.notes)
    assert noted is backwards, plan.notes


def test_an_unreadable_release_is_a_note(lam):
    plan = _run(lam, description="something else")
    assert plan.ok and any("cannot be read" in n for n in plan.notes)


def test_without_a_template_only_the_stack_side_runs(lam):
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub)
        _stub_walk(stub)
        plan = upgrade.check(cfn, lam, STACK, None)
        stub.assert_no_pending_responses()
    assert plan.ok and not plan.is_upgrade


def test_the_facts_come_from_this_repository_template():
    text = (REPO / "template.yaml").read_text(encoding="utf-8")
    facts = upgrade.template_facts(text, "mystack")
    assert facts.has_neutraliser
    assert "mystack-RegisterFeatureFunctionArn" in facts.changing_exports
    assert all("${" not in e for e in facts.changing_exports)
    assert "UpdateConfigurationFunction" in facts.targets
    assert "CodeBuildRun" in facts.pass_delete_logical_ids


def test_restore_shims_puts_back_the_handler_and_layers(lam):
    name = "idp-UpdateConfigurationFunction-A"
    lam.functions[name]["Handler"] = "idp_upgrade_shim." + upgrade_shim.encode(
        "sub/x_y.handler"
    )
    lam.functions[name]["Layers"] = [{"Arn": BASE_LAYER}, {"Arn": SHIM_LAYER}]
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub)
        _stub_stack(stub)
        _stub_walk(stub)
        restored = upgrade.restore_shims(cfn, lam, STACK)
        stub.assert_no_pending_responses()
    assert restored == [
        {
            "name": name,
            "identity": "UpdateConfigurationFunction",
            "handler": "sub/x_y.handler",
            "status": "Successful",
        }
    ]
    assert lam.updates == [
        {"FunctionName": name, "Handler": "sub/x_y.handler", "Layers": [BASE_LAYER]}
    ]
    # Every function restored: the leftover shim layer versions go too.
    assert lam.layer_versions == set()


def test_restore_shims_refuses_while_the_stack_is_updating(lam):
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub, status="UPDATE_IN_PROGRESS")
        with pytest.raises(RuntimeError, match="UPDATE_IN_PROGRESS"):
            upgrade.restore_shims(cfn, lam, STACK)
    assert lam.updates == []


def test_a_template_in_s3_is_read_with_s3():
    s3 = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",  # nosec B106 - AWS's documented example key
    )
    import io

    from botocore.response import StreamingBody

    body = b"Description: x (v0.7.0)\n"
    with Stubber(s3) as stub:
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(io.BytesIO(body), len(body))},
            {"Bucket": "my-bucket", "Key": "idp/idp-main.yaml"},
        )
        text = upgrade.read_template(
            s3, None, "https://my-bucket.s3.us-east-1.amazonaws.com/idp/idp-main.yaml"
        )
    assert text == body.decode()


def test_a_template_url_that_is_not_https_is_refused():
    with pytest.raises(ValueError):
        upgrade.read_template(None, None, "http://example.com/t.yaml")


def test_list_imports_paginates():
    cfn = _cfn()
    with Stubber(cfn) as stub:
        stub.add_response(
            "list_imports", {"Imports": ["a"], "NextToken": "t"}, {"ExportName": "e"}
        )
        stub.add_response(
            "list_imports", {"Imports": ["b"]}, {"ExportName": "e", "NextToken": "t"}
        )
        assert upgrade.importers(cfn, ["e"]) == {"e": ["a", "b"]}


def test_an_unexpected_list_imports_error_is_raised():
    cfn = _cfn()
    with Stubber(cfn) as stub:
        stub.add_client_error(
            "list_imports",
            "AccessDenied",
            "denied",
            expected_params={"ExportName": ANY},
        )
        with pytest.raises(Exception, match="denied"):
            upgrade.importers(cfn, ["e"])


def test_restore_shims_carries_on_past_a_function_it_cannot_restore(lam):
    from botocore.exceptions import ClientError

    for name in ("idp-UpdateConfigurationFunction-A", "idp-QueueSender-C"):
        lam.functions[name]["Handler"] = "idp_upgrade_shim." + upgrade_shim.encode(
            "index.handler"
        )
    original = lam.update_function_configuration

    def update(**kwargs):
        if kwargs["FunctionName"] == "idp-QueueSender-C":
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "no"}},
                "UpdateFunctionConfiguration",
            )
        return original(**kwargs)

    lam.update_function_configuration = update
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub)
        _stub_stack(stub)
        _stub_walk(stub)
        restored = upgrade.restore_shims(cfn, lam, STACK)
    by_name = {r["name"]: r["status"] for r in restored}
    assert by_name["idp-UpdateConfigurationFunction-A"] == "Successful"
    assert by_name["idp-QueueSender-C"].startswith("error:")


def test_restore_shims_reports_a_code_change(lam):
    name = "idp-UpdateConfigurationFunction-A"
    lam.functions[name]["Handler"] = "idp_upgrade_shim." + upgrade_shim.encode(
        "index.handler"
    )
    lam.functions[name]["CodeSha256"] = "before"
    original = lam.get_function_configuration

    def get(FunctionName):  # noqa: N803 - boto3's names
        return dict(original(FunctionName), CodeSha256="after")

    lam.get_function_configuration = get
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub)
        _stub_stack(stub)
        _stub_walk(stub)
        restored = upgrade.restore_shims(cfn, lam, STACK)
    assert restored[0]["status"] == "code changed"


def test_the_client_operation_reads_the_template_and_passes_the_stack(
    monkeypatch, tmp_path
):
    from idp_sdk import IDPClient

    template = tmp_path / "t.yaml"
    template.write_text("Description: x (v0.7.0)\nResources: {}\n", encoding="utf-8")
    seen = {}

    def fake_check(cfn, lam, name, facts, ddb=None):
        seen.update(name=name, version=facts.version)
        return upgrade.UpgradePlan(stack_name=name)

    monkeypatch.setattr(upgrade, "check", fake_check)
    monkeypatch.setattr(upgrade, "shimmed_functions", lambda cfn, lam, name: [name])
    monkeypatch.setattr(
        upgrade, "restore_shims", lambda cfn, lam, name: [{"name": name}]
    )
    client = IDPClient(stack_name="idp", region="us-east-1")
    plan = client.upgrade.check(template_path=str(template))
    assert plan.ok and seen == {"name": "idp", "version": (0, 7, 0)}
    assert client.upgrade.shimmed_functions() == ["idp"]
    assert client.upgrade.restore_shims() == [{"name": "idp"}]


def test_an_importer_of_an_export_without_a_fixed_name_is_told_to_remove_it(lam):
    plan = _run(lam, importers={EXPORTS[0]: ["customer-stack"]})
    assert "fp-register-feature" in plan.refusals[0]
    from idp_sdk._core import upgrade

    text = upgrade.importer_refusal(
        "idp-DmnEngineFunctionArn", ["customer-stack"], "idp"
    )
    assert "remove its Fn::ImportValue of idp-DmnEngineFunctionArn" in text
    assert "fp-" not in text


# --- more than one GSI change on one table ----------------------------------------------

TABLE_TEMPLATE = """\
Description: x (v0.7.0)
Resources:
  TrackingTable:
    Type: AWS::DynamoDB::Table
    Properties:
      GlobalSecondaryIndexes:
        - IndexName: TypeDateIndex
        - IndexName: TypeDateIndexV2
        - IndexName: AttributeLookupIndex
  ConditionalTable:
    Type: AWS::DynamoDB::Table
    Properties:
      GlobalSecondaryIndexes: !If [C, [], []]
  WORKFLOWSSTACK:
    Type: AWS::CloudFormation::Stack
    Properties:
      TemplateURL: https://s3.us-east-1.amazonaws.com/b/workflows.yaml
  LOCALSTACK:
    Type: AWS::CloudFormation::Stack
    Properties:
      TemplateURL: ./nested/local/template.yaml
"""
NESTED_TEMPLATE = """\
Resources:
  CaseTable:
    Type: AWS::DynamoDB::Table
    Properties:
      GlobalSecondaryIndexes:
        - IndexName: A
        - IndexName: B
"""
WORKFLOWS_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp-WORKFLOWSSTACK-Y/3c4d"  # arn-partition-ok: a test fixture


class FakeDynamo:
    def __init__(self, tables):
        self.tables = tables
        self.described = []

    def describe_table(self, TableName):  # noqa: N803 - boto3's names
        self.described.append(TableName)
        if TableName not in self.tables:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
                "DescribeTable",
            )
        return {
            "Table": {
                "GlobalSecondaryIndexes": [
                    {"IndexName": n} for n in self.tables[TableName]
                ]
            }
        }


def _table_facts():
    facts = upgrade.template_facts(TABLE_TEMPLATE, STACK)
    notes = upgrade.add_nested_tables(facts, lambda url: NESTED_TEMPLATE)
    return facts, notes


def _run_tables(lam, ddb, facts):
    cfn = _cfn()
    with Stubber(cfn) as stub:
        _stub_stack(stub, description="IDP (v0.5.16)")
        stub.add_response(
            "list_stack_resources",
            {
                "StackResourceSummaries": [
                    _summary("TrackingTable", "AWS::DynamoDB::Table", "idp-Tracking"),
                    _summary("ConditionalTable", "AWS::DynamoDB::Table", "idp-Cond"),
                    _summary(
                        "WORKFLOWSSTACK", "AWS::CloudFormation::Stack", WORKFLOWS_ID
                    ),
                ]
            },
            {"StackName": ROOT_ID},
        )
        stub.add_response(
            "list_stack_resources",
            {
                "StackResourceSummaries": [
                    _summary("CaseTable", "AWS::DynamoDB::Table", "idp-Case")
                ]
            },
            {"StackName": WORKFLOWS_ID},
        )
        plan = upgrade.check(cfn, lam, STACK, facts, ddb=ddb)
        stub.assert_no_pending_responses()
    return plan


def test_template_facts_read_literal_index_lists_and_nested_template_urls():
    facts, notes = _table_facts()
    assert notes == []
    assert facts.table_indexes == {
        "TrackingTable": ["AttributeLookupIndex", "TypeDateIndex", "TypeDateIndexV2"],
        "WORKFLOWSSTACK/CaseTable": ["A", "B"],
    }
    # A local relative TemplateURL is recorded but never read.
    assert facts.nested_templates["LOCALSTACK"] == "./nested/local/template.yaml"


def test_two_missing_indexes_on_one_table_are_refused_naming_the_intermediate_release(
    lam,
):
    facts, _ = _table_facts()
    ddb = FakeDynamo(
        {"idp-Tracking": ["TypeDateIndex"], "idp-Cond": [], "idp-Case": ["A", "B"]}
    )
    plan = _run_tables(lam, ddb, facts)
    (refusal,) = plan.refusals
    assert (
        "create 2 global secondary indexes (AttributeLookupIndex, TypeDateIndexV2) on"
        in refusal
    )
    assert "TrackingTable (idp-Tracking)" in refusal
    assert "Update the stack to release 0.6.16 (https://" in refusal
    assert ") first, each of which adds one index" in refusal
    assert (
        "https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/"
        "idp-main_0.6.16.yaml" in refusal
    )
    assert "<region>" not in refusal
    # The table whose index list is an intrinsic is not read.
    assert "idp-Cond" not in ddb.described


def test_one_missing_index_is_not_refused(lam):
    facts, _ = _table_facts()
    ddb = FakeDynamo(
        {"idp-Tracking": ["TypeDateIndex", "TypeDateIndexV2"], "idp-Case": ["A", "B"]}
    )
    assert _run_tables(lam, ddb, facts).ok


def test_a_nested_table_and_a_deletion_count_too(lam):
    facts, _ = _table_facts()
    ddb = FakeDynamo(
        {
            "idp-Tracking": [
                "AttributeLookupIndex",
                "TypeDateIndex",
                "TypeDateIndexV2",
            ],
            "idp-Case": ["A", "C", "D"],
        }
    )
    (refusal,) = _run_tables(lam, ddb, facts).refusals
    assert (
        "create 1 global secondary index (B) and delete 2 global secondary indexes (C, D)"
        in refusal
    )
    assert "WORKFLOWSSTACK/CaseTable" in refusal
    assert "at most one of them" in refusal


def test_an_unreadable_table_or_nested_template_is_a_note(lam):
    facts = upgrade.template_facts(TABLE_TEMPLATE, STACK)

    def unreadable(url):
        raise OSError("no route")

    notes = upgrade.add_nested_tables(facts, unreadable)
    assert len(notes) == 1 and "WORKFLOWSSTACK" in notes[0] and "no route" in notes[0]
    plan = _run_tables(lam, FakeDynamo({}), facts)
    assert plan.ok
    assert any("idp-Tracking" in n and "cannot be read" in n for n in plan.notes)


def test_without_a_dynamodb_client_no_table_is_read(lam):
    facts, _ = _table_facts()
    plan = _run_tables(lam, None, facts)
    assert plan.ok


def test_the_shipped_template_needs_two_updates_from_a_0_6_13_tracking_table():
    facts = upgrade.template_facts((REPO / "template.yaml").read_text(), STACK)
    wanted = facts.table_indexes["TrackingTable"]
    assert {"TypeDateIndexV2", "AttributeLookupIndex"} <= set(wanted)
    live_0_6_13 = set(wanted) - {"TypeDateIndexV2", "AttributeLookupIndex"}
    assert len(set(wanted) - live_0_6_13) > upgrade.MAX_GSI_CHANGES
    # After the intermediate release only one is left to create.
    live_0_6_16 = live_0_6_13 | {"TypeDateIndexV2"}
    assert len(set(wanted) - live_0_6_16) == upgrade.MAX_GSI_CHANGES


def test_the_published_buckets_match_the_0_6_16_templates_in_the_changelog():
    """The remedy names the Region's own URL; Canada's bucket is not named like the rest."""
    import re

    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    listed = dict(
        re.findall(
            r"- ([a-z]+-[a-z]+-\d): `(https://\S+/idp-main_0\.6\.16\.yaml)`", text
        )
    )
    assert listed and set(listed) == set(upgrade.PUBLISHED_BUCKETS)
    for region, url in listed.items():
        assert upgrade.published_template_url("0.6.16", region) == url


def test_a_region_with_no_published_template_is_told_so():
    refusal = upgrade.gsi_refusal(
        "TrackingTable", "t", ["A", "B"], [], region="ap-southeast-2", steps=["0.6.16"]
    )
    assert "publishes no template of 0.6.16 in ap-southeast-2" in refusal
    assert "https://" not in refusal


def _changelog_regions(version: str) -> set[str]:
    """The Regions the CHANGELOG's Templates list of ``version`` names."""
    import re

    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    section = text.split(f"\n## [{version}]", 1)[1].split("\n## [", 1)[0]
    templates = section.split("\n## Templates", 1)[1]
    return set(re.findall(r"https://s3\.([a-z0-9-]+)\.amazonaws\.com/", templates))


@pytest.mark.parametrize(
    "version",
    sorted({r for steps in upgrade.INTERMEDIATE_RELEASES.values() for r, _ in steps}),
)
def test_a_url_is_given_only_where_that_release_was_published(version):
    published = _changelog_regions(version)
    assert published, version
    for region in upgrade.PUBLISHED_BUCKETS:
        url = upgrade.published_template_url(version, region)
        assert (url is not None) == (region in published), (version, region, url)


def test_a_release_never_published_in_the_region_is_told_so():
    refusal = upgrade.gsi_refusal(
        "TrackingTable",
        "t",
        ["A", "B", "C"],
        [],
        region="ca-central-1",
        steps=["0.5.16", "0.6.16"],
    )
    assert (
        "0.5.16 (the project publishes no template of 0.5.16 in ca-central-1" in refusal
    )
    assert "idp-main_0.5.16.yaml" not in refusal
    assert "idp-main_0.6.16.yaml" in refusal


TRACKING = ["AttributeLookupIndex", "TypeDateIndex", "TypeDateIndexV2"]


@pytest.mark.parametrize(
    "live, steps",
    [
        # 0.5.1 to 0.6.13: TypeDateIndex only.
        (["TypeDateIndex"], ["0.6.16"]),
        # 0.5.0 and every 0.4: no index at all, so 0.6.16 alone would add two.
        ([], ["0.5.16", "0.6.16"]),
        # An index added outside CloudFormation: no release sequence is known.
        (["Extra", "TypeDateIndex"], None),
    ],
    ids=["v0.5.16-to-v0.6.13", "v0.5.0-or-earlier", "out-of-band-index"],
)
def test_the_steps_add_one_index_per_update(live, steps):
    assert upgrade.intermediate_steps("TrackingTable", live, TRACKING) == steps
    if steps:
        current = set(live)
        for release in steps:
            declared = dict(upgrade.INTERMEDIATE_RELEASES["TrackingTable"])[release]
            assert len(declared ^ current) == 1
            current = set(declared)
        assert len(set(TRACKING) ^ current) == 1


def test_a_stack_whose_table_has_no_index_is_sent_through_0_5_16_first():
    refusal = upgrade.gsi_refusal(
        "TrackingTable",
        "t",
        TRACKING,
        [],
        region="us-west-2",
        steps=upgrade.intermediate_steps("TrackingTable", [], TRACKING),
    )
    assert "release 0.5.16 (https://s3.us-west-2.amazonaws.com/" in refusal
    assert "idp-main_0.5.16.yaml), then 0.6.16 (" in refusal


def test_another_table_gets_the_general_remedy():
    assert upgrade.intermediate_steps("CaseTable", [], ["A", "B"]) is None
    refusal = upgrade.gsi_refusal("CaseTable", "c", ["A", "B"], [])
    assert "each add or remove at most one of them" in refusal


def test_a_terraform_label_is_refused_rather_than_checked(lam):
    """A Terraform deployment's label stack holds none of its resources, so the
    CloudFormation checks would pass having read nothing (#2853)."""
    cfn = _cfn()
    with Stubber(cfn) as stub:
        stub.add_response(
            "describe_stacks",
            {
                "Stacks": [
                    {
                        "StackName": STACK,
                        "StackId": ROOT_ID,
                        "StackStatus": "CREATE_COMPLETE",
                        "Description": "IDP (Terraform) read-only",
                        "CreationTime": "2026-12-01T00:00:00Z",
                        "Outputs": [
                            {
                                "OutputKey": "TerraformResourceDirectory",
                                "OutputValue": "s3://b/k",
                            }
                        ],
                    }
                ]
            },
            {"StackName": STACK},
        )
        plan = upgrade.check(cfn, lam, STACK, _facts())
        stub.assert_no_pending_responses()
    assert not plan.ok and plan.terraform
    assert "--terraform-dir" in plan.refusals[0]
