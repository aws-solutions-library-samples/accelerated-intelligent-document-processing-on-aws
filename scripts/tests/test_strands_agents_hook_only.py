# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every Strands agent is hook-routed or refused under a hook-only profile (#2739).

A hook-only profile (``model_routing.require_lambda_hook``) sends every model call
to a LambdaHook. A Strands agent calls a model only through the model object it is
built with, so the question "can any agent call Bedrock under a hook-only
profile?" comes down to two properties, both checked here:

1. **Where a model is built.** Every construction of a Strands model class
   (anything imported from ``strands.models``, and any class in this tree that
   subclasses one, such as ``LambdaHookModel``) is at one of
   :data:`MODEL_BUILDERS`. Each builder is then driven under a hook-only profile
   by its own probe in :data:`BUILDER_PROBES`, which must refuse before a Bedrock
   model is built or send the turn to the hook. A new ``BedrockModel(...)``
   anywhere else fails here.
2. **Where each agent's model comes from.** Every Strands ``Agent`` construction
   in the tree is found by scanning the source, not listed. Its ``model`` must be
   given, and must trace (through local assignments) to a builder: a call to a
   builder function, or a model built at a builder site. An agent with no model,
   or a model id string, gets Strands' default ``BedrockModel``, which no builder
   built, and fails here; so does a model this scan cannot trace.

What this does not establish, so a green run is not over-read:

* The trace is local to the function that builds the agent. A model passed in as
  a parameter, read from an attribute or returned by a helper that is not a
  builder is reported as untraceable rather than followed, so the honest remedy
  for such a failure is to build the model with a builder.
* Strands' own internals are not scanned: an agent that builds a summarization
  sub-agent with its own default model would not be seen. The summarizing
  manager this tree uses refuses a ``summarization_agent`` and reuses the
  parent's model (``agents/utils/conversation_manager.py``).
* A builder's refusal reads either the active profile or the profile the agent
  was built for; a failed read of the active profile is treated as not hook-only
  by design (``idp_common.config.hook_only``). This test pins the refusal, not
  that reading.
"""

from __future__ import annotations

import ast
import asyncio
from dataclasses import dataclass
from typing import Any, Callable
from unittest.mock import patch

import gate_premises
import pytest

REPO_ROOT = gate_premises.REPO_ROOT

_C = "lib/idp_common_pkg/idp_common"

#: Every place a Strands model is built, keyed by (path, enclosing qualname), with
#: what it does under a hook-only profile. A builder whose qualname is a function
#: that returns the model may be named directly as an agent's model source.
MODEL_BUILDERS: dict[tuple[str, str], str] = {
    (f"{_C}/agents/common/strands_bedrock_model.py", "create_strands_bedrock_model"): (
        "refused while the active profile is hook-only"
    ),
    (f"{_C}/extraction/agentic_idp.py", "_lambda_hook_agent_model"): (
        "a LambdaHookModel: every turn goes to the hook"
    ),
    (f"{_C}/extraction/agentic_idp.py", "structured_output_async"): (
        "the Bedrock route of the agentic agent, refused when its profile is hook-only"
    ),
}

#: The builders that are functions returning the model they build, so an agent may
#: name a call to one as its model. Each is a key of :data:`MODEL_BUILDERS`
#: (``test_every_factory_is_a_builder``).
MODEL_FACTORIES = frozenset(
    {"create_strands_bedrock_model", "_lambda_hook_agent_model"}
)


def _is_test_file(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return "tests" in parts or name.startswith("test_") or name == "conftest.py"


def scanned_files() -> list[str]:
    return [
        p
        for p in gate_premises.tracked_files("*.py", include_untracked=True)
        if not _is_test_file(p) and (REPO_ROOT / p).is_file()
    ]


# ---------------------------------------------------------------------------
# The scan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentSite:
    path: str
    qualname: str
    line: int
    #: The builders the model traces to, or None when it cannot be traced.
    sources: tuple[str, ...] | None
    problem: str = ""


@dataclass
class Module:
    path: str
    tree: ast.Module
    #: Local names bound to strands' Agent class, and to the ``strands`` module.
    agent_names: set[str]
    strands_modules: set[str]
    #: Local names bound to a class from ``strands.models``.
    model_names: set[str]


def _parse(path: str, source: str) -> Module:
    tree = ast.parse(source, filename=path)
    agent_names: set[str] = set()
    strands_modules: set[str] = set()
    model_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mod = node.module
            for alias in node.names:
                local = alias.asname or alias.name
                if mod in ("strands", "strands.agent", "strands.agent.agent") and (
                    alias.name == "Agent"
                ):
                    agent_names.add(local)
                elif mod == "strands.models" or mod.startswith("strands.models."):
                    if alias.name[:1].isupper():
                        model_names.add(local)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "strands" or alias.name.startswith("strands."):
                    strands_modules.add((alias.asname or alias.name).split(".")[0])
    return Module(path, tree, agent_names, strands_modules, model_names)


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _is_agent_class(mod: Module, node: ast.AST, agent_subclasses: set[str]) -> bool:
    name = _dotted(node)
    if name in mod.agent_names or name in agent_subclasses:
        return True
    head, _, tail = name.partition(".")
    return head in mod.strands_modules and tail in ("Agent", "agent.Agent")


def _is_model_class(mod: Module, node: ast.AST, model_subclasses: set[str]) -> bool:
    name = _dotted(node)
    if name in mod.model_names or name in model_subclasses:
        return True
    head, _, tail = name.partition(".")
    return head in mod.strands_modules and tail.startswith("models.")


def _subclasses(modules: list[Module]) -> tuple[set[str], set[str], set[str]]:
    """Names of classes in the tree that subclass a Strands Agent or model.

    Returns (agent subclasses, agent subclasses that define __init__, model
    subclasses). Iterated to a fixed point so a subclass of a subclass counts.
    """
    agents: set[str] = set()
    with_init: set[str] = set()
    models: set[str] = set()
    changed = True
    while changed:
        changed = False
        for mod in modules:
            for node in ast.walk(mod.tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                if node.name not in agents and any(
                    _is_agent_class(mod, b, agents) for b in node.bases
                ):
                    agents.add(node.name)
                    changed = True
                    if any(
                        isinstance(s, ast.FunctionDef) and s.name == "__init__"
                        for s in node.body
                    ):
                        with_init.add(node.name)
                if node.name not in models and any(
                    _is_model_class(mod, b, models) for b in node.bases
                ):
                    models.add(node.name)
                    changed = True
    return agents, with_init, models


def _own_nodes(fn: ast.AST):
    """The nodes of ``fn``'s body, not descending into nested functions or classes."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))


