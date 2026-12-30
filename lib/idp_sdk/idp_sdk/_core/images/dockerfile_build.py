# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``dockerfile`` recipe: an image built from a Dockerfile that runs commands.

Every other recipe is generated and ``COPY``-only, so building it for ``linux/arm64``
on any host executes nothing. Two images cannot be written that way, because their
Dockerfiles install system packages or compile and convert things with ``RUN``:

* the decision-model decider's Lambda image, whose Dockerfile belongs to the
  upstream ``strands-decider`` repository (it compiles llama.cpp and downloads,
  merges and quantizes the model);
* the Test Set Generator's AgentCore Runtime container, which needs Debian's Pango,
  HarfBuzz and fontconfig for WeasyPrint.

Their ``RUN`` steps execute arm64 code, so the build needs an arm64 host or QEMU
user-mode emulation registered with the kernel (``binfmt_misc``).
:func:`arm64_execution` reports which one this host has and refuses when it has
neither, naming the remedy, because BuildKit would otherwise fail on the first
``RUN`` with ``exec format error``.

What is built is declared in ``image.json``, in the directory that
``Metadata.IdpImage.source`` names::

    {
      "schemaVersion": 1,
      "dockerfile": "deploy/lambda/Dockerfile",
      "context": {"git": {"repository": "https://github.com/o/r", "revision": "<sha>"}},
      "contexts": {"idp_common_pkg": "lib/idp_common_pkg"},
      "baseImage": {"arg": "BASE", "lock": "lambda-python"},
      "buildArgs": {"MODEL": "o/m", "MODEL_REVISION": "<sha>"},
      "huggingFaceModels": [{"model": "o/m", "revision": "<sha>"}],
      "qemuSafe": false,
      "timeoutMinutes": 300
    }

``context``
    Either ``{"git": ...}``, a public HTTPS repository at a full commit SHA, or
    ``{"path": "."}``, a directory relative to the descriptor's own (the default).
    A git commit is accepted only when one of the repository's own branches or tags
    contains it, because GitHub serves a fork's commits through the parent's URL.
    The context is ``git archive`` of the commit, so nothing outside it is sent. A
    path context, and every named context, is the files git tracks there (minus
    test directories), so an ignored file never reaches an image.
``contexts``
    Named build contexts (``docker buildx build --build-context``), repository
    relative, for a Dockerfile's ``COPY --from=<name>``.
``baseImage``
    The build argument that names the ``FROM`` image, and its pin: either a name in
    ``images/base-images.lock.json`` (so the publish's override and mirror settings
    apply to it), or a ``ref`` and ``digest`` of its own (the registry mirrors
    apply). The build passes ``<ref>@<digest>``, so the base is pulled by content.
``huggingFaceModels``
    Model revisions the Dockerfile downloads. Each must be a commit of that model on
    the Hugging Face Hub (a branch name resolves to its current commit, which
    differs from the name), checked against the Hub's API before the build. An
    entry the Dockerfile reads from another model's file rather than being given
    (a base model revision a fine-tuned model records) adds ``"recordedBy":
    {"model": "<other pinned model>", "file": "provenance.json", "key": "<key>"}``,
    and the build refuses a pin that differs from what that file records at the
    other model's pinned revision.
``qemuSafe``
    ``true`` when the Dockerfile's ``RUN`` steps are known to complete under QEMU
    user-mode emulation. The default is ``false``: an image not declared safe is
    built only where its steps run natively, on an arm64 host or in the remote
    arm64 builder (``remote.py``), never under emulation, because a build that
    crashes under QEMU (the decider's model conversion does) fails hours in.
``addFiles``
    Files put into the image after the Dockerfile's own last instruction, for
    what an upstream Dockerfile leaves out (licence and notice files). Each is
    ``{"to": "/abs/path", "context": "<path in the build context>"}`` or
    ``{"to": "/abs/path", "url": "https://...", "sha256": "<hex>"}``; a
    URL is fetched by the publishing host and refused unless its bytes hash to
    the pin. ``{"to": "/abs/path", "template": "<file in the descriptor's
    directory>"}`` is a text file the build writes from the pins themselves (see
    :func:`render_template`), for a notice that must state them, such as how a
    bundled model was derived from its upstream release. The build appends
    ``COPY --from=idp-added-files . /`` to the Dockerfile, so the files land in
    the final stage, and the image's cache key covers them (a template's by the
    bytes it renders).
``requiredFiles``
    Absolute paths the built image must contain, such as the upstream licence and
    notice files. After every build, native, emulated or remote, the layers are
    read (in order, honouring whiteouts) and an image lacking any of them is
    refused before it is cached or recorded.
``timeoutMinutes``
    The longest the build may take, locally or in the remote builder.

Where the ``RUN`` steps execute is chosen per image by :func:`remote.place`: an
arm64 host runs them natively; an x86_64 host with QEMU registered runs a
``qemuSafe`` image emulated; anything else goes to the remote arm64 builder, unless
``--remote-arm64-builder never`` forbids it, in which case the build refuses.

**Not reproducible.** ``apt-get``, ``dnf`` and an unhashed ``pip install`` resolve
against what their servers serve on the day, so two builds from the same inputs can
differ in bytes, and the digest the templates carry is the digest of the build the
release made. The image's cache key in the engine is a function of these inputs
only (the descriptor's bytes, the context's tree hash, every named context's, the
base digest), so a second Region's publish on the same host reuses the build
instead of making a second, different one.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import platform
import re
import tarfile
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Mapping

from .roots import EXTENSION_PREFIX, Roots, git_ignores
from .roots import resolve as resolve_rooted
from .settings import ImageRef, apply_mirrors, normalize_reference, split_digest
from .tools import BuildError, Runner, fresh_dir, key_lock, publish_dir, tree_hash

