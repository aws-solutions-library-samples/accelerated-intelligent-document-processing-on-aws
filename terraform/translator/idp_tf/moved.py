"""``moved`` blocks that keep a resource's state when its address changes.

A Terraform address is ``[module.<nested stack>.]<type>.<snake logical id>``.
Two template changes move a resource to a new address without changing what it
is: a nested stack moving or being renamed, and a resource moving between
nested stacks. A logical-id rename changes the address too. Without a ``moved``
block Terraform plans each of these as a delete and a create, which for a
bucket, a table or a user pool loses its data (``idp-cli deploy --terraform``
refuses such a plan; ``statefulAddresses``).

The translator records, in ``idp-terraform.json``, every resource's identity:
its nested-stack path, logical id and type, and every Terraform address it
became (a bucket becomes the bucket and one resource per configuration block).
Given the previous release's manifest it pairs each previous resource with its
current one and writes ``moved.tf``:

- by identity: the same nested-stack path and logical id, whose addresses
  differ only because a nested stack's address changed;
- through ``renames.yaml``: a declared rename of a logical id or a nested-stack
  path, which cannot be inferred;
- by inference: a logical id and type that left one nested stack and appear in
  exactly one other, and nowhere else on either side.

A role's inline policies are paired by name rather than by address: an
inline policy is identified by its role and its name, and its address is
derived from the name (``aws_mappers.inline_policy_label``). Modules before
format 3 labelled them by position (``<role>_<n>``) and record no names, so for
those the names are read from the previous module's own files
(``--previous-module``); each positional address moves to the address that now
holds the same name, which Terraform then updates in place. The previous
module's files also say which of its stacks it called with ``count``, which is
how the source end of a move between modules is keyed (:func:`place_moves`).

A resource whose Terraform type changed cannot be moved (the state formats
differ) and is reported instead; the plan guard is what stops it. Moves are
kept in the manifest and written again by every later release, so a deployment
that skips releases still follows every move.

A rename marked ``forget_old: true`` is not a move. It is for a custom
resource whose old handler must never receive a Delete (the old release's
Delete is destructive) and whose new resource must receive a Create rather
than an Update (a ``moved`` block gives it the old state, so it gets an
Update). Such an entry produces no ``moved`` block. It produces one ``removed``
block per old ``aws_lambda_invocation`` address, always with
``lifecycle { destroy = false }``: without that sub-block Terraform reads
``removed`` as ``destroy = true`` and sends the old Delete, with no warning,
while OpenTofu reads it as a forget (measured on Terraform 1.7.5 and 1.17.1
and OpenTofu 1.7.10 to 1.13.9). OpenTofu accepts the sub-block from 1.10.0.
The forgotten addresses are kept in the manifest (``forgottenAddresses``) and
written again by every later release, as moves are, so a deployment that
skips releases is still covered; a block naming an address absent from state
is a no-op.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .hcl import snake

RENAMES_FILE = Path(__file__).resolve().parents[1] / "renames.yaml"


@dataclass
class MoveResult:
    moves: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def identity(entry: dict[str, Any]) -> str:
    return (
        f"{entry['stack']}/{entry['logicalId']}"
        if entry["stack"]
        else entry["logicalId"]
    )


def load_renames(path: Path = RENAMES_FILE) -> dict[str, dict[str, str]]:
    """``{old identity: entry}`` from the rename table."""
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    out: dict[str, dict[str, str]] = {}
    for entry in data.get("renames") or []:
        missing = {"from", "to", "reason", "since"} - set(entry)
        if missing:
            raise ValueError(f"{path}: rename entry {entry} lacks {sorted(missing)}")
        if not isinstance(entry["since"], str):
            # `since: 0.10` is the number 0.1 to YAML.
            raise ValueError(
                f"{path}: {entry['from']}: since is {entry['since']!r}; quote it, "
                'as in since: "0.7.0"'
            )
        if entry["from"] in out:
            raise ValueError(f"{path}: {entry['from']} is renamed twice")
        if any(e["to"] == entry["to"] for e in out.values()):
            # Two resources cannot become one, and original_identity follows a
            # `to` back to exactly one `from`.
            raise ValueError(f"{path}: two entries rename to {entry['to']}")
        if not isinstance(entry.get("forget_old", False), bool):
            raise ValueError(
                f"{path}: {entry['from']}: forget_old is "
                f"{entry['forget_old']!r}, not true or false"
            )
        out[entry["from"]] = entry
    return out


def is_forget(entry: dict[str, Any]) -> bool:
    """Whether a rename entry forgets the old resource rather than moving it."""
    return entry.get("forget_old") is True


_POLICY_BLOCK = re.compile(
    r'^resource "aws_iam_role_policy" "([A-Za-z0-9_-]+)" \{\n(.*?)^\}', re.M | re.S
)
_TOP_LEVEL_NAME = re.compile(r"^  name\s*=\s*(.+?)\s*$", re.M)
POSITIONAL_POLICY = re.compile(r"^aws_iam_role_policy\.([a-z0-9_]+)_[0-9]+$")


def inline_policy_names(text: str, prefix: str = "") -> dict[str, str]:
    """``{address: name expression}`` for every ``aws_iam_role_policy`` in
    ``text``, read from the block's top-level ``name`` argument."""
    out = {}
    for label, body in _POLICY_BLOCK.findall(text):
        m = _TOP_LEVEL_NAME.search(body)
        if m:
            out[f"{prefix}aws_iam_role_policy.{label}"] = m.group(1)
    return out


def _module_files(source: Path) -> dict[tuple[str, ...], list[str]]:
    """The ``.tf`` files of a generated module tree (a directory or the
    published zip), keyed by the module path that holds them. A nested module
    ``x`` is ``modules/x/`` and is called as ``module.x``.

    Raises ``OSError``, ``zipfile.BadZipFile`` or ``UnicodeDecodeError`` for a
    source that is missing or is not a module tree."""
    files: dict[str, str] = {}
    if source.is_dir():
        for f in source.rglob("*.tf"):
            files[f.relative_to(source).as_posix()] = f.read_text()
    else:
        with zipfile.ZipFile(io.BytesIO(source.read_bytes())) as zf:
            for n in zf.namelist():
                if n.endswith(".tf"):
                    files[n] = zf.read(n).decode()
    out: dict[tuple[str, ...], list[str]] = {}
    for rel, text in files.items():
        parts = rel.split("/")[:-1]
        if len(parts) % 2 or any(p != "modules" for p in parts[::2]):
            continue
        out.setdefault(tuple(parts[1::2]), []).append(text)
    return out


