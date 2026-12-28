# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""No code fallback names a geographic inference profile.

A stored configuration naming a ``us.`` profile is rewritten for the stack's own
geography at deploy time by the ``update_configuration`` function. Nothing rewrites
a model written in code, so a ``us.`` fallback cannot be invoked from an EU or
Canada stack, on the path that runs because configuration was empty or could not
be read. A fallback names its US model through
:func:`idp_common.regional_models.regional_default` instead, or a ``global.``
profile.

What is read, and what is not:

- Every tracked ``.py`` file under ``lib/``, ``src/lambda/``, ``nested/*/src/``,
  ``patterns/*/src/`` and ``feature-platform/``, except test modules: a path with a
  ``tests`` component, or a file named ``test_*.py``, ``*_test.py`` or
  ``conftest.py``. A fixture naming a ``us.`` id is input to a test, not a model
  the code calls. The vendored ``pii-anonymizer`` tree is read too and holds no
  finding; it cannot be edited here, so a re-sync that brought one would be
  answered in the hook that configures it.
- A feature that cannot import ``idp_common`` keeps its own copy of the rows it
  needs, and ``FEATURE_COPIES`` below holds each copy equal to
  :data:`~idp_common.regional_models.REGIONAL_DEFAULT_MODELS`.
- Under ``idp_common/agents/`` every model literal is refused, because there the
  configured model comes from configuration and every literal is a fallback.
- Elsewhere a literal is refused in the four positions a fallback takes: a
  parameter default, an operand of ``or`` after the first, the default argument
  of ``.get()``/``getenv()``/``getattr()``, and a ``return`` value. A literal in a
  dict, set, list or tuple display is a table row (the swap tables, capability
  sets, pricing names), and a ``Field(default=...)`` is the shipped configuration
  value the swap rewrites.
- Only strings without whitespace: prose citing an example id is not a model the
  code calls.

What this does **not** catch, measured against synthetic spellings: a module or
class constant read through a fallback position (names are not resolved, so
``return DEFAULT_X`` passes whatever ``DEFAULT_X`` holds); a conditional
expression or an ``if not m: m = ...`` assignment outside a ``return``;
``setdefault``/``pop``/``next`` defaults; dataclass and class-attribute defaults;
a lambda body; a ``model_id=`` keyword argument; a ``us-gov.`` prefix; and
run-time concatenation. None of those shapes holds a geographic literal in scope
today. ``DEFAULT_CLASSIFICATION_MODEL`` in ``config/models.py`` is a US id because
it must equal the shipped classification default; the one place it is substituted
at run time, a cleared call's model, goes through :func:`regional_default`
(``tests/unit/config/test_classification_default_region.py``).
"""

from __future__ import annotations

import ast
import functools
import re
import subprocess
from pathlib import Path

import pytest

from idp_common import regional_models
from idp_common.discovery import regional_defaults
from tests.unit._source_scan import may_name

_REPO = Path(__file__).resolve().parents[4]

#: Unanchored, so an inference-profile ARN carrying the ID is found too, and
#: ``[``/``]`` are allowed for a ``[1m]`` context suffix.
_GEOGRAPHIC_MODEL_LITERAL = re.compile(
    r"(?<![\w-])(us|eu|apac|ca|jp|au)\.[a-z]+\.[\w.:\[\]-]+"
)

_ROOTS = ("lib", "src/lambda", "nested", "patterns", "feature-platform")
_AGENTS = "lib/idp_common_pkg/idp_common/agents/"
_GET_NAMES = {"get", "getenv", "getattr"}


def _is_test_module(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (
        "tests" in parts[:-1]
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def _in_scope(path: str) -> bool:
    if not path.endswith(".py") or _is_test_module(path):
        return False
    parts = path.split("/")
    if parts[0] in ("lib", "feature-platform") or parts[:2] == ["src", "lambda"]:
        return True
    return parts[0] in ("nested", "patterns") and len(parts) > 2 and parts[2] == "src"


@functools.cache
def _modules() -> tuple[str, ...]:
    tracked = subprocess.run(
        ["git", "ls-files", *_ROOTS],
        cwd=_REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return tuple(sorted(p for p in tracked if _in_scope(p)))


def _is_model_literal(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and not re.search(r"\s", node.value)
        and bool(_GEOGRAPHIC_MODEL_LITERAL.search(node.value))
    )


def _call_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _fallback_positions(tree: ast.AST):
    """Every expression in a position a fallback takes."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield from node.args.defaults
            yield from (d for d in node.args.kw_defaults if d is not None)
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            yield from node.values[1:]
        elif isinstance(node, ast.Call) and _call_name(node) in _GET_NAMES:
            if len(node.args) >= (3 if _call_name(node) == "getattr" else 2):
                yield node.args[-1]
            yield from (k.value for k in node.keywords if k.arg == "default")
        elif isinstance(node, ast.Return) and node.value is not None:
            yield node.value


