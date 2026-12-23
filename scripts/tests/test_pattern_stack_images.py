# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The unified pattern, knowledge-base, multi-document-discovery and workflows stacks
deploy prebuilt arm64 images and build nothing.

Every function in these four nested stacks is a container image the publisher builds
(``idp_sdk/_core/images``) and the root stack's ``ImageBootstrap`` copies into the
repository it passes down as ``ImageRepositoryUri``. Before that, two of these stacks
built their images in the deploying account with CodeBuild, one compiled the DMN
engine's jar there, and most functions were zip packages, several on x86_64 because
the shared Lambda layers were built for it. This file pins the properties that
change made, per stack and per function, so a later edit cannot quietly bring one
of them back:

* every function is ``PackageType: Image``, pulls ``${ImageRepositoryUri}@<digest
  token>``, runs on ``arm64`` only, and carries no layer, code location, runtime,
  handler or inline code;
* its ``Metadata.IdpImage.source`` is a directory in this checkout, and a Python
  image whose code imports ``idp_common`` installs it from its ``requirements.txt``;
* no CodeBuild project, ECR repository, Lambda layer or image-build custom
  resource is declared, and no parameter of the old build survives;
* each stack declares ``ImageRepositoryUri``, the root passes it the root's
  repository, and the root's nested stack waits for ``ImageBootstrap``.

The image inventory gate (``test_image_inventory.py``) already requires every
function to be an image; this file adds the architecture, the layers and the
removed build, which that gate does not read.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Any

import pytest
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

#: The four stacks, by the logical id the root deploys each one as.
STACKS = {
    "PATTERNSTACK": "patterns/unified/template.yaml",
    "DOCUMENTKB": "nested/bedrockkb/template.yaml",
    "MULTIDOCDISCOVERYSTACK": "nested/multi-doc-discovery/template.yaml",
    "WORKFLOWSSTACK": "nested/workflows/template.yaml",
}

FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")

#: Resource types an in-stack image or code build is made of.
BUILD_RESOURCE_TYPES = (
    "AWS::CodeBuild::Project",
    "AWS::ECR::Repository",
    "AWS::Lambda::LayerVersion",
    "AWS::Serverless::LayerVersion",
)

#: Custom resource types that started or cleaned up an in-stack build.
BUILD_CUSTOM_RESOURCE_TYPES = (
    "Custom::CodeBuildRun",
    "Custom::DockerBuild",
    "Custom::ECRRepositoryCleanup",
    "Custom::DmnEngineBuild",
)

#: Parameters of the removed builds and layers. None may come back.
REMOVED_PARAMETERS = (
    "ImageVersion",
    "LambdaArchitecture",
    "SourceZipfile",
    "BuildHash",
    "EnableECRImageScanning",
    "DmnEngineSourceZipfile",
    "DmnEngineBuildHash",
    "EngineArtifactBucketName",
    "EngineArtifactBucketArn",
    "IDPCommonBaseLayerArn",
    "IDPCommonAgentsLayerArn",
)

#: Properties a zip or inline function has and an image function must not.
ZIP_PROPERTIES = ("CodeUri", "Runtime", "Handler", "Layers", "InlineCode")


@functools.lru_cache(maxsize=None)
def _resources(template: str) -> dict[str, Any]:
    return load_template(template).get("Resources") or {}


def _functions(template: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (logical_id, body)
        for logical_id, body in _resources(template).items()
        if isinstance(body, dict) and body.get("Type") in FUNCTION_TYPES
    ]


FUNCTIONS = [
    (template, logical_id)
    for template in STACKS.values()
    for logical_id, _ in _functions(template)
]


def _image_uri(body: dict[str, Any]) -> Any:
    properties = body.get("Properties") or {}
    if body["Type"] == "AWS::Serverless::Function":
        return properties.get("ImageUri")
    return (properties.get("Code") or {}).get("ImageUri")


def _sub_text(value: Any) -> str | None:
    if isinstance(value, dict) and set(value) in ({"Fn::Sub"}, {"!Sub"}):
        inner = next(iter(value.values()))
        return inner if isinstance(inner, str) else None
    return None


def test_the_function_list_is_not_vacuous() -> None:
    """Each stack declares functions; an empty list would pass every test below."""
    per_stack = {t: len(_functions(t)) for t in STACKS.values()}
    assert all(per_stack.values()), per_stack
    assert len(FUNCTIONS) >= 30, per_stack


# --------------------------------------------------------------------------- #
# Per function
# --------------------------------------------------------------------------- #


