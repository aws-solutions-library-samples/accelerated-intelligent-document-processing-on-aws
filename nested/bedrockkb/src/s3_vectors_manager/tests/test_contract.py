# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""S3VectorBucketAndIndex and KnowledgeBaseS3VectorsCustom under the contract.

Both Creates adopt what already exists under their fixed names (the old code's failure:
an old resource's Delete and the new resource's Create name the same bucket, index
and knowledge base), and both Deletes remove it only where the contract's table says
the resource is really going away.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import handler
import pytest
from botocore.exceptions import ClientError

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

BUCKET = "idp-documentkb-abc123-s3-vectors"
INDEX = "bedrock-kb-index"
VECTORS = {
    "ResourceType": "S3VectorBucketAndIndex",
    "BucketName": BUCKET,
    "IndexName": INDEX,
    "Region": "us-east-1",
}
KB = {
    "ResourceType": "S3VectorsKnowledgeBase",
    "Name": "IDP-DOCUMENTKB-S3Vectors",
    "Region": "us-east-1",
    "IndexArn": "arn:aws:s3vectors:us-east-1:123456789012:bucket/b/index/i",
}


@pytest.fixture
def clients(monkeypatch):
    s3vectors = MagicMock()
    s3vectors.meta.region_name = "us-east-1"
    agent = MagicMock()
    sts = MagicMock()
    sts.get_caller_identity.return_value = {"Account": "123456789012"}
    by_name = {"s3vectors": s3vectors, "bedrock-agent": agent, "sts": sts}
    monkeypatch.setattr(handler.boto3, "client", lambda name, **_k: by_name[name])
    monkeypatch.setattr(handler, "get_partition", lambda region: "aws")
    return by_name


def _conflict(operation):
    return ClientError(
        {"Error": {"Code": "ConflictException", "Message": "exists"}}, operation
    )


@pytest.mark.parametrize("existing", [True, False], ids=["exists", "absent"])
def test_the_vector_create_adopts_an_existing_bucket(monkeypatch, clients, existing):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    s3vectors = clients["s3vectors"]
    if existing:
        s3vectors.create_vector_bucket.side_effect = _conflict("CreateVectorBucket")
        s3vectors.create_index.side_effect = _conflict("CreateIndex")
    response = harness.invoke(handler.lambda_handler, testing.event("Create", VECTORS))
    assert response.status == cr.SUCCESS
    base, record = cr.split_physical_id(response.physical_id)
    assert base == f"s3vectors://{BUCKET}/{INDEX}"
    assert bool(record.get("adopted")) is existing
    assert response.data["IndexArn"].endswith(f"/index/{INDEX}")


@pytest.mark.parametrize("existing", [True, False], ids=["exists", "absent"])
def test_the_knowledge_base_create_adopts_one_of_the_same_name(
    monkeypatch, clients, existing
):
    """7.6: the old Create made a second knowledge base on a rename."""
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    agent = clients["bedrock-agent"]
    agent.list_knowledge_bases.side_effect = [
        {
            "knowledgeBaseSummaries": [{"name": "other", "knowledgeBaseId": "x"}],
            "nextToken": "t",
        },
        {
            "knowledgeBaseSummaries": (
                [{"name": KB["Name"], "knowledgeBaseId": "KB1"}] if existing else []
            )
        },
    ]
    agent.get_knowledge_base.return_value = {
        "knowledgeBase": {"knowledgeBaseId": "KB1", "name": KB["Name"]}
    }
    agent.create_knowledge_base.return_value = {
        "knowledgeBase": {"knowledgeBaseId": "KB2"}
    }
    response = harness.invoke(handler.lambda_handler, testing.event("Create", KB))
    assert response.status == cr.SUCCESS
    base, record = cr.split_physical_id(response.physical_id)
    assert base == ("bedrock-kb://KB1" if existing else "bedrock-kb://KB2")
    assert bool(record.get("adopted")) is existing
    assert agent.create_knowledge_base.called is not existing
    assert agent.list_knowledge_bases.call_args_list[1].kwargs == {
        "maxResults": 100,
        "nextToken": "t",
    }


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
@pytest.mark.parametrize("which", ["vectors", "kb"])
def test_delete_follows_the_table(monkeypatch, clients, row, adopted, which):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    removed = []
    monkeypatch.setattr(
        handler,
        "delete_s3_vector_resources",
        lambda *a, **k: removed.append(("vectors", a[1])),
    )
    monkeypatch.setattr(
        handler,
        "delete_knowledge_base",
        lambda client, kb_id, context=None: removed.append(("kb", kb_id)),
    )
    if which == "vectors":
        props, base, expected_removal = (
            VECTORS,
            f"s3vectors://{BUCKET}/{INDEX}",
            ("vectors", BUCKET),
        )
    else:
        props, base, expected_removal = KB, "bedrock-kb://KB1", ("kb", "KB1")
    pid = cr.physical_id_with(base, adopted=adopted)
    response = harness.invoke(
        handler.lambda_handler,
        testing.event("Delete", props, physical_id=pid, stack_id=stack_id),
    )
    assert response.status == cr.SUCCESS
    acted = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    assert removed == ([expected_removal] if acted else []), (kind, adopted)


@pytest.mark.parametrize("which", ["vectors", "kb"])
def test_a_rollback_after_a_failed_create_removes_nothing(monkeypatch, clients, which):
    """A Create that failed reported the default id, so its rollback Delete has no
    record of having made anything, and must not remove the shared bucket."""
    harness = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    removed = []
    monkeypatch.setattr(
        handler, "delete_s3_vector_resources", lambda *a, **k: removed.append(a)
    )
    monkeypatch.setattr(
        handler, "delete_knowledge_base", lambda *a, **k: removed.append(a)
    )
    props = VECTORS if which == "vectors" else KB
    harness.invoke(
        handler.lambda_handler,
        testing.event("Delete", props, physical_id="test-stack-Resource"),
    )
    assert removed == []
