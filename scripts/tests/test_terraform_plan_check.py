# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The offline plan step of ``make terraform-check`` (``scripts/terraform_check.py``,
step 5) catches what ``terraform validate`` cannot.

``validate`` evaluates a module with every input variable unknown, so a mapping
lookup whose key a parameter selects is never resolved, and the template's rules
(``precondition`` blocks in ``rules.tf``) are never checked. The fixture here has
the translator's shapes for both: a true/false parameter with the generated
``validation``, a mapping keyed by it, the rule ``DeployInVPCRequiresParams`` and an
``idp-terraform.json`` manifest. Deleting one key of the mapping leaves
``validate`` green and turns the gate's plan red, and so does a rule that has
stopped refusing what it should.

The binary tests run over the cache ``make terraform-check`` fills, with every
pinned Terraform binary (``TERRAFORM_CHECK_BINARIES``, or the Makefile pins), and
skip elsewhere; ``make terraform-binary-tests`` sets
``IDP_REQUIRE_TERRAFORM_CACHE=1``, which turns a skip into a failure.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"
CACHE = Path(
    os.environ.get("IDP_TERRAFORM_CHECK_CACHE")
    or os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
).expanduser()


def _gate():
    scripts = str(REPO_ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import terraform_check

    return terraform_check


gate = _gate()


def _no_terraform(reason: str) -> NoReturn:
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


def _makefile_pins() -> list[str]:
    """The four binaries the Makefile pins, the default TERRAFORM_CHECK_BINARIES."""
    text = (REPO_ROOT / "Makefile").read_text()

    def pin(name: str) -> str:
        match = re.search(rf"^{name} := (\S+)$", text, re.M)
        assert match, f"{name} is not declared in the Makefile"
        return match.group(1)

    return [
        f"terraform@{pin('TERRAFORM_FLOOR_VERSION')}",
        f"terraform@{pin('TERRAFORM_LATEST_VERSION')}",
        f"tofu@{pin('OPENTOFU_FLOOR_VERSION')}",
        f"tofu@{pin('OPENTOFU_LATEST_VERSION')}",
    ]


def _pinned_plan_binaries() -> list[str]:
    specs = os.environ.get("TERRAFORM_CHECK_BINARIES", "").split() or _makefile_pins()
    return [s for s in specs if gate.plan_checked(gate.Binary.parse(s))]


MAPPING = """\
locals {
  # A CloudFormation Mappings entry keyed by a parameter, as Fn::FindInMap
  # translates: only a plan knows which key is read.
  network_mode = {
    "false" = "public"
    "true"  = "vpc"
  }
}
"""

FIXTURE = {
    "versions.tf": """\
terraform {
  required_version = ">= 1.7.0"
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
    time = {
      source = "hashicorp/time"
    }
  }
}
""",
    "variables.tf": """\
variable "stack_name" {
  type = string
}

variable "deploy_in_vpc" {
  type    = string
  default = "false"
  validation {
    condition     = contains(["true", "false"], tostring(var.deploy_in_vpc))
    error_message = "deploy_in_vpc must be one of ['true', 'false']."
  }
}

variable "vpc_id" {
  type    = string
  default = ""
}

variable "lambda_security_group_id" {
  type    = string
  default = ""
}
""",
    "rules.tf": """\
resource "terraform_data" "cfn_rule_deploy_in_vpc_requires_params" {
  lifecycle {
    precondition {
      condition     = !(tostring(var.deploy_in_vpc) == "true") || !(tostring(var.vpc_id) == "")
      error_message = "VpcId is required when DeployInVPC is true"
    }
  }
}
""",
    "main.tf": """\
data "aws_partition" "current" {}

resource "terraform_data" "network_mode" {
  input = local.network_mode[var.deploy_in_vpc]
}

resource "aws_sns_topic" "alerts" {
  count = var.deploy_in_vpc == "true" ? 1 : 0
  name  = "${var.stack_name}-${data.aws_partition.current.partition}-alerts"
}
""",
    "locals.tf": MAPPING,
    "idp-terraform.json": json.dumps(
        {
            "parameters": {
                "DeployInVPC": {"variable": "deploy_in_vpc", "required": False},
                "VpcId": {"variable": "vpc_id", "required": False},
                "LambdaSecurityGroupId": {
                    "variable": "lambda_security_group_id",
                    "required": False,
                },
            }
        }
    ),
}


def _write(module: Path, overrides: dict[str, str] | None = None) -> Path:
    module.mkdir(parents=True, exist_ok=True)
    for name, text in {**FIXTURE, **(overrides or {})}.items():
        (module / name).write_text(text)
    return module


# --- no binary needed ----------------------------------------------------------


def test_the_cases_invert_every_toggle_and_add_the_companions(tmp_path):
    cases = {c.name: c for c in gate.plan_cases(_write(tmp_path / "m"), probe=True)}
    assert list(cases) == [
        "defaults",
        "every_toggle_inverted",
        "rule_probe_deploy_in_vpc_without_network",
    ]
    assert cases["defaults"].variables == {"stack_name": "idp-plan"}
    inverted = cases["every_toggle_inverted"].variables
    assert inverted["deploy_in_vpc"] == "true"
    # Companions only where the module declares the variable.
    assert inverted["vpc_id"] == gate.PLAN_COMPANION_VALUES["vpc_id"]
    assert "private_subnet_ids" not in inverted
    probe = cases["rule_probe_deploy_in_vpc_without_network"]
    assert probe.expect_failures == (gate.PLAN_RULE_PROBE_EXPECTS,)
    assert "vpc_id" not in probe.variables


def test_a_required_variable_without_a_sample_is_refused_by_name(tmp_path):
    manifest = json.loads(FIXTURE["idp-terraform.json"])
    manifest["parameters"]["NewThing"] = {"variable": "new_thing", "required": True}
    module = _write(tmp_path / "m", {"idp-terraform.json": json.dumps(manifest)})
    with pytest.raises(gate.GateError, match="new_thing"):
        gate.plan_cases(module, probe=False)


def test_a_missing_probe_rule_is_refused_rather_than_skipped(tmp_path):
    module = _write(tmp_path / "m", {"rules.tf": ""})
    with pytest.raises(gate.GateError, match="non-vacuity probe"):
        gate.plan_cases(module, probe=True)
    # Off the standard variant the probe is not run, so its absence is fine.
    assert len(gate.plan_cases(module, probe=False)) == 2


def test_a_module_with_no_toggle_is_refused(tmp_path):
    variables = FIXTURE["variables.tf"].replace(
        'contains(["true", "false"], tostring(var.deploy_in_vpc))', "true"
    )
    module = _write(tmp_path / "m", {"variables.tf": variables})
    with pytest.raises(gate.GateError, match="no true/false parameter"):
        gate.plan_cases(module, probe=False)


def test_the_plan_runs_with_no_credentials_and_no_route_off_the_machine(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_PROFILE", "default")
    monkeypatch.setenv("no_proxy", "*")
    env = gate.plan_env()
    assert "AWS_ACCESS_KEY_ID" not in env and "AWS_PROFILE" not in env
    assert "no_proxy" not in env and "NO_PROXY" not in env
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == gate.PLAN_OFFLINE_PROXY
    assert env["AWS_SHARED_CREDENTIALS_FILE"] == os.devnull


PASSING_TRANSCRIPT = """\
tests/plan.tftest.hcl... in progress
  run "defaults"... pass

Warning: Argument is deprecated

  with aws_dynamodb_table.t,
hash_key is deprecated.

  run "every_toggle_inverted"... pass
tests/plan.tftest.hcl... tearing down
tests/plan.tftest.hcl... pass

Success! 2 passed, 0 failed.
"""

FAILING_TRANSCRIPT = """\
tests/plan.tftest.hcl... in progress
  run "defaults"... pass
  run "every_toggle_inverted"... fail

Warning: Argument is deprecated

hash_key is deprecated.

Error: Invalid index

  on main.tf line 4, in resource "terraform_data" "network_mode":
   4:   input = local.network_mode[var.deploy_in_vpc]

The given key does not identify an element in this collection value.

tests/plan.tftest.hcl... tearing down
tests/plan.tftest.hcl... fail

Failure! 1 passed, 1 failed.
"""


def _fake_terraform(tmp_path: Path, transcript: str, rc: int) -> Path:
    """An executable that prints ``transcript`` and exits ``rc``, standing in for
    ``terraform test`` so the gate's reading of its result is tested offline."""
    (tmp_path / "transcript.txt").write_text(transcript)
    exe = tmp_path / "terraform"
    exe.write_text(f'#!/bin/sh\ncat "{tmp_path / "transcript.txt"}"\nexit {rc}\n')
    exe.chmod(0o755)
    return exe


def _two_cases() -> list:
    return [gate.PlanCase("defaults", {}), gate.PlanCase("every_toggle_inverted", {})]


def test_a_passing_transcript_reads_as_passed(tmp_path):
    exe = _fake_terraform(tmp_path, PASSING_TRANSCRIPT, 0)
    work = tmp_path / "w"
    work.mkdir()
    passed, report = gate.plan_one(exe, work, _two_cases())
    assert passed, report
    assert (work / gate.PLAN_TESTS_DIR / "plan.tftest.hcl").is_file()
    assert "Warning" not in report


def test_a_failing_run_is_reported_with_its_error_and_without_warnings(tmp_path):
    exe = _fake_terraform(tmp_path, FAILING_TRANSCRIPT, 1)
    work = tmp_path / "w"
    work.mkdir()
    passed, report = gate.plan_one(exe, work, _two_cases())
    assert not passed
    assert "Error: Invalid index" in report and "local.network_mode" in report
    assert "deprecated" not in report


def test_exit_zero_with_a_run_missing_is_not_a_pass(tmp_path):
    """A case the binary never ran cannot read as green: the summary must count
    every case."""
    exe = _fake_terraform(
        tmp_path, PASSING_TRANSCRIPT.replace("2 passed", "1 passed"), 0
    )
    work = tmp_path / "w"
    work.mkdir()
    passed, report = gate.plan_one(exe, work, _two_cases())
    assert not passed
    assert "expected 2 passed, 0 failed, got 1/0" in report


def test_opentofu_is_not_plan_checked():
    """OpenTofu's mocks fill computed attributes with random strings at plan
    time (the module docstring has the measurement), so planning with it would
    fail on values no real plan holds."""
    assert gate.PLAN_EXCLUDED_TOOLS == ("tofu",)
    assert gate.plan_checked(gate.Binary.parse("terraform@1.7.5"))
    assert not gate.plan_checked(gate.Binary.parse("tofu@1.10.10"))


def test_the_opentofu_exclusion_still_shields_a_pinned_binary():
    """Non-vacuity of ``PLAN_EXCLUDED_TOOLS`` (registered in
    gate_exemptions.json): every excluded tool must still have a pinned release,
    or the exclusion shields nothing and should be deleted."""
    pinned_tools = {spec.split("@", 1)[0] for spec in _makefile_pins()}
    for tool in gate.PLAN_EXCLUDED_TOOLS:
        assert tool in pinned_tools, (
            f"PLAN_EXCLUDED_TOOLS names {tool!r}, which the Makefile no longer pins: "
            "the exclusion shields nothing; delete it and its registry entry"
        )
    # And at least one pinned binary is planned, or step 5 would be vacuous.
    assert any(gate.plan_checked(gate.Binary.parse(spec)) for spec in _makefile_pins())


def test_every_variant_has_a_partition_and_govcloud_is_planned_in_its_own():
    """The mocks report each variant's partition and region; GovCloud-only
    lookups and branches would never be evaluated in ``aws``."""
    for _, variant in gate.template_variants():
        gate.plan_pseudo_parameters(variant)
    assert gate.plan_pseudo_parameters("govcloud") == ("aws-us-gov", "us-gov-west-1")
    text = gate.render_plan_tests([gate.PlanCase("defaults", {})], ("aws-us-gov", "r"))
    assert 'partition  = "aws-us-gov"' in text and 'region = "r"' in text
    with pytest.raises(gate.GateError, match="PLAN_PSEUDO_PARAMETERS"):
        gate.plan_pseudo_parameters("a-new-variant")


def test_an_exported_tf_var_does_not_reach_the_plan(monkeypatch):
    monkeypatch.setenv("TF_VAR_deploy_in_vpc", "true")
    assert "TF_VAR_deploy_in_vpc" not in gate.plan_env()


def test_a_plan_that_times_out_fails_with_a_message(tmp_path, monkeypatch):
    exe = tmp_path / "terraform"
    exe.write_text("#!/bin/sh\nsleep 5\n")
    exe.chmod(0o755)
    work = tmp_path / "w"
    work.mkdir()
    monkeypatch.setattr(gate, "PLAN_TIMEOUT_SECONDS", 0.2)
    passed, report = gate.plan_one(exe, work, _two_cases())
    assert not passed
    assert "timed out" in report


# --- with a pinned Terraform binary --------------------------------------------


def _initialised(spec: str, module: Path) -> Path:
    try:
        plat = gate.current_platform()
    except gate.GateError as e:
        _no_terraform(f"no pinned Terraform for this platform: {e}")
    binary = gate.Binary.parse(spec)
    exe = CACHE / "bin" / binary.tool / binary.version / plat / binary.tool
    if not exe.is_file():
        _no_terraform(f"{spec} is not in {CACHE}; run `make terraform-check`")
    exe = gate.install(binary, CACHE, plat)  # verifies against the lock; no download
    providers = gate.gate_providers([])
    plugins = CACHE / "plugins"
    for source, version in providers.items():
        if source.endswith("/awscc"):
            continue
        if not (plugins / "registry.terraform.io" / source / version / plat).is_dir():
            _no_terraform(f"{source} {version} is not in the cache at {plugins}")
    pins = {k: v for k, v in providers.items() if not k.endswith("/awscc")}
    (module / gate.OVERRIDE_FILE).write_text(gate.override_tf(pins))
    init = subprocess.run(  # noqa: S603 - a pinned, checksum-verified binary
        [
            str(exe),
            "init",
            "-backend=false",
            "-input=false",
            "-no-color",
            f"-plugin-dir={plugins}",
        ],
        cwd=module,
        env=gate.plan_env(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert init.returncode == 0, init.stdout + init.stderr
    return exe


def _validates(exe: Path, module: Path) -> bool:
    result = subprocess.run(  # noqa: S603 - a pinned, checksum-verified binary
        [str(exe), "validate", "-json", "-no-color"],
        cwd=module,
        env=gate.plan_env(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    return result.returncode == 0 and json.loads(result.stdout)["valid"]


@pytest.mark.parametrize("spec", _pinned_plan_binaries())
def test_the_unmutated_fixture_validates_and_plans(spec, tmp_path):
    module = _write(tmp_path / "m")
    exe = _initialised(spec, module)
    assert _validates(exe, module)
    passed, report = gate.plan_one(exe, module, gate.plan_cases(module, probe=True))
    assert passed, report
    assert report.count("... pass") == 3, report


@pytest.mark.parametrize("spec", _pinned_plan_binaries())
def test_a_lookup_only_a_plan_resolves_is_caught_by_the_plan_not_validate(
    spec, tmp_path
):
    """The mutation: the mapping loses the key DeployInVPC=true selects."""
    broken = MAPPING.replace('    "true"  = "vpc"\n', "")
    assert broken != MAPPING
    module = _write(tmp_path / "m", {"locals.tf": broken})
    exe = _initialised(spec, module)
    assert _validates(exe, module), "validate should not see a parameter-keyed lookup"
    passed, report = gate.plan_one(exe, module, gate.plan_cases(module, probe=True))
    assert not passed, report
    assert "Invalid index" in report, report


@pytest.mark.parametrize("spec", _pinned_plan_binaries())
def test_a_rule_that_stopped_refusing_fails_the_probe(spec, tmp_path):
    """The mutation: the rule's condition no longer depends on VpcId, so the
    probe's expected failure does not happen."""
    module = _write(
        tmp_path / "m",
        {
            "rules.tf": FIXTURE["rules.tf"].replace(
                '!(tostring(var.vpc_id) == "")', "true"
            )
        },
    )
    exe = _initialised(spec, module)
    assert _validates(exe, module)
    passed, report = gate.plan_one(exe, module, gate.plan_cases(module, probe=True))
    assert not passed, report
    assert "rule_probe_deploy_in_vpc_without_network" in report


@pytest.mark.parametrize("spec", _pinned_plan_binaries())
def test_a_lookup_missing_the_govcloud_partition_fails_only_in_govcloud(spec, tmp_path):
    """A partition-keyed mapping without the ``aws-us-gov`` key plans in ``aws``
    and fails in GovCloud, which is why the govcloud variant's mocks report it."""
    partition_mapping = (
        "locals {\n"
        '  console_domain = { "aws" = "console.aws.amazon.com" }'
        "[data.aws_partition.current.partition]\n"
        "}\n"
    )
    module = _write(tmp_path / "m", {"partition.tf": partition_mapping})
    exe = _initialised(spec, module)
    assert _validates(exe, module)
    cases = gate.plan_cases(module, probe=False)
    passed, report = gate.plan_one(
        exe, module, cases, gate.plan_pseudo_parameters(None)
    )
    assert passed, report
    passed, report = gate.plan_one(
        exe, module, cases, gate.plan_pseudo_parameters("govcloud")
    )
    assert not passed, report
    assert "aws-us-gov" in report, report