def module_policy_names(source: Path) -> dict[str, str]:
    """Every inline policy name in a generated module tree (a directory or the
    published zip), keyed by its address from the root module."""
    out: dict[str, str] = {}
    for path, texts in _module_files(source).items():
        prefix = "".join(f"module.{name}." for name in path)
        for text in texts:
            out.update(inline_policy_names(text, prefix))
    return out


_MODULE_CALL = re.compile(r'^module "([A-Za-z0-9_-]+)" \{\n(.*?)^\}', re.M | re.S)
_COUNT = re.compile(r"^  count\s*=", re.M)


def module_calls(source: Path) -> dict[tuple[str, ...], bool]:
    """``{module path: called with count}`` for every module call in a
    generated module tree (a directory or the published zip)."""
    out: dict[tuple[str, ...], bool] = {}
    for path, texts in _module_files(source).items():
        for text in texts:
            for name, body in _MODULE_CALL.findall(text):
                out[(*path, name)] = bool(_COUNT.search(body))
    return out


def _policy_move(
    old_addr: str,
    old: dict[str, Any],
    new: dict[str, Any],
    previous_names: dict[str, str],
    result: MoveResult,
) -> tuple[bool, str | None]:
    """``(handled, destination)`` for an inline policy of a role.

    Paired by name: the destination is the current address holding the name
    ``old_addr`` held. A name the role no longer has has no destination, and
    the policy is destroyed, which deletes only that name."""
    if old["cfnType"] != "AWS::IAM::Role" or _split(old_addr)[1] != (
        "aws_iam_role_policy"
    ):
        return False, None
    name = (old.get("inlinePolicies") or {}).get(old_addr, previous_names.get(old_addr))
    if name is None:
        _, rtype, label = _split(old_addr)
        if POSITIONAL_POLICY.match(f"{rtype}.{label}"):
            result.errors.append(
                f"{identity(old)}: the previous module names {old_addr} by position "
                "and its manifest records no policy names; pass the previous "
                "module (--previous-module) so the policy can be paired by name"
            )
            return True, None
        return False, None
    for addr, current in (new.get("inlinePolicies") or {}).items():
        if current == name:
            return True, addr
    return True, None


def _split(address: str) -> tuple[str, str, str]:
    """``module.a.aws_x.name`` -> ("module.a.", "aws_x", "name"); a module
    address ``module.a.module.b`` splits as ("module.a.", "module", "b")."""
    parts = address.split(".")
    prefix = ".".join(parts[:-2])
    return (prefix + "." if prefix else ""), parts[-2], parts[-1]


def _renamed(old_id: str, renames: dict[str, dict[str, str]]) -> str | None:
    """The identity a rename table gives ``old_id``: an exact entry, or the
    longest renamed nested-stack path it is under. A ``forget_old`` entry gives
    none: its old resource is forgotten (:func:`plan_forgets`), not moved."""
    if old_id in renames:
        entry = renames[old_id]
        return None if is_forget(entry) else entry["to"]
    parts = old_id.split("/")
    for n in range(len(parts) - 1, 0, -1):
        stack = "/".join(parts[:n])
        if stack in renames and not is_forget(renames[stack]):
            return "/".join([renames[stack]["to"], *parts[n:]])
    return None


def original_identity(ident: str, renames: dict[str, dict[str, str]]) -> str:
    """The identity ``ident`` had before every rename in the table: each entry,
    ``forget_old`` ones included, followed back from its ``to``, and a renamed
    nested-stack path followed back as a prefix. ``ident`` itself when no entry
    leads to it.

    A value the module keeps in state and compares across releases must name a
    resource by this, not by its current logical id, or a rename changes the
    value: the replacement keys of ``translate.STABLE_CUSTOM_OUTPUTS`` hold a
    custom resource's name, and a changed key replaces the stateful resource that
    reads it."""
    back = {entry["to"]: old for old, entry in renames.items()}
    seen: set[str] = set()
    while ident not in seen:
        seen.add(ident)
        if ident in back:
            ident = back[ident]
            continue
        parts = ident.split("/")
        for n in range(len(parts) - 1, 0, -1):
            stack = "/".join(parts[:n])
            if stack in back:
                ident = "/".join([back[stack], *parts[n:]])
                break
        else:
            break
    return ident


def _counterpart(old: str, old_entry: dict, new_entry: dict) -> str | None:
    """The current address a previous companion address maps to."""
    o_prefix, o_type, o_label = _split(old)
    o_name = _split(old_entry["address"])[2]
    n_name = _split(new_entry["address"])[2]
    label = n_name + o_label[len(o_name) :] if o_label.startswith(o_name) else o_label
    for candidate in new_entry["addresses"]:
        _, c_type, c_label = _split(candidate)
        if c_type == o_type and c_label == label:
            return candidate
    return None


#: A Terraform address as the manifest records one: a resource or a module
#: call, under any number of module calls, with no instance keys except the
#: string key of a managed-policy attachment move (:func:`attachment_key_moves`).
_ADDRESS = re.compile(
    r'^(?:module\.[A-Za-z0-9_-]+\.)*[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\["[A-Za-z0-9_-]+"\])?$'
)
_INSTANCE_KEY = re.compile(r'\["[A-Za-z0-9_-]+"\]$')


def _resource_of(address: str) -> str:
    """``x.y["k"]`` -> ``x.y``; an address without a string key is unchanged."""
    return _INSTANCE_KEY.sub("", address)