DESCRIPTOR = "image.json"
DESCRIPTOR_SCHEMA_VERSION = 1
#: Bumped when this module changes what it sends to BuildKit, so every key moves.
DOCKERFILE_RECIPE_VERSION = 1
#: Where the kernel records QEMU's registration for arm64 binaries.
BINFMT_AARCH64 = Path("/proc/sys/fs/binfmt_misc/qemu-aarch64")
#: The Hugging Face Hub, or the mirror ``HF_ENDPOINT`` names.
HUB_ENDPOINT_VARIABLE = "HF_ENDPOINT"
DEFAULT_HUB_ENDPOINT = "https://huggingface.co"
DEFAULT_TIMEOUT_MINUTES = 120
#: How an out-of-tree extension's descriptor names a path in the platform checkout.
PLATFORM_CHECKOUT_PREFIX = "${IDP_PLATFORM_CHECKOUT}/"
#: The named build context ``addFiles`` reaches the Dockerfile through.
ADDED_FILES_CONTEXT = "idp-added-files"
#: The named context of the notice layer (``notices.DOCKERFILE_CONTEXT``).
NOTICES_CONTEXT = "idp-notices"
#: Directory names left out of a path context, as they are out of a code layer.
CONTEXT_EXCLUDED_DIRS = frozenset(
    {"tests", "test", "manual_tests", "__pycache__", ".pytest_cache"}
)

_SHA = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTEXT_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class Descriptor:
    """One ``image.json``, validated."""

    source: str  # the repository-relative directory holding image.json
    sha256: str  # of the file's bytes, part of the cache key
    dockerfile: str
    git_repository: str | None
    git_revision: str | None
    context_path: str | None  # repository-relative, when not a git context
    contexts: tuple[tuple[str, str], ...]
    base_arg: str
    base_lock: str | None
    base_ref: ImageRef | None
    build_args: tuple[tuple[str, str], ...]
    hub_models: tuple[tuple[str, str], ...] = field(default=())
    #: ``(model, source model, file, key)``: the revision pinned for ``model`` is
    #: the value ``key`` has in the JSON ``file`` of ``source model`` at its pin.
    hub_records: tuple[tuple[str, str, str, str], ...] = field(default=())
    timeout_minutes: int = DEFAULT_TIMEOUT_MINUTES
    qemu_safe: bool = False
    #: ``(to, kind, value, extra)``: kind is ``context`` (a file of the build
    #: context), ``url`` (``extra`` is its pinned SHA-256), ``checkout`` (an
    #: absolute file of a named root, the platform checkout or the extension
    #: root, which is ``extra``) or ``template`` (the absolute path of a template
    #: in the descriptor's directory, which is ``extra``).
    add_files: tuple[tuple[str, str, str, str | None], ...] = field(default=())
    required_files: tuple[str, ...] = field(default=())


def _require(condition: bool, where: str, message: str) -> None:
    if not condition:
        raise BuildError(f"{where}: {message}")


def _relative(where: str, value: object, what: str) -> str:
    _require(
        isinstance(value, str) and bool(value.strip()), where, f"{what} is not a path"
    )
    path = PurePosixPath(str(value).strip())
    _require(
        not path.is_absolute() and ".." not in path.parts,
        where,
        f"{what} {value!r} must be relative and stay inside its directory",
    )
    return path.as_posix()


def _checkout_path(
    where: str, value: str, what: str, platform_dir: Path | None, kind: str
) -> str:
    """The absolute path a ``${IDP_PLATFORM_CHECKOUT}/<path>`` value names.

    Only an extension project outside the checkout names one (``platform_dir``
    given). The path must stay inside the checkout, after links are followed, be a
    ``kind`` (``directory`` or ``file``) there, and, for a file, not be one git
    ignores (a directory's ignored files are left out when it is staged).
    """
    _require(
        platform_dir is not None,
        where,
        f"{what} {value!r} names the platform checkout, which only an extension "
        "project outside the checkout may do; inside it, name the path relative to "
        "the checkout's root",
    )
    relative = _relative(where, value[len(PLATFORM_CHECKOUT_PREFIX) :], what)
    root = Path(platform_dir).resolve()  # type: ignore[arg-type]
    target = root / relative
    _require(
        target.resolve().is_relative_to(root),
        where,
        f"{what} {value!r} leads outside the platform checkout",
    )
    present = target.is_dir() if kind == "directory" else target.is_file()
    _require(
        present and not (kind == "file" and target.is_symlink()),
        where,
        f"{what} {value!r} is not a {kind} of the platform checkout ({root})",
    )
    if kind == "file":
        _require(
            not _ignored_by_git(root, relative),
            where,
            f"{what} {value!r} is a file git ignores in the platform checkout, and "
            "an ignored file is never put in an image",
        )
    return str(target)


def _ignored_by_git(root: Path, relative: str) -> bool:
    """Whether git ignores ``relative`` in ``root``, asked of where it resolves to.

    The one policy (``roots.git_ignores``): a tree with no git ignores nothing,
    and inside a work tree an answer git cannot give counts as ignored.
    """
    target = (Path(root) / relative).resolve()
    base = Path(root).resolve()
    return git_ignores(
        base, target.relative_to(base) if target.is_relative_to(base) else relative
    )


def _roots(
    source_dir: Path, platform_dir: Path | None, extension_dir: Path | None
) -> Roots:
    return Roots(
        Path(source_dir),
        None if platform_dir is None else Path(platform_dir),
        None if extension_dir is None else Path(extension_dir),
    )


