"""Unit tests for the manual stack-test runner (scripts/sdlc/run_stacktest.py).

The runner lets the deploy-variant probes be invoked ON DEMAND (via `make
probe-*`) instead of automatically in CI. These tests exercise its arg handling
and mode selection WITHOUT AWS: the underlying validate_fn / _run_probe_attempt
are monkeypatched.
"""

import os
import sys

import pytest

pytestmark = pytest.mark.unit

_HERE = os.path.dirname(os.path.abspath(__file__))
_SDLC = os.path.dirname(_HERE)
if _SDLC not in sys.path:
    sys.path.insert(0, _SDLC)


@pytest.fixture
def rp():
    import run_stacktest

    return run_stacktest


def test_list_returns_zero(rp, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_stacktest.py", "--list"])
    rc = rp.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "zapdast" in out and "jobsapi" in out and "tenancy" in out


def test_list_names_continuum_but_the_runner_does_not_run_it(rp, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_stacktest.py", "--list"])
    assert rp.main() == 0
    assert "continuum" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["run_stacktest.py", "continuum"])
    assert rp.main() == 2


def test_unknown_probe_errs(rp, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_stacktest.py", "nope"])
    assert rp.main() == 2


def _fake_probes(rp, monkeypatch, suffix, validate_fn, requires_vpc=False):
    """Replace _tests_by_suffix with one fake Probe (namedtuple is immutable)."""
    fake = rp.cbd.Probe(
        name=f"fake-{suffix}",
        stack_suffix=suffix,
        deploy_params={},
        validate_fn=validate_fn,
        requires_vpc=requires_vpc,
    )
    monkeypatch.setattr(rp, "_tests_by_suffix", lambda: {suffix: fake})
    return fake


def test_validate_existing_stack_runs_validator_only(rp, monkeypatch):
    called = {}

    def fake_validate(stack_name):
        called["stack"] = stack_name
        return {"success": True}

    _fake_probes(rp, monkeypatch, "zapdast", fake_validate)
    monkeypatch.setattr(
        sys, "argv", ["run_stacktest.py", "zapdast", "--stack-name", "idp-live"]
    )
    # _run_probe_attempt must NOT be called in validate-only mode.
    monkeypatch.setattr(
        rp.cbd, "_run_probe_attempt", lambda *a, **k: pytest.fail("should not deploy")
    )
    rc = rp.main()
    assert rc == 0
    assert called["stack"] == "idp-live"


def test_vpc_probe_without_wiring_errors(rp, monkeypatch):
    for v in (
        "IDP_TEST_VPC_ID",
        "IDP_TEST_PRIVATE_SUBNET_IDS",
        "IDP_TEST_LAMBDA_SG_ID",
        "IDP_TEST_APIGW_VPCE_ID",
    ):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(
        sys, "argv", ["run_stacktest.py", "jobsapi", "--stack-name", "idp-live"]
    )
    # jobsapi requires_vpc → without --vpc-* or env, it must refuse (rc 2).
    assert rp.main() == 2


def test_vpc_probe_with_flags_proceeds(rp, monkeypatch):
    _fake_probes(
        rp, monkeypatch, "jobsapi", lambda s: {"success": True}, requires_vpc=True
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_stacktest.py",
            "jobsapi",
            "--stack-name",
            "idp-live",
            "--vpc-id",
            "vpc-1",
            "--subnet-ids",
            "subnet-a,subnet-b",
            "--lambda-sg-id",
            "sg-1",
            "--apigw-vpce-id",
            "vpce-1",
        ],
    )
    assert rp.main() == 0


def test_self_deploy_requires_template_url(rp, monkeypatch):
    # No --stack-name and no --template-url → self-deploy mode can't proceed.
    monkeypatch.setattr(sys, "argv", ["run_stacktest.py", "zapdast"])
    assert rp.main() == 2


def test_every_probe_names_its_make_target_and_each_target_exists(rp):
    """The listing prints MAKE_TARGETS, so a probe missing from it, or a target the
    Makefile does not define, would tell the reader to run a command that fails."""
    import re

    makefile = open(os.path.join(_SDLC, os.pardir, os.pardir, "Makefile")).read()
    defined = set(re.findall(r"^([A-Za-z0-9_-]+):", makefile, re.MULTILINE))
    suffixes = {p.stack_suffix for p in rp.cbd.PROBE_VARIANTS}
    assert set(rp.MAKE_TARGETS) == suffixes
    for suffix, target in rp.MAKE_TARGETS.items():
        assert target is None or target in defined, (suffix, target)


def test_the_listing_prints_the_real_target(rp, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_stacktest.py", "--list"])
    assert rp.main() == 0
    out = capsys.readouterr().out
    assert "make stacktest-pii-tokenize" in out
    assert "make stacktest-hosting-global" in out
    assert "make stacktest-piitok" not in out and "make stacktest-apigw)" not in out


def test_piitok_refuses_an_existing_stack_and_runs_no_validator(
    rp, monkeypatch, capsys
):
    calls = []
    _fake_probes(
        rp,
        monkeypatch,
        "piitok",
        lambda stack: calls.append(stack) or {"success": True},
    )
    monkeypatch.setattr(
        sys, "argv", ["run_stacktest.py", "piitok", "--stack-name", "someone-else"]
    )
    assert rp.main() == 2
    assert calls == []
    assert "make stacktest-pii-tokenize" in capsys.readouterr().out
