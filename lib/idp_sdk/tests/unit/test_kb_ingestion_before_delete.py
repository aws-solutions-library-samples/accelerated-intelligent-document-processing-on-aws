# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Both delete paths quiesce knowledge base ingestion before anything is deleted.

Bedrock refuses ``DeleteDataSource`` while an ingestion job runs, and the deployment's
schedule starts one every 30 minutes. A Terraform delete failed exactly so: the
module's drain found no job, the schedule (deleted after the drain) then started one,
and the data source's delete was refused. ``kb_ingestion.quiesce`` disables the
schedules first and then stops the running jobs, listing them again on every poll.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

import pytest

from idp_sdk._core import kb_ingestion

pytestmark = pytest.mark.unit

TARGET = "arn:aws:scheduler:::aws-sdk:bedrockagent:startIngestionJob"


class _ClientError(Exception):
    def __init__(self, code: str):
        super().__init__(f"An error occurred ({code})")
        self.response = {"Error": {"Code": code}}


class FakeScheduler:
    def __init__(self, schedules: Dict[str, Dict[str, Any]]):
        self.schedules = schedules
        self.updates: List[Dict[str, Any]] = []

    def get_schedule(self, Name: str, GroupName: str):  # noqa: N803
        if Name not in self.schedules:
            raise _ClientError("ResourceNotFoundException")
        return dict(self.schedules[Name], Name=Name, GroupName=GroupName)

    def update_schedule(self, **kwargs):
        self.updates.append(kwargs)
        self.schedules[kwargs["Name"]]["State"] = kwargs["State"]


def _schedule(state: str = "ENABLED", arn: str = TARGET) -> Dict[str, Any]:
    return {
        "Arn": "arn:aws:scheduler:us-west-2:111111111111:schedule/default/x",
        "ScheduleExpression": "cron(0/30 * ? * * *)",
        "ScheduleExpressionTimezone": "UTC",
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "Target": {"Arn": arn, "RoleArn": "arn:aws:iam::111111111111:role/r"},
        "Description": "d",
        "ActionAfterCompletion": "NONE",
        "State": state,
    }


class FakeAgent:
    """``running`` holds, per poll, the jobs a data source lists as running."""

    def __init__(self, running: Dict[Tuple[str, str], List[List[str]]]):
        self.running = {k: list(v) for k, v in running.items()}
        self.stops: List[str] = []
        self.polls = 0

    def get_paginator(self, name: str):
        assert name == "list_ingestion_jobs"
        agent = self

        class Paginator:
            def paginate(self, knowledgeBaseId, dataSourceId, filters):  # noqa: N803
                key = (knowledgeBaseId, dataSourceId)
                if key not in agent.running:
                    raise _ClientError("ResourceNotFoundException")
                # Report the poll's jobs once, under IN_PROGRESS.
                if filters[0]["values"] != ["IN_PROGRESS"]:
                    return [{"ingestionJobSummaries": []}]
                agent.polls += 1
                seq = agent.running[key]
                jobs = seq.pop(0) if len(seq) > 1 else seq[0]
                return [
                    {"ingestionJobSummaries": [{"ingestionJobId": j} for j in jobs]}
                ]

        return Paginator()

    def stop_ingestion_job(self, knowledgeBaseId, dataSourceId, ingestionJobId):  # noqa: N803
        self.stops.append(ingestionJobId)


def _no_sleep(_seconds: float) -> None:
    pass


def test_a_job_started_during_the_wait_is_stopped_too():
    """The measured failure: the first look finds one job, a schedule starts
    another while the first is stopping, and only a re-list catches it."""
    agent = FakeAgent({("KB", "DS"): [["job-1"], ["job-1", "job-2"], ["job-2"], []]})
    findings = kb_ingestion.stop_jobs(agent, [("KB", "DS")], sleep=_no_sleep)
    assert findings == []
    assert agent.stops == ["job-1", "job-2"]


def test_no_running_job_needs_no_stop_and_no_wait():
    slept: List[float] = []
    agent = FakeAgent({("KB", "DS"): [[]]})
    assert kb_ingestion.stop_jobs(agent, [("KB", "DS")], sleep=slept.append) == []
    assert agent.stops == [] and slept == []


def test_a_data_source_that_is_gone_is_done():
    agent = FakeAgent({})
    assert kb_ingestion.stop_jobs(agent, [("KB", "DS")], sleep=_no_sleep) == []


