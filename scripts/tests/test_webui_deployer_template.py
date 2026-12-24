# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The prebuilt web UI is deployed by ``WebUIDeployment``, and nothing builds it at deploy time.

The publisher builds the UI once (``idp_sdk._core.webui_bundle``) and the
``Custom::IdpWebUIDeployment`` resource copies it into ``WebUIBucket`` and writes
``runtime-config.json`` from its ``RuntimeConfig`` property. Each property below is
read from the templates and sources themselves:

- no CodeBuild project, build-run custom resource or ``VITE_*`` variable is left in
  the root template, and the only consumer of the bundle token is ``WebUIDeployment``;
- the ``RuntimeConfig`` keys are exactly the UI's ``RuntimeConfig`` type
  (``src/ui/src/runtime-config.ts``), the deployer's validation table and the
  transition writer's field list (``src/ui/scripts/write-runtime-config.mjs``);
- every parameter that changes a value the UI reads reaches ``RuntimeConfig``,
  directly or through a condition, so a parameter-only update rewrites the file
  (the regression ``test_webui_rebuild_triggers.py`` held for the CodeBuild build:
  adding ``AllowedSignUpEmailDomain`` to a stack left the Sign Up tab hidden);
- the deployer is an arm64 image waiting for ``ImageBootstrap``, its role cannot
  write or delete under ``features/``, reaches only this stack's buckets, key and
  distribution, and holds no CodeBuild action;
- under API Gateway hosting the S3 proxy forwards the object's ``Cache-Control``;
- the headless transform removes the deployer, and the GovCloud transform leaves it
  with no CloudFront and no stream URL.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "lib" / "idp_sdk"))

from idp_sdk._core import template_transform  # noqa: E402

cfn_decode = pytest.importorskip("cfnlint.decode.cfn_yaml")


def _plain(node: Any) -> Any:
    """cfn-lint's node objects as plain dicts, lists and strings (long Fn:: forms)."""
    if isinstance(node, dict):
        return {str(k): _plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_plain(x) for x in node]
    if isinstance(node, str):
        return str(node)
    return node


def load_cfn_template(path: Path) -> dict[str, Any]:
    loaded = cfn_decode.load(str(path))
    return _plain(loaded[0] if isinstance(loaded, tuple) else loaded)


pytestmark = pytest.mark.unit

DEPLOYMENT = "WebUIDeployment"
FUNCTION = "WebUIDeployerFunction"
ROLE = "WebUIDeployerRole"
REMOVED = (
    "UICodeBuildProject",
    "UICodeBuildServiceRole",
    "UICodeBuildLogGroup",
    "StartUICodeBuild",
    "StartUICodeBuildExecutionRole",
    "StartUICodeBuildLogGroup",
    "CodeBuildRun",
)
#: The parameters the CodeBuild build's ``UIBuildInputs`` listed: each changes a
#: value the UI reads, so each must reach ``RuntimeConfig``.
UI_PARAMETERS = (
    "AllowedSignUpEmailDomain",
    "ExternalIdPType",
    "ExternalIdPName",
    "ExternalIdPAutoLogin",
    "EnableQuickStartWidget",
    "TenantIsolationMode",
    "TenantGrantSource",
    "WebUIHosting",
    "CustomDomainUrl",
)


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    return load_cfn_template(REPO / "template.yaml")


@pytest.fixture(scope="module")
def resources(template) -> dict[str, Any]:
    return template["Resources"]


def _walk(node: Any):
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _refs(node: Any) -> set[str]:
    """Every name a node references with Ref, GetAtt, Sub or Condition."""
    names: set[str] = set()
    for item in _walk(node):
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            if key == "Ref" and isinstance(value, str):
                names.add(value)
            elif key == "Fn::GetAtt":
                first = (
                    value[0] if isinstance(value, list) else str(value).split(".")[0]
                )
                names.add(first)
            elif key == "Condition" and isinstance(value, str):
                names.add(value)
            elif key == "Fn::Sub":
                text = value[0] if isinstance(value, list) else value
                names.update(
                    m.split(".")[0] for m in re.findall(r"\$\{([^}!]+)\}", str(text))
                )
            elif key == "Fn::If" and isinstance(value, list) and value:
                names.add(str(value[0]))
    return names


def _parameters_reached(template: dict[str, Any], node: Any) -> set[str]:
    """Parameters ``node`` reads, following conditions transitively."""
    params, conditions = set(template["Parameters"]), template.get("Conditions", {})
    seen: set[str] = set()
    todo = list(_refs(node))
    reached: set[str] = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        if name in params:
            reached.add(name)
        if name in conditions:
            todo.extend(_refs(conditions[name]))
    return reached


def _ui_fields() -> dict[str, str]:
    source = (REPO / "src/ui/src/runtime-config.ts").read_text()
    block = source.split("const FIELDS = {", 1)[1].split("}", 1)[0]
    return dict(re.findall(r"(\w+): '(\w+)'", block))


