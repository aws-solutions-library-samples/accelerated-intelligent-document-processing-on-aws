# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``delete_stack`` stops the stack's running Glue crawlers before deleting it.

CloudFormation cannot delete a running ``AWS::Glue::Crawler``, and the stack's
``DocumentSectionsCrawler`` runs daily, so a delete overlapping a crawl failed
(#2774). The stop is fail-safe: whatever it cannot do is reported, and the delete
is attempted regardless.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from idp_sdk._core import glue_crawlers
from idp_sdk._core.glue_crawlers import stack_crawlers, stop_crawlers

pytestmark = pytest.mark.unit


class _ClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeGlue:
    """A crawler that takes ``polls_to_stop`` reads to go from STOPPING to READY."""

    def __init__(self, states: Dict[str, str], polls_to_stop: int = 1):
        self.states = dict(states)
        self.polls_to_stop = polls_to_stop
        self.stops: List[str] = []
        self.calls: List[str] = []
        self._reads: Dict[str, int] = {}

    def get_crawler(self, Name: str) -> Dict[str, Any]:  # noqa: N803 - boto3 shape
        self.calls.append(f"get:{Name}")
        if Name not in self.states:
            raise _ClientError("EntityNotFoundException")
        if self.states[Name] == "STOPPING":
            self._reads[Name] = self._reads.get(Name, 0) + 1
            if self._reads[Name] > self.polls_to_stop:
                self.states[Name] = "READY"
        return {"Crawler": {"Name": Name, "State": self.states[Name]}}

    def stop_crawler(self, Name: str) -> None:  # noqa: N803 - boto3 shape
        self.calls.append(f"stop:{Name}")
        self.stops.append(Name)
        self.states[Name] = "STOPPING"


class FakePaginator:
    def __init__(self, tree: Dict[str, List[Dict[str, str]]]):
        self.tree = tree

    def paginate(self, StackName: str):  # noqa: N803 - boto3 shape
        yield {"StackResourceSummaries": self.tree.get(StackName, [])}


class FakeCfn:
    def __init__(self, tree: Dict[str, List[Dict[str, str]]]):
        self.tree = tree
        self.calls: List[str] = []

    def get_paginator(self, name: str) -> FakePaginator:
        assert name == "list_stack_resources"
        return FakePaginator(self.tree)


TREE = {
    "S1": [
        {"ResourceType": "AWS::S3::Bucket", "PhysicalResourceId": "b1"},
        {
            "ResourceType": "AWS::CloudFormation::Stack",
            "PhysicalResourceId": "arn:nested",
        },
        {"ResourceType": "AWS::Glue::Crawler", "PhysicalResourceId": "S1-crawler"},
    ],
    "arn:nested": [
        {"ResourceType": "AWS::Glue::Crawler", "PhysicalResourceId": "nested-crawler"},
        {"ResourceType": "AWS::Glue::Crawler", "PhysicalResourceId": ""},
    ],
}


def _no_sleep(_seconds: float) -> None:
    return None


def test_crawlers_are_found_in_the_stack_and_its_nested_stacks():
    assert stack_crawlers(FakeCfn(TREE), "S1") == ["S1-crawler", "nested-crawler"]


def test_a_running_crawler_is_stopped_and_waited_for():
    glue = FakeGlue({"S1-crawler": "RUNNING", "nested-crawler": "READY"})
    findings = stop_crawlers(glue, ["S1-crawler", "nested-crawler"], sleep=_no_sleep)
    assert findings == []
    assert glue.stops == ["S1-crawler"]
    assert glue.states["S1-crawler"] == "READY"


def test_a_missing_or_idle_crawler_needs_nothing():
    glue = FakeGlue({"idle": "READY"})
    assert stop_crawlers(glue, ["idle", "gone"], sleep=_no_sleep) == []
    assert glue.stops == []


def test_a_crawler_already_stopping_is_waited_for_without_a_stop_call():
    glue = FakeGlue({"c": "STOPPING"}, polls_to_stop=2)
    assert stop_crawlers(glue, ["c"], sleep=_no_sleep) == []
    assert glue.stops == []
    assert glue.states["c"] == "READY"


def test_the_wait_is_bounded_and_reported():
    glue = FakeGlue({"c": "RUNNING"}, polls_to_stop=10**6)
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    findings = stop_crawlers(
        glue, ["c"], wait_seconds=30, poll_seconds=10, sleep=sleep, clock=lambda: now[0]
    )
    assert len(findings) == 1 and "not READY after 30s" in findings[0]
    assert now[0] <= 40


def test_a_refused_stop_is_reported_not_raised():
    class Denied(FakeGlue):
        def stop_crawler(self, Name: str) -> None:  # noqa: N803
            raise _ClientError("AccessDeniedException")

    findings = stop_crawlers(Denied({"c": "RUNNING"}), ["c"], sleep=_no_sleep)
    assert len(findings) == 1 and "AccessDeniedException" in findings[0]


def test_an_answer_that_carries_its_code_only_in_the_message_is_read():
    """The CLI adapter's errors carry the code only in their message; a crawler that
    finished between the read and the stop is still nothing to report."""

    class Finished(FakeGlue):
        def stop_crawler(self, Name: str) -> None:  # noqa: N803
            self.states[Name] = "READY"
            raise RuntimeError("An error occurred (CrawlerNotRunningException)")

    assert stop_crawlers(Finished({"c": "RUNNING"}), ["c"], sleep=_no_sleep) == []


def test_a_crawler_reported_without_a_state_is_not_waited_for():
    class NoState(FakeGlue):
        def get_crawler(self, Name: str):  # noqa: N803
            return {"Crawler": {"Name": Name}}

    slept = []
    assert stop_crawlers(NoState({}), ["c"], sleep=slept.append) == []
    assert slept == []


def test_a_failed_state_read_keeps_the_crawler_waited_for():
    """A throttled read during the wait says nothing about the crawler: it is read
    again on the next poll rather than dropped, and the wait still ends READY."""

    class Throttled(FakeGlue):
        reads = 0

        def get_crawler(self, Name: str):  # noqa: N803
            Throttled.reads += 1
            if Throttled.reads == 2:  # the first poll of the wait
                raise _ClientError("ThrottlingException")
            return super().get_crawler(Name)

    glue = Throttled({"c": "RUNNING"}, polls_to_stop=1)
    assert stop_crawlers(glue, ["c"], sleep=_no_sleep) == []
    assert glue.states["c"] == "READY"
    assert Throttled.reads >= 4


def test_a_failed_first_state_read_is_retried_and_the_crawler_stopped():
    """The read that decides whether to stop a crawler can fail too: the crawler is
    read again during the wait, stopped once it reads RUNNING, and waited for to
    READY, rather than reported and left running (#2981)."""

    class FirstReadThrottled(FakeGlue):
        reads = 0

        def get_crawler(self, Name: str):  # noqa: N803
            FirstReadThrottled.reads += 1
            if FirstReadThrottled.reads == 1:
                raise _ClientError("ThrottlingException")
            return super().get_crawler(Name)

    glue = FirstReadThrottled({"c": "RUNNING"}, polls_to_stop=1)
    assert stop_crawlers(glue, ["c"], sleep=_no_sleep) == []
    assert glue.stops == ["c"]
    assert glue.states["c"] == "READY"


def test_a_crawler_never_readable_is_reported_at_the_deadline():
    """A crawler whose state cannot be read at all is waited for until the
    deadline and reported then, never stopped blind."""

    class Unreadable(FakeGlue):
        def get_crawler(self, Name: str):  # noqa: N803
            raise _ClientError("ThrottlingException")

    ticks = iter(range(0, 10_000, 100))
    glue = Unreadable({"c": "RUNNING"})
    findings = stop_crawlers(
        glue, ["c"], wait_seconds=300, sleep=_no_sleep, clock=lambda: next(ticks)
    )
    assert glue.stops == []
    assert len(findings) == 1 and "state unreadable" in findings[0]


def test_an_unreadable_nested_stack_does_not_stop_the_parents_crawler():
    from idp_sdk._core.glue_crawlers import stop_stack_crawlers

    class Broken(FakePaginator):
        def paginate(self, StackName: str):  # noqa: N803
            if StackName == "arn:nested":
                raise _ClientError("Throttling")
            yield from super().paginate(StackName)

    class Cfn(FakeCfn):
        def get_paginator(self, name: str):
            return Broken(self.tree)

    glue = FakeGlue({"S1-crawler": "RUNNING"})
    findings = stop_stack_crawlers(Cfn(TREE), glue, "S1", sleep=_no_sleep)
    assert glue.stops == ["S1-crawler"]
    assert len(findings) == 1 and "arn:nested" in findings[0]


def test_delete_stack_stops_crawlers_before_the_delete_call(monkeypatch):
    """Ordering through the real ``delete_stack``: the stop happens, and finishes,
    before ``DeleteStack`` is sent, and a failure to stop does not prevent it."""
    from idp_sdk._core import stack as stack_mod

    events: List[str] = []
    glue = FakeGlue({"S1-crawler": "RUNNING"})

    class Cfn(FakeCfn):
        def describe_stacks(self, StackName: str):  # noqa: N803
            return {"Stacks": [{"StackId": "arn:S1", "StackStatus": "CREATE_COMPLETE"}]}

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            events.append(f"delete:{StackName}:{glue.states['S1-crawler']}")

    deployer = stack_mod.StackDeployer.__new__(stack_mod.StackDeployer)
    deployer.region = "us-west-2"
    deployer.cfn = Cfn(TREE)
    monkeypatch.setattr(deployer, "_stack_exists", lambda *a, **k: True)
    monkeypatch.setattr(deployer, "_get_stack_buckets", lambda name: [])
    monkeypatch.setattr(
        stack_mod.boto3,
        "client",
        # The knowledge base quiesce (kb_ingestion) gets clients it never calls:
        # this tree has no schedule and no data source.
        lambda service, **kw: (
            {
                "glue": glue,
                "scheduler": object(),
                "bedrock-agent": object(),
            }.get(service)
            or pytest.fail(service)
        ),
    )
    monkeypatch.setattr(glue_crawlers.time, "sleep", _no_sleep)

    deployer.delete_stack("S1", wait=False)
    assert glue.stops == ["S1-crawler"]
    assert events == ["delete:S1:READY"]


def test_delete_stack_still_deletes_when_crawlers_cannot_be_read(monkeypatch):
    from idp_sdk._core import stack as stack_mod

    deleted: List[str] = []

    class Cfn:
        def get_paginator(self, name: str):
            raise _ClientError("AccessDenied")

        def describe_stacks(self, StackName: str):  # noqa: N803
            return {"Stacks": [{"StackId": "arn:S1"}]}

        def delete_stack(self, StackName: str) -> None:  # noqa: N803
            deleted.append(StackName)

    deployer = stack_mod.StackDeployer.__new__(stack_mod.StackDeployer)
    deployer.region = "us-west-2"
    deployer.cfn = Cfn()
    monkeypatch.setattr(deployer, "_stack_exists", lambda *a, **k: True)
    monkeypatch.setattr(deployer, "_get_stack_buckets", lambda name: [])
    monkeypatch.setattr(stack_mod.boto3, "client", lambda service, **kw: FakeGlue({}))

    deployer.delete_stack("S1", wait=False)
    assert deleted == ["S1"]


def test_without_a_findings_list_an_unreadable_stack_raises():
    class Cfn:
        def get_paginator(self, name: str):
            class P:
                def paginate(self, StackName: str):  # noqa: N803
                    raise _ClientError("AccessDenied")

            return P()

    with pytest.raises(_ClientError):
        stack_crawlers(Cfn(), "S1")


def test_a_permanent_first_read_failure_is_reported_without_waiting():
    """A refusal that waiting cannot change (no `glue:GetCrawler`, say) is a
    finding at once, so the delete is not held for the whole budget (#2981)."""

    class Denied(FakeGlue):
        def get_crawler(self, Name: str):  # noqa: N803
            self.calls.append(f"get:{Name}")
            raise _ClientError("AccessDeniedException")

    slept: List[float] = []
    glue = Denied({"c": "RUNNING"})
    findings = stop_crawlers(glue, ["c"], sleep=slept.append)
    assert len(findings) == 1 and "AccessDeniedException" in findings[0]
    assert glue.calls == ["get:c"]
    assert glue.stops == []
    assert slept == []


@pytest.mark.parametrize(
    ("exc", "transient"),
    [
        (_ClientError("ThrottlingException"), True),
        (_ClientError("InternalServiceException"), True),
        (_ClientError("AccessDeniedException"), False),
        (_ClientError("EntityNotFoundException"), False),
        (Exception("Read timeout on endpoint URL"), True),
        (Exception("An error occurred (ThrottlingException): slow down"), True),
        (Exception("An error occurred (AccessDeniedException): no"), False),
    ],
)
def test_which_read_failures_are_worth_waiting_on(exc, transient):
    assert glue_crawlers._read_is_transient(exc) is transient


#: A ``terraform show -json`` state holding the module's crawler, an awscc crawler
#: of a module up to 0.6.18, and a data source of the same type, which is not one.
CRAWLER_STATE = {
    "values": {
        "root_module": {
            "child_modules": [
                {
                    "resources": [
                        {
                            "address": "aws_glue_crawler.document_sections",
                            "mode": "managed",
                            "type": "aws_glue_crawler",
                            "values": {"name": "tfidp-DocumentSectionsCrawler"},
                        },
                        {
                            "address": "awscc_glue_crawler.old",
                            "mode": "managed",
                            "type": "awscc_glue_crawler",
                            "values": {"name": "tfidp-old-crawler"},
                        },
                        {
                            "address": "data.aws_glue_crawler.other",
                            "mode": "data",
                            "type": "aws_glue_crawler",
                            "values": {"name": "not-ours"},
                        },
                    ]
                }
            ]
        }
    }
}


def test_state_crawlers_reads_managed_crawlers_of_both_types():
    from idp_sdk._core.terraform_deploy import _state_resources

    assert glue_crawlers.state_crawlers(_state_resources(CRAWLER_STATE)) == [
        "tfidp-DocumentSectionsCrawler",
        "tfidp-old-crawler",
    ]


def _terraform_runner(events: List[str], glue: "FakeGlue"):
    class Runner:
        def __init__(self, binary, directory):
            pass

        def init(self):
            pass

        def show_state(self):
            return CRAWLER_STATE

        def state_list(self):
            return []

        def state_rm(self, addresses):
            pass

        def destroy(self):
            events.append(f"destroy:{glue.states['tfidp-DocumentSectionsCrawler']}")

    return Runner


def _patch_terraform(monkeypatch, runner):
    from idp_sdk._core import terraform_deploy as tf

    monkeypatch.setattr(tf, "TerraformRunner", runner)
    monkeypatch.setattr(tf, "verify_state_backend", lambda *a: None)
    monkeypatch.setattr(tf, "check_local_module_present", lambda d: None)
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda d: {})
    monkeypatch.setattr(tf, "state_buckets", lambda *a, **k: [])