def manifest_errors(previous: dict[str, Any]) -> list[str]:
    """What, in a previous release's manifest, :func:`plan_moves` and
    :func:`carry_history` cannot read: one message per value of the wrong
    shape, naming where it is. A key they do not read is not checked.

    ``resources`` and ``moves`` may be absent (a manifest before format 2 has
    neither). Every address must be one: a ``moved`` block is written from it,
    so a value that is not would be written into the module as it is."""
    errors: list[str] = []

    def address(value: Any, where: str) -> None:
        if not isinstance(value, str) or not _ADDRESS.match(value):
            errors.append(f"{where} is {value!r}, not a Terraform address")

    def items(key: str) -> list[tuple[str, dict[str, Any]]]:
        value = previous.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            errors.append(f"{key} is a {type(value).__name__}, not a list")
            return []
        out = []
        for i, item in enumerate(value):
            if isinstance(item, dict):
                out.append((f"{key}[{i}]", item))
            else:
                errors.append(f"{key}[{i}] is a {type(item).__name__}, not an object")
        return out

    for where, e in items("resources"):
        for key in ("stack", "logicalId", "cfnType"):
            if not isinstance(e.get(key), str):
                errors.append(f"{where}.{key} is {e.get(key)!r}, not a string")
        address(e.get("address"), f"{where}.address")
        addresses = e.get("addresses")
        if isinstance(addresses, list):
            for j, a in enumerate(addresses):
                address(a, f"{where}.addresses[{j}]")
        else:
            errors.append(f"{where}.addresses is {addresses!r}, not a list")
        policies = e.get("inlinePolicies")
        if policies is not None:
            if isinstance(policies, dict):
                for a, name in policies.items():
                    address(a, f"{where}.inlinePolicies key")
                    if not isinstance(name, str):
                        errors.append(
                            f"{where}.inlinePolicies[{a!r}] is {name!r}, not a string"
                        )
            else:
                errors.append(f"{where}.inlinePolicies is {policies!r}, not an object")
    for where, m in items("moves"):
        for key in ("from", "to"):
            address(m.get(key), f"{where}.{key}")
    forgotten = previous.get("forgottenAddresses")
    if forgotten is not None:
        if isinstance(forgotten, list):
            for i, a in enumerate(forgotten):
                address(a, f"forgottenAddresses[{i}]")
        else:
            errors.append(
                f"forgottenAddresses is a {type(forgotten).__name__}, not a list"
            )
    return errors


def plan_moves(
    previous: dict[str, Any],
    current: list[dict[str, Any]],
    renames: dict[str, dict[str, str]],
    previous_policy_names: dict[str, str] | None = None,
) -> MoveResult:
    """Moves from ``previous`` (a manifest) to ``current`` (resource entries).

    ``previous_policy_names`` is :func:`module_policy_names` of the previous
    module, needed when its manifest predates ``inlinePolicies``."""
    result = MoveResult()
    previous_names = previous_policy_names or {}
    cur_by_id = {identity(e): e for e in current}
    live = {a for e in current for a in e["addresses"]}
    prev_ids_named = {identity(e) for e in previous.get("resources") or []}
    for old_id, entry in renames.items():
        if (
            entry["to"] not in cur_by_id
            and old_id not in cur_by_id
            and old_id not in prev_ids_named
        ):
            # Neither end, and the previous release did not have the old one
            # either: a variant of the main template without the resource (the
            # headless one drops the knowledge base and the MCP resources), which
            # has nothing to move or forget. When the previous release had it, a
            # missing `to` is an error, because the old resource would then be
            # destroyed. The main templates are held to every `to` by
            # scripts/tests/test_custom_resource_renames.py.
            result.warnings.append(
                f"renames.yaml: {old_id} -> {entry['to']}: the template has "
                "neither, so the entry does not apply to it"
            )
            continue
        if entry["to"] not in cur_by_id:
            result.errors.append(
                f"renames.yaml: {old_id} -> {entry['to']}, but the template has no "
                f"{entry['to']}"
            )
        if old_id in cur_by_id:
            result.errors.append(
                f"renames.yaml: {old_id} is renamed, but the template still has it"
            )
    prev_entries = previous.get("resources") or []
    prev_ids = {identity(e) for e in prev_entries}

    # Logical ids that appear exactly once on each side, for inferring a move
    # between nested stacks.
    def unique(entries, ids_elsewhere):
        seen: dict[tuple[str, str], list[dict]] = {}
        for e in entries:
            if identity(e) not in ids_elsewhere:
                seen.setdefault((e["logicalId"], e["cfnType"]), []).append(e)
        return {k: v[0] for k, v in seen.items() if len(v) == 1}

    arrivals = unique(current, prev_ids)
    pairs: list[tuple[dict, dict, str]] = []
    for old in prev_entries:
        old_id = identity(old)
        renamed = _renamed(old_id, renames)
        if renamed is not None:
            new = cur_by_id.get(renamed)
            how = "renames.yaml"
        elif old_id in cur_by_id:
            new, how = cur_by_id[old_id], "same identity"
        else:
            new = arrivals.get((old["logicalId"], old["cfnType"]))
            how = "moved between nested stacks"
        if new is None:
            continue
        if new["cfnType"] != old["cfnType"]:
            result.warnings.append(
                f"{old_id} ({old['cfnType']}) is now {identity(new)} "
                f"({new['cfnType']}): a different type, not moved"
            )
            continue
        pairs.append((old, new, how))
    # Whole modules first: moving a module moves everything under it.
    module_moves: list[tuple[str, str]] = []
    for old, new, _ in pairs:
        if (
            old["cfnType"] == "AWS::CloudFormation::Stack"
            and old["address"] != new["address"]
        ):
            if old["address"] not in live:
                module_moves.append((old["address"], new["address"]))

    def after_module_moves(address: str) -> str:
        for src, dst in module_moves:
            if address == src or address.startswith(src + "."):
                address = dst + address[len(src) :]
        return address

    # A stack inside a moved stack moves with it. A second block naming it by
    # its previous address overlaps the first, which Terraform refuses as a
    # cycle (measured on Terraform 1.7.5 and 1.17.1 and OpenTofu 1.7.10 and
    # 1.13.9), so its move, if it still needs one, is from where its ancestor's
    # move puts it. Shallowest first, so each is applied after its ancestors'.
    raw, module_moves = sorted(module_moves, key=lambda m: m[0].count(".")), []
    for src, dst in raw:
        src = after_module_moves(src)
        if src != dst:
            module_moves.append((src, dst))
    result.moves.extend(module_moves)
    for old, new, how in pairs:
        if old["cfnType"] == "AWS::CloudFormation::Stack":
            continue
        for old_addr in old["addresses"]:
            src = after_module_moves(old_addr)
            handled, dst = _policy_move(old_addr, old, new, previous_names, result)
            if not handled:
                dst = _counterpart(old_addr, old, new)
            if dst is None:
                # A sleep holds nothing, and a role's changed label on purpose
                # (aws_mappers.ROLE_SLEEP_SUFFIX): its old one is destroyed.
                if old_addr not in live and _split(old_addr)[1] != "time_sleep":
                    result.warnings.append(
                        f"{identity(old)}: {old_addr} has no counterpart in "
                        f"{identity(new)} ({how}); it will be destroyed"
                    )
                continue
            if src == dst or src in live:
                continue
            result.moves.append((src, dst))
    return result


