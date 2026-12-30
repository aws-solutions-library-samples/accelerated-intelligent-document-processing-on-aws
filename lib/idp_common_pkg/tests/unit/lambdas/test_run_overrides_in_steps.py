# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The step Lambdas run a routing rule's overrides through the one loader.

A routing rule's run_from action can change settings for the run it asks for. The
queue processor puts them on the document (``config_overrides``), and each step
Lambda passes them to ``get_config``, which applies them after the pinned
revision loads. These tests load the real handlers with only the configuration
table stubbed, so the loader that applies the overrides is the real one, and show
what the step does with them: the model it extracts with, summarization switched
off, and the model the usage is metered under.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from idp_common.bedrock.client import BedrockClient
from idp_common.bedrock.model_utils import metering_model_id
from idp_common.config.models import IDPConfig
from idp_common.config.run_overrides import apply_overrides
from idp_common.models import Document, Section, Status
from tests.unit._handler_loading import load_with_xray_stubbed

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[5]
_SRC = _REPO / "patterns" / "unified" / "src"

SMALL = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
LARGE = "us.anthropic.claude-sonnet-4-6"

#: The step Lambdas whose settings an override can change, and the file that
#: loads each one's configuration.
STEP_LAMBDAS = (
    "classification_function/index.py",
    "extraction_function/index.py",
    "extraction_function/sfn_runtime_handler.py",
    "assessment_function/index.py",
    "summarization_function/index.py",
)


class TestEveryStepPassesTheDocumentsOverrides:
    """A step that loaded its configuration without them would run the profile's."""

    @pytest.mark.parametrize("relative", STEP_LAMBDAS)
    def test_each_configuration_read_names_the_overrides(self, relative):
        tree = ast.parse((_SRC / relative).read_text())

        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "get_config"
        ]

        assert calls, f"{relative} does not load its configuration with get_config"
        for call in calls:
            (keyword,) = [k for k in call.keywords if k.arg == "overrides"] or [None]
            assert keyword is not None, f"{relative}:{call.lineno} passes no overrides"
            # getattr(<document>, "config_overrides", None)
            value = keyword.value
            assert isinstance(value, ast.Call) and ast.unparse(value).endswith(
                "'config_overrides', None)"
            ), f"{relative}:{call.lineno}: {ast.unparse(value)}"


@pytest.fixture
def profile(monkeypatch):
    """The configuration table: the pinned revision runs extraction on ``SMALL``."""
    reads: list = []

    class _Manager:
        def __init__(self, *args: Any, **kwargs: Any):
            pass

        def get_merged_configuration(self, version=None, revision=None):
            reads.append((version, revision))
            return IDPConfig(
                extraction={"model": SMALL},
                summarization={"model": SMALL},
            )

    monkeypatch.setattr("idp_common.config.ConfigurationManager", _Manager)
    monkeypatch.setenv("WORKING_BUCKET", "")
    return reads


def _document(**fields: Any) -> Document:
    document = Document(
        id="doc.pdf",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.EXTRACTING,
        num_pages=1,
        pages={},
        sections=[Section(section_id="1", classification="Invoice", page_ids=["1"])],
        config_version="lending",
        config_revision=4,
    )
    for name, value in fields.items():
        setattr(document, name, value)
    return document


class _Context:
    function_name = "step"
    memory_limit_in_mb = 1024
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:step"
    aws_request_id = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        return 300_000


class _Stop(Exception):
    """Ends the handler once the service has been built."""


class TestTheExtractionStep:
    """Acceptance: the run a routing rule asked for extracts with the larger model."""

    @pytest.fixture
    def extraction(self, profile, monkeypatch):
        module = load_with_xray_stubbed(
            "extraction_index_overrides", _SRC / "extraction_function" / "index.py"
        )
        built: list = []

        def service(**kwargs: Any):
            built.append(kwargs["config"])
            stub = MagicMock()
            stub.process_document_section.side_effect = _Stop()
            return stub

        monkeypatch.setattr(
            module, "extraction", SimpleNamespace(ExtractionService=service)
        )
        monkeypatch.setattr(
            module, "create_document_service", lambda *a, **k: MagicMock()
        )
        return module, built

    def _run(self, module, document: Document) -> None:
        with pytest.raises(_Stop):
            module.handler(
                {"document": document.to_dict(), "section_id": "1"}, _Context()
            )

    def test_the_overridden_model_is_in_the_extraction_config(
        self, extraction, profile
    ):
        module, built = extraction

        self._run(module, _document(config_overrides={"extraction.model": LARGE}))

        (config,) = built
        assert config.extraction.model == LARGE
        # The pinned revision of the document's profile was read.
        assert profile == [("lending", 4)]

    @pytest.mark.parametrize("overrides", [None, {}])
    def test_a_run_without_overrides_extracts_with_the_profiles(
        self, extraction, overrides
    ):
        module, built = extraction

        self._run(module, _document(config_overrides=overrides))

        (config,) = built
        assert config.extraction.model == SMALL