class _Scanner:
    def __init__(self, modules: list[Module]):
        self.modules = modules
        self.agent_subclasses, self.agent_with_init, self.model_subclasses = (
            _subclasses(modules)
        )
        self.agent_sites: list[AgentSite] = []
        #: (path, qualname, line) of every Strands model construction.
        self.model_sites: list[tuple[str, str, int]] = []

    def scan(self) -> "_Scanner":
        for mod in self.modules:
            self._scan_module(mod)
        return self

    def _scan_module(self, mod: Module) -> None:
        scanner = self

        class Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.scope: list[ast.AST] = []
                self.names: list[str] = []

            def _scoped(self, node: Any) -> None:
                self.scope.append(node)
                self.names.append(node.name)
                self.generic_visit(node)
                self.scope.pop()
                self.names.pop()

            visit_FunctionDef = _scoped
            visit_AsyncFunctionDef = _scoped
            visit_ClassDef = _scoped

            def visit_Call(self, node: ast.Call) -> None:
                qualname = ".".join(self.names) or "<module>"
                if _is_model_class(mod, node.func, scanner.model_subclasses):
                    scanner.model_sites.append((mod.path, qualname, node.lineno))
                elif scanner._constructs_agent(mod, node, self.scope):
                    scanner.agent_sites.append(
                        scanner._agent_site(mod, node, self.scope, qualname)
                    )
                self.generic_visit(node)

        Visitor().visit(mod.tree)

    def _constructs_agent(
        self, mod: Module, call: ast.Call, scope: list[ast.AST]
    ) -> bool:
        func = call.func
        name = _dotted(func)
        if name in self.agent_with_init:
            # Checked at its own super().__init__ instead.
            return False
        if _is_agent_class(mod, func, self.agent_subclasses):
            return True
        # super().__init__(...) inside a class that subclasses Agent.
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "__init__"
            and isinstance(func.value, ast.Call)
            and _dotted(func.value.func) == "super"
        ):
            cls = next(
                (s for s in reversed(scope) if isinstance(s, ast.ClassDef)), None
            )
            return cls is not None and cls.name in self.agent_subclasses
        return False

    def _agent_site(
        self, mod: Module, call: ast.Call, scope: list[ast.AST], qualname: str
    ) -> AgentSite:
        fn = next(
            (
                s
                for s in reversed(scope)
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
            ),
            None,
        )
        cls = next((s for s in reversed(scope) if isinstance(s, ast.ClassDef)), None)
        model: ast.AST | None = next(
            (k.value for k in call.keywords if k.arg == "model"), None
        )
        if model is None:
            for k in call.keywords:
                if k.arg is None and isinstance(k.value, ast.Name) and fn is not None:
                    model = _dict_model(fn, k.value.id)
        if model is None:
            return AgentSite(
                mod.path,
                qualname,
                call.lineno,
                None,
                "no model is given, so Strands builds a default BedrockModel",
            )
        try:
            sources = self._trace(mod, model, fn, cls, qualname, depth=0)
        except _Untraceable as e:
            return AgentSite(mod.path, qualname, call.lineno, None, str(e))
        return AgentSite(mod.path, qualname, call.lineno, tuple(sorted(sources)))

    def _trace(
        self,
        mod: Module,
        expr: ast.AST,
        fn: ast.AST | None,
        cls: ast.ClassDef | None,
        qualname: str,
        depth: int,
    ) -> set[str]:
        if depth > 5:
            raise _Untraceable("the model's assignments are too deep to follow")
        if isinstance(expr, ast.Constant):
            raise _Untraceable(
                f"model={expr.value!r}: Strands builds a default BedrockModel for it"
            )
        if isinstance(expr, ast.Call):
            callee = _dotted(expr.func).rsplit(".", 1)[-1]
            if callee in MODEL_FACTORIES:
                return {callee}
            if _is_model_class(mod, expr.func, self.model_subclasses):
                if (mod.path, qualname) in MODEL_BUILDERS:
                    return {qualname}
                raise _Untraceable(
                    f"{callee}(...) is built here, which is not one of MODEL_BUILDERS"
                )
            raise _Untraceable(f"the model comes from {callee}(), not a model builder")
        if isinstance(expr, ast.Name) and fn is not None:
            values = _assigned(fn, expr.id)
            if not values:
                raise _Untraceable(
                    f"'{expr.id}' is not assigned in this function, so where its "
                    "model is built cannot be traced"
                )
            found: set[str] = set()
            for value in values:
                found |= self._trace(mod, value, fn, cls, qualname, depth + 1)
            return found
        if (
            isinstance(expr, ast.Attribute)
            and expr.attr == "model"
            and isinstance(expr.value, ast.Name)
            and cls is not None
            and cls.name in self.agent_subclasses
            and isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and fn.name == "__init__"
            and any(a.arg == expr.value.id for a in fn.args.args)
        ):
            # A wrapper subclass reusing the model of the agent it wraps; that
            # agent's own construction is a site of its own in this scan.
            return {"<the wrapped agent's model>"}
        raise _Untraceable(
            f"model={ast.unparse(expr)} cannot be traced to a model builder"
        )


