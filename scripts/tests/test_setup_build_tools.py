# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``scripts/setup_build_tools.sh``: the publish toolchain check behind ``make setup``.

The script is driven with a PATH holding stand-in ``docker``, ``node``, ``npm``,
``uv`` and ``curl`` commands, so no test installs, downloads or starts anything. The
stand-in ``docker`` answers ``info``, ``version``, ``buildx version``, ``buildx
inspect`` and ``buildx create`` from files the test writes, which is how the version
parsing is exercised against each output shape the real clients print.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "setup_build_tools.sh"

NEW_BUILDX = "github.com/docker/buildx v0.39.1 9a1b2c3d\n"
OLD_BUILDX = "github.com/docker/buildx 0.12.2-m.2 e9943654268c\n"
NEW_INSPECT = (
    "Name:          idp-publish\nDriver:        docker-container\n"
    "Nodes:\nName:      idp-publish0\nStatus:    running\n"
    "BuildKit version: v0.35.2\nPlatforms: linux/amd64, linux/arm64\n"
)
OLD_STYLE_INSPECT = (
    "Name:   idp-publish\nDriver: docker-container\n\nNodes:\n"
    "Name:      idp-publish0\nStatus:    running\nBuildkit:  v0.13.2\n"
)

DOCKER_STUB = r"""#!/bin/sh
dir=$(dirname "$0")
echo "$*" >> "$dir/../docker.log"
case "$1" in
info) exit "$(cat "$dir/../info_rc" 2>/dev/null || echo 0)" ;;
version) echo 25.0.18; exit 0 ;;
buildx)
	case "$2" in
	version)
		plugin="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins/docker-buildx"
		if [ -x "$plugin" ]; then echo "github.com/docker/buildx v0.39.1 9a1b2c3d"; exit 0; fi
		[ -f "$dir/../buildx_version" ] || exit 1
		cat "$dir/../buildx_version"; exit 0 ;;
	create)
		: > "$dir/../builder_exists"
		[ -f "$dir/../create_loses_race" ] && exit 1
		exit 0 ;;
	inspect)
		[ -f "$dir/../builder_exists" ] || exit 1
		if [ "$3" = --bootstrap ]; then
			[ -f "$dir/../bootstrap_fails" ] && exit 1
			cat "$dir/../inspect"; exit 0
		fi
		cat "$dir/../inspect_idle" 2>/dev/null || cat "$dir/../inspect"; exit 0 ;;
	esac ;;
esac
exit 0
"""


_UTILITIES = (
    "awk",
    "cat",
    "chmod",
    "cp",
    "dirname",
    "head",
    "mkdir",
    "mktemp",
    "mv",
    "rm",
    "sed",
    "sha256sum",
    "shasum",
    "sh",
    "tr",
    "uname",
)


