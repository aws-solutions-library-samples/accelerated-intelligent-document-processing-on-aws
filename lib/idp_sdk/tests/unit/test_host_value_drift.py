# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Host values a host update changes, and the extensions left holding the old ones
(``idp_sdk._core.host_value_drift``).

CloudFormation, SSM and S3 are small fakes holding the state each test sets; the
change-set shapes are the ones DescribeChangeSet returns for a stack with nested
stacks (``IncludeNestedStacks``).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest
from botocore.exceptions import ClientError

from idp_sdk._core import host_value_drift as drift

pytestmark = pytest.mark.unit

HOST = "xd-host"
ROOT_ID = "arn:aws:cloudformation:us-west-2:123456789012:stack/xd-host/1"  # arn-partition-ok: a test fixture
FP_ID = "arn:aws:cloudformation:us-west-2:123456789012:stack/xd-host-FP-X/2"  # arn-partition-ok: a test fixture
EXT_ID = "arn:aws:cloudformation:us-west-2:123456789012:stack/xd-host-feature-sample/3"  # arn-partition-ok: a test fixture
ROOT_CS = "arn:aws:cloudformation:us-west-2:123456789012:changeSet/root/1"  # arn-partition-ok: a test fixture
FP_CS = "arn:aws:cloudformation:us-west-2:123456789012:changeSet/fp/2"  # arn-partition-ok: a test fixture

ROOT_TEMPLATE = {
    "Resources": {
        "UserPool": {"Type": "AWS::Cognito::UserPool"},
        "UserPoolClient": {"Type": "AWS::Cognito::UserPoolClient"},
        "CloudFrontDistribution": {"Type": "AWS::CloudFront::Distribution"},
        "FeaturePlatformStack": {
            "Type": "AWS::CloudFormation::Stack",
            "Properties": {
                "Parameters": {
                    "UserPoolClientId": {"Ref": "UserPoolClient"},
                    "UserPoolId": {"Ref": "UserPool"},
                }
            },
        },
        "HostValueApplicationWebUrlParameter": {
            "Type": "AWS::SSM::Parameter",
            "Properties": {
                "Name": {"Fn::Sub": "/idp/${AWS::StackName}/ApplicationWebUrl"},
                "Value": {"Fn::Sub": "https://${CloudFrontDistribution.DomainName}/"},
            },
        },
        "HostValueHostVersionParameter": {
            "Type": "AWS::SSM::Parameter",
            "Properties": {
                "Name": {"Fn::Sub": "/idp/${AWS::StackName}/HostVersion"},
                "Value": "0.7.1",
            },
        },
    }
}
FP_TEMPLATE = {
    "Parameters": {
        "UserPoolClientId": {"Type": "String"},
        "UserPoolId": {"Type": "String"},
    },
    "Resources": {
        "HostValuesContractVersionParameter": {
            "Type": "AWS::SSM::Parameter",
            "Properties": {
                "Name": {"Fn::Sub": "/idp/${MainStackName}/ContractVersion"},
                "Value": "1",
            },
        },
        "HostValueUserPoolClientIdParameter": {
            "Type": "AWS::SSM::Parameter",
            "Properties": {
                "Name": {"Fn::Sub": "/idp/${MainStackName}/UserPoolClientId"},
                "Value": {"Ref": "UserPoolClientId"},
            },
        },
        "HostValueUserPoolIdParameter": {
            "Type": "AWS::SSM::Parameter",
            "Properties": {
                "Name": {"Fn::Sub": "/idp/${MainStackName}/UserPoolId"},
                "Value": {"Ref": "UserPoolId"},
            },
        },
    },
}


def _change(logical_id, action="Modify", **extra):
    return {
        "Type": "Resource",
        "ResourceChange": {"LogicalResourceId": logical_id, "Action": action, **extra},
    }


def _client_error(code, message="x"):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Op")


class FakeCfn:
    def __init__(self):
        self.change_sets: Dict[str, Dict[str, Any]] = {}
        self.templates: Dict[str, Any] = {}
        self.stacks: Dict[str, Dict[str, Any]] = {}
        self.imports: Dict[str, List[str]] = {}
        self.updates: List[Dict[str, Any]] = []
        self.update_error: Optional[Exception] = None
        self.final_status = "UPDATE_COMPLETE"
        self.created: List[Dict[str, Any]] = []
        self.deleted: List[str] = []
        self.declared: Optional[set] = None
        self.validated: List[str] = []
        self.rehearsal_status = (
            "FAILED",
            "The submitted information didn't contain changes.",
        )

    # change sets
    def describe_change_set(self, ChangeSetName, StackName, NextToken=None):  # noqa: N803
        if ChangeSetName.startswith("rehearsal"):
            status, reason = self.rehearsal_status
            return {"Status": status, "StatusReason": reason}
        found = self.change_sets[ChangeSetName]
        if isinstance(found, Exception):
            raise found
        return found

    def get_template(self, StackName, TemplateStage, ChangeSetName=None):  # noqa: N803
        key = ChangeSetName or StackName
        found = self.templates[key]
        if isinstance(found, Exception):
            raise found
        return {"TemplateBody": found}

    def create_change_set(self, **kwargs):
        self.created.append(kwargs)
        return {"Id": "rehearsal-1", "StackId": kwargs["StackName"]}

    def delete_change_set(self, ChangeSetName, StackName):  # noqa: N803
        self.deleted.append(ChangeSetName)

    def list_imports(self, ExportName, NextToken=None):  # noqa: N803
        if ExportName not in self.imports:
            raise _client_error(
                "ValidationError",
                f"Export '{ExportName}' is not imported by any stack.",
            )
        return {"Imports": self.imports[ExportName]}

    # stacks
    def describe_stacks(self, StackName):  # noqa: N803
        stack = self.stacks.get(StackName)
        if stack is None:
            raise _client_error(
                "ValidationError", f"Stack with id {StackName} does not exist"
            )
        if self.updates and stack.get("StackStatus") == "UPDATE_IN_PROGRESS":
            stack = {**stack, "StackStatus": self.final_status}
            self.stacks[StackName] = stack
        return {"Stacks": [stack]}

    def update_stack(self, **kwargs):
        if self.update_error is not None:
            raise self.update_error
        self.updates.append(kwargs)
        self.stacks[kwargs["StackName"]]["StackStatus"] = "UPDATE_IN_PROGRESS"
        return {"StackId": kwargs["StackName"]}

    def validate_template(self, TemplateBody=None, TemplateURL=None):  # noqa: N803
        self.validated.append(TemplateURL or "body")
        declared = self.declared
        if declared is None:
            declared = {
                p["ParameterKey"]
                for s in self.stacks.values()
                for p in s.get("Parameters") or []
            }
        return {"Parameters": [{"ParameterKey": k} for k in sorted(declared)]}

    def describe_stack_events(self, StackName):  # noqa: N803
        return {
            "StackEvents": [
                {
                    "LogicalResourceId": "Fn",
                    "ResourceStatus": "UPDATE_FAILED",
                    "ResourceStatusReason": "denied",
                }
            ]
        }


