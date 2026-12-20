# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Cognito pre-sign-up trigger that admits only the configured email domains.

Raising is how a pre-sign-up trigger refuses a sign-up, so every refusal is an
exception and the accepted case returns the event unchanged. The event is logged
with the user's attributes redacted.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "cognito_email_domain_verify_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _event(email):
    attributes = {} if email is None else {"email": email}
    return {
        "triggerSource": "PreSignUp_SignUp",
        "request": {"userAttributes": attributes},
        "response": {},
    }


@pytest.fixture(autouse=True)
def domains(monkeypatch):
    monkeypatch.setenv("ALLOWED_SIGNUP_EMAIL_DOMAINS", "example.com, example.org")


@pytest.mark.parametrize("email", ["a@example.com", "b@example.org"])
def test_an_allowed_domain_is_admitted(email):
    event = _event(email)

    assert mod.lambda_handler(event, None) is event


def test_another_domain_is_refused():
    with pytest.raises(ValueError, match="Invalid email address domain"):
        mod.lambda_handler(_event("a@elsewhere.test"), None)


@pytest.mark.parametrize("email", [None, "", "not-an-address"])
def test_a_missing_or_malformed_email_is_refused(email):
    with pytest.raises(ValueError, match="invalid email address"):
        mod.lambda_handler(_event(email), None)


def test_an_empty_domain_is_refused():
    with pytest.raises(ValueError, match="invalid configuration"):
        mod.lambda_handler(_event("a@"), None)


def test_the_users_attributes_are_not_logged(caplog):
    caplog.set_level(logging.INFO)

    mod.lambda_handler(_event("someone@example.com"), None)

    [record] = [r for r in caplog.records if r.name == "root"]
    assert record.levelno == logging.INFO
    assert "someone@example.com" not in caplog.text
    assert json.loads(record.getMessage())["triggerSource"] == "PreSignUp_SignUp"


def test_the_event_goes_to_the_logger_not_stdout(capsys):
    """Through the logger, so the function's LogLevel governs it; a print does not."""
    mod.lambda_handler(_event("someone@example.com"), None)

    assert capsys.readouterr().out == ""


@pytest.fixture
def root_level():
    root = logging.getLogger()
    before = root.level
    yield root
    root.setLevel(before)


@pytest.mark.parametrize(
    "value, expected",
    [("WARN", logging.WARNING), ("DEBUG", logging.DEBUG), (None, logging.INFO)],
)
def test_the_log_level_comes_from_log_level(monkeypatch, root_level, value, expected):
    if value is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", value)
    spec = importlib.util.spec_from_file_location(
        "cognito_email_domain_verify_level", _HERE / "index.py"
    )
    assert spec and spec.loader
    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert root_level.level == expected
