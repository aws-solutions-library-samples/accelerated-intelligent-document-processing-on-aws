# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A template whose functions are all images is arm64-only and layer-free.

``scripts/tests/test_image_inventory.py`` holds the rule that every function becomes a
container image, as a ratchet over ``PENDING_IMAGE_CONVERSION``. That rule says
nothing about what a converted function looks like beyond its ``ImageUri`` and
``Metadata.IdpImage``. The prebuilt-image design fixes the rest, and a converted
template can drift from it without the inventory noticing:

* **arm64 only.** The publish build produces ``linux/arm64`` images and nothing else.
  A function left on (or put back to) ``x86_64`` fails at create with an image of the
  wrong architecture, and one with no ``Architectures`` defaults to ``x86_64``.
* **No layers.** An image cannot take a Lambda layer, and ``idp_common`` reaches an
  image through its ``requirements.txt``. A ``Layers``, ``Runtime``, ``Handler``,
  ``CodeUri`` or ``InlineCode`` left on a function (or in ``Globals``, where SAM
  merges it into every function) is either refused by Lambda for an image or a
  leftover of the zip form; a reference to an ``IDPCommon*`` layer anywhere in the
  template is the latter.
* **The root wiring.** A nested stack's images are copied by the root's
  ``ImageBootstrap``, so the root's ``AWS::CloudFormation::Stack`` for the template
  must wait for it (a direct ``DependsOn``) and must pass ``ImageRepositoryUri`` with
  the same value as the root's own ``ImageRepositoryUri`` output, the repository the
  bootstrap filled.

**Which templates.** The set is derived, not listed: a template the image inventory
reads, that declares functions, and that has no entry left in
``PENDING_IMAGE_CONVERSION``. So each template joins as its conversion lands, with
nothing to edit here. The image bootstrap of an image-owning stack (the one inline
function the design keeps, ``IMAGE_BOOTSTRAP_EXEMPT``) is the only function these
checks skip, and only the image checks: it must still be arm64.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import gate_premises
import pytest
import test_image_inventory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import image_inventory  # noqa: E402

pytestmark = pytest.mark.unit

#: Properties a container-image function must not carry, on the function or in Globals.
ZIP_ONLY_PROPERTIES = ("Layers", "Runtime", "Handler", "CodeUri", "InlineCode")
ARM64 = ["arm64"]
#: The python recipe's CMD when the template gives no ImageConfig.Command
#: (``DEFAULT_PYTHON_COMMAND`` in ``lib/idp_sdk/idp_sdk/_core/images/recipes.py``).
DEFAULT_PYTHON_HANDLER = "index.handler"


def _converted_templates() -> list[str]:
    inventory = image_inventory.repository_inventory()
    declaring = {record.template for record in inventory.functions}
    return sorted(declaring - set(test_image_inventory.PENDING_IMAGE_CONVERSION))


def _functions(document: dict) -> dict[str, dict]:
    return {
        logical_id: body
        for logical_id, body in (document.get("Resources") or {}).items()
        if isinstance(body, dict) and body.get("Type") in image_inventory.FUNCTION_TYPES
    }


def _bootstraps(template: str) -> set[str]:
    return {
        member.split("#", 1)[1]
        for member in test_image_inventory.IMAGE_BOOTSTRAP_EXEMPT
        if member.split("#", 1)[0] == template
    }