class FakeS3:
    def __init__(self):
        self.objects: Dict[str, bytes] = {}
        self.deleted: List[str] = []

    def put_object(self, Bucket, Key, Body, ServerSideEncryption):  # noqa: N803
        self.objects[Key] = Body

    def delete_object(self, Bucket, Key):  # noqa: N803
        self.deleted.append(Key)
        self.objects.pop(Key, None)


class _Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        return iter(self.pages(**kwargs))


class FakeSsm:
    def __init__(
        self,
        values: Dict[str, str],
        history: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        self.values = values
        self.history = history or {}
        self.versions: Dict[str, int] = {}

    def get_paginator(self, name):
        if name == "get_parameters_by_path":
            return _Pages(
                lambda Path, Recursive: [
                    {
                        "Parameters": [
                            {
                                "Name": f"{Path}{k}",
                                "Value": v,
                                "Version": self.versions.get(k, 1),
                            }
                            for k, v in self.values.items()
                        ]
                    }
                ]
            )
        assert name == "get_parameter_history"
        return _Pages(lambda Name: [{"Parameters": self.history.get(Name, [])}])


def _root_change_set(fp_details, extra=()):
    return {
        "Status": "CREATE_COMPLETE",
        "Changes": [
            _change(
                "FeaturePlatformStack",
                ResourceType="AWS::CloudFormation::Stack",
                PhysicalResourceId=FP_ID,
                ChangeSetId=FP_CS,
                Details=fp_details,
            ),
            *extra,
        ],
    }


def _cfn_with(root_changes, fp_changes, fp_template=FP_TEMPLATE):
    cfn = FakeCfn()
    cfn.change_sets = {
        ROOT_CS: root_changes,
        FP_CS: {"Status": "CREATE_COMPLETE", "Changes": fp_changes},
    }
    cfn.templates = {
        ROOT_CS: json.dumps(ROOT_TEMPLATE),
        FP_CS: fp_template,
        ROOT_ID: json.dumps(ROOT_TEMPLATE),
        FP_ID: FP_TEMPLATE,
    }
    return cfn


# --------------------------------------------------------------------------- #
# Reading a template
# --------------------------------------------------------------------------- #


def test_host_parameters_reads_both_spellings_and_skips_the_contract_version():
    found = drift.host_parameters(FP_TEMPLATE)
    assert {p.name for p in found.values()} == {"UserPoolClientId", "UserPoolId"}
    assert found["HostValueUserPoolIdParameter"].dependencies == {"UserPoolId"}
    root = drift.host_parameters(drift._load(json.dumps(ROOT_TEMPLATE)))
    assert root["HostValueHostVersionParameter"].literal == "0.7.1"
    assert root["HostValueApplicationWebUrlParameter"].dependencies == {
        "CloudFrontDistribution"
    }


def test_host_parameters_reads_short_form_yaml():
    text = (
        "Resources:\n"
        "  P:\n"
        "    Type: AWS::SSM::Parameter\n"
        "    Properties:\n"
        "      Name: !Sub '/idp/${MainStackName}/WebUIBucketName'\n"
        "      Value: !GetAtt Bucket.Arn\n"
    )
    found = drift.host_parameters(drift._load(text))
    assert found["P"].name == "WebUIBucketName"
    assert found["P"].dependencies == {"Bucket"}


@pytest.mark.parametrize(
    "value,expected",
    [
        ({"Ref": "A"}, {"A"}),
        ({"Ref": "AWS::Region"}, set()),
        ({"Fn::GetAtt": ["B", "Arn"]}, {"B"}),
        ({"!GetAtt": "B.Arn"}, {"B"}),
        ({"Fn::Sub": "x-${C}-${D.Out}-${AWS::StackName}"}, {"C", "D"}),
        ({"Fn::Sub": ["${E}-${F}", {"E": {"Ref": "G"}}]}, {"F", "G"}),
        ({"Fn::If": ["Cond", {"Ref": "H"}, {"Ref": "I"}]}, {"Cond", "H", "I"}),
        ({"Fn::FindInMap": ["Map", {"Ref": "K"}, "v"]}, {"Map", "K"}),
        ({"Condition": "Other"}, {"Other"}),
        ("literal", set()),
    ],
)
def test_dependencies(value, expected):
    assert drift.dependencies(value) == expected


# --------------------------------------------------------------------------- #
# Predicting from a change set
# --------------------------------------------------------------------------- #


def _noise(logical_id):
    """A nested host-value parameter's entry as CloudFormation reports it on a host
    update that changes one parameter of the nested stack (measured): Action
    Dynamic, a Static ParameterReference and a Dynamic DirectModification of Value,
    whether or not the value changes."""
    return _change(
        logical_id,
        action="Dynamic",
        ResourceType="AWS::SSM::Parameter",
        Replacement="False",
        Details=[
            {
                "Target": {"Attribute": "Properties", "Name": "Value"},
                "Evaluation": "Static",
                "ChangeSource": "ParameterReference",
                "CausingEntity": logical_id.replace("HostValue", "").replace(
                    "Parameter", ""
                ),
            },
            {
                "Target": {"Attribute": "Properties", "Name": "Value"},
                "Evaluation": "Dynamic",
                "ChangeSource": "DirectModification",
            },
        ],
    )


def _measured_client_rename():
    """The change set of renaming UserPoolClient's logical id, as measured: the root
    adds UserPoolClientXd and removes UserPoolClient, and the nested stack's entry
    names the cause but not the parameter it feeds."""
    root_template = json.loads(json.dumps(ROOT_TEMPLATE))
    root_template["Resources"]["UserPoolClientXd"] = root_template["Resources"].pop(
        "UserPoolClient"
    )
    root_template["Resources"]["FeaturePlatformStack"]["Properties"]["Parameters"][
        "UserPoolClientId"
    ] = {"Ref": "UserPoolClientXd"}
    cfn = _cfn_with(
        _root_change_set(
            [
                {
                    "Target": {"Attribute": "Properties", "Name": "Parameters"},
                    "Evaluation": "Dynamic",
                    "ChangeSource": "DirectModification",
                },
                {
                    "Target": {"Attribute": "Properties", "Name": "Parameters"},
                    "Evaluation": "Static",
                    "ChangeSource": "ResourceReference",
                    "CausingEntity": "UserPoolClientXd",
                },
            ],
            extra=[
                _change("UserPoolClientXd", action="Add"),
                _change("UserPoolClient", action="Remove"),
            ],
        ),
        [
            _noise("HostValueUserPoolClientIdParameter"),
            _noise("HostValueUserPoolIdParameter"),
        ],
    )
    cfn.templates[ROOT_CS] = json.dumps(root_template)
    return cfn


def test_the_measured_change_set_names_only_the_value_that_changes():
    prediction = drift.changes_from_change_set(
        _measured_client_rename(), ROOT_CS, ROOT_ID, HOST
    )
    assert set(prediction.changes) == {"UserPoolClientId"}
    change = prediction.changes["UserPoolClientId"]
    assert change.certainty == drift.WILL_CHANGE
    assert "UserPoolClientXd" in change.reason
    assert "new value unknown until deploy" in change.text()
    assert prediction.complete


def test_a_value_reading_an_attribute_of_a_modified_resource_may_change():
    cfn = _cfn_with(
        _root_change_set(
            [],
            extra=[
                _change(
                    "CloudFrontDistribution",
                    ResourceType="AWS::CloudFront::Distribution",
                )
            ],
        ),
        [],
    )
    change = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST).changes[
        "ApplicationWebUrl"
    ]
    assert change.certainty == drift.MAY_CHANGE


