# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``terraform`` build context of the ``python-terraform`` recipe.

The recipe's image runs Terraform in an ECS task, with no network route to the
Terraform registry. This module prepares, on the publishing host, what the image
copies to ``/opt/idp-terraform/``:

``bin/terraform``
    The Terraform release named by ``runner.terraform`` in
    ``scripts/terraform_binaries.lock.json``, for ``linux_arm64``.
``providers/registry.terraform.io/hashicorp/<name>/terraform-provider-<name>_<v>_linux_arm64.zip``
    Every provider pinned under ``providers`` in the same lock, as the vendor's
    release archive, unextracted: Terraform's *packed* filesystem-mirror layout.
``terraformrc``
    A CLI configuration whose only installation method is that mirror, with no
    ``direct`` block, so ``terraform init`` in the task never reaches a registry.

Every archive is checked twice before it is used: its SHA-256 must equal the lock's
entry (``binaries["terraform@<v>"]["linux_arm64"]`` for Terraform,
``providerArchives["<ns>/<name>@<v>"]["linux_arm64"]`` for a provider), and the
lock's entry must equal the line for that archive in the vendor's published
``SHA256SUMS``. The lock is the committed, reviewed pin; the published list is the
check that the pin was copied from the vendor and not typed. A verified archive is
cached by its hash under the engine cache, and a cached one is hashed against the
lock again whenever it is reused (the published list is not fetched again then, so
a second publish needs no network for these files).

Archives come from ``https://releases.hashicorp.com`` unless
``IDP_TERRAFORM_RELEASES_URL`` names a mirror with the same layout
(``MirrorSettings.terraform_releases_url``). Where the bytes came from is not part
of any cache key: the staged context is keyed by the archives' hashes, and the
image by the context's content hash.

Nothing here runs the binaries it stages; the recipe stays ``COPY``-only.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .tools import (
    BuildError,
    fresh_dir,
    key_lock,
    key_of,
    normalize_modes,
    publish_dir,
    remove_tree,
    sha256_file,
    tree_hash,
)

LOCK_FILE = Path("scripts") / "terraform_binaries.lock.json"
DEFAULT_RELEASES_URL = "https://releases.hashicorp.com"
#: The one platform the runner image is built for (``store.PLATFORM`` is arm64).
PLATFORM = "linux_arm64"
#: Where the image holds the context, and so the paths ``terraformrc`` names.
INSTALL_ROOT = "/opt/idp-terraform"
MIRROR_HOST = "registry.terraform.io"
#: The only provider namespace ``releases.hashicorp.com`` serves.
PROVIDER_NAMESPACE = "hashicorp"
#: Bumped when the staged layout changes, so every staged context's key moves.
CONTEXT_VERSION = 1
DOWNLOAD_TIMEOUT_SECONDS = 300

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]+)?$")

#: ``fetch(url, destination)`` writes the body of ``url`` to ``destination``.
Fetch = Callable[[str, Path], None]


@dataclass(frozen=True)
class Archive:
    """One vendor release archive the context holds, and how it is checked."""

    product: str  # "terraform" or "terraform-provider-<name>"
    version: str
    sha256: str  # the lock's entry
    source: str | None = None  # "<ns>/<name>" for a provider

    @property
    def filename(self) -> str:
        return f"{self.product}_{self.version}_{PLATFORM}.zip"

    @property
    def sums_filename(self) -> str:
        return f"{self.product}_{self.version}_SHA256SUMS"

    def url(self, base: str, filename: str) -> str:
        return f"{base.rstrip('/')}/{self.product}/{self.version}/{filename}"

    @property
    def mirror_path(self) -> str:
        """Where a provider archive sits in the packed mirror, relative to it."""
        assert self.source is not None
        return f"{MIRROR_HOST}/{self.source}/{self.filename}"


@dataclass(frozen=True)
class RunnerPins:
    terraform: Archive
    providers: tuple[Archive, ...]