def carry_history(
    previous: dict[str, Any], new_moves: list[tuple[str, str]], live: set[str]
) -> tuple[list[tuple[str, str]], list[str]]:
    """Every earlier release's moves plus this one's, without any whose source is
    a live address again (Terraform refuses those) or whose chain ends nowhere.

    A move recorded inside a nested stack names the stack's path at that
    release at both ends. When a later release renames or moves the stack, the
    move is carried where the module-call moves put it, the same rewriting
    :func:`plan_moves` gives a move inside a stack renamed in the same release:
    Terraform applies the call's move first and then the move inside it.
    Without that the move's destination names the old path, which is never
    live, so the move was dropped, and a deployment that skipped the releases
    since held the resource at an address nothing named and destroyed it; for a
    ``forget_old`` resource that sent the old handler its Delete."""
    warnings = []

    def exists(address: str) -> bool:
        # An instance key names an instance of a live resource; the manifest
        # records resources only, so an instance move is judged by its resource.
        address = _resource_of(address)
        return address in live or any(a.startswith(address + ".") for a in live)

    history = [(m["from"], m["to"]) for m in previous.get("moves") or []]
    # An instance move this release computed from the previous module replaces
    # a carried one from the same instance: Terraform refuses two blocks with
    # one source, and the previous module is what the state was written from.
    fresh = {src for src, _ in new_moves if src != _resource_of(src)}
    history = [m for m in history if m[0] not in fresh]
    calls = [
        (src, dst)
        for src, dst in history + new_moves
        if _is_call(src) and _is_call(dst) and not exists(src)
    ]
    out: list[tuple[str, str]] = []
    for src, dst in history + new_moves:
        if not (_is_call(src) and _is_call(dst)):
            src, dst = after_call_moves(src, calls), after_call_moves(dst, calls)
            if src == dst:
                continue
        if (src, dst) in out:
            continue
        out.append((src, dst))
    targets = {src: dst for src, dst in out}

    def end(address: str) -> str:
        seen = set()
        while address in targets and address not in seen:
            seen.add(address)
            address = targets[address]
        return address

    kept = []
    for src, dst in out:
        # The source of an instance move is a positional key no release writes
        # any more, so its resource being live is expected, not a conflict.
        if src == _resource_of(src) and exists(src):
            warnings.append(f"moved {src} -> {dst} dropped: {src} exists again")
            continue
        final = end(dst)
        if not exists(final):
            warnings.append(f"moved {src} -> {dst} dropped: {final} is gone")
            continue
        kept.append((src, dst))
    return kept, warnings


def _container(address: str) -> tuple[tuple[str, ...], str]:
    """The module path holding ``address`` and the address relative to it.

    ``module.a.module.b.aws_x.y`` is in ``(a, b)`` as ``aws_x.y``; a module
    address ``module.a.module.b`` is in ``(a,)`` as ``module.b``."""
    parts = address.split(".")
    path: list[str] = []
    while len(parts) > 2 and parts[0] == "module":
        path.append(parts[1])
        parts = parts[2:]
    return tuple(path), ".".join(parts)


def _keyed(
    address: str,
    counted: set[tuple[str, ...]],
    previous_calls: dict[tuple[str, ...], bool] | None = None,
) -> str:
    """``address`` with ``[0]`` after each module call created with ``count``.

    ``previous_calls`` (:func:`module_calls` of the previous module) decides for
    every call it has: ``address`` is then one the previous release's state
    holds, keyed as that release created its modules. A call it does not have
    is decided by ``counted``, the current tree's calls."""
    parts = address.split(".")
    out: list[str] = []
    path: list[str] = []
    i = 0
    while i < len(parts):
        if parts[i] == "module" and i + 1 < len(parts):
            path.append(parts[i + 1])
            here = tuple(path)
            if previous_calls is not None and here in previous_calls:
                is_counted = previous_calls[here]
            else:
                is_counted = here in counted
            key = "[0]" if is_counted else ""
            out.append(f"module.{parts[i + 1]}{key}")
            i += 2
        else:
            out.append(".".join(parts[i:]))
            break
    return ".".join(out)


def _call_path(address: str) -> tuple[str, ...]:
    """``module.a.module.b`` -> ``("a", "b")``."""
    return tuple(address.split(".")[1::2])


def _call_address(path: tuple[str, ...]) -> str:
    return ".".join(f"module.{name}" for name in path)


def _is_call(address: str) -> bool:
    return _split(address)[1] == "module"


def _with_key(local: str, counted: bool) -> str:
    return f"{local}[0]" if counted else local


