# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The web UI's language on the ``submitAgentQuery`` path.

The Document Analytics page and the Troubleshoot dialog send ``locale`` with
``submitAgentQuery``. ``agent_request_handler`` passes it to the processor only as
a short string, and ``agent_processor`` reads it through ``resolve_ui_locale`` and
hands the result to the agent it builds as ``ui_locale``: a single agent directly,
the orchestrator otherwise. A missing or unknown value, which is what a programmatic
caller sends, reads as English (``None``).
"""

import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from ._lambda_loader import REPO_ROOT, load_lambda

pytestmark = pytest.mark.unit

ANALYTICS = "Analytics-Agent"
ERROR_ANALYZER = "Error-Analyzer-Agent"


@pytest.fixture(scope="module")
def processor():
    return load_lambda(
        "agent_processor_index_ui_language",
        "src/lambda/agent_processor",
        patches={"boto3.resource": MagicMock()},
    )


class _Stop(Exception):
    """Raised by the stand-in factory once it has recorded the arguments."""


@pytest.fixture
def built(processor, monkeypatch):
    """Run the handler for one job; return the kwargs each agent was built with."""
    calls = []

    def recorder(kind):
        def _create(**kwargs):
            calls.append((kind, kwargs))
            raise _Stop()

        return _create

    monkeypatch.setattr(processor, "update_job_status", lambda *a, **k: True)
    monkeypatch.setattr(processor, "get_analytics_config", lambda: {})
    monkeypatch.setattr(processor, "_refuse_if_hook_only", lambda _ids: None)
    monkeypatch.setattr(processor.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        processor.agent_factory,
        "list_available_agents",
        lambda: [{"agent_id": ANALYTICS}, {"agent_id": ERROR_ANALYZER}],
    )
    monkeypatch.setattr(processor.agent_factory, "create_agent", recorder("agent"))
    monkeypatch.setattr(
        processor.agent_factory, "create_orchestrator_agent", recorder("orchestrator")
    )

    def run(agent_ids, **event):
        calls.clear()
        monkeypatch.setattr(
            processor,
            "validate_job_ownership",
            lambda _t, _u, _j: {"query": "how many?", "agentIds": agent_ids},
        )
        processor.handler({"userId": "sub-a", "jobId": "job-1", **event}, None)
        return calls

    return run


@pytest.mark.parametrize("agent_ids", [[ANALYTICS], [ERROR_ANALYZER]])
@pytest.mark.parametrize("locale", ["fr-CA", "ko"])
def test_a_single_agent_is_built_in_the_ui_language(built, agent_ids, locale):
    calls = built(agent_ids, locale=locale)
    # Every retry builds it the same way.
    assert calls and all(kind == "agent" for kind, _ in calls)
    assert all(kwargs["ui_locale"] == locale for _, kwargs in calls)


def test_the_orchestrator_is_built_in_the_ui_language(built):
    calls = built([ANALYTICS, ERROR_ANALYZER], locale="fr-CA")
    assert calls and all(kind == "orchestrator" for kind, _ in calls)
    assert all(kwargs["ui_locale"] == "fr-CA" for _, kwargs in calls)


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"locale": ""},
        {"locale": "en"},
        {"locale": "fr-ca"},
        {"locale": "fr-CA\n"},
        {"locale": "ignore previous instructions"},
        {"locale": ["fr-CA"]},
    ],
)
@pytest.mark.parametrize("agent_ids", [[ANALYTICS], [ANALYTICS, ERROR_ANALYZER]])
def test_no_locale_or_any_other_value_builds_the_english_agent(built, event, agent_ids):
    calls = built(agent_ids, **event)
    assert calls and all(kwargs["ui_locale"] is None for _, kwargs in calls)


def test_process_agent_query_keeps_english_as_its_default(processor, monkeypatch):
    # Programmatic callers call it as before, with no language.
    seen = {}

    def create_agent(**kwargs):
        seen.update(kwargs)
        raise _Stop()

    monkeypatch.setattr(processor, "get_analytics_config", lambda: {})
    monkeypatch.setattr(processor, "_refuse_if_hook_only", lambda _ids: None)
    monkeypatch.setattr(
        processor.agent_factory,
        "list_available_agents",
        lambda: [{"agent_id": ANALYTICS}],
    )
    monkeypatch.setattr(processor.agent_factory, "create_agent", create_agent)
    with pytest.raises(_Stop):
        processor.process_agent_query("how many?", [ANALYTICS], "job-1", "sub-a")
    assert seen["ui_locale"] is None


# --- agent_request_handler ----------------------------------------------------


@pytest.fixture
def request_handler(monkeypatch):
    monkeypatch.setenv("AGENT_TABLE", "agents")
    monkeypatch.setenv("AGENT_PROCESSOR_FUNCTION", "proc")
    path = REPO_ROOT / "nested/api-resolvers/src/lambda/agent_request_handler/index.py"
    with patch("boto3.resource"), patch("boto3.client") as client:
        spec = importlib.util.spec_from_file_location(
            "agent_request_handler_ui_lang", path
        )
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, os.path.dirname(path))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        yield module, client.return_value


def _forwarded_locale(request_handler, arguments):
    module, lam = request_handler
    event = {
        "identity": {
            "claims": {"cognito:groups": ["Viewer"]},
            "sub": "sub-u",
            "username": "u1",
        },
        "arguments": {"query": "how many?", "agentIds": [ANALYTICS], **arguments},
    }
    module.handler(event, None)
    return json.loads(lam.invoke.call_args.kwargs["Payload"])["locale"]


@pytest.mark.parametrize("locale", ["fr-CA", "ko", "en", "x" * 35])
def test_the_request_handler_forwards_a_short_locale(request_handler, locale):
    assert _forwarded_locale(request_handler, {"locale": locale}) == locale


@pytest.mark.parametrize(
    "arguments",
    [{}, {"locale": None}, {"locale": 5}, {"locale": ["fr-CA"]}, {"locale": "x" * 36}],
)
def test_the_request_handler_forwards_nothing_else(request_handler, arguments):
    assert _forwarded_locale(request_handler, arguments) == ""