def test_the_wait_is_bounded_and_reported():
    agent = FakeAgent({("KB", "DS"): [["job-1"]]})
    now = iter([0.0, 0.0, 5.0, 2000.0])
    findings = kb_ingestion.stop_jobs(
        agent,
        [("KB", "DS")],
        wait_seconds=900,
        sleep=_no_sleep,
        clock=lambda: next(now),
    )
    assert findings == ["ingestion jobs still running after 900s: KB/DS (job-1)"]
    assert agent.stops == ["job-1"]


def test_only_enabled_ingestion_schedules_are_disabled():
    scheduler = FakeScheduler(
        {
            "ingest": _schedule(),
            "off": _schedule(state="DISABLED"),
            "other": _schedule(arn="arn:aws:scheduler:::aws-sdk:glue:startCrawler"),
        }
    )
    findings = kb_ingestion.disable_schedules(
        scheduler,
        [
            ("default", "ingest"),
            ("default", "off"),
            ("default", "other"),
            ("g", "gone"),
        ],
    )
    assert findings == []
    assert len(scheduler.updates) == 1
    update = scheduler.updates[0]
    assert update["State"] == "DISABLED"
    # Everything UpdateSchedule would otherwise reset is sent back unchanged.
    for key in ("ScheduleExpression", "FlexibleTimeWindow", "Target", "Description"):
        assert update[key] == _schedule()[key]
    assert update["Name"] == "ingest" and update["GroupName"] == "default"
    assert "Arn" not in update


def test_schedules_are_disabled_before_jobs_are_stopped():
    events: List[str] = []

    class Scheduler(FakeScheduler):
        def update_schedule(self, **kwargs):
            events.append("disable")
            super().update_schedule(**kwargs)

    class Agent(FakeAgent):
        def stop_ingestion_job(self, **kwargs):
            events.append("stop")
            super().stop_ingestion_job(**kwargs)

    targets = kb_ingestion.Targets([("default", "ingest")], [("KB", "DS")])
    agent = Agent({("KB", "DS"): [["job-1"], []]})
    findings = kb_ingestion.quiesce(
        Scheduler({"ingest": _schedule()}), agent, targets, sleep=_no_sleep
    )
    assert findings == []
    assert events == ["disable", "stop"]


def test_quiesce_never_raises():
    class Broken:
        def get_schedule(self, **kwargs):
            raise RuntimeError("boom")

        def get_paginator(self, name):
            raise RuntimeError("boom")

    targets = kb_ingestion.Targets([("default", "s")], [("KB", "DS")])
    now = iter([0.0, 0.0, 2000.0])
    findings = kb_ingestion.quiesce(
        Broken(), Broken(), targets, sleep=_no_sleep, clock=lambda: next(now)
    )
    # The schedule, then the data source waited for to the deadline, then why.
    assert len(findings) == 3


def test_a_refused_read_is_reported_without_waiting():
    slept: List[float] = []

    class Agent(FakeAgent):
        def get_paginator(self, name):
            raise _ClientError("AccessDeniedException")

    findings = kb_ingestion.stop_jobs(Agent({}), [("KB", "DS")], sleep=slept.append)
    assert len(findings) == 1 and "not read" in findings[0]
    assert slept == []


STATE = {
    "values": {
        "root_module": {
            "child_modules": [
                {
                    "address": "module.idp.module.documentkb[0]",
                    "resources": [
                        {
                            "address": "x.aws_scheduler_schedule.s3",
                            "mode": "managed",
                            "type": "aws_scheduler_schedule",
                            "values": {
                                "name": "tf-S3DataSourceScheduler-1",
                                "group_name": "default",
                                "target": [{"arn": TARGET}],
                            },
                        },
                        {
                            "address": "x.aws_scheduler_schedule.other",
                            "mode": "managed",
                            "type": "aws_scheduler_schedule",
                            "values": {
                                "name": "not-ingestion",
                                "group_name": "default",
                                "target": [{"arn": "arn:aws:lambda:x"}],
                            },
                        },
                        {
                            "address": "x.aws_bedrockagent_data_source.s3[0]",
                            "mode": "managed",
                            "type": "aws_bedrockagent_data_source",
                            "values": {
                                "id": "DS1,KB1",
                                "knowledge_base_id": "KB1",
                                "data_source_id": "DS1",
                            },
                        },
                    ],
                }
            ]
        }
    }
}