def _previous_path(
    path: tuple[str, ...],
    call_moves: list[tuple[str, str]],
    previous_calls: dict[tuple[str, ...], bool],
) -> tuple[str, ...] | None:
    """The path the previous release called the current module ``path`` by:
    ``path`` itself, or the path a move of it or of a stack above it came
    from. ``None`` for a module the previous release did not call."""
    address = _call_address(path)
    seen: set[str] = set()
    while _call_path(address) not in previous_calls:
        if address in seen:
            return None
        seen.add(address)
        # The deepest move first: a stack renamed inside a renamed stack has a
        # move from where its parent's move put it.
        hits = [
            (src, dst)
            for src, dst in call_moves
            if address == dst or address.startswith(dst + ".")
        ]
        if not hits:
            return None
        src, dst = max(hits, key=lambda m: len(m[1]))
        address = src + address[len(dst) :]
    return _call_path(address)


def place_moves(
    moves: list[tuple[str, str]],
    counted: set[tuple[str, ...]],
    previous_calls: dict[tuple[str, ...], bool] | None = None,
    called: set[tuple[str, ...]] | None = None,
) -> dict[tuple[str, ...], list[tuple[str, str]]]:
    """``{module path: moves}``: where each ``moved`` block is written.

    A ``moved`` block in a parent that names a resource inside a module called
    with ``count`` must give the instance key; without one it names an
    instance that does not exist and Terraform ignores it, silently (measured
    on Terraform 1.7.5: the plan destroys and creates). So a move whose two
    ends are in the same module is written in that module's own ``moved.tf``,
    with module-relative addresses, which Terraform applies to every instance;
    a move between modules stays in the root, with ``[0]`` for each module the
    module tree creates with ``count`` (those are 0 or 1 instances).

    The source of a move, and a destination that is itself the source of a
    later move, is an address in the state of an earlier release, so its keys
    follow that release's module calls (``previous_calls``, from
    ``--previous-module``): a release that stops calling a stack with
    ``count``, or renames one, would otherwise write a source that names
    nothing in the state, and the move would be ignored. Without
    ``previous_calls`` both ends are keyed by the current calls.

    A module call that gains or loses ``count`` (its nested stack gained or
    lost a CloudFormation ``Condition``) moves between ``module.x`` and
    ``module.x[0]``. Terraform does not infer that for a module call, so
    without a block it plans every resource in the stack as a delete and a
    create (measured on Terraform 1.7.5 and 1.17.1 and OpenTofu 1.7.10 and
    1.13.9). ``called`` (every module path of the current tree) and
    ``previous_calls`` find those calls, and each gets a block in its parent
    module. A renamed call is one move of the whole call, which Terraform
    applies to every instance, so long as both releases call it alike; when
    the rename also changes ``count`` the whole-call move keeps the key the
    new call does not have, and the ends are keyed instead."""
    out: dict[tuple[str, ...], list[tuple[str, str]]] = {}
    sources = {src for src, _ in moves}
    call_moves = [(s, d) for s, d in moves if _is_call(s) and _is_call(d)]
    # Module calls a move below keys from the previous release's calls.
    keyed: set[str] = set()
    for src, dst in moves:
        s_path, s_local = _container(src)
        d_path, d_local = _container(dst)
        if s_path == d_path:
            if previous_calls is not None and (src, dst) in call_moves:
                before = _previous_path(_call_path(src), call_moves, previous_calls)
                was = previous_calls[before] if before is not None else None
                now = (
                    previous_calls.get(_call_path(dst))
                    if dst in sources
                    else _call_path(dst) in counted
                )
                if was is not None and now is not None:
                    keyed.add(dst)
                    if was != now:
                        s_local = _with_key(s_local, was)
                        d_local = _with_key(d_local, now)
            out.setdefault(s_path, []).append((s_local, d_local))
        else:
            if (src, dst) in call_moves and previous_calls is not None:
                if _call_path(src) in previous_calls:
                    keyed.add(dst)
            dst_calls = previous_calls if dst in sources else None
            out.setdefault((), []).append(
                (
                    _keyed(src, counted, previous_calls),
                    _keyed(dst, counted, dst_calls),
                )
            )
    if previous_calls is None or not called:
        return out
    for path in sorted(called):
        if _call_address(path) in keyed:
            continue
        before = _previous_path(path, call_moves, previous_calls)
        if before is None:
            continue
        was, now = previous_calls[before], path in counted
        if was != now:
            local = f"module.{path[-1]}"
            out.setdefault(path[:-1], []).append(
                (_with_key(local, was), _with_key(local, now))
            )
    return out


_RESOURCE_BLOCK = re.compile(
    r'^resource "([a-z0-9_]+)" "([a-z0-9_]+)" \{\n(.*?)^\}', re.M | re.S
)
_FOR_EACH = re.compile(r"^  for_each\s*=", re.M)


def instance_kinds(text: str, prefix: str = "") -> dict[str, str]:
    """``{address: "count" | "for_each" | "single"}`` for every resource block
    in ``text``, read from the block's top-level meta-arguments."""
    out = {}
    for rtype, label, body in _RESOURCE_BLOCK.findall(text):
        kind = (
            "count"
            if _COUNT.search(body)
            else "for_each"
            if _FOR_EACH.search(body)
            else "single"
        )
        out[f"{prefix}{rtype}.{label}"] = kind
    return out


def instance_key_moves(
    moves: list[tuple[str, str]], kinds: dict[str, str]
) -> list[tuple[str, str]]:
    """A second move for each resource a move ends at, from the instance key it
    does not have to the one it has.

    A move between resources moves each instance under its own key, so a
    resource that gained ``count`` since the release its source was in lands at
    the key it no longer has: Terraform destroys that instance and creates
    ``[0]``, and does not infer the move it infers when there is no explicit
    one (measured on Terraform 1.7.5 and 1.17.2). Where the two share a name in
    AWS (an inline policy, keyed by its role and name), the destroy can run
    after the create and delete what it wrote. The source's keying is not
    known for a move carried from an older release, so the destination's
    decides: ``y -> y[0]`` for a resource with ``count``, ``y[0] -> y`` for one
    with neither ``count`` nor ``for_each``. Terraform chains it after the move
    that reaches ``y``, and a state already keyed that way has nothing at the
    source, so the block is a no-op there. A ``for_each`` resource's keys are
    its own and are left alone."""
    sources = {src for src, _ in moves}
    out: list[tuple[str, str]] = []
    for _, dst in moves:
        if dst in sources or _is_call(dst):
            continue
        kind = kinds.get(dst)
        if kind == "count":
            move = (dst, f"{dst}[0]")
        elif kind == "single":
            move = (f"{dst}[0]", dst)
        else:
            continue
        if move not in out:
            out.append(move)
    return out


