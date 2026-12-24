# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every knowledge base ingestion schedule is deleted before its jobs are drained.

Bedrock refuses to delete a data source while an ingestion job runs. The custom
resource that starts a data source's first job stops the running jobs on its Delete,
and the data source, which that resource names, is deleted after it. A schedule that
starts ingestion jobs must therefore be deleted *before* that Delete is sent, or it
can start a job after the drain: measured on a Terraform delete, the drain found no
job, the schedule fired three minutes later, and ``DeleteDataSource`` was refused.

CloudFormation and Terraform (whose module the translator derives from these
templates, ``DependsOn`` becoming ``depends_on``) both delete a resource before what
it depends on, so the schedule has to depend on the custom resource, not the other way
round.
"""

from __future__ import annotations

import json
import subprocess

import pytest
from gate_premises import REPO_ROOT, load_template

INGESTION_TARGET = ":bedrockagent:startIngestionJob"


def _templates() -> list[str]:
    """The templates (``scripts/discover_templates.sh cfn``, as ``cfn-lint`` sees
    them) that start ingestion jobs."""
    out = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out, "template discovery returned nothing"
    return sorted(
        p
        for p in out
        if INGESTION_TARGET in (REPO_ROOT / p).read_text(encoding="utf-8")
    )


def _depends_on(res: dict) -> list[str]:
    dep = res.get("DependsOn") or []
    return [dep] if isinstance(dep, str) else list(dep)


def _data_source_of(value: object) -> str | None:
    """The logical id of the data source a ``DataSourceId`` reference names."""
    text = json.dumps(value)
    for token in text.replace("${", " ").replace("}", " ").replace('"', " ").split():
        if token.endswith(".DataSourceId"):
            return token.split(".", 1)[0]
    return None


def _pairs(rel: str) -> list[tuple[str, str]]:
    """``(schedule, custom resource)`` for each ingestion schedule, paired by the
    data source both name."""
    resources = load_template(rel).get("Resources") or {}
    drains: dict[str, str] = {}
    for lid, res in resources.items():
        if res.get("Type", "").startswith(("Custom::", "AWS::CloudFormation::Custom")):
            source = _data_source_of((res.get("Properties") or {}).get("dataSourceId"))
            if source:
                drains[source] = lid
    pairs = []
    for lid, res in resources.items():
        if res.get("Type") != "AWS::Scheduler::Schedule":
            continue
        target = (res.get("Properties") or {}).get("Target") or {}
        if INGESTION_TARGET not in json.dumps(target.get("Arn")):
            continue
        source = _data_source_of(target.get("Input"))
        assert source in drains, (
            f"{rel}: {lid} starts ingestion jobs on {source}, and no custom "
            "resource drains that data source's jobs before it is deleted"
        )
        pairs.append((lid, drains[source]))
    return pairs


def test_ingestion_templates_are_found():
    assert "nested/bedrockkb/template.yaml" in _templates()


@pytest.mark.parametrize("rel", _templates())
def test_each_schedule_is_deleted_before_its_drain(rel):
    resources = load_template(rel)["Resources"]
    pairs = _pairs(rel)
    assert pairs, f"{rel}: no ingestion schedule found"
    for schedule, drain in pairs:
        assert drain in _depends_on(resources[schedule]), (
            f"{rel}: {schedule} must DependsOn {drain}, so that a delete removes "
            f"the schedule before {drain} stops the running jobs"
        )
        assert schedule not in _depends_on(resources[drain]), (
            f"{rel}: {drain} DependsOn {schedule}, so a delete drains the jobs "
            "while the schedule can still start one"
        )
