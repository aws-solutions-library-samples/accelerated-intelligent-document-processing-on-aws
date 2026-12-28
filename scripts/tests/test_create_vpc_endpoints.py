# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``scripts/create_vpc_endpoints.sh`` creates every endpoint it lists.

The script is the documented way to give a VPC with no internet route the endpoints
the stack needs (``docs/vpc-secured-mode.md``). It is driven here against a stub
``aws`` on ``PATH`` that records each call, so what it would create is read back
rather than assumed. Two defects made it stop after the first endpoint in a real
VPC: every route table was passed to the gateway endpoints as one comma-joined id,
and under ``set -e`` the ``((count++))`` counters end the script the first time a
counter is incremented from zero, because a post-increment from 0 evaluates to 0
and returns status 1.
"""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "create_vpc_endpoints.sh"

# Each call is one line of the log, its arguments separated by the ASCII unit
# separator, so one argument holding a space is told apart from two arguments.
STUB = """#!/bin/sh
for a in "$@"; do printf '%s\\037' "$a" >> "$STUB_LOG"; done
printf '\\n' >> "$STUB_LOG"
case "$*" in
  *describe-vpc-endpoints*) printf '%s\\n' $STUB_EXISTING; exit 0 ;;
  *describe-route-tables*) printf 'rtb-0aaa\\trtb-0bbb\\n'; exit 0 ;;
  *create-vpc-endpoint*)
    for fail in $STUB_FAIL; do
      case "$*" in *"--service-name $fail "*) echo "simulated failure" >&2; exit 1 ;; esac
    done
    echo vpce-0stub; exit 0 ;;
esac
exit 0
"""


def _listed(name: str) -> list:
    text = SCRIPT.read_text()
    body = re.search(rf"^{name}=\((.*?)^\)", text, re.S | re.M).group(1)
    return re.findall(r'^\s*"([^"]+)"', body, re.M)


def _run(tmp_path: Path, fail: str = "", existing: str = ""):
    stub = tmp_path / "bin" / "aws"
    stub.parent.mkdir()
    stub.write_text(STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"
    env = dict(os.environ)
    env.update(
        {
            "PATH": f"{stub.parent}:{env['PATH']}",
            "STUB_LOG": str(log),
            "STUB_FAIL": fail,
            "STUB_EXISTING": existing,
        }
    )
    proc = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--vpc-id",
            "vpc-0stub",
            "--subnet-ids",
            "subnet-0a,subnet-0b",
            "--security-group-id",
            "sg-0stub",
            "--region",
            "us-west-2",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = [line.split("\x1f")[:-1] for line in log.read_text().splitlines()]
    creates = [c for c in calls if "create-vpc-endpoint" in c]
    return proc, creates


def _value(call: list, flag: str) -> str:
    return call[call.index(flag) + 1]


def test_every_listed_endpoint_is_created(tmp_path):
    gateways, interfaces = _listed("GATEWAY_ENDPOINTS"), _listed("INTERFACE_ENDPOINTS")
    assert gateways and interfaces
    proc, creates = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    services = [_value(c, "--service-name") for c in creates]
    assert services == [f"com.amazonaws.us-west-2.{s}" for s in gateways + interfaces]
    assert f"Done: {len(services)} created, 0 skipped" in proc.stdout


def test_gateway_endpoints_receive_each_route_table_as_its_own_argument(tmp_path):
    _, creates = _run(tmp_path)
    gateway = [c for c in creates if _value(c, "--vpc-endpoint-type") == "Gateway"]
    assert gateway
    for call in gateway:
        at = call.index("--route-table-ids")
        assert call[at + 1 : at + 3] == ["rtb-0aaa", "rtb-0bbb"], call
        assert call[at + 3].startswith("--"), call


def test_interface_endpoints_receive_each_subnet_as_its_own_argument(tmp_path):
    _, creates = _run(tmp_path)
    interface = [c for c in creates if _value(c, "--vpc-endpoint-type") == "Interface"]
    assert interface
    for call in interface:
        at = call.index("--subnet-ids")
        assert call[at + 1 : at + 3] == ["subnet-0a", "subnet-0b"], call


def test_an_existing_endpoint_of_a_longer_name_does_not_skip_a_shorter_one(tmp_path):
    """s3express contains s3; only an exact service name means the endpoint exists."""
    proc, creates = _run(
        tmp_path,
        existing="com.amazonaws.us-west-2.s3express com.amazonaws.us-west-2.sqs",
    )
    services = [_value(c, "--service-name") for c in creates]
    assert "com.amazonaws.us-west-2.s3" in services
    assert "com.amazonaws.us-west-2.sqs" not in services
    assert "1 skipped" in proc.stdout


def test_no_endpoint_the_image_release_does_not_use_is_created():
    """The stack builds nothing and Lambda pulls images outside the VPC, so neither
    CodeBuild nor ecr.dkr is needed; both are billed per hour per Availability Zone."""
    interfaces = _listed("INTERFACE_ENDPOINTS")
    assert "codebuild" not in interfaces and "ecr.dkr" not in interfaces
    assert "ecr.api" in interfaces and "cloudformation" in interfaces


@pytest.mark.parametrize("failing", ["dynamodb", "sqs"])
def test_a_failed_endpoint_does_not_stop_the_rest_and_fails_the_run(tmp_path, failing):
    proc, creates = _run(tmp_path, fail=f"com.amazonaws.us-west-2.{failing}")
    total = len(_listed("GATEWAY_ENDPOINTS")) + len(_listed("INTERFACE_ENDPOINTS"))
    assert len(creates) == total
    assert proc.returncode == 1
    assert f"{total - 1} created, 0 skipped (already exist), 1 failed" in proc.stdout
