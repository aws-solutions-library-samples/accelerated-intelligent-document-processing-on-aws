"""The plan cycle an upgrade's stale recorded dependencies cause, and the SDK's
rewrite that removes it (terraform_deploy.rewrite_boundary_dependencies), with
every pinned Terraform and OpenTofu binary.

Three ``terraform_data`` resources hold the shape a live upgrade of a 0.6.17
deployment to the release whose functions are images hit: ``f`` is replaced
create-before-destroy, ``u`` is updated to the new ``f``, and ``r``, which both
recorded as a dependency, is no longer declared. ``terraform plan`` answers
``Error: Cycle`` until the recorded dependencies are rewritten.

Runs only over the cache ``make terraform-check`` fills (it needs no provider);
skipped elsewhere, and a failure when ``IDP_REQUIRE_TERRAFORM_CACHE=1``.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import NoReturn

import pytest

from idp_sdk._core import terraform_deploy as tf

REPO = Path(__file__).resolve().parents[2]
REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"
CACHE = Path(
    os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
).expanduser()

V1 = """\
resource "terraform_data" "r" {
  input = "r"
}
resource "terraform_data" "f" {
  input      = "f1"
  depends_on = [terraform_data.r]
}
resource "terraform_data" "u" {
  input      = terraform_data.f.id
  depends_on = [terraform_data.r]
}
"""

V2 = """\
resource "terraform_data" "f" {
  input            = "f2"
  triggers_replace = "v2"
  lifecycle {
    create_before_destroy = true
  }
}
resource "terraform_data" "u" {
  input = terraform_data.f.id
}
"""


def _no_terraform(reason: str) -> NoReturn:
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


def pinned_binaries() -> list[str]:
    if os.environ.get("TERRAFORM_CHECK_BINARIES"):
        return os.environ["TERRAFORM_CHECK_BINARIES"].split()
    text = (REPO / "Makefile").read_text()

    def pin(name: str) -> str:
        m = re.search(rf"^{name} := (\S+)$", text, re.M)
        assert m, f"{name} is not declared in the Makefile"
        return m.group(1)

    return [
        f"terraform@{pin('TERRAFORM_FLOOR_VERSION')}",
        f"terraform@{pin('TERRAFORM_LATEST_VERSION')}",
        f"tofu@{pin('OPENTOFU_FLOOR_VERSION')}",
        f"tofu@{pin('OPENTOFU_LATEST_VERSION')}",
    ]


def _binary(spec: str) -> Path:
    tool, version = spec.split("@", 1)
    matches = sorted((CACHE / "bin" / tool / version).glob(f"*/{tool}"))
    if not matches:
        _no_terraform(f"{spec} is not in {CACHE}; run `make terraform-check`")
    return matches[0]


def _run(exe: Path, directory: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    return subprocess.run(  # noqa: S603 - a pinned, checksum-verified binary
        [str(exe), *args, "-no-color"],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


@pytest.mark.parametrize("spec", pinned_binaries())
def test_the_rewrite_removes_the_upgrade_cycle(spec, tmp_path):
    exe = _binary(spec)
    work = tmp_path / "deployment"
    work.mkdir()
    (work / "main.tf").write_text(V1)
    assert _run(exe, work, "init", "-input=false").returncode == 0
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr

    (work / "main.tf").write_text(V2)
    before = _run(exe, work, "plan", "-input=false")
    assert before.returncode != 0
    assert "Error: Cycle" in before.stdout + before.stderr

    runner = tf.TerraformRunner(str(exe), work)
    # f and u each lose their record of r.
    assert tf.rewrite_boundary_dependencies(runner, work) == 2
    assert not (work / tf.DEPENDENCY_REWRITE_FILE).exists()

    after = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert after.returncode == 2, after.stdout + after.stderr
    assert "Error: Cycle" not in after.stdout + after.stderr
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    converged = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert converged.returncode == 0, converged.stdout
