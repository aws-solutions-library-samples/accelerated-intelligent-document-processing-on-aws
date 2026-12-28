"""A deployer-supplied plug-in that emits a ``module`` block for a resource type.

Some organisations allow Terraform only through their own approved modules, not
raw ``aws_*`` resources. A plug-in lets such a deployer keep the generated module
without rewriting it after every release: for each CloudFormation type the
plug-in claims, the translator calls it with the resource, and writes the
``module`` block it describes instead of the hand mapping's resources. Every
type it does not claim is translated exactly as without a plug-in.

A plug-in is a Python module, given to the CLI as ``--plugin <file.py>`` or
``--plugin <dotted.module.name>``. Loading it runs its code with the
translator's privileges; that is the point of it, and the reason to load only a
plug-in you would run anyway. It defines:

``CLAIMS``
    The CloudFormation types it handles, for example ``{"AWS::S3::Bucket"}``.

``emit(resource: ClaimedResource) -> ModuleCall``
    Called once per claimed resource, in every module of the tree. Raise
    :class:`PluginError` (or any exception) to refuse a resource it cannot
    represent; the translation then fails naming the resource.

``module_files() -> dict[str, bytes]`` (optional)
    Files to write into the generated tree, relative to its root module, for a
    plug-in that ships its module with it (``ClaimedResource.root`` is the
    relative path back to that directory).

The translator keeps everything that is not the resource's own arguments: the
``count`` of a resource with a CloudFormation ``Condition``, ``depends_on`` for
``DependsOn`` and for every resource whose references it waits on, and every
``Ref`` and ``Fn::GetAtt`` elsewhere in the template, which it resolves through
the outputs the plug-in names (``one(module.x[*].out)`` under ``count``). A
reference to an attribute the plug-in names no output for fails the
translation, as does a claim it cannot carry over faithfully: see
``Translator.plugin_refusal``.
"""

from __future__ import annotations

import importlib
import importlib.util
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any


class PluginError(Exception):
    """A plug-in that cannot be loaded, or a call it returned that is unusable."""


#: A Terraform argument or output name.
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")

#: Arguments of a ``module`` block the translator writes itself, or that this
#: interface does not offer: a plug-in setting one would contradict the
#: translator's count, dependencies or provider wiring.
RESERVED_ARGUMENTS = frozenset(
    {"source", "version", "count", "for_each", "depends_on", "providers", "lifecycle"}
)

#: Types the translator writes as something other than a resource, which a
#: plug-in cannot take over: custom resources run through the bridge, and nested
#: stacks are child modules translated recursively.
UNCLAIMABLE = ("Custom::", "AWS::CloudFormation::CustomResource")
UNCLAIMABLE_TYPES = frozenset({"AWS::CloudFormation::Stack"})

#: Top-level directories of the generated tree the translator owns.
RESERVED_DIRECTORIES = frozenset({"modules", "zips", "bridge"})


@dataclass(frozen=True)
class ClaimedResource:
    """One claimed resource, as the plug-in sees it."""

    #: The CloudFormation logical id, and its type.
    logical_id: str
    cfn_type: str
    #: The label of the module block the translator writes (``module.<label>``).
    label: str
    #: The nested-stack path of logical ids, ``""`` in the root module.
    stack: str
    #: The CloudFormation ``Condition`` the resource carries, or ``None``. The
    #: translator writes the ``count`` for it; this is for information.
    condition: str | None
    #: The resource's properties after the SAM transform, as in the template.
    properties: Mapping[str, Any]
    #: Relative path from the module holding this resource to the root module
    #: of the generated tree: ``"."``, ``"../.."``, ... Prefix a path written by
    #: ``module_files`` with it to form a local ``source``.
    root: str
    _expr: Callable[[Any], str] = field(repr=False, compare=False)
    _type_of: Callable[[str], str | None] = field(repr=False, compare=False)

    def expr(self, value: Any) -> str:
        """``value`` (a property value, intrinsics included) as an HCL expression
        in this module. A reference it contains makes the module block wait for
        what it references, as the built-in mapping would."""
        return self._expr(value)

    def type_of(self, logical_id: str) -> str | None:
        """The CloudFormation type of another resource of the same template, or
        ``None`` when it has none: for a value whose shape depends on what it
        references (a KMS key's ``Ref`` is its id, and S3 wants its ARN)."""
        return self._type_of(logical_id)


@dataclass(frozen=True)
class ModuleCall:
    """What a plug-in returns for one resource."""

    #: The module's ``source`` (a registry address, a git URL, or a local path
    #: starting ``./`` or ``../``).
    source: str
    #: Each argument of the module block: name -> HCL expression, usually built
    #: with :meth:`ClaimedResource.expr`. Written in this order.
    inputs: Mapping[str, str]
    #: The output equal to what CloudFormation's ``Ref`` returns for the
    #: resource; ``None`` if nothing may reference it.
    ref: str | None = None
    #: ``Fn::GetAtt`` attribute name -> the output holding it.
    attributes: Mapping[str, str] = field(default_factory=dict)
    #: A registry module's version constraint, when ``source`` is a registry.
    version: str | None = None
    #: Addresses inside the module, relative to it, of what holds the resource's
    #: data (``aws_s3_bucket.this``). Required for a type the translator treats
    #: as stateful: they are written to ``statefulAddresses``, so ``idp-cli
    #: deploy --terraform`` refuses a plan that deletes or replaces them.
    stateful: tuple[str, ...] = ()
    #: Addresses inside the module that ``idp-cli delete --terraform`` removes
    #: from state before destroying, for a resource whose ``DeletionPolicy``
    #: keeps it. Defaults to ``stateful``. For a retained resource the
    #: translator refuses an empty tuple, which would keep nothing.
    retained: tuple[str, ...] | None = None