def test_a_ref_of_a_resource_modified_in_place_is_no_change():
    cfn = _cfn_with(
        _root_change_set(
            [], extra=[_change("UserPool", ResourceType="AWS::Cognito::UserPool")]
        ),
        [_noise("HostValueUserPoolIdParameter")],
    )
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert prediction.changes == {}
    assert prediction.complete


def test_a_value_mirroring_a_replaced_resource_will_change_even_with_no_entry_of_its_own():
    cfn = _cfn_with(
        _root_change_set(
            [],
            extra=[
                _change(
                    "CloudFrontDistribution",
                    Replacement="True",
                    ResourceType="AWS::CloudFront::Distribution",
                )
            ],
        ),
        [],
    )
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert prediction.changes["ApplicationWebUrl"].certainty == drift.WILL_CHANGE
    assert "replaced" in prediction.changes["ApplicationWebUrl"].reason


def test_a_conditionally_replaced_resource_makes_the_nested_value_it_feeds_may_change():
    cfn = _cfn_with(
        _root_change_set([], extra=[_change("UserPool", Replacement="Conditional")]),
        [],
    )
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert prediction.changes["UserPoolId"].certainty == drift.MAY_CHANGE
    assert "UserPoolClientId" not in prediction.changes


def test_a_stack_parameter_the_update_changes_reaches_the_values_it_feeds():
    template = json.loads(json.dumps(ROOT_TEMPLATE))
    template["Resources"]["FeaturePlatformStack"]["Properties"]["Parameters"][
        "UserPoolId"
    ] = {"Ref": "ExistingUserPoolId"}
    cfn = _cfn_with(_root_change_set([]), [])
    cfn.templates[ROOT_CS] = json.dumps(template)
    prediction = drift.changes_from_change_set(
        cfn,
        ROOT_CS,
        ROOT_ID,
        HOST,
        incoming={"ExistingUserPoolId": (drift.WILL_CHANGE, "it changes")},
    )
    assert prediction.changes["UserPoolId"].certainty == drift.WILL_CHANGE


def test_a_literal_value_reports_its_new_value():
    cfn = _cfn_with(
        _root_change_set(
            [],
            extra=[
                _change(
                    "HostValueHostVersionParameter",
                    Details=[
                        {
                            "Target": {"Attribute": "Properties", "Name": "Value"},
                            "Evaluation": "Static",
                            "ChangeSource": "DirectModification",
                        }
                    ],
                )
            ],
        ),
        [],
    )
    running = json.loads(json.dumps(ROOT_TEMPLATE))
    running["Resources"]["HostValueHostVersionParameter"]["Properties"]["Value"] = (
        "0.7.0"
    )
    cfn.templates[ROOT_ID] = json.dumps(running)
    change = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST).changes[
        "HostVersion"
    ]
    assert change.certainty == drift.WILL_CHANGE
    assert change.new_value == "0.7.1"
    assert "'0.7.1'" in change.text()


def test_a_static_value_detail_cloudformation_reports_is_not_trusted_over_the_templates():
    """The same update measured with Static DirectModification on every nested
    host-value parameter in one change set and Dynamic in two others; the templates
    show the expressions are unchanged, so nothing is reported."""
    static_noise = _noise("HostValueUserPoolIdParameter")
    static_noise["ResourceChange"]["Details"][1]["Evaluation"] = "Static"
    cfn = _cfn_with(_root_change_set([]), [static_noise])
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert prediction.changes == {}
    assert prediction.complete


def test_a_changed_value_expression_may_change():
    running = json.loads(json.dumps(FP_TEMPLATE))
    running["Resources"]["HostValueUserPoolIdParameter"]["Properties"]["Value"] = {
        "Ref": "OldUserPoolId"
    }
    cfn = _cfn_with(_root_change_set([]), [])
    cfn.templates[FP_ID] = running
    change = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST).changes[
        "UserPoolId"
    ]
    assert change.certainty == drift.MAY_CHANGE and "expression" in change.reason


def test_an_unreadable_running_template_makes_the_answer_uncertain():
    cfn = _cfn_with(_root_change_set([]), [])
    cfn.templates[FP_ID] = _client_error("AccessDenied")
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert not prediction.complete and "runs now cannot be read" in prediction.gaps[0]


def test_a_removed_parameter_is_reported_removed():
    cfn = _cfn_with(
        _root_change_set([]), [_change("HostValueUserPoolIdParameter", action="Remove")]
    )
    assert (
        drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
        .changes["UserPoolId"]
        .certainty
        == drift.REMOVED
    )


def test_an_unchanged_nested_stack_changes_nothing_and_the_answer_is_certain():
    cfn = FakeCfn()
    cfn.change_sets = {
        ROOT_CS: {
            "Status": "CREATE_COMPLETE",
            "Changes": [_change("Other", ResourceType="AWS::Lambda::Function")],
        }
    }
    cfn.templates = {
        ROOT_CS: json.dumps(ROOT_TEMPLATE),
        ROOT_ID: json.dumps(ROOT_TEMPLATE),
    }
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert prediction.changes == {}
    assert prediction.complete


def test_an_unreadable_nested_template_makes_the_answer_uncertain():
    cfn = _cfn_with(_root_change_set([]), [], fp_template=_client_error("AccessDenied"))
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert not prediction.complete
    assert "cannot be read" in prediction.gaps[0]


def test_a_modified_nested_stack_without_a_nested_change_set_is_a_gap():
    cfn = FakeCfn()
    cfn.change_sets = {
        ROOT_CS: {
            "Status": "CREATE_COMPLETE",
            "Changes": [
                _change(
                    "FeaturePlatformStack",
                    ResourceType="AWS::CloudFormation::Stack",
                    PhysicalResourceId=FP_ID,
                )
            ],
        }
    }
    cfn.templates = {
        ROOT_CS: json.dumps(ROOT_TEMPLATE),
        ROOT_ID: json.dumps(ROOT_TEMPLATE),
    }
    assert not drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST).complete


def test_the_strongest_finding_for_a_name_wins():
    changes: Dict[str, drift.ValueChange] = {}
    drift._merge(changes, drift.ValueChange("A", drift.MAY_CHANGE, "x"))
    drift._merge(changes, drift.ValueChange("A", drift.WILL_CHANGE, "y"))
    drift._merge(changes, drift.ValueChange("A", drift.MAY_CHANGE, "z"))
    assert changes["A"].reason == "y"


def test_update_parameters_keeps_previous_values_and_drops_undeclared_ones():
    out = drift.update_parameters(
        ["A", "B", "Old"], {"A", "B", "New"}, {"A": "1", "New": "2"}
    )
    assert out == [
        {"ParameterKey": "A", "ParameterValue": "1"},
        {"ParameterKey": "B", "UsePreviousValue": True},
        {"ParameterKey": "New", "ParameterValue": "2"},
    ]