def test_delete_terraform_stops_crawlers_before_destroy(monkeypatch, tmp_path):
    """Through the real ``delete_terraform``: a running crawler in the state is
    stopped, and READY, before ``terraform destroy`` runs (#2774's stop, on the
    Terraform path)."""
    import boto3

    from idp_sdk import IDPClient

    (tmp_path / "main.tf").write_text("# Managed by idp-cli\n")
    events: List[str] = []
    glue = FakeGlue({"tfidp-DocumentSectionsCrawler": "RUNNING"})
    _patch_terraform(monkeypatch, _terraform_runner(events, glue))
    # The knowledge base quiesce gets clients it never calls: the state has no
    # schedule and no data source.
    monkeypatch.setattr(
        boto3, "client", lambda s, **kw: glue if s == "glue" else object()
    )
    monkeypatch.setattr(glue_crawlers.time, "sleep", _no_sleep)

    IDPClient(stack_name="tfidp", region="us-west-2").stack.delete_terraform(
        terraform_dir=str(tmp_path)
    )
    assert glue.stops == ["tfidp-DocumentSectionsCrawler"]
    assert events == ["destroy:READY"]


def test_delete_terraform_destroys_when_crawlers_cannot_be_stopped(
    monkeypatch, tmp_path
):
    import boto3

    from idp_sdk import IDPClient

    (tmp_path / "main.tf").write_text("# Managed by idp-cli\n")
    events: List[str] = []
    glue = FakeGlue({"tfidp-DocumentSectionsCrawler": "RUNNING"})
    _patch_terraform(monkeypatch, _terraform_runner(events, glue))

    def client(service, **kw):
        if service == "glue":
            raise RuntimeError("no glue")
        return object()

    monkeypatch.setattr(boto3, "client", client)

    IDPClient(stack_name="tfidp", region="us-west-2").stack.delete_terraform(
        terraform_dir=str(tmp_path)
    )
    assert events == ["destroy:RUNNING"]