def _deployer_fields() -> dict[str, str]:
    source = (REPO / "src/lambda/webui_deployer/index.py").read_text()
    block = source.split("FIELDS: Dict[str, str] = {", 1)[1].split("}", 1)[0]
    return dict(re.findall(r'"(\w+)": "(\w+)"', block))


def _writer_fields() -> set[str]:
    source = (REPO / "src/ui/scripts/write-runtime-config.mjs").read_text()
    names = set()
    for const in ("STRING_FIELDS", "BOOLEAN_FIELDS"):
        block = source.split(f"export const {const} = {{", 1)[1].split("};", 1)[0]
        names.update(re.findall(r"^\s+(\w+):", block, re.M))
    return names


# --- nothing builds the UI at deploy time ---------------------------------------------


def test_no_ui_codebuild_resource_remains(resources):
    assert not set(REMOVED) & set(resources)
    types = {r.get("Type") for r in resources.values()}
    assert "AWS::CodeBuild::Project" not in types
    assert "Custom::CodeBuildRun" not in types
    text = (REPO / "template.yaml").read_text()
    # The upgrade neutraliser's generated lists name the previous releases' UI build
    # function and custom resource (StartUICodeBuild, CodeBuildRun), which it shims
    # or passes during an upgrade; they declare and reference nothing.
    text = re.sub(
        r"^[ ]*# BEGIN upgrade-neutraliser .*?^[ ]*# END upgrade-neutraliser [a-z-]+\n",
        "",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    for name in REMOVED:
        assert not re.search(rf"\b{name}\b", text), name
    assert "start_codebuild" not in text


def test_no_vite_variable_is_set_on_any_resource(resources):
    assert "VITE_" not in json.dumps(resources, default=str)


def test_the_bundle_token_is_read_only_by_the_deployment(resources):
    users = [
        name
        for name, res in resources.items()
        if "<WEBUI_ZIPFILE_TOKEN>" in json.dumps(res, default=str)
    ]
    assert users == [DEPLOYMENT]
    props = resources[DEPLOYMENT]["Properties"]
    assert props["BundleKey"] == "<ARTIFACT_PREFIX_TOKEN>/<WEBUI_ZIPFILE_TOKEN>"
    assert props["BundleBucket"] == "<ARTIFACT_BUCKET_TOKEN>"


# --- the runtime config ---------------------------------------------------------------


def test_runtime_config_keys_are_the_ui_type(resources):
    keys = set(resources[DEPLOYMENT]["Properties"]["RuntimeConfig"])
    assert keys == set(_ui_fields())
    assert _deployer_fields() == _ui_fields()
    assert _writer_fields() == set(_ui_fields())
    assert len(keys) == 13


def test_every_ui_parameter_reaches_the_runtime_config(template, resources):
    reached = _parameters_reached(
        template, resources[DEPLOYMENT]["Properties"]["RuntimeConfig"]
    )
    missing = sorted(set(UI_PARAMETERS) - reached)
    assert not missing, (
        f"{missing} change a value the UI reads but do not reach "
        f"{DEPLOYMENT}.RuntimeConfig, so a parameter-only update would leave "
        "runtime-config.json as it was"
    )


def test_the_signup_regression_parameter_is_covered(template, resources):
    value = resources[DEPLOYMENT]["Properties"]["RuntimeConfig"]["shouldHideSignUp"]
    assert "AllowedSignUpEmailDomain" in _parameters_reached(template, value)


def test_runtime_config_reads_no_runtime_resolved_setting(template, resources):
    """The settings parameter's contents are read by the UI itself, not baked."""
    reached = _parameters_reached(
        template, resources[DEPLOYMENT]["Properties"]["RuntimeConfig"]
    )
    assert not {"ConsoleTitle", "DefaultFeatureId"} & reached


def test_boolean_values_are_true_or_false(template, resources):
    config = resources[DEPLOYMENT]["Properties"]["RuntimeConfig"]
    for name, kind in _ui_fields().items():
        if kind != "boolean":
            continue
        value = config[name]
        # An Fn::If's first element is the condition's name, not a value.
        branches = (
            value["Fn::If"][1:]
            if isinstance(value, dict) and "Fn::If" in value
            else [value]
        )
        for item in branches:
            if isinstance(item, dict) and set(item) == {"Ref"}:
                allowed = template["Parameters"][item["Ref"]].get("AllowedValues")
                assert allowed and {str(a) for a in allowed} == {"true", "false"}, name
            else:
                assert item in ("true", "false"), (name, item)


# --- the deployer -------------------------------------------------------------------


def test_the_deployer_is_an_arm64_image_after_the_bootstrap(resources):
    fn = resources[FUNCTION]
    props = fn["Properties"]
    assert props["PackageType"] == "Image"
    assert props["Architectures"] == ["arm64"]
    assert fn["Metadata"]["IdpImage"] == {
        "source": "src/lambda/webui_deployer",
        "recipe": "python",
    }
    assert "ImageBootstrap" in fn["DependsOn"]
    assert not {"CodeUri", "Handler", "Runtime", "Layers"} & set(props)
    assert resources[DEPLOYMENT]["Type"] == "Custom::IdpWebUIDeployment"
    assert resources[DEPLOYMENT]["Properties"]["ServiceToken"] == {
        "Fn::GetAtt": [FUNCTION, "Arn"]
    }


def _statements(resources) -> list[dict[str, Any]]:
    out = []
    for policy in resources[ROLE]["Properties"]["Policies"]:
        # The VPC grant is a policy of its own under DeployInVPC (issue 3044).
        if isinstance(policy, dict) and "Fn::If" in policy:
            policy = policy["Fn::If"][1]
        for statement in policy["PolicyDocument"]["Statement"]:
            if isinstance(statement, dict) and "Fn::If" in statement:
                statement = statement["Fn::If"][1]
            if isinstance(statement, dict) and statement.get("Effect"):
                out.append(statement)
    return out


def _actions(statement) -> set[str]:
    action = statement["Action"]
    return {action} if isinstance(action, str) else set(action)


def test_the_role_denies_writes_under_features(resources):
    denies = [s for s in _statements(resources) if s["Effect"] == "Deny"]
    feature = [s for s in denies if "/features/*" in json.dumps(s["Resource"])]
    assert feature and {"s3:PutObject", "s3:DeleteObject"} <= _actions(feature[0])


def test_the_role_writes_only_the_web_ui_bucket(resources):
    for statement in _statements(resources):
        if statement["Effect"] != "Allow":
            continue
        actions = _actions(statement)
        assert not any(a.startswith("codebuild:") for a in actions)
        if actions & {"s3:PutObject", "s3:DeleteObject"}:
            assert statement["Resource"] == {"Fn::Sub": "${WebUIBucket.Arn}/*"}
        assert "*" not in actions
        if statement["Resource"] == "*":
            assert all(a.startswith("ec2:") for a in actions), actions


def test_the_function_url_and_cloudfront_follow_the_hosting(resources):
    props = resources[DEPLOYMENT]["Properties"]
    assert props["DistributionId"] == {
        "Fn::If": ["UseCloudFrontHosting", {"Ref": "CloudFrontDistribution"}, ""]
    }
    assert "KmsKeyArn" in props


def test_the_handler_follows_the_custom_resource_contract():
    """The shared contract (idp_common.cfn.custom_resource) reads the stack status and
    decides each Delete; test_custom_resource_contract.py checks every handler against
    it, and this pins the deployer's own choices: nothing to destroy (WebUIBucket is
    retained), and a rollback Delete undoes this resource's Create."""
    source = (REPO / "src/lambda/webui_deployer/index.py").read_text()
    assert "from idp_common.cfn import custom_resource" in source
    assert "describe_stack_resources" not in source
    assert "destroy=None," in source
    assert "remove_created=undo_create," in source


# --- API Gateway hosting -------------------------------------------------------------


def test_the_s3_proxy_forwards_cache_control():
    nested = load_cfn_template(REPO / "nested/api-resolvers/template.yaml")
    method = nested["Resources"]["WebUIProxyMethod"]["Properties"]
    (ok,) = [
        r
        for r in method["Integration"]["IntegrationResponses"]
        if r["StatusCode"] == "200"
    ]
    assert (
        ok["ResponseParameters"]["method.response.header.Cache-Control"]
        == "integration.response.header.Cache-Control"
    )
    (declared,) = [r for r in method["MethodResponses"] if r["StatusCode"] == "200"]
    assert (
        declared["ResponseParameters"]["method.response.header.Cache-Control"] is True
    )
    deployments = [
        n
        for n, r in nested["Resources"].items()
        if r["Type"] == "AWS::ApiGateway::Deployment"
    ]
    assert sorted(deployments) == [
        "HttpApiDeploymentNoWebUIV9",
        "HttpApiDeploymentWithWebUIV9",
    ]


# --- the transforms -----------------------------------------------------------------


def _transform(kind: str, tmp_path: Path) -> dict[str, Any]:
    transformer = (
        template_transform.HeadlessTemplateTransformer()
        if kind == "headless"
        else template_transform.GovCloudTemplateTransformer()
    )
    return transformer.apply_transforms(load_cfn_template(REPO / "template.yaml"))


def test_headless_removes_the_deployer(tmp_path):
    headless = _transform("headless", tmp_path)
    assert not {DEPLOYMENT, FUNCTION, ROLE, "WebUIDeployerLogGroup"} & set(
        headless["Resources"]
    )
    assert "WebUIRuntimeConfigUrl" not in headless.get("Outputs", {})


def test_govcloud_keeps_the_deployer_without_cloudfront_or_streaming(tmp_path):
    resources = _transform("govcloud", tmp_path)["Resources"]
    props = resources[DEPLOYMENT]["Properties"]
    assert props["DistributionId"] == ""
    assert props["RuntimeConfig"]["streamUrl"] in (
        "",
        {"Fn::If": ["DeniesUnscopedCaller", "", ""]},
    )
    assert "CloudFrontDistribution" not in json.dumps(props, default=str)
