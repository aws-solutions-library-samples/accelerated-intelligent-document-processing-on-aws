# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tests for the remote gate runner's client (``scripts/remote_gate.py``).

Two properties carry the tool. The upload must be the working tree a local run
would test -- every tracked file that is present, every untracked file git does not
ignore, nothing git ignores, no dependency or build directory, and the same bytes
for the same tree. And the client's exit status must be the remote gate's, never a
setup failure or a timeout dressed as a verdict. Both are tested here with real git
repositories in a temporary directory and fake AWS clients; nothing reaches AWS.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import remote_gate  # noqa: E402

pytestmark = pytest.mark.unit


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "feature/x")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "commit.gpgsign", "false")
    (root / ".gitignore").write_text("ignored.txt\nbuild/\n*.log\n")
    (root / "tracked.py").write_text("print('hi')\n")
    (root / "run.sh").write_text("#!/bin/sh\necho hi\n")
    (root / "run.sh").chmod(0o755)
    (root / "sub").mkdir()
    (root / "sub" / "doomed.txt").write_text("to be deleted\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return root


def _members(tarball: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
        return {m.name: m for m in tar.getmembers()}


# ------------------------------------------------------------------ packaging


def test_listing_includes_untracked_and_drops_ignored(repo: Path) -> None:
    (repo / "new_module.py").write_text("x = 1\n")
    (repo / "ignored.txt").write_text("secret-ish build noise\n")
    (repo / "build").mkdir()
    (repo / "build" / "out.bin").write_bytes(b"\0" * 10)
    (repo / "debug.log").write_text("log\n")

    listing = remote_gate.list_tree(repo)

    assert "new_module.py" in listing.files
    assert listing.untracked == ["new_module.py"]
    for ignored in ("ignored.txt", "build/out.bin", "debug.log"):
        assert ignored not in listing.files
    assert {"tracked.py", "run.sh", ".gitignore", "sub/doomed.txt"} <= set(
        listing.files
    )


def test_dependency_and_build_directories_are_never_packaged(repo: Path) -> None:
    # Not in .gitignore, so git lists them as untracked: the client must still not
    # upload them.
    for rel in (
        "node_modules/pkg/index.js",
        "src/ui/node_modules/a.js",
        ".aws-sam/x.json",
    ):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")
    (repo / ".venv").symlink_to(repo / "sub")

    files = remote_gate.list_tree(repo).files

    assert not [
        f for f in files if "node_modules" in f or f.startswith((".aws-sam", ".venv"))
    ]


def test_deleted_tracked_files_are_recorded_not_packaged(repo: Path) -> None:
    (repo / "sub" / "doomed.txt").unlink()

    listing = remote_gate.list_tree(repo)

    assert listing.deleted == ["sub/doomed.txt"]
    assert "sub/doomed.txt" not in listing.files


def test_modified_tracked_content_is_what_is_packaged(repo: Path) -> None:
    (repo / "tracked.py").write_text("print('edited')\n")
    listing = remote_gate.list_tree(repo)

    tarball = remote_gate.build_tarball(repo, listing.files, mtime=1_700_000_000)

    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
        member = tar.extractfile("tracked.py")
        assert member is not None
        assert member.read() == b"print('edited')\n"


def test_tarball_is_deterministic(repo: Path, tmp_path: Path) -> None:
    (repo / "new_module.py").write_text("x = 1\n")
    listing = remote_gate.list_tree(repo)
    first = remote_gate.build_tarball(repo, listing.files, mtime=1_700_000_000)

    # Same content, different mtimes and listing order: same bytes.
    for rel in listing.files:
        (repo / rel).touch()
    second = remote_gate.build_tarball(
        repo, list(reversed(listing.files)), mtime=1_700_000_000
    )

    assert first == second


def test_tarball_normalises_ownership_and_modes(repo: Path) -> None:
    (repo / "link").symlink_to("tracked.py")
    listing = remote_gate.list_tree(repo)

    members = _members(remote_gate.build_tarball(repo, listing.files, mtime=42))

    assert list(members) == sorted(members)
    assert members["run.sh"].mode == 0o755
    assert members["tracked.py"].mode == 0o644
    assert members["link"].issym() and members["link"].linkname == "tracked.py"
    for info in members.values():
        assert (info.uid, info.gid, info.uname, info.gname, info.mtime) == (
            0,
            0,
            "",
            "",
            42,
        )


def test_package_records_head_branch_dirty_and_needs_no_bundle_at_the_upstream(
    repo: Path,
) -> None:
    _git(repo, "update-ref", "refs/remotes/github/develop", "HEAD")
    clean = remote_gate.make_package(repo, ["make", "premerge"], {}, "github/develop")
    assert clean.meta["head"] == _git(repo, "rev-parse", "HEAD").strip()
    assert clean.meta["branch"] == "feature/x"
    assert clean.meta["dirty"] is False
    assert clean.bundle is None

    (repo / "tracked.py").write_text("changed\n")
    assert (
        remote_gate.make_package(repo, ["true"], {}, "github/develop").meta["dirty"]
        is True
    )


def test_package_bundles_only_commits_the_upstream_lacks(
    repo: Path, tmp_path: Path
) -> None:
    _git(repo, "update-ref", "refs/remotes/github/develop", "HEAD")
    (repo / "tracked.py").write_text("local commit\n")
    _git(repo, "commit", "-q", "-am", "local only")

    package = remote_gate.make_package(repo, ["true"], {}, "github/develop")

    assert package.bundle is not None
    bundle = tmp_path / "h.bundle"
    bundle.write_bytes(package.bundle)
    heads = _git(repo, "bundle", "list-heads", str(bundle))
    assert package.meta["head"] in heads
    # One prerequisite: the upstream commit, which the remote clone has.
    verify = subprocess.run(
        ["git", "-C", str(repo), "bundle", "verify", str(bundle)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify.returncode == 0, verify.stderr


def test_package_refuses_an_upstream_ref_that_does_not_exist(repo: Path) -> None:
    with pytest.raises(remote_gate.RemoteGateError, match="does not exist"):
        remote_gate.make_package(repo, ["true"], {}, "github/develop")


def test_source_zip_carries_meta_tarball_and_bundle(repo: Path) -> None:
    package = remote_gate.Package(b"tar", b"bundle", {"head": "abc", "argv": ["true"]})
    with zipfile.ZipFile(io.BytesIO(remote_gate.source_zip(package))) as zf:
        assert sorted(zf.namelist()) == [
            "history.bundle",
            "meta.json",
            "remote_gate_build.sh",
            "worktree.tar.gz",
        ]
        assert json.loads(zf.read("meta.json"))["argv"] == ["true"]


def test_command_for() -> None:
    assert remote_gate.command_for(None, []) == ["make", "premerge"]
    assert remote_gate.command_for(
        "coverage-all-cicd COVERAGE_ARGS='--only scripts'", []
    ) == [
        "make",
        "coverage-all-cicd",
        "COVERAGE_ARGS=--only scripts",
    ]
    assert remote_gate.command_for(None, ["python3", "x.py"]) == ["python3", "x.py"]
    with pytest.raises(remote_gate.RemoteGateError):
        remote_gate.command_for("lint", ["python3"])


# ------------------------------------------------------- run and exit codes


class _NotFound(Exception):
    pass


class FakeS3:
    """Answers for whatever run id the client chose: ``results`` is keyed by the
    path below ``runs/<run id>/results/``."""

    def __init__(self, results: dict[str, bytes]) -> None:
        self.results = results
        self.put: dict[str, bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> None:  # noqa: N803
        self.put[Key] = Body

    def get_paginator(self, _name: str) -> Any:
        s3 = self

        class _Paginator:
            def paginate(self, Bucket: str, Prefix: str) -> list[dict[str, Any]]:  # noqa: N803
                return [{"Contents": [{"Key": Prefix + rel} for rel in s3.results]}]

        return _Paginator()

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"Body": io.BytesIO(self.results[Key.split("/results/", 1)[1]])}


class FakeCodeBuild:
    def __init__(self, statuses: list[str]) -> None:
        self.statuses = statuses
        self.started: dict[str, Any] = {}
        self.stopped: list[str] = []

    def start_build(self, **kwargs: Any) -> dict[str, Any]:
        self.started = kwargs
        return {"build": {"id": "idp-remote-gate-runner:1"}}

    def batch_get_builds(self, ids: list[str]) -> dict[str, Any]:
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {
            "builds": [
                {
                    "id": ids[0],
                    "buildStatus": status,
                    "logs": {"streamName": "s1"},
                    "environment": {"computeType": "BUILD_GENERAL1_XLARGE"},
                }
            ]
        }

    def stop_build(self, id: str) -> None:  # noqa: A002
        self.stopped.append(id)


class FakeLogs:
    class exceptions:  # noqa: N801 - mirrors the boto3 client attribute
        ResourceNotFoundException = _NotFound

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.served = False

    def get_log_events(self, **kwargs: Any) -> dict[str, Any]:
        if self.served:
            return {"events": [], "nextForwardToken": kwargs.get("nextToken")}
        self.served = True
        return {
            "events": [{"message": m} for m in self.lines],
            "nextForwardToken": "t1",
        }


class FakeSts:
    def __init__(self, account: str) -> None:
        self.account = account

    def get_caller_identity(self) -> dict[str, str]:
        return {"Account": self.account}


CONFIG = remote_gate.Config(
    account="111122223333",
    region="us-west-2",
    project="idp-remote-gate-runner",
    bucket="idp-remote-gate-111122223333-us-west-2",
    log_group="idp-remote-gate-builds",
)


def _clients(
    results: dict[str, bytes], statuses: list[str], account: str = "111122223333"
) -> Any:
    return remote_gate.Clients(
        s3=FakeS3(results),
        codebuild=FakeCodeBuild(statuses),
        logs=FakeLogs(["line one\n", "line two\n"]),
        sts=FakeSts(account),
    )


def _run(repo: Path, clients: Any, **kwargs: Any) -> tuple[int, list[str], list[str]]:
    _git(repo, "update-ref", "refs/remotes/github/develop", "HEAD")
    out: list[str] = []
    err: list[str] = []
    code = remote_gate.run(
        clients,
        CONFIG,
        repo,
        ["make", "premerge"],
        {},
        kwargs.pop("timeout", 60),
        None,
        out=out.append,
        err=err.append,
        sleep=lambda _s: None,
        **kwargs,
    )
    return code, out, err


@pytest.mark.parametrize("remote_rc", [0, 1, 2, 3])
def test_exit_code_is_the_remote_gates(repo: Path, remote_rc: int) -> None:
    clients = _clients(
        {
            "exit_code": f"{remote_rc}\n".encode(),
            "files/test-reports/junit.xml": b"<x/>",
        },
        ["IN_PROGRESS", "SUCCEEDED" if remote_rc == 0 else "FAILED"],
    )

    code, out, _ = _run(repo, clients)

    assert code == remote_rc
    assert out == ["line one\n", "line two\n"]
    run_dirs = list((repo / "test-reports" / "remote").iterdir())
    assert len(run_dirs) == 1
    assert (
        run_dirs[0] / "files" / "test-reports" / "junit.xml"
    ).read_bytes() == b"<x/>"


def test_upload_and_build_use_one_run_id(repo: Path) -> None:
    clients = _clients({"exit_code": b"0"}, ["SUCCEEDED"])

    _run(repo, clients)

    (key,) = clients.s3.put
    run_id = key.split("/")[1]
    started = clients.codebuild.started
    assert started["sourceLocationOverride"] == f"{CONFIG.bucket}/{key}"
    assert started["artifactsOverride"]["path"] == f"runs/{run_id}"
    assert started["timeoutInMinutesOverride"] == 60
    with zipfile.ZipFile(io.BytesIO(clients.s3.put[key])) as zf:
        assert json.loads(zf.read("meta.json"))["argv"] == ["make", "premerge"]


def test_two_runs_share_no_keys(repo: Path) -> None:
    first = _clients({"exit_code": b"0"}, ["SUCCEEDED"])
    second = _clients({"exit_code": b"0"}, ["SUCCEEDED"])
    _run(repo, first)
    _run(repo, second)
    assert set(first.s3.put).isdisjoint(second.s3.put)


def test_a_missing_exit_code_is_a_setup_failure_not_a_pass(repo: Path) -> None:
    clients = _clients({}, ["FAILED"])

    code, _, err = _run(repo, clients)

    assert code == remote_gate.EXIT_REMOTE_SETUP
    assert any("not a gate verdict" in line for line in err)


def test_a_wrong_account_is_refused_before_anything_is_uploaded(repo: Path) -> None:
    clients = _clients({}, ["SUCCEEDED"], account="999999999999")

    with pytest.raises(remote_gate.RemoteGateError, match="refusing"):
        _run(repo, clients)

    assert clients.s3.put == {}
    assert clients.codebuild.started == {}


def test_a_timeout_stops_the_build(repo: Path) -> None:
    clients = _clients({}, ["IN_PROGRESS"])
    ticks = iter(range(0, 10**9, 3600))

    code, _, _ = _run(repo, clients, timeout=10, clock=lambda: float(next(ticks)))

    assert code == remote_gate.EXIT_TIMEOUT
    assert clients.codebuild.stopped == ["idp-remote-gate-runner:1"]


def test_main_maps_a_configuration_problem_to_exit_2(tmp_path: Path) -> None:
    code = remote_gate.main(["--config", str(tmp_path / "absent.json"), "run"])
    assert code == remote_gate.EXIT_CONFIG
