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
(``sam_cycles``, which expands it through ``aws-sam-translator``'s public API), for
every extension in the tree and for out-of-tree fixtures of the shape that cycled.
"""

from __future__ import annotations

import re
import shutil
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


#: Every template one directory under feature-platform/ (tracked, or new and not
#: ignored): the extensions, which the host contract test also checks for cycles,
#: and the host's main-stack-extensions stack, which it does not read.
FEATURE_PLATFORM_TEMPLATES = image_inventory._tracked(
    image_inventory.FEATURE_TEMPLATE_GLOB, REPO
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


def test_a_missing_translator_is_named_with_what_to_install(monkeypatch):
    """Not a bare ModuleNotFoundError, which is what #2822 was about."""
    for name in [m for m in sys.modules if m.split(".")[0] == "samtranslator"]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "samtranslator", None)
    with pytest.raises(RuntimeError, match=r"aws-sam-translator.*idp_sdk\[terraform\]"):
        sam_cycles.expanded_resources(SAMPLE / "template.yaml")


def test_the_expansion_runs_with_cfn_lint_unimportable(monkeypatch):
    """The expansion does not depend on any cfn-lint version (#2822).

    An extension repository runs the host contract test with its own packages, and
    cfn-lint's SAM transform is a private module that later releases dropped, so
    importing it failed there with a bare ``ModuleNotFoundError``. Every ``cfnlint``
    module is made unimportable here, including any another test already loaded,
    and a bundled template must still expand to the resources SAM writes.
    """
    for name in [m for m in sys.modules if m == "cfnlint" or m.startswith("cfnlint.")]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "cfnlint", None)
    with pytest.raises(ImportError):
        __import__("cfnlint.template")
    resources = sam_cycles.expanded_resources(SAMPLE / "template.yaml")
    # SAM's own output: the function's role and the HTTP API's stage, neither of
    # which the source template declares.
    kinds = {(body or {}).get("Type") for body in resources.values()}
    assert "AWS::Lambda::Function" in kinds and "AWS::ApiGatewayV2::Stage" in kinds
    assert not any(str(k).startswith("AWS::Serverless::") for k in kinds)


#: Callables that import a module named by a string.
DYNAMIC_IMPORTS = ("__import__", "import_module")


def test_the_expansion_imports_only_the_translators_public_api():
    """``samtranslator.public`` is the translator's stated public API; anything
    else is as private as the cfn-lint module this replaced."""
    import ast  # noqa: PLC0415

    tree = ast.parse(Path(sam_cycles.__file__).read_text(encoding="utf-8"))
    imported = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ] + [
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ]
    assert any(m.startswith("samtranslator.public.") for m in imported), imported
    outside = [
        m
        for m in imported
        if m.split(".")[0] in ("samtranslator", "cfnlint")
        and not m.startswith("samtranslator.public.")
    ]
    assert not outside, f"sam_cycles imports outside samtranslator.public: {outside}"
    # No module imported by name at run time: no importlib at all (which covers
    # `from importlib import import_module` too), and no call to __import__ or to
    # anything named import_module, however it was bound.
    assert not [m for m in imported if m.split(".")[0] == "importlib"], imported
    dynamic = [
        ast.unparse(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id in DYNAMIC_IMPORTS)
            or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in DYNAMIC_IMPORTS
            )
        )
    ]
    assert not dynamic, f"sam_cycles imports a module by name at run time: {dynamic}"


LONG_FORM = """
A: !Ref Name
B: !GetAtt Res.Outputs.Value
C: !GetAtt [Res, Arn]
D: !Sub '${Res.Arn}'
E: !If [Cond, !Ref X, !Ref 'AWS::NoValue']
F: !Condition IsProd
G: 2012-10-17
"""


