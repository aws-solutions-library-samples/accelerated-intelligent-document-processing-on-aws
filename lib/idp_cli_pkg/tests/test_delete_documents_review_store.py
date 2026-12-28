# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli delete-documents`` purges each document's review queue items.

The SDK and UI delete paths pass ``delete_single_document`` a review store, so the
document's queue item, drafts and history go with it; the CLI did not, and left them
behind (IDP-0015, D17). A headless stack has no review queues table, so it passes
none.
"""

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from moto import mock_aws

from idp_cli.cli import cli
from idp_sdk.models import StackResources


def _run(hitl_table):
    resources = StackResources(
        InputBucket="in-bucket",
        OutputBucket="out-bucket",
        DocumentsTable="tracking",
        HITLTable=hitl_table,
    )
    client = MagicMock()
    client.stack.get_resources.return_value = resources
    result_payload = {
        "success": True,
        "deleted_count": 1,
        "total_count": 1,
        "failed_count": 0,
        "results": [],
    }
    with (
        mock_aws(),
        patch("idp_sdk.IDPClient", return_value=client),
        patch(
            "idp_common.delete_documents.delete_documents",
            return_value=result_payload,
        ) as delete,
    ):
        out = CliRunner().invoke(
            cli,
            [
                "delete-documents",
                "--stack-name",
                "s",
                "--document-ids",
                "a.pdf",
                "--force",
                "--region",
                "us-east-1",
            ],
        )
    assert out.exit_code == 0, out.output
    delete.assert_called_once()
    return delete.call_args.kwargs["review_store"]


@pytest.mark.unit
def test_the_review_store_is_passed_when_the_stack_has_review_queues():
    store = _run("hitl-table")
    assert store is not None
    assert store.table_name == "hitl-table"
    assert store.client.region == "us-east-1"


@pytest.mark.unit
@pytest.mark.parametrize("hitl_table", [None, ""])
def test_a_headless_stack_passes_none(hitl_table):
    assert _run(hitl_table) is None
