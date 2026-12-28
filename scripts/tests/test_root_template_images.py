# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The root template's functions are arm64 images, and the template has no layers.

``test_image_inventory.py`` holds the rule that every function is an image (or the
registered bootstrap). This module holds what the root template's conversion adds
around that rule, each property read from ``template.yaml`` itself:

- every function, the bootstrap included, declares ``Architectures: [arm64]``, and
  nothing in the template is built or run for x86_64;
- no ``AWS::Lambda::LayerVersion`` is declared, no function has ``Layers``, and no
  layer token or layer ARN is left for the publisher to fill;
- every nested stack, and every image function, waits for ``ImageBootstrap``;
- an image function carries none of a zip function's packaging keys (``CodeUri``,
  ``InlineCode``, ``Handler``, ``Runtime``), and its requirements file names, by
  path, every first-party package under ``lib/`` its code imports (the layers
  carried ``idp_common`` and ``idp_sdk``);
- an explicitly named function's name ends in ``-img``, and every IAM statement that
  spells such a name spells the new one;
- the chat-stream image starts ``run.sh`` with the Lambda Web Adapter as an extension,
  so the template sets no ``AWS_LAMBDA_EXEC_WRAPPER`` and ``run.sh`` is executable;
- ``LambdaArchitecture`` and ``LambdaWebAdapterLayerArn`` are still declared, for one
  release, and nothing reads them.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import idp_common_carriers  # noqa: E402
import image_inventory  # noqa: E402

pytestmark = pytest.mark.unit

TEMPLATE = "template.yaml"
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
ZIP_KEYS = ("CodeUri", "InlineCode", "Handler", "Runtime", "Layers", "Code")
BOOTSTRAP = "ImageBootstrapFunction"


def _template() -> dict[str, Any]:
    return image_inventory.load_template(TEMPLATE)


def _text() -> str:
    return (REPO / TEMPLATE).read_text(encoding="utf-8")


def _functions() -> dict[str, dict[str, Any]]:
    return {
        lid: body
        for lid, body in (_template().get("Resources") or {}).items()
        if isinstance(body, dict) and body.get("Type") in FUNCTION_TYPES
    }


def _image_functions() -> dict[str, dict[str, Any]]:
    return {lid: body for lid, body in _functions().items() if lid != BOOTSTRAP}


def test_the_root_template_has_functions_to_check() -> None:
    assert len(_image_functions()) > 1 and BOOTSTRAP in _functions()


@pytest.mark.parametrize("lid", sorted(_functions()))
def test_every_function_is_arm64(lid: str) -> None:
    properties = _functions()[lid].get("Properties") or {}
    assert properties.get("Architectures") == ["arm64"], (
        f"{lid} declares Architectures {properties.get('Architectures')!r}; every "
        "function is an arm64 image (Lambda's default, with the key absent, is x86_64)"
    )


def test_nothing_in_the_template_names_x86_64_for_a_function() -> None:
    """The deprecated parameter's AllowedValues may name it; nothing else that runs."""
    template = _template()
    for lid, body in (template.get("Resources") or {}).items():
        if not isinstance(body, dict):
            continue
        if body.get("Type") in FUNCTION_TYPES or body.get("Type") == (
            "AWS::CloudFormation::Stack"
        ):
            assert "x86_64" not in repr(body.get("Properties")), lid


def test_no_layer_is_declared_or_attached() -> None:
    resources = _template().get("Resources") or {}
    layers = sorted(
        lid
        for lid, body in resources.items()
        if isinstance(body, dict) and body.get("Type") == "AWS::Lambda::LayerVersion"
    )
    assert layers == [], f"the template declares layers: {layers}"
    attached = sorted(
        lid
        for lid, body in _functions().items()
        if "Layers" in (body.get("Properties") or {})
    )
    assert attached == [], f"functions with Layers: {attached}"


#: The one layer ARN the template spells: the upgrade neutraliser's grant on the shim
#: layer it publishes and deletes at run time (``src/lambda/upgrade_neutraliser``). No
#: function's ``Layers`` names it, and ``test_no_layer_is_declared_or_attached`` holds
#: that; this is the IAM resource the neutraliser's role is scoped to.
UPGRADE_SHIM_LAYER_ARN = re.compile(
    r"arn:\$\{AWS::Partition\}:lambda:\$\{AWS::Region\}:\$\{AWS::AccountId\}:layer:"
    r"\$\{AWS::StackName\}-idp-upgrade-shim(:\*)?\""
)


