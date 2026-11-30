# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which roles reach each web UI page, and which API operations that page can call.

Read by ``test_page_role_operation_parity.py``, which states what is checked and the
reach and limits of this derivation. Everything here reads ``src/ui/src`` as text and
imports nothing from it: a TypeScript parser is not available to this suite, so the
source is cut into top-level statements (prettier puts each at column 0) and names
are resolved through each module's own ``import`` and ``export`` statements.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterator,
    List,
    Optional,
    Set,
    Tuple,
    TypeVar,
    cast,
)

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_SOURCE = REPO_ROOT / "src" / "ui" / "src"
RBAC_EXPECTATIONS = REPO_ROOT / "scripts" / "api_rbac_expectations.yaml"
_CACHES: List[Any] = []
_Function = TypeVar("_Function", bound=Callable[..., Any])


def _cached(function: _Function) -> _Function:
    """``functools.cache``, registered so :func:`reading` can clear every cache."""
    wrapped = functools.cache(function)
    _CACHES.append(wrapped)
    return cast(_Function, wrapped)


@contextlib.contextmanager
def reading(ui_source: Path, expectations_file: Path) -> Iterator[None]:
    """Derive from another tree: ``ui_source`` in place of ``src/ui/src`` and
    ``expectations_file`` in place of the RBAC expectations."""
    global UI_SOURCE, RBAC_EXPECTATIONS
    saved = (UI_SOURCE, RBAC_EXPECTATIONS)
    UI_SOURCE, RBAC_EXPECTATIONS = ui_source, expectations_file
    for cache in _CACHES:
        cache.cache_clear()
    try:
        yield
    finally:
        UI_SOURCE, RBAC_EXPECTATIONS = saved
        for cache in _CACHES:
            cache.cache_clear()


#: The module whose flags and group list say what a role is.
USER_ROLE_HOOK = "hooks/use-user-role.ts"
ROUTER_PACKAGE = "react-router-dom"
#: The component that renders its children only for users in one of ``roles``.
ROLE_GUARD = ("routes/RequireRole.tsx", "default")
#: Where rendering starts.
APP_ROOT = ("App.tsx", "default")

#: How ``api/rest-client.ts`` reads the field it posts to from a GraphQL document.
OP_RE = re.compile(
    r"\b(query|mutation|subscription)\s+\w+\s*(?:\([^)]*\))?\s*\{\s*"
    r"([A-Za-z_][A-Za-z0-9_]*)"
)
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
_STATEMENT_START_RE = re.compile(r"[A-Za-z_$@]")
_INNER_START_RE = re.compile(r"  [A-Za-z_$]")
_REGEX_PRECEDERS = frozenset("(,=:[!&|?{;")
_DECLARED_NAME_RE = re.compile(
    r"^(?:export\s+)?(?:declare\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:const|let|var|function\*?|class|abstract\s+class|interface|type|enum)\s+"
    r"([A-Za-z_$][\w$]*)"
)
_IMPORT_FROM_RE = re.compile(
    r"^import\s+(?P<clause>[\s\S]*?)\s+from\s+'(?P<path>[^']+)'"
)
_EXPORT_FROM_RE = re.compile(
    r"^export\s+(?P<clause>[\s\S]*?)\s+from\s+'(?P<path>[^']+)'"
)
_EXPORT_LIST_RE = re.compile(r"^export\s+\{(?P<names>[^}]*)\}\s*;?\s*$")
_ALIAS_RE = re.compile(r"^\s*export\s+default\s+([A-Za-z_$][\w$]*)\s*;?\s*$")
_QUOTED_RE = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"")
_INNER_NAME_RE = re.compile(
    r"^\s*(?:const|let|var|function\*?|async\s+function)\s+([A-Za-z_$][\w$]*)"
)
_INNER_PATTERN_RE = re.compile(r"^\s*(?:const|let|var)\s*([{\[])")
_ARROW_HEAD_RE = re.compile(
    r"(?:async\s*)?(?:\((?:[^()]|\([^()]*\))*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]*?)?=>"
)
_CALLEE_RE = re.compile(r"\s*=\s*(?:await\s+)?([A-Za-z_$][\w$]*)\s*[(<]")
_CHILDREN_FALLBACK_RE = r"children\s*(?:\|\||\?\?)\s*\(?\s*<{tag}\b"
_TAG_RE = re.compile(r"<([A-Z][\w$]*)(?=[\s/>])")
#: Words an identifier pattern matches that never name a statement.
_NOT_REFERENCES = frozenset(
    {"default", "return", "const", "let", "var", "function", "import", "export"}
)
#: An object-literal key or a parameter's type annotation: ``{ name: ...`` or ``(name: ...``.
_KEY_AFTER_RE = re.compile(r"\s*\??:(?!:)")
_KEY_BEFORE_RE = re.compile(r"[{,(]\s*$")

Key = Tuple[str, int]
#: A statement, or one part of a hook: its always-run body or one returned member.
Node = Tuple[str, int, Optional[str]]
ALWAYS = "<always>"
#: A route container less the elements of its own routes.
CHROME = "<chrome>"


def _blank(chars: List[str], start: int, end: int) -> None:
    for at in range(start, end):
        if chars[at] != "\n":
            chars[at] = " "


def _scan(text: str, code: List[str], skel: List[str], at: int, nested: bool) -> int:
    """Blank comments in ``code`` and ``skel``, and literal contents in ``skel``.

    A quote straight after a letter is JSX text (``Don't``), not a string. Returns
    the index of the ``}`` closing a template expression when ``nested``.
    """
    length = len(text)
    depth = 0
    previous = ""
    while at < length:
        char = text[at]
        ahead = text[at + 1] if at + 1 < length else ""
        if char == "/" and ahead == "/" and (at == 0 or text[at - 1] != ":"):
            end = text.find("\n", at)
            end = length if end < 0 else end
            _blank(code, at, end)
            _blank(skel, at, end)
            at = end
            continue
        if char == "/" and ahead == "*":
            end = text.find("*/", at + 2)
            end = length if end < 0 else end + 2
            _blank(code, at, end)
            _blank(skel, at, end)
            at = end
            continue
        if char in "'\"" and not (at and text[at - 1].isalnum()):
            end = at + 1
            while end < length and text[end] not in (char, "\n"):
                end += 2 if text[end] == "\\" else 1
            _blank(skel, at + 1, min(end, length))
            at = end + 1 if end < length and text[end] == char else end
            previous = char
            continue
        if char == "`":
            end = at + 1
            segment = end
            while end < length and text[end] != "`":
                if text[end] == "\\":
                    end += 2
                    continue
                if text.startswith("${", end):
                    _blank(skel, segment, end)
                    end = _scan(text, code, skel, end + 2, True)
                    segment = end + 1
                end += 1
            _blank(skel, segment, min(end, length))
            at = end + 1
            previous = "`"
            continue
        if char == "/" and (previous in _REGEX_PRECEDERS or previous == ""):
            end = at + 1
            in_class = False
            while end < length and text[end] != "\n":
                if text[end] == "\\":
                    end += 2
                    continue
                if text[end] == "[":
                    in_class = True
                elif text[end] == "]":
                    in_class = False
                elif text[end] == "/" and not in_class:
                    break
                end += 1
            if end < length and text[end] == "/":
                _blank(skel, at + 1, end)
                at = end + 1
                previous = "/"
                continue
        if nested:
            if char == "{":
                depth += 1
            elif char == "}":
                if depth == 0:
                    return at
                depth -= 1
        if not char.isspace():
            previous = char
        at += 1
    return length


@dataclass(frozen=True)
class Views:
    """A source file three ways, all the same length so offsets agree: as written,
    without comments, and without comments or the contents of literals."""

    text: str
    code: str
    skeleton: str


def views_of(text: str) -> Views:
    code = list(text)
    skel = list(text)
    _scan(text, code, skel, 0, False)
    return Views(text, "".join(code), "".join(skel))


def matching(skeleton: str, opening: int, pair: str = "{}") -> int:
    """The index of the bracket closing the one at ``opening``."""
    depth = 0
    for at in range(opening, len(skeleton)):
        if skeleton[at] == pair[0]:
            depth += 1
        elif skeleton[at] == pair[1]:
            depth -= 1
            if depth == 0:
                return at
    raise ValueError(f"unbalanced {pair!r} from offset {opening}")


