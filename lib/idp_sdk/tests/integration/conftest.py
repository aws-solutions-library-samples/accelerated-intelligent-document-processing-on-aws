# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fixtures for the SDK's integration tests.

Most of these tests drive a deployed IDP stack, named by ``IDP_STACK_NAME``. That
name has no default here: a name nobody deployed in the account under test made
every stack-bound test fail on a stack that does not exist, which says nothing
about the SDK. With it unset, each test that needs a stack skips and says so,
and the tests that need none (creating and validating a config file) still run.

The nightly GitLab job ``integration_marked_tests`` deploys no stack and sets no
``IDP_STACK_NAME``, so the stack-bound tests skip there by design; release
validation runs them against its reference stack with the variable set.
"""

import os

import pytest


@pytest.fixture(scope="session")
def stack_name():
    """The deployed stack ``IDP_STACK_NAME`` names, or a skip when it is unset."""
    name = os.environ.get("IDP_STACK_NAME", "").strip()
    if not name:
        pytest.skip(
            "needs a deployed IDP stack: set IDP_STACK_NAME to one in the account "
            "and region under test"
        )
    return name
