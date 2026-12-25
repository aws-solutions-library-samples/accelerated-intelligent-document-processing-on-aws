# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The first login of the README's Quick Start gives a session the API accepts."""

from harness.stack import ADMIN_EMAIL
from harness.users import call_api, first_login


def test_first_login(deployment):
    token = first_login(deployment)

    reply = call_api(deployment, "getMyProfile", token)

    assert reply.status == 200, reply
    assert reply.body["email"] == ADMIN_EMAIL


def test_a_call_without_a_session_is_refused(deployment):
    assert call_api(deployment, "getMyProfile").status == 401