def tag_end(skeleton: str, opening: int) -> Tuple[int, bool]:
    """The index just past the ``>`` ending the tag at ``opening``, and whether it self-closes."""
    depth = 0
    for at in range(opening + 1, len(skeleton)):
        char = skeleton[at]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == ">" and depth == 0 and skeleton[at - 1] != "=":
            return at + 1, skeleton[at - 1] == "/"
    raise ValueError(f"unterminated tag at offset {opening}")


def element_extent(skeleton: str, opening: int, name: str) -> Tuple[int, int, bool]:
    """The span of the JSX element whose opening tag starts at ``opening``, and
    whether it has children."""
    end, closed = tag_end(skeleton, opening)
    if closed:
        return opening, end, False
    depth = 1
    for found in re.finditer(rf"<(/?){re.escape(name)}(?![\w.$])", skeleton[end:]):
        at = end + found.start()
        if found.group(1):
            depth -= 1
            if depth == 0:
                return opening, skeleton.index(">", at) + 1, True
        elif not tag_end(skeleton, at)[1]:
            depth += 1
    raise ValueError(f"<{name}> at offset {opening} is never closed")


@dataclass
class Chunk:
    """One top-level statement of a module."""

    module: str
    index: int
    start: int
    end: int
    names: Tuple[str, ...]

    @property
    def key(self) -> Key:
        return (self.module, self.index)


@dataclass
class Module:
    rel: str
    views: Views
    chunks: List[Chunk] = field(default_factory=list)
    local: Dict[str, int] = field(default_factory=dict)
    imports: Dict[str, Tuple[Optional[str], str, str]] = field(default_factory=dict)
    exports: Dict[str, Tuple[Optional[str], str]] = field(default_factory=dict)
    star_exports: List[str] = field(default_factory=list)


def ui_files() -> List[Path]:
    """Every module the app is built from: ``src/ui/src`` less tests and test helpers."""
    return sorted(
        path
        for path in UI_SOURCE.rglob("*")
        if path.suffix in (".ts", ".tsx")
        and not path.name.endswith(".d.ts")
        and "__tests__" not in path.parts
        and "test-utils" not in path.parts
        and ".test." not in path.name
    )


def resolve_specifier(importer: str, specifier: str) -> Optional[str]:
    """The ``src/ui/src``-relative file an import names, or None for a package."""
    if specifier.startswith("@/"):
        base = UI_SOURCE / specifier[2:]
    elif specifier.startswith("."):
        base = Path(os.path.normpath((UI_SOURCE / importer).parent / specifier))
    else:
        return None
    for candidate in (
        base.parent / f"{base.name}.tsx",
        base.parent / f"{base.name}.ts",
        base / "index.tsx",
        base / "index.ts",
        base,
    ):
        if candidate.is_file() and candidate.suffix in (".ts", ".tsx"):
            return str(candidate.relative_to(UI_SOURCE))
    return None


def _line_starts(
    skeleton: str, start: int, end: int, pattern: re.Pattern[str]
) -> List[int]:
    starts = []
    offset = start
    for line in skeleton[start:end].split("\n"):
        if pattern.match(line):
            starts.append(offset)
        offset += len(line) + 1
    return starts


def _binding_names(clause: str) -> Iterator[Tuple[str, str]]:
    """``(imported, local)`` for each value binding an import or export clause names."""
    clause = clause.strip()
    if clause.startswith("type "):
        return
    default, _, rest = clause.partition("{")
    default = default.strip().rstrip(",").strip()
    if default.startswith("* as "):
        yield ("*", default[5:].strip())
    elif default:
        yield ("default", default)
    if rest:
        for item in rest.rsplit("}", 1)[0].split(","):
            item = item.strip()
            if not item or item.startswith("type "):
                continue
            imported, _, local = item.partition(" as ")
            yield (imported.strip(), (local or imported).strip())


def parse_module(rel: str) -> Module:
    views = views_of((UI_SOURCE / rel).read_text(encoding="utf-8"))
    module = Module(rel, views)
    starts = _line_starts(views.skeleton, 0, len(views.skeleton), _STATEMENT_START_RE)
    for index, (start, end) in enumerate(zip(starts, starts[1:] + [len(views.text)])):
        head = views.code[start:end].strip()
        chunk = Chunk(rel, index, start, end, ())
        imported = _IMPORT_FROM_RE.match(head)
        reexported = _EXPORT_FROM_RE.match(head)
        listed = _EXPORT_LIST_RE.match(head)
        if head.startswith("import "):
            if imported:
                target = resolve_specifier(rel, imported.group("path"))
                for name, local in _binding_names(imported.group("clause")):
                    module.imports[local] = (target, name, imported.group("path"))
        elif reexported:
            target = resolve_specifier(rel, reexported.group("path"))
            clause = reexported.group("clause").strip()
            if clause == "*" and target:
                module.star_exports.append(target)
            for name, local in _binding_names(clause if clause != "*" else ""):
                module.exports[local] = (target, name)
        elif listed:
            for item in listed.group("names").split(","):
                local, _, exported = item.strip().partition(" as ")
                if local.strip() and not local.startswith("type "):
                    module.exports[(exported or local).strip()] = (None, local.strip())
        else:
            declared = _DECLARED_NAME_RE.match(head)
            if head.startswith("export default"):
                chunk.names = ("default",) + ((declared.group(1),) if declared else ())
            elif declared:
                chunk.names = (declared.group(1),)
            for name in chunk.names:
                module.local[name] = index
                if head.startswith("export"):
                    module.exports[name] = (None, name)
        module.chunks.append(chunk)
    return module


@_cached
def modules() -> Dict[str, Module]:
    found = {}
    for path in ui_files():
        rel = str(path.relative_to(UI_SOURCE))
        found[rel] = parse_module(rel)
    return found


def resolve_export(
    rel: str, name: str, seen: FrozenSet[Tuple[str, str]] = frozenset()
) -> Optional[Key]:
    """The statement ``rel`` exports as ``name``, through ``export default <name>;``."""
    if (rel, name) in seen or rel not in modules():
        return None
    seen = seen | {(rel, name)}
    module = modules()[rel]
    if name in module.exports:
        target, inner = module.exports[name]
        if target is not None:
            return resolve_export(target, inner, seen)
        if inner in module.local:
            chunk = module.chunks[module.local[inner]]
            alias = _ALIAS_RE.match(module.views.skeleton[chunk.start : chunk.end])
            if alias:
                return resolve_binding(rel, alias.group(1), seen)
            return chunk.key
        return resolve_binding(rel, inner, seen)
    for star in module.star_exports:
        found = resolve_export(star, name, seen)
        if found:
            return found
    return None


def resolve_binding(
    rel: str, name: str, seen: FrozenSet[Tuple[str, str]] = frozenset()
) -> Optional[Key]:
    """The statement a name used in ``rel`` refers to: its own, or an imported one."""
    module = modules()[rel]
    if name in module.local:
        return (rel, module.local[name])
    if name in module.imports:
        target, imported, _ = module.imports[name]
        if target is None or imported == "*":
            return None
        return resolve_export(target, imported, seen)
    return None


def chunk_of(key: Key) -> Chunk:
    return modules()[key[0]].chunks[key[1]]


def statement(rel: str, name: str) -> Key:
    found = (
        resolve_export(rel, name) if name == "default" else resolve_binding(rel, name)
    )
    if found is None:
        raise LookupError(f"{rel} declares no {name}")
    return found


def imported_from(rel: str, name: str) -> Optional[Tuple[str, str]]:
    """``(package, imported name)`` when ``name`` in ``rel`` is imported from a package."""
    entry = modules()[rel].imports.get(name)
    if entry and entry[0] is None and not entry[2].startswith("."):
        return (entry[2], entry[1])
    return None


def label(node: Node) -> str:
    chunk = chunk_of((node[0], node[1]))
    named = (
        [n for n in chunk.names if n != "default"]
        or list(chunk.names)
        or [f"#{node[1]}"]
    )
    suffix = {None: "", CHROME: "", ALWAYS: "()"}.get(node[2], f".{node[2]}")
    return f"{node[0]}::{named[0]}{suffix}"


@dataclass(frozen=True)
class Edge:
    """One name a node uses, where, the node it reaches, and the groups for which
    that use can happen when the node itself runs."""

    position: int
    name: str
    target: Node
    roles: FrozenSet[str]