_ATTACHMENT_BLOCK = re.compile(
    r'^resource "aws_iam_role_policy_attachment" "([a-z0-9_]+)" \{\n(.*?)^\}',
    re.M | re.S,
)
_POSITIONAL_EACH = re.compile(
    r"\bfor\s+i\s*,\s*a\s+in\s+(.*?)\s*:\s*tostring\(i\)\s*=>\s*a\s*\}", re.S
)
_ATTACHMENT_HEADER = re.compile(
    r'^\s*resource\s+"aws_iam_role_policy_attachment"\s+"([^"]+)"', re.M
)
_MAP_KEY = re.compile(r'^\s*"([A-Za-z0-9_-]+)"\s*=', re.M)


def attachment_blocks(text: str, prefix: str = "") -> dict[str, str]:
    """``{address: body}`` for every ``aws_iam_role_policy_attachment`` in
    ``text``.

    Raises ``ValueError`` for a block declared in a layout this cannot read: a
    block left out here is one whose instances get no move, so an upgrade
    would detach them without a word."""
    out = {
        f"{prefix}aws_iam_role_policy_attachment.{label}": body
        for label, body in _ATTACHMENT_BLOCK.findall(text)
    }
    declared = {
        f"{prefix}aws_iam_role_policy_attachment.{label}"
        for label in _ATTACHMENT_HEADER.findall(text)
    }
    unread = sorted(declared - set(out))
    if unread:
        raise ValueError(
            f"cannot read the managed-policy attachment block of {', '.join(unread)}"
        )
    return out


def module_attachment_blocks(source: Path) -> dict[str, str]:
    """:func:`attachment_blocks` of every module of a generated module tree (a
    directory or the published zip), by address from the root module."""
    out: dict[str, str] = {}
    for path, texts in _module_files(source).items():
        prefix = "".join(f"module.{name}." for name in path)
        for text in texts:
            out.update(attachment_blocks(text, prefix))
    return out


def _split_top(text: str, sep: str = ",") -> list[str]:
    """``text`` split at every ``sep`` outside brackets, strings and template
    interpolations."""
    parts: list[str] = []
    buf: list[str] = []
    # Each frame is [kind, bracket depth]: "code" (top level or inside ${...})
    # or "str" (a quoted template).
    stack: list[list[Any]] = [["code", 0]]
    i = 0
    while i < len(text):
        ch = text[i]
        top = stack[-1]
        if top[0] == "str":
            if ch == "\\":
                buf.append(text[i : i + 2])
                i += 2
                continue
            if text.startswith("${", i):
                stack.append(["interp", 0])
                buf.append("${")
                i += 2
                continue
            if ch == '"':
                stack.pop()
        elif ch == '"':
            stack.append(["str", 0])
        elif ch in "([{":
            top[1] += 1
        elif ch in ")]}":
            if top[0] == "interp" and top[1] == 0:
                stack.pop()
            else:
                top[1] -= 1
        elif ch == sep and len(stack) == 1 and top[1] == 0:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _list_items(text: str) -> list[str] | None:
    text = text.strip()
    if not (text.startswith("[") and text.endswith("]")):
        return None
    return [e.strip() for e in _split_top(text[1:-1]) if e.strip()]


def positional_attachments(body: str) -> list[tuple[str, int | None]] | None:
    """The ARN expressions of an attachment block keyed by position (``{ for i,
    a in <list> : tostring(i) => a }``), each with the key the state holds it
    under: its index, or ``None`` where the index depends on a condition (an
    element after a conditional part of different lengths). ``None`` for a
    block that is not keyed by position; ``ValueError`` for a positional block
    with a part of no shape this reads (not a list literal, nor a conditional
    between two)."""
    m = _POSITIONAL_EACH.search(body)
    if not m:
        return None
    expr = m.group(1).strip()
    args = (
        _split_top(expr[len("concat(") : -1])
        if expr.startswith("concat(") and expr.endswith(")")
        else [expr]
    )
    out: list[tuple[str, int | None]] = []
    index: int | None = 0
    for arg in args:
        arg = arg.strip()
        while (
            arg.startswith("(") and arg.endswith(")") and len(_split_top(arg, "?")) == 1
        ):
            arg = arg[1:-1].strip()
        items = _list_items(arg)
        if items is not None:
            for item in items:
                out.append((item, index))
                index = None if index is None else index + 1
            continue
        branches = _split_top(arg, "?")
        sides = _split_top(branches[1], ":") if len(branches) == 2 else []
        lists = [_list_items(s) for s in sides]
        if len(lists) != 2 or None in lists:
            # A part of no shape this reads: its elements, and the keys of
            # everything after it, are unknown, so no move can be trusted.
            raise ValueError(f"cannot read the part {arg!r} of its for_each")
        then, other = lists[0] or [], lists[1] or []
        # Either side's elements start at the current index (only one side is
        # in the state); what follows is keyed the same only if both sides are
        # equally long.
        for side in (then, other):
            for i, item in enumerate(side):
                out.append((item, None if index is None else index + i))
        if index is not None and len(then) == len(other):
            index += len(then)
        else:
            index = None
    return out


