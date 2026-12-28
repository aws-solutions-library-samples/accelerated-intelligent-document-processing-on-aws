# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Where an image's arm64 build steps run, and the remote arm64 builder's contract.

Only a ``dockerfile``-recipe image executes arm64 code at build time
(``dockerfile_build.py``). For each such image that misses the cache,
:func:`place` chooses one of three placements:

``native``
    The publishing host is arm64; BuildKit runs the steps directly.
``emulated``
    The host is x86_64 with QEMU registered for arm64 binaries **and** the image's
    ``image.json`` declares ``"qemuSafe": true``. The decider's does not: under QEMU
    its model conversion crashes after hours of compiling.
``remote``
    Everything else. The image is built by a *remote arm64 builder*: an object with
    the :class:`RemoteBuilder` interface, which ``idp-cli publish`` supplies as an
    ephemeral AWS CodeBuild build on an arm64 compute type in the publisher's own
    account (``idp_sdk/_core/remote_arm64_builder.py``). Nothing is built in a
    deployed stack.

The mode (``--remote-arm64-builder``, or ``IDP_REMOTE_ARM64_BUILDER``) changes the
choice: ``auto`` (the default) as above; ``always`` builds every such image
remotely, even on an arm64 host; ``never`` forbids the remote builder, so an image
that can be built neither natively nor safely emulated is **refused**, naming the
remedies. A refusal is never a silent skip: leaving the images out is a separate,
explicit choice (``IDP_SKIP_DOCKERFILE_IMAGES=1`` in the publisher).

What the remote build receives
    One ``tar.gz`` (:func:`stage_input`) holding the build context as ``context/``,
    every named context as ``contexts/<name>/``, and ``run.sh``, which runs the same
    ``docker buildx build`` command line :func:`engine.buildx_command` gives a local
    build (same platform, build arguments by digest, labels, ``SOURCE_DATE_EPOCH``,
    ``rewrite-timestamp`` OCI export), with only the paths moved under
    :data:`REMOTE_ROOT`. The BuildKit image is the publish's own pinned one, after
    any override and registry mirror. The tarball's SHA-256 travels separately and
    is checked before anything is extracted.

What comes back
    The OCI tarball BuildKit exported, and ``result.json`` (:func:`read_result`):
    the tarball's SHA-256 and size and the image manifest's digest as read inside
    the build. The caller checks the downloaded bytes against that SHA-256
    (:func:`verify_download`) and, after importing them into the local layout, the
    imported manifest's digest against the reported one, so the layout and
    ``images.json`` hold exactly the bytes the remote BuildKit produced.

This module imports only the standard library (``test_images_imports.py``).
"""

from __future__ import annotations

import gzip
import io
import json
import os
import re
import shlex
import tarfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Mapping, Protocol

from .tools import BuildError, sha256_file

MODES = ("auto", "always", "never")
DEFAULT_MODE = "auto"
#: The environment variable the ``--remote-arm64-builder`` flag defaults from.
MODE_VARIABLE = "IDP_REMOTE_ARM64_BUILDER"

#: Where the remote build unpacks its input; every remote path is under it.
REMOTE_ROOT = PurePosixPath("/tmp/idp-remote-build")
REMOTE_CONTEXT = REMOTE_ROOT / "context"
REMOTE_OUTPUT = REMOTE_ROOT / "out" / "image.oci.tar"
REMOTE_RESULT = REMOTE_ROOT / "out" / "result.json"
#: A Dockerfile the engine generated (``addFiles``), shipped beside the context.
REMOTE_DOCKERFILE = REMOTE_ROOT / "dockerfile" / "Dockerfile"
#: Link-local addresses the build's own containers must not reach: the
#: CodeBuild container credentials endpoint and the instance metadata service.
BLOCKED_ADDRESSES = ("169.254.170.2/32", "169.254.169.254/32")
#: The docker-container builder the remote build creates for itself.
REMOTE_BUILDER = "idp-remote-arm64"
#: ``result.json`` schema.
RESULT_SCHEMA_VERSION = 1

#: The buildx release installed in the remote build only when its image has no
#: working buildx plugin, and that release's published SHA-256 for linux-arm64.
#: The same pin as ``scripts/setup_build_tools.sh``; a test keeps them equal.
BUILDX_RELEASE = "0.39.1"
BUILDX_SHA256_ARM64 = "05c88e0f9152825e609a1cdb391faf14d5f94d23d071eaecb87bae69d98da8b8"

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
#: A private Amazon ECR image reference: host, Region, repository.
_ECR = re.compile(
    r"^(?P<host>(?P<account>\d{12})\.dkr\.ecr\.(?P<region>[a-z0-9-]+)\.amazonaws\.com(?:\.cn)?)/(?P<repo>[a-z0-9][a-z0-9._/-]*?)(?::[\w.-]+)?(?:@sha256:[0-9a-f]{64})?$"
)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def remote_context(name: str) -> PurePosixPath:
    """Where the named build context ``name`` is unpacked in the remote build."""
    return REMOTE_ROOT / "contexts" / name


def resolve_mode(value: str | None, environ: Mapping[str, str] | None = None) -> str:
    """The flag's value, else ``IDP_REMOTE_ARM64_BUILDER``, else ``auto``."""
    environ = os.environ if environ is None else environ
    chosen = (value or environ.get(MODE_VARIABLE) or DEFAULT_MODE).strip().lower()
    if chosen not in MODES:
        raise BuildError(
            f"--remote-arm64-builder (or {MODE_VARIABLE}) is {chosen!r}; it must be "
            f"one of {', '.join(MODES)}"
        )
    return chosen


