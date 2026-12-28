# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The bulk review worker: steps, hand-offs, dead letters and retries (stub service)."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_INDEX = Path(__file__).with_name("index.py")
DLQ = "arn:aws:sqs:us-east-1:123456789012:jobs-dlq"


@pytest.fixture
def mod(monkeypatch):
    monkeypatch.setenv("JOB_DLQ_ARN", DLQ)
    monkeypatch.setenv("MAX_RECEIVES", "5")
    name = "bulk_review_worker_index_under_test"
    spec = importlib.util.spec_from_file_location(name, _INDEX)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    module._SERVICE = MagicMock()
    yield module
    sys.modules.pop(name, None)


def _record(source="arn:aws:sqs:us-east-1:123456789012:jobs", receives=1):
    return {
        "messageId": "m-1",
        "body": json.dumps({"jobId": "brj-1", "wakeToken": "w"}),
        "eventSourceARN": source,
        "attributes": {"ApproximateReceiveCount": str(receives)},
    }


CONTEXT = SimpleNamespace(get_remaining_time_in_millis=lambda: 800_000)


@pytest.mark.unit
class TestWorker:
    def test_a_step_that_continues_schedules_its_next_wake_up(self, mod):
        mod._SERVICE.run_job_step.return_value = 60
        assert mod.handler({"Records": [_record()]}, CONTEXT) == {
            "batchItemFailures": []
        }
        job, wake, remaining = mod._SERVICE.run_job_step.call_args.args
        assert (job, wake, remaining()) == ("brj-1", "w", 800.0)
        mod._SERVICE.schedule.assert_called_once_with("brj-1", 60)

    def test_a_finished_step_schedules_nothing(self, mod):
        mod._SERVICE.run_job_step.return_value = None
        mod.handler({"Records": [_record()]}, CONTEXT)
        mod._SERVICE.schedule.assert_not_called()

    def test_a_dead_letter_fails_its_job(self, mod):
        mod.handler({"Records": [_record(source=DLQ)]}, CONTEXT)
        mod._SERVICE.fail_job.assert_called_once_with("brj-1", "dead_lettered")
        mod._SERVICE.run_job_step.assert_not_called()

    def test_an_early_failure_is_retried(self, mod):
        mod._SERVICE.run_job_step.side_effect = RuntimeError("boom")
        out = mod.handler({"Records": [_record(receives=2)]}, CONTEXT)
        assert out == {"batchItemFailures": [{"itemIdentifier": "m-1"}]}
        mod._SERVICE.fail_job.assert_not_called()

    def test_the_last_receive_fails_the_job(self, mod):
        mod._SERVICE.run_job_step.side_effect = RuntimeError("boom")
        out = mod.handler({"Records": [_record(receives=5)]}, CONTEXT)
        assert out == {"batchItemFailures": []}
        mod._SERVICE.fail_job.assert_called_once_with("brj-1", "worker_error")

    def test_a_malformed_message_is_dropped(self, mod):
        record = {**_record(), "body": "not json"}
        assert mod.handler({"Records": [record]}, CONTEXT) == {"batchItemFailures": []}

    def test_the_scope_recheck_uses_the_issued_address_and_sub(self, mod, monkeypatch):
        """The re-check gets the address as issued and the recorded sub, never the
        lowercased display address (EmailIndex matches the stored address exactly)."""
        import idp_common.config_scope as config_scope

        seen = []
        monkeypatch.setattr(
            config_scope,
            "resolve_allowed_config_versions",
            lambda email, **kw: seen.append((email, kw["caller_sub"])) or ["claims"],
        )
        meta = {
            "RequesterEmail": "mixed.case@example.com",
            "RequesterIssuedEmail": "Mixed.Case@Example.com",
            "RequesterSub": "sub-1",
        }
        assert mod._scope_resolver(meta) == ["claims"]
        # No sub recorded: the issued address alone, still not the display address.
        mod._scope_resolver(
            {
                "RequesterEmail": "old@example.com",
                "RequesterIssuedEmail": "Old@Example.com",
            }
        )
        # No issued address: nothing to fall back to.
        mod._scope_resolver({"RequesterEmail": "legacy@example.com"})
        assert seen == [
            ("Mixed.Case@Example.com", "sub-1"),
            ("Old@Example.com", ""),
            ("", ""),
        ]

    def test_the_role_recheck_reads_the_recorded_username_in_the_pool(
        self, mod, monkeypatch
    ):
        """The role re-check asks Cognito, in the stack's pool, for the groups of the
        account recorded at submission (its username, else the issued address)."""
        import idp_common.review_queues.annotators as annotators

        monkeypatch.setenv("USER_POOL_ID", "us-east-1_pool")
        seen = []

        def factory(pool):
            seen.append(pool)
            return lambda username, email: (
                seen.append((username, email)) or frozenset({"Reviewer"})
            )

        monkeypatch.setattr(annotators, "cognito_groups_lookup", factory)
        meta = {
            "RequesterUsername": "rev",
            "RequesterEmail": "mixed@example.com",
            "RequesterIssuedEmail": "Mixed@Example.com",
        }
        assert mod._role_resolver(meta) == frozenset({"Reviewer"})
        mod._role_resolver({"RequesterIssuedEmail": "Old@Example.com"})
        assert seen == [
            "us-east-1_pool",
            ("rev", "Mixed@Example.com"),
            ("", "Old@Example.com"),
        ]

    def test_the_service_rechecks_the_role(self, mod):
        """The worker's service is built with the role re-check wired in."""
        source = _INDEX.read_text()
        assert "role_resolver=_role_resolver" in source

    def test_queue_depth_adds_visible_and_delayed(self, mod, monkeypatch):
        monkeypatch.setenv("QUEUE_URL", "q")
        mod._SQS = MagicMock()
        mod._SQS.get_queue_attributes.return_value = {
            "Attributes": {
                "ApproximateNumberOfMessages": "7",
                "ApproximateNumberOfMessagesDelayed": "3",
            }
        }
        assert mod.queue_depth() == 10

    def test_send_job_caps_the_delay(self, mod, monkeypatch):
        monkeypatch.setenv("JOB_QUEUE_URL", "jq")
        mod._SQS = MagicMock()
        mod.send_job("brj-1", "t", 5000)
        assert mod._SQS.send_message.call_args.kwargs["DelaySeconds"] == 900