@dataclass
class Inner:
    """One statement of a function's body (two-space indented, as prettier writes it).

    ``deferred`` is a function value (an arrow, ``function``, ``useCallback``) whose
    body runs only where its name is used. ``callee`` is the function a destructuring
    or binding statement calls, and ``bound`` maps each local it binds to the member
    of the result it takes (``*`` for the whole result).
    """

    start: int
    end: int
    bound: Dict[str, str]
    deferred: bool
    callee: Optional[str]
    callee_at: int
    is_return: bool


@dataclass
class Body:
    """A top-level statement's inner statements, and for a hook returning an object
    literal, the span of each returned member."""

    statements: List[Inner]
    names: Dict[str, int]
    members: Optional[Dict[str, Tuple[int, int]]]


def _split_top_level(
    skeleton: str, start: int, end: int, separator: str = ","
) -> List[Tuple[int, int]]:
    parts = []
    depth = 0
    begin = start
    at = start
    while at < end:
        char = skeleton[at]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0 and skeleton.startswith(separator, at):
            parts.append((begin, at))
            at += len(separator)
            begin = at
            continue
        at += 1
    parts.append((begin, end))
    return [(a, b) for a, b in parts if skeleton[a:b].strip()]


def _returned_object(skeleton: str, start: int, end: int) -> Optional[Tuple[int, int]]:
    """The inside of the object literal a ``return`` statement returns, directly or
    through ``useMemo(() => ({ ... }))``."""
    at = skeleton.index("return", start) + len("return")
    while at < end and skeleton[at].isspace():
        at += 1
    if skeleton.startswith("{", at):
        return at + 1, matching(skeleton, at)
    memo = re.match(r"useMemo\(\s*\(\)\s*=>\s*\(\s*\{", skeleton[at:end])
    if memo:
        brace = at + memo.end() - 1
        return brace + 1, matching(skeleton, brace)
    return None


def _pattern_names(skeleton: str, opening: int, closing: int) -> Dict[str, str]:
    """``{local: key}`` for each name a destructuring pattern binds."""
    names = {}
    for a, b in _split_top_level(skeleton, opening + 1, closing):
        entry = skeleton[a:b].split("=")[0].strip()
        if entry.startswith("..."):
            continue
        key, _, local = entry.partition(":")
        local = (local or key).strip()
        if re.fullmatch(r"[A-Za-z_$][\w$]*", local):
            names[local] = key.strip()
    return names


def _is_function_value(value: str) -> bool:
    return bool(
        value.startswith(
            (
                "useCallback(",
                "function",
                "async function",
                "memo(",
                "React.memo(",
                "forwardRef(",
                "React.forwardRef(",
            )
        )
        or _ARROW_HEAD_RE.match(value)
    )


@_cached
def body(key: Key) -> Body:
    chunk = chunk_of(key)
    skeleton = modules()[chunk.module].views.skeleton
    starts = _line_starts(skeleton, chunk.start, chunk.end, _INNER_START_RE)
    closing = skeleton.rfind("\n}", chunk.start, chunk.end)
    bounds = starts + [closing if starts and closing > starts[-1] else chunk.end]
    statements: List[Inner] = []
    names: Dict[str, int] = {}
    members: Optional[Dict[str, Tuple[int, int]]] = None
    hook = any(name.startswith("use") for name in chunk.names)
    for begin, finish in zip(bounds, bounds[1:]):
        text = skeleton[begin:finish]
        is_return = text.lstrip().startswith("return")
        if is_return and hook and members is None:
            literal = _returned_object(skeleton, begin, finish)
            if literal is not None:
                members = {}
                for a, b in _split_top_level(skeleton, *literal):
                    entry = skeleton[a:b].strip()
                    found = re.match(r"(?:async\s+)?([A-Za-z_$][\w$]*)", entry)
                    if entry.startswith("...") or not found:
                        members = None
                        break
                    members[found.group(1)] = (a, b)
        pattern = _INNER_PATTERN_RE.match(text)
        named = _INNER_NAME_RE.match(text)
        bound: Dict[str, str] = {}
        pattern_end = begin
        if pattern:
            opening = begin + pattern.end() - 1
            close = matching(
                skeleton, opening, "{}" if pattern.group(1) == "{" else "[]"
            )
            bound = _pattern_names(skeleton, opening, close)
            pattern_end = close + 1
        elif named:
            bound = {named.group(1): "*"}
            pattern_end = begin + named.end()
        rest = skeleton[pattern_end:finish]
        value = rest[rest.find("=") + 1 :].lstrip() if bound and "=" in rest else ""
        deferred = bool(
            text.lstrip().startswith(("function", "async function"))
            or (bound and _is_function_value(value))
        )
        callee = (
            _CALLEE_RE.match(skeleton, pattern_end) if bound and not deferred else None
        )
        statements.append(
            Inner(
                begin,
                finish,
                bound,
                deferred,
                callee.group(1) if callee else None,
                callee.start(1) if callee else -1,
                is_return,
            )
        )
        for name in bound:
            names[name] = len(statements) - 1
    return Body(statements, names, members if hook else None)


def is_hook(key: Key) -> bool:
    return body(key).members is not None


@_cached
def is_component(key: Key) -> bool:
    """A PascalCase statement whose value is a function: a React component."""
    chunk = chunk_of(key)
    named = [n for n in chunk.names if n != "default"]
    if not named or not re.fullmatch(r"[A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*", named[0]):
        return False
    head = modules()[chunk.module].views.skeleton[chunk.start : chunk.end].lstrip()
    if re.match(
        r"(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class)\b", head
    ):
        return True
    value = re.match(r"(?:export\s+)?(?:const|let)\s+[\w$]+\s*(?::[^=]+)?=\s*", head)
    return bool(value and _is_function_value(head[value.end() :]))


def target_nodes(target: Key, members: Optional[Set[str]]) -> List[Node]:
    """The nodes a use of ``target`` reaches: the whole statement, or a hook's
    always-run body and the members read (all of them for None)."""
    shape = body(target).members
    if shape is None:
        return [(target[0], target[1], None)]
    chosen = list(shape) if members is None else [m for m in members if m in shape]
    found: List[Node] = [(target[0], target[1], ALWAYS)]
    found.extend((target[0], target[1], m) for m in sorted(chosen))
    return found


def _members_used(
    skeleton: str, position: int, name: str, span: Tuple[int, int]
) -> Optional[Set[str]]:
    """The members a call ``name(...)`` at ``position`` reads from its result, or None
    when that cannot be told (all of them)."""
    if not skeleton[position + len(name) :].lstrip().startswith(("(", "<")):
        return None
    before = skeleton[max(span[0], position - 4000) : position]
    destructured = re.search(
        r"(?:const|let|var)\s*\{([^{}=]*)\}\s*(?::[^=]*)?=\s*(?:await\s+)?$", before
    )
    if destructured:
        if "..." in destructured.group(1):
            return None
        return {
            p.split(":")[0].strip()
            for p in destructured.group(1).split(",")
            if p.strip()
        }
    bound = re.search(
        r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]*)?=\s*(?:await\s+)?$",
        before,
    )
    if not bound:
        return None
    variable = bound.group(1)
    declared_at = position - len(before) + bound.start(1)
    used: Set[str] = set()
    for found in re.finditer(
        rf"(?<![\w$.]){re.escape(variable)}(?![\w$])(\??\.([A-Za-z_$][\w$]*))?",
        skeleton[span[0] : span[1]],
    ):
        if span[0] + found.start() == declared_at:
            continue
        if not found.group(1):
            return None
        used.add(found.group(2))
    return used


def _identifiers(skeleton: str, start: int, end: int) -> Iterator[Tuple[int, str]]:
    for match in _IDENT_RE.finditer(skeleton, start, end):
        at = match.start()
        if at and skeleton[at - 1] == "." and skeleton[at - 3 : at] != "...":
            continue
        if skeleton[at - 2 : at] == "</" or match.group(0) in _NOT_REFERENCES:
            continue
        if _KEY_AFTER_RE.match(skeleton, match.end()) and _KEY_BEFORE_RE.search(
            skeleton, max(0, at - 200), at
        ):
            continue
        yield at, match.group(0)