def remote_unavailable_reason(mode: str) -> str:
    """Why a publish offers no remote builder, for the engine's refusal.

    See ``remote_arm64_builder.publish_remote_builder``.
    """
    if mode == "never":
        return "it is forbidden by --remote-arm64-builder never"
    return "no artifacts bucket is set up for this publish"


# --------------------------------------------------------------------------- #
# Placement
# --------------------------------------------------------------------------- #


def place(
    key: str,
    qemu_safe: bool,
    mode: str,
    host: str | None,
    host_problem: str | None,
    remote_available: bool,
    remote_unavailable: str = "no remote arm64 builder is configured",
) -> str:
    """``"native"``, ``"emulated"`` or ``"remote"`` for one image, or a refusal.

    ``host`` is what the publishing host can do (``"native"``, ``"emulated"``, or
    ``None`` with ``host_problem`` saying why it can do neither).
    """
    if mode not in MODES:
        raise BuildError(f"unknown remote arm64 builder mode {mode!r}")
    if mode == "always":
        if remote_available:
            return "remote"
        raise BuildError(
            f"image {key}: --remote-arm64-builder always was given, but "
            f"{remote_unavailable}"
        )
    if host == "native":
        return "native"
    if host == "emulated" and qemu_safe:
        return "emulated"
    if mode == "auto" and remote_available:
        return "remote"

    if host == "emulated":
        why = (
            "its image.json does not declare it qemuSafe, so its arm64 build steps "
            "are not run under the QEMU emulation this host has"
        )
    else:
        why = host_problem or "this host cannot run arm64 build steps"
    if mode == "never":
        remote = "the remote arm64 builder is forbidden (--remote-arm64-builder never)"
    else:
        remote = f"the remote arm64 builder is unavailable: {remote_unavailable}"
    raise BuildError(
        f"image {key} needs native arm64 execution to build: {why}; and {remote}. "
        "Publish from an arm64 Linux host, or allow the remote builder "
        "(--remote-arm64-builder auto or always, which builds it in AWS CodeBuild in "
        "the publishing account), or leave the dockerfile-recipe images out on "
        "purpose with IDP_SKIP_DOCKERFILE_IMAGES=1"
    )