def test_state_targets_reads_the_ingestion_schedules_and_data_sources():
    from idp_sdk._core.terraform_deploy import _state_resources

    targets = kb_ingestion.state_targets(_state_resources(STATE))
    assert targets.schedules == [("default", "tf-S3DataSourceScheduler-1")]
    assert targets.data_sources == [("KB1", "DS1")]


def test_state_targets_reads_the_awscc_types_of_modules_up_to_0_6_18():
    """A deployment still on a module that created both through awscc is deleted
    from that state, where the template's order fix is absent."""
    resources = [
        {
            "type": "awscc_scheduler_schedule",
            "values": {
                "name": "old-S3DataSourceScheduler-1",
                "group_name": "default",
                "target": {"arn": TARGET},
            },
        },
        {
            "type": "awscc_bedrock_data_source",
            "values": {"knowledge_base_id": "KB0", "data_source_id": "DS0"},
        },
    ]
    targets = kb_ingestion.state_targets(resources)
    assert targets.schedules == [("default", "old-S3DataSourceScheduler-1")]
    assert targets.data_sources == [("KB0", "DS0")]


class FakeCfn:
    def __init__(self, tree: Dict[str, List[Dict[str, str]]]):
        self.tree = tree

    def get_paginator(self, name: str):
        tree = self.tree

        class Paginator:
            def paginate(self, StackName: str):  # noqa: N803
                if StackName not in tree:
                    raise _ClientError("ValidationError")
                return [{"StackResourceSummaries": tree[StackName]}]

        return Paginator()


TREE = {
    "S1": [
        {
            "ResourceType": "AWS::CloudFormation::Stack",
            "PhysicalResourceId": "S1-KB",
        },
        {"ResourceType": "AWS::CloudFormation::Stack", "PhysicalResourceId": "S1-X"},
    ],
    "S1-KB": [
        {
            "ResourceType": "AWS::Scheduler::Schedule",
            "PhysicalResourceId": "S1-KB-S3DataSourceScheduler-1",
        },
        {"ResourceType": "AWS::Bedrock::DataSource", "PhysicalResourceId": "KB1|DS1"},
        {
            "ResourceType": "AWS::Bedrock::DataSource",
            "PhysicalResourceId": "KB1|DS0",
            "ResourceStatus": "DELETE_COMPLETE",
        },
    ],
}


def test_stack_targets_walks_nested_stacks_and_reports_unread_ones():
    findings: List[str] = []
    targets = kb_ingestion.stack_targets(FakeCfn(TREE), "S1", findings)
    assert targets.schedules == [("default", "S1-KB-S3DataSourceScheduler-1")]
    assert targets.data_sources == [("KB1", "DS1")]
    assert len(findings) == 1 and "S1-X" in findings[0]


def test_delete_stack_quiesces_ingestion_before_the_delete_call(monkeypatch):
    """Through the real ``delete_stack``: the schedule is disabled and the job stopped
    before ``DeleteStack`` is sent."""
    from idp_sdk._core import glue_crawlers
    from idp_sdk._core import stack as stack_mod

    events: List[str] = []
    scheduler = FakeScheduler({"S1-KB-S3DataSourceScheduler-1": _schedule()})
    agent = FakeAgent({("KB1", "DS1"): [["job-1"], []]})

    class Cfn(FakeCfn):
        def describe_stacks(self, StackName: str):  # noqa: N803
            return {"Stacks": [{"StackId": "arn:S1"}]}

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            state = scheduler.schedules["S1-KB-S3DataSourceScheduler-1"]["State"]
            events.append(f"delete:{state}:{agent.stops}")

    deployer = stack_mod.StackDeployer.__new__(stack_mod.StackDeployer)
    deployer.region = "us-west-2"
    deployer.cfn = Cfn(TREE)
    monkeypatch.setattr(deployer, "_stack_exists", lambda *a, **k: True)
    monkeypatch.setattr(deployer, "_get_stack_buckets", lambda name: [])
    monkeypatch.setattr(glue_crawlers, "stop_stack_crawlers", lambda *a, **k: [])
    clients = {"scheduler": scheduler, "bedrock-agent": agent, "glue": object()}
    monkeypatch.setattr(stack_mod.boto3, "client", lambda s, **kw: clients[s])
    monkeypatch.setattr(kb_ingestion.time, "sleep", _no_sleep)

    deployer.delete_stack("S1", wait=False)
    assert events == ["delete:DISABLED:['job-1']"]


