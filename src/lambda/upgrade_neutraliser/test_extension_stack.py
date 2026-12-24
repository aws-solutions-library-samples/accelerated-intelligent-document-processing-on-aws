# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The neutraliser in an extension stack: functions found by the stack-id tag.

An extension stack is deployed on its own, beside the host, and CloudFormation
shortens a long stack name in the function names it generates
(``idp-feature-pii-anonymizer`` becomes ``idp-feature-pii-anonymiz-...``), so the
root stack's name-prefix discovery finds none of its functions. With
``FindFunctionsBy: stack-id-tag`` the neutraliser asks the Resource Groups Tagging
API for the functions tagged with the stack's id, which include the previous
release's ``UiDeployerFunction`` until cleanup deletes it, and shims exactly those
whose logical id is a target. The pass-through list is empty: none of an
extension's previous Deletes is wanted.
"""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List

import index
import pytest

from conftest import ACCOUNT, OLD_EVENTS, REGION, S3, Lambda, _validate, summary
from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

STACK = "idp-host-feature-pii-anonymizer"
STACK_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{STACK}/77aa"  # arn-partition-ok: a test fixture
OTHER = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{STACK}-x/88bb"  # arn-partition-ok: a test fixture
#: What CloudFormation generates for a 31-character stack name (measured shape).
OLD = "idp-host-feature-pii-anon-UiDeployerFunction-OLDxyz"
NEW = "idp-host-feature-pii-anon-UiDeployerFunction-NEWxyz"


class _Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        return self.pages(**kwargs)


class Tagging:
    """``tag:GetResources`` over the fake Lambda's tags, with two results per page."""

    def __init__(self, lam: Lambda) -> None:
        self.lam = lam
        self.calls: List[Dict[str, Any]] = []
        self.ghosts: List[str] = []

    def get_paginator(self, operation: str) -> _Paginator:
        assert operation == "get_resources", operation

        def pages(**kwargs):
            _validate("resourcegroupstaggingapi", "GetResources", kwargs)
            self.calls.append(kwargs)
            ((wanted,),) = [f["Values"] for f in kwargs["TagFilters"]]
            assert kwargs["ResourceTypeFilters"] == ["lambda:function"]
            arns = [
                a
                for a, t in self.lam.tags.items()
                if t.get(index.STACK_ID_TAG) == wanted
            ]
            arns += self.ghosts
            items = [
                {
                    "ResourceARN": arn,
                    "Tags": [
                        {"Key": k, "Value": v}
                        for k, v in self.lam.tags.get(
                            arn, {index.STACK_ID_TAG: wanted}
                        ).items()
                    ],
                }
                for arn in arns
            ]
            for start in range(0, max(len(items), 1), 2):
                yield {"ResourceTagMappingList": items[start : start + 2]}

        return _Paginator(pages)


class Cfn:
    def __init__(self) -> None:
        self.calls: List[Any] = []

    def get_paginator(self, operation: str) -> _Paginator:
        assert operation == "list_stack_resources"

        def pages(**kwargs):
            self.calls.append(kwargs)
            yield {
                "StackResourceSummaries": [
                    summary("UiDeployerFunction", "AWS::Lambda::Function", NEW),
                    summary("ImageRepository", "AWS::ECR::Repository", "repo"),
                ]
            }

        return _Paginator(pages)


@pytest.fixture
def ext(tmp_path, monkeypatch):
    lam = Lambda()
    lam.tmp = tmp_path
    lam.add(OLD, STACK_ID, "UiDeployerFunction")
    lam.add(NEW, STACK_ID, "UiDeployerFunction", package="Image")
    # The bootstrap is inline zip code this release declares; never a target.
    lam.add(
        "idp-host-feature-pii-anon-ImageBootstrapFunction-Q",
        STACK_ID,
        "ImageBootstrapFunction",
    )
    # Another stack's previous deployer, with the same logical id.
    lam.add("other-UiDeployerFunction-OLD", OTHER, "UiDeployerFunction")
    tagging = Tagging(lam)
    clients = {
        "cloudformation": Cfn(),
        "lambda": lam,
        "resourcegroupstaggingapi": tagging,
        "s3": S3(),
    }
    monkeypatch.setattr(index, "aws", lambda service, region: clients[service])
    monkeypatch.setattr(index, "WORKERS", 2)
    monkeypatch.setattr(index.time, "sleep", lambda _s: None)
    OLD_EVENTS.clear()
    return lam, tagging