def read_pins(platform_dir: Path) -> RunnerPins:
    """The Terraform release and providers the runner image bundles, from the lock."""
    path = Path(platform_dir) / LOCK_FILE
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BuildError(
            f"{path} does not exist; it pins the Terraform the runner image bundles"
        ) from None
    except json.JSONDecodeError as error:
        raise BuildError(f"{path} is not JSON: {error}") from None
    if not isinstance(document, dict):
        raise BuildError(f"{path} is not a JSON object")

    runner = document.get("runner")
    version = runner.get("terraform") if isinstance(runner, dict) else None
    if not isinstance(version, str) or not _VERSION.match(version):
        raise BuildError(
            f"{path}: runner.terraform must name the Terraform release the runner "
            f"image bundles, and is {version!r}"
        )
    binary = (document.get("binaries") or {}).get(f"terraform@{version}") or {}
    terraform = Archive(
        "terraform",
        version,
        _hash(binary.get(PLATFORM), path, f'binaries["terraform@{version}"]'),
    )

    providers = document.get("providers")
    if not isinstance(providers, dict) or not providers:
        raise BuildError(f"{path}: providers pins no provider for the runner image")
    archives = document.get("providerArchives")
    if not isinstance(archives, dict):
        raise BuildError(
            f"{path}: providerArchives must give the SHA-256 of each provider archive "
            "the runner image bundles"
        )
    expected = {f"{source}@{pin}" for source, pin in providers.items()}
    stale = sorted(set(archives) - expected)
    if stale:
        raise BuildError(
            f"{path}: providerArchives holds {stale}, which no providers pin names; "
            "remove them, or record the archives of the pinned versions"
        )
    found: list[Archive] = []
    for source, pin in sorted(providers.items()):
        namespace, _, name = str(source).partition("/")
        if namespace != PROVIDER_NAMESPACE or not _NAME.match(name):
            raise BuildError(
                f"{path}: provider {source!r} is not {PROVIDER_NAMESPACE}/<name>, the "
                "only providers the runner image can fetch from the vendor's releases"
            )
        if not isinstance(pin, str) or not _VERSION.match(pin):
            raise BuildError(f"{path}: provider {source} pins {pin!r}, not a version")
        entry = archives.get(f"{source}@{pin}") or {}
        found.append(
            Archive(
                f"terraform-provider-{name}",
                pin,
                _hash(
                    entry.get(PLATFORM) if isinstance(entry, dict) else None,
                    path,
                    f'providerArchives["{source}@{pin}"]',
                ),
                source=f"{namespace}/{name}",
            )
        )
    return RunnerPins(terraform, tuple(found))


def _hash(value: object, path: Path, where: str) -> str:
    if not isinstance(value, str) or not _SHA256.match(value):
        raise BuildError(
            f"{path}: {where}[{PLATFORM!r}] must be the archive's SHA-256 (64 lowercase "
            f"hex digits), and is {value!r}"
        )
    return value


def terraformrc(pins: RunnerPins) -> str:
    """The CLI configuration: the bundled mirror is the only installation method."""
    include = ", ".join(f'"{MIRROR_HOST}/{a.source}"' for a in pins.providers)
    return (
        "provider_installation {\n"
        "  filesystem_mirror {\n"
        f'    path    = "{INSTALL_ROOT}/providers"\n'
        f"    include = [{include}]\n"
        "  }\n"
        "}\n"
    )


def published_sha256(sums: str, filename: str) -> str | None:
    """The hash a ``SHA256SUMS`` text gives ``filename``, or None."""
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == filename:
            return parts[0].lower()
    return None