def attachment_key_moves(
    previous: dict[str, str],
    current: dict[str, str],
    moves: list[tuple[str, str]],
) -> MoveResult:
    """Instance moves from the positional keys of the previous module's
    managed-policy attachments to the policy keys of the current ones
    (:func:`aws_mappers.managed_policy_key`).

    ``previous`` and ``current`` are :func:`attachment_blocks` of each tree;
    ``moves`` are the resource moves already planned, so an attachment whose
    role moved is read at the address it had. Each ARN moves from the index the
    state holds it under to the key that now names the same policy, which
    Terraform then leaves in place: without the move the upgrade destroys the
    positional instance and creates the keyed one, both attaching one policy to
    one role, and when the detach runs last the role loses the policy. An ARN
    whose index depends on a condition cannot be moved by a static block and is
    a warning; an ARN the role no longer has keeps no counterpart and is
    detached. A previous block whose ``for_each`` this cannot read, or an ARN
    expression that yields no policy key, is an error: its instances would get
    no move and the upgrade would detach them silently."""
    # Imported here: translate imports this module, and aws_mappers imports
    # translate, so a module-level import is a cycle.
    from .aws_mappers import managed_policy_key

    result = MoveResult()
    origin = {dst: src for src, dst in moves}
    for address, body in sorted(current.items()):
        keys = set(_MAP_KEY.findall(body))
        if not keys:
            continue
        old = address
        seen = {old}
        while old not in previous and old in origin and origin[old] not in seen:
            old = origin[old]
            seen.add(old)
        old_body = previous.get(old)
        if old_body is None:
            continue
        try:
            items = positional_attachments(old_body)
        except ValueError as exc:
            result.errors.append(
                f"{old}: the previous module's attachment block {exc}, so its "
                f"instances cannot be moved to {address}'s policy keys"
            )
            continue
        if items is None:
            if "tostring(i)" in old_body or "tomap(" not in old_body:
                # Neither form this release reads, nor the keyed one it writes:
                # its instances would get no move and be detached.
                result.errors.append(
                    f"{old}: the previous module's attachment block has a "
                    "for_each this translator cannot read, so its instances "
                    f"cannot be moved to {address}'s policy keys"
                )
            continue
        for expr, index in items:
            key = managed_policy_key(expr)
            if key is None:
                result.errors.append(
                    f"{old}: the previous module attaches {expr}, which has no "
                    f"policy key, so its instance cannot be moved to {address}"
                )
                continue
            if key not in keys:
                # The role no longer has this policy: destroying the
                # instance detaches it, as intended.
                continue
            if index is None:
                result.warnings.append(
                    f"{address}: the previous module keys {expr} by a position "
                    "that depends on a condition, so it cannot be moved to "
                    f'["{key}"]; if the upgrade leaves the role without it, '
                    "apply again"
                )
                continue
            move = (f'{address}["{index}"]', f'{address}["{key}"]')
            if move not in result.moves:
                result.moves.append(move)
    return result


def moved_tf(moves: list[tuple[str, str]]) -> str:
    header = (
        "# Generated by the translator from the previous release's manifest and\n"
        "# terraform/translator/renames.yaml: each block keeps the state of a\n"
        "# resource whose address changed, so Terraform does not recreate it.\n"
    )
    blocks = [f"moved {{\n  from = {src}\n  to   = {dst}\n}}\n" for src, dst in moves]
    return header + "\n" + "\n".join(blocks)


# ------------------------------------------------------------- forget_old
#: The type a custom resource becomes; the only type a ``forget_old`` entry
#: forgets. The old ``aws_lambda_permission`` companion is left to be destroyed,
#: which removes the bridge's right to invoke the old handler for it.
INVOCATION_TYPE = "aws_lambda_invocation"


@dataclass
class ForgetResult:
    #: Every address to forget, this release's and every earlier one's,
    #: module-qualified from the root module, with no instance keys.
    addresses: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def invocation_address(ident: str) -> str:
    """The address the translator gives the custom resource ``ident``
    (``<nested-stack path>/<LogicalId>``): each nested stack is a module call
    named after its logical id, the resource an ``aws_lambda_invocation``."""
    *stacks, lid = ident.split("/")
    prefix = "".join(f"module.{snake(s)}." for s in stacks)
    return f"{prefix}{INVOCATION_TYPE}.{snake(lid)}"


def after_call_moves(address: str, moves: list[tuple[str, str]]) -> str:
    """Where ``address`` is once every ``moved`` block of a module call has been
    applied: a resource under a renamed or moved nested stack is moved with its
    module before any ``removed`` block is matched, so a block naming it at the
    old module path names nothing and the resource is destroyed (measured on all
    four pinned binaries). Followed to the end of a chain of moves."""
    seen: set[str] = set()
    changed = True
    while changed and address not in seen:
        seen.add(address)
        changed = False
        for src, dst in moves:
            if _is_call(src) and _is_call(dst) and address.startswith(src + "."):
                address = dst + address[len(src) :]
                changed = True
                break
    return address