def test_no_layer_token_or_layer_arn_is_left() -> None:
    text = _text()
    assert not re.findall(r"<IDP_COMMON_[A-Z_]*LAYER_ZIP>", text)
    shim_grants = UPGRADE_SHIM_LAYER_ARN.findall(text)
    assert len(shim_grants) == 2, "the neutraliser grants on its shim layer moved"
    text = UPGRADE_SHIM_LAYER_ARN.sub('"', text)
    assert ":layer:" not in text, "a layer ARN is still spelled in the template"
    assert "LambdaAdapterLayer" not in text
    for output in (_template().get("Outputs") or {}).values():
        assert "Layer" not in repr(output.get("Value")), output


@pytest.mark.parametrize("lid", sorted(_image_functions()))
def test_an_image_function_has_no_zip_packaging(lid: str) -> None:
    body = _image_functions()[lid]
    properties = body.get("Properties") or {}
    assert properties.get("PackageType") == "Image", lid
    left = sorted(k for k in ZIP_KEYS if k in properties)
    assert left == [], f"{lid} is an image and still sets {left}"
    assert "BuildMethod" not in (body.get("Metadata") or {}), lid


@pytest.mark.parametrize("lid", sorted(_image_functions()))
def test_an_image_function_waits_for_the_bootstrap(lid: str) -> None:
    """The copy has to finish before Lambda can pull the digest."""
    depends = _image_functions()[lid].get("DependsOn") or []
    depends = [depends] if isinstance(depends, str) else depends
    assert "ImageBootstrap" in depends, (
        f"{lid} does not DependsOn ImageBootstrap, so CloudFormation may create it "
        "before its image is in the repository"
    )


def test_every_nested_stack_waits_for_the_bootstrap() -> None:
    """A nested stack's functions pull from the root's repository too."""
    resources = _template().get("Resources") or {}
    stacks = {
        lid: body
        for lid, body in resources.items()
        if isinstance(body, dict) and body.get("Type") == "AWS::CloudFormation::Stack"
    }
    assert stacks, "no nested stack found"
    for lid, body in stacks.items():
        depends = body.get("DependsOn") or []
        depends = [depends] if isinstance(depends, str) else depends
        assert "ImageBootstrap" in depends, lid


def _first_party_import_names() -> dict[str, str]:
    """``{top-level import name: lib/<directory>}`` for every first-party package.

    Derived, not listed: each ``lib/*/pyproject.toml`` distribution, and the
    top-level packages (directories with an ``__init__.py``) beside it. The removed
    layers carried two of them (``idp_common`` and ``idp_sdk``); any of them an image
    imports has to be named by path in its requirements file now.
    """
    names: dict[str, str] = {}
    for pyproject in sorted((REPO / "lib").glob("*/pyproject.toml")):
        for package in sorted(pyproject.parent.glob("*/__init__.py")):
            name = package.parent.name
            if name not in ("tests", "test"):
                names[name] = f"lib/{pyproject.parent.name}"
    return names


def _first_party_imports(directory: Path) -> set[str]:
    """The first-party top-level packages a function's own code imports."""
    first_party = _first_party_import_names()
    found: set[str] = set()
    for path in directory.rglob("*.py"):
        parts = path.relative_to(directory).parts
        if any(part in ("tests", "test") for part in parts):
            continue
        if path.name.startswith("test_") or path.name == "conftest.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module or ""]
            else:
                continue
            found |= {m.split(".")[0] for m in modules} & set(first_party)
    return found


def _installed_first_party(source: str) -> set[str]:
    """The ``lib/`` directories the image build installs for ``source``, read with
    the build's own parser, which refuses what it would refuse."""
    return idp_common_carriers.first_party_directories(source)


def _sources() -> dict[str, str]:
    found = {}
    for lid, body in _image_functions().items():
        source = (body.get("Metadata") or {}).get("IdpImage", {}).get("source")
        assert isinstance(source, str), lid
        found[lid] = source
    return found


