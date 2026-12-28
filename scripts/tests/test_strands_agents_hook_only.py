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

Names are resolved through each module's imports, so an alias (``from strands
import agent as m``, ``strands.models.bedrock.BedrockModel``), a relative import
and an in-tree subclass reached through a module attribute are the same class. An
Agent or model class used as a value rather than called (``cls = Agent``,
``functools.partial(Agent, ...)``) fails too, because where it is built could not
then be seen.

What this does not establish, so a green run is not over-read:

* The trace is local to the function that builds the agent, and follows plain
  assignments only. A model passed in as a parameter, read from an attribute,
  returned by a helper that is not a builder, or rebound any other way
  (unpacking, a walrus, a loop, a kwargs dict changed with ``update``) is reported
  as untraceable rather than followed, so the honest remedy for such a failure is
  to build the model with a builder. Assigning ``agent.model`` after construction
  is not looked at; a model built for that assignment is still a construction
  site this scan checks.
* Every tracked ``.py`` file is scanned except tests (a ``tests`` directory,
  ``test_*.py``, ``conftest.py``), which build fake agents on purpose. Notebooks
  are not scanned; none is deployed.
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

#: The fully qualified names of Strands' Agent class.
STRANDS_AGENT = frozenset(
    {"strands.Agent", "strands.agent.Agent", "strands.agent.agent.Agent"}
)

#: Calls that may name a class without building it.
CLASS_INSPECTORS = frozenset({"isinstance", "issubclass", "cast", "type"})

WRAPPED_MODEL = "<the wrapped agent's model>"


@dataclass(frozen=True)
class AgentSite:
    path: str
    qualname: str
    line: int
    #: The builders the model traces to, or None when it cannot be traced.
    sources: tuple[str, ...] | None
    problem: str = ""