def test_short_form_intrinsics_load_in_the_long_form_the_translator_reads(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text(LONG_FORM, encoding="utf-8")
    assert sam_cycles.load_sam_template(path) == {
        "A": {"Ref": "Name"},
        "B": {"Fn::GetAtt": ["Res", "Outputs.Value"]},
        "C": {"Fn::GetAtt": ["Res", "Arn"]},
        "D": {"Fn::Sub": "${Res.Arn}"},
        "E": {"Fn::If": ["Cond", {"Ref": "X"}, {"Ref": "AWS::NoValue"}]},
        "F": {"Condition": "IsProd"},
        "G": "2012-10-17",
    }


def test_local_locations_become_placeholders_and_rest_definitions_are_kept():
    template = {
        "Parameters": {"AliasName": {"Type": "String"}},
        "Resources": {
            "Fn": {
                "Type": "AWS::Serverless::Function",
                "Properties": {
                    "CodeUri": "src/",
                    "AutoPublishAlias": {"Ref": "AliasName"},
                },
            },
            "Img": {
                "Type": "AWS::Serverless::Function",
                "Properties": {"PackageType": "Image", "ImageUri": {"Fn::Sub": "x"}},
            },
            "Kept": {
                "Type": "AWS::Serverless::Function",
                "Properties": {"CodeUri": {"Bucket": "b", "Key": "k"}},
            },
            "Rest": {
                "Type": "AWS::Serverless::Api",
                "Properties": {"StageName": "p", "DefinitionBody": {"openapi": "3"}},
            },
            "FromFile": {
                "Type": "AWS::Serverless::Api",
                "Properties": {"StageName": "p", "DefinitionUri": "api.yaml"},
            },
        },
    }
    assert sam_cycles.replace_local_locations(template) == {"AliasName": "Alias"}
    resources = template["Resources"]
    assert resources["Fn"]["Properties"]["CodeUri"] == "s3://bucket/value"
    assert resources["Img"]["Properties"]["ImageUri"] == "s3://bucket/value"
    assert resources["Kept"]["Properties"]["CodeUri"] == {"Bucket": "b", "Key": "k"}
    assert resources["Rest"]["Properties"]["DefinitionBody"] == {"openapi": "3"}
    assert resources["FromFile"]["Properties"]["DefinitionUri"] == "s3://bucket/value"


HTTP_API_FROM_FILE = """
AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Resources:
  Http:
    Type: AWS::Serverless::HttpApi
    Properties:
      DefinitionUri: openapi.yaml
  Fn:
    Type: AWS::Serverless::Function
    Properties:
      Runtime: python3.12
      Handler: index.handler
      CodeUri: src/
      Events:
        Get:
          Type: HttpApi
          Properties:
            ApiId: !Ref Http
            Path: /x
            Method: get
"""


def test_an_http_api_with_a_local_definition_file_expands(tmp_path):
    """A local HttpApi DefinitionUri, which only `sam package` would upload, must
    not stop the check with a transform failure in an extension repository."""
    path = tmp_path / "template.yaml"
    path.write_text(HTTP_API_FROM_FILE, encoding="utf-8")
    resources = sam_cycles.expanded_resources(path)
    assert resources["Http"]["Type"] == "AWS::ApiGatewayV2::Api"
    assert sam_cycles.template_cycles(path) == []


def test_a_globals_auto_publish_alias_parameter_gets_a_value():
    template = {
        "Parameters": {"AliasName": {"Type": "String"}},
        "Globals": {"Function": {"AutoPublishAlias": {"Ref": "AliasName"}}},
        "Resources": {},
    }
    assert sam_cycles.replace_local_locations(template) == {"AliasName": "Alias"}


#: One valid value for each inline setting, as a template line under Properties.
API_SETTING_LINES = {
    "DefinitionBody": "      DefinitionBody: {swagger: '2.0', info: {title: t, version: '1'}, paths: {}}",
    "Auth": "      Auth:\n        ApiKeyRequired: true",
    "Cors": "      Cors: \"'*'\"",
    "DisableExecuteApiEndpoint": "      DisableExecuteApiEndpoint: true",
}

API_FROM_FILE = """
AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Resources:
  Rest:
    Type: AWS::Serverless::Api
    Properties:
      StageName: prod
      DefinitionUri: api.yaml
{setting}
  Fn:
    Type: AWS::Serverless::Function
    Properties:
      Runtime: python3.12
      Handler: index.handler
      CodeUri: src/
      Events:
        Get:
          Type: Api
          Properties:
            RestApiId: !Ref Rest
            Path: /x
            Method: get
"""


#: What SAM says when it refuses each setting beside a definition file. Measured by
#: translating the packaged form of the same template (DefinitionUri an S3 URI, no
#: preparation at all), which is what CloudFormation's transform runs on deploy.
API_SETTING_REFUSALS = {
    "DefinitionBody": "Specify either 'DefinitionUri' or 'DefinitionBody'",
    "Auth": "Auth works only with inline Swagger",
    "Cors": "Cors works only with inline Swagger",
    "DisableExecuteApiEndpoint": "DisableExecuteApiEndpoint works only within",
}


def test_every_api_setting_has_its_refusal():
    assert API_SETTING_LINES
    assert set(API_SETTING_REFUSALS) == set(API_SETTING_LINES)


@pytest.mark.parametrize("key", sorted(API_SETTING_LINES))
def test_an_api_with_a_definition_file_and_inline_settings_reports_sams_reason(
    tmp_path, key
):
    """SAM refuses this combination when the stack deploys, so the check must refuse
    it too, and say why in SAM's words. cfn-lint's preparation blanked the body to
    "", so the reason it gave was "'DefinitionBody' should be a map", which names
    neither the setting nor the file."""
    path = tmp_path / "template.yaml"
    path.write_text(API_FROM_FILE.format(setting=API_SETTING_LINES[key]), "utf-8")
    with pytest.raises(ValueError, match=re.escape(API_SETTING_REFUSALS[key])):
        sam_cycles.expanded_resources(path)


def test_an_api_with_only_a_definition_file_expands(tmp_path):
    path = tmp_path / "template.yaml"
    path.write_text(API_FROM_FILE.format(setting=""), "utf-8")
    resources = sam_cycles.expanded_resources(path)
    assert resources["Rest"]["Type"] == "AWS::ApiGateway::RestApi"


def test_a_language_extensions_template_has_its_parameter_defaults_resolved():
    template = {
        "Transform": ["AWS::LanguageExtensions", "AWS::Serverless-2016-10-31"],
        "Parameters": {
            "Size": {"Type": "Number", "Default": 128},
            "Names": {"Type": "CommaDelimitedList", "Default": "a,b"},
            "FromSsm": {"Type": "AWS::SSM::Parameter::Value<String>", "Default": "/p"},
            # An optional parameter's usual shape: resolved to "", not left a Ref.
            "Optional": {"Type": "String", "Default": ""},
            "NoDefault": {"Type": "String"},
        },
        "Resources": {
            "R": {
                "Properties": {
                    "M": {"Ref": "Size"},
                    "L": {"Ref": "Names"},
                    "S": {"Ref": "FromSsm"},
                    "O": {"Ref": "Optional"},
                    "N": {"Ref": "NoDefault"},
                }
            }
        },
    }
    sam_cycles.resolve_language_extension_parameters(template)
    assert template["Resources"]["R"]["Properties"] == {
        "M": 128,
        "L": ["a", "b"],
        "S": {"Ref": "FromSsm"},
        "O": "",
        "N": {"Ref": "NoDefault"},
    }
