# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Bedrock request's content is logged at DEBUG only, and handlers follow LOG_LEVEL.

The system prompt and the messages carry the document (the page's OCR text, and
extracted values in later steps), so they must not reach the logs at INFO, which
a stack reaches whenever LogLevel or a handler's own default says INFO. The model
and the inference settings stay at INFO, because they say which call was made
without saying what was in it.

A model's output carries the document too, so when it cannot be parsed the error
line says so without quoting it, and the output itself is logged at DEBUG only.
The extraction site is pinned in test_extraction_service.py's invalid-JSON test.
"""

import asyncio
import json
import logging
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from idp_common.bedrock.client import BedrockClient
from idp_common.evaluation.service import EvaluationService
from idp_common.evaluation.stickler_backend.comparators import compare_llm
from idp_common.models import Section
from idp_common.rule_validation.service import RuleValidationService

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[5]
SECRET_PAGE_TEXT = "Patient Jane Example, date of birth 1980-01-01"
SECRET_SYSTEM = "You extract fields from claim form 4471"


@pytest.fixture
def client():
    client = BedrockClient(region="us-west-2", metrics_enabled=False)
    client._client = MagicMock()
    client._client.converse.return_value = {
        "output": {"message": {"content": [{"text": "ok"}]}},
        "usage": {"inputTokens": 10, "outputTokens": 2, "totalTokens": 12},
    }
    return client


def _invoke(client):
    client.invoke_model(
        model_id="us.amazon.nova-lite-v1:0",
        system_prompt=SECRET_SYSTEM,
        content=[{"text": SECRET_PAGE_TEXT}],
        context="Extraction",
    )


def test_info_logs_the_request_without_its_content(client, caplog):
    with caplog.at_level(logging.INFO, logger="idp_common.bedrock.client"):
        _invoke(client)
    text = caplog.text
    assert "us.amazon.nova-lite-v1:0" in text
    assert SECRET_PAGE_TEXT not in text
    assert SECRET_SYSTEM not in text


def test_debug_still_logs_the_content(client, caplog):
    with caplog.at_level(logging.DEBUG, logger="idp_common.bedrock.client"):
        _invoke(client)
    assert SECRET_PAGE_TEXT in caplog.text
    assert SECRET_SYSTEM in caplog.text


# A handler the sweep must find. It calls Bedrock on document text, so if the
# discovery below stops seeing it, the sweep is examining nothing that matters.
KNOWN_CALL_SITE = "patterns/unified/src/extraction_function/index.py"

# Floors, not counts: below either one, discovery is broken rather than the tree
# smaller. The call-site floor sits under the number of handlers that read
# BEDROCK_LOG_LEVEL today, so removing a few of them does not trip it.
MIN_TRACKED_PY_FILES = 1000
MIN_CALL_SITES = 15


def _tracked_python_files() -> list[str]:
    """Every tracked .py file, as repo-relative paths that exist on disk."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "*.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [p for p in listing.split("\0") if p and (REPO_ROOT / p).is_file()]


def _bedrock_log_level_call_sites(tracked: list[str]) -> dict[str, str]:
    """Non-test files that read BEDROCK_LOG_LEVEL, mapped to their source."""
    sites = {}
    for path in tracked:
        if "/tests/" in path:
            continue
        text = (REPO_ROOT / path).read_text("utf-8")
        if "BEDROCK_LOG_LEVEL" in text:
            sites[path] = text
    return sites


def test_no_handler_pins_the_bedrock_logger_to_a_fixed_default():
    """Each handler's Bedrock logger defaults to its LOG_LEVEL, not to a literal.

    A literal default (it was "INFO") logs every prompt even when the stack's
    LogLevel is WARN, because nothing in the templates sets BEDROCK_LOG_LEVEL.

    The sweep sees the spelling os.environ.get("BEDROCK_LOG_LEVEL", "<literal>").
    It does not see os.environ.get("BEDROCK_LOG_LEVEL") or "INFO", nor a default
    held in a module constant.
    """
    tracked = _tracked_python_files()
    sites = _bedrock_log_level_call_sites(tracked)
    # Non-vacuity: an empty or truncated discovery would otherwise pass below.
    assert len(tracked) >= MIN_TRACKED_PY_FILES, (
        f"git ls-files found {len(tracked)} .py files under {REPO_ROOT}; "
        "discovery is broken, so this sweep proves nothing"
    )
    assert KNOWN_CALL_SITE in sites, (
        f"{KNOWN_CALL_SITE} was not among the BEDROCK_LOG_LEVEL call sites found; "
        "discovery is broken, or the known call site moved and this test needs it"
    )
    assert len(sites) >= MIN_CALL_SITES, (
        f"found {len(sites)} BEDROCK_LOG_LEVEL call sites, expected at least "
        f"{MIN_CALL_SITES}; discovery is broken, so this sweep proves nothing"
    )

    pinned = re.compile(r"""BEDROCK_LOG_LEVEL["'],\s*["']""")
    offenders = sorted(path for path, text in sites.items() if pinned.search(text))
    assert not offenders, (
        "default BEDROCK_LOG_LEVEL to the function's LOG_LEVEL: "
        f"os.environ.get('BEDROCK_LOG_LEVEL', os.environ.get('LOG_LEVEL', 'INFO')) "
        f"in {offenders}"
    )