#: Calls whose argument is a model the call translates, not the fallback itself.
_TRANSLATORS = {"regional_default"}


def _walk_values(expr: ast.AST):
    """``ast.walk`` over the values ``expr`` can evaluate to.

    A comparison evaluates to a bool, so a literal inside one (``"us.x" in id``)
    is a test of a model id, not a model; a translator's argument is translated.
    """
    yield expr
    if isinstance(expr, ast.Compare):
        return
    if isinstance(expr, ast.Call) and _call_name(expr) in _TRANSLATORS:
        return
    for child in ast.iter_child_nodes(expr):
        yield from _walk_values(child)


def _findings(path: str, source: str) -> list[str]:
    # Every file is parsed, unlike the two call scans below: what this reads is the
    # value of a string constant, and ``"us." "anthropic.x"`` or an escape parses to
    # a model id that the text does not contain, so no text check is sound here.
    tree = ast.parse(source)
    if path.startswith(_AGENTS):
        nodes = [n for n in ast.walk(tree) if _is_model_literal(n)]
    else:
        nodes = [
            n
            for expr in _fallback_positions(tree)
            for n in _walk_values(expr)
            if _is_model_literal(n)
        ]
    return sorted({f"{path}:{n.lineno}: {n.value}" for n in nodes})  # type: ignore[attr-defined]


@pytest.mark.unit
def test_the_scan_reads_every_root():
    modules = _modules()
    for root in ("lib/idp_common_pkg/", "lib/idp_sdk/", "src/lambda/", _AGENTS):
        assert any(m.startswith(root) for m in modules), root
    assert any(m.startswith("nested/") for m in modules)
    assert any(m.startswith("patterns/") for m in modules)
    for path in FEATURE_COPIES:
        assert path in modules, path


@pytest.mark.unit
def test_no_code_fallback_names_a_geographic_profile():
    found = [
        finding
        for path in _modules()
        for finding in _findings(path, (_REPO / path).read_text(encoding="utf-8"))
    ]
    assert not found, found


_US = "us.anthropic.claude-sonnet-4-6"


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        f"def f(model='{_US}'): ...",
        f"def f(*, model='{_US}'): ...",
        f"m = cfg or '{_US}'",
        f"m = a or b or '{_US}'",
        f"m = cfg.get('model_id', '{_US}')",
        f"m = os.environ.get('MODEL', default='{_US}')",
        f"m = os.getenv('MODEL', '{_US}')",
        f"m = getattr(cfg, 'model', '{_US}')",
        f"def f():\n    return '{_US}'",
        f"def f():\n    return '{_US}' if eu else 'x'",
        f"m = cfg or 'arn:aws:bedrock:us-east-1:1:inference-profile/{_US}'",
    ],
)
def test_each_fallback_position_is_read(source):
    """The scan is only as good as its positions; each must fire on its own."""
    assert _findings("lib/x/y.py", source), source


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        f"TABLE = {{'{_US}': 'eu.anthropic.claude-sonnet-4-6'}}",
        f"model: str = Field(default='{_US}')",
        "m = cfg or 'global.anthropic.claude-sonnet-4-6'",
        "m = cfg or 'anthropic.claude-sonnet-4-6'",
        f"def f():\n    '''For example {_US} is a model.'''",
        f"ok = 'anthropic.claude' in m or '{_US}' in m",
        f"def f():\n    return m == '{_US}'",
        f"m = cfg or regional_default('{_US}', region)",
    ],
)
def test_what_is_not_a_fallback_is_not_reported(source):
    assert not _findings("lib/x/y.py", source), source


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["us", "eu", "apac", "ca", "jp", "au"])
def test_every_geographic_prefix_is_read(prefix):
    assert _findings("lib/x/y.py", f"m = cfg or '{prefix}.amazon.nova-pro-v1:0'")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("lib/idp_common_pkg/idp_common/testset_scope.py", True),
        ("lib/idp_common_pkg/idp_common/x/contest.py", True),
        ("src/lambda/update_configuration/test_eu_region.py", False),
        ("lib/idp_common_pkg/tests/unit/helpers.py", False),
        ("lib/idp_sdk/idp_sdk/conftest.py", False),
        ("nested/api-resolvers/src/lambda/x/index.py", True),
        ("nested/api-resolvers/template_helpers.py", False),
        ("feature-platform/pii-anonymizer/hook/handler.py", True),
        ("feature-platform/pii-anonymizer/hook/tests/test_handler.py", False),
    ],
)
def test_only_test_modules_are_left_out(path, expected):
    assert _in_scope(path) is expected