def fetch_url(url: str, destination: Path) -> None:
    """Download ``url`` (HTTPS only) to ``destination``."""
    if urllib.parse.urlparse(url).scheme != "https":
        raise BuildError(f"refusing a download that is not HTTPS: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "idp-image-build"})
    try:
        with (
            urllib.request.urlopen(  # nosec B310 - https only, checked above
                request, timeout=DOWNLOAD_TIMEOUT_SECONDS
            ) as response,
            open(destination, "wb") as handle,
        ):
            while chunk := response.read(1 << 20):
                handle.write(chunk)
    except OSError as error:
        raise BuildError(f"could not download {url}: {error}") from None


def verified_archive(
    archive: Archive, cache: Path, releases_url: str, fetch: Fetch = fetch_url
) -> Path:
    """The path of ``archive`` in the cache, downloaded and checked if not there."""
    directory = cache / "terraform" / "archives" / archive.sha256
    final = directory / archive.filename
    with key_lock(f"terraform-archive:{archive.sha256}"):
        if final.is_file() and sha256_file(final) == archive.sha256:
            return final
        directory.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=directory, prefix=".download-"))
        try:
            sums = staging / archive.sums_filename
            fetch(archive.url(releases_url, archive.sums_filename), sums)
            published = published_sha256(
                sums.read_text(encoding="utf-8", errors="replace"), archive.filename
            )
            if published != archive.sha256:
                raise BuildError(
                    f"{archive.filename}: the vendor's {archive.sums_filename} gives "
                    f"{published or 'no entry'}, and {LOCK_FILE} records "
                    f"{archive.sha256}; refusing to use it"
                )
            downloaded = staging / archive.filename
            fetch(archive.url(releases_url, archive.filename), downloaded)
            actual = sha256_file(downloaded)
            if actual != archive.sha256:
                raise BuildError(
                    f"{archive.filename}: the downloaded archive hashes to {actual}, "
                    f"and {LOCK_FILE} records {archive.sha256}; refusing to use it"
                )
            os.replace(downloaded, final)
        finally:
            remove_tree(staging)
    return final


def stage_terraform_context(
    platform_dir: Path,
    cache: Path,
    releases_url: str | None = None,
    fetch: Fetch = fetch_url,
) -> tuple[Path, str]:
    """The ``terraform`` context directory, staged in the cache; ``(dir, content hash)``.

    The directory is keyed by the archives' hashes and the configuration text, so a
    second publish with the same lock reuses it; the content hash is recomputed from
    the files every time and is what the image's cache key names.
    """
    pins = read_pins(platform_dir)
    base = releases_url or DEFAULT_RELEASES_URL
    rc = terraformrc(pins)
    key = key_of(
        "terraform-context",
        CONTEXT_VERSION,
        pins.terraform.sha256,
        [(a.source, a.version, a.sha256) for a in pins.providers],
        rc,
    )
    final = cache / "terraform" / "contexts" / key
    with key_lock(f"terraform-context:{key}"):
        if not final.is_dir():
            terraform = verified_archive(pins.terraform, cache, base, fetch)
            providers = [
                (a, verified_archive(a, cache, base, fetch)) for a in pins.providers
            ]
            staging = fresh_dir(cache / "terraform" / "contexts" / f".{key}")
            tree = staging / "tree"
            (tree / "bin").mkdir(parents=True)
            with zipfile.ZipFile(terraform) as archive:
                try:
                    # One named member, written to a fixed path: no path from inside
                    # the archive is joined onto the filesystem.
                    payload = archive.read("terraform")
                except KeyError:
                    raise BuildError(
                        f"{terraform.name} has no 'terraform' member"
                    ) from None
            binary = tree / "bin" / "terraform"
            binary.write_bytes(payload)
            binary.chmod(0o755)
            for archive_pin, path in providers:
                target = tree / "providers" / archive_pin.mirror_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(path.read_bytes())
                target.chmod(0o644)
            (tree / "terraformrc").write_text(rc, encoding="utf-8")
            normalize_modes(tree)
            _fix_times(tree)
            publish_dir(tree, final)
            remove_tree(staging)
    return final, tree_hash(final)


def _fix_times(root: Path) -> None:
    """Every file and directory at time 0. The export rewrites layer times anyway
    (``rewrite-timestamp``); this keeps the staged tree itself reproducible."""
    for base, dirs, files in os.walk(root, topdown=False):
        for name in files + dirs:
            os.utime(os.path.join(base, name), (0, 0), follow_symlinks=False)
    os.utime(root, (0, 0))
