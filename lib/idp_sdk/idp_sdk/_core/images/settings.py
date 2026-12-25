# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Mirror and registry settings for the image build, and the pinned base images.

Every value has three sources, first non-empty wins: the publish flag, a standard
environment variable, and the default. For the container images the default is the
pin in ``images/base-images.lock.json``; for the package indexes it is the tool's own
default (PyPI, the npm registry), which is expressed by passing nothing.

The table the publish flags follow is in ``docs/dependency-mirroring.md``; this module
is its implementation and the one place the environment variable names are listed.

A container image setting is held as an :class:`ImageRef`: the reference the build
pulls, and the digest that names its content. The digest, never the reference, goes
into a cache key, so pulling the same bytes from a mirror reuses the cache and builds
the same image.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Mapping, Sequence

LOCK_FILE = Path("images") / "base-images.lock.json"
LOCK_SCHEMA_VERSION = 1

#: The lock's image names, in the order the publish flags list them.
IMAGE_NAMES = ("lambda-python", "lambda-java", "maven", "lambda-adapter", "buildkit")

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class SettingsError(ValueError):
    """A mirror setting, an image reference or the lock file is unusable."""


# --------------------------------------------------------------------------- #
# Image references
# --------------------------------------------------------------------------- #


def normalize_reference(reference: str) -> str:
    """The fully qualified form of an image reference.

    ``moby/buildkit:v1`` is ``docker.io/moby/buildkit:v1`` and ``python:3`` is
    ``docker.io/library/python:3``, as Docker reads them. Normalizing first is what
    lets a registry-mirror prefix match a reference written either way.
    """
    reference = reference.strip()
    if not reference or any(c.isspace() for c in reference):
        raise SettingsError(f"{reference!r} is not an image reference")
    first, _, rest = reference.partition("/")
    if not rest:
        return f"docker.io/library/{reference}"
    if "." in first or ":" in first or first == "localhost":
        return reference
    return f"docker.io/{reference}"


def split_digest(reference: str) -> tuple[str, str | None]:
    """``(reference without digest, digest or None)``."""
    name, sep, digest = reference.partition("@")
    if not sep:
        return reference, None
    if not _DIGEST.match(digest):
        raise SettingsError(f"{reference!r} has a digest that is not sha256:<64 hex>")
    return name, digest


@dataclass(frozen=True)
class ImageRef:
    """An image the build pulls: ``name`` (with tag) and the ``digest`` of its content."""

    name: str
    digest: str

    @property
    def pinned(self) -> str:
        """The reference the build passes: ``name@digest``, so the pull is exact."""
        return f"{self.name}@{self.digest}"


@dataclass(frozen=True)
class RegistryMirror:
    """Rewrite any reference starting with ``prefix`` to start with ``replacement``."""

    prefix: str
    replacement: str

    @classmethod
    def parse(cls, text: str) -> RegistryMirror:
        prefix, sep, replacement = text.partition("=")
        prefix, replacement = (
            prefix.strip().rstrip("/"),
            replacement.strip().rstrip("/"),
        )
        if not sep or not prefix or not replacement:
            raise SettingsError(
                f"registry mirror {text!r} is not PREFIX=REPLACEMENT, for example "
                "public.ecr.aws=mirror.example.com/ecr-public"
            )
        return cls(normalize_reference(prefix + "/x").removesuffix("/x"), replacement)

    def apply(self, name: str) -> str | None:
        if name == self.prefix or name.startswith(self.prefix + "/"):
            return self.replacement + name[len(self.prefix) :]
        return None


def apply_mirrors(name: str, mirrors: Sequence[RegistryMirror]) -> str:
    """``name`` rewritten by the longest matching mirror prefix, or unchanged."""
    best: tuple[int, str] | None = None
    for mirror in mirrors:
        rewritten = mirror.apply(name)
        if rewritten is not None and (best is None or len(mirror.prefix) > best[0]):
            best = (len(mirror.prefix), rewritten)
    return best[1] if best else name


def load_lock(source_dir: Path) -> dict[str, ImageRef]:
    """The pinned images of ``images/base-images.lock.json``, by name."""
    path = Path(source_dir) / LOCK_FILE
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError(f"{path} does not exist; it pins the base images") from None
    except json.JSONDecodeError as error:
        raise SettingsError(f"{path} is not JSON: {error}") from None
    if document.get("schemaVersion") != LOCK_SCHEMA_VERSION:
        raise SettingsError(
            f"{path}: schemaVersion is {document.get('schemaVersion')!r}, and this "
            f"version of the build reads {LOCK_SCHEMA_VERSION}"
        )
    images = document.get("images") or {}
    found: dict[str, ImageRef] = {}
    for name in IMAGE_NAMES:
        entry = images.get(name)
        if not isinstance(entry, dict):
            raise SettingsError(f"{path} does not pin the {name!r} image")
        ref, digest = entry.get("ref"), entry.get("digest")
        if not isinstance(ref, str) or not isinstance(digest, str):
            raise SettingsError(f"{path}: {name!r} needs a 'ref' and a 'digest'")
        bare, embedded = split_digest(ref)
        if embedded:
            raise SettingsError(f"{path}: {name!r} ref carries a digest; use 'digest'")
        if not _DIGEST.match(digest):
            raise SettingsError(
                f"{path}: {name!r} digest {digest!r} is not sha256:<hex>"
            )
        found[name] = ImageRef(normalize_reference(bare), digest)
    unknown = sorted(set(images) - set(IMAGE_NAMES))
    if unknown:
        raise SettingsError(f"{path} pins images nothing uses: {unknown}")
    return found


