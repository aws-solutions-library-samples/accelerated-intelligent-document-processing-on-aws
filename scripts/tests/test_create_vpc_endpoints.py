"""scripts/create_vpc_endpoints.sh, run against a fake ``aws`` on PATH.

The script is the "Automated Endpoint Creation" step of docs/vpc-secured-mode.md.
These tests drive it end to end with a recording stand-in for the AWS CLI, so they
check what it would ask EC2 for, not what EC2 would answer.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "create_vpc_endpoints.sh"

FAKE_AWS = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    # Records each call as one line of NUL-free, tab-separated argv.
    printf '%s\\t' "$@" >> "$FAKE_AWS_LOG"
    printf '\\n' >> "$FAKE_AWS_LOG"
    case "$2" in
      describe-vpc-endpoints) printf '%s' "${FAKE_EXISTING:-}" ;;
      describe-route-tables) printf 'rtb-0aaa\\trtb-0bbb\\n' ;;
      create-vpc-endpoint)
        for a in "$@"; do
          case "$a" in *,*) echo "InvalidRouteTableId.Malformed: $a" >&2; exit 254 ;; esac
        done
        echo vpce-0123 ;;
    esac
    """
)


def run(tmp_path: Path, *extra: str, existing: str = "") -> tuple[int, str, list]:
    if shutil.which("bash") is None:
        pytest.skip("bash is not available")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "aws"
    fake.write_text(FAKE_AWS)
    fake.chmod(0o755)
    log = tmp_path / "aws.log"
    log.write_text("")
    env = {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_AWS_LOG": str(log),
        "FAKE_EXISTING": existing,
    }
    proc = subprocess.run(  # noqa: S603 - fixed argv, the repository's own script
        [
            "bash",
            str(SCRIPT),
            "--vpc-id",
            "vpc-0abc",
            "--subnet-ids",
            "subnet-0a,subnet-0b",
            "--security-group-id",
            "sg-0e",
            "--region",
            "us-west-2",
            *extra,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = [line.rstrip("\t").split("\t") for line in log.read_text().splitlines()]
    return proc.returncode, proc.stdout + proc.stderr, calls


def creates(calls: list) -> list:
    return [c for c in calls if c[:2] == ["ec2", "create-vpc-endpoint"]]


def values_after(call: list, option: str) -> list:
    i = call.index(option) + 1
    out = []
    while i < len(call) and not call[i].startswith("--"):
        out.append(call[i])
        i += 1
    return out


def test_every_documented_endpoint_is_requested(tmp_path):
    code, output, calls = run(tmp_path)
    assert code == 0, output
    services = [values_after(c, "--service-name")[0] for c in creates(calls)]
    assert "com.amazonaws.us-west-2.s3" in services
    assert "com.amazonaws.us-west-2.dynamodb" in services
    # The image bootstrap's copy and its preflight need these two.
    assert "com.amazonaws.us-west-2.ecr.api" in services
    assert "com.amazonaws.us-west-2.cloudformation" in services
    assert len(services) == len(set(services))
    assert "0 failed" in output


def test_route_tables_and_subnets_are_separate_arguments(tmp_path):
    code, output, calls = run(tmp_path)
    assert code == 0, output
    gateways = [c for c in creates(calls) if "Gateway" in c]
    assert gateways
    for call in gateways:
        assert values_after(call, "--route-table-ids") == ["rtb-0aaa", "rtb-0bbb"]
    interfaces = [c for c in creates(calls) if "Interface" in c]
    assert interfaces
    for call in interfaces:
        assert values_after(call, "--subnet-ids") == ["subnet-0a", "subnet-0b"]


def test_existing_endpoints_are_skipped_by_exact_name(tmp_path):
    existing = "com.amazonaws.us-west-2.s3\ncom.amazonaws.us-west-2.sqs\n"
    code, output, calls = run(tmp_path, existing=existing)
    assert code == 0, output
    services = [values_after(c, "--service-name")[0] for c in creates(calls)]
    assert "com.amazonaws.us-west-2.s3" not in services
    assert "com.amazonaws.us-west-2.sqs" not in services
    assert "com.amazonaws.us-west-2.dynamodb" in services
    assert "2 skipped" in output


def test_dry_run_creates_nothing(tmp_path):
    code, output, calls = run(tmp_path, "--dry-run")
    assert code == 0, output
    assert creates(calls) == []
    assert "[DRY RUN] aws ec2 create-vpc-endpoint" in output


def test_a_failed_endpoint_fails_the_run(tmp_path):
    # Every create fails: the run must still try each endpoint, then fail.
    code, output, calls = run(tmp_path)
    assert code == 0, output
    bindir = tmp_path / "bin"
    (bindir / "aws").write_text(FAKE_AWS.replace("echo vpce-0123 ;;", "exit 254 ;;"))
    (tmp_path / "aws.log").write_text("")
    proc = subprocess.run(  # noqa: S603 - fixed argv, the repository's own script
        [
            "bash",
            str(SCRIPT),
            "--vpc-id",
            "vpc-0abc",
            "--subnet-ids",
            "subnet-0a",
            "--security-group-id",
            "sg-0e",
            "--region",
            "us-west-2",
        ],
        env={
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_AWS_LOG": str(tmp_path / "aws.log"),
            "FAKE_EXISTING": "",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert "FAILED to create com.amazonaws.us-west-2.s3" in proc.stdout
    # Every endpoint is still attempted after the first failure.
    assert "FAILED to create com.amazonaws.us-west-2.glue" in proc.stdout


def test_a_failed_route_table_read_stops_the_run(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "aws"
    fake.write_text(
        FAKE_AWS.replace(
            "describe-route-tables) printf 'rtb-0aaa\\trtb-0bbb\\n' ;;",
            "describe-route-tables) echo AccessDenied >&2; exit 254 ;;",
        )
    )
    fake.chmod(0o755)
    log = tmp_path / "aws.log"
    log.write_text("")
    proc = subprocess.run(  # noqa: S603 - fixed argv, the repository's own script
        [
            "bash",
            str(SCRIPT),
            "--vpc-id",
            "vpc-0abc",
            "--subnet-ids",
            "subnet-0a",
            "--security-group-id",
            "sg-0e",
            "--region",
            "us-west-2",
        ],
        env={
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_AWS_LOG": str(log),
            "FAKE_EXISTING": "",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert "create-vpc-endpoint" not in log.read_text()