# --------------------------------------------------------------------------- #
# Predicting from a Terraform plan
# --------------------------------------------------------------------------- #


def _tf(address, actions, before, after, unknown=None):
    return {
        "address": address,
        "type": "aws_ssm_parameter",
        "change": {
            "actions": actions,
            "before": before,
            "after": after,
            "after_unknown": unknown or {},
        },
    }


def test_terraform_plan_values():
    name = f"/idp/{HOST}/"
    plan = {
        "resource_changes": [
            _tf(
                "a",
                ["update"],
                {"name": name + "UserPoolId", "value": "p1"},
                {"name": name + "UserPoolId", "value": "p2"},
            ),
            _tf(
                "b",
                ["update"],
                {"name": name + "UserPoolClientId", "value": "c1"},
                {"name": name + "UserPoolClientId"},
                {"value": True},
            ),
            _tf(
                "c",
                ["update"],
                {"name": name + "WebUIBucketName", "value": "w"},
                {"name": name + "WebUIBucketName", "value": "w", "description": "d"},
            ),
            _tf(
                "d",
                ["delete"],
                {"name": name + "TestSetBucketName", "value": "t"},
                None,
            ),
            _tf(
                "e",
                ["delete", "create"],
                {"name": name + "InputBucketName", "value": "i"},
                {"name": name + "InputBucketName", "value": "i"},
            ),
            _tf(
                "f",
                ["update"],
                {"name": "/idp/other/UserPoolId", "value": "1"},
                {"name": "/idp/other/UserPoolId", "value": "2"},
            ),
            _tf("g", ["create"], None, {"name": name + "New", "value": "n"}),
            _tf(
                "h",
                ["no-op"],
                {"name": name + "OutputBucketName", "value": "o"},
                {"name": name + "OutputBucketName", "value": "o"},
            ),
            {
                "address": "x",
                "type": "aws_s3_bucket",
                "change": {"actions": ["update"]},
            },
        ]
    }
    changes = drift.changes_from_terraform_plan(plan, HOST).changes
    assert set(changes) == {
        "UserPoolId",
        "UserPoolClientId",
        "TestSetBucketName",
        "InputBucketName",
    }
    assert changes["UserPoolId"].new_value == "p2"
    assert "unknown until deploy" in changes["UserPoolClientId"].text()
    assert changes["TestSetBucketName"].certainty == drift.REMOVED
    assert "replaced" in changes["InputBucketName"].reason


def test_an_unknown_terraform_value_is_a_change_even_when_the_old_one_is_not_shown():
    """A plan can leave a value out of ``before`` as well as ``after``; comparing the
    two would then read an unknown new value as no change."""
    name = f"/idp/{HOST}/UserPoolClientId"
    plan = {
        "resource_changes": [
            _tf("a", ["update"], {"name": name}, {"name": name}, {"value": True})
        ]
    }
    change = drift.changes_from_terraform_plan(plan, HOST).changes["UserPoolClientId"]
    assert change.certainty == drift.WILL_CHANGE
    assert "unknown until deploy" in change.text()


# --------------------------------------------------------------------------- #
# Who is affected
# --------------------------------------------------------------------------- #


def _extension(
    feature="sample",
    source="ssm",
    names=("UserPoolClientId",),
    status="UPDATE_COMPLETE",
    **kw,
):
    return drift.Extension(
        feature_id=feature,
        stack_name=f"{HOST}-feature-{feature}",
        stack_id=EXT_ID,
        region="us-west-2",
        host_values=list(names),
        source=source,
        status=status,
        template_body="{}",
        **kw,
    )


def _prediction(**changes):
    prediction = drift.Prediction()
    for name, certainty in changes.items():
        prediction.changes[name] = drift.ValueChange(name, certainty, "test")
    return prediction


def test_an_ssm_extension_reading_a_changing_value_is_affected_and_re_appliable():
    plan = drift.assess(
        FakeCfn(),
        HOST,
        _prediction(UserPoolClientId=drift.WILL_CHANGE),
        [_extension(), _extension("other", names=("UserPoolId",))],
    )
    assert [a.extension.feature_id for a in plan.affected] == ["sample"]
    assert plan.ok()
    assert any("applied again" in line for line in plan.lines())


def test_an_extension_that_cannot_be_reapplied_is_refused_and_the_override_names_it():
    plan = drift.assess(
        FakeCfn(),
        HOST,
        _prediction(UserPoolClientId=drift.MAY_CHANGE),
        [_extension(status="UPDATE_IN_PROGRESS")],
    )
    assert not plan.ok()
    assert plan.ok(allow_stale=True)
    assert "UPDATE_IN_PROGRESS" in plan.refusals[0]
    assert plan.stale_lines() == [
        f"sample ({HOST}-feature-sample) keeps its current value of UserPoolClientId"
    ]


def test_an_extension_whose_stack_is_gone_is_refused():
    plan = drift.assess(
        FakeCfn(),
        HOST,
        _prediction(UserPoolClientId=drift.WILL_CHANGE),
        [_extension(problem="its stack does not exist")],
    )
    assert "does not exist" in plan.refusals[0]


def test_a_terraform_extension_is_refused_with_the_command_until_a_reapplier_is_registered(
    monkeypatch,
):
    ext = _extension(deployer="terraform")
    plan = drift.assess(
        FakeCfn(), HOST, _prediction(UserPoolClientId=drift.WILL_CHANGE), [ext]
    )
    assert "terraform -chdir=" in plan.refusals[0]
    monkeypatch.setitem(drift._REAPPLIERS, "terraform", lambda *a, **k: None)
    assert drift.assess(
        FakeCfn(), HOST, _prediction(UserPoolClientId=drift.WILL_CHANGE), [ext]
    ).ok()


def test_an_imported_export_that_will_change_is_a_refusal_the_override_does_not_lift():
    cfn = FakeCfn()
    cfn.imports = {f"{HOST}-UserPoolClientId": [f"{HOST}-feature-old"]}
    plan = drift.assess(
        cfn,
        HOST,
        _prediction(UserPoolClientId=drift.WILL_CHANGE),
        [_extension(source="exports")],
    )
    assert plan.affected == []
    assert not plan.ok(allow_stale=True)
    assert "--host-value-source ssm" in plan.hard_refusals[0]


def test_an_imported_export_that_may_change_is_a_note():
    cfn = FakeCfn()
    cfn.imports = {f"{HOST}-UserPoolClientId": [f"{HOST}-feature-old"]}
    plan = drift.assess(cfn, HOST, _prediction(UserPoolClientId=drift.MAY_CHANGE), [])
    assert plan.ok()
    assert any("may change" in n for n in plan.notes)


def test_an_uncertain_prediction_names_the_extensions_it_cannot_clear():
    prediction = drift.Prediction(gaps=["part unread"])
    plan = drift.assess(FakeCfn(), HOST, prediction, [_extension()])
    assert plan.affected == []
    assert any("not known until after it" in n for n in plan.notes)
    assert not any("changes no host value" in line for line in plan.lines())