def read_descriptor(
    source_dir: Path,
    source: str,
    platform_dir: Path | None = None,
    extension_dir: Path | None = None,
) -> Descriptor:
    """Parse and validate ``<source>/image.json``; every problem names the file.

    ``source`` is relative to ``source_dir`` (or absolute). Where each path
    resolves, which for an extension project outside the checkout
    (``platform_dir`` given) decides which repository a path is read from:

    * ``context.path`` is relative to the descriptor's own directory, and stays in
      it, in whichever tree the descriptor is;
    * a named context is relative to ``source_dir`` (the checkout's root, or an
      out-of-tree project's directory), or, spelled
      ``${IDP_PLATFORM_CHECKOUT}/<path>`` or ``${IDP_EXTENSION_ROOT}/<path>``,
      relative to the platform checkout or to the extension root
      (``extension_dir``);
    * an ``addFiles`` ``context`` is a file of the build context, or, spelled
      with either prefix, one file of that root, so that a single file (the
      checkout's root ``template.yaml``) can be added without making the whole
      root a context.

    Every path must stay inside its root and exist when the descriptor is read.
    """
    path = Path(source_dir) / source / DESCRIPTOR
    where = f"{source}/{DESCRIPTOR}"
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise BuildError(
            f"{where} does not exist; the dockerfile recipe reads what to build from it"
        ) from None
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as error:
        raise BuildError(f"{where} is not JSON: {error}") from None
    _require(isinstance(document, dict), where, "is not a JSON object")
    _require(
        document.get("schemaVersion") == DESCRIPTOR_SCHEMA_VERSION,
        where,
        f"schemaVersion is {document.get('schemaVersion')!r}, and this build reads "
        f"{DESCRIPTOR_SCHEMA_VERSION}",
    )
    known = {
        "schemaVersion",
        "about",
        "dockerfile",
        "context",
        "contexts",
        "baseImage",
        "buildArgs",
        "huggingFaceModels",
        "qemuSafe",
        "addFiles",
        "requiredFiles",
        "timeoutMinutes",
    }
    unknown = sorted(set(document) - known)
    _require(not unknown, where, f"unknown keys {unknown}")
    dockerfile = _relative(where, document.get("dockerfile"), "dockerfile")

    context = document.get("context") or {"path": "."}
    _require(
        isinstance(context, dict) and len(context) == 1,
        where,
        "context must be {'git': {...}} or {'path': '<dir>'}",
    )
    git_repository = git_revision = context_path = None
    if "git" in context:
        git = context["git"]
        _require(isinstance(git, dict), where, "context.git is not an object")
        git_repository, git_revision = git.get("repository"), git.get("revision")
        parsed = urllib.parse.urlparse(str(git_repository or ""))
        _require(
            parsed.scheme == "https"
            and bool(parsed.netloc)
            and not parsed.username
            and not parsed.password
            and not parsed.query,
            where,
            f"context.git.repository {git_repository!r} must be a public https URL "
            "with no credentials",
        )
        _require(
            isinstance(git_revision, str) and bool(_SHA.match(git_revision)),
            where,
            f"context.git.revision {git_revision!r} must be a full 40-character "
            "commit SHA, so the build cannot follow a moving branch",
        )
    elif "path" in context:
        _require(
            not str(context["path"]).startswith("${"),
            where,
            "context.path is the descriptor's directory or one inside it; name a "
            "tree of the platform checkout as a named context instead",
        )
        relative = _relative(where, context["path"], "context.path")
        context_path = (PurePosixPath(source) / relative).as_posix()
        _require(
            (Path(source_dir) / context_path).is_dir(),
            where,
            f"context.path {relative!r} is not a directory",
        )
        # A link can lead out where '..' cannot: the build context is what the
        # descriptor's directory holds, once links are followed.
        _require(
            (Path(source_dir) / context_path)
            .resolve()
            .is_relative_to((Path(source_dir) / source).resolve()),
            where,
            f"context.path {relative!r} leads outside the descriptor's directory",
        )
    else:
        raise BuildError(f"{where}: context must be {{'git': ...}} or {{'path': ...}}")

    contexts_raw = document.get("contexts") or {}
    _require(isinstance(contexts_raw, dict), where, "contexts is not an object")
    contexts: list[tuple[str, str]] = []
    for name, value in sorted(contexts_raw.items()):
        _require(
            bool(_CONTEXT_NAME.match(str(name))),
            where,
            f"context name {name!r} is not a lowercase build-context name",
        )
        _require(
            name not in (ADDED_FILES_CONTEXT, NOTICES_CONTEXT),
            where,
            f"context name {name} is the build's own",
        )
        if isinstance(value, str) and value.startswith(PLATFORM_CHECKOUT_PREFIX):
            contexts.append(
                (
                    str(name),
                    _checkout_path(
                        where, value, f"contexts.{name}", platform_dir, "directory"
                    ),
                )
            )
            continue
        if isinstance(value, str) and value.startswith("${"):
            # ${IDP_EXTENSION_ROOT}/, or refused naming both prefixes.
            try:
                target, _root = resolve_rooted(
                    value,
                    _roots(source_dir, platform_dir, extension_dir),
                    where,
                    f"contexts.{name}",
                    "directory",
                )
            except BuildError as error:
                raise BuildError(str(error)) from None
            contexts.append((str(name), str(target)))
            continue
        rel = _relative(where, value, f"contexts.{name}")
        _require(
            (Path(source_dir) / rel).is_dir(),
            where,
            f"contexts.{name} {rel!r} is not a directory of the "
            + ("checkout" if platform_dir is None else "extension project"),
        )
        _require(
            (Path(source_dir) / rel)
            .resolve()
            .is_relative_to(Path(source_dir).resolve()),
            where,
            f"contexts.{name} {rel!r} leads outside the "
            + ("checkout" if platform_dir is None else "extension project"),
        )
        contexts.append((str(name), rel))

    base = document.get("baseImage")
    _require(isinstance(base, dict), where, "baseImage is required")
    base_arg = base.get("arg")
    _require(
        isinstance(base_arg, str) and bool(_NAME.match(base_arg)),
        where,
        f"baseImage.arg {base_arg!r} is not a build-argument name",
    )
    base_lock = base.get("lock")
    base_ref = None
    if base_lock is not None:
        _require(
            isinstance(base_lock, str) and set(base) == {"arg", "lock"},
            where,
            "baseImage gives either 'lock' or 'ref' and 'digest', not both",
        )
    else:
        ref, digest = base.get("ref"), base.get("digest")
        _require(
            isinstance(ref, str)
            and isinstance(digest, str)
            and set(base) == {"arg", "ref", "digest"},
            where,
            "baseImage needs 'lock', or 'ref' and 'digest'",
        )
        try:
            bare, embedded = split_digest(str(ref))
            _require(
                embedded is None, where, "baseImage.ref carries a digest; use 'digest'"
            )
            split_digest(f"x@{digest}")
            base_ref = ImageRef(normalize_reference(bare), str(digest))
        except ValueError as error:
            raise BuildError(f"{where}: baseImage: {error}") from None

    args_raw = document.get("buildArgs") or {}
    _require(isinstance(args_raw, dict), where, "buildArgs is not an object")
    build_args: list[tuple[str, str]] = []
    for name, value in sorted(args_raw.items()):
        _require(bool(_NAME.match(str(name))), where, f"build argument {name!r} is bad")
        _require(
            isinstance(value, str), where, f"build argument {name} is not a string"
        )
        _require(
            name not in (base_arg, "SOURCE_DATE_EPOCH"),
            where,
            f"build argument {name} is set by the build itself",
        )
        build_args.append((str(name), str(value)))

    models: list[tuple[str, str]] = []
    records: list[tuple[str, str, str, str]] = []
    for entry in document.get("huggingFaceModels") or []:
        _require(
            isinstance(entry, dict)
            and set(entry)
            in ({"model", "revision"}, {"model", "revision", "recordedBy"}),
            where,
            "each huggingFaceModels entry is {'model', 'revision'}, with an "
            "optional 'recordedBy'",
        )
        model, revision = entry["model"], entry["revision"]
        _require(
            isinstance(model, str) and bool(_MODEL.match(model)),
            where,
            f"{model!r} is not a Hub model id",
        )
        _require(
            isinstance(revision, str) and bool(_SHA.match(revision)),
            where,
            f"the revision of {model} must be a full 40-character commit SHA",
        )
        models.append((model, revision))
        if "recordedBy" in entry:
            record = entry["recordedBy"]
            _require(
                isinstance(record, dict)
                and set(record) == {"model", "file", "key"}
                and all(isinstance(v, str) and v for v in record.values()),
                where,
                f"recordedBy of {model} is {{'model', 'file', 'key'}}",
            )
            file = _relative(where, record["file"], f"recordedBy file of {model}")
            records.append((model, record["model"], file, record["key"]))
    pinned = {model for model, _ in models}
    for model, source_model, _file, _key in records:
        _require(
            source_model in pinned and source_model != model,
            where,
            f"recordedBy of {model} names {source_model!r}, which is not another "
            "model huggingFaceModels pins",
        )

    timeout = document.get("timeoutMinutes", DEFAULT_TIMEOUT_MINUTES)
    _require(
        isinstance(timeout, int) and not isinstance(timeout, bool) and timeout > 0,
        where,
        "timeoutMinutes must be a positive integer",
    )
    qemu_safe = document.get("qemuSafe", False)
    _require(isinstance(qemu_safe, bool), where, "qemuSafe must be true or false")
    add_files = _read_add_files(
        where,
        document.get("addFiles") or [],
        Path(source_dir) / source,
        platform_dir,
        extension_dir,
    )
    for _to, kind, value, _extra in add_files:
        if kind == "template":
            _check_template(where, Path(value), models, git_revision is not None)
    required = document.get("requiredFiles") or []
    _require(
        isinstance(required, list)
        and all(
            isinstance(p, str)
            and p.startswith("/")
            and not p.endswith("/")
            and ".." not in p.split("/")
            for p in required
        )
        and len(set(required)) == len(required),
        where,
        "requiredFiles must be a list of distinct absolute file paths",
    )
    return Descriptor(
        source=source,
        sha256=hashlib.sha256(raw).hexdigest(),
        dockerfile=dockerfile,
        git_repository=git_repository,
        git_revision=git_revision,
        context_path=context_path,
        contexts=tuple(contexts),
        base_arg=base_arg,  # type: ignore[arg-type]
        base_lock=base_lock,
        base_ref=base_ref,
        build_args=tuple(build_args),
        hub_models=tuple(models),
        hub_records=tuple(records),
        timeout_minutes=timeout,
        qemu_safe=qemu_safe,
        add_files=add_files,
        required_files=tuple(required),
    )