def evaluate(rel: str, expression: str, seen: FrozenSet[Key] = frozenset()) -> object:
    """A string or array-of-strings constant, as written in ``rel``."""
    expression = re.sub(
        r"\s+as\s+const\s*$", "", expression.strip().rstrip(";").strip()
    )
    if re.fullmatch(r"'[^']*'|\"[^\"]*\"", expression):
        return expression[1:-1]
    if expression.startswith("`") and expression.endswith("`"):
        return re.sub(
            r"\$\{([A-Za-z_$][\w$]*)\}",
            lambda m: str(evaluate_name(rel, m.group(1), seen)),
            expression[1:-1],
        )
    if expression.startswith("[") and expression.endswith("]"):
        return tuple(
            evaluate(rel, part, seen)
            for part in expression[1:-1].split(",")
            if part.strip()
        )
    if re.fullmatch(r"[A-Za-z_$][\w$]*", expression):
        return evaluate_name(rel, expression, seen)
    raise ValueError(f"cannot evaluate {expression!r} in {rel}")


def evaluate_name(rel: str, name: str, seen: FrozenSet[Key] = frozenset()) -> object:
    key = resolve_binding(rel, name)
    if key is None or key in seen:
        raise ValueError(f"{name} in {rel} is not a constant this reads")
    chunk = chunk_of(key)
    code = modules()[key[0]].views.code[chunk.start : chunk.end]
    found = re.match(
        r"^\s*(?:export\s+)?const\s+[\w$]+\s*(?::[^=]+)?=\s*([\s\S]*)$", code
    )
    if not found:
        raise ValueError(f"{name} in {rel} is not a constant this reads")
    return evaluate(key[0], found.group(1), seen | {key})


@_cached
def app_groups() -> Tuple[str, ...]:
    """The groups the app understands: ``APP_GROUPS`` in ``use-user-role.ts``."""
    groups = evaluate_name(USER_ROLE_HOOK, "APP_GROUPS")
    assert isinstance(groups, tuple) and groups
    return tuple(str(group) for group in groups)


_FLAG_TOKEN_RE = re.compile(
    r"\s*(\|\||&&|!==|===|=>|[!(),]|'[^']*'|[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)"
)


class _FlagParser:
    """Evaluates one ``use-user-role.ts`` flag for a user in exactly one group.

    Reads ``||``, ``&&``, ``!``, parentheses, other flags, ``groups.includes('X')``
    and ``groups.some((g) => ...)`` over ``g !== 'X'``, ``g === 'X'`` and
    ``APP_GROUPS.includes(g)``. Anything else raises, so a flag written another way is
    one the derivation declines to use rather than one it misreads.
    """

    def __init__(self, expression: str, group: str, flags: Dict[str, str]) -> None:
        self.tokens: List[str] = []
        at = 0
        expression = expression.strip()
        while at < len(expression):
            found = _FLAG_TOKEN_RE.match(expression, at)
            if not found:
                raise ValueError(f"unreadable flag {expression!r}")
            self.tokens.append(found.group(1))
            at = found.end()
        self.at = 0
        self.group = group
        self.flags = flags
        self.bound: Optional[str] = None

    def take(self, expected: Optional[str] = None) -> str:
        token = self.tokens[self.at]
        if expected is not None and token != expected:
            raise ValueError(f"expected {expected!r}, read {token!r}")
        self.at += 1
        return token

    def peek(self) -> Optional[str]:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def parse(self) -> bool:
        value = self.either()
        if self.peek() is not None:
            raise ValueError(f"trailing {self.peek()!r}")
        return value

    def either(self) -> bool:
        value = self.both()
        while self.peek() == "||":
            self.take()
            value = self.both() or value
        return value

    def both(self) -> bool:
        value = self.unary()
        while self.peek() == "&&":
            self.take()
            value = self.unary() and value
        return value

    def unary(self) -> bool:
        if self.peek() == "!":
            self.take()
            return not self.unary()
        return self.atom()

    def atom(self) -> bool:
        token = self.take()
        if token == "(":
            value = self.either()
            self.take(")")
            return value
        if token == "groups.includes":
            self.take("(")
            value = self.take().strip("'") == self.group
            self.take(")")
            return value
        if token == "APP_GROUPS.includes":
            self.take("(")
            subject = self.take()
            self.take(")")
            if subject != self.bound:
                raise ValueError(f"APP_GROUPS.includes({subject})")
            return self.group in app_groups()
        if token == "groups.some":
            self.take("(")
            self.take("(")
            self.bound = self.take()
            self.take(")")
            self.take("=>")
            value = self.either()
            self.bound = None
            self.take(")")
            return value
        if token == self.bound and self.peek() in ("!==", "==="):
            operator = self.take()
            other = self.take().strip("'")
            return (self.group != other) if operator == "!==" else (self.group == other)
        if token in self.flags:
            return _FlagParser(self.flags[token], self.group, self.flags).parse()
        raise ValueError(f"unreadable flag token {token!r}")


@_cached
def flag_roles() -> Dict[str, FrozenSet[str]]:
    """Each boolean flag ``useUserRole`` returns, as the groups for which it is true
    for a user in that group alone. A flag this cannot read is left out."""
    key = statement(USER_ROLE_HOOK, "default")
    chunk = chunk_of(key)
    code = modules()[USER_ROLE_HOOK].views.code[chunk.start : chunk.end]
    definitions = dict(re.findall(r"^  const (\w+) = ([^;]+);", code, re.M))
    returned = set(body(key).members or ())
    found: Dict[str, FrozenSet[str]] = {}
    for flag, expression in definitions.items():
        if flag not in returned:
            continue
        try:
            found[flag] = frozenset(
                group
                for group in app_groups()
                if _FlagParser(expression, group, definitions).parse()
            )
        except (ValueError, IndexError):
            continue
    return found


def everyone() -> FrozenSet[str]:
    return frozenset(app_groups())


@dataclass(frozen=True)
class Truth:
    """The groups for which a condition may be true, and may be false, for a user
    in that group alone. A part this cannot read may be either."""

    true: FrozenSet[str]
    false: FrozenSet[str]

    @property
    def exact(self) -> bool:
        return not (self.true & self.false) and (self.true | self.false) == everyone()


def _has_ternary(text: str) -> bool:
    depth = 0
    for at, char in enumerate(text):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif (
            char == "?"
            and depth == 0
            and text[at + 1 : at + 2] not in (".", "?")
            and text[at - 1 : at] != "?"
        ):
            return True
    return False


def truth(text: str, flags: Dict[str, Truth]) -> Truth:
    """Read a condition over the role locals ``flags`` names, three-valued: ``||``,
    ``&&``, ``!`` and parentheses over those locals; anything else is unknown."""
    text = text.strip()
    unknown = Truth(everyone(), everyone())
    if not text or _has_ternary(text):
        return unknown
    for separator in ("||", "&&"):
        parts = _split_top_level(text, 0, len(text), separator)
        if len(parts) > 1:
            values = [truth(text[a:b], flags) for a, b in parts]
            trues = [v.true for v in values]
            falses = [v.false for v in values]
            if separator == "||":
                return Truth(
                    frozenset().union(*trues),
                    frozenset(everyone()).intersection(*falses),
                )
            return Truth(
                frozenset(everyone()).intersection(*trues), frozenset().union(*falses)
            )
    if text.startswith("!") and not text.startswith("!="):
        inner = truth(text[1:], flags)
        return Truth(inner.false, inner.true)
    if text.startswith("(") and matching(text, 0, "()") == len(text) - 1:
        return truth(text[1:-1], flags)
    return flags.get(text, unknown)


@_cached
def returned_truth(key: Key) -> Optional[Truth]:
    """What a hook returning a condition over role flags returns, or None when its
    last statement returns something else."""
    shape = body(key)
    if shape.members is not None or not any(
        n.startswith("use") for n in chunk_of(key).names
    ):
        return None
    returns = [s for s in shape.statements if s.is_return]
    if not returns:
        return None
    skeleton = modules()[key[0]].views.skeleton
    text = skeleton[returns[-1].start : returns[-1].end].strip()
    expression = re.sub(r"^return\b", "", text).strip().rstrip(";")
    value = truth(expression, role_locals(key))
    return value if value != Truth(everyone(), everyone()) else None


