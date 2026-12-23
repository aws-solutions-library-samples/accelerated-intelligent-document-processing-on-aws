# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Agent Analysis jobs are refused while the active profile is hook-only (#2611).

``src/lambda/agent_processor/index.py`` runs the jobs ``submitAgentQuery`` stores,
for the Agent Analysis page and the Troubleshoot dialog. Every agent it can build
calls Bedrock through Strands, which cannot go through a LambdaHook. The real
``idp_common.config.hook_only`` rule decides; only its reading of the active
profile is replaced. The agent factory is a trap, so "no agent was built" is what
proves no model was called, and the job's status writes are recorded.
"""

from unittest.mock import MagicMock

import pytest

from idp_common.config import hook_only

from ._lambda_loader import load_lambda

ERROR_ANALYZER = "Error-Analyzer-Agent"
ANALYTICS = "Analytics-Agent"


@pytest.fixture(scope="module")
def processor():
    return load_lambda(
        "agent_processor_index_hook_only",
        "src/lambda/agent_processor",
        patches={"boto3.resource": MagicMock()},
    )


@pytest.fixture
def job(processor, monkeypatch):
    """Run the handler for one job naming ``agent_ids``; record what it did."""
    hook_only.reset_cache()
    state = {"hook_only": True, "statuses": [], "built": []}
    monkeypatch.setattr(
        hook_only,
        "active_profile_requires_lambda_hook",
        lambda config_table_name=None: state["hook_only"],
    )

    def update_job_status(job_id, status, user_id, result=None, error=None):
        state["statuses"].append((status, error))
        return True

    def built(kind):
        def _create(**kwargs):
            state["built"].append(kind)
            raise RuntimeError("the agent was built")  # stops the job

        return _create

    monkeypatch.setattr(processor, "update_job_status", update_job_status)
    monkeypatch.setattr(processor, "get_analytics_config", lambda: {})
    monkeypatch.setattr(processor.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        processor.agent_factory,
        "list_available_agents",
        lambda: [{"agent_id": ERROR_ANALYZER}, {"agent_id": ANALYTICS}],
    )
    monkeypatch.setattr(processor.agent_factory, "create_agent", built("agent"))
    monkeypatch.setattr(
        processor.agent_factory, "create_orchestrator_agent", built("orchestrator")
    )

    def run(agent_ids):
        monkeypatch.setattr(
            processor,
            "validate_job_ownership",
            lambda _t, _u, _j: {"query": "why?", "agentIds": agent_ids},
        )
        return processor.handler({"userId": "sub-a", "jobId": "job-1"}, None)

    state["run"] = run
    yield state
    hook_only.reset_cache()


@pytest.mark.unit
def test_a_troubleshoot_job_is_failed_with_the_error_analyzer_message(job):
    result = job["run"]([ERROR_ANALYZER])
    message = hook_only.refusal_message("error_analyzer")
    assert result == {"statusCode": 409, "body": message}
    assert job["statuses"] == [("PROCESSING", None), ("FAILED", message)]
    assert job["built"] == []


@pytest.mark.unit
@pytest.mark.parametrize("agent_ids", [[ANALYTICS], [ANALYTICS, ERROR_ANALYZER]])
def test_an_agent_analysis_job_is_failed_with_the_companion_chat_message(
    job, agent_ids
):
    result = job["run"](agent_ids)
    message = hook_only.refusal_message("agent_companion_chat")
    assert result["statusCode"] == 409
    # Refused once, not retried: a retry would be refused the same way.
    assert job["statuses"] == [("PROCESSING", None), ("FAILED", message)]
    assert job["built"] == []


@pytest.mark.unit
def test_an_unconfirmed_policy_is_retried_then_failed_as_a_503(job, monkeypatch):
    """#2765: the profile could not be read and nothing is known of it. Retried
    like a transient failure; no agent is built; the stored message says retry."""
    monkeypatch.setattr(
        hook_only,
        "active_profile_hook_only_state",
        lambda config_table_name=None, region=None: hook_only.POLICY_UNCONFIRMED,
    )
    result = job["run"]([ERROR_ANALYZER])
    message = str(hook_only.HookOnlyPolicyUnconfirmed("error_analyzer"))
    assert result == {"statusCode": 503, "body": message}
    assert job["statuses"] == [("PROCESSING", None), ("FAILED", message)]
    assert job["built"] == []


@pytest.mark.unit
def test_an_unconfirmed_policy_that_clears_on_a_retry_runs_the_job(job, monkeypatch):
    answers = [hook_only.POLICY_UNCONFIRMED]
    monkeypatch.setattr(
        hook_only,
        "active_profile_hook_only_state",
        lambda config_table_name=None, region=None: (
            answers.pop(0) if answers else hook_only.HOOK_ONLY_OFF
        ),
    )
    job["hook_only"] = False
    job["run"]([ERROR_ANALYZER])
    assert job["built"], "the second attempt builds the agent"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("agent_ids", "kind"),
    [([ERROR_ANALYZER], "agent"), ([ANALYTICS, ERROR_ANALYZER], "orchestrator")],
)
def test_with_the_setting_off_the_job_builds_its_agents(job, agent_ids, kind):
    job["hook_only"] = False
    job["run"](agent_ids)
    # The trap raises, so the job is retried three times and then failed as before.
    assert job["built"] == [kind] * 3
    assert job["statuses"][-1][0] == "FAILED"
    assert "RuntimeError" in job["statuses"][-1][1]