def test_the_first_party_packages_are_derived() -> None:
    names = _first_party_import_names()
    assert names.get("idp_common") == "lib/idp_common_pkg", names
    assert names.get("idp_sdk") == "lib/idp_sdk", names


@pytest.mark.parametrize("lid", sorted(_image_functions()))
def test_an_image_installs_every_first_party_package_its_code_imports(
    lid: str,
) -> None:
    """The layers delivered idp_common and idp_sdk; now the requirements file must.

    An image whose code imports a first-party package it does not install builds and
    deploys, and then fails at the import, often inside a broad ``except`` that hides
    it. ``read_requirements`` also refuses a path that is not a package under
    ``lib/``, so a wrong depth fails here.
    """
    source = _sources()[lid]
    installed = _installed_first_party(source)
    names = _first_party_import_names()
    missing = sorted(
        f"{name} ({names[name]})"
        for name in _first_party_imports(REPO / source)
        if names[name] not in installed
    )
    assert not missing, (
        f"{lid}'s code in {source} imports {missing}, and its requirements.txt does "
        "not name them by path"
    )


#: The ``idp_common`` extras each root function got from the layers it attached
#: before it became an image (base: docs_service, image, dmn; reporting:
#: reporting; agents: agents). Recorded once, at the conversion, so an image cannot
#: quietly lose what its layer gave it: its requirements file may name more
#: extras, never fewer. A function that sheds an extra on purpose leaves this table
#: in the same change.
LAYER_EXTRAS_AT_CONVERSION: dict[str, tuple[str, ...]] = {
    "AgentChatProcessorFunction": ("agents",),
    "AgentCoreMCPHandlerFunction": ("agents",),
    "AgentProcessorFunction": ("agents",),
    "ApiHandlerFunction": ("dmn", "docs_service", "image"),
    "BatchPreProcessorFunction": ("dmn", "docs_service", "image"),
    "BlueprintOptimizationFunction": ("dmn", "docs_service", "image"),
    "ChatStreamProcessorFunction": ("agents", "dmn", "docs_service", "image"),
    "ChatWithDocumentProcessorFunction": ("dmn", "docs_service", "image"),
    "CompleteSectionReviewFunction": ("dmn", "docs_service", "image"),
    "DataMartRollupFunction": ("reporting",),
    "DiscoveryProcessorFunction": ("dmn", "docs_service", "image"),
    "ExternalIdPGroupMappingFunction": ("dmn", "docs_service", "image"),
    "FinetuningJobsResolverFunction": ("dmn", "docs_service", "image"),
    "FinetuningListDocumentsFunction": ("dmn", "docs_service", "image"),
    "FinetuningMergeDataFunction": ("dmn", "docs_service", "image"),
    "FinetuningProcessDocumentFunction": ("dmn", "docs_service", "image"),
    "JobTracker": ("dmn", "docs_service", "image"),
    "McpCredentialManagerFunction": ("dmn", "docs_service", "image"),
    "McpDefaultCredentialFunction": ("dmn", "docs_service", "image"),
    "McpIdentityInterceptorFunction": ("dmn", "docs_service", "image"),
    "McpInterceptorAttachFunction": ("dmn", "docs_service", "image"),
    "MeteringHourMigrationFunction": ("reporting",),
    "MultiDocDiscoveryPrepareFunction": ("dmn", "docs_service", "image"),
    "PostProcessingDecompressor": ("dmn", "docs_service", "image"),
    "QueueProcessor": ("dmn", "docs_service", "image"),
    "QueueSender": ("dmn", "docs_service", "image"),
    "ReviewQueueSweeperFunction": ("dmn", "docs_service", "image"),
    "SaveReportingDataFunctionV2": ("reporting",),
    "TestRunSweeperFunction": ("dmn", "docs_service", "image"),
    "TestSetFileCopierFunction": ("dmn", "docs_service", "image"),
    "TestSetZipExtractorFunction": ("dmn", "docs_service", "image"),
    "UpdateConfigurationFunction": ("dmn", "docs_service", "image"),
    "UserManagementFunction": ("dmn", "docs_service", "image"),
    "WorkflowTracker": ("dmn", "docs_service", "image"),
}