@_cached
def role_locals(key: Key) -> Dict[str, Truth]:
    """The locals of a statement that carry a role condition: flags destructured from
    ``useUserRole()`` under their own name or renamed, a ``const`` bound to a hook
    that returns a condition over flags, and ``const`` conditions built from those."""
    hook = statement(USER_ROLE_HOOK, "default")
    if key == hook:
        return {}
    chunk = chunk_of(key)
    region = modules()[chunk.module].views.skeleton[chunk.start : chunk.end]
    found: Dict[str, Truth] = {}
    for taken in re.finditer(
        r"(?:const|let)\s*\{([^{}=]*)\}\s*=\s*([A-Za-z_$][\w$]*)\(\s*\)", region
    ):
        if resolve_binding(chunk.module, taken.group(2)) != hook:
            continue
        for part in taken.group(1).split(","):
            name, colon, local = part.partition(":")
            if name.strip() in flag_roles():
                roles = flag_roles()[name.strip()]
                found[(local if colon else name).strip()] = Truth(
                    roles, everyone() - roles
                )
    for bound in re.finditer(
        r"\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*(use[A-Za-z0-9_$]*)\(\s*\)\s*;", region
    ):
        target = resolve_binding(chunk.module, bound.group(2))
        if target and target != key:
            value = returned_truth(target)
            if value is not None:
                found[bound.group(1)] = value
    grew = bool(found)
    while grew:
        grew = False
        for derived in re.finditer(
            r"\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*([^;{}`]+?);", region
        ):
            if derived.group(1) in found:
                continue
            value = truth(derived.group(2), found)
            if value != Truth(everyone(), everyone()):
                found[derived.group(1)] = value
                grew = True
    return found


@dataclass(frozen=True)
class Gate:
    """A span of a statement that runs or renders only for some groups, and why."""

    start: int
    end: int
    roles: FrozenSet[str]
    reason: str


def _roles_attribute(rel: str, views: Views, start: int, end: int) -> FrozenSet[str]:
    span = _attribute(views.skeleton, views.code, start, end, "roles")
    if span is None:
        raise ValueError(f"a role guard at {rel}:{start} names no roles")
    value = evaluate(rel, views.code[span[0] : span[1]])
    if not isinstance(value, tuple):
        raise ValueError(f"the roles at {rel}:{start} are not a list")
    return frozenset(str(role) for role in value)


def _attribute(
    skeleton: str, code: str, start: int, end: int, name: str
) -> Optional[Tuple[int, int]]:
    """The span of an attribute's value: inside the quotes or the braces."""
    found = re.search(rf"\s{name}=([{{\"'])", skeleton[start:end])
    if not found:
        return None
    opening = start + found.start(1)
    if found.group(1) == "{":
        return opening + 1, matching(skeleton, opening)
    return opening + 1, code.index(found.group(1), opening + 1)


def _tags(key: Key) -> Iterator[Tuple[int, str]]:
    chunk = chunk_of(key)
    skeleton = modules()[chunk.module].views.skeleton
    for found in _TAG_RE.finditer(skeleton, chunk.start, chunk.end):
        yield found.start(), found.group(1)


@_cached
def wrapper_roles(key: Key) -> Optional[FrozenSet[str]]:
    """The roles of a component that renders its ``children`` only inside a role guard."""
    views = modules()[key[0]].views
    guard = statement(*ROLE_GUARD)
    for start, tag in _tags(key):
        if resolve_binding(key[0], tag) != guard:
            continue
        end, _ = tag_end(views.skeleton, start)
        if re.match(r"\s*\{\s*children\s*\}", views.skeleton[end:]):
            return _roles_attribute(key[0], views, start, end)
    return None


def _left_operand(skeleton: str, at: int, lower: int, stop_at_or: bool) -> str:
    """The expression left of an operator at ``at``, back to the nearest delimiter."""
    index = at - 1
    depth = 0
    while index >= lower:
        char = skeleton[index]
        if char in ")]":
            depth += 1
        elif char == "}":
            if depth == 0:
                break
            depth += 1
        elif char in "([{":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0:
            before = skeleton[index - 1] if index else ""
            after = skeleton[index + 1] if index + 1 < len(skeleton) else ""
            if char in ",;:" or (char == "?" and after not in ".?" and before != "?"):
                break
            if stop_at_or and char == "|" and before == "|":
                break
            if char == "=" and after not in "=>" and before not in "=!<>":
                break
            if char == ">" and before == "=":
                break
        index -= 1
    text = skeleton[index + 1 : at].strip()
    return re.sub(r"^(?:return|await)\b", "", text).strip()


def _operand_end(skeleton: str, at: int, limit: int) -> int:
    """The end of the single operand (a parenthesised or JSX expression, or a call
    chain) starting at ``at``."""
    while at < limit and skeleton[at].isspace():
        at += 1
    if at >= limit:
        return at
    if skeleton[at] == "!":
        return _operand_end(skeleton, at + 1, limit)
    if skeleton[at] == "(":
        end = matching(skeleton, at, "()") + 1
    elif skeleton[at] == "<":
        name = re.match(r"<([\w$.]*)", skeleton[at:])
        return (
            element_extent(skeleton, at, name.group(1))[1]
            if name and name.group(1)
            else at + 1
        )
    else:
        found = re.match(r"(?:await\s+)?[\w$]+", skeleton[at:limit])
        if not found:
            return at
        end = at + found.end()
    while end < limit:
        if skeleton[end] == "(":
            end = matching(skeleton, end, "()") + 1
        elif skeleton[end] == "[":
            end = matching(skeleton, end, "[]") + 1
        elif skeleton.startswith("?.", end) or skeleton[end] == ".":
            found = re.match(r"\??\.[\w$]+", skeleton[end:limit])
            if not found:
                break
            end += found.end()
        else:
            break
    return end


def _expression_end(skeleton: str, at: int, limit: int, stop_at_colon: bool) -> int:
    """The end of the expression starting at ``at``: the next delimiter at its own
    depth, or with ``stop_at_colon`` the ``:`` closing a ternary's middle branch."""
    while at < limit and skeleton[at].isspace():
        at += 1
    close = -1
    if at < limit and skeleton[at] == "(":
        close = matching(skeleton, at, "()") + 1
    elif at < limit and skeleton[at] == "<":
        name = re.match(r"<([\w$.]*)", skeleton[at:])
        if name and name.group(1):
            close = element_extent(skeleton, at, name.group(1))[1]
    if close >= 0:
        following = close
        while following < limit and skeleton[following].isspace():
            following += 1
        if stop_at_colon and following < limit and skeleton[following] == ":":
            return following
        if not stop_at_colon and (following >= limit or skeleton[following] in ",;)]}"):
            return close
    depth = 0
    nested = 0
    index = at
    while index < limit:
        char = skeleton[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return index
            depth -= 1
        elif depth == 0:
            after = skeleton[index + 1] if index + 1 < limit else ""
            before = skeleton[index - 1]
            if char == "?" and after not in ".?:" and before != "?":
                nested += 1
            elif char == ":":
                if nested:
                    nested -= 1
                elif stop_at_colon:
                    return index
            elif char in ",;":
                return index
        index += 1
    return limit


def _statement_end(skeleton: str, at: int, limit: int) -> int:
    while at < limit and skeleton[at].isspace():
        at += 1
    if at < limit and skeleton[at] == "{":
        return matching(skeleton, at) + 1
    end = _expression_end(skeleton, at, limit, False)
    return end + 1 if end < limit and skeleton[end] == ";" else end


def _exits(skeleton: str, start: int, end: int) -> bool:
    """Whether a branch is one ``return`` or ``throw`` and nothing else."""
    text = skeleton[start:end].strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1].strip()
    parts = _split_top_level(text, 0, len(text), ";")
    return len(parts) == 1 and bool(re.match(r"(?:return|throw)\b", text))


def _enclosing_block_end(skeleton: str, at: int, lower: int, upper: int) -> int:
    depth = 0
    for index in range(at - 1, lower - 1, -1):
        if skeleton[index] == "}":
            depth += 1
        elif skeleton[index] == "{":
            if depth == 0:
                return matching(skeleton, index)
            depth -= 1
    return upper


def _mentions(text: str, names: Set[str]) -> bool:
    return any(name in names for _, name in _identifiers(text, 0, len(text)))


