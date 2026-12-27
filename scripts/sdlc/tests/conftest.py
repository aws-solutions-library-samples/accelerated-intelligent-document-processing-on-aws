"""Test bootstrap for the SDLC CodeBuild harness tests.

`scripts/sdlc/codebuild_deployment.py` is a standalone script (not an installed
package), so put its directory on sys.path and import it once as a module the
tests can monkeypatch. Importing it has no side effects — all AWS/subprocess
work lives inside functions guarded by `if __name__ == "__main__"`.
"""

import os
import sys
from pathlib import Path

import pytest

_SDLC_DIR = Path(__file__).resolve().parent.parent
if str(_SDLC_DIR) not in sys.path:
    sys.path.insert(0, str(_SDLC_DIR))

# Several tests reuse a helper from a sibling test module (the CFN short-form
# loader in test_config_schema_order, the loader registry in
# test_cfn_loader_safety). pytest imports test modules under their bare basename
# but does NOT put this directory on sys.path, so those imports only resolved by
# luck of collection order — and failed outright when a single file was run on
# its own. Put the directory on the path so the imports are order-independent.
_TESTS_DIR = Path(__file__).resolve().parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))

# The Step 14 tests build the hook Lambda's zip, which imports idp_common. In
# CodeBuild `make setup` has installed it, but the gate runs pytest from the repo
# root with no PYTHONPATH — so add the in-repo package for a local/dev run.
# Without this the whole Step 14 hook-package suite silently SKIPS via
# importorskip, and a skipped test protects nothing. It goes first, ahead of
# PYTHONPATH and site-packages. Appended, it lost to a copy earlier on the path (a
# PYTHONPATH entry, a regular install or a static .pth editable install, #1747), and
# the provenance guard below then refused the run (#1758).
_IDP_COMMON_DIR = _SDLC_DIR.parent.parent / "lib" / "idp_common_pkg"
if _IDP_COMMON_DIR.is_dir() and str(_IDP_COMMON_DIR) not in sys.path:
    sys.path.insert(0, str(_IDP_COMMON_DIR))


#: The pipeline variables that select what an integration run does. The scheduled
#: runs set them on the WHOLE pipeline, so the fast-check jobs that run these
#: tests inherit them too, and a test calling main() would then act as the weekly
#: run it is sitting in: on the eu-central-1 schedule, `IDP_TEST_REGION` made six
#: tests fail and the run never reached its deploy. A test that needs one sets it.
#:
#: Every variable named `IDP_*` is cleared by prefix (CI_RUN_SELECTOR_PREFIXES),
#: not only the names listed here. A schedule's variables live in the GitLab
#: project's settings, outside this tree, and a list could only ever name the
#: ones some rule in .gitlab-ci.yml happens to read: the weekly Terraform VPC
#: schedule's `IDP_TERRAFORM_VPC` is read by no `rules:` expression (only by the
#: drivers and inline job script), so it was missing from the list and failed the
#: tests that read it in that schedule's first run. The list still names each
#: selector a CI rule reads, which test_ci_run_selectors.py requires, and is the
#: only route for one outside the prefix. test_ci_run_selectors.py derives the
#: `$CI_PIPELINE_SOURCE == "schedule" && $IDP_...` rule variables from the file
#: and fails on one neither the prefix nor the list covers.
CI_RUN_SELECTORS = (
    "CI_PIPELINE_SOURCE",
    "IDP_TEST_REGION",
    "IDP_RUN_PROBES",
    "IDP_IAC",
    "IDP_RUN_TERRAFORM_MIGRATION",
    "IDP_RUN_TERRAFORM_UPGRADE",
    "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION",
    "IDP_RUN_CFN_UPGRADE",
    "IDP_RUN_LOAD_PROBE",
    "IDP_EDGE_SWEEP",
    "IDP_TERRAFORM_VPC",
)

#: Every environment variable whose name starts with one of these is cleared
#: before each test. `IDP_` is this project's namespace for every setting the
#: drivers and the product read, so no test here may depend on one it did not set.
CI_RUN_SELECTOR_PREFIXES = ("IDP_",)


def inherited_run_selectors(environ):
    """The names in ``environ`` the autouse fixture below clears."""
    return sorted(
        name
        for name in environ
        if name in CI_RUN_SELECTORS or name.startswith(CI_RUN_SELECTOR_PREFIXES)
    )


@pytest.fixture(autouse=True)
def _no_inherited_run_selectors(monkeypatch):
    for name in inherited_run_selectors(os.environ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def real_stack_delete_confirmation():
    """Request this to let `cbd`'s cleanup_stack read the stack's status for real
    (through whatever boto3 client the test installs) instead of the stub below."""


@pytest.fixture
def cbd(request, monkeypatch):
    """Import (and reset per-test global state on) the harness module."""
    import codebuild_deployment as module

    # These module-level primitives are process-global; clear them so a test
    # that sets ABORT_TESTS / never_abort can't leak into the next test.
    module.ABORT_TESTS.clear()
    if hasattr(module._thread_local, "never_abort"):
        del module._thread_local.never_abort
    # cleanup_stack reads the stack's status back after its delete and polls a
    # stack still deleting for up to STACK_DELETE_CONFIRM_SECONDS (#2753). A test
    # that reaches it without installing a CloudFormation client would, with
    # credentials in the environment, poll a real account for that long; so the
    # stack reads as deleted unless the test asks for the real read.
    if "real_stack_delete_confirmation" not in request.fixturenames:
        monkeypatch.setattr(
            module,
            "_confirm_stack_deleted",
            lambda stack_name: module.teardown_sweeps.StackDeleteOutcome(
                stack_name, "DELETE_COMPLETE"
            ),
        )
    yield module
    module.ABORT_TESTS.clear()
    if hasattr(module._thread_local, "never_abort"):
        del module._thread_local.never_abort


FIRST_PARTY_UNDER_TEST = (
    "idp_common",
    "idp_sdk",
)


# Fail fast if a first-party package resolves outside this checkout. These tests import
# the library as an external dependency, so nothing puts its source on `sys.path` and the
# editable-install pointer alone decides which revision runs. On a machine sharing one
# interpreter between checkouts that pointer is rewritten by whoever last ran
# `make test-cicd`, and the wrong tree produces a green run describing other code.
#
# The imports sit inside the function deliberately: this block is appended after a
# module's own imports, and module-level imports there are an E402 lint failure.
#
# Rationale, and the identity-vs-ancestry distinction:
# scripts/tests/first_party_provenance.py
def _assert_first_party_provenance(packages):
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        gate = ancestor / "scripts" / "tests" / "first_party_provenance.py"
        if not gate.is_file():
            continue
        _sys.path.insert(0, str(gate.parent))
        try:
            from first_party_provenance import assert_resolves_in

            for package in packages:
                assert_resolves_in(package, __file__)
        finally:
            # By value: assert_resolves_in puts this checkout's roots first on
            # sys.path, so position 0 is no longer the entry added above.
            _sys.path.remove(str(gate.parent))
        return


_assert_first_party_provenance(FIRST_PARTY_UNDER_TEST)