# --------------------------------------------------------------------------- #
# The request, its staged input, and the scripts that run remotely
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RemoteBuildRequest:
    """One image to build remotely; ``command`` already names remote paths."""

    key: str
    context: Path  # the local build context, sent as context/
    contexts: Mapping[str, Path]  # named contexts, sent as contexts/<name>/
    command: tuple[str, ...]  # docker buildx build ..., from engine.buildx_command
    buildkit_image: str  # <ref>@sha256:<digest>, after overrides and mirrors
    timeout_minutes: int
    #: A Dockerfile generated outside the context, sent as REMOTE_DOCKERFILE.
    dockerfile: Path | None = None

    def ecr_images(self) -> list[tuple[str, str, str, str]]:
        """``(host, account, region, repository)`` of each private ECR image the
        build pulls: the BuildKit image and any image named by a build argument
        (the pinned base, after registry mirrors)."""
        refs = [self.buildkit_image]
        command = list(self.command)
        for i, word in enumerate(command[:-1]):
            if word == "--build-arg":
                refs.append(command[i + 1].partition("=")[2])
        found: dict[str, tuple[str, str, str, str]] = {}
        for ref in refs:
            match = _ECR.match(ref)
            if match:
                item = (
                    match["host"],
                    match["account"],
                    match["region"],
                    match["repo"],
                )
                found[ref] = item
        return sorted(set(found.values()))


@dataclass(frozen=True)
class RemoteBuildResult:
    """What a remote build reported, after its download was verified."""

    build_id: str
    manifest_digest: str
    tar_sha256: str
    tar_bytes: int
    buildkit_version: str = ""
    seconds: float = 0.0
    details: dict = field(default_factory=dict, compare=False)


class RemoteBuilder(Protocol):
    """Builds one image on a native arm64 machine and writes its OCI tarball."""

    def build(
        self,
        request: RemoteBuildRequest,
        output: Path,
        log: Callable[[str], None],
    ) -> RemoteBuildResult:  # pragma: no cover - interface
        ...


#: Reads the exported tarball inside the remote build and writes result.json.
RESULT_SCRIPT = """\
import hashlib, json, sys, tarfile

tar_path, out_path, buildkit = sys.argv[1], sys.argv[2], sys.argv[3]
digest = hashlib.sha256()
size = 0
with open(tar_path, "rb") as handle:
    for chunk in iter(lambda: handle.read(1 << 20), b""):
        digest.update(chunk)
        size += len(chunk)
with tarfile.open(tar_path) as archive:
    def member(name):
        return json.load(archive.extractfile(name))
    descriptors = member("index.json").get("manifests") or []
    if len(descriptors) != 1:
        sys.exit("expected one image in the export, found %d" % len(descriptors))
    descriptor = descriptors[0]
    if descriptor.get("mediaType") in (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ):
        index = member("blobs/sha256/" + descriptor["digest"].split(":", 1)[1])
        arm = [
            m for m in index.get("manifests", [])
            if (m.get("platform") or {}).get("architecture") == "arm64"
        ]
        if len(arm) != 1:
            sys.exit("no single arm64 manifest in the exported index")
        descriptor = arm[0]
result = {
    "schemaVersion": 1,
    "tarSha256": digest.hexdigest(),
    "tarBytes": size,
    "manifestDigest": descriptor["digest"],
    "buildkitVersion": buildkit,
}
with open(out_path, "w") as handle:
    json.dump(result, handle, sort_keys=True)
print("IDP_REMOTE_RESULT " + json.dumps(result, sort_keys=True))
"""