def _layer_path(name: str) -> str:
    """A layer entry's path relative to the image root: only a literal ``./`` prefix
    and leading slashes are removed, so a root-level ``.wh.<name>`` whiteout or the
    root ``.wh..wh..opq`` keeps its leading dot. ``.`` itself (the root) is empty."""
    while name.startswith("./"):
        name = name[2:]
    name = name.lstrip("/").rstrip("/")
    return "" if name == "." else name


def image_paths(layers: list[Path]) -> set[str]:
    """The non-directory paths of an image whose layer blobs are ``layers``, base
    first: each layer's entries added, and its OCI whiteouts (``.wh.<name>`` and
    the opaque ``.wh..wh..opq``) removing what the layers below held."""
    present: set[str] = set()
    for blob in layers:
        with open(blob, "rb") as raw_file:
            magic = raw_file.read(2)
        opener = gzip.open if magic == b"\x1f\x8b" else open
        with opener(blob, "rb") as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
            added: set[str] = set()
            for member in tar:
                name = _layer_path(member.name)
                if not name:
                    continue
                parent, _, base = name.rpartition("/")
                if base == ".wh..wh..opq":
                    prefix = f"{parent}/" if parent else ""
                    present = {p for p in present if not p.startswith(prefix)}
                elif base.startswith(".wh."):
                    gone = f"{parent}/{base[4:]}" if parent else base[4:]
                    present = {
                        p for p in present if p != gone and not p.startswith(f"{gone}/")
                    }
                elif not member.isdir():
                    added.add(name)
            present |= added
    return present


