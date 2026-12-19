# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a failed discovery job records for the users who list discovery jobs.

The job record is returned by ``listDiscoveryJobs``, so its error message is read
back by users. An AWS error's text names the processing function's role and the
account; a Lambda error cause carries a stack trace. Both stay in the logs, and the
record carries the kind of failure and the job to look up.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[5]
ROLE = "arn:aws:sts::123456789012:assumed-role/IDP-DiscoveryProcessorRole/fn"


@pytest.fixture
def processor(monkeypatch):
    """The discovery processor, loaded by path with its HTTP-signing imports stubbed.

    ``requests`` and ``aws_requests_auth`` are imported at module scope for a
    notification call these tests do not make.
    """
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    auth = types.ModuleType("aws_requests_auth.aws_auth")
    auth.AWSRequestsAuth = MagicMock()
    monkeypatch.setitem(sys.modules, "aws_requests_auth", types.ModuleType("x"))
    monkeypatch.setitem(sys.modules, "aws_requests_auth.aws_auth", auth)
    monkeypatch.setitem(sys.modules, "requests", MagicMock())
    spec = importlib.util.spec_from_file_location(
        "discovery_processor_index_errors",
        ROOT / "src" / "lambda" / "discovery_processor" / "index.py",
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "discovery_processor_index_errors", module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "raw, hint",
    [
        (
            f"An error occurred (AccessDenied): Access Denied for {ROLE}",
            "Access denied",
        ),
        (f"ThrottlingException: Rate exceeded for {ROLE}", "Service throttled"),
        (f"Failed to process document: {ROLE}", "AI analysis failed"),
        (f"KeyError: 'y' in /var/task/index.py for {ROLE}", "Discovery failed."),
        (f"An error occurred (NoSuchBucket): {ROLE}", "Discovery failed."),
    ],
)
def test_the_stored_message_names_the_failure_not_its_text(processor, raw, hint):
    message = processor._get_user_friendly_error(raw, "job-7")

    assert message.startswith(hint)
    assert ROLE not in message
    assert "/var/task" not in message
    assert "job-7" in message


def test_a_refused_policy_group_change_keeps_its_reason(processor, monkeypatch):
    """That refusal is written for the person who ran discovery."""
    recorded = []
    monkeypatch.setattr(
        processor, "update_job_status", lambda *a, **k: recorded.append((a, k))
    )
    monkeypatch.setattr(processor, "_wait_for_s3_object", lambda *_a: None)
    refusal = processor.PolicyGroupChangeRefused(
        "the policy group changed since upload"
    )
    monkeypatch.setattr(
        processor,
        "RulesDiscovery",
        MagicMock(side_effect=refusal),
    )

    with pytest.raises(processor.PolicyGroupChangeRefused):
        processor.process_rules_discovery_job("job-8", "doc.pdf", "bucket")

    failed = [a for a, _k in recorded if len(a) > 1 and a[1] == "FAILED"]
    assert failed and failed[-1][2] == "the policy group changed since upload"


def test_the_multi_document_failure_record_does_not_copy_the_error_cause():
    """The state machine's FailJob writes the error's name, not ``$.error`` whole.

    ``$.error`` is the Catch result, whose ``Cause`` is the Lambda error JSON with
    its message and stack trace.
    """
    asl = json.loads(
        (
            ROOT / "src" / "lambda" / "multi_doc_discovery" / "statemachine.asl.json"
        ).read_text()
    )
    fail = asl["States"]["FailJob"]["Parameters"]["ExpressionAttributeValues"][":err"]

    expression = fail["S.$"]
    assert "$.error.Error" in expression
    assert "$.error)" not in expression and "$.error.Cause" not in expression


def test_a_refusal_written_for_the_user_is_kept_through_the_wrapper(processor):
    """ClassesDiscovery wraps every failure in a plain Exception; its cause survives."""
    refusal = (
        "Model 'x' is not supported for discovery. Choose an Anthropic or Nova model."
    )
    try:
        try:
            raise ValueError(refusal)
        except ValueError as e:
            raise Exception(f"Failed to process document doc.pdf: {e}")
    except Exception as wrapped:
        message = processor._job_error_message(wrapped, "job-9")

    assert message == refusal


def test_an_aws_error_in_the_wrapper_is_not_kept(processor):
    try:
        try:
            raise RuntimeError(f"User: {ROLE} is not authorized")
        except RuntimeError as e:
            raise Exception(f"Failed to process document doc.pdf: {e}")
    except Exception as wrapped:
        message = processor._job_error_message(wrapped, "job-9")

    assert ROLE not in message
    assert message.startswith("AI analysis failed")


def test_a_parser_error_in_the_wrapper_gets_the_generic_hint(processor):
    """A JSONDecodeError is a ValueError subclass, not a refusal written for anyone."""
    import json as _json

    try:
        try:
            _json.loads("not json")
        except ValueError as e:
            raise Exception(f"Failed to auto-detect sections: {e}")
    except Exception as wrapped:
        message = processor._job_error_message(wrapped, "job-10")

    assert "Expecting value" not in message
    assert message.startswith("Discovery failed.")
    assert "job-10" in message


def test_a_refused_hook_only_save_keeps_its_reason(processor):
    """A save refused for a hook-only profile (#2611) is written for the person
    who ran discovery, and classes discovery wraps every other failure in a
    plain ``Exception``, so the refusal must be found in the chain and stored as
    is, not replaced by the generic hint."""
    from idp_common.config.configuration_manager import ConfigurationValidationError

    refusal = ConfigurationValidationError(
        "Configuration profile 'new' was not saved: This profile is hook-only ..."
    )
    wrapped = Exception(f"Failed to process document doc.pdf: {refusal}")
    wrapped.__cause__ = refusal

    assert processor._job_error_message(refusal, "job-1") == str(refusal)
    assert processor._job_error_message(wrapped, "job-1") == str(refusal)
