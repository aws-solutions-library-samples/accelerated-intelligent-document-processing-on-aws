# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Analytics agent's Athena tool limits each query to what the caller of the
turn may read, and refuses when no caller was recorded
(``idp_common.agents.common.caller_context``).

The suites here test what the tools do with a query they are allowed to run, so
each runs as an Admin, who is unrestricted and needs no scope lookup. The limits
themselves are tested in ``test_query_scope.py``, whose tests record their own
caller inside this one.
"""

import pytest

from idp_common.agents.common.caller_context import caller_scope

ADMIN_CLAIMS = {"cognito:groups": ["Admin"], "sub": "admin-sub", "email": "a@x.test"}


@pytest.fixture(autouse=True)
def _admin_caller():
    with caller_scope(ADMIN_CLAIMS):
        yield
