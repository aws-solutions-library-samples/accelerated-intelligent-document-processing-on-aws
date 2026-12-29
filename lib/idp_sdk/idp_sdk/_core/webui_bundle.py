# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publisher's web UI bundle stage: build ``src/ui`` once, zip it, describe it.

The web UI carries no stack value (it reads them at load time from
``runtime-config.json``), so one build serves every stack and both hosting modes.
This stage builds it at publish time and produces ``webui-<16 hex>.zip``: the build
directory plus ``webui-manifest.json``, which lists every file with its size,
SHA-256, content type and cache class. The deploy-time ``WebUIDeployer`` custom
resource (``src/lambda/webui_deployer``) copies the zip's files into the stack's
``WebUIBucket`` with those headers and writes ``runtime-config.json`` beside them.

The 16 hex digits are the first 16 of the SHA-256 of the build directory (each file's
relative path and SHA-256, sorted), so the name changes exactly when a built byte
changes, and the template's ``BundleKey`` with it. The zip itself is deterministic:
entries sorted, fixed timestamps and permissions.

The build:

* ``npm ci`` with the publisher's environment, so the npm registry mirror
  (``--npm-registry``, passed as ``npm_config_registry`` in the environment
  ``IDPPublisher.tool_environment`` builds) is used.
* with lint enabled, ``npm run lint`` and ``npm run typecheck``.
* ``npm run build:checked`` (``src/ui/scripts/build-without-stack-values.mjs``):
  the production build with a recognisable fake value in every ``VITE_*`` variable,
  failed if any reaches the output. Every ``VITE_*`` variable of the publisher's own
  environment is removed first, so a developer's ``.env``-style exports cannot reach
  the release either way.
* the third-party inventory: the build records its module graph
  (``IDP_UI_MODULE_GRAPH``, ``src/ui/scripts/vite-plugin-module-graph.mjs``), and
  ``idp_sdk._core.third_party`` turns it into the list of npm packages in the
  bundle, kept beside the cached zip (``third-party-ui-inventory.json``); a cached
  bundle without it is rebuilt. The release's notice is made from it and the
  images, and the publisher adds that notice to the bundle as
  ``/third-party-notices.txt`` with :func:`with_file`.

Nothing here talks to AWS; the publisher uploads the zip. Every external program is
run through a ``runner`` callable, so the stage is tested offline with a stub.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import third_party

#: The bundle's own file list, at the root of the zip.
BUNDLE_MANIFEST = "webui-manifest.json"
BUNDLE_SCHEMA = 1
#: Where the publisher puts bundles, relative to the release prefix.
BUNDLE_PREFIX = "webui/"
#: The two file classes that are cached as immutable. The deployer applies the
#: same patterns (src/lambda/webui_deployer/index.py), so a manifest cannot make
#: anything else immutable. A hashed Vite asset changes its name when its content
#: changes.
HASHED_ASSET = re.compile(r"^assets/[^/]+-[A-Za-z0-9_-]{8}\.[A-Za-z0-9]+$")
#: The Monaco editor's files, which the UI build copies from the installed
#: monaco-editor package to ``monaco/<version>/`` (src/ui/scripts/
#: vite-plugin-monaco-assets.mjs). A published npm version never changes its
#: contents, and another version is another path, so these never change in place.
#: The build also puts the package's own LICENSE and ThirdPartyNotices.txt there; a
#: change to what it copies into that directory needs a new editor version.
VERSIONED_EDITOR_ASSET = re.compile(
    r"^monaco/\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?/[^/]+(?:/[^/]+)*$"
)
#: Names the deployment writes itself, which a build may not contain.
RESERVED_NAMES = frozenset(
    {BUNDLE_MANIFEST, "runtime-config.json", ".idp-webui-manifest.json"}
)
RESERVED_PREFIXES = ("features/", "assets/.encrypted-")

#: Content types by extension. A fixed table rather than the host's ``mimetypes``,
#: which differ between hosts and would make the manifest, and so the bundle's
#: name, depend on where it was built.
CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".wasm": "application/wasm",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"
#: The fixed timestamp of every zip entry (the earliest a zip can hold).
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)

Runner = Callable[[Sequence[str], str, Mapping[str, str]], int]


class BundleError(RuntimeError):
    """The UI could not be built or bundled; the message says why."""


@dataclass(frozen=True)
class Bundle:
    """A built bundle on disk."""

    path: Path
    bundle_id: str  # "webui-<16 hex>"
    files: int

    @property
    def key(self) -> str:
        """The bundle's key under the release prefix (``webui/webui-<16 hex>.zip``)."""
        return f"{BUNDLE_PREFIX}{self.bundle_id}.zip"


def content_type(path: str) -> str:
    return CONTENT_TYPES.get(Path(path).suffix.lower(), DEFAULT_CONTENT_TYPE)


def is_immutable(path: str) -> bool:
    """Whether ``path`` never changes in place: a hashed asset or a versioned editor file."""
    return bool(HASHED_ASSET.match(path) or VERSIONED_EDITOR_ASSET.match(path))