class _Untraceable(Exception):
    pass


def _assigned(fn: ast.AST, name: str) -> list[ast.AST]:
    values: list[ast.AST] = []
    for node in _own_nodes(fn):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            values.append(node.value)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and node.value is not None
        ):
            values.append(node.value)
    return values


def _dict_model(fn: ast.AST, name: str) -> ast.AST | None:
    """The value given to ``name["model"]``, or to "model" in a dict literal bound to name."""
    for node in _own_nodes(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "model"
                ):
                    return node.value
                if (
                    isinstance(target, ast.Name)
                    and target.id == name
                    and isinstance(node.value, ast.Dict)
                ):
                    for k, v in zip(node.value.keys, node.value.values):
                        if isinstance(k, ast.Constant) and k.value == "model":
                            return v
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and isinstance(node.value, ast.Dict)
        ):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Constant) and k.value == "model":
                    return v
    return None


def scan_sources(sources: dict[str, str]) -> _Scanner:
    return _Scanner([_parse(p, s) for p, s in sources.items()]).scan()


_SCAN: _Scanner | None = None


def tree_scan() -> _Scanner:
    global _SCAN
    if _SCAN is None:
        _SCAN = scan_sources(
            {p: (REPO_ROOT / p).read_text(encoding="utf-8") for p in scanned_files()}
        )
    return _SCAN