def test_no_change_is_reported_only_when_the_prediction_is_complete():
    assert (
        "This update changes no host value extensions read."
        in drift.assess(FakeCfn(), HOST, drift.Prediction(), []).lines()
    )


# --------------------------------------------------------------------------- #
# Loading an extension
# --------------------------------------------------------------------------- #


def test_load_extension_unions_recorded_names_with_those_its_template_reads():
    cfn = FakeCfn()
    cfn.stacks[EXT_ID] = {
        "StackId": EXT_ID,
        "StackStatus": "UPDATE_COMPLETE",
        "CreationTime": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "Parameters": [{"ParameterKey": "HostValueSource", "ParameterValue": "ssm"}],
    }
    cfn.templates[EXT_ID] = (
        "Value: !Sub '{{resolve:ssm:/idp/${MainStackName}/WebUIBucketName}}'\n"
    )
    ext = drift.load_extension(
        cfn,
        {
            "featureId": "s",
            "stackName": "n",
            "stackId": EXT_ID,
            "hostValues": ["UserPoolId"],
        },
        "us-west-2",
    )
    assert ext.host_values == ["UserPoolId", "WebUIBucketName"]
    assert ext.source == "ssm"
    assert ext.problem is None


def test_load_extension_records_why_it_cannot_be_read():
    ext = drift.load_extension(
        FakeCfn(), {"featureId": "s", "stackName": "n", "stackId": EXT_ID}, "us-west-2"
    )
    assert "cannot be read" in (ext.problem or "")
    tf = drift.load_extension(
        FakeCfn(),
        {"featureId": "s", "stackName": "n", "stackId": "x/terraform"},
        "us-west-2",
    )
    assert tf.terraform and tf.problem is None


# --------------------------------------------------------------------------- #
# Re-applying
# --------------------------------------------------------------------------- #


def _reapply_cfn(body):
    cfn = FakeCfn()
    cfn.templates[EXT_ID] = body
    cfn.stacks[EXT_ID] = {
        "StackId": EXT_ID,
        "StackStatus": "UPDATE_COMPLETE",
        "Parameters": [
            {"ParameterKey": "MainStackName", "ParameterValue": HOST},
            {"ParameterKey": "HostValueSource", "ParameterValue": "exports"},
            {"ParameterKey": "Secret", "ParameterValue": "****"},
        ],
    }
    return cfn