def missing_required_files(descriptor: Descriptor, layers: list[Path]) -> list[str]:
    if not descriptor.required_files:
        return []
    present = image_paths(layers)
    return [p for p in descriptor.required_files if p.lstrip("/") not in present]


def _read_add_files(
    where: str,
    entries: object,
    descriptor_dir: Path,
    platform_dir: Path | None = None,
    extension_dir: Path | None = None,
) -> tuple[tuple[str, str, str, str | None], ...]:
    _require(isinstance(entries, list), where, "addFiles is not a list")
    found: list[tuple[str, str, str, str | None]] = []
    seen: set[str] = set()
    for entry in entries:  # type: ignore[union-attr]
        _require(isinstance(entry, dict), where, "an addFiles entry is not an object")
        to = entry.get("to")
        _require(
            isinstance(to, str)
            and to.startswith("/")
            and ".." not in PurePosixPath(to).parts
            and not to.endswith("/"),
            where,
            f"addFiles 'to' {to!r} must be an absolute file path with no '..'",
        )
        _require(to not in seen, where, f"addFiles names {to} twice")
        seen.add(str(to))
        if set(entry) == {"to", "context"} and str(entry["context"]).startswith(
            PLATFORM_CHECKOUT_PREFIX
        ):
            target = _checkout_path(
                where, str(entry["context"]), "addFiles context", platform_dir, "file"
            )
            found.append((str(to), "checkout", target, str(platform_dir)))
        elif set(entry) == {"to", "context"} and str(entry["context"]).startswith(
            EXTENSION_PREFIX
        ):
            # One file of the extension's repository; staged as a checkout file is.
            file, root = resolve_rooted(
                str(entry["context"]),
                _roots(Path("."), platform_dir, extension_dir),
                where,
                "addFiles context",
                "file",
            )
            found.append((str(to), "checkout", str(file), str(root)))
        elif set(entry) == {"to", "context"}:
            rel = _relative(where, entry["context"], "addFiles context")
            found.append((str(to), "context", rel, None))
        elif set(entry) == {"to", "url", "sha256"}:
            url, digest = entry["url"], entry["sha256"]
            parsed = urllib.parse.urlparse(str(url))
            _require(
                parsed.scheme == "https"
                and bool(parsed.netloc)
                and not parsed.username
                and not parsed.password,
                where,
                f"addFiles url {url!r} must be an https URL with no credentials",
            )
            _require(
                isinstance(digest, str) and bool(_HEX64.match(digest)),
                where,
                f"addFiles sha256 of {url} must be 64 lowercase hex digits",
            )
            found.append((str(to), "url", str(url), str(digest)))
        elif set(entry) == {"to", "template"}:
            rel = _relative(where, entry["template"], "addFiles template")
            base = Path(descriptor_dir).resolve()
            target = Path(descriptor_dir) / rel
            _require(
                target.is_file()
                and not target.is_symlink()
                and target.resolve().is_relative_to(base),
                where,
                f"addFiles template {rel!r} is not a file of the descriptor's "
                "directory",
            )
            _require(
                not _ignored_by_git(base, rel),
                where,
                f"addFiles template {rel!r} is a file git ignores, and an ignored "
                "file is never put in an image",
            )
            found.append((str(to), "template", str(target), str(base)))
        else:
            raise BuildError(
                f"{where}: an addFiles entry is {{'to', 'context'}}, "
                "{'to', 'url', 'sha256'} or {'to', 'template'}"
            )
    return tuple(found)


def stage_added_files(
    descriptor: Descriptor,
    build_context: Path,
    cache: Path,
    fetch: Callable[[str], bytes] | None = None,
    hub_fetch: Callable[[str], object] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[Path, str] | None:
    """The ``addFiles`` as a tree under their image paths; ``(dir, hash)``."""
    if not descriptor.add_files:
        return None
    fetch = fetch or fetch_bytes
    hub_fetch = hub_fetch or fetch_json
    blobs: list[tuple[str, bytes]] = []
    for to, kind, value, digest in descriptor.add_files:
        if kind == "checkout":
            # One file of the platform checkout, checked again as it is read.
            path, root = Path(value), Path(str(digest)).resolve()
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise BuildError(
                    f"{descriptor.source}/{DESCRIPTOR}: addFiles names {value}, "
                    "which is a link or leads outside its root"
                )
            if not path.is_file():
                raise BuildError(
                    f"{descriptor.source}/{DESCRIPTOR}: addFiles names {value}, "
                    "which is not a file of its root"
                )
            data = path.read_bytes()
        elif kind == "context":
            path = Path(build_context) / value
            root = Path(build_context).resolve()
            if path.is_symlink() or root not in path.resolve().parents:
                raise BuildError(
                    f"{descriptor.source}/{DESCRIPTOR}: addFiles names {value}, "
                    "which is a link or leads outside the build context"
                )
            if not path.is_file():
                raise BuildError(
                    f"{descriptor.source}/{DESCRIPTOR}: addFiles names {value}, "
                    "which is not a file of the build context"
                )
            data = path.read_bytes()
        elif kind == "template":
            path, root = Path(value), Path(str(digest)).resolve()
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise BuildError(
                    f"{descriptor.source}/{DESCRIPTOR}: addFiles template {value} "
                    "is a link or leads outside the descriptor's directory"
                )
            data = render_template(
                descriptor,
                path.read_text(encoding="utf-8"),
                (Path(build_context) / descriptor.dockerfile).read_text(
                    encoding="utf-8"
                ),
                hub_fetch,
                environ,
            ).encode("utf-8")
        else:
            try:
                data = fetch(value)
            except Exception as error:  # noqa: BLE001 - reported with the URL
                raise BuildError(f"could not fetch {value}: {error}") from None
            actual = hashlib.sha256(data).hexdigest()
            if actual != digest:
                raise BuildError(
                    f"{value} hashes to {actual}, and "
                    f"{descriptor.source}/{DESCRIPTOR} pins {digest}"
                )
        blobs.append((to.lstrip("/"), data))
    content = hashlib.sha256(
        repr([(name, hashlib.sha256(d).hexdigest()) for name, d in blobs]).encode()
    ).hexdigest()
    final = cache / "added-files" / content
    with key_lock(f"added:{content}"):
        if not final.is_dir():
            staging = fresh_dir(cache / "added-files" / f".{content}")
            for name, data in blobs:
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                target.chmod(0o644)
            publish_dir(staging, final)
    return final, content


def with_added_files(dockerfile_text: str) -> str:
    """The Dockerfile with the added files copied into its final stage."""
    return (
        dockerfile_text.rstrip("\n")
        + "\n\n# Added by the dockerfile recipe (addFiles in image.json).\n"
        + f"COPY --from={ADDED_FILES_CONTEXT} . /\n"
    )


#: ``{{ name }}`` in an ``addFiles`` template.
_PLACEHOLDER = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
_HUB_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})T")