@_cached
def gates(key: Key) -> Tuple[Gate, ...]:
    """The spans of a statement that run or render only for some groups.

    Inside a role guard, or a component that wraps its children in one; and, on the
    flags :func:`role_locals` finds, the right of ``cond && x``, both branches of
    ``cond ? a : b``, both branches of ``if (cond)``, and the rest of the block after
    ``if (cond) return``.
    """
    chunk = chunk_of(key)
    views = modules()[chunk.module].views
    skeleton = views.skeleton
    guard = statement(*ROLE_GUARD)
    found: List[Gate] = []
    for start, tag in _tags(key):
        target = resolve_binding(chunk.module, tag)
        if target is None:
            continue
        if target == guard:
            end, _ = tag_end(skeleton, start)
            roles, reason = (
                _roles_attribute(chunk.module, views, start, end),
                f"<{tag} roles>",
            )
        else:
            wrapped = wrapper_roles(target)
            if wrapped is None:
                continue
            roles, reason = (
                wrapped,
                f"<{tag}>, which wraps its children in a role guard",
            )
        found.append(
            Gate(start, element_extent(skeleton, start, tag)[1], roles, reason)
        )
    flags = role_locals(key)
    if not flags:
        return tuple(found)
    names = set(flags)
    all_roles = everyone()
    for start, tag in _tags(key):
        end, _ = tag_end(skeleton, start)
        disabled = _attribute(skeleton, views.code, start, end, "disabled")
        if disabled is None or views.code[disabled[0] - 1] != "{":
            continue
        condition = skeleton[disabled[0] : disabled[1]]
        if not _mentions(condition, names):
            continue
        value = truth(condition, flags)
        if value.false == all_roles:
            continue
        for handler in re.finditer(r"\son[A-Z][\w$]*=\{", skeleton[start:end]):
            opening = start + handler.end() - 1
            found.append(
                Gate(
                    opening,
                    matching(skeleton, opening) + 1,
                    value.false,
                    f"<{tag} disabled={{{condition.strip()}}}>",
                )
            )
    for match in re.finditer(r"&&", skeleton[chunk.start : chunk.end]):
        at = chunk.start + match.start()
        condition = _left_operand(skeleton, at, chunk.start, True)
        if not _mentions(condition, names):
            continue
        value = truth(condition, flags)
        if value.true != all_roles:
            found.append(
                Gate(
                    at + 2,
                    _operand_end(skeleton, at + 2, chunk.end),
                    value.true,
                    f"{condition} &&",
                )
            )
    for match in re.finditer(r"(?<![?])\?(?![.?:])", skeleton[chunk.start : chunk.end]):
        at = chunk.start + match.start()
        condition = _left_operand(skeleton, at, chunk.start, False)
        if not _mentions(condition, names):
            continue
        value = truth(condition, flags)
        colon = _expression_end(skeleton, at + 1, chunk.end, True)
        if colon >= chunk.end or skeleton[colon] != ":":
            continue
        if value.true != all_roles:
            found.append(Gate(at + 1, colon, value.true, f"{condition} ?"))
        if value.false != all_roles:
            end = _expression_end(skeleton, colon + 1, chunk.end, False)
            found.append(Gate(colon + 1, end, value.false, f"{condition} ? … :"))
    for match in re.finditer(r"\bif\s*\(", skeleton[chunk.start : chunk.end]):
        opening = chunk.start + match.end() - 1
        closing = matching(skeleton, opening, "()")
        condition = skeleton[opening + 1 : closing]
        if not _mentions(condition, names):
            continue
        value = truth(condition, flags)
        then_end = _statement_end(skeleton, closing + 1, chunk.end)
        if value.true != all_roles:
            found.append(
                Gate(closing + 1, then_end, value.true, f"if ({condition.strip()})")
            )
        rest = skeleton[then_end : chunk.end]
        if re.match(r"\s*else\b", rest):
            else_start = then_end + rest.index("else") + 4
            if value.false != all_roles:
                found.append(
                    Gate(
                        else_start,
                        _statement_end(skeleton, else_start, chunk.end),
                        value.false,
                        f"else of if ({condition.strip()})",
                    )
                )
        elif _exits(skeleton, closing + 1, then_end) and value.false != all_roles:
            block_end = _enclosing_block_end(
                skeleton, chunk.start + match.start(), chunk.start, chunk.end
            )
            found.append(
                Gate(
                    then_end,
                    block_end,
                    value.false,
                    f"after if ({condition.strip()}) return",
                )
            )
    return tuple(found)


def roles_at(key: Key, position: int, roles: FrozenSet[str]) -> FrozenSet[str]:
    """``roles`` less the groups a gate around ``position`` in the statement excludes."""
    for gate in gates(key):
        if gate.start <= position < gate.end:
            roles = roles & gate.roles
    return roles


@_cached
def _dependency_spans(key: Key) -> Tuple[Tuple[int, int], ...]:
    """The dependency arrays of the React hooks a statement calls: names there are
    compared, never called."""
    chunk = chunk_of(key)
    skeleton = modules()[chunk.module].views.skeleton
    spans = []
    for found in re.finditer(
        r"\buse(?:Effect|LayoutEffect|Callback|Memo|ImperativeHandle)\s*\(",
        skeleton[chunk.start : chunk.end],
    ):
        opening = chunk.start + found.end() - 1
        try:
            closing = matching(skeleton, opening, "()")
        except ValueError:
            continue
        arguments = _split_top_level(skeleton, opening + 1, closing)
        if len(arguments) > 1:
            last = arguments[-1]
            text = skeleton[last[0] : last[1]].strip()
            if text.startswith("["):
                spans.append(last)
    return tuple(spans)


def _entries(node: Node) -> List[Tuple[int, int]]:
    """The spans of a node that run whenever it does."""
    key = (node[0], node[1])
    chunk = chunk_of(key)
    shape = body(key)
    if node[2] == ALWAYS:
        return [
            (s.start, s.end)
            for s in shape.statements
            if not s.deferred and not s.is_return
        ]
    if node[2] not in (None, CHROME):
        assert shape.members is not None
        return [shape.members[node[2]]]
    spans: List[Tuple[int, int]] = []
    at = chunk.start
    for inner in shape.statements:
        if inner.deferred:
            spans.append((at, inner.start))
            at = inner.end
    spans.append((at, chunk.end))
    return [(a, b) for a, b in spans if b > a]


@dataclass(frozen=True)
class Flow:
    """What a node reaches and sends when it runs, each with the groups for which
    that can happen."""

    edges: Tuple[Edge, ...]
    calls: Tuple[Tuple[str, FrozenSet[str]], ...]
    links: Tuple[Tuple[str, FrozenSet[str]], ...]


@_cached
def flow(node: Node) -> Flow:
    """Follow a node's source from its entry spans: a function statement it names
    runs with the groups of the places it is named, and every name and call is
    narrowed by the gates around it."""
    key = (node[0], node[1])
    chunk = chunk_of(key)
    module = modules()[chunk.module]
    skeleton = module.views.skeleton
    code = module.views.code
    shape = body(key)
    excluded = (
        [r.element for r in routes_in(key) if r.element] if node[2] == CHROME else []
    )
    excluded += list(_dependency_spans(key))
    callees = {s.callee_at: s for s in shape.statements if s.callee}
    masks: Dict[int, FrozenSet[str]] = {}
    reached: Dict[Tuple[int, Node], Tuple[str, FrozenSet[str]]] = {}
    sent: Dict[str, FrozenSet[str]] = {}
    linked: Dict[str, FrozenSet[str]] = {}

    def outside(at: int) -> bool:
        return not any(a <= at < b for a, b in excluded)

    def add(at: int, name: str, target: Node, roles: FrozenSet[str]) -> None:
        held = reached.get((at, target))
        reached[(at, target)] = (name, (held[1] if held else frozenset()) | roles)

    pending = [(span, everyone()) for span in _entries(node)]
    while pending:
        (start, end), mask = pending.pop()
        for found in OP_RE.finditer(code, start, end):
            roles = roles_at(key, found.start(), mask)
            if found.group(1) != "subscription" and roles and outside(found.start()):
                sent[found.group(2)] = sent.get(found.group(2), frozenset()) | roles
        for found in _QUOTED_RE.finditer(code, start, end):
            literal = found.group(1) or found.group(2)
            roles = roles_at(key, found.start(), mask)
            if literal in function_url_routes() and roles and outside(found.start()):
                sent[literal] = sent.get(literal, frozenset()) | roles
        for found in _HREF_RE.finditer(skeleton, start, end):
            roles = roles_at(key, found.start(), mask)
            route = _route_of(chunk.module, skeleton, code, found.end(), found.group(1))
            if route and roles and outside(found.start()):
                linked[route] = linked.get(route, frozenset()) | roles
        for at, name in _identifiers(skeleton, start, end):
            if name in chunk.names or not outside(at):
                continue
            roles = roles_at(key, at, mask)
            if not roles:
                continue
            index = shape.names.get(name)
            if index is not None:
                inner = shape.statements[index]
                if inner.deferred:
                    grown = masks.get(index, frozenset()) | roles
                    if grown != masks.get(index):
                        masks[index] = grown
                        pending.append(((inner.start, inner.end), grown))
                    continue
                if inner.callee and not (inner.start <= at < inner.callee_at):
                    target = resolve_binding(chunk.module, inner.callee)
                    if target and is_hook(target):
                        member = inner.bound[name]
                        if member == "*":
                            dotted = re.match(
                                r"\??\.([A-Za-z_$][\w$]*)", skeleton[at + len(name) :]
                            )
                            chosen: Optional[Set[str]] = (
                                {dotted.group(1)} if dotted else None
                            )
                        else:
                            chosen = {member}
                        for target_node in target_nodes(target, chosen):
                            if target_node[2] != ALWAYS:
                                add(at, name, target_node, roles)
                continue
            if at in callees:
                target = resolve_binding(chunk.module, name)
                if target:
                    for target_node in target_nodes(target, set()):
                        add(at, name, target_node, roles)
                continue
            entry = module.imports.get(name)
            if entry and entry[1] == "*":
                for other in modules()[entry[0]].chunks if entry[0] else []:
                    for target_node in target_nodes(other.key, None):
                        add(at, name, target_node, roles)
                continue
            target = resolve_binding(chunk.module, name)
            if target and target != key:
                members = _members_used(skeleton, at, name, (chunk.start, chunk.end))
                for target_node in target_nodes(target, members):
                    add(at, name, target_node, roles)
    return Flow(
        tuple(
            Edge(at, name, target, roles)
            for (at, target), (name, roles) in sorted(
                reached.items(), key=lambda item: (item[0][0], str(item[0][1]))
            )
        ),
        tuple(sorted(sent.items())),
        tuple(sorted(linked.items())),
    )