def _toolbox(
    tmp_path: Path,
    *,
    docker: bool = True,
    info_rc: int = 0,
    buildx: str | None = NEW_BUILDX,
    builder: bool = True,
    inspect: str = NEW_INSPECT,
    node: str | None = "26.13.1",
    uv: bool = True,
    curl_payload: bytes | None = None,
) -> Path:
    """A directory of stand-in commands, plus the files the docker stand-in reads."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    if docker:
        (bindir / "docker").write_text(DOCKER_STUB)
    (tmp_path / "info_rc").write_text(str(info_rc))
    if buildx is not None:
        (tmp_path / "buildx_version").write_text(buildx)
    if builder:
        (tmp_path / "builder_exists").write_text("")
    (tmp_path / "inspect").write_text(inspect)
    if node is not None:
        (bindir / "node").write_text(f"#!/bin/sh\necho v{node}\n")
        (bindir / "npm").write_text("#!/bin/sh\necho 11.0.0\n")
    if uv:
        (bindir / "uv").write_text("#!/bin/sh\necho uv 0.13.9\n")
    if curl_payload is not None:
        (tmp_path / "payload").write_bytes(curl_payload)
        # curl -fsSL --retry 3 -o <dest> <url>: copy the payload to <dest>.
        (bindir / "curl").write_text(
            '#!/bin/sh\nwhile [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = -o ]; then shift; dest=$1; fi; shift\ndone\n'
            f'echo curl >> "{tmp_path}/curl.log"\ncp "{tmp_path}/payload" "$dest"\n'
        )
    for tool in bindir.iterdir():
        tool.chmod(0o755)
    # The utilities the script itself uses, linked in one by one, so the host's own
    # docker, node or uv can never be found through a system directory on PATH.
    for utility in _UTILITIES:
        found = shutil.which(utility)
        if found and not (bindir / utility).exists():
            (bindir / utility).symlink_to(found)
    return bindir


def _run(
    tmp_path: Path, mode: str, bindir: Path, script: Path = SCRIPT, **env: str
) -> subprocess.CompletedProcess:
    base = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {"CI", "CODEBUILD_BUILD_ID", "NO_BUILD_TOOLS_SETUP", "DOCKER_CONFIG"}
    }
    # Only the stand-ins and the utilities the script needs; never the host's docker.
    base["PATH"] = str(bindir)
    base["HOME"] = str(tmp_path / "home")
    base.update(env)
    return subprocess.run(
        ["sh", str(script), mode],
        capture_output=True,
        text=True,
        env=base,
        cwd=tmp_path,
        timeout=60,
    )


def _docker_calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "docker.log"
    return log.read_text().splitlines() if log.is_file() else []


def test_a_complete_toolchain_passes_in_every_mode(tmp_path):
    bindir = _toolbox(tmp_path)
    for mode in ("check", "auto", "required"):
        result = _run(tmp_path, mode, bindir)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "buildx 0.39.1" in result.stdout
        assert "BuildKit 0.35.2" in result.stdout
        assert "Node 26.13.1" in result.stdout
        assert "toolchain is ready" in result.stdout


def test_the_older_inspect_spelling_of_the_buildkit_version_is_read(tmp_path):
    bindir = _toolbox(tmp_path, inspect=OLD_STYLE_INSPECT)
    result = _run(tmp_path, "required", bindir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BuildKit 0.13.2" in result.stdout


@pytest.mark.parametrize(
    ("buildkit", "passes"),
    [("v0.12.6-m.3", False), ("v0.13.0", True), ("v0.9.99", False), ("v1.0.0", True)],
)
def test_the_buildkit_floor_is_compared_numerically(tmp_path, buildkit, passes):
    inspect = NEW_INSPECT.replace("v0.35.2", buildkit)
    bindir = _toolbox(tmp_path, inspect=inspect)
    result = _run(tmp_path, "required", bindir)
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    if not passes:
        assert "older than 0.13.0" in result.stderr


def test_a_builder_on_another_driver_is_refused(tmp_path):
    bindir = _toolbox(
        tmp_path, inspect=NEW_INSPECT.replace("docker-container", "docker")
    )
    result = _run(tmp_path, "required", bindir)
    assert result.returncode == 1
    assert "uses the 'docker' driver" in result.stderr


def test_auto_creates_a_missing_builder_and_check_does_not(tmp_path):
    bindir = _toolbox(tmp_path, builder=False)
    checked = _run(tmp_path, "check", bindir)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "does not exist yet" in checked.stdout
    assert "unverified until it starts" in checked.stdout
    assert not any("buildx create" in c for c in _docker_calls(tmp_path))

    created = _run(
        tmp_path, "auto", bindir, BUILDKIT_IMAGE="mirror.example/buildkit:v1"
    )
    assert created.returncode == 0, created.stdout + created.stderr
    (create,) = [c for c in _docker_calls(tmp_path) if c.startswith("buildx create")]
    assert create == (
        "buildx create --name idp-publish --driver docker-container "
        "--driver-opt image=mirror.example/buildkit:v1"
    )
    assert not any("--bootstrap" in c for c in _docker_calls(tmp_path))


def test_an_unset_buildkit_image_creates_the_builder_from_the_pin(tmp_path):
    lock = json.loads(
        (SCRIPT.parent.parent / "images" / "base-images.lock.json").read_text()
    )
    pinned = lock["images"]["buildkit"]
    bindir = _toolbox(tmp_path, builder=False)
    created = _run(tmp_path, "auto", bindir, BUILDKIT_IMAGE="")
    assert created.returncode == 0, created.stdout + created.stderr
    (create,) = [c for c in _docker_calls(tmp_path) if c.startswith("buildx create")]
    assert create.endswith(f"--driver-opt image={pinned['ref']}@{pinned['digest']}")


def test_no_docker_prints_the_install_command_and_fails_only_when_required(tmp_path):
    bindir = _toolbox(tmp_path, docker=False)
    auto = _run(tmp_path, "auto", bindir)
    assert auto.returncode == 0
    assert "docker is not on PATH" in auto.stdout
    assert re.search(r"docs\.docker\.com", auto.stdout) or (
        "install -y docker" in auto.stdout
    )
    required = _run(tmp_path, "required", bindir)
    assert required.returncode == 1
    assert "docker is not on PATH" in required.stderr


def test_an_unreachable_daemon_is_reported(tmp_path):
    bindir = _toolbox(tmp_path, info_rc=1)
    result = _run(tmp_path, "required", bindir)
    assert result.returncode == 1
    assert "daemon is not reachable" in result.stderr


@pytest.mark.parametrize(("node", "passes"), [("25.9.0", False), ("26.0.0", True)])
def test_the_node_floor(tmp_path, node, passes):
    bindir = _toolbox(tmp_path, node=node)
    result = _run(tmp_path, "required", bindir)
    assert (result.returncode == 0) is passes, result.stdout + result.stderr


def test_missing_node_and_uv_are_both_named(tmp_path):
    bindir = _toolbox(tmp_path, node=None, uv=False)
    result = _run(tmp_path, "required", bindir)
    assert result.returncode == 1
    assert "node is not on PATH" in result.stderr
    assert "uv is not on PATH" in result.stderr


@pytest.mark.parametrize(
    "variable", ["CI", "CODEBUILD_BUILD_ID", "NO_BUILD_TOOLS_SETUP"]
)
def test_auto_does_nothing_in_ci_or_when_told_not_to(tmp_path, variable):
    bindir = _toolbox(tmp_path, docker=False)
    result = _run(tmp_path, "auto", bindir, **{variable: "1"})
    assert result.returncode == 0
    assert "not checked" in result.stdout
    assert _docker_calls(tmp_path) == []


def test_an_old_buildx_client_is_accepted_and_nothing_is_installed(tmp_path):
    """The floor is on BuildKit, not on the client, as in the publisher."""
    bindir = _toolbox(tmp_path, buildx=OLD_BUILDX, curl_payload=b"x")
    for mode in ("check", "auto", "required"):
        result = _run(tmp_path, mode, bindir)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "buildx 0.12.2" in result.stdout
    assert not (tmp_path / "curl.log").exists()


def test_check_reports_a_missing_buildx_and_installs_nothing(tmp_path):
    bindir = _toolbox(tmp_path, buildx=None, curl_payload=b"x")
    result = _run(tmp_path, "check", bindir)
    assert result.returncode == 1
    assert "buildx plugin is not installed" in result.stderr
    assert not (tmp_path / "curl.log").exists()


def test_auto_never_starts_the_builder_and_required_does(tmp_path):
    bindir = _toolbox(tmp_path)
    (tmp_path / "inspect_idle").write_text(
        "Name: idp-publish\nDriver: docker-container\n"
    )
    auto = _run(tmp_path, "auto", bindir)
    assert auto.returncode == 0, auto.stdout + auto.stderr
    assert "publish starts it" in auto.stdout
    assert not any("--bootstrap" in c for c in _docker_calls(tmp_path))
    required = _run(tmp_path, "required", bindir)
    assert required.returncode == 0, required.stdout + required.stderr
    assert any("--bootstrap" in c for c in _docker_calls(tmp_path))


def test_check_passes_an_idle_builder_but_says_its_buildkit_is_unverified(tmp_path):
    """An idle builder is the state `make setup` leaves, so check must not fail on it.

    It cannot report its BuildKit version while idle, so the pass says so.
    """
    bindir = _toolbox(tmp_path)
    (tmp_path / "inspect_idle").write_text(
        "Name: idp-publish\nDriver: docker-container\n"
    )
    result = _run(tmp_path, "check", bindir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "unverified until it starts" in result.stdout


def test_a_builder_created_concurrently_is_used(tmp_path):
    bindir = _toolbox(tmp_path, builder=False)
    (tmp_path / "create_loses_race").write_text("")
    result = _run(tmp_path, "required", bindir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "created concurrently" in result.stdout


def test_no_argument_means_check(tmp_path):
    bindir = _toolbox(tmp_path, builder=False)
    result = subprocess.run(
        ["sh", str(SCRIPT)],
        capture_output=True,
        text=True,
        env={"PATH": str(bindir), "HOME": str(tmp_path / "home")},
        cwd=tmp_path,
        timeout=60,
    )
    assert "(mode: check)" in result.stdout
    assert not any("buildx create" in c for c in _docker_calls(tmp_path))


def test_a_builder_that_fails_to_start_is_named_as_such(tmp_path):
    bindir = _toolbox(tmp_path)
    (tmp_path / "bootstrap_fails").write_text("")
    result = _run(tmp_path, "required", bindir)
    assert result.returncode == 1
    assert "did not start" in result.stderr
    assert "driver" not in result.stderr


def test_a_download_whose_checksum_differs_from_the_pin_is_not_installed(tmp_path):
    bindir = _toolbox(tmp_path, buildx=None, curl_payload=b"not the release binary")
    result = _run(tmp_path, "required", bindir, DOCKER_CONFIG=str(tmp_path / "dc"))
    assert result.returncode == 1
    assert "not the pinned" in result.stdout
    assert not (tmp_path / "dc" / "cli-plugins" / "docker-buildx").exists()


def _script_pinned_to(tmp_path: Path, payload: bytes) -> Path:
    """A copy of the script whose pinned hashes are those of ``payload``."""
    digest = hashlib.sha256(payload).hexdigest()
    text = re.sub(
        r"^(BUILDX_SHA256_(?:AMD64|ARM64))=[0-9a-f]{64}$",
        rf"\1={digest}",
        SCRIPT.read_text(),
        flags=re.M,
    )
    assert text.count(digest) == 2, "the script's pinned-hash lines changed shape"
    copy = tmp_path / "setup_build_tools.sh"
    copy.write_text(text)
    return copy


@pytest.mark.skipif(
    os.uname().sysname != "Linux" or os.uname().machine not in ("x86_64", "aarch64"),
    reason="the buildx install path is Linux x86_64/aarch64 only",
)
def test_a_matching_download_is_installed_as_the_user_plugin(tmp_path):
    payload = b"#!/bin/sh\necho stand-in buildx\n"
    bindir = _toolbox(tmp_path, buildx=None, curl_payload=payload)
    script = _script_pinned_to(tmp_path, payload)
    result = _run(
        tmp_path, "required", bindir, script, DOCKER_CONFIG=str(tmp_path / "dc")
    )
    assert result.returncode == 0, result.stdout + result.stderr
    plugin = tmp_path / "dc" / "cli-plugins" / "docker-buildx"
    assert plugin.read_bytes() == payload
    assert os.access(plugin, os.X_OK)
    assert "installed buildx 0.39.1" in result.stdout
    assert "buildx 0.39.1" in result.stdout


def test_the_pinned_release_and_hashes_are_well_formed():
    text = SCRIPT.read_text()
    release = re.search(r"^BUILDX_RELEASE=(\d+\.\d+\.\d+)$", text, re.M)
    assert release, "BUILDX_RELEASE must be a plain MAJOR.MINOR.PATCH"
    hashes = re.findall(r"^BUILDX_SHA256_(AMD64|ARM64)=([0-9a-f]{64})$", text, re.M)
    assert sorted(h[0] for h in hashes) == ["AMD64", "ARM64"]
    assert hashes[0][1] != hashes[1][1]


def _assignment(path: Path, pattern: str) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.M)
    assert match, f"{pattern!r} not found in {path}"
    return match.group(1)


def test_the_version_floors_agree_with_the_publisher_and_the_ui():
    """One floor per tool, written in four places; drift between them fails here."""
    publish = REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "publish.py"
    node_floor = _assignment(SCRIPT, r"^MIN_NODE=(\S+)$")
    assert node_floor == _assignment(publish, r'^MIN_NODE_VERSION = "([^"]+)"$')
    assert node_floor == _assignment(
        REPO_ROOT / "scripts" / "setup_node.sh", r"^MIN_NODE=(\S+)$"
    )
    engines = json.loads((REPO_ROOT / "src" / "ui" / "package.json").read_text())[
        "engines"
    ]
    assert engines["node"] == f">={node_floor}", engines
    assert _assignment(SCRIPT, r"^MIN_BUILDKIT=(\S+)$") == _assignment(
        publish, r'^MIN_BUILDKIT_VERSION = "([^"]+)"$'
    )


def test_auto_without_home_or_docker_config_warns_instead_of_crashing(tmp_path):
    """`set -u` must not turn an unset HOME into a failed `make setup`."""
    bindir = _toolbox(tmp_path, buildx=None, curl_payload=b"x")
    result = subprocess.run(
        ["sh", str(SCRIPT), "auto"],
        capture_output=True,
        text=True,
        env={"PATH": str(bindir)},
        cwd=tmp_path,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "neither DOCKER_CONFIG nor HOME is set" in result.stdout
    assert not (tmp_path / "curl.log").exists()


def test_a_download_is_refused_when_no_hash_tool_exists(tmp_path):
    bindir = _toolbox(tmp_path, buildx=None, curl_payload=b"x")
    for tool in ("sha256sum", "shasum"):
        if (bindir / tool).is_symlink():
            (bindir / tool).unlink()
    result = _run(tmp_path, "required", bindir, DOCKER_CONFIG=str(tmp_path / "dc"))
    assert result.returncode == 1
    assert "neither sha256sum nor shasum" in result.stdout
    assert not (tmp_path / "dc" / "cli-plugins" / "docker-buildx").exists()


def _machine(bindir: Path, machine: str) -> None:
    """Replace the linked ``uname`` with one answering ``machine`` for ``-m``."""
    (bindir / "uname").unlink()
    (bindir / "uname").write_text(
        f'#!/bin/sh\ncase "$1" in -m) echo {machine} ;; *) echo Linux ;; esac\n'
    )
    (bindir / "uname").chmod(0o755)


@pytest.mark.parametrize("mode", ["check", "auto", "required"])
def test_an_x86_64_host_is_told_where_its_arm64_build_steps_run(tmp_path, mode):
    """Reported, never a problem: publish builds those images in CodeBuild."""
    bindir = _toolbox(tmp_path)
    _machine(bindir, "x86_64")
    result = _run(tmp_path, mode, bindir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AWS CodeBuild arm64 build in your account" in result.stdout
    assert "--remote-arm64-builder auto|always|never" in result.stdout
    assert "IDP_SKIP_DOCKERFILE_IMAGES=1" in result.stdout
    assert "toolchain is ready" in result.stdout


def test_an_arm64_host_builds_those_images_natively(tmp_path):
    bindir = _toolbox(tmp_path)
    _machine(bindir, "aarch64")
    result = _run(tmp_path, "check", bindir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "arm64 host: images whose build steps run arm64 code are built natively" in (
        result.stdout
    )
    assert "CodeBuild" not in result.stdout