def run_script(request: RemoteBuildRequest) -> str:
    """``run.sh``: set up BuildKit, build, describe the export. Paths are remote.

    The project's buildspec (:data:`BUILDSPEC`) unpacks the input and runs this,
    then uploads ``out/``. Every value is shell-quoted; nothing is read from the
    build's environment except what CodeBuild itself sets.
    """
    out = REMOTE_OUTPUT.parent
    lines = [
        "#!/bin/bash",
        "# Generated by idp_sdk/_core/images/remote.py for one remote arm64 build.",
        "set -euo pipefail",
        "echo " + _q(f"remote arm64 build of {request.key} on") + ' "$(uname -m)"',
        '[ "$(uname -m)" = aarch64 ] || { echo "not an arm64 machine" >&2; exit 1; }',
        "docker version --format 'Docker {{.Server.Version}}'",
        # The build's own containers run on Docker's bridge; drop their traffic to
        # the credentials endpoint and IMDS, or refuse to build. The CodeBuild
        # container's own calls (aws s3 cp, docker pull) do not cross DOCKER-USER.
        *(
            f"iptables -I DOCKER-USER -d {address} -j REJECT || "
            '{ echo "cannot block the build containers from '
            f"{address}; refusing to build" + '" >&2; exit 1; }'
            for address in BLOCKED_ADDRESSES
        ),
        # The IPv6 metadata address: Docker gives a bridge network IPv6 only where
        # the daemon is configured for it, which CodeBuild's is not by default, so
        # this rule is best effort and its failure is reported, not fatal.
        "ip6tables -I DOCKER-USER -d fd00:ec2::254/128 -j REJECT || "
        "echo 'note: no IPv6 rule installed (see the error above); the IPv6 metadata "
        "address is blocked only if the bridge carries no IPv6'",
        "iptables -S DOCKER-USER",
        *(
            "for attempt in 1 2 3 4 5 6; do "
            f"if aws ecr get-login-password --region {_q(region)} | "
            f"docker login --username AWS --password-stdin {_q(host)}; "
            "then break; fi; "
            '[ "$attempt" = 6 ] && exit 1; sleep 10; done'
            for host, region in sorted(
                {(h, r) for h, _a, r, _repo in request.ecr_images()}
            )
        ),
        "if ! docker buildx version >/dev/null 2>&1; then",
        f"  url=https://github.com/docker/buildx/releases/download/v{BUILDX_RELEASE}"
        f"/buildx-v{BUILDX_RELEASE}.linux-arm64",
        '  mkdir -p "$HOME/.docker/cli-plugins"',
        '  curl -fsSL --retry 3 -o /tmp/docker-buildx "$url"',
        f'  echo "{BUILDX_SHA256_ARM64}  /tmp/docker-buildx" | sha256sum -c -',
        '  install -m 0755 /tmp/docker-buildx "$HOME/.docker/cli-plugins/docker-buildx"',
        "fi",
        "docker buildx version",
        "docker buildx create --name "
        + _q(REMOTE_BUILDER)
        + " --driver docker-container --driver-opt "
        + _q(f"image={request.buildkit_image}")
        + " >/dev/null",
        "inspect=$(docker buildx inspect --bootstrap " + _q(REMOTE_BUILDER) + ")",
        'echo "$inspect"',
        "buildkit=$(printf '%s\\n' \"$inspect\" | sed -n "
        "'s/^[[:space:]]*[Bb]uild[Kk]it\\( [Vv]ersion\\)\\{0,1\\}:[[:space:]]*"
        "\\([^[:space:]]*\\).*$/\\2/p' | head -n 1)",
        f"mkdir -p {_q(str(out))}",
        shlex.join(request.command),
        "python3 "
        + _q(str(REMOTE_ROOT / "result.py"))
        + f" {_q(str(REMOTE_OUTPUT))} {_q(str(REMOTE_RESULT))} "
        + '"${buildkit:-unknown}"',
    ]
    return "\n".join(lines) + "\n"


#: The CodeBuild project's buildspec. Per build, the environment carries the
#: input's S3 URI and SHA-256 and the output prefix; the input holds run.sh.
BUILDSPEC = """\
version: 0.2
env:
  shell: bash
phases:
  build:
    commands:
      - |
        set -euo pipefail
        for name in IDP_INPUT_URI IDP_INPUT_SHA256 IDP_OUTPUT_URI; do
          if [ -z "${!name:-}" ]; then echo "$name is not set" >&2; exit 1; fi
        done
        # A role just created can take a few seconds to be usable.
        for attempt in 1 2 3 4 5 6; do
          if aws s3 cp --only-show-errors "$IDP_INPUT_URI" /tmp/idp-input.tar.gz; then
            break
          fi
          if [ "$attempt" = 6 ]; then exit 1; fi
          sleep 10
        done
        echo "$IDP_INPUT_SHA256  /tmp/idp-input.tar.gz" | sha256sum -c -
        rm -rf /tmp/idp-remote-build && mkdir -p /tmp/idp-remote-build
        tar -xzf /tmp/idp-input.tar.gz -C /tmp/idp-remote-build
        bash /tmp/idp-remote-build/run.sh
        aws s3 cp --only-show-errors /tmp/idp-remote-build/out/image.oci.tar "$IDP_OUTPUT_URI/image.oci.tar"
        aws s3 cp --only-show-errors /tmp/idp-remote-build/out/result.json "$IDP_OUTPUT_URI/result.json"
"""


def _q(value: str) -> str:
    return shlex.quote(value)


