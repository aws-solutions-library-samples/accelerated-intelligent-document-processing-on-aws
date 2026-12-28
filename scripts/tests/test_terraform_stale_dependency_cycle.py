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
import shutil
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

    after = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert after.returncode == 2, after.stdout + after.stderr
    assert "Error: Cycle" not in after.stdout + after.stderr
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    converged = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert converged.returncode == 0, converged.stdout


# --- The second rewrite: records between resources the module still declares ----
#
# A state written by 0.6.15 or 0.6.16 cycles even after the first rewrite (#2860):
# its records tie two resources the new module still declares in the opposite
# order to the one the module now gives them, and both are replaced
# create-before-destroy, so the two deposed objects' destroys wait on each other.
# The first rewrite removes nothing (both are declared); the second clears the
# declared resource's record.

V1_REVERSED = """\
resource "terraform_data" "b" {
  input = "b1"
}
resource "terraform_data" "a" {
  input      = "a1"
  depends_on = [terraform_data.b]
}
"""

V2_REVERSED = """\
resource "terraform_data" "a" {
  input            = "a2"
  triggers_replace = "v2"
  lifecycle {
    create_before_destroy = true
  }
}
resource "terraform_data" "b" {
  input            = terraform_data.a.id
  triggers_replace = "v2"
  lifecycle {
    create_before_destroy = true
  }
}
"""


@pytest.mark.parametrize("spec", pinned_binaries())
def test_the_second_rewrite_removes_a_cycle_between_declared_resources(spec, tmp_path):
    exe = _binary(spec)
    work = tmp_path / "deployment"
    work.mkdir()
    (work / "main.tf").write_text(V1_REVERSED)
    assert _run(exe, work, "init", "-input=false").returncode == 0
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr

    (work / "main.tf").write_text(V2_REVERSED)
    before = _run(exe, work, "plan", "-input=false")
    assert before.returncode != 0
    assert "Error: Cycle" in before.stdout + before.stderr

    runner = tf.TerraformRunner(str(exe), work)
    # Both resources are declared, so the first rewrite has nothing to remove.
    assert tf.rewrite_boundary_dependencies(runner, work) == 0
    still = _run(exe, work, "plan", "-input=false")
    assert "Error: Cycle" in still.stdout + still.stderr
    # a loses its record of b.
    assert tf.rewrite_boundary_dependencies(runner, work, clear_declared=True) == 1

    after = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert after.returncode == 2, after.stdout + after.stderr
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    converged = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert converged.returncode == 0, converged.stdout


# --- A root configuration of your own: modules `terraform init` installed -------
#
# `idp-cli terraform rewrite-dependencies` reads what a root configuration of the
# user's own declares by following each module call into the directory `terraform
# init` recorded for it in .terraform/modules/modules.json
# (terraform_deploy.installed_modules). That record's shape - a nested call keyed
# by the dotted path of call names, Dir relative to the root - is Terraform's and
# OpenTofu's, not ours, so it is read here from what each pinned binary writes.

NESTED = 'resource "terraform_data" "p" {\n  input = "p"\n}\n'
CALLS_NESTED = 'module "workflowsstack" {\n  source = "./modules/workflowsstack"\n}\n'


def _module_tree(directory: Path, main: str) -> None:
    (directory / "modules" / "workflowsstack").mkdir(parents=True, exist_ok=True)
    (directory / "main.tf").write_text(main + CALLS_NESTED)
    (directory / "modules" / "workflowsstack" / "main.tf").write_text(NESTED)


def _git(repo: Path, *args: str) -> None:
    git = shutil.which("git")
    if not git:
        _no_terraform("git is not on the path")
    subprocess.run(  # noqa: S603 - git, on a repository this test created
        [
            git,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _module_repo(tmp_path: Path) -> Path:
    """A git repository holding the module at tag v1 (V1, plus a nested module)
    and at tag v2 (V2), so a root can call it from a source that is not a local
    path, as a root calling the published module does."""
    repo = tmp_path / "module-repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _module_tree(repo, V1)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "v1")
    _git(repo, "tag", "v1")
    _module_tree(repo, V2)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "v2")
    _git(repo, "tag", "v2")
    return repo


def _assert_installed(work: Path) -> None:
    installed = tf.installed_modules(work)
    assert {"idp", "idp.workflowsstack"} <= installed.keys(), installed
    for key in ("idp", "idp.workflowsstack"):
        assert installed[key].is_dir(), (key, installed[key])
        assert (installed[key] / "main.tf").is_file(), (key, installed[key])
    found = tf.configuration_addresses(work)
    assert found is not None
    assert "module.idp.module.workflowsstack.terraform_data.p" in found[0]


@pytest.mark.parametrize("spec", pinned_binaries())
def test_init_records_a_local_module_as_the_rewrite_reads_it(spec, tmp_path):
    exe = _binary(spec)
    work = tmp_path / "deployment"
    _module_tree(work / "mod", V1)
    (work / "main.tf").write_text('module "idp" {\n  source = "./mod"\n}\n')
    init = _run(exe, work, "init", "-input=false")
    assert init.returncode == 0, init.stdout + init.stderr
    _assert_installed(work)


@pytest.mark.parametrize("spec", pinned_binaries())
def test_the_rewrite_clears_the_cycle_through_a_module_init_installed(
    spec, tmp_path, monkeypatch
):
    """The case the command exists for: the module comes from a source that is
    not a local path (here `git::file://`, which needs no network), so only
    modules.json says where its declarations are. The upgrade's plan answers
    `Error: Cycle`, the SDK operation clears it, and the plan applies."""
    from idp_sdk import IDPClient

    exe = _binary(spec)
    repo = _module_repo(tmp_path)
    work = tmp_path / "deployment"
    work.mkdir()

    def call(ref: str) -> None:
        (work / "main.tf").write_text(
            f'module "idp" {{\n  source = "git::file://{repo}?ref={ref}"\n}}\n'
        )
        init = _run(exe, work, "init", "-input=false")
        assert init.returncode == 0, init.stdout + init.stderr

    call("v1")
    _assert_installed(work)
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr

    call("v2")
    _assert_installed(work)
    before = _run(exe, work, "plan", "-input=false")
    assert before.returncode != 0
    assert "Error: Cycle" in before.stdout + before.stderr

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    client = IDPClient(region="us-west-2").terraform
    dry = client.rewrite_dependencies(str(work), terraform_bin=str(exe))
    assert dry.ok and not dry.applied, dry.findings
    assert dry.details["removedDependencies"] == 2
    result = client.rewrite_dependencies(str(work), terraform_bin=str(exe), apply=True)
    assert result.ok and result.applied, result.findings
    assert result.details["removedDependencies"] == 2
    assert result.backup_path and Path(result.backup_path).is_file()
    assert home in Path(result.backup_path).parents
    assert work not in Path(result.backup_path).parents

    after = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert after.returncode == 2, after.stdout + after.stderr
    assert "Error: Cycle" not in after.stdout + after.stderr
    applied = _run(exe, work, "apply", "-auto-approve", "-input=false")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    converged = _run(exe, work, "plan", "-input=false", "-detailed-exitcode")
    assert converged.returncode == 0, converged.stdout