@pytest.mark.parametrize("lid", sorted(LAYER_EXTRAS_AT_CONVERSION))
def test_an_image_keeps_the_extras_its_layer_gave_it(lid: str) -> None:
    assert lid in _image_functions(), (
        f"{lid} is no longer a root image function; drop it from "
        "LAYER_EXTRAS_AT_CONVERSION"
    )
    source = _sources()[lid]
    extras = idp_common_carriers.idp_common_extras(source)
    assert extras is not None, f"{lid}'s image ({source}) no longer installs idp_common"
    missing = sorted(set(LAYER_EXTRAS_AT_CONVERSION[lid]) - set(extras))
    assert not missing, (
        f"{lid}'s image ({source}) installs idp_common{list(extras)}, without "
        f"{missing}, which its layer provided"
    )


def test_the_first_party_check_can_fail() -> None:
    """Non-vacuity: converted images do import idp_common and idp_sdk."""
    imported = set().union(
        *(_first_party_imports(REPO / s) for s in _sources().values())
    )
    assert {"idp_common", "idp_sdk"} <= imported, imported


def _names() -> dict[str, str]:
    names = {}
    for lid, body in _image_functions().items():
        name = (body.get("Properties") or {}).get("FunctionName")
        if name is not None:
            names[lid] = name.get("!Sub") if isinstance(name, dict) else name
    return names


def test_explicit_names_carry_the_img_suffix() -> None:
    """A custom-named resource cannot be replaced under the same name."""
    names = _names()
    assert names, "no explicitly named function found"
    stale = {lid: n for lid, n in names.items() if not str(n).endswith("-img")}
    assert stale == {}, stale


def test_no_iam_statement_names_a_function_by_its_old_name() -> None:
    text = _text()
    for name in _names().values():
        old = str(name).removesuffix("-img")
        pattern = re.escape(old) + r"(?!-img)(?![A-Za-z0-9-])"
        hits = [m.start() for m in re.finditer(pattern, text)]
        assert hits == [], f"{old} is still spelled without -img in {TEMPLATE}"


def test_the_chat_stream_image_is_started_by_the_adapter() -> None:
    body = _functions()["ChatStreamProcessorFunction"]
    assert body["Metadata"]["IdpImage"]["recipe"] == "python-lwa"
    variables = (
        (body.get("Properties") or {}).get("Environment", {}).get("Variables", {})
    )
    assert "AWS_LAMBDA_EXEC_WRAPPER" not in variables, (
        "the exec wrapper is the adapter layer's /opt/bootstrap, which an image does "
        "not have; the image's ENTRYPOINT is run.sh"
    )
    source = body["Metadata"]["IdpImage"]["source"]
    mode = subprocess.run(
        ["git", "ls-files", "-s", f"{source}/run.sh"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert mode and mode[0] == "100755", (
        f"{source}/run.sh is the image's ENTRYPOINT and must be executable in git"
    )
    run_sh = (REPO / source / "run.sh").read_text(encoding="utf-8")
    assert "/opt/python" not in run_sh, "an image has no layer path"
    assert "/vendored" in run_sh, (
        "the vendored processor modules are imported by their own names, so their "
        "directory must be on the path"
    )


@pytest.mark.parametrize(
    "parameter", ["LambdaArchitecture", "LambdaWebAdapterLayerArn"]
)
def test_a_deprecated_parameter_is_declared_and_unread(parameter: str) -> None:
    template = _template()
    assert parameter in (template.get("Parameters") or {})
    assert "Deprecated and ignored" in template["Parameters"][parameter]["Description"]
    # A read is a Ref or a ${...} in a Sub; a nested stack's parameter of the same
    # name, given a literal, is not one.
    reads = (
        f"{{'!Ref': '{parameter}'}}",
        f"{{'Ref': '{parameter}'}}",
        f"${{{parameter}}}",
    )
    for section in ("Resources", "Conditions", "Outputs", "Rules"):
        body = repr(template.get(section) or {})
        found = [r for r in reads if r in body]
        assert not found, f"{section} still reads {parameter}: {found}"