def _placeholders(text: str) -> list[str]:
    return _PLACEHOLDER.findall(text)


def _check_template(
    where: str, path: Path, models: list[tuple[str, str]], git: bool
) -> None:
    """Refuse a template naming a value the descriptor cannot supply.

    Values read from the Dockerfile (``arg.``, ``pip.``) are checked when the
    template is rendered, because the Dockerfile is in the build context.
    """
    text = path.read_text(encoding="utf-8")
    leftover = _PLACEHOLDER.sub("", text)
    _require(
        "{{" not in leftover and "}}" not in leftover,
        where,
        f"addFiles template {path.name} has a '{{{{' or '}}}}' that is not a "
        "placeholder",
    )
    hub = {model for model, _ in models}
    for name in _placeholders(text):
        if name == "date":
            _require(
                bool(models),
                where,
                f"{path.name}: {{{{ date }}}} is the latest commit date of the "
                "pinned huggingFaceModels, and the descriptor pins none",
            )
        elif name in ("source.repository", "source.revision"):
            _require(
                git,
                where,
                f"{path.name}: {{{{ {name} }}}} needs a git context",
            )
        elif name.startswith("hub."):
            _require(
                name[4:] in hub,
                where,
                f"{path.name}: {{{{ {name} }}}} names a model huggingFaceModels "
                "does not pin",
            )
        elif name.startswith("arg."):
            _require(
                bool(_NAME.match(name[4:])),
                where,
                f"{path.name}: {{{{ {name} }}}} is not a build-argument name",
            )
        elif name.startswith("pip."):
            _require(
                bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name[4:])),
                where,
                f"{path.name}: {{{{ {name} }}}} is not a package name",
            )
        else:
            raise BuildError(
                f"{where}: {path.name}: unknown placeholder {{{{ {name} }}}}; a "
                "template may use date, source.repository, source.revision, "
                "hub.<model>, arg.<NAME> and pip.<package>"
            )


def _dockerfile_arg(dockerfile_text: str, name: str) -> str | None:
    """The one default the Dockerfile's ``ARG name=<default>`` lines give."""
    found = {
        value.strip("\"'")
        for value in re.findall(
            rf"^\s*ARG\s+{re.escape(name)}=(\S+)\s*$", dockerfile_text, re.MULTILINE
        )
    }
    if len(found) > 1:
        raise BuildError(
            f"the Dockerfile gives ARG {name} the defaults {sorted(found)}"
        )
    return next(iter(found), None)


def _dockerfile_pip_pin(dockerfile_text: str, package: str) -> str:
    """The one version the Dockerfile pins ``package`` to with ``package==<v>``."""
    found = set(
        re.findall(
            rf"(?<![A-Za-z0-9_.-]){re.escape(package)}==([A-Za-z0-9.+!_-]+)",
            dockerfile_text,
        )
    )
    if len(found) != 1:
        raise BuildError(
            f"the Dockerfile pins {package} to {sorted(found) or 'no version'}; a "
            "template names it only when it pins exactly one"
        )
    return next(iter(found))


def _hub_date(
    descriptor: Descriptor,
    fetch: Callable[[str], object],
    environ: Mapping[str, str] | None,
) -> str:
    """The latest commit date (UTC, ``YYYY-MM-DD``) of the pinned Hub revisions.

    A commit's date is fixed by the commit, so the notice carries the same date
    on every build; the clock is never read.
    """
    environ = os.environ if environ is None else environ
    endpoint = (environ.get(HUB_ENDPOINT_VARIABLE) or DEFAULT_HUB_ENDPOINT).rstrip("/")
    if urllib.parse.urlparse(endpoint).scheme != "https":
        raise BuildError(f"{HUB_ENDPOINT_VARIABLE} {endpoint!r} is not an https URL")
    dates: list[str] = []
    for model, revision in descriptor.hub_models:
        url = f"{endpoint}/api/models/{model}/revision/{revision}"
        try:
            answer = fetch(url)
        except Exception as error:  # noqa: BLE001 - reported with the model named
            raise BuildError(
                f"could not read the date of revision {revision} of {model} from "
                f"the Hub: {error}"
            ) from None
        when = answer.get("lastModified") if isinstance(answer, dict) else None
        matched = _HUB_DATE.match(str(when or ""))
        if not isinstance(answer, dict) or answer.get("sha") != revision or not matched:
            raise BuildError(
                f"the Hub gave no commit date for revision {revision} of {model}"
            )
        dates.append(matched.group(1))
    return max(dates)


