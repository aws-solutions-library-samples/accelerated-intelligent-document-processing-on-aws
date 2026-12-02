# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The attribute fail-open metrics (#1851) are alarmed, graphed and published by
both intake paths.

Each of these reads fails open: the document is processed, routed as if no
attribute mapping existed or left out of attribute lookups, and nothing on the
document says so. So each metric needs an alarm on the first occurrence and a
dashboard line, the way ``AttributeMappingLookupFailedAlarm`` was added, and each
must be published by the queue sender (upload ingest) and by the reprocess service
(a run from the beginning), or the alarm covers one entry point of two.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "template.yaml"
EMITTERS = (
    REPO_ROOT / "src/lambda/queue_sender/index.py",
    REPO_ROOT / "lib/idp_common_pkg/idp_common/run_plan/reprocess.py",
)

#: metric name -> the alarm that watches it.
ALARMED = {
    "AttributeMappingLookupFailed": "AttributeMappingLookupFailedAlarm",
    "AttributeIndexSettingsLookupFailed": "AttributeIndexSettingsLookupFailedAlarm",
    "AttributeLookupSyncFailed": "AttributeLookupSyncFailedAlarm",
}
#: Graphed and published by both paths, but not a fault, so not alarmed.
GRAPHED_ONLY = ("AttributeMappingApplied",)

pytestmark = pytest.mark.unit


def _resource_body(text: str, logical_id: str) -> str:
    match = re.search(
        rf"^  {logical_id}:\n((?:    .*\n|\n)+)", text, flags=re.MULTILINE
    )
    assert match, f"template.yaml declares no {logical_id}"
    return match.group(1)


@pytest.mark.parametrize("metric", sorted(ALARMED))
def test_the_metric_is_alarmed_on_the_first_occurrence(metric: str) -> None:
    body = _resource_body(TEMPLATE.read_text(encoding="utf-8"), ALARMED[metric])
    assert "Type: AWS::CloudWatch::Alarm" in body
    assert f"MetricName: {metric}\n" in body
    assert "Namespace: !Ref AWS::StackName" in body
    assert "Threshold: 0\n" in body
    assert "ComparisonOperator: GreaterThanThreshold" in body
    assert "TreatMissingData: notBreaching" in body
    assert "- !Ref AlertsTopic" in body
    assert "Condition:" not in body


@pytest.mark.parametrize("metric", sorted(ALARMED) + list(GRAPHED_ONLY))
def test_the_metric_is_graphed_on_the_dashboard(metric: str) -> None:
    assert f'"{metric}",' in TEMPLATE.read_text(encoding="utf-8")


@pytest.mark.parametrize("emitter", EMITTERS, ids=lambda p: p.name)
@pytest.mark.parametrize("metric", sorted(ALARMED) + list(GRAPHED_ONLY))
def test_both_intake_paths_publish_the_metric(metric: str, emitter: Path) -> None:
    assert re.search(rf'_emit\(\s*"{metric}"', emitter.read_text(encoding="utf-8")), (
        f"{emitter.relative_to(REPO_ROOT)} never publishes {metric}"
    )
