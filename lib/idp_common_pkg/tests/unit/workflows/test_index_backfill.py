# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A listing read from a global secondary index that is still backfilling after a
deploy answers ``Unavailable`` with a message for the caller, not a generic error.

DynamoDB refuses such a read with a ``ValidationException`` ("Cannot read from
backfilling global secondary index"); moto does not reproduce it, so the stores are
stubbed to raise it.
"""

import pytest
from botocore.exceptions import ClientError

from idp_common.workflows import api as wf

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}), email="a@example.com")
BACKFILLING = ClientError(
    {
        "Error": {
            "Code": "ValidationException",
            "Message": "Cannot read from backfilling global secondary index: Tasks",
        }
    },
    "Query",
)
OTHER = ClientError(
    {"Error": {"Code": "ValidationException", "Message": "Invalid KeyCondition"}},
    "Query",
)


class _Raising:
    def __init__(self, error):
        self.error = error

    def list(self, **kwargs):
        raise self.error

    def list_cases(self, *args, **kwargs):
        raise self.error


def _api(error):
    stub = _Raising(error)
    return wf.Api(cases=stub, definitions=None, policies=None, tasks=stub)


@pytest.mark.parametrize(
    ("operation", "args", "index"),
    [
        ("listTasks", {}, "Tasks"),
        ("listCases", {}, "AllCases"),
        ("listCases", {"workflowId": "claim"}, "WorkflowCases"),
    ],
)
def test_a_backfilling_index_answers_unavailable(operation, args, index):
    with pytest.raises(wf.Unavailable) as caught:
        _api(BACKFILLING).call(ADMIN, operation, args)
    assert caught.value.status == 503
    assert str(caught.value) == (
        f"the {index} index is still being built after a deploy; retry in a few minutes"
    )


@pytest.mark.parametrize("operation", ["listTasks", "listCases"])
def test_any_other_store_error_is_not_mistaken_for_it(operation):
    with pytest.raises(ClientError):
        _api(OTHER).call(ADMIN, operation, {})