@pytest.mark.unit
def test_every_agent_literal_is_read():
    """Under agents/ a literal outside any fallback position is still refused."""
    source = f"MODELS = ['{_US}']"
    assert _findings(_AGENTS + "x.py", source)
    assert not _findings("lib/x/y.py", source)


def _resolve(arg: ast.expr) -> str | None:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    name = getattr(arg, "id", None) or getattr(arg, "attr", None)
    for module in (regional_models, regional_defaults):
        value = getattr(module, name or "", None)
        if isinstance(value, str):
            return value
    return None


def _translation_calls(path: str, source: str) -> list[tuple[str, str | None]]:
    # A call names the function, so a file that does not cannot hold one.
    if not may_name(source, ("regional_default",)):
        return []
    return [
        (f"{path}:{node.lineno}", _resolve(node.args[0]))
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and _call_name(node) == "regional_default"
        and node.args
    ]


def _unregistered(calls):
    return [c for c in calls if c[1] not in regional_models.FALLBACK_MODEL_IDS]


@pytest.mark.unit
def test_every_regional_default_call_names_a_registered_fallback():
    """``FALLBACK_MODEL_IDS`` is what the swap-parity test in
    ``src/lambda/update_configuration/test_eu_region.py`` iterates, so an id passed
    to :func:`regional_default` outside it would escape that check."""
    calls = [
        call
        for path in _modules()
        for call in _translation_calls(path, (_REPO / path).read_text(encoding="utf-8"))
    ]
    assert len({site.split(":")[0] for site, _ in calls}) >= 5, calls
    assert not _unregistered(calls), _unregistered(calls)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "registered"),
    [
        ("regional_default(SONNET_4_6_MODEL_ID, r)", True),
        ("regional_default(DEFAULT_EMBEDDING_MODEL_ID, r)", True),
        (f"regional_default('{regional_models.CHAT_MODEL_ID}', r)", True),
        ("regional_default('us.amazon.nova-lite-v1:0', r)", False),
        ("regional_default(model_id, r)", False),
    ],
)
def test_the_registration_check_tells_the_two_apart(source, registered):
    """Without this the check above could go vacuous and stay green."""
    assert (not _unregistered(_translation_calls("x.py", source))) == registered


def _shipped_calls(path: str, source: str) -> list[tuple[str, ast.expr]]:
    # A call names the function, so a file that does not cannot hold one.
    if not may_name(source, ("regional_shipped_model",)):
        return []
    return [
        (f"{path}:{node.lineno}", node.args[0])
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and _call_name(node) == "regional_shipped_model"
        and node.args
    ]


def _refused_shipped(calls):
    """A literal, or a constant outside the registry, passed to
    ``regional_shipped_model``.

    That function exists for a value read from the shipped defaults, which
    ``tests/unit/test_regional_shipped_models.py`` holds to the registry by reading
    the YAML. A model written in code belongs in :func:`regional_default`, where the
    check above sees it; passed here it would escape both.
    """
    return [
        (site, ast.unparse(arg))
        for site, arg in calls
        if isinstance(arg, ast.Constant)
        or (
            _resolve(arg) is not None
            and _resolve(arg) not in regional_models.FALLBACK_MODEL_IDS
        )
    ]