#: A resource address inside a module: ``type.name``, no instance key.
_INNER_ADDRESS = re.compile(r"^[a-z][a-z0-9_]*\.[A-Za-z_][A-Za-z0-9_-]*$")


def check_call(call: Any, where: str) -> ModuleCall:
    """``call`` if it is a usable :class:`ModuleCall`, else :class:`PluginError`."""
    if not isinstance(call, ModuleCall):
        raise PluginError(
            f"{where}: emit() returned {type(call).__name__}, not a ModuleCall"
        )
    if not isinstance(call.source, str) or not call.source:
        raise PluginError(f"{where}: the module source must be a non-empty string")
    for name, value in call.inputs.items():
        if not isinstance(name, str) or not IDENTIFIER.match(name):
            raise PluginError(f"{where}: {name!r} is not a module argument name")
        if name in RESERVED_ARGUMENTS:
            raise PluginError(
                f"{where}: the plug-in may not set {name!r}; the translator writes "
                "the module block's meta-arguments"
            )
        if not isinstance(value, str) or not value.strip():
            raise PluginError(f"{where}: argument {name} must be an HCL expression")
    outputs = dict(call.attributes)
    if call.ref is not None:
        outputs["Ref"] = call.ref
    for attr, out in outputs.items():
        if not isinstance(out, str) or not IDENTIFIER.match(out):
            raise PluginError(f"{where}: {attr} maps to {out!r}, not an output name")
    for kind, addresses in (("stateful", call.stateful), ("retained", call.retained)):
        for a in addresses or ():
            if not isinstance(a, str) or not _INNER_ADDRESS.match(a):
                raise PluginError(
                    f"{where}: {kind} address {a!r} is not a resource address "
                    "inside the module (type.name, without an instance key)"
                )
    return call


class Plugin:
    """A loaded plug-in module."""

    def __init__(self, module: ModuleType, name: str):
        self.name = name
        self.module = module
        claims = getattr(module, "CLAIMS", None)
        if isinstance(claims, str) or not _iterable(claims):
            raise PluginError(f"plug-in {name}: CLAIMS must be a set of types")
        self.claims = frozenset(claims)
        for t in sorted(self.claims):
            if not isinstance(t, str) or "::" not in t:
                raise PluginError(f"plug-in {name}: {t!r} is not a CloudFormation type")
            if t.startswith(UNCLAIMABLE) or t in UNCLAIMABLE_TYPES:
                raise PluginError(
                    f"plug-in {name}: {t} cannot be claimed; the translator writes "
                    "it as a custom-resource invocation or a child module"
                )
        emit = getattr(module, "emit", None)
        if not callable(emit):
            raise PluginError(f"plug-in {name}: it defines no emit(resource) function")
        self._emit = emit

    def emit(self, resource: ClaimedResource) -> ModuleCall:
        where = f"{resource.logical_id} ({resource.cfn_type}), plug-in {self.name}"
        try:
            call = self._emit(resource)
        except Exception as exc:  # deployer code: any failure is a refusal
            raise PluginError(f"{where}: {exc}") from exc
        return check_call(call, where)

    def files(self) -> dict[str, bytes]:
        """``module_files()``, checked to stay inside a directory of the tree the
        translator does not write."""
        hook = getattr(self.module, "module_files", None)
        if hook is None:
            return {}
        files = hook()
        if not isinstance(files, Mapping):
            raise PluginError(f"plug-in {self.name}: module_files() must return a dict")
        out: dict[str, bytes] = {}
        for rel, data in files.items():
            path = PurePosixPath(rel) if isinstance(rel, str) else None
            if (
                path is None
                or path.is_absolute()
                or ".." in path.parts
                or len(path.parts) < 2
                or path.parts[0] in RESERVED_DIRECTORIES
            ):
                raise PluginError(
                    f"plug-in {self.name}: module_files() path {rel!r} must be "
                    "relative, inside a subdirectory, and not under "
                    f"{sorted(RESERVED_DIRECTORIES)}"
                )
            if not isinstance(data, bytes):
                raise PluginError(f"plug-in {self.name}: {rel} must be bytes")
            out[path.as_posix()] = data
        return out


def _iterable(value: Any) -> bool:
    try:
        iter(value)
    except TypeError:
        return False
    return True


def load(spec: str) -> Plugin:
    """Load ``spec``, a path to a ``.py`` file or an importable module name.

    This executes the plug-in's code."""
    try:
        if spec.endswith(".py") or "/" in spec or "\\" in spec:
            path = Path(spec).expanduser().resolve()
            if not path.is_file():
                raise PluginError(f"plug-in {spec}: no such file")
            name = f"idp_tf_plugin_{re.sub(r'[^A-Za-z0-9_]', '_', path.stem)}"
            loader_spec = importlib.util.spec_from_file_location(name, path)
            if loader_spec is None or loader_spec.loader is None:
                raise PluginError(f"plug-in {spec}: cannot be loaded as Python")
            module = importlib.util.module_from_spec(loader_spec)
            sys.modules[name] = module
            loader_spec.loader.exec_module(module)
        else:
            module = importlib.import_module(spec)
    except PluginError:
        raise
    except Exception as exc:
        raise PluginError(f"plug-in {spec}: failed to load: {exc}") from exc
    return Plugin(module, spec)
