# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Bedrock request's content is logged at DEBUG only, and handlers follow LOG_LEVEL.

The system prompt and the messages carry the document (the page's OCR text, and
extracted values in later steps), so they must not reach the logs at INFO, which
a stack reaches whenever LogLevel or a handler's own default says INFO. The model
and the inference settings stay at INFO, because they say which call was made
without saying what was in it.
"""

import logging
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from idp_common.bedrock.client import BedrockClient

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


def test_no_handler_pins_the_bedrock_logger_to_a_fixed_default():
    """Each handler's Bedrock logger defaults to its LOG_LEVEL, not to a literal.

    A literal default (it was "INFO") logs every prompt even when the stack's
    LogLevel is WARN, because nothing in the templates sets BEDROCK_LOG_LEVEL.
    """
    tracked = subprocess.run(
        ["git", "ls-files", "*.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    pinned = re.compile(r"""BEDROCK_LOG_LEVEL["'],\s*["']""")
    offenders = [
        path
        for path in tracked
        if "BEDROCK_LOG_LEVEL" in (text := (REPO_ROOT / path).read_text("utf-8"))
        and pinned.search(text)
        and "/tests/" not in path
    ]
    assert not offenders, (
        "default BEDROCK_LOG_LEVEL to the function's LOG_LEVEL: "
        f"os.environ.get('BEDROCK_LOG_LEVEL', os.environ.get('LOG_LEVEL', 'INFO')) "
        f"in {offenders}"
    )