def _unbuilt(scan: _Scanner) -> list[str]:
    return sorted(
        f"{p}:{line} ({q})"
        for p, q, line in scan.model_sites
        if (p, q) not in MODEL_BUILDERS
    )


def _untraced(scan: _Scanner) -> list[str]:
    return sorted(
        f"{s.path}:{s.line} ({s.qualname}): {s.problem}"
        for s in scan.agent_sites
        if s.sources is None
    )


# ---------------------------------------------------------------------------
# 1. Where models are built
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_every_strands_model_is_built_at_a_registered_builder():
    unbuilt = _unbuilt(tree_scan())
    assert not unbuilt, (
        "These places build a Strands model outside MODEL_BUILDERS, so nothing "
        "checks what they do under a hook-only profile "
        "(model_routing.require_lambda_hook). Build the model with "
        "create_strands_bedrock_model (refused under a hook-only profile) or on "
        f"the hook (LambdaHookModel): {unbuilt}"
    )


@pytest.mark.unit
def test_no_builder_is_stale():
    found = {(p, q) for p, q, _ in tree_scan().model_sites}
    stale = sorted(f"{p}::{q}" for p, q in MODEL_BUILDERS if (p, q) not in found)
    assert not stale, f"listed in MODEL_BUILDERS but no model is built there: {stale}"


# ---------------------------------------------------------------------------
# 2. Where each agent's model comes from
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_scan_finds_agents_on_each_builder():
    """Not vacuous: the tree's agents are found and trace to every factory."""
    sites = tree_scan().agent_sites
    traced = {src for s in sites if s.sources for src in s.sources}
    assert {"create_strands_bedrock_model", "_lambda_hook_agent_model"} <= traced
    assert "structured_output_async" in traced
    assert any(s.path.endswith("discovery/discovery_agent.py") for s in sites), (
        "an agent built from a kwargs dict is found"
    )


@pytest.mark.unit
def test_every_strands_agent_takes_its_model_from_a_builder():
    untraced = _untraced(tree_scan())
    assert not untraced, (
        "These Strands agents do not take their model from a builder in "
        "MODEL_BUILDERS, so under a hook-only profile they could call Bedrock "
        "directly. Pass model=create_strands_bedrock_model(...) or a "
        f"LambdaHookModel: {untraced}"
    )


_PROBE = {
    "lib/probe.py": """
import strands
from strands import Agent
from strands.models import BedrockModel
from idp_common.agents.common.strands_bedrock_model import create_strands_bedrock_model


def no_model():
    return Agent(tools=[])


def model_id_string():
    return strands.Agent(model="us.anthropic.claude-sonnet-4-6")


def direct_bedrock():
    model = BedrockModel(model_id="x")
    return Agent(model=model)


def from_a_parameter(model):
    return Agent(model=model)


def good():
    model = create_strands_bedrock_model("x")
    return Agent(model=model)


def good_kwargs():
    kwargs = {"tools": []}
    kwargs["model"] = create_strands_bedrock_model("x")
    return Agent(**kwargs)


class Wrapper(Agent):
    def __init__(self, agent):
        super().__init__(model=agent.model)


class Bare(Agent):
    def __init__(self):
        super().__init__(model=None)
""",
}


@pytest.mark.unit
def test_the_checks_fail_on_each_unsafe_shape():
    scan = scan_sources(_PROBE)
    by_fn = {s.qualname: s for s in scan.agent_sites}
    assert set(by_fn) == {
        "no_model",
        "model_id_string",
        "direct_bedrock",
        "from_a_parameter",
        "good",
        "good_kwargs",
        "Wrapper.__init__",
        "Bare.__init__",
    }
    for bad in (
        "no_model",
        "model_id_string",
        "direct_bedrock",
        "from_a_parameter",
        "Bare.__init__",
    ):
        assert by_fn[bad].sources is None, bad
    assert by_fn["good"].sources == ("create_strands_bedrock_model",)
    assert by_fn["good_kwargs"].sources == ("create_strands_bedrock_model",)
    assert by_fn["Wrapper.__init__"].sources == ("<the wrapped agent's model>",)
    assert [q for _, q, _ in scan.model_sites] == ["direct_bedrock"]
    assert len(_unbuilt(scan)) == 1


# ---------------------------------------------------------------------------
# 3. What each builder does under a hook-only profile
# ---------------------------------------------------------------------------

HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-agent-hook"


