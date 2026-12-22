# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""No extension template has a dependency cycle once SAM has expanded it.

CloudFormation refuses a stack whose resources depend on each other in a circle
("Circular dependency between resources"), and the cycle can exist only in the
expanded template: an ``HttpApi`` event makes SAM write the route's integration into
the API's definition, so the API depends on the function. An upgrade neutraliser
that waits for that API, while the function reads the value of a renamed custom
resource that waits for the neutraliser, closes such a cycle; two out-of-tree
extensions were refused that way on deploy. ``scripts/feature_upgrade_neutraliser.py``
now orders over the edges SAM adds (``dependency_edges``) and refuses an ordering it
cannot write without a cycle; this checks the outcome on the expanded template
(``sam_cycles``, the transform ``cfn-lint`` runs), for every extension in the tree
and for out-of-tree fixtures of the shape that cycled.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import feature_upgrade_neutraliser as fun  # noqa: E402
import image_inventory  # noqa: E402
import sam_cycles  # noqa: E402

pytestmark = pytest.mark.unit

SAMPLE = REPO / "feature-platform" / "sample-feature"

#: A renamed custom resource served by a small inline function of its own; it waits
#: for the upgrade neutraliser, as a renamed one does.
SETTINGS = """
  SettingsFunctionRole:
    Type: AWS::IAM::Role
    Properties:
      PermissionsBoundary: !If [HasPermissionsBoundary, !Ref PermissionsBoundaryArn, !Ref 'AWS::NoValue']
      AssumeRolePolicyDocument:
        Version: '2012-10-17'
        Statement:
          - Effect: Allow
            Principal: { Service: !Sub 'lambda.${AWS::URLSuffix}' }
            Action: sts:AssumeRole
      ManagedPolicyArns:
        - !Sub 'arn:${AWS::Partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole'

  SettingsFunction:
    Type: AWS::Lambda::Function
    Properties:
      Runtime: python3.12
      Handler: index.handler
      Timeout: 30
      Role: !GetAtt SettingsFunctionRole.Arn
      Code:
        ZipFile: |
          import cfnresponse
          def handler(event, context):
              cfnresponse.send(event, context, cfnresponse.SUCCESS, {"Value": "settings-ok"}, "settings")

  SettingsG2:
    Type: Custom::Settings
    # Renamed in this release, so it waits for the upgrade neutraliser.
    DependsOn: UpgradeNeutraliser
    Properties:
      ServiceToken: !GetAtt SettingsFunction.Arn
"""


def shaped_sample(destination: Path, *, through_globals: bool = False) -> Path:
    """sample-feature outside the checkout, in the shape that cycled.

    The ``HttpApi`` function reads ``SettingsG2``'s value. With ``through_globals``
    every function reads it, through ``Globals.Function``, the neutraliser's own among
    them, which no ordering can make acyclic while ``SettingsG2`` waits. Returns the
    template, without a neutraliser block.
    """
    shutil.copytree(
        SAMPLE,
        destination,
        ignore=shutil.ignore_patterns(
            "node_modules", "dist", ".aws-sam", "__pycache__"
        ),
    )
    path = destination / "template.yaml"
    text = fun._without_block(path.read_text(encoding="utf-8"))
    prefix = "feature-platform/sample-feature/"
    text = text.replace(f"- {prefix}template.yaml", "- template.yaml")
    text = text.replace(f"source: {prefix}", "source: ")
    value = "SETTINGS_VALUE: !GetAtt SettingsG2.Value"
    if through_globals:
        text = re.sub(
            r"^Globals:\n\n?  Function:\n",
            "Globals:\n  Function:\n    Environment:\n      Variables:\n"
            f"        {value}\n",
            text,
            count=1,
            flags=re.M,
        )
        assert value in text, "the template has no Globals.Function to extend"
    else:
        start = text.index("\n  FeatureApiFunction:\n")
        at = text.index("        Variables:\n", start) + len("        Variables:\n")
        text = text[:at] + f"          {value}\n" + text[at:]
    anchor = "\n  RegisterFeatureResourceG2:\n"
    text = text.replace(anchor, SETTINGS + anchor, 1)
    path.write_text(text, encoding="utf-8")
    return path


