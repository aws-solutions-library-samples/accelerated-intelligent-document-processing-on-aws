# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Pipeline mode assembly says when the routing tables after the section map
run (``post_extraction_routing: true``).

The state machine's ``CheckPostExtractionRouting`` reads it, so a profile with no
enabled ``post_extraction`` table invokes nothing after the section map, and a
Test Studio document, which Review Routing does not route, invokes nothing
either. The key is absent otherwise, so such a profile's answer is the one the
step gave before tables at hook points existed (the feature-off goldens hold it).
"""

from __future__ import annotations

import pytest

from tests.unit.lambdas._assembly import run_pipeline, section_result
from tests.unit.lambdas._review_env import config, document, section

pytestmark = pytest.mark.unit


def _profile(*tables):
    cfg = config()
    return cfg.model_copy(
        update={
            "routing": cfg.routing.model_copy(
                update={"tables": [*cfg.routing.tables, *tables]}
            )
        }
    )


def _table(**over):
    from idp_common.config.routing_models import RoutingTable

    fields = {"id": "after-sections", "stage": "post_extraction", "rules": []}
    return RoutingTable(**{**fields, **over})


def _run(env, cfg, base=None):
    one = section(env, "1")
    return run_pipeline(
        env.store,
        base or document(),
        [section_result(one)],
        cfg=cfg,
        routing_step=True,
    )


class TestThePostExtractionRoutingFlag:
    def test_an_enabled_table_there_runs(self, review_env):
        assert _run(review_env, _profile(_table()))["post_extraction_routing"] is True

    def test_the_key_is_absent_when_nothing_runs(self, review_env):
        assert "post_extraction_routing" not in _run(review_env, _profile())

    def test_a_profile_with_none_there_runs_nothing(self, review_env):
        assert _run(review_env, _profile()).get("post_extraction_routing") is None

    def test_a_table_that_is_off_runs_nothing(self, review_env):
        cfg = _profile(_table(enabled=False))

        assert _run(review_env, cfg).get("post_extraction_routing") is None

    def test_a_table_at_another_stage_runs_nothing_here(self, review_env):
        cfg = _profile(_table(stage="post_ocr"))

        assert _run(review_env, cfg).get("post_extraction_routing") is None

    def test_a_test_studio_document_runs_nothing(self, review_env):
        base = document()
        base.test_set_id = "ts-1"

        response = _run(review_env, _profile(_table()), base)

        assert "post_extraction_routing" not in response