def _names(node) -> set[str]:
    """Every name ``node`` references through Ref, GetAtt or ``${...}`` in Sub."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("Ref", "Fn::Ref") and isinstance(value, str):
                found.add(value)
            elif key == "Fn::GetAtt":
                target = value if isinstance(value, str) else value[0]
                found.add(str(target).split(".")[0])
            elif key == "Fn::Sub":
                text = value if isinstance(value, str) else value[0]
                found.update(
                    part.split("}")[0].split(".")[0]
                    for part in str(text).split("${")[1:]
                )
                if isinstance(value, list) and len(value) > 1:
                    found |= _names(value[1])
            else:
                found |= _names(value)
    elif isinstance(node, list):
        for item in node:
            found |= _names(item)
    return found


def function_problems(template: str, document: dict) -> list[str]:
    """Every way a converted template's functions break the image form."""
    problems: list[str] = []
    globals_fn = ((document.get("Globals") or {}).get("Function")) or {}
    for key in ZIP_ONLY_PROPERTIES:
        if key in globals_fn:
            problems.append(f"Globals.Function sets {key}")
    if "Architectures" in globals_fn and globals_fn["Architectures"] != ARM64:
        problems.append(
            f"Globals.Function sets Architectures {globals_fn['Architectures']}"
        )
    bootstraps = _bootstraps(template)
    for logical_id, body in _functions(document).items():
        properties = body.get("Properties") or {}
        architectures = properties.get("Architectures") or globals_fn.get(
            "Architectures"
        )
        if architectures != ARM64:
            problems.append(
                f"{logical_id}: Architectures is {architectures}, not [arm64]"
            )
        if logical_id in bootstraps:
            continue
        package_type = properties.get("PackageType") or globals_fn.get("PackageType")
        if package_type != "Image":
            problems.append(f"{logical_id}: PackageType is {package_type}, not Image")
        for key in ZIP_ONLY_PROPERTIES:
            if key in properties:
                problems.append(f"{logical_id}: carries {key}")
        code = properties.get("Code")
        if isinstance(code, dict) and set(code) - {"ImageUri"}:
            problems.append(
                f"{logical_id}: Code holds {sorted(set(code) - {'ImageUri'})}"
            )
    for logical_id, body in (document.get("Resources") or {}).items():
        if isinstance(body, dict) and body.get("Type") == "AWS::Lambda::LayerVersion":
            problems.append(f"{logical_id}: declares a Lambda layer")
    for name in sorted(_names(document.get("Resources") or {})):
        if name.startswith("IDPCommon"):
            problems.append(f"the template's resources reference {name}")
    for name in document.get("Parameters") or {}:
        if name.startswith("IDPCommon"):
            problems.append(f"the template still declares the parameter {name}")
    return problems


def wiring_problems(template: str, root: dict) -> list[str]:
    """How the root's nested stack for ``template`` fails to deliver its images."""
    stacks = {
        logical_id
        for logical_id, source in gate_premises.nested_stack_sources().items()
        if source == template
    }
    if not stacks:
        return []
    expected = ((root.get("Outputs") or {}).get("ImageRepositoryUri") or {}).get(
        "Value"
    )
    problems: list[str] = []
    if expected is None:
        problems.append(
            "the root template has no ImageRepositoryUri output to compare with"
        )
    for logical_id in sorted(stacks):
        body = root["Resources"][logical_id]
        depends = body.get("DependsOn") or []
        depends = [depends] if isinstance(depends, str) else list(depends)
        if "ImageBootstrap" not in depends:
            problems.append(f"{logical_id} does not depend on ImageBootstrap")
        passed = ((body.get("Properties") or {}).get("Parameters") or {}).get(
            "ImageRepositoryUri"
        )
        if passed is None:
            problems.append(f"{logical_id} passes no ImageRepositoryUri")
        elif passed != expected:
            problems.append(
                f"{logical_id} passes ImageRepositoryUri {passed!r}, not the root's "
                f"ImageRepositoryUri output {expected!r}"
            )
    return problems


