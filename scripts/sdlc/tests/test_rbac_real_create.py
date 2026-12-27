# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The RBAC matrix's real createUser create runs on the nightly primary schedule only.

The stack's createUser sends a Cognito invitation email, and the CI account's daily
quota for those is about a dozen, so one real create per primary-suite run spends it
on a busy day. The schedule that sets ``IDP_RBAC_REAL_CREATE=true`` asks for the real
create; integration_test_deployment records it in the run options only on a scheduled
pipeline; codebuild_deployment's Step 12 passes it to scripts/test_api_rbac.py; and the
harness otherwise sends an address the resolver rejects before any write. Each layer is
pinned here, and so is the harness default for a run by hand (the real create).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _load_harness():
    name = "_rbac_harness_real_create"
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "scripts" / "test_api_rbac.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


h = _load_harness()


# --------------------------------------------------------------------------- #
# GitLab side: only a scheduled pipeline carrying the variable asks
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "environ, expected",
    [
        ({"CI_PIPELINE_SOURCE": "schedule", "IDP_RBAC_REAL_CREATE": "true"}, True),
        ({"CI_PIPELINE_SOURCE": "schedule", "IDP_RBAC_REAL_CREATE": " TRUE "}, True),
        ({"CI_PIPELINE_SOURCE": "schedule"}, False),
        ({"CI_PIPELINE_SOURCE": "schedule", "IDP_RBAC_REAL_CREATE": "1"}, False),
        (
            {
                "CI_PIPELINE_SOURCE": "merge_request_event",
                "IDP_RBAC_REAL_CREATE": "true",
            },
            False,
        ),
        ({"CI_PIPELINE_SOURCE": "web", "IDP_RBAC_REAL_CREATE": "true"}, False),
        ({"CI_PIPELINE_SOURCE": "push", "IDP_RBAC_REAL_CREATE": "true"}, False),
    ],
)
def test_only_a_schedule_with_the_variable_asks_for_the_real_create(environ, expected):
    import integration_test_deployment as itd

    assert itd.rbac_real_create_requested(environ) is expected


def test_the_request_travels_in_the_run_options(tmp_path):
    import integration_test_deployment as itd

    path = tmp_path / "ci_run_options.json"
    environ = {"CI_PIPELINE_SOURCE": "schedule", "IDP_RBAC_REAL_CREATE": "true"}
    assert (
        itd.write_ci_run_options(str(path), environ=environ)["rbac_real_create"] is True
    )
    assert itd.write_ci_run_options(str(path), environ={})["rbac_real_create"] is False


# --------------------------------------------------------------------------- #
# Build side: Step 12 tells the harness, failing closed
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "options, expected",
    [
        ({"rbac_real_create": True}, True),
        ({"rbac_real_create": "true"}, False),
        ({"rbac_real_create": 1}, False),
        ({}, False),
        (None, False),
    ],
)
def test_only_an_explicit_true_in_the_options_counts(cbd, options, expected):
    assert cbd.rbac_real_create_option(options) is expected


@pytest.mark.parametrize(
    "options, value", [({"rbac_real_create": True}, "1"), ({}, "0")]
)
def test_step12_passes_the_choice_to_the_harness(cbd, monkeypatch, options, value):
    seen = []
    monkeypatch.setattr(cbd, "read_ci_run_options", lambda *a, **k: options)
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **kw: (
            seen.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr="")
        ),
    )
    assert cbd.test_step12_api_rbac("idp-s")["success"] is True
    assert len(seen) == 1
    assert f"{cbd.RBAC_REAL_CREATE_ENV}={value} " in seen[0]
    assert "make api-test STACK_NAME=idp-s" in seen[0]