def function_problems(body: dict[str, Any]) -> list[str]:
    """What is wrong with one function under this file's rules (empty when fine)."""
    properties = body.get("Properties") or {}
    problems = []
    if properties.get("PackageType") != "Image":
        problems.append(f"PackageType is {properties.get('PackageType')!r}, not Image")
    if properties.get("Architectures") != ["arm64"]:
        problems.append(
            f"Architectures is {properties.get('Architectures')!r}, not ['arm64']"
        )
    for name in ZIP_PROPERTIES:
        if name in properties:
            problems.append(f"declares {name}")
    code = properties.get("Code")
    if body["Type"] == "AWS::Lambda::Function" and (
        not isinstance(code, dict) or set(code) != {"ImageUri"}
    ):
        problems.append(f"Code is {code!r}, not an ImageUri alone")
    text = _sub_text(_image_uri(body))
    if not (
        text
        and text.startswith("${ImageRepositoryUri}@<IMAGE_DIGEST:")
        and text.endswith(">")
    ):
        problems.append(
            f"ImageUri is {_image_uri(body)!r}, not "
            "!Sub ${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>"
        )
    return problems


@pytest.mark.parametrize(("template", "logical_id"), FUNCTIONS)
def test_every_function_is_an_arm64_image_with_no_layer(template, logical_id) -> None:
    problems = function_problems(_resources(template)[logical_id])
    assert not problems, f"{template}: {logical_id}: {problems}"


@pytest.mark.parametrize(("template", "logical_id"), FUNCTIONS)
def test_every_image_source_is_a_directory_here(template, logical_id) -> None:
    metadata = (_resources(template)[logical_id].get("Metadata") or {}).get("IdpImage")
    assert isinstance(metadata, dict), f"{template}: {logical_id}: no IdpImage"
    source = REPO / metadata["source"]
    assert source.is_dir(), f"{template}: {logical_id}: {source} is not a directory"
    if metadata["recipe"] == "java":
        assert (source / "pom.xml").is_file()
    else:
        assert any(source.glob("*.py")), f"{source} holds no Python module"


def _python_sources() -> list[str]:
    found = set()
    for template, logical_id in FUNCTIONS:
        metadata = (_resources(template)[logical_id].get("Metadata") or {}).get(
            "IdpImage"
        )
        if isinstance(metadata, dict) and metadata.get("recipe") != "java":
            found.add(metadata["source"])
    return sorted(found)


def imports_idp_common(source: Path) -> bool:
    """Whether any module the image ships imports ``idp_common`` (by syntax tree,
    so a docstring or comment naming it does not count)."""
    for path in source.rglob("*.py"):
        parts = path.relative_to(source).parts
        if any(p in ("tests", "test") for p in parts[:-1]) or parts[-1].startswith(
            ("test_", "conftest")
        ):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            if any(n == "idp_common" or n.startswith("idp_common.") for n in names):
                return True
    return False


def names_idp_common(requirements: Path) -> bool:
    """Whether a requirements file installs the checkout's ``lib/idp_common_pkg``."""
    if not requirements.is_file():
        return False
    for line in requirements.read_text(encoding="utf-8").splitlines():
        requirement = line.split("#", 1)[0].strip()
        if requirement.split("[", 1)[0].rstrip("/").endswith("lib/idp_common_pkg"):
            return True
    return False


@pytest.mark.parametrize("source", _python_sources())
def test_an_image_whose_code_imports_idp_common_installs_it(source) -> None:
    """With no layer, an image holds only what its requirements file installs, so a
    handler importing ``idp_common`` from an image whose requirements omit it fails
    on its first invocation."""
    root = REPO / source
    if imports_idp_common(root):
        assert names_idp_common(root / "requirements.txt"), (
            f"{source} imports idp_common, and its requirements.txt does not install "
            "lib/idp_common_pkg"
        )


def test_the_idp_common_checks_are_not_vacuous(tmp_path) -> None:
    """Both directions, on the real tree and on synthetic inputs."""
    sources = [REPO / s for s in _python_sources()]
    assert any(imports_idp_common(s) for s in sources)
    assert any(not imports_idp_common(s) for s in sources)
    (tmp_path / "index.py").write_text('"""Mirrors idp_common.ocr."""\nimport json\n')
    assert not imports_idp_common(tmp_path)
    (tmp_path / "handler.py").write_text("from idp_common.ocr import service\n")
    assert imports_idp_common(tmp_path)
    (tmp_path / "requirements.txt").write_text("# from the layer\nboto3\n")
    assert not names_idp_common(tmp_path / "requirements.txt")
    (tmp_path / "requirements.txt").write_text("../../lib/idp_common_pkg[ocr]  # x\n")
    assert names_idp_common(tmp_path / "requirements.txt")


# --------------------------------------------------------------------------- #
# Per stack
# --------------------------------------------------------------------------- #


def stack_problems(template: str) -> list[str]:
    """Build resources, build custom resources and old parameters left in a stack."""
    document = load_template(template)
    problems = []
    for logical_id, body in (document.get("Resources") or {}).items():
        resource_type = body.get("Type") if isinstance(body, dict) else None
        if resource_type in BUILD_RESOURCE_TYPES + BUILD_CUSTOM_RESOURCE_TYPES:
            problems.append(f"{logical_id} is a {resource_type}")
    for name in REMOVED_PARAMETERS:
        if name in (document.get("Parameters") or {}):
            problems.append(f"declares the parameter {name}")
    if "ImageRepositoryUri" not in (document.get("Parameters") or {}):
        problems.append("does not declare ImageRepositoryUri")
    return problems


