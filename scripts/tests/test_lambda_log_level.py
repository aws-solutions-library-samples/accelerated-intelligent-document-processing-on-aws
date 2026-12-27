# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Lambda function in the main deployment logs at the stack's ``LogLevel``.

An operator who deploys with ``LogLevel=ERROR`` expects every function to follow
it. Two things have to hold for that, and this module asserts both, per function:

1. **The template passes the level.** The function's ``LOG_LEVEL`` environment
   variable is ``!Ref LogLevel`` -- the parameter of the template that declares
   the function. A nested template's ``LogLevel`` is the root's, because
   :func:`test_every_nested_stack_receives_the_root_log_level` asserts that every
   nested stack the root deploys is passed ``LogLevel: !Ref LogLevel``. Four
   deploy-time functions once hard-coded ``LOG_LEVEL: INFO``, and more set no
   ``LOG_LEVEL`` at all, so they logged at their code's default whatever the
   operator chose (issue #2612).

2. **The code reads it.** An environment variable no code reads changes nothing.
   For a Python function whose code is in this repository -- inline, under its
   ``CodeUri``, or, for a container image, under its ``Metadata.IdpImage.source``
   -- the code must name ``LOG_LEVEL``, or construct an
   ``aws_lambda_powertools`` ``Logger``, which reads ``LOG_LEVEL`` itself, or call
   ``idp_common``'s ``configure_logging``, which does as well (that second claim
   is checked against the library's source below rather than taken on trust).
   And no code in scope may override the level with a literal
   (``logger.setLevel(logging.INFO)``, ``Logger(level="INFO")``,
   ``basicConfig(level=...)``), or write with ``print()``, which no level
   filters. Both of those were present, in functions whose ``LOG_LEVEL`` was
   already wired correctly, which is why the environment check alone was not
   enough.

The universe is **derived**: the root template plus the source template of every
``AWS::CloudFormation::Stack`` the root declares, so a nested stack added later is
covered the moment it is wired in. Separately installed feature stacks under
``feature-platform/`` (other than ``main-stack-extensions``, which the root nests)
are their own deployments with their own ``LogLevel`` parameter and are not part
of this universe.

What the code half cannot see, written out so a green run is not over-read:

* Which functions are Python, and where their code is, is read the way the image
  build reads it: ``scripts/image_inventory.py``'s ``function_code_dir`` gives the
  directory (``Metadata.IdpImage.source`` for an image, ``CodeUri`` for a zip),
  and ``idp_sdk``'s recipe module says which recipes are Python
  (``PYTHON_RECIPES``). A ``dockerfile``-recipe image is a Python unit only when
  its source directory holds tracked Python; one whose code is fetched from
  another repository at build time has nothing here to read and is classified as
  not in this repository. The inline ``ImageBootstrapFunction`` is the
  publisher's token, so its unit is the two library modules the publisher
  inlines in its place (``image_bootstrap_inline.source_paths``).
* The negative checks (no literal level, no ``print()``) also run over the whole
  tracked ``src/`` tree of any template that declares image functions, which
  covers shared modules a function directory does not contain.
* A non-Python function (the DMN engine, Java) has only its environment checked.
  It writes no application log lines of its own: ``slf4j-nop`` discards the
  engine library's logging and the handler writes nothing to stdout.
* Text matching for ``LOG_LEVEL`` proves the name is present in the function's
  code, not that every logger in it honours it; the literal-level check is what
  closes the common way of getting that wrong.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import gate_premises
import pytest
import yaml
from repo_files import files_by_directory

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import image_inventory  # noqa: E402

_SDK_CORE = REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core"


def _module_by_path(name: str, path: Path) -> ModuleType:
    """Load one stdlib-only ``idp_sdk`` module from this checkout, by path, so the
    answer is this tree's whichever ``idp_sdk`` the interpreter would import."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves a class's module through sys.modules.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_RECIPES = _module_by_path(
    "_recipes_for_log_level", _SDK_CORE / "images" / "recipes.py"
)
_BOOTSTRAP_INLINE = _module_by_path(
    "_bootstrap_inline_for_log_level", _SDK_CORE / "image_bootstrap_inline.py"
)
PYTHON_RECIPES = tuple(_RECIPES.PYTHON_RECIPES)
DOCKERFILE_RECIPES = tuple(_RECIPES.DOCKERFILE_RECIPES)
IMAGE_BOOTSTRAP_CODE_TOKEN = _BOOTSTRAP_INLINE.PLACEHOLDER

ROOT_TEMPLATE = "template.yaml"
LOG_LEVEL_PARAMETER = "LogLevel"
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
LEVEL_NAMES = {"DEBUG", "INFO", "WARN", "WARNING", "ERROR", "CRITICAL", "FATAL"}
CONFIGURE_LOGGING_SOURCE = "lib/idp_common_pkg/idp_common/agents/common/config.py"


# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags.

    Not ``gate_premises.CfnLoader``: that one reads ``!Ref`` as ``Fn::Ref``, and the
    checks below compare with ``Ref``.
    """


def _tag_to_python(loader, tag_suffix, node):
    key = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    return {key: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag_to_python)

_TEMPLATE_CACHE: dict[str, dict] = {}


def _load(rel_path: str) -> dict:
    if rel_path not in _TEMPLATE_CACHE:
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        _TEMPLATE_CACHE[rel_path] = yaml.load(text, Loader=_CfnLoader) or {}
    return _TEMPLATE_CACHE[rel_path]


def _source_template_for(template_url: Any) -> str | None:
    """``./nested/x/.aws-sam/packaged.yaml`` -> ``nested/x/template.yaml``."""
    if not isinstance(template_url, str):
        return None
    match = re.match(r"^\./(.+?)/\.aws-sam/packaged\.ya?ml$", template_url.strip())
    if not match:
        return None
    for name in ("template.yaml", "template.yml"):
        candidate = f"{match.group(1)}/{name}"
        if (REPO_ROOT / candidate).is_file():
            return candidate
    return None


def _nested_stacks() -> list[tuple[str, dict]]:
    resources = _load(ROOT_TEMPLATE).get("Resources") or {}
    return [
        (name, body)
        for name, body in resources.items()
        if isinstance(body, dict) and body.get("Type") == "AWS::CloudFormation::Stack"
    ]


def _universe() -> list[str]:
    templates = [ROOT_TEMPLATE]
    for _name, body in _nested_stacks():
        source = _source_template_for((body.get("Properties") or {}).get("TemplateURL"))
        if source and source not in templates:
            templates.append(source)
    return templates


UNIVERSE = _universe()


#: ``(template, logical id)`` -> the whole resource, for the image metadata.
RESOURCES: dict[tuple[str, str], dict] = {}


def _functions() -> list[tuple[str, str, dict, dict]]:
    """``(template, logical id, properties, Globals.Function)`` for every function."""
    found = []
    for rel in UNIVERSE:
        doc = _load(rel)
        globals_fn = (doc.get("Globals") or {}).get("Function") or {}
        for name, body in (doc.get("Resources") or {}).items():
            if isinstance(body, dict) and body.get("Type") in FUNCTION_TYPES:
                RESOURCES[(rel, name)] = body
                found.append((rel, name, body.get("Properties") or {}, globals_fn))
    return found


FUNCTIONS = _functions()


def _env(props: dict, globals_fn: dict) -> dict:
    """SAM merges ``Globals.Function.Environment.Variables`` under the function's own."""
    merged = dict(((globals_fn.get("Environment") or {}).get("Variables")) or {})
    merged.update(((props.get("Environment") or {}).get("Variables")) or {})
    return merged


def _inline_code(props: dict) -> str | None:
    code = props.get("InlineCode")
    if code is None and isinstance(props.get("Code"), dict):
        code = props["Code"].get("ZipFile")
    if isinstance(code, dict) and "Fn::Sub" in code:
        code = code["Fn::Sub"]
        if isinstance(code, list):
            code = code[0]
    return code if isinstance(code, str) else None


def _is_test_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{rel}"
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


#: Listed once for all functions, because each listing starts a ``git`` process.
_PY_BY_DIRECTORY = files_by_directory(
    Path(rel) for rel in gate_premises.tracked_files("*.py", include_untracked=True)
)


def _tracked_python_under(rel_dir: str) -> list[str]:
    files = [p.as_posix() for p in _PY_BY_DIRECTORY.get(Path(rel_dir), [])]
    return [f for f in files if not _is_test_file(f)]


def _code_dir(template: str, name: str) -> str | None:
    """The function's code directory, relative to the repository root, resolved the
    way the image build resolves it (``Metadata.IdpImage.source`` for an image,
    ``CodeUri`` for a zip)."""
    path = image_inventory.function_code_dir(
        template, RESOURCES[(template, name)], REPO_ROOT
    )
    if path is None:
        return None
    try:
        return path.relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return None


def _read(rel: str) -> tuple[str, str]:
    return (rel, (REPO_ROOT / rel).read_text(encoding="utf-8"))


def _bootstrap_sources() -> list[tuple[str, str]]:
    """The modules the publisher inlines in place of the bootstrap token."""
    return [
        _read(path.resolve().relative_to(REPO_ROOT.resolve()).as_posix())
        for path in _BOOTSTRAP_INLINE.source_paths(REPO_ROOT)
    ]


def _classify(
    template: str, name: str, props: dict, globals_fn: dict
) -> tuple[str, list[tuple[str, str]]]:
    """``(kind, sources)`` for one function.

    ``kind`` is ``python`` (sources is its code), ``not-python`` (a non-Python
    runtime or recipe: only its environment is checked), ``external`` (a
    ``dockerfile`` image whose code is not in this repository) or ``unknown``,
    which :func:`test_every_function_is_classified` refuses.
    """
    if props.get("PackageType") == "Image":
        idp_image = (RESOURCES[(template, name)].get("Metadata") or {}).get("IdpImage")
        recipe = idp_image.get("recipe") if isinstance(idp_image, dict) else None
        code_dir = _code_dir(template, name)
        if recipe in PYTHON_RECIPES:
            if code_dir is None:
                return ("unknown", [])
            return ("python", [_read(rel) for rel in _tracked_python_under(code_dir)])
        if recipe in DOCKERFILE_RECIPES:
            # The image's own Dockerfile decides what runs. Python tracked beside it
            # is code this repository ships, so it is held to the same rule; a
            # directory holding only the Dockerfile's pins (image.json) builds code
            # fetched from elsewhere, which this repository cannot change.
            tracked = _tracked_python_under(code_dir) if code_dir else []
            if tracked:
                return ("python", [_read(rel) for rel in tracked])
            return ("external", [])
        if recipe in _RECIPES.RECIPES:
            return ("not-python", [])
        return ("unknown", [])
    runtime = str(props.get("Runtime") or globals_fn.get("Runtime") or "")
    if not runtime.startswith("python"):
        return ("not-python", [])
    inline = _inline_code(props)
    if inline is not None:
        if inline.strip() == IMAGE_BOOTSTRAP_CODE_TOKEN:
            return ("python", _bootstrap_sources())
        return ("python", [(f"{template}#{name}", inline)])
    code_dir = _code_dir(template, name)
    if code_dir is None:
        return ("unknown", [])
    return ("python", [_read(rel) for rel in _tracked_python_under(code_dir)])


CLASSIFIED = {
    (template, name): _classify(template, name, props, globals_fn)
    for template, name, props, globals_fn in FUNCTIONS
}


def _python_code_units() -> list[tuple[str, str, list[tuple[str, str]]]]:
    """``(template, function, [(label, source), ...])`` for every Python function
    whose code is in this repository: inline, under its ``CodeUri``, or under its
    image's ``Metadata.IdpImage.source``."""
    return [
        (template, name, sources)
        for (template, name), (kind, sources) in CLASSIFIED.items()
        if kind == "python"
    ]


PYTHON_UNITS = _python_code_units()


def _sources_for_negative_checks() -> dict[str, str]:
    """Every piece of in-scope code: each Python unit's sources, plus the tracked
    ``src/`` tree of any template that declares container-image functions."""
    sources: dict[str, str] = {}
    for _template, _name, unit in PYTHON_UNITS:
        sources.update(dict(unit))
    for template in UNIVERSE:
        resources = _load(template).get("Resources") or {}
        has_image = any(
            isinstance(body, dict)
            and body.get("Type") in FUNCTION_TYPES
            and (body.get("Properties") or {}).get("PackageType") == "Image"
            for body in resources.values()
        )
        if not has_image:
            continue
        src_dir = f"{Path(template).parent.as_posix()}/src"
        for rel in _tracked_python_under(src_dir):
            sources.setdefault(rel, (REPO_ROOT / rel).read_text(encoding="utf-8"))
    return sources


NEGATIVE_SOURCES = _sources_for_negative_checks()


def _is_literal_level(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and node.attr in LEVEL_NAMES:
        return True
    return isinstance(node, ast.Constant) and isinstance(node.value, (str, int))


def _is_own_logger(receiver: ast.AST) -> bool:
    """``logger``/``LOGGER`` names, and ``logging.getLogger()`` or
    ``logging.getLogger(__name__)``. A logger fetched by a literal name
    (``getLogger("botocore")``) belongs to a library and may be quietened."""
    if isinstance(receiver, ast.Name):
        return True
    if isinstance(receiver, ast.Call):
        func = receiver.func
        if isinstance(func, ast.Attribute) and func.attr == "getLogger":
            if not receiver.args:
                return True
            arg = receiver.args[0]
            return isinstance(arg, ast.Name) and arg.id == "__name__"
    return False


def _level_overrides(source: str) -> list[str]:
    """Calls that fix the level with a literal, and ``print()`` calls."""
    findings = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "print":
            findings.append(f"line {node.lineno}: print() is not filtered by any level")
            continue
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if (
            name == "setLevel"
            and isinstance(func, ast.Attribute)
            and _is_own_logger(func.value)
            and node.args
            and _is_literal_level(node.args[0])
        ):
            findings.append(f"line {node.lineno}: {ast.unparse(node)}")
        if name in ("Logger", "basicConfig"):
            for kw in node.keywords:
                if kw.arg == "level" and _is_literal_level(kw.value):
                    findings.append(f"line {node.lineno}: {ast.unparse(node)}")
    return findings


def _reads_log_level(sources: list[tuple[str, str]]) -> bool:
    for _label, text in sources:
        if "LOG_LEVEL" in text:
            return True
        if "aws_lambda_powertools" in text and "Logger(" in text:
            return True
        if "configure_logging(" in text and "idp_common" in text:
            return True
    return False


# --------------------------------------------------------------------------- tests


def test_the_universe_is_the_root_and_every_nested_stack() -> None:
    """Non-vacuity and closure for the derived universe."""
    stacks = _nested_stacks()
    assert stacks, f"{ROOT_TEMPLATE} declares no nested stacks; discovery is broken"
    unmapped = [
        name
        for name, body in stacks
        if _source_template_for((body.get("Properties") or {}).get("TemplateURL"))
        is None
    ]
    assert not unmapped, (
        f"nested stacks whose TemplateURL maps to no source template: {unmapped}. "
        "Their functions would be invisible to this module."
    )
    assert len(UNIVERSE) == 1 + len(
        {
            _source_template_for((body.get("Properties") or {}).get("TemplateURL"))
            for _name, body in stacks
        }
    )
    for template in UNIVERSE:
        assert any(t == template for t, *_ in FUNCTIONS), (
            f"{template} contributes no functions; the resource walk is broken"
        )


@pytest.mark.parametrize("logical_id,body", _nested_stacks(), ids=lambda v: str(v)[:40])
def test_every_nested_stack_receives_the_root_log_level(
    logical_id: str, body: dict
) -> None:
    props = body.get("Properties") or {}
    passed = (props.get("Parameters") or {}).get(LOG_LEVEL_PARAMETER)
    assert passed == {"Ref": LOG_LEVEL_PARAMETER}, (
        f"{ROOT_TEMPLATE}: nested stack {logical_id} is passed "
        f"{LOG_LEVEL_PARAMETER}={passed!r}, expected !Ref {LOG_LEVEL_PARAMETER}, so its "
        "functions would not follow the stack's log level."
    )
    source = _source_template_for(props.get("TemplateURL"))
    assert source is not None
    declared = _load(source).get("Parameters") or {}
    assert LOG_LEVEL_PARAMETER in declared, (
        f"{source} declares no {LOG_LEVEL_PARAMETER} parameter"
    )


@pytest.mark.parametrize(
    "template,logical_id,props,globals_fn",
    FUNCTIONS,
    ids=[f"{t}:{n}" for t, n, _p, _g in FUNCTIONS],
)
def test_function_log_level_comes_from_the_stack_parameter(
    template: str, logical_id: str, props: dict, globals_fn: dict
) -> None:
    value = _env(props, globals_fn).get("LOG_LEVEL")
    assert value == {"Ref": LOG_LEVEL_PARAMETER}, (
        f"{template}: {logical_id} has LOG_LEVEL={value!r}; it must be "
        f"`LOG_LEVEL: !Ref {LOG_LEVEL_PARAMETER}` so the function follows the "
        "level the stack was deployed with (issue #2612)."
    )


@pytest.mark.parametrize(
    "template,logical_id,sources",
    PYTHON_UNITS,
    ids=[f"{t}:{n}" for t, n, _s in PYTHON_UNITS],
)
def test_function_code_reads_log_level(
    template: str, logical_id: str, sources: list[tuple[str, str]]
) -> None:
    assert sources, f"{template}: {logical_id} has a CodeUri with no tracked Python"
    assert _reads_log_level(sources), (
        f"{template}: {logical_id} is passed LOG_LEVEL but none of its code reads it "
        f"({[label for label, _ in sources]}). Set the level from "
        '`os.environ.get("LOG_LEVEL", "INFO")`.'
    )


def test_configure_logging_reads_log_level() -> None:
    """The premise behind accepting ``configure_logging(`` above."""
    text = (REPO_ROOT / CONFIGURE_LOGGING_SOURCE).read_text(encoding="utf-8")
    body = text.split("def configure_logging(", 1)
    assert len(body) == 2, (
        f"{CONFIGURE_LOGGING_SOURCE} no longer defines configure_logging"
    )
    assert 'os.getenv("LOG_LEVEL"' in body[1].split("\ndef ", 1)[0]


@pytest.mark.parametrize("label", sorted(NEGATIVE_SOURCES))
def test_function_code_does_not_override_the_level(label: str) -> None:
    findings = _level_overrides(NEGATIVE_SOURCES[label])
    assert not findings, (
        f"{label} fixes its log level in code or writes with print(), so LOG_LEVEL "
        "cannot govern it: " + "; ".join(findings)
    )


def test_every_function_is_classified() -> None:
    """Closure: a function the classifier cannot place would silently drop out of
    the code checks, so each one must be Python, non-Python or external."""
    unknown = sorted(
        f"{template}#{name}"
        for (template, name), (kind, _sources) in CLASSIFIED.items()
        if kind == "unknown"
    )
    assert not unknown, (
        f"functions whose code this module cannot locate or whose recipe it does not "
        f"know: {unknown}. Teach _classify about them rather than letting them pass."
    )


def _python_image_floor() -> int:
    """Python-recipe image functions in the universe, counted through the image
    inventory's own reader rather than through :func:`_classify`."""
    return sum(
        1
        for template in UNIVERSE
        for record in image_inventory.functions_in(
            template, image_inventory.load_template(template, REPO_ROOT)
        )
        if record.packaging == "image" and record.recipe in PYTHON_RECIPES
    )


def test_the_code_checks_see_code() -> None:
    """Non-vacuity: an empty parametrisation collects as nothing, not as a failure.

    Every python-recipe image function in the templates is a unit, so the unit
    count may not fall below the inventory's count of them; and that count must
    itself be more than one, or the image route is what has gone blind.
    """
    floor = _python_image_floor()
    assert floor > 1, (
        f"the image inventory finds {floor} python-recipe image functions in "
        f"{UNIVERSE}; the image route is reading nothing"
    )
    assert len(PYTHON_UNITS) >= floor, (
        f"{len(PYTHON_UNITS)} Python units but {floor} python-recipe image functions; "
        "some image functions are not being read"
    )
    assert all(unit for _t, _n, unit in PYTHON_UNITS)
    assert any(label.endswith(".py") for label in NEGATIVE_SOURCES)
    bootstrap = [label for label, _ in _bootstrap_sources()]
    assert len(bootstrap) == 2 and all(b in NEGATIVE_SOURCES for b in bootstrap), (
        f"the bootstrap's inlined modules {bootstrap} are not in the code checks"
    )
    assert any(unit == _bootstrap_sources() for _t, _n, unit in PYTHON_UNITS), (
        "no ImageBootstrapFunction was mapped to its library modules"
    )


@pytest.mark.parametrize(
    "source,expected",
    [
        (
            "import logging\nlogger = logging.getLogger()\nlogger.setLevel(logging.INFO)\n",
            1,
        ),
        ("import logging\nlogging.getLogger().setLevel('INFO')\n", 1),
        ("import logging\nlogging.getLogger(__name__).setLevel(logging.DEBUG)\n", 1),
        (
            "from aws_lambda_powertools import Logger\nlogger = Logger(level='INFO')\n",
            1,
        ),
        ("import logging\nlogging.basicConfig(level=logging.INFO)\n", 1),
        ("print('hello')\n", 1),
        (
            "import logging, os\nlogger = logging.getLogger()\n"
            "logger.setLevel(os.environ.get('LOG_LEVEL', 'INFO'))\n",
            0,
        ),
        (
            "import logging\nlogging.getLogger('botocore').setLevel(logging.WARNING)\n",
            0,
        ),
    ],
)
def test_the_override_detector(source: str, expected: int) -> None:
    """The detector itself, on the shapes it must and must not report."""
    assert len(_level_overrides(source)) == expected
