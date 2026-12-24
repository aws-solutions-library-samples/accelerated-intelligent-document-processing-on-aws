# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""search_document_sections answers within the authority of the user it serves.

The vectors come from the in-memory S3 Vectors stand-in and the tracking and users
tables are moto, so the scope lookup and the ``getDocument`` checks are the shared
ones in ``idp_common.config_scope`` and ``document_scope``, not stubs.
"""

from __future__ import annotations

from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from idp_common import section_vectors as sv
from idp_common.agents.analytics.tools import section_search_tool as tool
from idp_common.agents.common.caller_context import (
    _SCOPE_CACHE,
    caller_scope,
    operator_scope,
)
from idp_common.config.models import SectionVectorsConfig
from idp_common.models import Document, Page, Section

from ...section_vectors.fake_s3vectors import FakeEmbedder, FakeS3Vectors

pytestmark = pytest.mark.unit

ARN = "arn:aws:s3vectors:us-east-1:111122223333:bucket/b/index/sections"
ADMIN = {"cognito:groups": ["Admin"], "sub": "admin-sub", "email": "admin@x.test"}
VIEWER = {"cognito:groups": ["Viewer"], "sub": "viewer-sub", "email": "v@x.test"}
SCOPED = {"cognito:groups": ["Author"], "sub": "scoped-sub", "email": "scoped@x.test"}
PATTERN = {"cognito:groups": ["Author"], "sub": "pat-sub", "email": "pattern@x.test"}

DOCS = {
    # key: (profile, tracking extra)
    "lending/a.pdf": ("lending", {}),
    "claims/b.pdf": ("claims", {}),
    "run-1/c.pdf": ("lending", {"TestSetId": "set-1"}),
    "lending-eu/d.pdf": ("lending-eu", {}),
}


def _table(ddb, name, gsi=False):
    kwargs = dict(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    if gsi:
        kwargs["AttributeDefinitions"].append(
            {"AttributeName": "email", "AttributeType": "S"}
        )
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "EmailIndex",
                "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ]
    return ddb.create_table(**kwargs)


@pytest.fixture
def index(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("TRACKING_TABLE_NAME", "tracking")
    monkeypatch.setenv("USERS_TABLE_NAME", "users")
    monkeypatch.setenv(sv.INDEX_ARN_ENV, ARN)
    monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
    monkeypatch.delenv("TENANT_GRANT_SOURCE", raising=False)
    _SCOPE_CACHE.clear()
    client = FakeS3Vectors()
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        tracking = _table(ddb, "tracking")
        users = _table(ddb, "users", gsi=True)
        for key, (profile, extra) in DOCS.items():
            tracking.put_item(
                Item={
                    "PK": f"doc#{key}",
                    "SK": "none",
                    "ObjectKey": key,
                    "ConfigVersion": profile,
                    **extra,
                }
            )
            doc = Document(id=key, input_key=key)
            doc.config_version = profile
            doc.pages["1"] = Page(page_id="1", image_uri="s3://w/1.png")
            doc.sections = [
                Section(section_id="1", classification="W2", page_ids=["1"])
            ]
            sv.write_document_sections(
                doc,
                SectionVectorsConfig(enabled=True),
                arn=ARN,
                client=client,
                embedder=FakeEmbedder(),
                tracking_table=tracking,
            )
        users.put_item(
            Item={
                "PK": "USER#s",
                "SK": "USER#s",
                "email": "scoped@x.test",
                "allowedConfigVersions": ["lending"],
            }
        )
        users.put_item(
            Item={
                "PK": "USER#p",
                "SK": "USER#p",
                "email": "pattern@x.test",
                "allowedConfigVersions": ["lending*"],
            }
        )
        with patch.object(sv, "_client", return_value=client):
            yield client


def _search(claims, **kwargs):
    with caller_scope(claims):
        return tool.search_sections("a W-2 form", embedder=FakeEmbedder(), **kwargs)


def _docs(result):
    return sorted(r["document_id"] for r in result["results"])


def test_an_admin_sees_every_document(index):
    assert _docs(_search(ADMIN)) == sorted(DOCS)


def test_a_scoped_caller_sees_only_their_profiles_and_the_query_is_filtered(index):
    # An Author has Test Studio, so the lending run's document is in scope too.
    sent = []
    real = sv.query_sections

    def spy(vector, **kwargs):
        sent.append(kwargs["filter"])
        return real(vector, **kwargs)

    with patch.object(sv, "query_sections", spy):
        result = _search(SCOPED)
    assert _docs(result) == ["lending/a.pdf", "run-1/c.pdf"]
    # The scope reached the query itself, not only the checks after it.
    assert {"config_version": {"$in": ["lending"]}} in sent[0]["$and"]


def test_each_layer_of_the_scope_holds_on_its_own(index):
    """The query filter, the per-hit profile check and authorize_document are each
    enough; with the other two switched off, each still withholds the rest."""
    allow_all = patch.object(
        tool.caller_context, "authorize_document", lambda key: None
    )
    no_query_filter = patch.object(tool, "_profiles_filter", lambda scope: None)
    no_profile_check = patch.object(tool, "scope_allows", lambda scope, name: True)
    with allow_all, no_query_filter:
        assert _docs(_search(PATTERN)) == [
            "lending-eu/d.pdf",
            "lending/a.pdf",
            "run-1/c.pdf",
        ]
    with allow_all, no_profile_check:
        assert _docs(_search(SCOPED)) == ["lending/a.pdf", "run-1/c.pdf"]
    with no_query_filter, no_profile_check:
        assert _docs(_search(SCOPED)) == ["lending/a.pdf", "run-1/c.pdf"]


def test_a_pattern_scope_is_applied_after_the_query(index):
    assert tool._profiles_filter(["lending*"]) is None
    assert _docs(_search(PATTERN)) == [
        "lending-eu/d.pdf",
        "lending/a.pdf",
        "run-1/c.pdf",
    ]


def test_a_short_list_after_withholding_says_it_may_be_incomplete(index):
    """A pattern scope is filtered after the query, so hits can be withheld."""
    result = _search(PATTERN, max_results=10)
    assert result["incomplete"] is True and "document_class" in result["note"]
    # An unrestricted caller who got everything is not told that.
    assert "incomplete" not in _search(ADMIN, max_results=10)


def test_each_document_is_authorized_once_however_many_sections_match(index):
    client = index
    for key in list(client.vectors):
        meta = client.vectors[key]["metadata"]
        for extra in ("2", "3"):
            copy = {
                **client.vectors[key],
                "key": f"{key}-{extra}",
                "metadata": {**meta, "section_id": extra},
            }
            client.vectors[copy["key"]] = copy
    seen = []
    real = tool.caller_context.authorize_document

    def spy(key):
        seen.append(key)
        return real(key)

    with patch.object(tool.caller_context, "authorize_document", spy):
        result = _search(SCOPED, max_results=25)
    assert result["count"] == 6  # 3 sections of each of the two readable documents
    assert sorted(seen) == sorted(set(seen))


def test_a_viewer_is_not_shown_a_test_studio_run_document(index):
    assert "run-1/c.pdf" not in _docs(_search(VIEWER))
    assert "run-1/c.pdf" in _docs(_search(ADMIN))


def test_a_deleted_documents_leftover_vector_is_withheld_from_a_scoped_caller(index):
    boto3.resource("dynamodb", region_name="us-east-1").Table("tracking").delete_item(
        Key={"PK": "doc#lending/a.pdf", "SK": "none"}
    )
    assert _docs(_search(SCOPED)) == ["run-1/c.pdf"]


def test_no_recorded_caller_is_refused_before_anything_is_read(index):
    calls = list(index.calls)
    # The package conftest records an Admin; record no caller at all.
    with caller_scope(None):
        result = tool.search_sections("a W-2 form", embedder=FakeEmbedder())
    assert result == {"success": False, "error": tool.REFUSED}
    assert index.calls == calls


def test_the_operator_is_unrestricted(index):
    with operator_scope():
        result = tool.search_sections("a W-2 form", embedder=FakeEmbedder())
    assert _docs(result) == sorted(DOCS)


def test_class_filter_and_result_shape(index):
    result = _search(ADMIN, document_class="Payslip")
    assert result == {"success": True, "results": [], "count": 0}
    hit = [
        r for r in _search(SCOPED)["results"] if r["document_id"] == "lending/a.pdf"
    ][0]
    assert set(hit) == {
        "document_id",
        "section_id",
        "class",
        "page_start",
        "page_end",
        "configuration_profile",
        "similarity",
    }
    assert (
        hit["configuration_profile"] == "lending" and 0 <= hit["similarity"] <= 1.0001
    )


def test_disabled_stack_and_bad_input(index, monkeypatch):
    with caller_scope(ADMIN):
        assert "empty" in tool.search_sections("  ", embedder=FakeEmbedder())["error"]
        assert (
            "longer"
            in tool.search_sections("x" * 3000, embedder=FakeEmbedder())["error"]
        )
        monkeypatch.delenv(sv.INDEX_ARN_ENV)
        assert (
            "not enabled" in tool.search_sections("x", embedder=FakeEmbedder())["error"]
        )


def test_the_agent_gets_the_tool_only_when_the_stack_has_an_index(monkeypatch):
    import idp_common.agents.analytics.agent as agent_module

    captured = {}

    class _Agent:
        def __init__(self, tools, system_prompt, **kwargs):
            captured["tools"] = tools
            captured["prompt"] = system_prompt

    monkeypatch.setattr(agent_module.strands, "Agent", _Agent)
    monkeypatch.setattr(agent_module, "_get_database_overview", lambda: "")
    monkeypatch.setattr(
        agent_module, "create_strands_bedrock_model", lambda **k: object()
    )
    monkeypatch.setattr(
        agent_module, "CodeInterpreterTools", lambda *a, **k: _FakeInterpreter()
    )
    monkeypatch.setattr(
        agent_module, "register_code_interpreter_tools", lambda *a: None
    )
    for arn, expected in ((ARN, True), ("", False)):
        monkeypatch.setenv(sv.INDEX_ARN_ENV, arn)
        agent_module.create_analytics_agent(
            config={}, session=boto3.Session(region_name="us-east-1")
        )
        assert (tool.search_document_sections in captured["tools"]) is expected
        assert ("search_document_sections" in captured["prompt"]) is expected


class _FakeInterpreter:
    def write_query_results_to_code_sandbox(self):  # pragma: no cover - never run
        pass

    def execute_python(self):  # pragma: no cover - never run
        pass

    def record_query_result(self, *a):  # pragma: no cover - never run
        pass