@pytest.mark.parametrize("template", sorted(STACKS.values()))
def test_no_stack_builds_anything_in_the_account(template) -> None:
    problems = stack_problems(template)
    assert not problems, f"{template}: {problems}"


@pytest.mark.parametrize("logical_id", sorted(STACKS))
def test_the_root_passes_the_repository_and_waits_for_the_bootstrap(
    logical_id,
) -> None:
    stack = _resources("template.yaml")[logical_id]
    assert STACKS[logical_id].split("/template.yaml")[0] in str(
        stack["Properties"]["TemplateURL"]
    )
    passed = stack["Properties"]["Parameters"]["ImageRepositoryUri"]
    # The value the root reports as its own ImageRepositoryUri output: the
    # customer repository when one is given, else the stack-owned one.
    expected = load_template("template.yaml")["Outputs"]["ImageRepositoryUri"]["Value"]
    assert passed == expected, passed
    depends = stack.get("DependsOn")
    depends = [depends] if isinstance(depends, str) else depends or []
    assert "ImageBootstrap" in depends, (
        f"{logical_id} does not wait for ImageBootstrap, so its functions can be "
        "created before their images are in the repository"
    )


def test_the_unified_pull_policy_names_only_the_stacks_repository() -> None:
    """``LambdaECRAccessPolicy`` grants pulls on the one repository, not every one."""
    policy = _resources(STACKS["PATTERNSTACK"])["LambdaECRAccessPolicy"]
    (statement,) = policy["Properties"]["PolicyDocument"]["Statement"]
    resources = statement["Resource"]
    assert isinstance(resources, list) and len(resources) == 2
    for resource in resources:
        sub = resource.get("Fn::Sub") or resource.get("!Sub")
        assert isinstance(sub, list), resource
        assert ":repository/${Name}" in sub[0] and "repository/*" not in sub[0]
        assert sub[1]["Account"] == {
            "Fn::Select": [0, {"Fn::Split": [".", {"Fn::Ref": "ImageRepositoryUri"}]}]
        }


def test_the_dmn_engine_version_follows_its_image() -> None:
    """A version is published once; it follows a new image only if the
    version resource's properties change with the digest."""
    resources = _resources(STACKS["WORKFLOWSSTACK"])
    engine = resources["DmnEngineFunction"]
    token = _sub_text(_image_uri(engine)).split("@", 1)[1]
    description = _sub_text(
        resources["DmnEngineFunctionVersion"]["Properties"]["Description"]
    )
    assert description and token in description


def test_dmn_engine_uses_snapstart_only_in_the_commercial_partition() -> None:
    workflows = load_template(STACKS["WORKFLOWSSTACK"], root=REPO)
    assert workflows["Conditions"]["UseDmnSnapStart"] == {
        "Fn::Equals": [{"Fn::Ref": "AWS::Partition"}, "aws"]
    }
    engine = workflows["Resources"]["DmnEngineFunction"]["Properties"]
    assert engine["SnapStart"] == {
        "Fn::If": [
            "UseDmnSnapStart",
            {"ApplyOn": "PublishedVersions"},
            {"Fn::Ref": "AWS::NoValue"},
        ]
    }


# --------------------------------------------------------------------------- #
# The checks above go red on a broken input
# --------------------------------------------------------------------------- #


_GOOD = {
    "Type": "AWS::Serverless::Function",
    "Properties": {
        "PackageType": "Image",
        "ImageUri": {"Fn::Sub": "${ImageRepositoryUri}@<IMAGE_DIGEST:a>"},
        "Architectures": ["arm64"],
    },
}


def _with(**properties: Any) -> dict[str, Any]:
    return {**_GOOD, "Properties": {**_GOOD["Properties"], **properties}}


def test_a_good_function_has_no_problem() -> None:
    assert function_problems(_GOOD) == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (_with(Architectures=["x86_64"]), "Architectures"),
        (
            {
                **_GOOD,
                "Properties": {
                    k: v for k, v in _GOOD["Properties"].items() if k != "Architectures"
                },
            },
            "Architectures",
        ),
        (_with(Layers=[{"Ref": "IDPCommonBaseLayerArn"}]), "Layers"),
        (_with(CodeUri="src/"), "CodeUri"),
        (_with(PackageType="Zip"), "PackageType"),
        (
            _with(
                ImageUri={"Fn::Sub": "${ECRRepository.RepositoryUri}:a-${ImageVersion}"}
            ),
            "ImageUri",
        ),
        (
            {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "PackageType": "Image",
                    "Architectures": ["arm64"],
                    "Code": {"S3Bucket": "b", "S3Key": "k"},
                },
            },
            "Code",
        ),
    ],
)
def test_a_bad_function_is_reported(body, expected) -> None:
    problems = function_problems(body)
    assert any(expected in p for p in problems), problems
