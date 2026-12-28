# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The live RBAC matrix drives deleteDiscoveryJob with a job the Author started.

`deleteDiscoveryJob` refuses a caller who is not an Admin a job they did not
start, and refuses a job id that names no job the same way, so the expectations
file's old bogus `jobId` made the Author's allowed-role cell measure that
ownership check instead of the group floor ("DENIED but allowed"). The harness
now seeds a running job the matrix Author started, points the operation at it
and removes it in teardown. The resolver half (both admitted roles reach the
running-job refusal and the row is kept) is pinned in
lib/idp_common_pkg/tests/unit/test_http_api_ddb_direct.py. No live arm provokes
either refusal any more; their `resource` label is pinned by
`_DECLARED_RESOURCE_REFUSALS` in test_api_rbac_refusal_attribution.py.
"""

import base64
import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


h = _load("_rbac_harness_discovery_job", ROOT / "scripts" / "test_api_rbac.py")
EXPECTED = h.load_expectations()[0]
AUTHOR_SUB = "sub-matrix-author"


def _token(sub):
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode()
    return f"header.{payload.rstrip('=')}.signature"


class _FakeAws:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def __call__(self, *args, region=None):
        self.calls.append(args)
        if self.fail:
            raise RuntimeError("AccessDenied")
        return ""


def _ops():
    return {"deleteDiscoveryJob": dict(EXPECTED["deleteDiscoveryJob"])}


@pytest.fixture
def harness(monkeypatch):
    fake = _FakeAws()
    monkeypatch.setattr(h, "aws", fake)
    monkeypatch.setattr(h, "_input_bucket", lambda ctx: "")
    monkeypatch.setattr(
        h,
        "_stack_resource",
        lambda ctx, logical: (
            "DiscoveryTable" if logical == "DiscoveryTrackingTable" else ""
        ),
    )
    return fake


def test_the_expectations_file_leaves_the_job_id_to_the_harness():
    assert EXPECTED["deleteDiscoveryJob"]["args"]["jobId"] == h.RESOLVED_AT_RUNTIME


def test_it_seeds_a_running_job_the_author_started_and_sends_its_id(harness):
    ops = _ops()
    ctx = {"region": "us-west-2", "stack": "s"}
    skip = h.apply_dynamic_args(
        ops, ctx, {"Author": _token(AUTHOR_SUB), "Admin": _token("sub-admin")}
    )
    assert "deleteDiscoveryJob" not in skip
    (put,) = [c for c in harness.calls if c[1] == "put-item"]
    assert put[put.index("--table-name") + 1] == "DiscoveryTable"
    item = json.loads(put[put.index("--item") + 1])
    assert item["createdBy"] == {"S": AUTHOR_SUB}
    assert item["status"] == {"S": "IN_PROGRESS"}
    assert item["version"]["S"]
    assert int(item["ExpiresAfter"]["N"]) > time.time()
    stamp = datetime.fromisoformat(item["updatedAt"]["S"].replace("Z", "+00:00"))
    assert abs(stamp.astimezone(timezone.utc).timestamp() - time.time()) < 120
    sent = ops["deleteDiscoveryJob"]["args"]["jobId"]
    assert sent == item["jobId"]["S"]
    assert sent.startswith("sectest-rbac-discovery-")


def test_it_removes_the_seeded_job(harness):
    ops = _ops()
    ctx = {"region": "us-west-2", "stack": "s"}
    h.apply_dynamic_args(ops, ctx, {"Author": _token(AUTHOR_SUB)})
    h.cleanup_seeded_discovery_jobs(ctx)
    (delete,) = [c for c in harness.calls if c[1] == "delete-item"]
    key = json.loads(delete[delete.index("--key") + 1])
    assert key == {"jobId": {"S": ops["deleteDiscoveryJob"]["args"]["jobId"]}}


def test_a_job_it_cannot_seed_skips_the_operation(harness):
    harness.fail = True
    ops = _ops()
    skip = h.apply_dynamic_args(
        ops, {"region": "us-west-2", "stack": "s"}, {"Author": _token(AUTHOR_SUB)}
    )
    assert "deleteDiscoveryJob" in skip


def test_a_fixed_job_id_in_the_expectations_file_is_refused(harness):
    ops = {"deleteDiscoveryJob": {"args": {"jobId": "__nope__"}}}
    with pytest.raises(ValueError, match="__resolved-at-runtime__"):
        h.apply_dynamic_args(ops, {"region": "us-west-2", "stack": "s"}, {})


def test_a_token_without_a_sub_skips_the_operation(harness):
    payload = base64.urlsafe_b64encode(json.dumps({}).encode()).decode()
    skip = h.apply_dynamic_args(
        _ops(),
        {"region": "us-west-2", "stack": "s"},
        {"Author": f"header.{payload.rstrip('=')}.signature"},
    )
    assert "deleteDiscoveryJob" in skip
    assert not [c for c in harness.calls if c[1] == "put-item"]