def test_delete_terraform_quiesces_ingestion_before_destroy(monkeypatch, tmp_path):
    """Through the real ``delete_terraform``: quiesced from the state before any
    bucket is emptied and before ``terraform destroy`` runs."""
    import boto3

    from idp_sdk import IDPClient
    from idp_sdk._core import terraform_deploy as tf
    from idp_sdk._core.stack import StackDeployer

    (tmp_path / "main.tf").write_text("# Managed by idp-cli\n")
    events: List[str] = []
    scheduler = FakeScheduler({"tf-S3DataSourceScheduler-1": _schedule()})
    agent = FakeAgent({("KB1", "DS1"): [["job-1"], []]})

    class Runner:
        def __init__(self, binary, directory):
            pass

        def init(self):
            events.append("init")

        def show_state(self):
            return STATE

        def state_list(self):
            return []

        def state_rm(self, addresses):
            events.append("state rm")

        def destroy(self):
            state = scheduler.schedules["tf-S3DataSourceScheduler-1"]["State"]
            events.append(f"destroy:{state}:{agent.stops}")

    monkeypatch.setattr(tf, "TerraformRunner", Runner)
    monkeypatch.setattr(tf, "verify_state_backend", lambda *a: None)
    monkeypatch.setattr(tf, "check_local_module_present", lambda d: None)
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda d: {})
    monkeypatch.setattr(tf, "state_buckets", lambda *a, **k: [{"bucket_name": "b"}])
    monkeypatch.setattr(
        StackDeployer,
        "_empty_buckets",
        lambda self, info: events.append(f"empty:{agent.stops}"),
    )
    clients = {"scheduler": scheduler, "bedrock-agent": agent}
    monkeypatch.setattr(boto3, "client", lambda s, **kw: clients.get(s, object()))
    monkeypatch.setattr(kb_ingestion.time, "sleep", _no_sleep)

    IDPClient(stack_name="tfidp", region="us-west-2").stack.delete_terraform(
        terraform_dir=str(tmp_path)
    )
    assert events == [
        "init",
        "empty:['job-1']",
        "state rm",
        "destroy:DISABLED:['job-1']",
    ]


def test_delete_terraform_goes_ahead_when_ingestion_cannot_be_read(
    monkeypatch, tmp_path
):
    import boto3

    from idp_sdk import IDPClient
    from idp_sdk._core import terraform_deploy as tf

    (tmp_path / "main.tf").write_text("# Managed by idp-cli\n")
    destroyed: List[bool] = []

    class Runner:
        def __init__(self, binary, directory):
            pass

        def init(self):
            pass

        def show_state(self):
            return STATE

        def state_list(self):
            return []

        def state_rm(self, addresses):
            pass

        def destroy(self):
            destroyed.append(True)

    class Denied:
        def __getattr__(self, name):
            def call(*a, **k):
                raise _ClientError("AccessDeniedException")

            return call

    monkeypatch.setattr(tf, "TerraformRunner", Runner)
    monkeypatch.setattr(tf, "verify_state_backend", lambda *a: None)
    monkeypatch.setattr(tf, "check_local_module_present", lambda d: None)
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda d: {})
    monkeypatch.setattr(tf, "state_buckets", lambda *a, **k: [])
    monkeypatch.setattr(boto3, "client", lambda s, **kw: Denied())

    IDPClient(stack_name="tfidp", region="us-west-2").stack.delete_terraform(
        terraform_dir=str(tmp_path)
    )
    assert destroyed == [True]


class _UnknownService(Exception):
    pass


def _client_without_ingestion_services(clients):
    """``boto3.client`` of a botocore that predates the two services."""

    def client(service, **kw):
        if service in ("scheduler", "bedrock-agent"):
            raise _UnknownService(f"Unknown service: '{service}'")
        return clients.get(service, object())

    return client


def test_delete_stack_goes_ahead_when_the_clients_cannot_be_built(monkeypatch):
    from idp_sdk._core import glue_crawlers
    from idp_sdk._core import stack as stack_mod

    deleted: List[str] = []

    class Cfn(FakeCfn):
        def describe_stacks(self, StackName: str):  # noqa: N803
            return {"Stacks": [{"StackId": "arn:S1"}]}

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            deleted.append(StackName)

    deployer = stack_mod.StackDeployer.__new__(stack_mod.StackDeployer)
    deployer.region = "us-west-2"
    deployer.cfn = Cfn(TREE)
    monkeypatch.setattr(deployer, "_stack_exists", lambda *a, **k: True)
    monkeypatch.setattr(deployer, "_get_stack_buckets", lambda name: [])
    monkeypatch.setattr(glue_crawlers, "stop_stack_crawlers", lambda *a, **k: [])
    monkeypatch.setattr(
        stack_mod.boto3, "client", _client_without_ingestion_services({})
    )

    deployer.delete_stack("S1", wait=False)
    assert deleted == ["S1"]


