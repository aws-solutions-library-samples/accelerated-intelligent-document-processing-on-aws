# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``DecisionModelSectionLabeler.label`` states its client's retry verdict itself.

A failure the decision-model client reports as ``retry_later`` (the request never ran)
leaves ``label`` as ``TransientError``, with the client's exception as its cause, and
any other failure leaves it unchanged. ``ClassificationService`` documents that
contract where it calls the labeler. The service would also retry the step without
it, because ``is_transient_error`` reads ``retry_later`` from the exception, so only
a test of ``label`` itself notices if the conversion is lost (#3182).
"""

import pytest

from idp_common.classification.decision_model_labeler import (
    DecisionModelSectionLabeler,
)
from idp_common.decision_model import DecisionModelUnavailable
from idp_common.utils.transient_errors import TransientError
from tests.unit.classification.test_decision_model_section_classification import (
    _service,
)
from tests.unit.classification.test_split_then_classify import _document

pytestmark = pytest.mark.unit


class _FailingClient:
    def __init__(self, error):
        self.error = error

    def decide(self, request, context):
        raise self.error


def _label_with(error):
    service = _service(decision_model={"input": "text"})
    section_cfg = (
        service.config.classification.split_then_classify.section_classification
    )
    labeler = DecisionModelSectionLabeler(service, section_cfg)
    labeler._client = _FailingClient(error)
    return labeler.label(
        _document(1),
        {"1": "page text"},
        ["1"],
        "segment 1",
        llm_label=lambda: pytest.fail("the LLM is not called on a failure"),
    )


def test_a_request_that_never_ran_is_raised_as_transient():
    error = DecisionModelUnavailable("throttled", retry_later=True)

    with pytest.raises(TransientError) as caught:
        _label_with(error)

    assert caught.value.__cause__ is error


def test_a_request_that_may_have_run_is_raised_unchanged():
    error = DecisionModelUnavailable("read timeout", retry_later=False)

    with pytest.raises(DecisionModelUnavailable) as caught:
        _label_with(error)

    assert caught.value is error