def _hook_only_config(**extraction: Any):
    from idp_common.config.models import IDPConfig

    return IDPConfig(
        model_routing={"require_lambda_hook": True},
        extraction={"mode": "advanced", **extraction},
    )


def _probe_shared_factory() -> None:
    from idp_common.agents.common import strands_bedrock_model as factory
    from idp_common.config import hook_only

    hook_only.reset_cache()
    with (
        patch(
            "idp_common.config.hook_only.active_profile_requires_lambda_hook",
            return_value=True,
        ),
        patch.object(factory, "BedrockModel") as bedrock_model,
    ):
        with pytest.raises(hook_only.HookOnlyFeatureRefused):
            factory.create_strands_bedrock_model("us.anthropic.claude-sonnet-4-6")
    bedrock_model.assert_not_called()


def _probe_hook_model() -> None:
    from idp_common.agents.common.lambda_hook_model import (
        LambdaHookConverseClient,
        LambdaHookModel,
    )
    from idp_common.extraction import agentic_idp

    config = _hook_only_config(model="LambdaHook", model_lambda_hook_arn=HOOK)
    with patch("idp_common.bedrock.client.BedrockClient") as bedrock_client:
        model = agentic_idp._lambda_hook_agent_model(
            config=config, context="Extraction", max_tokens=None, max_retries=0
        )
    assert isinstance(model, LambdaHookModel)
    assert isinstance(model.client, LambdaHookConverseClient)
    assert model.lambda_arn == HOOK
    bedrock_client.return_value.client.assert_not_called()
    # With no hook ARN the hook model is refused rather than built on Bedrock.
    with pytest.raises(ValueError):
        agentic_idp._lambda_hook_agent_model(
            config=_hook_only_config(model="LambdaHook", model_lambda_hook_arn=None),
            context="Extraction",
            max_tokens=None,
            max_retries=0,
        )


def _probe_agentic_bedrock_route() -> None:
    from pydantic import BaseModel

    from idp_common.config.hook_only import HookOnlyFeatureRefused
    from idp_common.extraction import agentic_idp

    class Invoice(BaseModel):
        invoice_number: str

    model_id = "us.anthropic.claude-sonnet-4-6"
    with patch.object(agentic_idp, "BedrockModel") as bedrock_model:
        with pytest.raises(HookOnlyFeatureRefused, match=model_id):
            asyncio.run(
                agentic_idp.structured_output_async(
                    model_id=model_id,
                    data_format=Invoice,
                    prompt="x",
                    config=_hook_only_config(model=model_id),
                    strands_throttle_retries=False,
                )
            )
    bedrock_model.assert_not_called()


#: One probe per builder, each driving it under a hook-only profile.
BUILDER_PROBES: dict[tuple[str, str], Callable[[], None]] = {
    (f"{_C}/agents/common/strands_bedrock_model.py", "create_strands_bedrock_model"): (
        _probe_shared_factory
    ),
    (f"{_C}/extraction/agentic_idp.py", "_lambda_hook_agent_model"): (
        _probe_hook_model
    ),
    (f"{_C}/extraction/agentic_idp.py", "structured_output_async"): (
        _probe_agentic_bedrock_route
    ),
}


@pytest.mark.unit
def test_every_builder_has_a_hook_only_probe():
    assert set(BUILDER_PROBES) == set(MODEL_BUILDERS)


@pytest.mark.unit
@pytest.mark.parametrize(
    "builder", sorted(BUILDER_PROBES), ids=lambda b: b[1] if isinstance(b, tuple) else b
)
def test_each_builder_refuses_or_uses_the_hook_under_a_hook_only_profile(
    builder, monkeypatch
):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("BEDROCK_ASSUME_ROLE_ARN", raising=False)
    BUILDER_PROBES[builder]()


@pytest.mark.unit
def test_every_agent_in_the_tree_is_hook_routed_or_refused():
    """The two halves together: each agent's model sources are probed builders."""
    probed = {q.rsplit(".", 1)[-1] for _, q in BUILDER_PROBES} | {
        "<the wrapped agent's model>"
    }
    wrong = sorted(
        f"{s.path}:{s.line} ({s.qualname}) -> {s.sources}"
        for s in tree_scan().agent_sites
        if s.sources is None or not set(s.sources) <= probed
    )
    assert not wrong, wrong


@pytest.mark.unit
def test_every_factory_is_a_builder():
    builders = {q for _, q in MODEL_BUILDERS}
    assert MODEL_FACTORIES <= builders