def edges(node: Node) -> Tuple[Edge, ...]:
    return flow(node).edges


_HREF_RE = re.compile(r"\bhref(:\s*|=)")


def _route_of(
    rel: str, skeleton: str, code: str, at: int, separator: str
) -> Optional[str]:
    """The in-app path an ``href`` at ``at`` names, when it is a constant this reads."""
    if separator == "=":
        if skeleton[at : at + 1] == "{":
            expression = code[at + 1 : matching(skeleton, at)]
        elif skeleton[at : at + 1] in "'\"":
            expression = code[at : code.index(code[at], at + 1) + 1]
        else:
            return None
    else:
        expression = code[at : _expression_end(skeleton, at, len(skeleton), False)]
    try:
        value = evaluate(rel, expression)
    except (ValueError, LookupError):
        return None
    if not isinstance(value, str) or not value.startswith("#/"):
        return None
    return value[1:].split("?")[0]


@dataclass
class Route:
    """One router ``<Route>``: where its tag sits, its path, and its element's span."""

    start: int
    path: Optional[str]
    element: Optional[Tuple[int, int]]
    parent: Optional[int] = None


def _router_tags(key: Key, imported: str) -> List[int]:
    """Where a statement opens a ``react-router-dom`` tag of that name."""
    return [
        at
        for at, tag in _tags(key)
        if imported_from(key[0], tag) == (ROUTER_PACKAGE, imported)
    ]


@_cached
def routes_in(key: Key) -> Tuple[Route, ...]:
    """Every router ``<Route>`` in a statement, each with its enclosing route."""
    chunk = chunk_of(key)
    views = modules()[chunk.module].views
    found: List[Route] = []
    for start in _router_tags(key, "Route"):
        end, _ = tag_end(views.skeleton, start)
        path_span = _attribute(views.skeleton, views.code, start, end, "path")
        path: Optional[str] = None
        if path_span:
            raw = views.code[path_span[0] : path_span[1]]
            quoted = views.code[path_span[0] - 1] in "'\""
            path = raw if quoted else str(evaluate(chunk.module, raw))
        found.append(
            Route(
                start,
                path,
                _attribute(views.skeleton, views.code, start, end, "element"),
            )
        )
    for index, route in enumerate(found):
        enclosing = [
            other
            for other, candidate in enumerate(found)
            if other != index
            and candidate.element
            and candidate.element[0] <= route.start < candidate.element[1]
        ]
        if enclosing:
            route.parent = max(enclosing, key=lambda other: found[other].start)
    return tuple(found)


@_cached
def is_container(key: Key) -> bool:
    """Whether a statement renders a router ``<Routes>``."""
    return bool(_router_tags(key, "Routes"))


@_cached
def renders_routes_only_without_children(key: Key) -> bool:
    """Whether every ``<Routes>`` a container renders is the fallback of ``children ||``."""
    chunk = chunk_of(key)
    skeleton = modules()[chunk.module].views.skeleton
    opened = _router_tags(key, "Routes")
    tags = {tag for at, tag in _tags(key) if at in opened}
    fallback = sum(
        len(
            re.findall(
                _CHILDREN_FALLBACK_RE.format(tag=re.escape(tag)),
                skeleton[chunk.start : chunk.end],
            )
        )
        for tag in tags
    )
    return bool(opened) and fallback == len(opened)


def join_path(base: str, path: Optional[str]) -> str:
    stem = base[:-2] if base.endswith("/*") else base.rstrip("*").rstrip("/")
    if path is None:
        return stem or "/"
    if path.startswith("/"):
        return path
    return f"{stem}/{path}" if path else stem


#: A node a page renders, the groups that reach it there, and the component that
#: renders it.
Root = Tuple[Node, FrozenSet[str], str]
SHELL = "(app shell)"


@dataclass
class Page:
    """One leaf route: its path, the groups its element renders for, its roots, and the
    route containers it was expanded through."""

    path: str
    roles: FrozenSet[str]
    roots: List[Root]
    containers: Tuple[Key, ...] = ()


def _owner(node: Node, owner: str) -> str:
    return label(node) if is_component((node[0], node[1])) else owner


def _expand_container(
    key: Key, base: str, roles: FrozenSet[str], chrome: List[Root]
) -> Iterator[Page]:
    owner = label((key[0], key[1], None))
    own = [
        (edge.target, granted, _owner(edge.target, owner))
        for edge in edges((key[0], key[1], CHROME))
        for granted in [edge.roles & roles]
        if granted
    ]
    for index, route in enumerate(routes_in(key)):
        if route.parent is None:
            for page in _expand_route(key, index, base, roles, chrome + own):
                page.containers = (key,) + page.containers
                yield page


def _expand_route(
    key: Key, index: int, base: str, roles: FrozenSet[str], chrome: List[Root]
) -> Iterator[Page]:
    found = routes_in(key)
    route = found[index]
    path = join_path(base, route.path)
    roles = roles_at(key, route.start, roles)
    if not roles or route.element is None:
        return
    owner = label((key[0], key[1], None))
    inside = [
        (edge, granted)
        for edge in edges((key[0], key[1], None))
        if route.element[0] <= edge.position < route.element[1]
        for granted in [edge.roles & roles]
        if granted
    ]
    children = [
        other for other, candidate in enumerate(found) if candidate.parent == index
    ]
    if children:
        nested = [found[c].element for c in children]
        extra = [
            (edge.target, granted, _owner(edge.target, owner))
            for edge, granted in inside
            if not any(span and span[0] <= edge.position < span[1] for span in nested)
        ]
        for child in children:
            yield from _expand_route(key, child, path, roles, chrome + extra)
        return
    skeleton = modules()[key[0]].views.skeleton
    containers: List[Tuple[Key, FrozenSet[str]]] = []
    content: List[Root] = []
    for edge, granted in inside:
        target: Key = (edge.target[0], edge.target[1])
        rendered = skeleton[edge.position - 1] == "<"
        if rendered and edge.target[2] is None and is_container(target):
            if element_extent(skeleton, edge.position - 1, edge.name)[
                2
            ] and renders_routes_only_without_children(target):
                content.append(
                    ((target[0], target[1], CHROME), granted, label(edge.target))
                )
            else:
                containers.append((target, granted))
            continue
        content.append((edge.target, granted, _owner(edge.target, owner)))
    if containers:
        for target, granted in containers:
            yield from _expand_container(target, path, granted, chrome + content)
        return
    reached = (
        frozenset().union(*(granted for _, granted, _ in content)) if content else roles
    )
    yield Page(path, reached, chrome + content)