def _module_dotted(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


@dataclass
class Module:
    path: str
    dotted: str
    tree: ast.Module
    #: Local name -> the fully qualified name an import binds it to.
    aliases: dict[str, str]
    #: Names defined at module level (functions and classes).
    defined: set[str]
    parents: dict[int, ast.AST]
    #: ids of every node inside an annotation, where naming a class builds nothing.
    in_annotation: set[int]


def _resolve_relative(path: str, module: str | None, level: int) -> str:
    package = _module_dotted(path).split(".")[:-1]
    if path.endswith("/__init__.py"):
        package = _module_dotted(path).split(".")
    base = package[: len(package) - (level - 1)] if level > 1 else package
    return ".".join([*base, *([module] if module else [])])


def _parse(path: str, source: str) -> Module:
    tree = ast.parse(source, filename=path)
    aliases: dict[str, str] = {}
    parents: dict[int, ast.AST] = {}
    in_annotation: set[int] = set()
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    aliases[head] = head
        elif isinstance(node, ast.ImportFrom):
            module = (
                _resolve_relative(path, node.module, node.level)
                if node.level
                else node.module or ""
            )
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{module}.{alias.name}"
        annotations: list[ast.AST | None] = []
        if isinstance(node, ast.AnnAssign):
            annotations.append(node.annotation)
        elif isinstance(node, ast.arg):
            annotations.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotations.append(node.returns)
        for annotation in annotations:
            if annotation is not None:
                in_annotation.update(id(n) for n in ast.walk(annotation))
    defined = {
        n.name
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    return Module(
        path, _module_dotted(path), tree, aliases, defined, parents, in_annotation
    )


def _qualified(mod: Module, node: ast.AST) -> str | None:
    """The fully qualified name ``node`` refers to, when imports or the module say."""
    if isinstance(node, ast.Name):
        if node.id in mod.aliases:
            return mod.aliases[node.id]
        if node.id in mod.defined:
            return f"{mod.dotted}.{node.id}"
        return None
    if isinstance(node, ast.Attribute):
        head = _qualified(mod, node.value)
        return f"{head}.{node.attr}" if head else None
    return None


def _same(qualified: str, known: str) -> bool:
    """Whether ``qualified`` names ``known``, an import path or a path-derived name."""
    return qualified == known or known.endswith("." + qualified)


def _own_nodes(fn: ast.AST):
    """The nodes of ``fn``'s body, not descending into nested functions or classes."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))


class _Untraceable(Exception):
    pass


class _Scanner:
    def __init__(self, modules: list[Module]):
        self.modules = modules
        #: Qualified names of in-tree subclasses of a Strands Agent and model.
        self.agent_classes: set[str] = set()
        self.agent_classes_with_init: set[str] = set()
        self.model_classes: set[str] = set()
        self._find_subclasses()
        self.factories = {
            f"{_module_dotted(path)}.{qualname}"
            for path, qualname in MODEL_BUILDERS
            if qualname in MODEL_FACTORIES
        }
        self.agent_sites: list[AgentSite] = []
        #: (path, qualname, line) of every Strands model construction.
        self.model_sites: list[tuple[str, str, int]] = []
        #: (path, qualname, line, what) of every other use of an Agent or model
        #: class as a value (aliased, passed, partially applied).
        self.value_uses: list[tuple[str, str, int, str]] = []

    # -- classes ------------------------------------------------------------

    def is_agent(self, qualified: str | None) -> bool:
        return bool(qualified) and (
            qualified in STRANDS_AGENT
            or any(_same(qualified, k) for k in self.agent_classes)
        )

    def is_model(self, qualified: str | None) -> bool:
        if not qualified:
            return False
        last = qualified.rsplit(".", 1)[-1]
        if qualified.startswith("strands.models."):
            # A class, not an attribute of one (BedrockModel.BedrockConfig).
            parts = qualified.split(".")[2:]
            if last[:1].isupper() and not any(x[:1].isupper() for x in parts[:-1]):
                return True
        return any(_same(qualified, k) for k in self.model_classes)

    def _has_own_init(self, qualified: str) -> bool:
        return any(_same(qualified, k) for k in self.agent_classes_with_init)

    def _find_subclasses(self) -> None:
        changed = True
        while changed:
            changed = False
            for mod in self.modules:
                for node in ast.walk(mod.tree):
                    if not isinstance(node, ast.ClassDef):
                        continue
                    name = f"{mod.dotted}.{node.name}"
                    bases = [_qualified(mod, b) for b in node.bases]
                    if name not in self.agent_classes and any(
                        self.is_agent(b) for b in bases
                    ):
                        self.agent_classes.add(name)
                        changed = True
                        if any(
                            isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and s.name == "__init__"
                            for s in node.body
                        ):
                            self.agent_classes_with_init.add(name)
                    if name not in self.model_classes and any(
                        self.is_model(b) for b in bases
                    ):
                        self.model_classes.add(name)
                        changed = True

    # -- the walk -----------------------------------------------------------

    def scan(self) -> "_Scanner":
        for mod in self.modules:
            self._scan_module(mod)
        return self

    def _scan_module(self, mod: Module) -> None:
        scanner = self
        scope: list[ast.AST] = []

        class Visitor(ast.NodeVisitor):
            def _scoped(self, node: Any) -> None:
                scope.append(node)
                self.generic_visit(node)
                scope.pop()

            visit_FunctionDef = _scoped
            visit_AsyncFunctionDef = _scoped
            visit_ClassDef = _scoped

            def visit_Name(self, node: ast.Name) -> None:
                scanner._class_reference(mod, node, scope)

            def visit_Attribute(self, node: ast.Attribute) -> None:
                if not scanner._class_reference(mod, node, scope):
                    self.generic_visit(node)

            def visit_Call(self, node: ast.Call) -> None:
                if scanner._is_super_init(mod, node, scope):
                    scanner._agent_construction(mod, node, scope, skip_self=False)
                self.generic_visit(node)

        Visitor().visit(mod.tree)

    def _class_reference(
        self, mod: Module, node: ast.AST, scope: list[ast.AST]
    ) -> bool:
        """Classify one reference to an Agent or model class; True when it was one."""
        if not isinstance(getattr(node, "ctx", None), ast.Load):
            return False
        qualified = _qualified(mod, node)
        agent, model = self.is_agent(qualified), self.is_model(qualified)
        if not (agent or model):
            return False
        qualname = _scope_name(scope)
        parent = mod.parents.get(id(node))
        built: ast.Call | None = None
        skip_self = False
        if isinstance(parent, ast.Call) and parent.func is node:
            built = parent
        elif isinstance(parent, ast.Attribute) and parent.attr == "__init__":
            grand = mod.parents.get(id(parent))
            if isinstance(grand, ast.Call) and grand.func is parent:
                built, skip_self = grand, True
        if built is not None:
            if model:
                self.model_sites.append((mod.path, qualname, built.lineno))
            elif not (qualified and self._has_own_init(qualified) and not skip_self):
                # A subclass with its own __init__ is checked at its super().__init__.
                self._agent_construction(mod, built, scope, skip_self=skip_self)
            return True
        if (
            id(node) in mod.in_annotation
            or isinstance(parent, ast.ClassDef)
            or isinstance(parent, ast.Attribute)
            or (
                isinstance(parent, ast.Call)
                and _qualified_name(parent.func) in CLASS_INSPECTORS
            )
            or isinstance(parent, (ast.Compare, ast.Subscript))
        ):
            # Naming the class, not building it: an annotation, a base class,
            # attribute access (BedrockModel.BedrockConfig), isinstance, `is`.
            return True
        self.value_uses.append(
            (
                mod.path,
                qualname,
                getattr(node, "lineno", 0),
                ast.unparse(parent or node),
            )
        )
        return True

    def _is_super_init(self, mod: Module, call: ast.Call, scope: list[ast.AST]) -> bool:
        func = call.func
        if not (
            isinstance(func, ast.Attribute)
            and func.attr == "__init__"
            and isinstance(func.value, ast.Call)
            and isinstance(func.value.func, ast.Name)
            and func.value.func.id == "super"
        ):
            return False
        cls = next((s for s in reversed(scope) if isinstance(s, ast.ClassDef)), None)
        return cls is not None and self.is_agent(f"{mod.dotted}.{cls.name}")

    # -- tracing an agent's model --------------------------------------------

    def _agent_construction(
        self, mod: Module, call: ast.Call, scope: list[ast.AST], *, skip_self: bool
    ) -> None:
        qualname = _scope_name(scope)
        fn = next(
            (
                s
                for s in reversed(scope)
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
            ),
            None,
        )
        cls = next((s for s in reversed(scope) if isinstance(s, ast.ClassDef)), None)

        def site(sources: set[str] | None, problem: str = "") -> None:
            self.agent_sites.append(
                AgentSite(
                    mod.path,
                    qualname,
                    call.lineno,
                    tuple(sorted(sources)) if sources is not None else None,
                    problem,
                )
            )

        try:
            models = self._model_arguments(call, fn, skip_self)
            if not models:
                site(
                    None, "no model is given, so Strands builds a default BedrockModel"
                )
                return
            sources: set[str] = set()
            for model in models:
                sources |= self._trace(mod, model, fn, cls, qualname, depth=0)
            site(sources)
        except _Untraceable as e:
            site(None, str(e))

    def _model_arguments(
        self, call: ast.Call, fn: ast.AST | None, skip_self: bool
    ) -> list[ast.AST]:
        args = call.args[1:] if skip_self else call.args
        if any(isinstance(a, ast.Starred) for a in args):
            raise _Untraceable("*args may carry the model, which is not followed")
        if args:
            # Agent's first parameter is model.
            return [args[0]]
        explicit: list[ast.AST] = [k.value for k in call.keywords if k.arg == "model"]
        if explicit:
            return explicit
        found: list[ast.AST] = []
        for k in call.keywords:
            if k.arg is None:
                if not (isinstance(k.value, ast.Name) and fn is not None):
                    raise _Untraceable(
                        f"**{ast.unparse(k.value)} may carry the model, which is not "
                        "followed"
                    )
                found += _dict_models(fn, k.value.id)
        return found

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
            callee = _qualified(mod, expr.func)
            if callee and any(_same(callee, f) for f in self.factories):
                return {callee.rsplit(".", 1)[-1]}
            if self.is_model(callee):
                if (mod.path, qualname) in MODEL_BUILDERS:
                    return {qualname}
                raise _Untraceable(
                    f"{ast.unparse(expr.func)}(...) is built here, which is not one of "
                    "MODEL_BUILDERS"
                )
            raise _Untraceable(
                f"the model comes from {ast.unparse(expr.func)}(), not a model builder"
            )
        if isinstance(expr, ast.Name) and fn is not None:
            found: set[str] = set()
            for value in _simple_bindings(fn, expr.id):
                found |= self._trace(mod, value, fn, cls, qualname, depth + 1)
            return found
        if (
            isinstance(expr, ast.Attribute)
            and expr.attr == "model"
            and isinstance(expr.value, ast.Name)
            and cls is not None
            and self.is_agent(f"{mod.dotted}.{cls.name}")
            and isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and fn.name == "__init__"
        ):
            param = next((a for a in fn.args.args if a.arg == expr.value.id), None)
            if param is not None and self.is_agent(
                _qualified(mod, param.annotation) if param.annotation else None
            ):
                # A wrapper subclass reusing the model of the Agent it is given;
                # that agent's own construction is a site of its own in this scan.
                return {WRAPPED_MODEL}
        raise _Untraceable(
            f"model={ast.unparse(expr)} cannot be traced to a model builder"
        )


def _scope_name(scope: list[ast.AST]) -> str:
    return ".".join(getattr(s, "name", "?") for s in scope) or "<module>"


def _stores(target: ast.AST, name: str) -> bool:
    """Whether assigning to ``target`` binds ``name``."""
    return any(
        isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)
        for n in ast.walk(target)
    )


def _qualified_name(node: ast.AST) -> str:
    return node.id if isinstance(node, ast.Name) else ""


def _simple_bindings(fn: ast.AST, name: str) -> list[ast.AST]:
    """The values ``name`` is bound to in ``fn``, all by plain assignment.

    Raises when ``name`` is a parameter, is never bound, or is bound any other way
    (unpacking, a walrus, a loop, ``with ... as``, an augmented assignment), since
    then where its value comes from is not followed.
    """
    args = getattr(fn, "args", None)
    if args is not None and name in {
        a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]
    }:
        raise _Untraceable(f"'{name}' is a parameter, so its model is built elsewhere")
    values: list[ast.AST] = []
    for node in _own_nodes(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    values.append(node.value)
                elif _stores(target, name):
                    raise _Untraceable(f"'{name}' is bound by unpacking, not followed")
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                if node.value is not None:
                    values.append(node.value)
        elif isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            raise _Untraceable(
                f"'{name}' is {type(node).__name__.lower()}, not followed"
            )
    # Any store of the name that is not a plain assignment target.
    for node in _own_nodes(fn):
        if isinstance(
            node,
            (
                ast.NamedExpr,
                ast.AugAssign,
                ast.For,
                ast.AsyncFor,
                ast.withitem,
                ast.comprehension,
            ),
        ):
            target = (
                node.target
                if not isinstance(node, ast.withitem)
                else node.optional_vars
            )
            if target is not None and _stores(target, name):
                raise _Untraceable(
                    f"'{name}' is bound by {type(node).__name__}, not followed"
                )
    if not values:
        raise _Untraceable(
            f"'{name}' is not assigned in this function, so where its model is built "
            "cannot be traced"
        )
    return values


#: Methods that change a dict without assigning one of its keys by name.
_DICT_MUTATORS = frozenset(
    {"update", "pop", "popitem", "setdefault", "clear", "__setitem__"}
)


def _dict_models(fn: ast.AST, name: str) -> list[ast.AST]:
    """Every value given to ``"model"`` in the kwargs dict ``name``.

    Raises when the dict is changed in a way not followed (``update``, ``pop``,
    ``|=``, a non-literal key, a ``**`` merge, a binding that is not a dict
    literal), since the model could then come from anywhere.
    """
    found: list[ast.AST] = []
    for value in _simple_bindings(fn, name):
        if not isinstance(value, ast.Dict):
            raise _Untraceable(
                f"'{name}' is not built from a dict literal, not followed"
            )
        for k, v in zip(value.keys, value.values):
            if k is None:
                raise _Untraceable(
                    f"'{name}' merges another mapping with **, not followed"
                )
            if isinstance(k, ast.Constant) and k.value == "model":
                found.append(v)
    for node in _own_nodes(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name
                ):
                    if not isinstance(target.slice, ast.Constant):
                        raise _Untraceable(
                            f"'{name}' is given a computed key, not followed"
                        )
                    if target.slice.value == "model":
                        found.append(node.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == name
            and node.func.attr in _DICT_MUTATORS
        ):
            raise _Untraceable(
                f"'{name}' is changed with .{node.func.attr}(), not followed"
            )
    return found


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


def _value_uses(scan: _Scanner) -> list[str]:
    return sorted(f"{p}:{line} ({q}): {what}" for p, q, line, what in scan.value_uses)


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


@pytest.mark.unit
def test_no_agent_or_model_class_is_used_as_a_value():
    """An alias, a partial or a class passed around builds out of this scan's sight."""
    uses = _value_uses(tree_scan())
    assert not uses, (
        "These places use a Strands Agent or model class as a value, so where it is "
        f"built cannot be checked. Call it directly: {uses}"
    )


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
    assert WRAPPED_MODEL in traced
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


_FACTORY_MODULE = "idp_common.agents.common.strands_bedrock_model"

#: Each probe module builds its agent or model one way; a name ending in ``_ok``
#: must trace to a builder, any other must be reported.
_PROBES = {
    "lib/probe/plain.py": f"""
import strands
from strands import Agent
from strands.models import BedrockModel
from {_FACTORY_MODULE} import create_strands_bedrock_model


def no_model():
    return Agent(tools=[])


def model_id_string():
    return strands.Agent(model="us.anthropic.claude-sonnet-4-6")


def positional_id():
    return Agent("us.anthropic.claude-sonnet-4-6")


def direct_bedrock():
    model = BedrockModel(model_id="x")
    return Agent(model=model)


def from_a_parameter(model):
    return Agent(model=model)


def rebound_by_unpacking():
    model = create_strands_bedrock_model("x")
    model, _ = "us.anthropic.claude-sonnet-4-6", 1
    return Agent(model=model)


def rebound_by_walrus():
    model = create_strands_bedrock_model("x")
    if (model := "us.anthropic.claude-sonnet-4-6"):
        pass
    return Agent(model=model)


def rebound_by_loop():
    model = create_strands_bedrock_model("x")
    for model in ["us.anthropic.claude-sonnet-4-6"]:
        pass
    return Agent(model=model)


def kwargs_updated():
    kwargs = {{"model": create_strands_bedrock_model("x")}}
    kwargs.update(model="us.anthropic.claude-sonnet-4-6")
    return Agent(**kwargs)


def kwargs_popped():
    kwargs = {{"model": create_strands_bedrock_model("x")}}
    kwargs.pop("model")
    return Agent(**kwargs)


def good_ok():
    model = create_strands_bedrock_model("x")
    return Agent(model=model)


def good_kwargs_ok():
    kwargs = {{"tools": []}}
    kwargs["model"] = create_strands_bedrock_model("x")
    return Agent(**kwargs)


class Wrapper(Agent):
    def __init__(self, agent: Agent):
        super().__init__(model=agent.model)


class WrapperOfAnything(Agent):
    def __init__(self, cfg):
        super().__init__(model=cfg.model)


class Bare(Agent):
    def __init__(self):
        super().__init__(model=None)


class Explicit(Agent):
    def __init__(self):
        Agent.__init__(self, tools=[])


class NoInit(Agent):
    pass
""",
    "lib/probe/aliased.py": """
import functools

from strands import agent as agent_module
from strands import models
from strands.agent import agent as inner
from strands.models import bedrock
from strands import Agent

from lib.probe import plain


def submodule_agent():
    return agent_module.Agent(tools=[])


def inner_module_agent():
    return inner.Agent(tools=[])


def submodule_model():
    return bedrock.BedrockModel(model_id="x")


def package_model():
    return models.BedrockModel(model_id="x")


def subclass_through_module():
    return plain.NoInit(tools=[])


def class_as_value():
    cls = Agent
    return cls(tools=[])


def partial_agent():
    return functools.partial(Agent, tools=[])()
""",
    "lib/probe/impostor.py": """
from strands import Agent


def create_strands_bedrock_model(model_id):
    return model_id


def same_name_impostor():
    return Agent(model=create_strands_bedrock_model("us.anthropic.claude-sonnet-4-6"))
""",
}


@pytest.mark.unit
def test_the_checks_fail_on_each_unsafe_shape():
    scan = scan_sources(_PROBES)
    by_fn = {(s.path.rsplit("/", 1)[-1], s.qualname): s for s in scan.agent_sites}
    expected_agents = (
        {
            ("plain.py", q)
            for q in (
                "no_model",
                "model_id_string",
                "positional_id",
                "direct_bedrock",
                "from_a_parameter",
                "rebound_by_unpacking",
                "rebound_by_walrus",
                "rebound_by_loop",
                "kwargs_updated",
                "kwargs_popped",
                "good_ok",
                "good_kwargs_ok",
                "Wrapper.__init__",
                "WrapperOfAnything.__init__",
                "Bare.__init__",
                "Explicit.__init__",
            )
        }
        | {
            ("aliased.py", q)
            for q in (
                "submodule_agent",
                "inner_module_agent",
                "subclass_through_module",
            )
        }
        | {("impostor.py", "same_name_impostor")}
    )
    assert set(by_fn) == expected_agents
    for key, site in by_fn.items():
        if key[1].endswith("_ok"):
            assert site.sources == ("create_strands_bedrock_model",), key
        elif key[1] == "Wrapper.__init__":
            assert site.sources == (WRAPPED_MODEL,), key
        else:
            assert site.sources is None, key
    assert sorted((p.rsplit("/", 1)[-1], q) for p, q, _ in scan.model_sites) == [
        ("aliased.py", "package_model"),
        ("aliased.py", "submodule_model"),
        ("plain.py", "direct_bedrock"),
    ]
    assert len(_unbuilt(scan)) == 3
    assert sorted(q for _, q, _, _ in scan.value_uses) == [
        "class_as_value",
        "partial_agent",
    ]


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