def _add_bytes(archive: tarfile.TarFile, name: str, data: bytes, mode: int) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    archive.addfile(info, io.BytesIO(data))


def _add_tree(archive: tarfile.TarFile, root: Path, arcname: str) -> None:
    """``root`` as ``arcname/``, sorted, with modes kept and owners and times fixed."""

    def normalize(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = 0
        return info

    root = Path(root)
    archive.add(root, arcname=arcname, recursive=False, filter=normalize)
    for base, dirs, files in os.walk(root):
        dirs.sort()
        relative = Path(base).relative_to(root)
        for name in sorted(dirs) + sorted(files):
            path = Path(base) / name
            target = (PurePosixPath(arcname) / relative.as_posix() / name).as_posix()
            archive.add(path, arcname=target, recursive=False, filter=normalize)


def stage_input(request: RemoteBuildRequest, path: Path) -> str:
    """Write the remote build's input tarball to ``path``; return its SHA-256."""
    with open(path, "wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|") as archive:
                _add_bytes(archive, "run.sh", run_script(request).encode(), 0o755)
                _add_bytes(archive, "result.py", RESULT_SCRIPT.encode(), 0o644)
                if request.dockerfile is not None:
                    dockerfile = Path(request.dockerfile)
                    _add_bytes(
                        archive, "dockerfile/Dockerfile", dockerfile.read_bytes(), 0o644
                    )
                    ignore = dockerfile.with_name(dockerfile.name + ".dockerignore")
                    if ignore.is_file():
                        _add_bytes(
                            archive,
                            "dockerfile/Dockerfile.dockerignore",
                            ignore.read_bytes(),
                            0o644,
                        )
                _add_tree(archive, request.context, "context")
                for name in sorted(request.contexts):
                    _add_tree(archive, request.contexts[name], f"contexts/{name}")
    return sha256_file(path)


# --------------------------------------------------------------------------- #
# What comes back
# --------------------------------------------------------------------------- #


def read_result(raw: bytes, build_id: str) -> RemoteBuildResult:
    """Parse and check ``result.json``; a malformed one names the build."""
    where = f"CodeBuild build {build_id}: result.json"
    try:
        document = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as error:
        raise BuildError(f"{where} is not JSON: {error}") from None
    if not isinstance(document, dict):
        raise BuildError(f"{where} is not an object")
    if document.get("schemaVersion") != RESULT_SCHEMA_VERSION:
        raise BuildError(
            f"{where} has schemaVersion {document.get('schemaVersion')!r}, and this "
            f"publish reads {RESULT_SCHEMA_VERSION}"
        )
    digest = document.get("manifestDigest")
    tar_sha = document.get("tarSha256")
    size = document.get("tarBytes")
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        raise BuildError(f"{where}: manifestDigest {digest!r} is not sha256:<hex>")
    if not isinstance(tar_sha, str) or not _HEX64.match(tar_sha):
        raise BuildError(f"{where}: tarSha256 {tar_sha!r} is not 64 hex digits")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise BuildError(f"{where}: tarBytes {size!r} is not a positive integer")
    return RemoteBuildResult(
        build_id=build_id,
        manifest_digest=digest,
        tar_sha256=tar_sha,
        tar_bytes=size,
        buildkit_version=str(document.get("buildkitVersion") or ""),
    )


def verify_download(path: Path, result: RemoteBuildResult) -> None:
    """Refuse a downloaded tarball whose bytes are not the ones the build reported."""
    size = Path(path).stat().st_size
    if size != result.tar_bytes:
        raise BuildError(
            f"CodeBuild build {result.build_id}: the downloaded image is {size} bytes, "
            f"and the build reported {result.tar_bytes}"
        )
    actual = sha256_file(path)
    if actual != result.tar_sha256:
        raise BuildError(
            f"CodeBuild build {result.build_id}: the downloaded image hashes to "
            f"{actual}, and the build reported {result.tar_sha256}"
        )


def verify_import(manifest_digest: str, result: RemoteBuildResult) -> None:
    """Refuse a layout import whose manifest is not the one the build exported."""
    if manifest_digest != result.manifest_digest:
        raise BuildError(
            f"CodeBuild build {result.build_id}: the image imported into the layout "
            f"is {manifest_digest}, and the build exported {result.manifest_digest}"
        )