FALLBACK = (
    "API RBAC static scan or harness failed before the matrix reported "
    "(see the build log)"
)
RBAC_OUTPUT = (
    "Running dynamic API RBAC tests against stack idp-s...\n"
    "  ✓ listDocuments[Viewer]: allowed\n"
    "\n=== RESULT ===\n"
    "  ✗ getDocument[Viewer]: DENIED but allowed (403/Unauthorized/None)\n"
    "  ✗ getDocument[Reviewer]: DENIED but allowed (403/Unauthorized/None)\n"
    "  🛑 deleteDiscoveryJob[Author]: could not seed the job\n"
    "  ⚠ getFileContents[Viewer]: slow [GAP-1]\n"
    "1597 checks: 1594 passed, 2 failed, 1 could not be run, 0 skipped, "
    "1 known-gap warn (3 hard fail)\n"
    "make: *** [Makefile:1415: api-test] Error 1\n"
)


@pytest.mark.parametrize(
    ("output", "said"),
    [
        (
            RBAC_OUTPUT,
            "API RBAC matrix: getDocument[Viewer], getDocument[Reviewer] +1 more "
            "(3 hard fail of 1597 checks)",
        ),
        (
            "Running static API RBAC scan...\n"
            "FAIL: deleteThing has no expectations entry\n"
            "make: *** [Makefile:1377: api-test-static] Error 1\n",
            FALLBACK,
        ),
        ("token eyJraWQ for pool us-east-1_AbCdEf123 rejected\n", FALLBACK),
    ],
    ids=["matrix", "static", "raw"],
)
def test_step12_says_what_failed(cbd, monkeypatch, output, said):
    """The row's error is what the Slack post quotes, so it names the cells,
    and never quotes the harness's raw output (an identifier could be in it)."""
    monkeypatch.setattr(cbd, "read_ci_run_options", lambda *a, **k: {})
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **kw: SimpleNamespace(returncode=2, stdout=output, stderr=""),
    )
    result = cbd.test_step12_api_rbac("idp-s")
    assert result == {"success": False, "error": said}


# --------------------------------------------------------------------------- #
# Harness side: the validation-only call, and the real create by hand
# --------------------------------------------------------------------------- #
def _create_user_ops():
    return {
        "createUser": {"groups": ["Admin"], "args": {"email": "x", "persona": "Viewer"}}
    }


def _run_apply(monkeypatch, env_value):
    deleted = []
    if env_value is None:
        monkeypatch.delenv(h.REAL_CREATE_ENV, raising=False)
    else:
        monkeypatch.setenv(h.REAL_CREATE_ENV, env_value)
    monkeypatch.setattr(
        h, "delete_cognito_user", lambda ctx, email: deleted.append(email)
    )
    ops = _create_user_ops()
    # Only the createUser branch is exercised; the rest of apply_dynamic_args reads
    # ops it is not given and leaves them alone.
    h.apply_dynamic_args(ops, {"stack": "idp-s", "region": "us-east-1"}, {})
    return ops["createUser"]["args"], deleted


@pytest.mark.parametrize("value", ["0", "false", "off"])
def test_the_validation_only_call_sends_an_address_the_resolver_rejects(
    monkeypatch, value
):
    args, deleted = _run_apply(monkeypatch, value)
    assert args["email"] == h.VALIDATION_ONLY_CREATE_EMAIL
    assert "@" not in args["email"]
    assert deleted == []


@pytest.mark.parametrize("value", [None, "1"])
def test_the_real_create_targets_the_owned_address_and_clears_it_first(
    monkeypatch, value
):
    args, deleted = _run_apply(monkeypatch, value)
    owned = h.test_email(h.CREATED)
    assert args["email"] == owned
    assert deleted == [owned]


def test_the_rejected_address_fails_the_resolvers_own_format_check():
    """The address must stop in user_management's email check, before any write."""
    import re

    source = (ROOT / "src" / "lambda" / "user_management" / "index.py").read_text()
    pattern = re.search(r'email_pattern = r"([^"]+)"', source).group(1)
    assert not re.match(pattern, h.VALIDATION_ONLY_CREATE_EMAIL)
    assert re.match(pattern, h.test_email(h.CREATED))
