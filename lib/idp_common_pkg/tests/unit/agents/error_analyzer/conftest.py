# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Error Analyzer tool applies the limits of the caller its turn answers,
and refuses when no caller was recorded (``idp_common.agents.common.caller_context``).

The suites here test what the tools do with the data they are allowed to read, so
each runs as an Admin, who is unrestricted and needs no scope lookup. The caller
rules themselves are tested in ``test_caller_limits.py``, whose tests set their
own caller inside this one.
"""

import pytest

from idp_common.agents.common.caller_context import caller_scope

ADMIN_CLAIMS = {"cognito:groups": ["Admin"], "sub": "admin-sub", "email": "a@x.test"}


@pytest.fixture(autouse=True)
def _admin_caller():
    with caller_scope(ADMIN_CLAIMS):
        yield