def cache_class(path: str) -> str:
    """``immutable`` for a hashed asset under ``assets/`` or an editor file under
    ``monaco/<version>/``, else ``no-cache``."""
    return "immutable" if is_immutable(path) else "no-cache"


def _files(build_dir: Path) -> list[Path]:
    found = []
    for root, dirs, names in os.walk(build_dir):
        for name in names:
            path = Path(root) / name
            if path.is_symlink():
                raise BundleError(
                    f"{path} is a symbolic link; a bundle holds files only"
                )
            found.append(path)
    return sorted(found, key=lambda p: p.relative_to(build_dir).as_posix())


#: Directories of ``src/ui`` that are build output or installed dependencies, not
#: source; a change in them does not change the bundle.
SOURCE_EXCLUDED_DIRS = frozenset({"node_modules", "build", "dist", ".aws-sam", ".git"})
SOURCE_EXCLUDED_SUFFIXES = (".log",)


def source_checksum(ui_dir: Path) -> str:
    """SHA-256 of every source file of ``ui_dir``: relative path and content.

    The bundle cache is keyed on it. The path is part of the digest, so a rename
    with identical contents is a change (the publisher's directory checksum hashes
    contents only and would reuse the previous bundle). Dotfiles count, so the
    pseudo-locale marker the build reads moves it.
    """
    digest = hashlib.sha256()
    for root, dirs, names in os.walk(ui_dir):
        dirs[:] = sorted(d for d in dirs if d not in SOURCE_EXCLUDED_DIRS)
        for name in sorted(names):
            if name.endswith(SOURCE_EXCLUDED_SUFFIXES):
                continue
            path = Path(root) / name
            rel = path.relative_to(ui_dir).as_posix()
            content = hashlib.sha256(path.read_bytes()).hexdigest()
            digest.update(f"{rel}\0{content}\n".encode())
    return digest.hexdigest()


def _relative(build_dir: Path, path: Path) -> str:
    return path.relative_to(build_dir).as_posix()


def manifest_for(build_dir: Path) -> dict:
    """The bundle manifest of ``build_dir``; refuses a name the deployment owns."""
    if not (build_dir / "index.html").is_file():
        raise BundleError(f"{build_dir} has no index.html; the UI build did not run")
    entries = []
    tree = hashlib.sha256()
    for path in _files(build_dir):
        rel = _relative(build_dir, path)
        if rel in RESERVED_NAMES or rel.startswith(RESERVED_PREFIXES):
            raise BundleError(
                f"the UI build wrote {rel}, which the deployment writes or owns"
            )
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        tree.update(f"{rel}\0{digest}\n".encode())
        entries.append(
            {
                "path": rel,
                "size": len(data),
                "sha256": digest,
                "contentType": content_type(rel),
                "cacheClass": cache_class(rel),
            }
        )
    return {
        "schemaVersion": BUNDLE_SCHEMA,
        "bundle": f"webui-{tree.hexdigest()[:16]}",
        "files": entries,
    }


def _zip_entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    info.create_system = 3
    return info


def write_bundle(build_dir: Path, out_dir: Path) -> Bundle:
    """Zip ``build_dir`` with its manifest into ``out_dir``; deterministic."""
    manifest = manifest_for(build_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{manifest['bundle']}.zip"
    partial = target.with_suffix(".zip.partial")
    with zipfile.ZipFile(partial, "w") as archive:
        for entry in manifest["files"]:
            archive.writestr(
                _zip_entry(entry["path"]), (build_dir / entry["path"]).read_bytes()
            )
        archive.writestr(
            _zip_entry(BUNDLE_MANIFEST),
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        )
    partial.replace(target)
    return Bundle(target, manifest["bundle"], len(manifest["files"]))


def read_bundle(path: Path) -> Bundle:
    """A bundle zip written by :func:`write_bundle`, from its own manifest."""
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read(BUNDLE_MANIFEST))
    return Bundle(path, manifest["bundle"], len(manifest["files"]))


#: Variables the release build must not see beyond the ``VITE_*`` ones: the local
#: pseudo-locale flag (``src/ui/scripts/i18n/vite-plugin-catalogs.mjs``). A
#: published build is flagged only by the ``src/ui/.pseudo-locale`` marker, which
#: the publisher announces and the bundle's source checksum covers.
BUILD_ENV_REMOVED = frozenset({"IDP_UI_PSEUDO_LOCALE"})


def build_environment(base: Mapping[str, str]) -> dict[str, str]:
    """``base`` without any ``VITE_*`` variable or local build flag (mirrors stay)."""
    return {
        k: v
        for k, v in base.items()
        if not k.upper().startswith("VITE_") and k not in BUILD_ENV_REMOVED
    }


def default_runner(command: Sequence[str], cwd: str, env: Mapping[str, str]) -> int:
    return subprocess.run(  # nosec B603 - fixed npm argument lists, no shell
        list(command), cwd=cwd, env=dict(env), check=False
    ).returncode


