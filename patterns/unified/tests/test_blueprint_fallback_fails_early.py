# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Blueprint-mode document with no project and no Pipeline prompts fails at once.

Such a document falls back to Pipeline mode and used to fail at classification with
"No system_prompt found", after paying for OCR (#2891). The OCR step now raises
``BlueprintProjectNotLinkedError`` before any OCR call, and the classification step
raises it for a run that reaches it without OCR. Driven through the real handlers,
with the document service, configuration and the OCR and classification services
stubbed; a call to either service is the observable failure.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.config.models import IDPConfig
from idp_common.models import Document, Page, Status
from idp_common.run_plan.mode import BlueprintProjectNotLinkedError

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[1] / "src"
# Literal paths, so test_handler_imports_are_region_free.py covers both handlers.
_LITERAL_PATH_FOR_DISCOVERY = (
    "patterns/unified/src/ocr_function/index.py",
    "patterns/unified/src/classification_function/index.py",
)
_MANAGED = Path(__file__).resolve().parents[3] / "config_library" / "managed_config"


def _load(function: str):
    handler = _SRC / function / "index.py"
    with (
        patch.dict(os.environ, {"AWS_XRAY_SDK_ENABLED": "false"}),
        patch("aws_xray_sdk.core.patch_all"),
    ):
        if str(handler.parent) not in sys.path:
            sys.path.insert(0, str(handler.parent))
        spec = importlib.util.spec_from_file_location(
            f"{function}_blueprint_fallback", handler
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@pytest.fixture(scope="module")
def ocr_module():
    return _load("ocr_function")


@pytest.fixture(scope="module")
def classification_module():
    return _load("classification_function")


def _config(name: str, **override) -> IDPConfig:
    """The profile as a host stores it: merged with its own mode's defaults, then
    any ``override`` (a Pipeline profile switched to Blueprint mode keeps the
    Pipeline prompts it was stored with)."""
    profile = yaml.safe_load((_MANAGED / name / "config.yaml").read_text())
    pattern = "pattern-1" if profile.get("use_aws_blueprints") else "pattern-2"
    merged = merge_config_with_defaults(profile, pattern)
    merged.update(override)
    return IDPConfig(**merged)


def _document(classified: bool = False) -> Document:
    doc = Document(
        id="copy/doc.pdf",
        input_key="copy/doc.pdf",
        output_bucket="out",
        status=Status.QUEUED,
        config_version="ti-copy",
    )
    doc.pages = {
        str(n): Page(page_id=str(n), classification="Payslip" if classified else None)
        for n in (1, 2)
    }
    return doc


def _run_ocr(module, doc, config):
    service = MagicMock()
    with (
        patch.object(module.Document, "load_document", return_value=doc),
        patch.object(module, "get_config", return_value=config),
        patch.object(module, "create_document_service"),
        patch.object(module.ocr, "OcrService", service),
        patch.dict(os.environ, {"AWS_REGION": "us-west-2"}),
    ):
        try:
            module._handle({"document": {}, "execution_arn": "arn"}, None)
        except BlueprintProjectNotLinkedError as error:
            return service, error
        except Exception:  # noqa: BLE001 - only reaching the service matters here
            pass
    return service, None


def _run_classification(module, doc, config):
    service = MagicMock()
    with (
        patch.object(module.Document, "load_document", return_value=doc),
        patch.object(module, "get_config", return_value=config),
        patch.object(module, "create_document_service"),
        patch.object(module.classification, "ClassificationService", service),
        patch.object(module, "metrics"),
    ):
        try:
            module._handle(
                {"OCRResult": {"document": {}}, "execution_arn": "arn"}, None
            )
        except BlueprintProjectNotLinkedError as error:
            return service, error
        except Exception:  # noqa: BLE001 - only reaching the service matters here
            pass
    return service, None


def test_ocr_refuses_before_any_ocr_call(ocr_module):
    service, error = _run_ocr(
        ocr_module, _document(), _config("lending-package-textract-insights")
    )
    service.assert_not_called()
    assert error is not None and "'ti-copy'" in str(error)
    assert "Amazon Textract Insights" in str(error)


def test_ocr_refuses_a_document_that_has_no_pages_yet(ocr_module):
    """A document reaches OCR with no pages, since OCR creates them; that is the
    ordinary case, and the one a live run showed slipping through to
    classification when only pages already present were examined."""
    doc = _document()
    doc.pages = {}
    service, error = _run_ocr(
        ocr_module, doc, _config("lending-package-textract-insights")
    )
    service.assert_not_called()
    assert error is not None


def test_ocr_runs_for_a_blueprint_profile_with_pipeline_prompts(ocr_module):
    """The control: a profile that can fall back still reaches the OCR service."""
    service, error = _run_ocr(
        ocr_module,
        _document(),
        _config("lending-package-pipeline", use_aws_blueprints=True),
    )
    assert error is None
    service.assert_called_once()


def test_ocr_runs_when_every_page_is_already_classified(ocr_module):
    service, error = _run_ocr(
        ocr_module, _document(classified=True), _config("lending-package-bda")
    )
    assert error is None
    service.assert_called_once()


def test_classification_refuses_before_the_model(classification_module):
    service, error = _run_classification(
        classification_module, _document(), _config("lending-package-bda")
    )
    service.assert_not_called()
    assert error is not None and "Bedrock Data Automation" in str(error)


def test_classification_runs_for_a_profile_that_can_fall_back(classification_module):
    service, error = _run_classification(
        classification_module,
        _document(),
        _config("lending-package-pipeline", use_aws_blueprints=True),
    )
    assert error is None
    service.assert_called_once()
