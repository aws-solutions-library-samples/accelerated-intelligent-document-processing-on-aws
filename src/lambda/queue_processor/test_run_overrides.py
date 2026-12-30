# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The queue processor gives a run the overrides its plan carries, and no others.

A routing rule's run_from action can change settings for the run it asks for. The
plan of that run (kind ``routing_rerun``) carries them, and the queue processor,
which every execution passes through, puts them on the document the run starts
from. A run whose plan carries none starts without them, even when the document
read from its row still has an earlier run's: a later manual reprocess runs
under the profile's own settings.
"""

import json
import logging

from test_idempotent_start import (  # noqa: F401 - pytest fixture
    MESSAGE_ID,
    _record,
    index_module,
)

from idp_common.run_plan.models import RunKind, RunPlan, encode

ESCALATION = {"extraction.model": "us.anthropic.claude-sonnet-4-6"}


def _planned(plan):
    record = _record(message_id=MESSAGE_ID)
    record["messageAttributes"] = {
        "RunPlan": {"stringValue": encode(plan), "dataType": "String"}
    }
    return record


def _started_with(index_module, overrides):  # noqa: F811
    """The document as the execution input and the row write after the start saw it."""
    document = index_module._doc
    document.config_overrides = overrides
    document.to_dict = lambda: {
        "id": document.id,
        "overrides": document.config_overrides,
    }
    return document


def _input_document(index_module):  # noqa: F811
    return json.loads(index_module.sfn.start_execution.call_args.kwargs["input"])[
        "document"
    ]


class TestTheRunsOverrides:
    def test_a_routing_rerun_plan_puts_its_overrides_on_the_document(
        self,
        index_module,  # noqa: F811
    ):
        _started_with(index_module, None)
        plan = RunPlan(
            kind=RunKind.ROUTING_RERUN, start="extraction", overrides=ESCALATION
        )

        index_module.process_message(_planned(plan))

        assert _input_document(index_module)["overrides"] == ESCALATION
        # The row write after the start records them.
        (written,), _ = index_module.document_service.update_document.call_args
        assert written.config_overrides == ESCALATION

    def test_a_later_run_starts_without_an_earlier_runs_overrides(
        self,
        index_module,  # noqa: F811
    ):
        """A reprocess of a document whose row still has them: none reach the run,
        and the row write removes them (``{}``)."""
        _started_with(index_module, dict(ESCALATION))
        plan = RunPlan(kind=RunKind.REPROCESS, start="extraction")

        index_module.process_message(_planned(plan))

        assert _input_document(index_module)["overrides"] == {}
        (written,), _ = index_module.document_service.update_document.call_args
        assert written.config_overrides == {}

    def test_an_unplanned_run_starts_without_them_too(self, index_module):  # noqa: F811
        _started_with(index_module, dict(ESCALATION))

        index_module.process_message(_record())

        assert _input_document(index_module)["overrides"] == {}

    def test_a_document_that_never_had_any_is_left_as_it_is(
        self,
        index_module,  # noqa: F811
    ):
        _started_with(index_module, None)

        index_module.process_message(
            _planned(RunPlan(kind=RunKind.REPROCESS, start="extraction"))
        )

        assert _input_document(index_module)["overrides"] is None

    def test_the_log_names_the_keys_only(self, index_module, caplog):  # noqa: F811
        _started_with(index_module, None)
        plan = RunPlan(
            kind=RunKind.ROUTING_RERUN, start="extraction", overrides=ESCALATION
        )

        with caplog.at_level(logging.INFO):
            index_module.process_message(_planned(plan))

        logged = [record.getMessage() for record in caplog.records]
        assert any(m.endswith(": extraction.model") for m in logged)
        assert not [m for m in logged if "claude-sonnet" in m]
