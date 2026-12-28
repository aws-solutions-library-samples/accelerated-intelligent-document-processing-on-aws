# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The harness quiesces a stack's knowledge base ingestion before deleting it.

Bedrock refuses to delete a data source while an ingestion job runs, and the stack's
schedule starts one every 30 minutes. Stopping the running jobs alone leaves a window
in which the schedule starts another before the delete reaches the data source, so
``cancel_bedrock_ingestion_jobs`` runs the SDK's ``kb_ingestion.quiesce_stack``:
schedules disabled first, then jobs stopped, listed again on every poll. Pinned here
through the harness's own function, with every AWS client faked, so nothing reaches
an account:

* the schedule is disabled before any job is stopped;
* a job the schedule starts during the wait is stopped too;
* nothing it fails at raises.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

pytestmark = pytest.mark.unit

STACK = "idp-ci-kb"
TARGET = "arn:aws:scheduler:::aws-sdk:bedrockagent:startIngestionJob"
SCHEDULE = f"{STACK}-DOCUMENTKB-S3DataSourceScheduler-1"


class _ClientError(Exception):
    def __init__(self, code: str):
        super().__init__(f"An error occurred ({code})")
        self.response = {"Error": {"Code": code}}


class FakeCfn:
    TREE = {
        STACK: [
            {
                "ResourceType": "AWS::CloudFormation::Stack",
                "PhysicalResourceId": f"{STACK}-DOCUMENTKB",
            }
        ],
        f"{STACK}-DOCUMENTKB": [
            {
                "ResourceType": "AWS::Scheduler::Schedule",
                "PhysicalResourceId": SCHEDULE,
            },
            {
                "ResourceType": "AWS::Bedrock::DataSource",
                "PhysicalResourceId": "KB1|DS1",
            },
        ],
    }

    def get_paginator(self, name: str):
        assert name == "list_stack_resources"
        tree = self.TREE

        class Paginator:
            def paginate(self, StackName: str):  # noqa: N803 - boto3 shape
                return [{"StackResourceSummaries": tree[StackName]}]

        return Paginator()


class FakeScheduler:
    def __init__(self, events: List[str]):
        self.events = events
        self.state = "ENABLED"

    def get_schedule(self, Name: str, GroupName: str):  # noqa: N803 - boto3 shape
        assert Name == SCHEDULE
        return {
            "Name": Name,
            "GroupName": GroupName,
            "ScheduleExpression": "cron(0/30 * ? * * *)",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {"Arn": TARGET, "RoleArn": "arn:aws:iam::111111111111:role/r"},
            "State": self.state,
        }

    def update_schedule(self, **kwargs: Any) -> None:
        self.state = kwargs["State"]
        self.events.append(f"schedule:{self.state}")


class FakeAgent:
    """Poll by poll, the jobs the data source lists as running: the schedule starts
    ``job-2`` while ``job-1`` is stopping."""

    def __init__(self, events: List[str]):
        self.events = events
        self.polls = [["job-1"], ["job-1", "job-2"], ["job-2"], []]

    def get_paginator(self, name: str):
        assert name == "list_ingestion_jobs"
        agent = self

        class Paginator:
            def paginate(self, knowledgeBaseId, dataSourceId, filters):  # noqa: N803
                assert (knowledgeBaseId, dataSourceId) == ("KB1", "DS1")
                if filters[0]["values"] != ["IN_PROGRESS"]:
                    return [{"ingestionJobSummaries": []}]
                jobs = agent.polls.pop(0) if len(agent.polls) > 1 else agent.polls[0]
                return [
                    {"ingestionJobSummaries": [{"ingestionJobId": j} for j in jobs]}
                ]

        return Paginator()

    def stop_ingestion_job(self, knowledgeBaseId, dataSourceId, ingestionJobId):  # noqa: N803
        self.events.append(f"stop:{ingestionJobId}")


def _clients(events: List[str]) -> Dict[str, Any]:
    return {
        "cloudformation": FakeCfn(),
        "scheduler": FakeScheduler(events),
        "bedrock-agent": FakeAgent(events),
    }


def test_the_schedule_is_disabled_first_and_a_job_it_starts_is_stopped(
    cbd, monkeypatch
):
    from idp_sdk._core import kb_ingestion

    events: List[str] = []
    clients = _clients(events)
    monkeypatch.setattr(cbd.boto3, "client", lambda service, **kw: clients[service])
    monkeypatch.setattr(kb_ingestion.time, "sleep", lambda _s: None)

    cbd.cancel_bedrock_ingestion_jobs(STACK)
    assert events == ["schedule:DISABLED", "stop:job-1", "stop:job-2"]


def test_it_never_raises(cbd, monkeypatch, capsys):
    def _no_client(*_a, **_k):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(cbd.boto3, "client", _no_client)
    cbd.cancel_bedrock_ingestion_jobs(STACK)
    assert "not quiesced: no credentials" in capsys.readouterr().out


def test_what_it_could_not_do_is_printed(cbd, monkeypatch, capsys):
    class Denied:
        def get_paginator(self, name):
            raise _ClientError("AccessDenied")

    monkeypatch.setattr(cbd.boto3, "client", lambda service, **kw: Denied())
    cbd.cancel_bedrock_ingestion_jobs(STACK)
    assert "knowledge base resources" in capsys.readouterr().out