def render_template(
    descriptor: Descriptor,
    template: str,
    dockerfile_text: str,
    hub_fetch: Callable[[str], object] | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """An ``addFiles`` template with each ``{{ name }}`` replaced by its pin.

    ``date``
        The latest commit date of the ``huggingFaceModels`` revisions, from the Hub.
    ``source.repository``, ``source.revision``
        The git context.
    ``hub.<model>``
        The revision ``huggingFaceModels`` pins for ``<model>``.
    ``arg.<NAME>``
        The build argument: its ``buildArgs`` value, else the one default the
        Dockerfile's ``ARG <NAME>=<default>`` gives it.
    ``pip.<package>``
        The one version the Dockerfile pins with ``<package>==<version>``.

    A name with no value is refused, so a notice never states a value nobody
    pinned.
    """
    args = dict(descriptor.build_args)
    hub = dict(descriptor.hub_models)
    cache: dict[str, str] = {}

    def value(name: str) -> str:
        if name in cache:
            return cache[name]
        if name == "date":
            found = _hub_date(descriptor, hub_fetch or fetch_json, environ)
        elif name == "source.repository" and descriptor.git_repository:
            found = descriptor.git_repository
        elif name == "source.revision" and descriptor.git_revision:
            found = descriptor.git_revision
        elif name.startswith("hub.") and name[4:] in hub:
            found = hub[name[4:]]
        elif name.startswith("arg."):
            given = args.get(name[4:]) or _dockerfile_arg(dockerfile_text, name[4:])
            if not given:
                raise BuildError(
                    f"{descriptor.source}: build argument {name[4:]} has no value "
                    "in buildArgs or the Dockerfile"
                )
            found = given
        elif name.startswith("pip."):
            found = _dockerfile_pip_pin(dockerfile_text, name[4:])
        else:
            raise BuildError(f"{descriptor.source}: no value for {{{{ {name} }}}}")
        cache[name] = found
        return found

    return _PLACEHOLDER.sub(lambda match: value(match.group(1)), template)


def fetch_bytes(url: str) -> bytes:
    """GET ``url``: an https URL, checked by the caller against its pin."""
    with urllib.request.urlopen(url, timeout=120) as response:  # nosec B310 - https only, checked at parse
        return response.read()


def base_image(
    descriptor: Descriptor,
    images: Mapping[str, ImageRef],
    mirrors: tuple = (),
) -> ImageRef:
    """The pinned ``FROM`` image: the resolved lock entry, or the descriptor's own."""
    if descriptor.base_lock is not None:
        if descriptor.base_lock not in images:
            raise BuildError(
                f"{descriptor.source}/{DESCRIPTOR}: baseImage.lock "
                f"{descriptor.base_lock!r} is not an image of "
                f"images/base-images.lock.json ({', '.join(sorted(images))})"
            )
        return images[descriptor.base_lock]
    assert descriptor.base_ref is not None
    return ImageRef(
        apply_mirrors(descriptor.base_ref.name, mirrors), descriptor.base_ref.digest
    )


# --------------------------------------------------------------------------- #
# Can this host execute arm64 build steps?
# --------------------------------------------------------------------------- #


def arm64_execution(machine: str | None = None, binfmt: Path | None = None) -> str:
    """``"native"`` on an arm64 host, ``"emulated"`` where QEMU is registered.

    Raises a :class:`BuildError` naming both remedies when neither holds.
    """
    machine = (machine if machine is not None else platform.machine()).lower()
    if machine in ("aarch64", "arm64"):
        return "native"
    path = BINFMT_AARCH64 if binfmt is None else binfmt
    try:
        registered = path.read_text(encoding="utf-8").splitlines()[:1] == ["enabled"]
    except OSError:
        registered = False
    if registered:
        return "emulated"
    raise BuildError(
        f"this {machine or 'unknown'} host cannot run the arm64 build steps of a "
        "dockerfile-recipe image: QEMU is not registered for arm64 binaries "
        f"({path} is missing or disabled). Publish from an arm64 Linux host, or "
        "register QEMU once with `docker run --privileged --rm "
        "tonistiigi/binfmt --install arm64` (emulated builds are much slower)"
    )


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


def _source_files(root: Path) -> list[str]:
    # Imported here so this module loads without python_build's own imports.
    from .python_build import source_files  # noqa: PLC0415

    return [
        name
        for name in source_files(root)
        if not any(part in CONTEXT_EXCLUDED_DIRS for part in name.split("/")[:-1])
    ]


def stage_tree(source_dir: Path, relative: str, cache: Path) -> tuple[Path, str]:
    """The tracked files of a checkout directory, copied into the cache; ``(dir, hash)``."""
    root = Path(source_dir) / relative
    files = _source_files(root)
    if not files:
        raise BuildError(
            f"{relative} has no files to send to the build; if it holds files, git "
            "reports them as ignored, and an ignored file is never put in an image"
        )
    # The copy below reads through links, so a link out of the directory would put
    # the file it names (anything on the publishing host) into the image.
    resolved_root = root.resolve()
    for name in files:
        target = root / name
        if target.is_symlink() and target.is_dir():
            raise BuildError(
                f"{relative}/{name} is a link to a directory, which a build context "
                "does not follow; copy the files instead"
            )
        if target.is_symlink() and resolved_root not in target.resolve().parents:
            raise BuildError(
                f"{relative}/{name} is a link to {os.readlink(target)}, outside "
                f"{relative}; a build context sends only files inside it"
            )
    content = tree_hash(root, files)
    final = cache / "contexts" / content
    # Two images can name the same tree (lib/idp_common_pkg), so one stages it.
    with key_lock(f"context:{content}"):
        if final.is_dir():
            return final, content
        staging = fresh_dir(cache / "contexts" / f".{content}")
        tree = staging / "tree"
        tree.mkdir()
        for name in files:
            target = tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((root / name).read_bytes())
            target.chmod(0o755 if os.stat(root / name).st_mode & 0o111 else 0o644)
        publish_dir(tree, final)
        staging.rmdir()
    return final, content


def fetch_git(
    repository: str, revision: str, cache: Path, runner: Runner
) -> tuple[Path, str]:
    """``git archive`` of ``revision``, after checking a branch or tag contains it.

    Cached per repository and commit: the same commit SHA read from another
    repository must pass that repository's branch-or-tag check of its own.
    """
    repo_key = hashlib.sha256(repository.encode()).hexdigest()[:24]
    with key_lock(f"git:{repo_key}:{revision}"):
        return _fetch_git(
            repository,
            revision,
            cache / "git-contexts" / repo_key,
            cache / "git" / repo_key,
            runner,
        )


def _fetch_git(
    repository: str, revision: str, contexts: Path, clone: Path, runner: Runner
) -> tuple[Path, str]:
    final = contexts / revision
    if final.is_dir():
        return final, tree_hash(final)
    if not (clone / "HEAD").is_file() and not (clone / ".git").is_dir():
        clone.mkdir(parents=True, exist_ok=True)
        runner.run(["git", "init", "-q", "."], "initialising the source cache", clone)
        runner.run(
            ["git", "remote", "add", "upstream", repository],
            "adding the source remote",
            clone,
        )
    # Commits and trees only (cheap); git archive fetches the blobs it needs.
    runner.run(
        [
            "git",
            "fetch",
            "-q",
            "--filter=blob:none",
            "upstream",
            "+refs/heads/*:refs/remotes/upstream/*",
            "+refs/tags/*:refs/tags/*",
        ],
        f"fetching {repository}",
        clone,
        timeout=1800,
    )
    exists = runner.run(
        ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
        f"looking up {revision}",
        clone,
        check=False,
    )
    containing = runner.run(
        [
            "git",
            "for-each-ref",
            "--contains",
            revision,
            "refs/remotes/upstream",
            "refs/tags",
        ],
        f"finding a branch or tag of {repository} that contains {revision}",
        clone,
        check=False,
    )
    if exists.returncode != 0 or not containing.stdout.strip():
        raise BuildError(
            f"{revision} is on no branch or tag of {repository}; GitHub also serves a "
            "fork's commits through the parent's URL, so such a commit is refused"
        )
    archive = contexts / f".{revision}.tar"
    archive.parent.mkdir(parents=True, exist_ok=True)
    runner.run(
        ["git", "archive", "--format=tar", "-o", str(archive), revision],
        f"archiving {revision}",
        clone,
        timeout=1800,
    )
    staging = fresh_dir(contexts / f".{revision}")
    with tarfile.open(archive) as tar:
        tar.extractall(staging, filter="data")
    archive.unlink()
    publish_dir(staging, final)
    return final, tree_hash(final)


def fetch_json(url: str) -> object:
    """GET ``url`` and parse JSON; the Hub's API is public for a public model."""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310 - https only, checked by the caller
        return json.loads(response.read())


def verify_hub_revisions(
    descriptor: Descriptor,
    environ: Mapping[str, str] | None = None,
    fetch: Callable[[str], object] = fetch_json,
) -> None:
    """Refuse a model revision that is not a commit of that model on the Hub."""
    environ = os.environ if environ is None else environ
    endpoint = (environ.get(HUB_ENDPOINT_VARIABLE) or DEFAULT_HUB_ENDPOINT).rstrip("/")
    if urllib.parse.urlparse(endpoint).scheme != "https":
        raise BuildError(f"{HUB_ENDPOINT_VARIABLE} {endpoint!r} is not an https URL")
    for model, revision in descriptor.hub_models:
        url = f"{endpoint}/api/models/{model}/revision/{revision}"
        try:
            answer = fetch(url)
        except Exception as error:  # noqa: BLE001 - reported with the model named
            raise BuildError(
                f"could not check revision {revision} of {model} with the Hub: {error}"
            ) from None
        sha = answer.get("sha") if isinstance(answer, dict) else None
        if sha != revision:
            raise BuildError(
                f"Hub revision {revision} of {model} resolves to {sha!r}: it is not a "
                "commit, so a later build could serve other weights"
            )
    pins = dict(descriptor.hub_models)
    for model, source_model, file, key in descriptor.hub_records:
        url = f"{endpoint}/{source_model}/resolve/{pins[source_model]}/{file}"
        try:
            answer = fetch(url)
        except Exception as error:  # noqa: BLE001 - reported with the model named
            raise BuildError(
                f"could not read {file} of {source_model} at {pins[source_model]} "
                f"to check the revision of {model}: {error}"
            ) from None
        recorded = answer.get(key) if isinstance(answer, dict) else None
        if recorded != pins[model]:
            raise BuildError(
                f"{source_model} at {pins[source_model]} records {key} "
                f"{recorded!r} in {file}, and the descriptor pins {model} at "
                f"{pins[model]}: the build downloads the recorded revision, so the "
                "pin would name other weights"
            )


def build_arguments(descriptor: Descriptor, base: ImageRef) -> dict[str, str]:
    arguments = dict(descriptor.build_args)
    arguments[descriptor.base_arg] = base.pinned
    return arguments


def labels(descriptor: Descriptor) -> dict[str, str]:
    found = {"org.idp.image.recipe": "dockerfile"}
    if descriptor.git_revision:
        found["org.idp.image.source-repository"] = str(descriptor.git_repository)
        found["org.idp.image.source-revision"] = descriptor.git_revision
    return found