SECRET_OUTPUT = "Claimant Jane Example earns 91,000 a year"


def _levels_quoting(caplog, secret: str) -> set[str]:
    return {r.levelname for r in caplog.records if secret in r.getMessage()}


def _converse_text(text: str) -> dict:
    return {"response": {"output": {"message": {"content": [{"text": text}]}}}}


@pytest.mark.parametrize(
    ("model_text", "error_line"),
    [
        pytest.param(
            f"not json: {SECRET_OUTPUT}",
            "Error parsing LLM response as JSON",
            id="unparsable",
        ),
        pytest.param(
            # A score that is not a number; the document text rides along in a
            # field the comparator does not read.
            json.dumps(
                {"match": True, "score": "high", "reason": "r", "note": SECRET_OUTPUT}
            ),
            "Unexpected error processing LLM response",
            id="unusable",
        ),
    ],
)
def test_the_llm_comparator_logs_unparsed_output_at_debug_only(
    caplog, model_text, error_line
):
    with caplog.at_level(logging.DEBUG):
        matched, _score, reason = compare_llm(
            expected="Net 30",
            actual="30 days net",
            llm_config={"model": "test-model"},
            bedrock_invoker=lambda **_: _converse_text(model_text),
        )
    assert matched is False
    assert reason is not None and error_line in reason
    assert _levels_quoting(caplog, SECRET_OUTPUT) == {"DEBUG"}


def test_evaluation_logs_unparsed_extraction_output_at_debug_only(caplog):
    config = {
        "classes": [
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": "invoice",
                "x-aws-idp-document-type": "Invoice",
                "type": "object",
                "properties": {
                    "invoice_number": {
                        "type": "string",
                        "x-aws-idp-evaluation-method": "EXACT",
                    }
                },
            }
        ]
    }
    service = EvaluationService(region="us-west-2", config=config, max_workers=1)
    section = Section(section_id="1", classification="Invoice", page_ids=["1"])
    with caplog.at_level(logging.DEBUG):
        service.evaluate_section(
            section=section,
            expected_results={"invoice_number": "INV-1"},
            actual_results={"raw_output": SECRET_OUTPUT},
        )
    assert any("unparsed raw_output" in r.getMessage() for r in caplog.records)
    assert _levels_quoting(caplog, SECRET_OUTPUT) == {"DEBUG"}


def test_rule_validation_logs_an_unparsed_response_at_debug_only(caplog):
    config = {
        "rule_validation": {
            "fact_extraction": {
                "model": "us.amazon.nova-lite-v1:0",
                "system_prompt": "s",
                "task_prompt": "{DOCUMENT_TEXT} {rule}",
                "temperature": 0.0,
                "top_k": 1,
                "top_p": 0.1,
                "max_tokens": 100,
            }
        }
    }
    service = RuleValidationService(region="us-west-2", config=config)

    async def answer(*_args, **_kwargs):
        return _converse_text(f"not json: {SECRET_OUTPUT}")

    with (
        patch.object(RuleValidationService, "_invoke_model_async", new=answer),
        caplog.at_level(logging.DEBUG),
    ):
        asyncio.run(
            service._process_rule_question(
                rule="must be employed",
                user_history="text",
                policy_type="eligibility",
                config=config,
            )
        )
    assert any(
        "Failed to parse the rule validation response" in r.getMessage()
        for r in caplog.records
    )
    assert _levels_quoting(caplog, SECRET_OUTPUT) == {"DEBUG"}
