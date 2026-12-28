# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The GitLab wait for the docker-in-docker daemon fails on its own (issue #2754).

`.wait_for_docker_daemon` in `.gitlab-ci.yml` polls `docker info` until the
service answers. It used to be a bounded `for` loop that fell through after its
last attempt and left the failure to the `docker version` call after it, and
printed the last poll's error even when the daemon did come up. These tests extract the script from the YAML and run it
under `sh` with a stub `docker` and a stub `sleep` on PATH, so the timeout is
exercised in polls rather than in wall-clock time.

What this does not cover, so a green run is not over-read: it runs the host's
`sh`, not the BusyBox ash of the job image, and nothing here starts a GitLab job
or a real daemon.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
GITLAB = ROOT / ".gitlab-ci.yml"
SH = shutil.which("sh")

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(SH is None, reason="no POSIX sh on PATH"),
]


def _ci():
    return yaml.safe_load(GITLAB.read_text(encoding="utf-8"))


def _wait_script() -> str:
    entries = _ci()[".wait_for_docker_daemon"]
    assert isinstance(entries, list) and len(entries) == 1, entries
    return entries[0]


def _flatten(items):
    for item in items:
        if isinstance(item, list):
            yield from _flatten(item)
        else:
            yield item


def _stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text(f"#!{SH}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _run(tmp_path: Path, docker_body: str, timeout: str | None):
    assert SH is not None
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "docker-calls"
    _stub(bin_dir, "docker", f'echo call >> "{calls}"\n{docker_body}')
    _stub(bin_dir, "sleep", "exit 0")
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "DOCKER_HOST": "tcp://127.0.0.1:2375",
    }
    if timeout is not None:
        env["DOCKER_WAIT_TIMEOUT_SECONDS"] = timeout
    result = subprocess.run(  # noqa: S603 - fixed argv, test-owned script
        [SH, "-c", _wait_script()],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    count = len(calls.read_text().splitlines()) if calls.exists() else 0
    return result, count


def test_a_daemon_that_never_answers_fails_the_wait_with_the_host(tmp_path):
    result, calls = _run(tmp_path, 'echo "Cannot connect" >&2; exit 1', "6")
    assert result.returncode != 0, result.stdout
    assert (
        "Docker daemon at DOCKER_HOST=tcp://127.0.0.1:2375 did not become ready "
        "within 6s" in result.stdout
    ), result.stdout
    assert "Cannot connect" in result.stdout, "the last docker info error is shown"
    assert calls == 4, calls  # polls at 0, 2, 4 and 6 seconds


def test_the_default_timeout_is_60_seconds(tmp_path):
    result, calls = _run(tmp_path, "exit 1", None)
    assert result.returncode != 0
    assert "did not become ready within 60s" in result.stdout, result.stdout
    assert calls == 31, calls  # one poll every 2 seconds from 0 to 60


@pytest.mark.parametrize("value", ["60s", "-5", "1.5", "abc"])
def test_a_timeout_that_is_not_a_whole_number_fails_at_once(tmp_path, value):
    # `[ -ge ]` errors on a non-number, so the timeout branch is never taken
    # and without the check the wait would never end; the subprocess timeout
    # in `_run` catches that.
    result, calls = _run(tmp_path, "exit 1", value)
    assert result.returncode != 0, result.stdout
    assert "must be a whole number of seconds" in result.stdout, result.stdout
    assert calls == 0, calls


def test_an_empty_timeout_falls_back_to_60_seconds(tmp_path):
    result, _ = _run(tmp_path, "exit 1", "")
    assert result.returncode != 0
    assert "did not become ready within 60s" in result.stdout, result.stdout


def test_a_daemon_that_answers_ends_the_wait_at_once(tmp_path):
    result, calls = _run(tmp_path, "exit 0", None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == 1, calls
    assert "did not become ready" not in result.stdout


def test_a_daemon_that_answers_late_ends_the_wait_then(tmp_path):
    counter = tmp_path / "docker-calls"
    body = f'[ "$(wc -l < "{counter}")" -ge 3 ]'
    result, calls = _run(tmp_path, body, None)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == 3, calls


def test_images_smoke_runs_the_wait_and_no_bare_docker_version():
    before = list(_flatten(_ci()["images_smoke"]["before_script"]))
    wait = _wait_script()
    assert wait in before, "images_smoke must run .wait_for_docker_daemon"
    after = before[before.index(wait) + 1 :]
    assert not any(line.strip().startswith("docker version") for line in after), after
    assert sum(entry == wait for entry in before) == 1