# --------------------------------------------------------------------------- #
# The settings
# --------------------------------------------------------------------------- #

#: For each setting, the environment variables read, first non-empty wins.
ENVIRONMENT_DEFAULTS: dict[str, tuple[str, ...]] = {
    "python_index_url": ("UV_INDEX_URL", "PIP_INDEX_URL"),
    "python_extra_index_url": ("UV_EXTRA_INDEX_URL", "PIP_EXTRA_INDEX_URL"),
    "npm_registry": ("npm_config_registry", "NPM_CONFIG_REGISTRY"),
    "node_mirror": ("NODE_MIRROR", "N_NODE_MIRROR", "NVM_NODEJS_ORG_MIRROR"),
    "maven_mirror_url": ("MAVEN_MIRROR_URL",),
    "lambda_python_base_image": ("IDP_LAMBDA_PYTHON_BASE_IMAGE",),
    "lambda_java_base_image": ("IDP_LAMBDA_JAVA_BASE_IMAGE",),
    "maven_image": ("IDP_MAVEN_IMAGE",),
    "lambda_adapter_image": ("IDP_LAMBDA_ADAPTER_IMAGE",),
    "buildkit_image": ("BUILDKIT_IMAGE",),
    "registry_mirrors": ("IDP_REGISTRY_MIRRORS",),
}

#: Settings read from the environment only, with no publish flag: the same rule,
#: first non-empty variable wins, and nothing set means the default.
#: ``terraform_releases_url`` is a mirror of ``https://releases.hashicorp.com`` with
#: the same layout, for the Terraform runner image's archives
#: (``terraform_tools.py``), which are checked against the lock wherever they come
#: from.
ENVIRONMENT_ONLY_SETTINGS: dict[str, tuple[str, ...]] = {
    "terraform_releases_url": ("IDP_TERRAFORM_RELEASES_URL",),
}

#: Setting name -> lock image name, for the container image settings.
IMAGE_SETTINGS = {
    "lambda_python_base_image": "lambda-python",
    "lambda_java_base_image": "lambda-java",
    "maven_image": "maven",
    "lambda_adapter_image": "lambda-adapter",
    "buildkit_image": "buildkit",
}