State = Tuple[Node, str]


@dataclass
class Walk:
    """Every (node, owning component) reached, the groups reaching it, the state it was
    first reached from, and the route containers it stopped at."""

    roles: Dict[State, FrozenSet[str]]
    parents: Dict[State, Optional[State]]
    containers: Dict[Key, FrozenSet[str]]


def walk(roots: List[Root], stop_at_containers: bool) -> Walk:
    result = Walk({}, {}, {})
    pending: List[State] = []
    for node, roles, owner in roots:
        state = (node, owner)
        if roles - result.roles.get(state, frozenset()):
            result.roles[state] = result.roles.get(state, frozenset()) | roles
            result.parents.setdefault(state, None)
            pending.append(state)
    while pending:
        state = pending.pop(0)
        node, owner = state
        held = result.roles[state]
        for edge in edges(node):
            granted = held & edge.roles
            if not granted:
                continue
            target = edge.target
            key = (target[0], target[1])
            if target[2] is None and is_container(key):
                if renders_routes_only_without_children(key):
                    target = (key[0], key[1], CHROME)
                elif stop_at_containers:
                    result.containers[key] = (
                        result.containers.get(key, frozenset()) | granted
                    )
                    continue
            successor = (target, _owner(target, owner))
            if granted - result.roles.get(successor, frozenset()):
                result.roles[successor] = (
                    result.roles.get(successor, frozenset()) | granted
                )
                result.parents.setdefault(successor, state)
                pending.append(successor)
    return result


def _chain(found: Walk, state: State) -> Tuple[str, ...]:
    chain = []
    at: Optional[State] = state
    while at is not None:
        chain.append(label(at[0]))
        at = found.parents[at]
    return tuple(reversed(chain))


@_cached
def shell() -> Walk:
    """What rendering reaches from the app's root before the first route container."""
    root: Node = (*statement(*APP_ROOT), None)
    return walk([(root, everyone(), label(root))], True)


@_cached
def pages() -> Tuple[Page, ...]:
    """Every leaf route of the app."""
    found: List[Page] = []
    for key, roles in sorted(shell().containers.items()):
        found.extend(_expand_container(key, "", roles, []))
    return tuple(found)


@_cached
def expectations() -> Dict[str, object]:
    return yaml.safe_load(RBAC_EXPECTATIONS.read_text(encoding="utf-8"))


def admitted(groups: object) -> FrozenSet[str]:
    """The groups an expectations-file ``groups`` value admits."""
    if groups in ("ANY", "ANY_GROUP"):
        return everyone()
    if groups == "IAM_ONLY":
        return frozenset()
    if isinstance(groups, list):
        return frozenset(str(group) for group in groups)
    raise ValueError(f"unrecognised groups {groups!r}")


@_cached
def function_url_routes() -> Dict[str, FrozenSet[str]]:
    """``{path: groups}`` for each Function URL route the expectations file declares.

    Routes that share a path keep only the groups every one of them admits, since a
    page's quoted path does not say which method it sends; a collision can only
    tighten the gate.
    """
    found: Dict[str, FrozenSet[str]] = {}
    endpoints = expectations().get("function_url_endpoints") or {}
    assert isinstance(endpoints, dict)
    for endpoint in endpoints.values():
        for route, entry in (endpoint.get("routes") or {}).items():
            _, _, path = route.partition(" ")
            assert path, f"a Function URL route is 'METHOD /path', not {route!r}"
            groups = admitted(entry["groups"])
            found[path] = found[path] & groups if path in found else groups
    return found


def operation_groups(operation: str) -> Optional[FrozenSet[str]]:
    """The groups the expectations file admits for an operation or Function URL route,
    or None when it does not declare it."""
    if operation in function_url_routes():
        return function_url_routes()[operation]
    entries = expectations()["operations"]
    assert isinstance(entries, dict)
    if operation not in entries:
        return None
    return admitted(entries[operation]["groups"])


@dataclass(frozen=True)
class Call:
    """An operation a page can send: the component it is sent under, the node sending
    it, the groups that reach the send, and one path there."""

    operation: str
    owner: str
    sender: str
    roles: FrozenSet[str]
    chain: Tuple[str, ...]


def calls_of(found: Walk) -> Tuple[Call, ...]:
    """Each operation a walk sends, once per owning component, with every group that
    reaches it and the first path found there. A shared GraphQL document is reported
    as sent by the statement that names it."""
    collected: Dict[Tuple[str, str], Call] = {}
    for state, held in found.roles.items():
        node, owner = state
        for operation, roles in flow(node).calls:
            granted = held & roles
            if not granted:
                continue
            entry = collected.get((owner, operation))
            if entry is None:
                parent = found.parents.get(state)
                sender = (
                    parent[0] if parent and node[0].startswith("graphql/") else node
                )
                collected[(owner, operation)] = Call(
                    operation, owner, label(sender), granted, _chain(found, state)
                )
            else:
                collected[(owner, operation)] = dataclasses.replace(
                    entry, roles=entry.roles | granted
                )
    return tuple(call for _, call in sorted(collected.items()))


@_cached
def page_calls() -> Tuple[Tuple[str, Tuple[Call, ...]], ...]:
    """Each page's path and the calls it can send, the app shell first as its own page."""
    found = [(SHELL, calls_of(shell()))]
    for page in pages():
        found.append((page.path, calls_of(walk(page.roots, False))))
    return tuple(found)


@dataclass(frozen=True)
class Mismatch:
    """A group that reaches a page, which can send an operation that refuses the group."""

    path: str
    role: str
    operation: str
    owner: str
    sender: str
    chain: Tuple[str, ...]


@_cached
def mismatches() -> Tuple[Mismatch, ...]:
    """Every (page, role, operation) a role reaches and the operation refuses."""
    found: List[Mismatch] = []
    for path, calls in page_calls():
        for call in calls:
            groups = operation_groups(call.operation)
            for role in sorted(call.roles - groups) if groups is not None else []:
                found.append(
                    Mismatch(
                        path, role, call.operation, call.owner, call.sender, call.chain
                    )
                )
    return tuple(found)


def expanded_containers() -> Set[Key]:
    """Every route container some page was expanded through."""
    return {key for page in pages() for key in page.containers}


@_cached
def pages_by_path() -> Dict[str, FrozenSet[str]]:
    """``{path: groups}`` over every page, both shells and the signed-out one together."""
    found: Dict[str, FrozenSet[str]] = {}
    for page in pages():
        found[page.path] = found.get(page.path, frozenset()) | page.roles
    return found


#: The component that draws the side navigation for every page that has one.
NAVIGATION = ("components/genaiidp-layout/navigation.tsx", "default")


@_cached
def navigation_links() -> Dict[str, FrozenSet[str]]:
    """``{path: groups}`` for each in-app link the side navigation renders, and the
    groups it renders the link for."""
    root: Node = (*statement(*NAVIGATION), None)
    found = walk([(root, everyone(), label(root))], False)
    links: Dict[str, FrozenSet[str]] = {}
    for (node, _), held in found.roles.items():
        for route, roles in flow(node).links:
            if held & roles:
                links[route] = links.get(route, frozenset()) | (held & roles)
    return links


def _pattern(path: str) -> Tuple[re.Pattern[str], int]:
    """A page path as a regular expression, and how many of its segments are fixed."""
    segments = [s for s in path.split("/") if s]
    parts, fixed = [], 0
    for segment in segments:
        if segment == "*":
            parts.append("(?:/.*)?")
        elif segment.startswith(":"):
            parts.append("/[^/]+")
        else:
            parts.append("/" + re.escape(segment))
            fixed += 1
    return re.compile("^" + "".join(parts) + "/?$"), fixed


def page_for(route: str) -> Optional[str]:
    """The page path a link to ``route`` lands on: the matching page with the most
    fixed segments, as the router ranks them."""
    best: Optional[Tuple[int, str]] = None
    for page in pages():
        pattern, fixed = _pattern(page.path)
        if pattern.match(route) and (best is None or fixed > best[0]):
            best = (fixed, page.path)
    return best[1] if best else None


@_cached
def navigation_pages() -> Dict[str, FrozenSet[str]]:
    """``{page path: groups}`` for each page the side navigation links, per group."""
    found: Dict[str, FrozenSet[str]] = {}
    for route, roles in navigation_links().items():
        page = page_for(route)
        if page:
            found[page] = found.get(page, frozenset()) | roles
    return found
