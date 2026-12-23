# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``queryKnowledgeBase`` is refused while the active profile is hook-only (#2611).

RetrieveAndGenerate calls its model inside Bedrock, which cannot go through a
LambdaHook. The real ``idp_common.config.hook_only`` rule decides; only its
reading of the active profile is replaced, and the Bedrock agent runtime client is
a trap. The refusal is the resolver's existing ``systemMessage`` shape, which the
Knowledge Base page shows as the answer.
"""

import json
from unittest.mock import MagicMock

import pytest

from idp_common.config import hook_only
from tests.unit.lambdas._lambda_loader import load_lambda

pytestmark = pytest.mark.unit


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    )
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("KB_ID", "kb-1")
    monkeypatch.setenv("MODEL_ID", "m")
    monkeypatch.setenv("TENANT_ISOLATION_MODE", "Off")
    module = load_lambda(
        "query_knowledgebase_resolver_hook_only",
        "nested/api-resolvers/src/lambda/query_knowledgebase_resolver",
    )
    client = MagicMock()
    client.retrieve_and_generate.return_value = {
        "output": {"text": "An answer."},
        "citations": [],
    }
    monkeypatch.setattr(module, "KB_CLIENT", client)
    hook_only.reset_cache()
    state = {"on": True}
    monkeypatch.setattr(
        hook_only,
        "active_profile_requires_lambda_hook",
        lambda config_table_name=None: state["on"],
    )
    yield module, client, state
    hook_only.reset_cache()


def _call(module):
    # No identity: the IAM-gated path, so no session-ownership table is needed.
    return json.loads(
        module.handler(
            {"arguments": {"input": "hello"}}, MagicMock(aws_request_id="req-1")
        )
    )


def test_a_hook_only_profile_answers_the_refusal_without_calling_bedrock(resolver):
    module, client, _ = resolver
    body = _call(module)
    message = hook_only.refusal_message("knowledge_base_query")
    assert body["systemMessage"] == message
    assert body["markdown"] == message
    client.retrieve_and_generate.assert_not_called()


def test_with_the_setting_off_the_query_reaches_bedrock(resolver):
    module, client, state = resolver
    state["on"] = False
    body = _call(module)
    client.retrieve_and_generate.assert_called_once()
    assert body["output"] == {"text": "An answer."}
    assert "systemMessage" not in body


def test_an_unconfirmed_policy_leaves_under_its_own_name_without_calling_bedrock(
    resolver, monkeypatch
):
    """#2765: the profile cannot be read and nothing is known of it. The resolver
    raises ``HookOnlyPolicyUnconfirmed``, which the dispatcher maps to 503, rather
    than answering in band as a hook-only refusal."""
    module, client, state = resolver
    state["on"] = False
    monkeypatch.setattr(
        hook_only,
        "active_profile_hook_only_state",
        lambda config_table_name=None, region=None: hook_only.POLICY_UNCONFIRMED,
    )
    with pytest.raises(hook_only.HookOnlyPolicyUnconfirmed) as refused:
        _call(module)
    assert type(refused.value).__name__ == "HookOnlyPolicyUnconfirmed"
    client.retrieve_and_generate.assert_not_called()