@pytest.mark.unit
def test_no_code_model_is_passed_to_the_shipped_translation():
    calls = [
        call
        for path in _modules()
        for call in _shipped_calls(path, (_REPO / path).read_text(encoding="utf-8"))
    ]
    assert calls, "no regional_shipped_model call found; this test reads nothing"
    assert not _refused_shipped(calls), _refused_shipped(calls)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "refused"),
    [
        ("regional_shipped_model(shipped_model_id, r)", False),
        ("regional_shipped_model(SONNET_4_6_MODEL_ID, r)", False),
        ("regional_shipped_model('us.amazon.nova-lite-v1:0', r)", True),
        (f"regional_shipped_model('{regional_models.CHAT_MODEL_ID}', r)", True),
    ],
)
def test_the_shipped_check_tells_them_apart(source, refused):
    """Without this the check above could go vacuous and stay green."""
    assert bool(_refused_shipped(_shipped_calls("x.py", source))) == refused


@pytest.mark.unit
def test_an_unregistered_constant_is_refused_by_the_shipped_check(monkeypatch):
    monkeypatch.setattr(
        regional_models, "UNREGISTERED_MODEL_ID", "us.amazon.nova-lite-v1:0", False
    )
    calls = _shipped_calls("x.py", "regional_shipped_model(UNREGISTERED_MODEL_ID, r)")
    assert _refused_shipped(calls)


@pytest.mark.unit
def test_discovery_delegates_to_the_shared_translation():
    """A second copy of the table in ``regional_defaults`` would escape the
    swap-parity test, which reads ``regional_models`` only."""
    assert regional_defaults.regional_default is regional_models.regional_default
    assert (
        regional_defaults.DEFAULT_ANALYSIS_MODEL_ID
        == regional_models.SONNET_4_6_MODEL_ID
    )
    assert (
        regional_defaults.DEFAULT_EMBEDDING_MODEL_ID
        == regional_models.EMBEDDING_MODEL_ID
    )


#: Feature handlers that keep their own copy of a model row -> (the constant holding
#: the US model, the constant holding its Region rows). The data generator's API
#: function installs only ``idp_common[core]`` and keeps the row as a copy, and the
#: PII hook deliberately carries no ``idp_common`` dependency
#: (``hook/requirements.txt``).
FEATURE_COPIES = {
    "feature-platform/idp-data-generator/feature-api/handler.py": (
        "_DEFAULT_SUGGEST_MODEL_ID",
        "_REGIONAL_SUGGEST_MODEL_IDS",
    ),
    "feature-platform/pii-anonymizer/hook/handler.py": (
        "_DEFAULT_MODEL_ID",
        "_REGIONAL_DEFAULT_MODEL_IDS",
    ),
}


def _module_constants(path: str) -> dict[str, object]:
    tree = ast.parse((_REPO / path).read_text(encoding="utf-8"))
    return {
        target.id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
        and isinstance(node.value, (ast.Constant, ast.Dict))
    }


def _expected_rows(us_id: str) -> dict[str, str]:
    return {
        prefix: row[us_id]
        for prefix, row in regional_models.REGIONAL_DEFAULT_MODELS.items()
        if us_id in row
    }


@pytest.mark.unit
@pytest.mark.parametrize("path", sorted(FEATURE_COPIES))
def test_each_feature_copy_matches_the_shared_rows(path):
    """A copy is only safe while it says what ``regional_models`` says, which
    ``src/lambda/update_configuration/test_eu_region.py`` holds to the swap."""
    default_name, rows_name = FEATURE_COPIES[path]
    constants = _module_constants(path)
    us_id = constants[default_name]
    assert us_id in regional_models.FALLBACK_MODEL_IDS, us_id
    assert constants[rows_name] == _expected_rows(us_id)
    assert constants[rows_name], "a copy with no rows would translate nothing"
