# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""BDA-mode ProcessResults on the output of an Amazon Textract Insights job.

The fixture is a real job's output (the six-page lending package, splitter on,
five public blueprints), with images, word and line lists and token-level
geometry removed to keep it small. Textract names its folders ``custom/`` and
``extraction/`` and its segment keys ``custom_path``, ``custom_status`` and
``extraction_path``; with BDA's names hardcoded the parser found no sections and
no pages in this output, which is what these tests guard.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.config.models import IDPConfig
from idp_common.models import Document, Status
from tests.unit.lambdas._goldens import load_handler

FIXTURE = Path(__file__).parent / "fixtures" / "textract_insights_lending_job.json"
WORKING = "working-bucket"
OUTPUT = "output-bucket"
KEY = "doc.pdf"


def _load_job():
    raw = FIXTURE.read_text().replace("s3://WORKING/", f"s3://{WORKING}/")
    data = json.loads(raw)
    return data["job_id"], data["files"]


@pytest.fixture
def env():
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        for b in (WORKING, OUTPUT):
            s3.create_bucket(Bucket=b)
        job_id, files = _load_job()
        base = f"{KEY}/bda_responses/{job_id}"
        for rel, body in files.items():
            s3.put_object(Bucket=WORKING, Key=f"{base}/{rel}", Body=json.dumps(body))
        module = load_handler(
            "bda_processresults_textract_insights_index",
            "bda_processresults_function/index.py",
            extra_modules={"pypdfium2": MagicMock()},
        )
        module.s3_client = s3
        yield module, s3, f"{base}/0", files


def _document():
    return Document(
        id=KEY,
        input_bucket="input-bucket",
        input_key=KEY,
        output_bucket=OUTPUT,
        status=Status.POSTPROCESSING,
    )


@pytest.mark.unit
def test_layout_is_detected_from_the_job_metadata(env):
    module, _s3, prefix, _files = env
    layout = module.result_layout(WORKING, prefix)
    assert layout.backend == "textract-insights"
    assert layout.custom_dir == "custom"


@pytest.mark.unit
def test_sections_and_pages_are_built_from_textract_output(env):
    module, s3, prefix, _files = env
    layout = module.result_layout(WORKING, prefix)
    config = IDPConfig()
    document = module.process_bda_sections(
        WORKING, prefix, OUTPUT, KEY, _document(), 0.8, config, layout=layout
    )
    # Five segments matched a blueprint; the sixth page matched none and so has
    # no custom result, as in BDA.
    assert len(document.sections) == 5
    classes = sorted(s.classification for s in document.sections)
    assert classes == sorted(
        ["Payslip", "US-driver-license", "Bank-check", "Bank-Statement", "W2"]
    )
    for section in document.sections:
        assert len(section.page_ids) == 1
        obj = s3.get_object(
            Bucket=OUTPUT,
            Key=section.extraction_result_uri.split(f"s3://{OUTPUT}/", 1)[1],
        )
        result = json.loads(obj["Body"].read())
        assert result.get("inference_result")

    document = module.process_bda_pages(
        WORKING, prefix, OUTPUT, KEY, document, 0.8, layout=layout
    )
    assert document.num_pages == 6 or len(document.pages) == 6
    page1 = document.pages["1"]
    assert page1.classification == "Payslip"
    text = (
        s3.get_object(
            Bucket=OUTPUT, Key=page1.parsed_text_uri.split(f"s3://{OUTPUT}/", 1)[1]
        )["Body"]
        .read()
        .decode()
    )
    assert "Earnings Statement" in text


@pytest.mark.unit
def test_bda_layout_finds_nothing_in_textract_output(env):
    """The regression this change fixes: BDA's folder names see no results."""
    module, _s3, prefix, _files = env
    document = module.process_bda_sections(
        WORKING, prefix, OUTPUT, KEY, _document(), 0.8, IDPConfig()
    )
    assert document.sections == []


@pytest.mark.unit
def test_segments_are_read_with_bdas_key_names(env, monkeypatch):
    module, _s3, _prefix, files = env
    monkeypatch.setenv("DB_NAME", "")
    job_metadata = files["job_metadata.json"]
    layout = module.layout_for_job_metadata(job_metadata)
    segments = [
        layout.normalize_segment(s)
        for s in job_metadata["output_metadata"][0]["segment_metadata"]
    ]
    document, _hitl = module.process_segments(
        "input-bucket",
        OUTPUT,
        KEY,
        segments,
        0.8,
        "exec-1",
        _document(),
        None,
        IDPConfig(),
    )
    assert [s["custom_output_status"] for s in segments].count("MATCH") == 5
    assert document is not None


@pytest.mark.unit
def test_without_job_metadata_the_layout_is_read_from_the_folders(env):
    """A missing or unreadable job_metadata.json must not mean BDA's layout: that
    completed a Textract Insights document with no sections and no pages."""
    module, s3, prefix, _files = env
    parent = prefix.rsplit("/", 1)[0]
    s3.delete_object(Bucket=WORKING, Key=f"{parent}/job_metadata.json")
    assert module.result_layout(WORKING, prefix).backend == "textract-insights"