def _props(**extra):
    props = {
        "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:n",  # arn-partition-ok: a test fixture
        "Targets": ["UiDeployerFunction"],
        "PassDeleteLogicalIds": [],
        "FindFunctionsBy": "stack-id-tag",
        "ReleaseVersion": "0.3.3",
    }
    props.update(extra)
    return props


def _event(request_type="Create", **extra):
    return testing.event(
        request_type,
        extra.pop("props", None) or _props(),
        logical_id="UpgradeNeutraliser",
        resource_type="Custom::IdpUpgradeNeutraliser",
        stack_id=STACK_ID,
        **extra,
    )


def test_the_previous_deployer_is_found_by_its_tag_and_shimmed(ext, monkeypatch):
    lam, tagging = ext
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event()
    )
    assert response.status == cr.SUCCESS, response.reason
    assert index.is_shimmed(lam.functions[OLD])
    for name in lam.functions:
        if name != OLD:
            assert not index.is_shimmed(lam.functions[name]), name
    assert [c["TagFilters"] for c in tagging.calls] == [
        [{"Key": index.STACK_ID_TAG, "Values": [STACK_ID]}]
    ]
    # No name listing at all: the stack's name does not prefix its functions.
    assert not [op for op, _ in lam.calls if op in ("ListFunctions", "ListTags")]
    assert "shimmed 1" in response.reason


def test_the_name_prefix_discovery_would_have_found_nothing(ext, monkeypatch):
    lam, _ = ext
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(props=_props(FindFunctionsBy="name-prefix"))
    )
    assert response.status == cr.SUCCESS
    assert not index.is_shimmed(lam.functions[OLD])
    assert response.reason.startswith("nothing to do")


def test_the_shimmed_deployer_answers_the_old_registration_delete_without_acting(
    ext, monkeypatch
):
    lam, _ = ext
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(index.handler, _event())
    archive_pass = json.loads(
        __import__("zipfile")
        .ZipFile(io.BytesIO(lam.published[1]))
        .read("python/idp_upgrade_shim_pass.json")
    )
    assert archive_pass == []
    sent = []
    module = lam._shim_module(1)
    monkeypatch.setattr(
        module.urllib.request,
        "urlopen",
        lambda req, timeout: sent.append(req) or io.BytesIO(),
    )
    delete = testing.event(
        "Delete", logical_id="RegisterFeatureResource", physical_id="pii-anonymizer"
    )
    getattr(module, lam.handler_of(OLD).split(".", 1)[1])(delete, None)
    assert OLD_EVENTS == [], "the old unregister must not run"
    assert json.loads(sent[0].data)["Status"] == "SUCCESS"


def test_a_rollback_restores_the_deployer_found_by_its_tag(ext, monkeypatch):
    lam, _ = ext
    before = json.loads(json.dumps(lam.functions[OLD]))
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(index.handler, _event())
    assert index.is_shimmed(lam.functions[OLD])
    response = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    ).invoke(index.handler, _event("Delete", physical_id="p"))
    assert response.status == cr.SUCCESS, response.reason
    after = lam.functions[OLD]
    assert after["Handler"] == before["Handler"]
    assert after.get("Layers") == before.get("Layers")


def test_a_tagged_function_already_gone_is_skipped(ext, monkeypatch):
    lam, tagging = ext
    tagging.ghosts.append(
        f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{STACK}-Deleted-1"  # arn-partition-ok: a test fixture
    )
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event()
    )
    assert response.status == cr.SUCCESS, response.reason
    assert index.is_shimmed(lam.functions[OLD])


def test_an_unknown_discovery_is_refused(ext, monkeypatch):
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event(props=_props(FindFunctionsBy="by-guess"))
    )
    assert response.status == cr.FAILED
    assert "FindFunctionsBy" in response.reason


def test_only_target_functions_are_read(ext, monkeypatch):
    """The role may read only its targets; reading any other tagged function (the
    bootstrap, this neutraliser, the new deployer is a target too) is refused, as
    IAM refused it on a real stack."""
    lam, _ = ext
    real = lam.get_function_configuration

    def guarded(**kwargs):
        arn = lam.functions[kwargs["FunctionName"]]["FunctionArn"]
        if lam.tags[arn]["aws:cloudformation:logical-id"] != "UiDeployerFunction":
            raise index.ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
                "GetFunctionConfiguration",
            )
        return real(**kwargs)

    monkeypatch.setattr(lam, "get_function_configuration", guarded)
    response = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS").invoke(
        index.handler, _event()
    )
    assert response.status == cr.SUCCESS, response.reason
    assert index.is_shimmed(lam.functions[OLD])