def test_reapply_stages_a_large_template_and_keeps_every_parameter(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    body = "# " + "x" * 60000
    cfn, s3 = _reapply_cfn(body), FakeS3()
    result = drift.reapply(
        cfn, s3, "bucket", "us-west-2", _extension(), ["UserPoolClientId"]
    )
    assert result.outcome == "updated", result.text()
    (update,) = cfn.updates
    assert update["TemplateURL"].startswith(
        "https://s3.us-west-2.amazonaws.com/bucket/idp-cli/host-value-reapply/"
    )
    assert "TemplateBody" not in update
    assert update["Parameters"] == [
        {"ParameterKey": "MainStackName", "UsePreviousValue": True},
        {"ParameterKey": "HostValueSource", "UsePreviousValue": True},
        {"ParameterKey": "Secret", "UsePreviousValue": True},
    ]
    assert s3.objects == {} and len(s3.deleted) == 1


def test_reapply_reads_the_template_with_the_original_stage_and_passes_a_small_one_inline(
    monkeypatch,
):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn = _reapply_cfn({"Resources": {}})
    seen = []
    original = cfn.get_template

    def spy(**kwargs):
        seen.append(kwargs)
        return original(**kwargs)

    cfn.get_template = spy  # type: ignore[method-assign]
    drift.reapply(cfn, FakeS3(), "bucket", "us-west-2", _extension())
    assert seen == [{"StackName": EXT_ID, "TemplateStage": "Original"}]
    assert json.loads(cfn.updates[0]["TemplateBody"]) == {"Resources": {}}


def test_pin_versions_pins_each_published_reference_and_replaces_an_earlier_pin():
    body = (
        "A: !Sub '{{resolve:ssm:/idp/${MainStackName}/UserPoolClientId}}'\n"
        "B: !Sub '{{resolve:ssm:/idp/${MainStackName}/UserPoolId:1}}'\n"
        "C: !Sub '{{resolve:ssm:/idp/${MainStackName}/NotPublished}}'\n"
        "D: !Sub '{{resolve:ssm:/other/${MainStackName}/UserPoolId}}'\n"
    )
    text, pinned = drift.pin_versions(body, {"UserPoolClientId": 3, "UserPoolId": 2})
    assert pinned == ["UserPoolClientId", "UserPoolId"]
    assert "/UserPoolClientId:3}}" in text
    assert "/UserPoolId:2}}" in text and "/UserPoolId:1}}" not in text
    assert "/NotPublished}}" in text
    assert "{{resolve:ssm:/other/${MainStackName}/UserPoolId}}" in text


def test_reapply_submits_the_template_with_its_references_pinned(monkeypatch):
    """A !Sub reference is resolved again only when its text changes (measured), so
    the submitted template must carry the current version of each value it reads."""
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    body = "Value: !Sub '{{resolve:ssm:/idp/${MainStackName}/UserPoolClientId}}'\n"
    cfn = _reapply_cfn(body)
    result = drift.reapply(
        cfn,
        FakeS3(),
        "bucket",
        "us-west-2",
        _extension(),
        ["UserPoolClientId"],
        pins={"UserPoolClientId": 2},
    )
    assert result.outcome == "updated" and result.pinned == ["UserPoolClientId"]
    assert "/UserPoolClientId:2}}" in cfn.updates[0]["TemplateBody"]


def test_rehearse_pins_as_the_reapply_will(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn = _reapply_cfn("{}")
    ext = _extension()
    ext.template_body = "V: !Sub '{{resolve:ssm:/idp/${MainStackName}/UserPoolId}}'\n"
    assert (
        drift.rehearse(cfn, FakeS3(), "b", "us-west-2", ext, {"UserPoolId": 7}) is None
    )
    assert "/UserPoolId:7}}" in cfn.created[0]["TemplateBody"]


def test_reapply_can_switch_the_source(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn = _reapply_cfn("{}")
    drift.reapply(cfn, FakeS3(), "bucket", "us-west-2", _extension(), source="ssm")
    assert {"ParameterKey": "HostValueSource", "ParameterValue": "ssm"} in cfn.updates[
        0
    ]["Parameters"]


def test_switching_the_source_is_refused_when_the_template_does_not_declare_it():
    cfn = _reapply_cfn("{}")
    cfn.declared = {"MainStackName", "Secret"}
    result = drift.reapply(
        cfn, FakeS3(), "bucket", "us-west-2", _extension(), source="ssm"
    )
    assert (
        result.outcome == "refused" and "declares no HostValueSource" in result.detail
    )
    assert cfn.updates == []


def test_only_parameters_the_template_declares_are_submitted(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn = _reapply_cfn("{}")
    cfn.declared = {"MainStackName", "HostValueSource"}
    drift.reapply(cfn, FakeS3(), "bucket", "us-west-2", _extension())
    keys = [p["ParameterKey"] for p in cfn.updates[0]["Parameters"]]
    assert keys == ["MainStackName", "HostValueSource"]
    assert cfn.validated == ["body"]


def test_reapply_reports_nothing_to_update_and_failures():
    cfn = _reapply_cfn("{}")
    cfn.update_error = _client_error(
        "ValidationError", "No updates are to be performed."
    )
    assert (
        drift.reapply(cfn, FakeS3(), "b", "us-west-2", _extension()).outcome
        == "unchanged"
    )
    cfn.update_error = _client_error("AccessDenied", "not authorized")
    failed = drift.reapply(cfn, FakeS3(), "b", "us-west-2", _extension())
    assert (
        failed.outcome == "failed"
        and "not authorized" in failed.detail
        and not failed.ok
    )


def test_reapply_reports_a_rolled_back_update(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn = _reapply_cfn("{}")
    cfn.final_status = "UPDATE_ROLLBACK_COMPLETE"
    result = drift.reapply(cfn, FakeS3(), "b", "us-west-2", _extension())
    assert result.outcome == "failed"
    assert "UPDATE_ROLLBACK_COMPLETE" in result.detail and "denied" in result.detail


def test_a_terraform_extension_is_refused_by_reapply_without_a_reapplier():
    result = drift.reapply(
        FakeCfn(), FakeS3(), "b", "us-west-2", _extension(deployer="terraform")
    )
    assert result.outcome == "refused" and "terraform -chdir=" in result.detail


def test_rehearse_keeps_the_staged_template_until_its_change_set_has_finished(
    monkeypatch,
):
    """CloudFormation may read a TemplateURL after CreateChangeSet returns."""
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn, s3 = _reapply_cfn("{}"), FakeS3()
    ext = _extension()
    ext.template_body = "# " + "x" * 60000
    present_while_polled = []
    original = cfn.describe_change_set

    def polled(**kwargs):
        present_while_polled.append(bool(s3.objects))
        return original(**kwargs)

    cfn.describe_change_set = polled  # type: ignore[method-assign]
    assert drift.rehearse(cfn, s3, "b", "us-west-2", ext) is None
    assert present_while_polled == [True]
    assert s3.objects == {} and len(s3.deleted) == 1


def test_rehearse_treats_no_changes_as_success_and_deletes_its_change_set(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    cfn = _reapply_cfn("{}")
    assert drift.rehearse(cfn, FakeS3(), "b", "us-west-2", _extension()) is None
    assert cfn.deleted == ["rehearsal-1"]
    cfn.rehearsal_status = (
        "FAILED",
        "Unable to fetch parameters [/idp/x/UserPoolId] from parameter store",
    )
    assert "Unable to fetch parameters" in (
        drift.rehearse(cfn, FakeS3(), "b", "us-west-2", _extension()) or ""
    )


# --------------------------------------------------------------------------- #
# Values before and after
# --------------------------------------------------------------------------- #


def test_snapshot_and_changed_names_leave_out_the_contract_version():
    ssm = FakeSsm({"UserPoolId": "a", "ContractVersion": "1"})
    assert drift.snapshot(ssm, HOST) == {"UserPoolId": "a"}
    assert drift.changed_names(
        {"A": "1", "B": "2"}, {"A": "1", "B": "3", "C": "4"}
    ) == {"B", "C"}


def test_snapshot_leaves_out_the_contract_revision_and_the_client_values():
    """No extension can read them, so a host update that adds or changes one
    (0.7.0 to 0.7.1 adds five) leaves no extension on a stale value (#2880).
    EvaluationBaselineBucketName, added beside them, is a host value and stays."""
    ssm = FakeSsm(
        {
            "UserPoolId": "a",
            "ContractRevision": "2",
            "StateMachineArn": "arn",
            "LookupFunctionName": "f",
            "DocumentQueueUrl": "q",
            "HITLTableName": "t",
            "EvaluationBaselineBucketName": "b",
        }
    )
    assert drift.snapshot(ssm, HOST) == {
        "UserPoolId": "a",
        "EvaluationBaselineBucketName": "b",
    }
    template = {
        "Resources": {
            "Revision": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {
                    "Name": {"Fn::Sub": "/idp/${MainStackName}/ContractRevision"},
                    "Value": "2",
                },
            },
            "Machine": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {
                    "Name": {"Fn::Sub": "/idp/${MainStackName}/StateMachineArn"},
                    "Value": {"Ref": "StateMachineArn"},
                },
            },
        }
    }
    assert drift.host_parameters(template) == {}


def test_stale_extensions_compares_the_value_at_the_last_apply_with_now():
    applied = datetime(2026, 12, 1, tzinfo=timezone.utc)
    name = f"/idp/{HOST}/UserPoolClientId"
    other = f"/idp/{HOST}/UserPoolId"
    ssm = FakeSsm(
        {"UserPoolClientId": "new", "UserPoolId": "p"},
        {
            name: [
                {"Value": "old", "LastModifiedDate": applied - timedelta(days=3)},
                {"Value": "new", "LastModifiedDate": applied + timedelta(days=1)},
            ],
            other: [{"Value": "p", "LastModifiedDate": applied - timedelta(days=3)}],
        },
    )
    ext = _extension(
        names=("UserPoolClientId", "UserPoolId", "WebUIBucketName"),
        last_applied=applied,
    )
    ((found, stale, unknown),) = drift.stale_extensions(ssm, HOST, [ext])
    assert found is ext
    assert stale == ["UserPoolClientId", "WebUIBucketName"]
    assert unknown == []
    current = _extension(feature="cur", names=("UserPoolId",), last_applied=applied)
    assert drift.stale_extensions(ssm, HOST, [current]) == []


def test_a_value_with_no_history_before_the_last_apply_is_unknown():
    applied = datetime(2026, 12, 1, tzinfo=timezone.utc)
    ssm = FakeSsm(
        {"UserPoolId": "p"},
        {
            f"/idp/{HOST}/UserPoolId": [
                {"Value": "p", "LastModifiedDate": applied + timedelta(days=1)}
            ]
        },
    )
    ((_, stale, unknown),) = drift.stale_extensions(
        ssm, HOST, [_extension(names=("UserPoolId",), last_applied=applied)]
    )
    assert stale == [] and unknown == ["UserPoolId"]


def test_a_pinned_reference_is_stale_when_its_version_holds_an_old_value():
    """The history comparison is fooled by an update that resolved nothing again
    (measured: resubmitting a !Sub reference unchanged); a pinned version is not."""
    applied = datetime(2026, 12, 1, tzinfo=timezone.utc)
    ssm = FakeSsm({"UserPoolClientId": "new", "UserPoolId": "p"})
    ssm.versions = {"UserPoolClientId": 2, "UserPoolId": 1}
    ssm.history = {
        f"/idp/{HOST}/UserPoolClientId": [
            {"Version": 1, "Value": "old"},
            {"Version": 2, "Value": "new"},
        ]
    }
    body = (
        "A: !Sub '{{resolve:ssm:/idp/${MainStackName}/UserPoolClientId:1}}'\n"
        "B: !Sub '{{resolve:ssm:/idp/${MainStackName}/UserPoolId:1}}'\n"
    )
    ext = _extension(names=("UserPoolClientId", "UserPoolId"), last_applied=applied)
    ext.template_body = body
    ((_, stale, unknown),) = drift.stale_extensions(ssm, HOST, [ext])
    assert stale == ["UserPoolClientId"] and unknown == []
    ext.template_body = body.replace("UserPoolClientId:1", "UserPoolClientId:2")
    assert drift.stale_extensions(ssm, HOST, [ext]) == []
    assert drift.pinned_versions("x/UserPoolId:3}} y/UserPoolId:2}}") == {}
    assert drift.pinned_versions(body) == {"UserPoolClientId": 1, "UserPoolId": 1}


# --------------------------------------------------------------------------- #
# Cases the first review found reported as certain no-change
# --------------------------------------------------------------------------- #


def test_a_parameter_the_new_template_drops_is_reported_removed():
    new_fp = json.loads(json.dumps(FP_TEMPLATE))
    del new_fp["Resources"]["HostValueUserPoolIdParameter"]
    cfn = _cfn_with(_root_change_set([]), [], fp_template=new_fp)
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    assert prediction.changes["UserPoolId"].certainty == drift.REMOVED


def test_a_condition_reading_a_changed_parameter_makes_the_value_it_chooses_may_change():
    new_fp = json.loads(json.dumps(FP_TEMPLATE))
    new_fp["Conditions"] = {"UseA": {"Fn::Equals": [{"Ref": "Mode"}, "a"]}}
    new_fp["Resources"]["HostValueUserPoolIdParameter"]["Properties"]["Value"] = {
        "Fn::If": ["UseA", {"Ref": "PoolA"}, {"Ref": "PoolB"}]
    }
    running = json.loads(json.dumps(new_fp))
    root = json.loads(json.dumps(ROOT_TEMPLATE))
    root["Resources"]["FeaturePlatformStack"]["Properties"]["Parameters"]["Mode"] = {
        "Ref": "RootMode"
    }
    cfn = _cfn_with(_root_change_set([]), [], fp_template=new_fp)
    cfn.templates[FP_ID] = running
    cfn.templates[ROOT_CS] = json.dumps(root)
    cfn.templates[ROOT_ID] = json.dumps(root)
    prediction = drift.changes_from_change_set(
        cfn,
        ROOT_CS,
        ROOT_ID,
        HOST,
        incoming={
            "RootMode": (drift.WILL_CHANGE, "the stack parameter RootMode changes")
        },
    )
    change = prediction.changes["UserPoolId"]
    assert change.certainty == drift.MAY_CHANGE and "condition UseA" in change.reason


def test_a_changed_mapping_makes_a_value_that_reads_it_may_change():
    new_fp = json.loads(json.dumps(FP_TEMPLATE))
    new_fp["Mappings"] = {"Pools": {"x": {"id": "new"}}}
    new_fp["Resources"]["HostValueUserPoolIdParameter"]["Properties"]["Value"] = {
        "Fn::FindInMap": ["Pools", "x", "id"]
    }
    running = json.loads(json.dumps(new_fp))
    running["Mappings"] = {"Pools": {"x": {"id": "old"}}}
    cfn = _cfn_with(_root_change_set([]), [], fp_template=new_fp)
    cfn.templates[FP_ID] = running
    change = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST).changes[
        "UserPoolId"
    ]
    assert change.certainty == drift.MAY_CHANGE and "mapping Pools" in change.reason


def test_a_nested_parameter_the_parent_rewires_to_an_unchanged_resource_may_change():
    new_root = json.loads(json.dumps(ROOT_TEMPLATE))
    new_root["Resources"]["OtherPool"] = {"Type": "AWS::Cognito::UserPool"}
    new_root["Resources"]["FeaturePlatformStack"]["Properties"]["Parameters"][
        "UserPoolId"
    ] = {"Ref": "OtherPool"}
    cfn = _cfn_with(_root_change_set([]), [])
    cfn.templates[ROOT_CS] = json.dumps(new_root)
    change = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST).changes[
        "UserPoolId"
    ]
    assert (
        change.certainty == drift.MAY_CHANGE and "different expression" in change.reason
    )


# --------------------------------------------------------------------------- #
# Reporting at the edges
# --------------------------------------------------------------------------- #


def test_a_value_the_host_no_longer_publishes_fails_the_reapply_without_an_update():
    cfn = _reapply_cfn("{}")
    result = drift.reapply(
        cfn,
        FakeS3(),
        "bucket",
        "us-west-2",
        _extension(),
        ["UserPoolId", "WebUIBucketName"],
        pins={"WebUIBucketName": 1},
    )
    assert result.outcome == "failed" and not result.ok
    assert "no longer publishes UserPoolId" in result.detail
    assert cfn.updates == []


def test_a_staging_failure_is_reported_by_the_rehearsal_and_the_reapply():
    def no_bucket():
        raise _client_error("AccessDenied", "s3:ListAllMyBuckets denied")

    cfn = _reapply_cfn("# " + "x" * 60000)
    ext = _extension()
    ext.template_body = "# " + "x" * 60000
    problem = drift.rehearse(cfn, FakeS3(), no_bucket, "us-west-2", ext)
    assert (
        problem and "could not be staged" in problem and "ListAllMyBuckets" in problem
    )
    result = drift.reapply(cfn, FakeS3(), no_bucket, "us-west-2", _extension())
    assert result.outcome == "failed" and "could not be staged" in result.detail


def test_a_small_template_needs_no_staging_bucket(monkeypatch):
    monkeypatch.setattr(drift.time, "sleep", lambda _s: None)
    asked = []

    def bucket():
        asked.append(1)
        return "b"

    drift.reapply(_reapply_cfn("{}"), FakeS3(), bucket, "us-west-2", _extension())
    assert asked == []


def test_the_staged_url_uses_the_s3_clients_endpoint():
    """An endpoint no fallback would produce, so the test sees the client's own."""
    s3 = FakeS3()
    s3.meta = type(  # type: ignore[attr-defined]
        "M", (), {"endpoint_url": "https://s3.custom-endpoint.example"}
    )()
    _, url = drift.stage_template(s3, "b", "us-west-2", _extension(), "{}")
    assert url.startswith("https://s3.custom-endpoint.example/b/idp-cli/")


def test_an_unpinned_stack_whose_last_update_rolled_back_is_unknown_not_current():
    """A rolled-back re-apply moves LastUpdatedTime without changing the value held,
    so the history comparison would call it current."""
    applied = datetime(2026, 12, 1, tzinfo=timezone.utc)
    name = f"/idp/{HOST}/UserPoolClientId"
    ssm = FakeSsm(
        {"UserPoolClientId": "new"},
        {name: [{"Value": "new", "LastModifiedDate": applied - timedelta(minutes=20)}]},
    )
    ext = _extension(status="UPDATE_ROLLBACK_COMPLETE", last_applied=applied)
    ((_, stale, unknown),) = drift.stale_extensions(ssm, HOST, [ext])
    assert stale == [] and unknown == ["UserPoolClientId"]


def test_the_override_prints_left_stale_rather_than_refused():
    plan = drift.assess(
        FakeCfn(),
        HOST,
        _prediction(UserPoolClientId=drift.WILL_CHANGE),
        [_extension(status="UPDATE_IN_PROGRESS")],
    )
    assert any(line.startswith("Refused: ") for line in plan.lines())
    lines = plan.lines(allow_stale=True)
    assert not any(line.startswith("Refused: ") for line in lines)
    assert any(line.startswith("Left stale: ") for line in lines)


# --------------------------------------------------------------------------- #
# Second review round
# --------------------------------------------------------------------------- #


def test_an_edited_condition_makes_the_value_it_chooses_may_change():
    new_fp = json.loads(json.dumps(FP_TEMPLATE))
    new_fp["Conditions"] = {"UseA": {"Fn::Equals": [{"Ref": "Mode"}, "b"]}}
    new_fp["Resources"]["HostValueUserPoolIdParameter"]["Properties"]["Value"] = {
        "Fn::If": ["UseA", {"Ref": "PoolA"}, {"Ref": "PoolB"}]
    }
    running = json.loads(json.dumps(new_fp))
    running["Conditions"] = {"UseA": {"Fn::Equals": [{"Ref": "Mode"}, "a"]}}
    cfn = _cfn_with(_root_change_set([]), [], fp_template=new_fp)
    cfn.templates[FP_ID] = running
    prediction = drift.changes_from_change_set(cfn, ROOT_CS, ROOT_ID, HOST)
    change = prediction.changes["UserPoolId"]
    assert change.certainty == drift.MAY_CHANGE and "is changed" in change.reason


def test_a_pinned_version_that_holds_the_current_value_is_not_stale():
    """A rolled-back host update, or an edit to a parameter's description, adds a
    version without changing the value."""
    ssm = FakeSsm({"UserPoolClientId": "c1"})
    ssm.versions = {"UserPoolClientId": 3}
    ssm.history = {
        f"/idp/{HOST}/UserPoolClientId": [
            {"Version": 1, "Value": "c1"},
            {"Version": 2, "Value": "c2"},
            {"Version": 3, "Value": "c1"},
        ]
    }
    ext = _extension(last_applied=datetime(2026, 12, 1, tzinfo=timezone.utc))
    ext.template_body = (
        "A: '{{resolve:ssm:/idp/${MainStackName}/UserPoolClientId:1}}'\n"
    )
    assert drift.stale_extensions(ssm, HOST, [ext]) == []
    ssm.history = {}
    ((_, stale, unknown),) = drift.stale_extensions(ssm, HOST, [ext])
    assert stale == [] and unknown == ["UserPoolClientId"]


def test_the_url_fallback_uses_the_china_suffix():
    assert drift._s3_url(object(), "cn-north-1", "b", "k").startswith(
        "https://s3.cn-north-1.amazonaws.com.cn/"
    )
    assert drift._s3_url(object(), "us-west-2", "b", "k") == (
        "https://s3.us-west-2.amazonaws.com/b/k"
    )


# --------------------------------------------------------------------------- #
# Fourth review round
# --------------------------------------------------------------------------- #


def test_a_registration_recording_deployer_terraform_alone_is_a_terraform_install():
    ext = drift.load_extension(
        FakeCfn(),
        {
            "featureId": "s",
            "stackName": "n",
            "stackId": EXT_ID,
            "artifact": {"deployer": "terraform"},
        },
        "us-west-2",
    )
    assert ext.terraform and ext.problem is None


def test_each_parameters_history_is_read_once_per_stale_check():
    applied = datetime(2026, 12, 1, tzinfo=timezone.utc)
    name = f"/idp/{HOST}/UserPoolClientId"
    ssm = FakeSsm(
        {"UserPoolClientId": "new"},
        {
            name: [
                {
                    "Version": 1,
                    "Value": "old",
                    "LastModifiedDate": applied - timedelta(days=1),
                },
                {
                    "Version": 2,
                    "Value": "new",
                    "LastModifiedDate": applied + timedelta(days=1),
                },
            ]
        },
    )
    ssm.versions = {"UserPoolClientId": 2}
    reads = []
    paginator = ssm.get_paginator

    def counted(kind):
        if kind == "get_parameter_history":
            reads.append(kind)
        return paginator(kind)

    ssm.get_paginator = counted  # type: ignore[method-assign]
    unpinned = _extension("a", last_applied=applied)
    pinned = _extension("b", last_applied=applied)
    pinned.template_body = (
        "A: '{{resolve:ssm:/idp/${MainStackName}/UserPoolClientId:1}}'\n"
    )
    other_pin = _extension("c", last_applied=applied)
    other_pin.template_body = pinned.template_body
    found = drift.stale_extensions(ssm, HOST, [unpinned, pinned, other_pin])
    assert [e.feature_id for e, _, _ in found] == ["a", "b", "c"]
    assert len(reads) == 1


# ---------------------------------------------------------------------------
# publishes_contract (#2883)
# ---------------------------------------------------------------------------


class _ContractSsm:
    def __init__(self, error_code=None):
        self.error_code = error_code
        self.names = []

    def get_parameter(self, Name):  # noqa: N803 - boto3 parameter name
        self.names.append(Name)
        if self.error_code:
            raise _client_error(self.error_code)
        return {"Parameter": {"Name": Name, "Value": "1"}}


def test_publishes_contract_reads_the_contract_version_parameter():
    ssm = _ContractSsm()
    assert drift.publishes_contract(ssm, "H") is True
    assert ssm.names == ["/idp/H/ContractVersion"]


def test_publishes_contract_is_false_when_the_parameter_is_absent():
    assert drift.publishes_contract(_ContractSsm("ParameterNotFound"), "H") is False


def test_publishes_contract_raises_any_other_error():
    with pytest.raises(ClientError):
        drift.publishes_contract(_ContractSsm("AccessDeniedException"), "H")


CONTRACT_ONLY = (
    "HostDeploymentTool",
    "ExtensionTerraformStateBucketName",
    "ExtensionTerraformPermissionsBoundaryArn",
    "FeaturePlatformSimulatorControlEndpoint",
)


def test_the_names_that_are_not_host_values_are_the_feature_sdks_contract_names():
    """Both packages say which names under /idp/<host>/ no extension reads; a name
    one of them misses is reported as a host value an update changes."""
    from idp_feature_sdk import host_values

    assert drift.NOT_HOST_VALUES == frozenset(host_values.CONTRACT_NAMES)


@pytest.mark.parametrize("name", CONTRACT_ONLY)
def test_a_contract_value_the_host_publishes_is_not_a_host_value(name: str):
    template = {
        "Resources": {
            "P": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {
                    "Name": {"Fn::Sub": f"/idp/${{AWS::StackName}}/{name}"},
                    "Value": "x",
                },
            }
        }
    }
    assert drift.host_parameters(template) == {}
    assert drift._name_of(HOST, f"/idp/{HOST}/{name}") is None
    assert drift.names_read_by_template(f"/idp/${{MainStackName}}/{name}") == set()