@dataclass(frozen=True)
class MirrorSettings:
    """What the publish flags (or their environment variables) asked for.

    The image fields hold the text given, not yet resolved; :meth:`resolve_images`
    turns them and the lock into :class:`ImageRef` values.
    """

    python_index_url: str | None = None
    python_extra_index_url: tuple[str, ...] = ()
    npm_registry: str | None = None
    node_mirror: str | None = None
    maven_mirror_url: str | None = None
    lambda_python_base_image: str | None = None
    lambda_java_base_image: str | None = None
    maven_image: str | None = None
    lambda_adapter_image: str | None = None
    buildkit_image: str | None = None
    registry_mirrors: tuple[RegistryMirror, ...] = field(default_factory=tuple)
    terraform_releases_url: str | None = None

    @classmethod
    def from_sources(
        cls,
        flags: Mapping[str, object] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> MirrorSettings:
        """Flag values first, then the environment, then nothing."""
        flags = dict(flags or {})
        environ = os.environ if environ is None else environ
        unknown = sorted(set(flags) - set(ENVIRONMENT_DEFAULTS))
        if unknown:
            raise SettingsError(f"unknown mirror settings: {unknown}")
        values: dict[str, object] = {}
        for name, variables in ENVIRONMENT_DEFAULTS.items():
            value = flags.get(name)
            if value in (None, "", (), []):
                value = next(
                    (environ[v] for v in variables if (environ.get(v) or "").strip()),
                    None,
                )
            if name == "python_extra_index_url":
                values[name] = _split_list(value, separators=" \n\t")
            elif name == "registry_mirrors":
                values[name] = tuple(
                    RegistryMirror.parse(m) for m in _split_list(value, separators=",")
                )
            else:
                values[name] = value.strip() if isinstance(value, str) else None
        for name, variables in ENVIRONMENT_ONLY_SETTINGS.items():
            values[name] = next(
                (
                    environ[v].strip()
                    for v in variables
                    if (environ.get(v) or "").strip()
                ),
                None,
            )
        return cls(**values)  # type: ignore[arg-type]

    def resolve_images(
        self,
        lock: Mapping[str, ImageRef],
        inspect_digest: Callable[[str], str] | None = None,
    ) -> dict[str, ImageRef]:
        """The image every recipe pulls, after overrides and registry mirrors.

        An override with a digest is used as given. One without a digest is pinned
        here by asking the registry (``inspect_digest``), so the build still keys and
        pulls by content. A registry mirror rewrites the reference and keeps the
        digest, so a mirror that serves the same bytes builds the same image.
        """
        resolved: dict[str, ImageRef] = {}
        for setting, lock_name in IMAGE_SETTINGS.items():
            override = getattr(self, setting)
            if override:
                name, digest = split_digest(normalize_reference(override))
                name = apply_mirrors(name, self.registry_mirrors)
                if digest is None:
                    if inspect_digest is None:
                        raise SettingsError(
                            f"{setting} {override!r} has no digest and no registry "
                            "lookup is available; give it as <ref>@sha256:<digest>"
                        )
                    digest = inspect_digest(name)
                resolved[lock_name] = ImageRef(name, digest)
            else:
                pinned = lock[lock_name]
                resolved[lock_name] = replace(
                    pinned, name=apply_mirrors(pinned.name, self.registry_mirrors)
                )
        return resolved

    def uv_index_args(self) -> list[str]:
        """The ``uv pip`` options that select the package indexes."""
        args: list[str] = []
        if self.python_index_url:
            args += ["--index-url", self.python_index_url]
        for url in self.python_extra_index_url:
            args += ["--extra-index-url", url]
        return args

    def tool_environment(self) -> dict[str, str]:
        """Environment variables that carry the settings into child processes.

        ``idp-cli publish`` puts these in the environment of every ``npm``, ``pip``,
        ``uv`` and ``sam`` it starts (``IDPPublisher.tool_environment``), and the
        extension image publish in its own process environment, so those tools use
        the same mirrors as the image build.
        """
        env: dict[str, str] = {}
        if self.python_index_url:
            env["UV_INDEX_URL"] = env["PIP_INDEX_URL"] = self.python_index_url
        if self.python_extra_index_url:
            joined = " ".join(self.python_extra_index_url)
            env["UV_EXTRA_INDEX_URL"] = env["PIP_EXTRA_INDEX_URL"] = joined
        if self.npm_registry:
            env["npm_config_registry"] = self.npm_registry
        if self.node_mirror:
            env["NODE_MIRROR"] = self.node_mirror
        if self.maven_mirror_url:
            env["MAVEN_MIRROR_URL"] = self.maven_mirror_url
        return env

    def index_identity(self) -> list[str]:
        """The index settings as they enter a lock cache key."""
        return [self.python_index_url or "", *self.python_extra_index_url]


def buildkit_reference(settings: MirrorSettings, lock: Mapping[str, ImageRef]) -> str:
    """The BuildKit image the ``idp-publish`` builder is created from.

    The ``--buildkit-image`` setting (or ``BUILDKIT_IMAGE``) when given, else the
    pin in the lock, in either case after any registry mirror. ``idp-cli publish``
    hands it to the tools it runs as ``BUILDKIT_IMAGE`` in their environment
    (``IDPPublisher.tool_environment``); the extension image publish exports it to
    the process environment (``ExtensionImages.apply_settings``).
    """
    mirrors = settings.registry_mirrors
    if settings.buildkit_image:
        name, digest = split_digest(normalize_reference(settings.buildkit_image))
        name = apply_mirrors(name, mirrors)
        return f"{name}@{digest}" if digest else name
    pinned = lock["buildkit"]
    return ImageRef(apply_mirrors(pinned.name, mirrors), pinned.digest).pinned


def _split_list(value: object, separators: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        text = str(value)
        for sep in separators[1:]:
            text = text.replace(sep, separators[0])
        items = text.split(separators[0])
    return tuple(i.strip() for i in items if i.strip())


def inspect_digest_with_docker(reference: str) -> str:
    """The digest the registry serves for ``reference`` (index or manifest)."""
    result = subprocess.run(
        [
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            reference,
            "--format",
            "{{json .Manifest}}",
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        raise SettingsError(
            f"could not look up the digest of {reference}: "
            f"{(result.stderr or result.stdout).strip()[-500:]}"
        )
    try:
        digest = json.loads(result.stdout)["digest"]
    except (ValueError, KeyError, TypeError):
        raise SettingsError(f"unexpected answer looking up {reference}") from None
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        raise SettingsError(f"registry returned no sha256 digest for {reference}")
    return digest
