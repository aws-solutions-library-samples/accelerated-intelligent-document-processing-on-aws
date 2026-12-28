"""Parameters a Terraform host fixes (idp_tf.expand.TERRAFORM_FIXED_PARAMETERS).

``load_template`` fixes each of them in any template that declares it: the
parameter goes, every ``Ref`` and ``${name}`` becomes the literal, and every
condition that decides is folded out.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from idp_tf import expand
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.cli import VENDORED_SCHEMA
from idp_tf.expand import TERRAFORM_FIXED_PARAMETERS, load_template
from idp_tf.translate import Translator

HOST = """\
AWSTemplateFormatVersion: '2010-09-09'
Parameters:
  HostDeploymentTool:
    Type: String
    Default: cloudformation
    AllowedValues: [cloudformation, terraform]
  EnableRunner:
    Type: String
    Default: 'false'
Conditions:
  IsTerraformHost: !Equals [!Ref HostDeploymentTool, terraform]
  IsCloudFormationHost: !Not [!Condition IsTerraformHost]
  IsRunner: !And [!Condition IsTerraformHost, !Equals [!Ref EnableRunner, 'true']]
Resources:
  OnlyOnTerraform:
    Type: AWS::SQS::Queue
    Condition: IsTerraformHost
    Properties:
      QueueName: !Sub '${AWS::StackName}-${HostDeploymentTool}'
  OnlyOnCloudFormation:
    Type: AWS::SQS::Queue
    Condition: IsCloudFormationHost
  Runner:
    Type: AWS::SQS::Queue
    Condition: IsRunner
  Always:
    Type: AWS::SSM::Parameter
    DependsOn: [OnlyOnCloudFormation, OnlyOnTerraform]
    Properties:
      Type: String
      Name: !Sub '/idp/${AWS::StackName}/HostDeploymentTool'
      Value: !Ref HostDeploymentTool
      Description: !If [IsTerraformHost, on terraform, on cloudformation]
      Tags:
        Escaped: !Sub '${!HostDeploymentTool}'
        Local: !Sub ['${HostDeploymentTool}', {HostDeploymentTool: shadowed}]
Outputs:
  Tool:
    Condition: IsTerraformHost
    Value: !Ref HostDeploymentTool
  Gone:
    Condition: IsCloudFormationHost
    Value: x
"""


@pytest.fixture
def host(tmp_path: Path) -> dict:
    path = tmp_path / "template.yaml"
    path.write_text(HOST)
    return load_template(path)


def test_the_fixed_value_is_terraform():
    assert TERRAFORM_FIXED_PARAMETERS == {"HostDeploymentTool": "terraform"}


def test_the_parameter_is_removed_and_its_refs_become_the_literal(host):
    assert "HostDeploymentTool" not in host["Parameters"]
    assert "EnableRunner" in host["Parameters"]
    props = host["Resources"]["Always"]["Properties"]
    assert props["Value"] == "terraform"
    assert host["Outputs"]["Tool"] == {"Value": "terraform"}


def test_a_sub_naming_the_parameter_becomes_the_literal(host):
    queue = host["Resources"]["OnlyOnTerraform"]["Properties"]["QueueName"]
    assert queue == {"Fn::Sub": "${AWS::StackName}-terraform"}
    tags = host["Resources"]["Always"]["Properties"]["Tags"]
    # CloudFormation's escape is the text itself, and a Sub variable of the same
    # name is that variable, not the parameter.
    assert tags["Escaped"] == {"Fn::Sub": "${!HostDeploymentTool}"}
    assert tags["Local"] == {
        "Fn::Sub": ["${HostDeploymentTool}", {"HostDeploymentTool": "shadowed"}]
    }
    name = host["Resources"]["Always"]["Properties"]["Name"]
    assert name == {"Fn::Sub": "/idp/${AWS::StackName}/HostDeploymentTool"}


def test_conditions_it_decides_are_folded(host):
    resources = host["Resources"]
    # Under a true condition: kept, without it.
    assert "Condition" not in resources["OnlyOnTerraform"]
    # Under a false one: dropped, and a DependsOn on it goes too.
    assert "OnlyOnCloudFormation" not in resources
    assert resources["Always"]["DependsOn"] == ["OnlyOnTerraform"]
    assert "Gone" not in host["Outputs"]
    # Fn::If on a known condition is the branch it selects.
    assert resources["Always"]["Properties"]["Description"] == "on terraform"
    # A condition still undecided keeps its other half, with the known one
    # replaced by a constant.
    assert set(host["Conditions"]) == {"IsRunner"}
    assert host["Conditions"]["IsRunner"] == {
        "Fn::And": [
            {"Fn::Equals": ["true", "true"]},
            {"Fn::Equals": [{"Ref": "EnableRunner"}, "true"]},
        ]
    }
    assert resources["Runner"]["Condition"] == "IsRunner"


def test_a_template_without_the_parameter_is_unchanged(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text(
        "Conditions:\n  C: !Equals [a, a]\nResources:\n"
        "  Q:\n    Type: AWS::SQS::Queue\n    Condition: C\n"
    )
    loaded = load_template(path)
    assert loaded["Conditions"] == {"C": {"Fn::Equals": ["a", "a"]}}
    assert loaded["Resources"]["Q"]["Condition"] == "C"


def test_a_parent_passes_no_fixed_parameter_to_a_nested_stack(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text(
        "Resources:\n  Child:\n    Type: AWS::CloudFormation::Stack\n"
        "    Properties:\n      TemplateURL: ./child/.aws-sam/packaged.yaml\n"
        "      Parameters:\n        HostDeploymentTool: cloudformation\n"
        "        Other: x\n"
    )
    passed = load_template(path)["Resources"]["Child"]["Properties"]["Parameters"]
    assert passed == {"Other": "x"}


def test_the_folded_template_translates(host):
    tr = Translator(expand.expand(host), AwsccSchema(VENDORED_SCHEMA))
    files = tr.render()
    text = "\n".join(files.values())
    assert "host_deployment_tool" not in text
    assert "only_on_cloud_formation" not in text
    assert "only_on_terraform" in text