def _module_level_names(path: Path) -> set[str]:
    """Names a Python module binds at module level (functions, classes, assignments)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names)
    return names


def handler_problems(
    template: str, document: dict, root: Path = gate_premises.REPO_ROOT
) -> list[str]:
    """Each Python image function whose effective handler its source does not define.

    A zip function names its handler in ``Handler``. An image has none: the handler is
    ``ImageConfig.Command`` when the template gives one, otherwise the recipe's
    default ``index.handler``. So dropping ``ImageConfig`` from a function whose
    module defines only ``lambda_handler`` deploys cleanly and fails every
    invocation; this reads the module and refuses that.
    """
    problems: list[str] = []
    bootstraps = _bootstraps(template)
    for logical_id, body in _functions(document).items():
        if logical_id in bootstraps:
            continue
        metadata = (body.get("Metadata") or {}).get("IdpImage") or {}
        if metadata.get("recipe") != "python":
            continue
        command = ((body.get("Properties") or {}).get("ImageConfig") or {}).get(
            "Command"
        ) or [DEFAULT_PYTHON_HANDLER]
        handler = str(command[0])
        module, _, attribute = handler.rpartition(".")
        if not module or not attribute:
            problems.append(f"{logical_id}: handler {handler!r} is not <module>.<name>")
            continue
        path = root / str(metadata.get("source", "")) / f"{module.replace('.', '/')}.py"
        if not path.is_file():
            problems.append(f"{logical_id}: handler {handler!r} names no file {path}")
        elif attribute not in _module_level_names(path):
            problems.append(
                f"{logical_id}: handler {handler!r} is not defined at module level in "
                f"{path.relative_to(root)}"
            )
    return problems


#: Directories of an image source the build never copies (python_build's code layer).
_NOT_SHIPPED_DIRS = {"tests", "test", "manual_tests", "__pycache__", ".pytest_cache"}


def _imports_idp_common(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] == "idp_common" for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and (node.module or "").split(".")[0] == "idp_common":
                return True
    return False


def idp_common_problems(
    template: str, document: dict, root: Path = gate_premises.REPO_ROOT
) -> list[str]:
    """Each Python image whose shipped code imports idp_common its image lacks.

    A zip function received idp_common from a layer; an image has only what its
    requirements name. An image whose code imports ``idp_common`` (at any depth,
    including lazily inside a function) while its ``requirements.txt`` does not name
    ``lib/idp_common_pkg`` builds and deploys, then fails on the first call that
    reaches the import.
    """
    import idp_common_carriers  # noqa: PLC0415 - sibling helper, as other guards

    problems: list[str] = []
    seen: set[str] = set()
    for logical_id, body in _functions(document).items():
        metadata = (body.get("Metadata") or {}).get("IdpImage") or {}
        source = metadata.get("source")
        if metadata.get("recipe") not in ("python", "python-lwa") or not source:
            continue
        if source in seen:
            continue
        seen.add(source)
        base = root / source
        importing = sorted(
            p.relative_to(base).as_posix()
            for p in base.rglob("*.py")
            if not _NOT_SHIPPED_DIRS & set(p.relative_to(base).parts[:-1])
            and not p.name.startswith("test_")
            and p.name != "conftest.py"
            and _imports_idp_common(p)
        )
        if importing and idp_common_carriers.idp_common_extras(source, root) is None:
            problems.append(
                f"{logical_id}: {source} imports idp_common ({', '.join(importing)}) "
                "and its requirements.txt does not name lib/idp_common_pkg"
            )
    return problems


# --------------------------------------------------------------------------- #
# The gate
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("template", _converted_templates())
def test_an_image_whose_code_imports_idp_common_carries_it(template: str) -> None:
    problems = idp_common_problems(template, image_inventory.load_template(template))
    assert not problems, f"{template}: {problems}"


def test_the_idp_common_check_reports_a_missing_requirement(tmp_path: Path) -> None:
    (tmp_path / "lib" / "idp_common_pkg").mkdir(parents=True)
    (tmp_path / "lib" / "idp_common_pkg" / "pyproject.toml").write_text(
        '[project]\nname = "idp_common"\n', encoding="utf-8"
    )
    code = tmp_path / "src"
    (code / "tests").mkdir(parents=True)
    (code / "index.py").write_text(
        "def handler(e, c):\n    from idp_common.x import y\n", encoding="utf-8"
    )
    (code / "tests" / "test_x.py").write_text("import idp_common\n", encoding="utf-8")
    body = {
        "Type": "AWS::Serverless::Function",
        "Metadata": {"IdpImage": {"source": "src", "recipe": "python"}},
        "Properties": {"PackageType": "Image"},
    }
    document = {"Resources": {"F": body}}
    (problem,) = idp_common_problems("t.yaml", document, tmp_path)
    assert "imports idp_common (index.py)" in problem
    (code / "requirements.txt").write_text(
        "../lib/idp_common_pkg[core]\n", encoding="utf-8"
    )
    assert idp_common_problems("t.yaml", document, tmp_path) == []
    (code / "requirements.txt").write_text("requests\n", encoding="utf-8")
    (code / "index.py").write_text("import json\n", encoding="utf-8")
    assert idp_common_problems("t.yaml", document, tmp_path) == []


def test_some_template_is_converted() -> None:
    """Non-vacuity: the checks below run over at least one template."""
    assert _converted_templates(), (
        "no template has all of its functions converted to images, so the checks in "
        "this module read nothing"
    )


@pytest.mark.parametrize("template", _converted_templates())
def test_a_converted_template_is_arm64_only_and_layer_free(template: str) -> None:
    problems = function_problems(template, image_inventory.load_template(template))
    assert not problems, f"{template}: {problems}"


@pytest.mark.parametrize("template", _converted_templates())
def test_each_image_handler_is_defined_by_its_source(template: str) -> None:
    problems = handler_problems(template, image_inventory.load_template(template))
    assert not problems, f"{template}: {problems}"


def test_the_default_handler_is_the_recipe_default() -> None:
    sys.path.insert(0, str(gate_premises.REPO_ROOT / "lib" / "idp_sdk"))
    from idp_sdk._core.images import recipes  # noqa: PLC0415

    assert recipes.DEFAULT_PYTHON_COMMAND == (DEFAULT_PYTHON_HANDLER,)


def test_a_handler_the_source_does_not_define_is_reported(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "index.py").write_text(
        "def lambda_handler(event, context):\n    return event\n", encoding="utf-8"
    )
    body = {
        "Type": "AWS::Serverless::Function",
        "Metadata": {"IdpImage": {"source": "src", "recipe": "python"}},
        "Properties": {
            "PackageType": "Image",
            "ImageConfig": {"Command": ["index.lambda_handler"]},
        },
    }
    document = {"Resources": {"F": body}}
    assert handler_problems("t.yaml", document, tmp_path) == []
    del body["Properties"]["ImageConfig"]
    (problem,) = handler_problems("t.yaml", document, tmp_path)
    assert "'index.handler' is not defined at module level" in problem
    body["Properties"]["ImageConfig"] = {"Command": ["main.lambda_handler"]}
    (problem,) = handler_problems("t.yaml", document, tmp_path)
    assert "names no file" in problem


@pytest.mark.parametrize("template", _converted_templates())
def test_the_root_delivers_a_converted_nested_stacks_images(template: str) -> None:
    root = gate_premises.load_template(gate_premises.PARENT_TEMPLATE)
    problems = wiring_problems(template, root)
    assert not problems, f"{template}: {problems}"


# --------------------------------------------------------------------------- #
# The checks above go red on a broken input
# --------------------------------------------------------------------------- #

_GOOD = {
    "Globals": {"Function": {"Timeout": 30}},
    "Parameters": {"ImageRepositoryUri": {"Type": "String"}},
    "Resources": {
        "F": {
            "Type": "AWS::Serverless::Function",
            "Properties": {
                "PackageType": "Image",
                "ImageUri": {"Fn::Sub": "${ImageRepositoryUri}@<IMAGE_DIGEST:f>"},
                "Architectures": ["arm64"],
            },
        }
    },
}


def _mutated(path: list, value) -> dict:
    import copy

    document = copy.deepcopy(_GOOD)
    node = document
    for key in path[:-1]:
        node = node[key]
    if value is _DELETE:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return document


_DELETE = object()
_F = ["Resources", "F", "Properties"]


def test_the_good_shape_passes() -> None:
    assert function_problems("t.yaml", _GOOD) == []


@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        (_F + ["Architectures"], ["x86_64"], "not [arm64]"),
        (_F + ["Architectures"], _DELETE, "not [arm64]"),
        (_F + ["PackageType"], "Zip", "not Image"),
        (_F + ["Layers"], [{"Ref": "IDPCommonBaseLayerArn"}], "carries Layers"),
        (_F + ["Runtime"], "python3.12", "carries Runtime"),
        (_F + ["Handler"], "index.handler", "carries Handler"),
        (_F + ["CodeUri"], "./src", "carries CodeUri"),
        (
            ["Globals", "Function", "Runtime"],
            "python3.12",
            "Globals.Function sets Runtime",
        ),
        (["Globals", "Function", "Layers"], [], "Globals.Function sets Layers"),
        (
            ["Resources", "L"],
            {"Type": "AWS::Lambda::LayerVersion", "Properties": {}},
            "declares a Lambda layer",
        ),
        (
            _F + ["Environment"],
            {"Variables": {"X": {"Fn::Sub": "${IDPCommonAgentsLayerArn}"}}},
            "reference IDPCommonAgentsLayerArn",
        ),
        (
            ["Parameters", "IDPCommonBaseLayerArn"],
            {"Type": "String"},
            "declares the parameter",
        ),
    ],
    ids=[
        "x86_64",
        "no-architecture",
        "zip",
        "layers",
        "runtime",
        "handler",
        "code-uri",
        "globals-runtime",
        "globals-layers",
        "layer-version",
        "layer-reference",
        "layer-parameter",
    ],
)
def test_each_broken_shape_is_reported(path: list, value, expected: str) -> None:
    problems = function_problems("t.yaml", _mutated(path, value))
    assert any(expected in p for p in problems), problems


def test_the_bootstrap_is_skipped_for_the_image_checks_but_not_for_arm64() -> None:
    member = sorted(test_image_inventory.IMAGE_BOOTSTRAP_EXEMPT)[0]
    template, logical_id = member.split("#", 1)
    zipped = {
        "Type": "AWS::Lambda::Function",
        "Properties": {"Code": {"ZipFile": "x"}, "Runtime": "python3.12"},
    }
    document = {"Resources": {logical_id: dict(zipped)}}
    assert function_problems(template, document) == [
        f"{logical_id}: Architectures is None, not [arm64]"
    ]
    zipped["Properties"] = dict(zipped["Properties"], Architectures=["arm64"])
    assert function_problems(template, {"Resources": {logical_id: zipped}}) == []
    assert function_problems("other.yaml", {"Resources": {logical_id: zipped}})


def _root_with(stack: dict) -> dict:
    return {
        "Resources": {
            "S": {
                "Type": "AWS::CloudFormation::Stack",
                "Properties": {"TemplateURL": "./x/.aws-sam/packaged.yaml"},
                **stack,
            }
        },
        "Outputs": {"ImageRepositoryUri": {"Value": {"Fn::GetAtt": "R.RepositoryUri"}}},
    }


@pytest.mark.parametrize(
    ("stack", "expected"),
    [
        (
            {
                "DependsOn": ["ImageBootstrap"],
                "Properties": {
                    "TemplateURL": "./x/.aws-sam/packaged.yaml",
                    "Parameters": {
                        "ImageRepositoryUri": {"Fn::GetAtt": "R.RepositoryUri"}
                    },
                },
            },
            None,
        ),
        (
            {
                "DependsOn": "ImageBootstrapPreflight",
                "Properties": {
                    "TemplateURL": "./x/.aws-sam/packaged.yaml",
                    "Parameters": {
                        "ImageRepositoryUri": {"Fn::GetAtt": "R.RepositoryUri"}
                    },
                },
            },
            "does not depend on ImageBootstrap",
        ),
        (
            {"DependsOn": "ImageBootstrap"},
            "passes no ImageRepositoryUri",
        ),
        (
            {
                "DependsOn": "ImageBootstrap",
                "Properties": {
                    "TemplateURL": "./x/.aws-sam/packaged.yaml",
                    "Parameters": {"ImageRepositoryUri": {"Fn::Ref": "Other"}},
                },
            },
            "not the root's",
        ),
    ],
    ids=["good", "preflight-only", "no-parameter", "other-repository"],
)
def test_the_wiring_check_reports_each_gap(
    monkeypatch: pytest.MonkeyPatch, stack: dict, expected: str | None
) -> None:
    monkeypatch.setattr(
        gate_premises,
        "nested_stack_sources",
        lambda *_a, **_k: {"S": "x/template.yaml"},
    )
    problems = wiring_problems("x/template.yaml", _root_with(stack))
    if expected is None:
        assert problems == []
    else:
        assert any(expected in p for p in problems), problems