def test_delete_terraform_goes_ahead_when_the_clients_cannot_be_built(
    monkeypatch, tmp_path
):
    import boto3

    from idp_sdk import IDPClient
    from idp_sdk._core import terraform_deploy as tf

    (tmp_path / "main.tf").write_text("# Managed by idp-cli\n")
    destroyed: List[bool] = []

    class Runner:
        def __init__(self, binary, directory):
            pass

        def init(self):
            pass

        def show_state(self):
            return STATE

        def state_list(self):
            return []

        def state_rm(self, addresses):
            pass

        def destroy(self):
            destroyed.append(True)

    monkeypatch.setattr(tf, "TerraformRunner", Runner)
    monkeypatch.setattr(tf, "verify_state_backend", lambda *a: None)
    monkeypatch.setattr(tf, "check_local_module_present", lambda d: None)
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda d: {})
    monkeypatch.setattr(tf, "state_buckets", lambda *a, **k: [])
    monkeypatch.setattr(boto3, "client", _client_without_ingestion_services({}))

    IDPClient(stack_name="tfidp", region="us-west-2").stack.delete_terraform(
        terraform_dir=str(tmp_path)
    )
    assert destroyed == [True]


def test_a_failed_read_keeps_the_data_source_waited_for():
    """A throttled ListIngestionJobs says nothing about the jobs: the data source
    stays in the wait, and a throttled stop is asked again."""
    calls = {"list": 0, "stop": 0}

    class Agent(FakeAgent):
        def get_paginator(self, name):
            calls["list"] += 1
            if calls["list"] in (2, 3, 4):  # the second poll's three status reads
                raise _ClientError("ThrottlingException")
            return super().get_paginator(name)

        def stop_ingestion_job(self, **kwargs):
            calls["stop"] += 1
            if calls["stop"] == 1:
                raise _ClientError("ThrottlingException")
            super().stop_ingestion_job(**kwargs)

    agent = Agent({("KB", "DS"): [["job-1"], ["job-1"], []]})
    findings = kb_ingestion.stop_jobs(agent, [("KB", "DS")], sleep=_no_sleep)
    assert findings == []
    assert agent.stops == ["job-1"]
    assert agent.running[("KB", "DS")] == [[]]


def test_a_data_source_never_read_is_reported_at_the_deadline():
    class Agent(FakeAgent):
        def get_paginator(self, name):
            raise _ClientError("ThrottlingException")

    now = iter([0.0, 0.0, 2000.0])
    findings = kb_ingestion.stop_jobs(
        Agent({}), [("KB", "DS")], sleep=_no_sleep, clock=lambda: next(now)
    )
    assert findings[0] == "ingestion jobs still running after 900s: KB/DS (unread)"
    assert findings[1].startswith("ingestion jobs of KB/DS not read:")


def test_a_refused_disable_is_reported():
    class Scheduler(FakeScheduler):
        def update_schedule(self, **kwargs):
            raise _ClientError("AccessDeniedException")

    findings = kb_ingestion.disable_schedules(
        Scheduler({"ingest": _schedule()}), [("default", "ingest")]
    )
    assert len(findings) == 1 and "not disabled" in findings[0]


def test_data_sources_in_state_are_read_from_managed_resources_only():
    resources = [
        {
            "mode": "data",
            "type": "aws_bedrockagent_data_source",
            "values": {"knowledge_base_id": "KB", "data_source_id": "DS"},
        }
    ]
    assert kb_ingestion.state_targets(resources).data_sources == []


def test_quiesce_reports_an_unexpected_failure():
    class Odd:
        schedules = property(lambda self: 1 / 0)
        data_sources: List[Tuple[str, str]] = []

    findings = kb_ingestion.quiesce(object(), object(), Odd())  # type: ignore[arg-type]
    assert findings and "not quiesced" in findings[0]


def test_quiesce_stack_goes_ahead_when_the_stack_cannot_be_listed():
    class Cfn:
        def get_paginator(self, name):
            raise _ClientError("AccessDenied")

    findings = kb_ingestion.quiesce_stack(Cfn(), object(), object(), "S1")
    assert len(findings) == 1 and "not read" in findings[0]
