# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What rule validation reports about its own work: token use and chunk count.

Token use from each rule question is merged into ``token_metrics``, which becomes the
document's metering and so its reported cost. The number of chunks a section was
split into is recorded on the result and in the section file saved to S3. The tests
were written against two faults the rest of the suite let through (#3182): with
``metering and {}`` in place of ``metering or {}`` nothing would be merged, and without
the running total the count would always be 0.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from idp_common.models import Document, Page, Section, Status
from idp_common.rule_validation import service as service_module
from idp_common.rule_validation.service import RuleValidationService

pytestmark = pytest.mark.unit

CONFIG: dict[str, Any] = {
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

METERING = {
    "RuleValidation/bedrock/us.amazon.nova-lite-v1:0": {
        "inputTokens": 120,
        "outputTokens": 30,
        "totalTokens": 150,
    }
}


def _service() -> RuleValidationService:
    return RuleValidationService(region="us-west-2", config=CONFIG)


def _reply(metering: dict[str, Any]) -> dict[str, Any]:
    body = {"extracted_facts": [], "extraction_summary": "none"}
    return {
        "output": {
            "message": {
                "content": [{"text": f"<response>{json.dumps(body)}</response>"}]
            }
        },
        "metering": metering,
    }


def _document(page_count: int) -> Document:
    pages = {
        str(i): Page(page_id=str(i), parsed_text_uri=f"s3://out/doc.pdf/{i}/p.txt")
        for i in range(1, page_count + 1)
    }
    return Document(
        id="doc",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.RULE_VALIDATION,
        num_pages=page_count,
        pages=pages,
        sections=[
            Section(section_id="1", classification="w2", page_ids=list(pages.keys()))
        ],
    )


def test_a_rule_questions_token_use_is_added_to_the_metrics():
    service = _service()
    with patch.object(
        RuleValidationService,
        "_invoke_model_async",
        new_callable=AsyncMock,
        return_value=_reply(METERING),
    ):
        asyncio.run(
            service._process_rule_question(
                rule="must be employed",
                user_history="text",
                policy_type="eligibility",
                config=CONFIG,
            )
        )

    assert service.token_metrics == METERING


def test_the_number_of_chunks_is_recorded_on_the_result_and_in_the_saved_file():
    service = _service()
    # A small budget, so three pages of text cannot share one chunk.
    service.max_chunk_size = 200
    page_text = "word " * 200
    written: list[dict[str, Any]] = []

    with (
        patch.object(service_module.s3, "get_text_content", return_value=page_text),
        patch.object(
            service_module.s3,
            "write_content",
            side_effect=lambda content, *a, **k: written.append(content),
        ),
    ):
        document = asyncio.run(service.validate_document_async(_document(3), CONFIG))

    expected = len(
        service._chunk_pages_with_overlap(
            "".join(
                f"<page-number>{i}</page-number>\n{page_text}\n\n" for i in (1, 2, 3)
            ),
            service.max_chunk_size,
            service.token_size,
            service.overlap_percentage,
        )
    )
    assert expected > 1
    result = document.rule_validation_result
    assert result.metadata["chunking_occurred"] is True
    assert result.metadata["chunks_created"] == expected
    assert result.section_results[0]["chunks_created"] == expected
    assert written[0]["chunks_created"] == expected
