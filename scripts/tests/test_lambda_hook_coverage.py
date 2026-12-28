# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every model setting and every model client is accounted for in LambdaHook terms.

Issue #2603. In a deployment that denies direct Bedrock calls, every model call
has to reach a LambdaHook, and one that does not fails at run time. The inventory
of what can and cannot is ``idp_common.config.lambda_hook_coverage``; three
checks hold it to the tree, and neither of the first two alone proves every call
is covered:

1. **Settings.** Walk ``IDPConfig`` and collect every field named ``model``,
   ``model_id``, ``*_model`` or ``*_model_id``. Each one must be in exactly one of
   ``HOOKABLE_SETTINGS`` and ``UNCOVERED_MODEL_SETTINGS`` -- a field in neither is
   unaccounted and fails -- and a hookable one must name a hook field that exists.
2. **Call sites.** Scan the deployed trees and the CLI for the places that build a
   model client (``BedrockClient(``, ``BedrockModel(``, ``LambdaHookModel(``,
   ``create_strands_bedrock_model(``, and ``.client(`` on ``bedrock-runtime``,
   ``bedrock-agent-runtime``, ``sagemaker-runtime`` or
   ``bedrock-data-automation-runtime``). Each (module, enclosing
   function, what is built) must be in ``MODEL_CLIENT_SITES`` with its count, and
   each inventory entry must still be found, so the inventory is a closed set in
   both directions.
3. **The guide.** ``docs/lambda-hook-inference.md``'s Supported Steps tables list
   exactly the hookable settings, each with its hook field, and the hookable
   features; its "cannot use a hook yet" table lists exactly the uncovered
   settings and features, with the issue each one waits for.

What this does not establish, so a green run is not over-read:

* A model call made through an already-built client (``bedrock.invoke_model`` on
  the shared ``default_client``, the most common shape) is not a construction
  site. Such a call is accounted for by the setting it reads, which check 1
  covers; a call reading a model id from somewhere other than ``IDPConfig`` (an
  environment variable, a request) is visible to neither check.
* The bedrock-mantle route (``idp_common.bedrock.openai_responses``, GPT-5.x
  only) is a signed HTTP request rather than a boto3 client, so neither the scan
  nor the runtime trap sees it. ``LambdaHook`` never reaches it.
* The service name is read only as a string literal (positional, or
  ``service_name=``). A client built from a variable, a ``getattr``, or a helper
  that wraps ``boto3.client`` is not seen.
* Whether a hookable setting's call really reaches the hook is not checked here.
  ``lib/idp_common_pkg/tests/unit/test_lambda_hook_zero_direct_calls.py`` drives
  one call per hookable setting through a runtime client that fails on use.
"""

from __future__ import annotations

import ast
import re
import typing
from collections import Counter

import gate_premises
import pytest
from pydantic import BaseModel

from idp_common.config import lambda_hook_coverage as coverage
from idp_common.config.models import IDPConfig

REPO_ROOT = gate_premises.REPO_ROOT

MODEL_FIELD_NAME = re.compile(r"^(model|model_id|.+_model|.+_model_id)$")

#: The trees issue #2603 names, plus the other first-party libraries and the
#: feature-platform extensions, so a client built there is not invisible.
SCANNED_PATHSPECS = (
    "lib/*.py",
    "src/lambda/*.py",
    "nested/*/src/*.py",
    "patterns/*/src/*.py",
    "feature-platform/*.py",
)

#: ``LambdaHookModel`` is the Strands provider that sends an agent's turns to a
#: hook (#2610); a new agent built on it is a model client like the others.
CONSTRUCTORS = frozenset(
    {
        "BedrockClient",
        "BedrockModel",
        "LambdaHookModel",
        "create_strands_bedrock_model",
    }
)
#: The three runtime services #2603 names, plus Bedrock Data Automation's, which
#: also runs models on the document.
RUNTIME_SERVICES = frozenset(
    {
        "bedrock-runtime",
        "bedrock-agent-runtime",
        "sagemaker-runtime",
        "bedrock-data-automation-runtime",
    }
)

GUIDE = REPO_ROOT / "docs" / "lambda-hook-inference.md"


# ---------------------------------------------------------------------------
# 1. Settings
# ---------------------------------------------------------------------------


def _models_in(annotation: typing.Any) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [m for arg in typing.get_args(annotation) for m in _models_in(arg)]


def _fields(root: type[BaseModel]) -> dict[str, type[BaseModel]]:
    """Every field path under ``root``, mapped to the model class that holds it."""
    found: dict[str, type[BaseModel]] = {}

    def walk(cls: type[BaseModel], prefix: str, seen: frozenset[type]) -> None:
        for name, field in cls.model_fields.items():
            path = f"{prefix}{name}"
            found[path] = cls
            for sub in _models_in(field.annotation):
                if sub not in seen:
                    walk(sub, f"{path}.", seen | {sub})

    walk(root, "", frozenset({root}))
    return found


def model_setting_paths(root: type[BaseModel] = IDPConfig) -> set[str]:
    return {p for p in _fields(root) if MODEL_FIELD_NAME.match(p.rsplit(".", 1)[-1])}


def unaccounted_settings(paths: set[str]) -> list[str]:
    known = set(coverage.HOOKABLE_SETTINGS) | set(coverage.UNCOVERED_MODEL_SETTINGS)
    return sorted(paths - known)


@pytest.mark.unit
def test_the_walk_finds_the_settings_it_is_meant_to():
    paths = model_setting_paths()
    # One of each name shape, so a walk that stops descending fails here.
    for path in (
        "extraction.model",
        "ocr.model_id",
        "extraction.confidence.escalation_model",
        "discovery.multi_document.embedding_model_id",
        "classification.split_then_classify.section_classification.llm.model",
    ):
        assert path in paths


@pytest.mark.unit
def test_every_model_setting_is_hookable_or_listed_with_a_reason():
    unaccounted = unaccounted_settings(model_setting_paths())
    assert not unaccounted, (
        "These IDPConfig fields name a model and are in neither HOOKABLE_SETTINGS "
        "nor UNCOVERED_MODEL_SETTINGS in "
        "lib/idp_common_pkg/idp_common/config/lambda_hook_coverage.py. Give each a "
        "model_lambda_hook_arn the call reads and list it as hookable, or list it "
        f"as uncovered with its reason: {unaccounted}"
    )


@pytest.mark.unit
def test_no_listed_setting_is_stale_or_listed_twice():
    paths = model_setting_paths()
    hookable, uncovered = (
        set(coverage.HOOKABLE_SETTINGS),
        set(coverage.UNCOVERED_MODEL_SETTINGS),
    )
    assert not hookable & uncovered, sorted(hookable & uncovered)
    stale = sorted((hookable | uncovered) - paths)
    assert not stale, f"listed but not a model field of IDPConfig: {stale}"


@pytest.mark.unit
def test_each_hookable_setting_names_a_hook_field_that_exists():
    fields = _fields(IDPConfig)
    wrong = []
    for path, setting in coverage.HOOKABLE_SETTINGS.items():
        assert setting.path == path
        if not setting.hook_field.endswith(".model_lambda_hook_arn") and (
            setting.hook_field != "model_lambda_hook_arn"
        ):
            wrong.append(f"{path}: {setting.hook_field} is not a hook ARN field")
        elif setting.hook_field not in fields:
            wrong.append(f"{path}: {setting.hook_field} is not an IDPConfig field")
        if not setting.contexts:
            wrong.append(f"{path}: no hook context")
        for condition in setting.not_hookable_when:
            if condition.setting not in fields:
                wrong.append(f"{path}: condition on unknown {condition.setting}")
    assert not wrong, wrong


@pytest.mark.unit
def test_each_uncovered_entry_has_its_own_reason():
    entries = [
        *coverage.UNCOVERED_MODEL_SETTINGS.values(),
        *coverage.UNCOVERED_MODEL_FEATURES.values(),
    ]
    for entry in entries:
        reason = getattr(entry, "reason", None) or getattr(entry, "detail", "")
        assert len(reason.split()) >= 5, entry
        assert entry.issue is None or entry.issue > 0, entry


@pytest.mark.unit
def test_the_settings_check_fails_on_an_unlisted_model_field():
    """The check is not vacuous: a new model field in neither list is reported."""

    class Probe(BaseModel):
        model: str = ""
        review_model_id: str = ""

    class Root(IDPConfig):
        probe_step: Probe = Probe()

    assert unaccounted_settings(model_setting_paths(Root)) == [
        "probe_step.model",
        "probe_step.review_model_id",
    ]


# ---------------------------------------------------------------------------
# 1b. Class-schema keys that name a model
# ---------------------------------------------------------------------------


def schema_model_keys(module: typing.Any = None) -> set[str]:
    """Every ``x-aws-idp-*`` key constant whose name says "model"."""
    if module is None:
        from idp_common.config import schema_constants as module
    return {
        value
        for name, value in vars(module).items()
        if name.isupper()
        and isinstance(value, str)
        and value.startswith("x-aws-idp-")
        and "model" in value
    }


#: Where the configuration validator names the class-schema model slots that sit
#: inside another key's object, as ``f"{X_AWS_IDP_...}.model"``.
MODEL_SLOT_VALIDATOR = REPO_ROOT / "lib/idp_common_pkg/idp_common/config/merge_utils.py"


def nested_schema_model_slots() -> set[str]:
    """``<key>.model`` for each object key whose ``model`` member the configuration
    validator checks as a model id: the slots the constant scan cannot see."""
    from idp_common.config import schema_constants

    names = re.findall(
        r"\{(X_AWS_IDP_[A-Z_]+)\}\.model\b",
        MODEL_SLOT_VALIDATOR.read_text(encoding="utf-8"),
    )
    return {f"{getattr(schema_constants, name)}.model" for name in names} | (
        method_config_model_slots()
    )


def method_config_model_slots() -> set[str]:
    """``x-aws-idp-evaluation-method-config.<p>`` for each model parameter of the
    comparators IDP registers with Stickler.

    The mapper forwards a field's method config to its comparator's constructor
    verbatim, so every constructor parameter named like a model setting is a
    class-schema slot that names a model (``model`` on the LLM judge, ``model_id``
    on the SEMANTIC comparator), whether or not the configuration validator
    checks it.
    """
    import inspect

    from idp_common.config.schema_constants import X_AWS_IDP_EVALUATION_METHOD_CONFIG
    from idp_common.evaluation.stickler_backend import comparators

    slots = set()
    for comparator in (comparators.LLMComparator, comparators.IDPSemanticComparator):
        for name in inspect.signature(comparator.__init__).parameters:
            if MODEL_FIELD_NAME.match(name):
                slots.add(f"{X_AWS_IDP_EVALUATION_METHOD_CONFIG}.{name}")
    return slots


def unaccounted_schema_keys(keys: set[str]) -> list[str]:
    known = set(coverage.HOOKABLE_SCHEMA_KEYS) | set(
        coverage.SCHEMA_KEYS_NOT_A_MODEL_CALL
    )
    return sorted(keys - known)


@pytest.mark.unit
def test_every_schema_model_key_is_hookable_or_names_no_model_call():
    """IDPConfig.classes holds plain dicts, which the settings walk cannot enter,
    so the per-class model keys are read from their constants instead."""
    keys = schema_model_keys() | nested_schema_model_slots()
    assert "x-aws-idp-extraction-model" in keys
    assert "x-aws-idp-evaluation-method-config.model" in keys
    assert "x-aws-idp-evaluation-method-config.model_id" in keys
    assert not unaccounted_schema_keys(keys), unaccounted_schema_keys(keys)
    listed = set(coverage.HOOKABLE_SCHEMA_KEYS) | set(
        coverage.SCHEMA_KEYS_NOT_A_MODEL_CALL
    )
    assert not set(coverage.HOOKABLE_SCHEMA_KEYS) & set(
        coverage.SCHEMA_KEYS_NOT_A_MODEL_CALL
    )
    assert sorted(listed - keys) == [], "listed but no such schema constant"
    for key, entry in coverage.HOOKABLE_SCHEMA_KEYS.items():
        assert entry.key == key
        assert entry.overrides in coverage.HOOKABLE_SETTINGS, entry


@pytest.mark.unit
def test_the_schema_key_check_fails_on_an_unlisted_key():
    import types

    probe = types.SimpleNamespace(
        X_AWS_IDP_SUMMARY_MODEL="x-aws-idp-summary-model",
        X_AWS_IDP_EXTRACTION_MODEL="x-aws-idp-extraction-model",
    )
    assert unaccounted_schema_keys(schema_model_keys(probe)) == [
        "x-aws-idp-summary-model"
    ]


# ---------------------------------------------------------------------------
# 2. Call sites
# ---------------------------------------------------------------------------


def _is_test_file(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return "tests" in parts or name.startswith("test_") or name == "conftest.py"


def scanned_files() -> list[str]:
    return [
        p
        # Untracked files too: a site written but not yet committed is still one.
        for p in gate_premises.tracked_files(*SCANNED_PATHSPECS, include_untracked=True)
        if not _is_test_file(p)
    ]


def _literal_service(call: ast.Call) -> str | None:
    if call.args and isinstance(call.args[0], ast.Constant):
        value = call.args[0].value
        return value if isinstance(value, str) else None
    for keyword in call.keywords:
        if keyword.arg == "service_name" and isinstance(keyword.value, ast.Constant):
            value = keyword.value.value
            return value if isinstance(value, str) else None
    return None


def client_sites(path: str, source: str) -> Counter[tuple[str, str, str]]:
    """(path, enclosing qualname, what is built) for each model-client build."""
    found: Counter[tuple[str, str, str]] = Counter()
    scope: list[str] = []

    class Visitor(ast.NodeVisitor):
        def _scoped(self, node: ast.AST, name: str) -> None:
            scope.append(name)
            self.generic_visit(node)
            scope.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._scoped(node, node.name)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._scoped(node, node.name)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self._scoped(node, node.name)

        def visit_Call(self, node: ast.Call) -> None:
            func = node.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else None
            )
            built = None
            if name in CONSTRUCTORS:
                built = name
            elif name == "client" and _literal_service(node) in RUNTIME_SERVICES:
                built = f"client:{_literal_service(node)}"
            if built:
                found[(path, ".".join(scope) or "<module>", built)] += 1
            self.generic_visit(node)

    Visitor().visit(ast.parse(source, filename=path))
    return found


def all_client_sites() -> Counter[tuple[str, str, str]]:
    found: Counter[tuple[str, str, str]] = Counter()
    for path in scanned_files():
        found += client_sites(path, (REPO_ROOT / path).read_text(encoding="utf-8"))
    return found


def inventory_sites() -> Counter[tuple[str, str, str]]:
    found: Counter[tuple[str, str, str]] = Counter()
    for site in coverage.MODEL_CLIENT_SITES:
        key = (site.path, site.qualname, site.builds)
        assert key not in found, f"listed twice: {key}"
        found[key] = site.count
    return found


def unaccounted_sites(
    found: Counter[tuple[str, str, str]], listed: Counter[tuple[str, str, str]]
) -> list[str]:
    return sorted(
        f"{path}::{qualname} builds {built} x{count} (inventory: {listed.get(k, 0)})"
        for k, count in found.items()
        for path, qualname, built in [k]
        if listed.get(k) != count
    )


@pytest.mark.unit
def test_the_scan_reads_files_and_finds_the_shared_client():
    files = scanned_files()
    assert "lib/idp_common_pkg/idp_common/bedrock/client.py" in files
    assert (
        "lib/idp_common_pkg/idp_common/bedrock/client.py",
        "<module>",
        "BedrockClient",
    ) in all_client_sites()


@pytest.mark.unit
def test_every_model_client_site_is_in_the_inventory():
    unaccounted = unaccounted_sites(all_client_sites(), inventory_sites())
    assert not unaccounted, (
        "These places build a model client and are not in MODEL_CLIENT_SITES (or "
        "are, with another count) in "
        "lib/idp_common_pkg/idp_common/config/lambda_hook_coverage.py. Add each "
        "with the settings or features its calls serve, and say in "
        f"HOOKABLE_SETTINGS or the uncovered lists whether they reach the hook: "
        f"{unaccounted}"
    )


@pytest.mark.unit
def test_no_inventory_site_is_stale():
    found = all_client_sites()
    stale = sorted(
        f"{k[0]}::{k[1]} builds {k[2]}" for k in inventory_sites() if k not in found
    )
    assert not stale, f"listed in MODEL_CLIENT_SITES but not found: {stale}"


@pytest.mark.unit
def test_every_site_serves_known_entries():
    known = (
        set(coverage.HOOKABLE_SETTINGS)
        | set(coverage.UNCOVERED_MODEL_SETTINGS)
        | set(coverage.HOOKABLE_FEATURES)
        | set(coverage.UNCOVERED_MODEL_FEATURES)
    )
    wrong = []
    for site in coverage.MODEL_CLIENT_SITES:
        if not site.serves:
            wrong.append(f"{site.path}::{site.qualname} serves nothing")
        for key in site.serves:
            if key not in known and not key.startswith("route:"):
                wrong.append(f"{site.path}::{site.qualname} serves unknown {key}")
    assert not wrong, wrong


@pytest.mark.unit
def test_every_feature_is_served_by_a_site_or_has_none_to_scan():
    served = {k for s in coverage.MODEL_CLIENT_SITES for k in s.serves}
    features = set(coverage.HOOKABLE_FEATURES) | set(coverage.UNCOVERED_MODEL_FEATURES)
    # The synthetic test-set generator builds its clients inside seed_data, a
    # third-party distribution only the generator's container installs, so no
    # tracked file builds them. It is the only feature with no site, and it must
    # stay unserved: a site naming it would make this line wrong.
    assert sorted(features - served) == ["synthetic_test_set"]


_PROBE_SOURCE = """
import boto3
from idp_common.bedrock.client import BedrockClient

def new_feature():
    client = BedrockClient()
    runtime = boto3.client("bedrock-runtime")
    return client, runtime

class Thing:
    def build(self):
        return boto3.client(service_name="sagemaker-runtime")

boto3.client("s3")
"""


@pytest.mark.unit
def test_the_site_check_fails_on_an_unlisted_call_site():
    """The check is not vacuous: a new construction site is reported, by shape."""
    found = client_sites("lib/probe.py", _PROBE_SOURCE)
    assert set(found) == {
        ("lib/probe.py", "new_feature", "BedrockClient"),
        ("lib/probe.py", "new_feature", "client:bedrock-runtime"),
        ("lib/probe.py", "Thing.build", "client:sagemaker-runtime"),
    }
    assert len(unaccounted_sites(found, inventory_sites())) == 3


# ---------------------------------------------------------------------------
# 3. The guide
# ---------------------------------------------------------------------------


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    following = re.search(r"^#{1,3} ", text[start + len(heading) :], re.M)
    end = start + len(heading) + following.start() if following else len(text)
    return text[start:end]


def _table_rows(section: str) -> list[list[str]]:
    """The body rows of every table in ``section``; each header row is dropped."""
    rows: list[list[str]] = []
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        if set(line.strip()) <= set("|- "):
            rows.pop()  # the line above a separator is its table's header
            continue
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def _ticked(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def _supported_steps() -> str:
    text = GUIDE.read_text(encoding="utf-8")
    supported = _section(text, "## Supported Steps")
    # Stop at the first sub-heading: the two tables come before it.
    return supported.split("\n### ", 1)[0]


def _cannot_yet() -> str:
    return _section(
        GUIDE.read_text(encoding="utf-8"), "### Model calls that cannot use a hook yet"
    )


@pytest.mark.unit
def test_the_guide_lists_every_hookable_setting_with_its_hook_field():
    listed: dict[str, str] = {}
    features: list[str] = []
    schema_keys: dict[str, tuple[str, str]] = {}
    for row in _table_rows(_supported_steps()):
        if len(row) == 3:
            (key,) = _ticked(row[0])
            (overrides,) = _ticked(row[1])
            (hook,) = _ticked(row[2])
            schema_keys[key] = (overrides, hook)
        elif len(row) == 4:
            (path,) = _ticked(row[1])
            (hook,) = _ticked(row[2])
            assert path not in listed, f"{path} listed twice"
            listed[path] = hook
        elif len(row) == 2:
            features.append(row[0])
    expected = {p: s.hook_field for p, s in coverage.HOOKABLE_SETTINGS.items()}
    assert listed == expected
    assert sorted(features) == sorted(
        f.name for f in coverage.HOOKABLE_FEATURES.values()
    )
    assert schema_keys == {
        k: (e.overrides, coverage.HOOKABLE_SETTINGS[e.overrides].hook_field)
        for k, e in coverage.HOOKABLE_SCHEMA_KEYS.items()
    }


@pytest.mark.unit
def test_the_guide_lists_every_call_that_cannot_use_a_hook():
    settings: dict[str, str] = {}
    features: dict[str, str] = {}
    for row in _table_rows(_cannot_yet()):
        assert len(row) == 3, row
        first, _why, issue = row
        ticked = _ticked(first)
        if ticked and first == f"`{ticked[0]}`":
            settings[ticked[0]] = issue
        else:
            features[first] = issue

    def issue_cell(issue: int | None) -> str:
        return "—" if issue is None else f"#{issue}"

    def cited(cell: str) -> str:
        found = re.findall(r"#(\d+)", cell)
        return f"#{found[0]}" if found else cell

    assert {k: cited(v) for k, v in settings.items()} == {
        p: issue_cell(s.issue) for p, s in coverage.UNCOVERED_MODEL_SETTINGS.items()
    }
    assert {k: cited(v) for k, v in features.items()} == {
        f.name: issue_cell(f.issue) for f in coverage.UNCOVERED_MODEL_FEATURES.values()
    }


@pytest.mark.unit
def test_the_guide_check_reads_the_tables_it_compares():
    """A table the parser cannot see would compare two empty sets and pass."""
    assert len(_table_rows(_supported_steps())) == len(
        coverage.HOOKABLE_SETTINGS
    ) + len(coverage.HOOKABLE_FEATURES) + len(coverage.HOOKABLE_SCHEMA_KEYS)
    assert len(_table_rows(_cannot_yet())) == len(
        coverage.UNCOVERED_MODEL_SETTINGS
    ) + len(coverage.UNCOVERED_MODEL_FEATURES)


@pytest.mark.unit
def test_the_inventory_is_json_serialisable():
    import json

    data = coverage.coverage_as_dict()
    assert set(json.loads(json.dumps(data))) == {
        "hookable_settings",
        "uncovered_model_settings",
        "hookable_schema_keys",
        "schema_keys_not_a_model_call",
        "hookable_features",
        "uncovered_model_features",
        "model_client_sites",
    }