def build_ui(
    ui_dir: Path,
    *,
    lint: bool,
    env: Mapping[str, str],
    runner: Runner = default_runner,
    module_graph: Path | None = None,
) -> Path:
    """Build ``ui_dir`` and return its ``build`` directory.

    With ``module_graph``, the build writes its module graph there, and a build
    that did not is refused.
    """
    if not (ui_dir / "package.json").is_file():
        raise BundleError(f"{ui_dir} has no package.json")
    npm = shutil.which("npm", path=env.get("PATH")) or "npm"
    steps: list[tuple[str, list[str]]] = [("npm ci", [npm, "ci"])]
    if lint:
        steps.append(("UI lint", [npm, "run", "lint"]))
        steps.append(("UI typecheck", [npm, "run", "typecheck"]))
    steps.append(("UI build", [npm, "run", "build:checked"]))
    clean = build_environment(env)
    if module_graph is not None:
        clean[third_party.webui.GRAPH_VARIABLE] = str(Path(module_graph).resolve())
        Path(module_graph).unlink(missing_ok=True)
    build_dir = ui_dir / "build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    for name, command in steps:
        code = runner(command, str(ui_dir), clean)
        if code != 0:
            raise BundleError(f"{name} failed (exit code {code})")
    if not (build_dir / "index.html").is_file():
        raise BundleError(f"the UI build left no {build_dir / 'index.html'}")
    if module_graph is not None and not Path(module_graph).is_file():
        raise BundleError(
            f"the UI build wrote no module graph to {module_graph}; the bundle's "
            "third-party notice is made from it"
        )
    return build_dir


#: The module graph's name in a bundle's cache slot.
MODULE_GRAPH_FILE = "module-graph.json"


def record_third_party_inventory(ui_dir: Path, graph: Path, slot: Path) -> None:
    """Keep the npm packages the module graph shows in the bundle, in ``slot``."""
    try:
        inventory = third_party.web_ui_inventory(ui_dir, graph)
    except third_party.webui.GraphError as error:
        raise BundleError(str(error)) from None
    inventory.save(slot / third_party.UI_INVENTORY_FILE)


def with_file(bundle: Bundle, name: str, data: bytes, out_dir: Path) -> Bundle:
    """``bundle`` with one more file, as a new bundle in ``out_dir``.

    The bundle's files are copied out of its zip, ``name`` is added, and the
    result is zipped by :func:`write_bundle`, so it has its own manifest and its
    own content-derived name. The publisher adds the release's third-party notice
    this way, after the notice exists; ``bundle`` itself is left as it is.
    """
    if name in RESERVED_NAMES or name.startswith(RESERVED_PREFIXES):
        raise BundleError(f"{name} is a name the deployment writes or owns")
    staging = Path(out_dir) / f".{bundle.bundle_id}-staging"
    if staging.exists():
        shutil.rmtree(staging)
    with zipfile.ZipFile(bundle.path) as archive:
        for entry in archive.infolist():
            if entry.filename == BUNDLE_MANIFEST or entry.filename.endswith("/"):
                continue
            target = staging / entry.filename
            if not target.resolve().is_relative_to(staging.resolve()):
                raise BundleError(
                    f"{bundle.path} holds an entry outside the bundle: {entry.filename}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(entry))
    (staging / name).write_bytes(data)
    try:
        return write_bundle(staging, Path(out_dir))
    finally:
        shutil.rmtree(staging)


def ui_inventory(bundle: Bundle) -> "third_party.UiInventory":
    """The third-party inventory of a bundle :func:`build_bundle` made."""
    return third_party.UiInventory.load(
        bundle.path.parent / third_party.UI_INVENTORY_FILE
    )


def build_bundle(
    ui_dir: Path,
    cache_dir: Path,
    source_checksum: str,
    *,
    lint: bool,
    env: Mapping[str, str],
    runner: Runner = default_runner,
) -> tuple[Bundle, bool]:
    """``(bundle, built)``: the bundle for this UI source, built only when needed.

    The bundle of a source checksum is kept in
    ``cache_dir/<checksum[:16]>-<lint|nolint>/``, so an unchanged ``src/ui`` publishes
    the same zip without running npm, and a bundle built without the lint is not
    reused by a publish that asks for it. ``built`` says whether npm ran. The slot
    also holds the build's module graph and the UI's third-party inventory.
    """
    slot = cache_dir / f"{source_checksum[:16]}-{'lint' if lint else 'nolint'}"
    cached = sorted(slot.glob("webui-*.zip")) if slot.is_dir() else []
    if len(cached) == 1 and (slot / third_party.UI_INVENTORY_FILE).is_file():
        try:
            return read_bundle(cached[0]), False
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            pass
    if cache_dir.is_dir():
        shutil.rmtree(cache_dir)
    slot.mkdir(parents=True)
    graph = slot / MODULE_GRAPH_FILE
    build_dir = build_ui(ui_dir, lint=lint, env=env, runner=runner, module_graph=graph)
    record_third_party_inventory(ui_dir, graph, slot)
    return write_bundle(build_dir, slot), True