class TestSummarizationSwitchedOff:
    """``summarization.enabled: false`` makes the step skip, as with it off."""

    @pytest.fixture
    def summarization(self, profile, monkeypatch):
        module = load_with_xray_stubbed(
            "summarization_index_overrides",
            _SRC / "summarization_function" / "index.py",
        )
        monkeypatch.setattr(
            module, "create_document_service", lambda *a, **k: MagicMock()
        )
        return module

    def test_the_step_skips_and_calls_no_model(self, summarization):
        document = _document(
            status=Status.SUMMARIZING,
            config_overrides={"summarization.enabled": False},
        )

        with patch(
            "idp_common.bedrock.invoke_model",
            side_effect=AssertionError("summarization called a model"),
        ):
            response = summarization.handler(
                {"document": document.to_dict()}, _Context()
            )

        summarized = Document.from_dict(response["document"])
        assert summarized.status == Status.COMPLETED
        assert summarized.summary_report_uri is None
        assert summarized.config_overrides == {"summarization.enabled": False}

    def test_without_the_override_the_step_goes_on_to_summarize(self, summarization):
        """The contrast: the same page-less document gets past the switch, and
        fails where summarizing begins."""
        document = _document(status=Status.SUMMARIZING)

        with pytest.raises(Exception, match="no pages to summarize"):
            summarization.handler({"document": document.to_dict()}, _Context())


def _stub_client(reply: str) -> BedrockClient:
    """A client whose runtime answers ``reply``, whole or streamed."""
    usage = {"inputTokens": 40, "outputTokens": 6, "totalTokens": 46}
    client = BedrockClient(region="us-east-1", metrics_enabled=False)
    client._client = MagicMock()
    client._client.converse.return_value = {
        "output": {"message": {"content": [{"text": reply}]}},
        "stopReason": "end_turn",
        "usage": usage,
    }
    client._client.converse_stream.side_effect = lambda **request: {
        "stream": iter(
            [
                {"messageStart": {"role": "assistant"}},
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"text": reply},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {"messageStop": {"stopReason": "end_turn"}},
                {"metadata": {"usage": usage, "metrics": {"latencyMs": 1}}},
            ]
        )
    }
    return client


def _models_called(client: BedrockClient) -> list[str]:
    """The model of each request the runtime got, whole or streamed."""
    runtime: Any = client._client
    return [
        call.kwargs["modelId"]
        for method in (runtime.converse, runtime.converse_stream)
        for call in method.call_args_list
    ]


class TestTheUsageIsMeteredUnderTheOverriddenModel:
    """The first run's usage is carried; this run's own is under the larger model."""

    def test_extraction_meters_the_model_it_ran(self):
        from idp_common.extraction.service import ExtractionService, SectionInfo

        config = apply_overrides(
            IDPConfig(
                extraction={
                    "model": SMALL,
                    "mode": "simple",
                    "agentic": {"enabled": False},
                    "confidence": {"mode": "off"},
                }
            ),
            {"extraction.model": LARGE},
        )
        service = ExtractionService(config=config)
        service._class_schema = {
            "type": "object",
            "properties": {"vendor": {"type": "string"}},
        }
        service._class_label = "invoice"
        client = _stub_client(json.dumps({"vendor": "ACME"}))

        with patch("idp_common.bedrock.invoke_model", client.invoke_model):
            result = service._invoke_extraction_model(
                [{"text": "page"}],
                "sys",
                SectionInfo(
                    class_label="invoice",
                    sorted_page_ids=["1"],
                    page_indices=[0],
                    output_bucket="b",
                    output_key="k",
                    output_uri="s3://b/k",
                    start_page=1,
                    end_page=1,
                ),
            )

        metered = f"Extraction/bedrock/{metering_model_id(LARGE)}"
        assert list(result.metering) == [metered]
        assert result.metering[metered]["inputTokens"] == 40
        assert result.metering[metered]["outputTokens"] == 6
        assert _models_called(client) == [LARGE]

    def test_the_documents_usage_keeps_both_runs_by_model(self):
        """The queue processor moves the first run's usage into the baseline."""
        from idp_common.summarization.service import SummarizationService
        from idp_common.utils.metering import cumulative_metering

        config = apply_overrides(
            IDPConfig(
                summarization={
                    "model": SMALL,
                    "system_prompt": "Summarize.",
                    "task_prompt": "{DOCUMENT_TEXT}",
                }
            ),
            {"summarization.model": LARGE},
        )
        client = _stub_client(json.dumps({"summary": "A short invoice."}))
        first_run = {
            f"Summarization/bedrock/{metering_model_id(SMALL)}": {
                "inputTokens": 30,
                "outputTokens": 5,
            }
        }

        with patch("idp_common.bedrock.invoke_model", client.invoke_model):
            summary = SummarizationService(config=config).process_text("Invoice 7")

        document = _document(metering_baseline=first_run)
        document.metering = summary.metadata["metering"]
        assert set(cumulative_metering(document)) == {
            f"Summarization/bedrock/{metering_model_id(SMALL)}",
            f"Summarization/bedrock/{metering_model_id(LARGE)}",
        }