def _move_sources(
    address: str,
    history: list[tuple[str, str]],
    moves: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Every resource address a chain of recorded moves leads from to
    ``address`` (not ``address`` itself), all of them where the module-call
    ``moves`` put them, as ``address`` is. A move recorded inside a nested
    stack that was renamed since names the stack's old path at both ends, so
    each end is mapped before it is matched. Moves of a module call are not
    followed back: Terraform applies those before matching a ``removed`` block,
    which is :func:`after_call_moves`'s side."""
    moves = moves or []
    mapped = [
        (after_call_moves(src, moves), after_call_moves(dst, moves))
        for src, dst in history
        if not _is_call(src)
    ]
    out: list[str] = []
    pending = [address]
    while pending:
        target = pending.pop()
        for src, dst in mapped:
            if dst == target and src not in out and src != address:
                out.append(src)
                pending.append(src)
    return out


def plan_forgets(
    previous: dict[str, Any],
    current: list[dict[str, Any]],
    renames: dict[str, dict[str, str]],
    moves: list[tuple[str, str]] | None = None,
) -> ForgetResult:
    """The addresses the module forgets: one per ``forget_old`` entry of the
    rename table, plus every one the previous release's manifest forgot.

    The blocks are a function of the rename table and the previous manifest,
    not of a deployment's state, so a module with no previous manifest still
    writes this release's. :func:`plan_moves` checks each entry's two ends; this
    checks that the new end is a custom resource, because only an
    ``aws_lambda_invocation`` is forgotten and anything else would be destroyed.
    A carried address the tree declares again is dropped, with a warning:
    Terraform refuses a ``removed`` block naming a resource the configuration
    still has.

    ``moves`` are the module's ``moved`` blocks (this release's and the carried
    ones). Every address, this release's and the carried ones, is rewritten
    through the moves of module calls (:func:`after_call_moves`) and recorded
    there, because Terraform applies a module's move before matching a
    ``removed`` block. When the previous manifest has the old resource, its
    type must be a custom resource too."""
    result = ForgetResult()
    moves = moves or []
    cur_by_id = {identity(e): e for e in current}
    prev_by_id = {identity(e): e for e in previous.get("resources") or []}
    live = {a for e in current for a in e["addresses"]}
    found: list[str] = []
    for old_id, entry in renames.items():
        if not is_forget(entry):
            continue
        new = cur_by_id.get(entry["to"])
        if new is None:
            continue  # plan_moves reports a `to` naming nothing
        if _split(new["address"])[1] != INVOCATION_TYPE:
            result.errors.append(
                f"renames.yaml: {old_id} -> {entry['to']} has forget_old, which "
                f"forgets a custom resource, but {entry['to']} is a "
                f"{new['cfnType']}; use an ordinary rename, which moves it"
            )
            continue
        old = prev_by_id.get(old_id)
        if old is not None and _split(old["address"])[1] != INVOCATION_TYPE:
            result.errors.append(
                f"renames.yaml: {old_id} has forget_old, which forgets a custom "
                f"resource, but the previous release's {old_id} is a "
                f"{old['cfnType']}; use an ordinary rename, which moves it"
            )
            continue
        address = old["address"] if old is not None else invocation_address(old_id)
        found.append(after_call_moves(address, moves))
    # A deployment that skipped the releases since an earlier move of the
    # resource still holds it at that move's source, and carry_history drops
    # the move once its destination is gone; so every address that a recorded
    # move chains to a forgotten one is forgotten too.
    history = [(m["from"], m["to"]) for m in previous.get("moves") or []]
    found += [
        after_call_moves(a, moves)
        for address in list(found)
        for a in _move_sources(address, history, moves)
    ]
    for address in found:
        if address in live:
            # plan_moves reports the `from` that still exists.
            continue
        if address not in result.addresses:
            result.addresses.append(address)
    carried = [
        after_call_moves(a, moves) for a in previous.get("forgottenAddresses") or []
    ]
    carried += [a for c in list(carried) for a in _move_sources(c, history, moves)]
    for address in carried:
        address = after_call_moves(address, moves)
        if address in result.addresses:
            continue
        if address in live:
            result.warnings.append(
                f"removed {address} dropped: the module declares {address} again"
            )
            continue
        result.addresses.append(address)
    result.addresses.sort()
    return result


def forget_conflicts(forgotten: list[str], moves: list[tuple[str, str]]) -> list[str]:
    """A forgotten address that a ``moved`` block also names: Terraform cannot
    both move and forget one address, and either reading loses the intent."""
    errors = []
    names = set(forgotten)
    for src, dst in moves:
        for end in (src, dst):
            if end in names:
                errors.append(
                    f"{end} is forgotten (forget_old) and is also an end of the "
                    f"moved block {src} -> {dst}"
                )
    return errors


def place_forgets(
    addresses: list[str], called: set[tuple[str, ...]]
) -> dict[tuple[str, ...], list[str]]:
    """``{module path: addresses}``: where each ``removed`` block is written.

    In the module that held the resource, with a module-relative address, when
    the current tree still calls that module (a block there applies to every
    instance of a module called with ``count``); otherwise in the root, with the
    full address. ``removed`` takes no instance keys in either place, and both
    placements forgot the resource on every binary measured, including inside a
    module called with ``count``."""
    out: dict[tuple[str, ...], list[str]] = {}
    for address in addresses:
        path, local = _container(address)
        if path and path not in called:
            out.setdefault((), []).append(address)
        else:
            out.setdefault(path, []).append(local)
    return out


def removed_tf(addresses: list[str]) -> str:
    """One ``removed`` block per address, each with ``destroy = false``.

    This is the only writer of ``removed`` blocks, and it has no bare form:
    :func:`removed_block_errors` fails a generated tree holding one."""
    header = (
        "# Generated by the translator from terraform/translator/renames.yaml\n"
        "# (forget_old), the previous release's manifest and the awscc adoptions:\n"
        "# each block removes from the state, without destroying it, a renamed\n"
        "# custom resource (so its old handler is not invoked) or a resource an\n"
        "# earlier release wrote with awscc that this module adopts (so an upgrade\n"
        "# that skipped the adoption keeps it). Never remove the lifecycle block:\n"
        "# without it Terraform destroys the resource.\n"
    )
    blocks = [
        f"removed {{\n  from = {a}\n\n  lifecycle {{\n    destroy = false\n  }}\n}}\n"
        for a in addresses
    ]
    return header + "\n" + "\n".join(blocks)


_REMOVED_START = re.compile(r"^[ \t]*removed[ \t]*\{", re.M)
_DESTROY_FALSE = re.compile(
    r"^[ \t]*lifecycle[ \t]*\{[^{}]*^[ \t]*destroy[ \t]*=[ \t]*false[ \t]*$", re.M
)


def _block_body(text: str, start: int) -> str:
    """The text of the block whose ``{`` is at ``start``, braces balanced."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]


def removed_block_errors(text: str, where: str = "") -> list[str]:
    """One message per ``removed`` block in ``text`` that lacks
    ``lifecycle { destroy = false }``. Terraform reads such a block as
    ``destroy = true``, which for a custom resource sends its old handler the
    Delete the block exists to prevent."""
    errors = []
    for m in _REMOVED_START.finditer(text):
        body = _block_body(text, m.end() - 1)
        if not _DESTROY_FALSE.search(body):
            line = text.count("\n", 0, m.start()) + 1
            first = body.splitlines()[1].strip() if "\n" in body else body
            errors.append(
                f"{where}:{line}: a removed block without "
                f"lifecycle {{ destroy = false }} ({first})"
            )
    return errors


def tree_removed_errors(root: Path) -> list[str]:
    """:func:`removed_block_errors` over every ``.tf`` file of a module tree."""
    errors = []
    for path in sorted(root.rglob("*.tf")):
        errors.extend(
            removed_block_errors(path.read_text(), path.relative_to(root).as_posix())
        )
    return errors