def _neutraliser_waits_for(path: Path) -> set[str]:
    resources = image_inventory.load_template(str(path), REPO)["Resources"]
    depends = resources["UpgradeNeutraliser"].get("DependsOn") or []
    return set([depends] if isinstance(depends, str) else depends)


#: Every tracked template one directory under feature-platform/: the extensions, and
#: the host's main-stack-extensions and seller-entitlement-service stacks, which the
#: host contract test does not read.
FEATURE_PLATFORM_TEMPLATES = sorted(
    subprocess.run(
        ["git", "ls-files", "feature-platform/*/template.yaml"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
)


def test_the_template_universe_is_not_empty():
    assert "feature-platform/sample-feature/template.yaml" in FEATURE_PLATFORM_TEMPLATES


@pytest.mark.parametrize("template", FEATURE_PLATFORM_TEMPLATES)
def test_no_feature_platform_template_has_a_cycle_once_expanded(template):
    assert sam_cycles.template_cycles(REPO / template) == []


def test_the_neutraliser_does_not_wait_for_an_api_whose_function_comes_after_it(
    tmp_path,
):
    path = shaped_sample(tmp_path / "sample-feature")
    assert fun.main(["--write", "--template", str(path)]) == 0
    waits = _neutraliser_waits_for(path)
    # SAM makes FeatureApi depend on FeatureApiFunction, which reads SettingsG2.
    assert "FeatureApi" not in waits and "FeatureApiFunction" not in waits
    assert sam_cycles.template_cycles(path) == []


def test_the_cycle_check_sees_the_cycle_a_sam_blind_ordering_writes(tmp_path):
    """The ordering the generator wrote before it knew SAM's edges: the neutraliser
    waiting for FeatureApi. The expanded template then has the cycle."""
    path = shaped_sample(tmp_path / "sample-feature")
    assert fun.main(["--write", "--template", str(path)]) == 0
    text = path.read_text(encoding="utf-8")
    sam_blind = text.replace(
        "    DependsOn:\n      - ", "    DependsOn:\n      - FeatureApi\n      - ", 1
    )
    path.write_text(sam_blind, encoding="utf-8")
    found = sam_cycles.template_cycles(path)
    assert found and {"FeatureApi", "UpgradeNeutraliser", "SettingsG2"} <= set(
        found[0]
    ), found


def test_an_ordering_that_would_close_a_cycle_is_refused_not_written(tmp_path, capsys):
    path = shaped_sample(tmp_path / "sample-feature", through_globals=True)
    before = path.read_text(encoding="utf-8")
    assert fun.main(["--write", "--template", str(path)]) == 1
    error = capsys.readouterr().err
    assert "SettingsG2" in error and "circular dependency" in error
    assert path.read_text(encoding="utf-8") == before


def test_without_the_wait_a_custom_resource_the_neutraliser_needs_is_refused(
    tmp_path, capsys
):
    """No cycle then, but SettingsG2 would be created before the neutraliser runs,
    and a custom resource created then acts before the previous release's Deletes
    are made harmless. Only the image bootstrap may be."""
    path = shaped_sample(tmp_path / "sample-feature", through_globals=True)
    text = path.read_text(encoding="utf-8").replace(
        "    # Renamed in this release, so it waits for the upgrade neutraliser.\n"
        "    DependsOn: UpgradeNeutraliser\n",
        "",
    )
    path.write_text(text, encoding="utf-8")
    assert fun.main(["--write", "--template", str(path)]) == 1
    error = capsys.readouterr().err
    assert "SettingsG2" in error and "created before the neutraliser" in error
    assert "Globals.Function" in error
    assert path.read_text(encoding="utf-8") == text


def test_sam_event_targets_and_globals_are_edges():
    resources = {
        "Fn": {
            "Type": "AWS::Serverless::Function",
            "Properties": {
                "Events": {
                    "A": {"Type": "HttpApi", "Properties": {"ApiId": {"Ref": "Http"}}},
                    "B": {"Type": "Api", "Properties": {"RestApiId": {"Ref": "Rest"}}},
                    "C": {"Type": "S3", "Properties": {"Bucket": {"Ref": "Bucket"}}},
                    "D": {
                        "Type": "Cognito",
                        "Properties": {"UserPool": {"Ref": "Pool"}},
                    },
                    "E": {
                        "Type": "SQS",
                        "Properties": {"Queue": {"Fn::GetAtt": ["Q", "Arn"]}},
                    },
                }
            },
        },
        "Http": {"Type": "AWS::Serverless::HttpApi"},
        "Rest": {"Type": "AWS::Serverless::Api"},
        "Bucket": {"Type": "AWS::S3::Bucket"},
        "Pool": {"Type": "AWS::Cognito::UserPool"},
        "Q": {"Type": "AWS::SQS::Queue"},
        "Value": {"Type": "Custom::Value"},
        "Plain": {"Type": "AWS::Lambda::Function", "Properties": {}},
    }
    globals_ = {"Function": {"Environment": {"Variables": {"V": {"Ref": "Value"}}}}}
    edges = fun.dependency_edges(resources, globals_)
    for target in ("Http", "Rest", "Bucket", "Pool"):
        assert "Fn" in edges[target], target
    # An SQS event's mapping belongs to the function: the queue does not depend on it.
    assert "Fn" not in edges["Q"] and "Q" in edges["Fn"]
    # Globals.Function applies to SAM functions only.
    assert "Value" in edges["Fn"] and "Value" not in edges["Plain"]


def test_a_state_machine_event_and_an_implicit_api_are_edges():
    resources = {
        "Machine": {
            "Type": "AWS::Serverless::StateMachine",
            "Properties": {
                "Events": {
                    "Start": {
                        "Type": "Api",
                        "Properties": {"RestApiId": {"Ref": "Rest"}},
                    }
                }
            },
        },
        "Rest": {"Type": "AWS::Serverless::Api"},
        # An HttpApi event naming no API: SAM creates ServerlessHttpApi for it.
        "Implicit": {
            "Type": "AWS::Serverless::Function",
            "Properties": {"Events": {"A": {"Type": "HttpApi"}}},
        },
        "Endpoint": {
            "Type": "AWS::SSM::Parameter",
            "Properties": {"Value": {"Fn::Sub": "https://${ServerlessHttpApi}/x"}},
        },
        "Value": {"Type": "Custom::Value"},
    }
    globals_ = {"HttpApi": {"Description": {"Ref": "Value"}}}
    edges = fun.dependency_edges(resources, globals_)
    assert "Machine" in edges["Rest"]
    assert edges["ServerlessHttpApi"] == {"Implicit", "Value"}
    assert "ServerlessHttpApi" in edges["Endpoint"]
    # Waiting through the implicit API: the parameter comes after the neutraliser.
    resources["Implicit"]["DependsOn"] = "UpgradeNeutraliser"
    assert {"Endpoint", "Implicit"} <= fun.after_neutraliser(resources, globals_)


#: A function with an Api event on a REST API, reading a value that waits for the
#: neutraliser, which waits for the REST API: the REST API depends on the function
#: once expanded, so this is a cycle.
REST_API_CYCLE = """\
AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Resources:
  Value:
    Type: Custom::Value
    DependsOn: UpgradeNeutraliser
    Properties:
      ServiceToken: arn:aws:lambda:us-east-1:111122223333:function:x
  Rest:
    Type: AWS::Serverless::Api
    Properties:
      StageName: prod
  Fn:
    Type: AWS::Serverless::Function
    Properties:
      Runtime: python3.12
      Handler: index.handler
      InlineCode: "def handler(e, c): pass"
      Environment:
        Variables:
          V: !GetAtt Value.Out
      Events:
        Get:
          Type: Api
          Properties:
            RestApiId: !Ref Rest
            Path: /x
            Method: get
  UpgradeNeutraliser:
    Type: Custom::IdpUpgradeNeutraliser
    DependsOn: Rest
    Properties:
      ServiceToken: arn:aws:lambda:us-east-1:111122223333:function:y
"""


def test_the_cycle_check_sees_a_cycle_through_a_rest_api(tmp_path):
    """cfn-lint's own transform replaces a REST API's definition before expanding,
    so the API never depends on its function there; this check keeps it."""
    path = tmp_path / "template.yaml"
    path.write_text(REST_API_CYCLE, encoding="utf-8")
    assert sam_cycles.template_cycles(path) == [
        ["Fn", "Rest", "UpgradeNeutraliser", "Value"]
    ]
    # And the generator's model sees the same edge.
    document = image_inventory.load_text(REST_API_CYCLE)
    assert "Fn" in fun.dependency_edges(document["Resources"])["Rest"]
