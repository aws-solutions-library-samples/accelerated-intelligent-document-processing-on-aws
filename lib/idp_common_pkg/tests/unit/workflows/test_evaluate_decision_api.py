# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``evaluateDecision`` names the model it evaluates to the engine.

The engine finds a model by the namespace and name on its ``definitions`` element and,
when told neither, takes the first model it compiled. So the operation sends the
identity of the model the caller keyed, and refuses a request with several models that
does not say which one it means.
"""

import pytest

from idp_common.decision_tables.kie import KieEngine
from idp_common.workflows import api as wf

from .conftest import RecordedEngine, golden, model

pytestmark = pytest.mark.unit

PAYABLE_NS = "urn:idp:workflows:test:payable"
OTHER_NS = "urn:idp:workflows:test:other"


def _other() -> str:
    """payable.dmn under another namespace and definitions name."""
    xml = model("payable.dmn")
    xml = xml.replace(' name="payable"', ' name="other"', 1)
    return xml.replace(PAYABLE_NS, OTHER_NS)


def _api(recorded: RecordedEngine) -> wf.Api:
    engine = KieEngine(invoke=recorded)
    # evaluateDecision reads neither store.
    return wf.Api(cases=None, definitions=None, evaluate=engine.evaluate_model)  # type: ignore[arg-type]


def _evaluate(recorded: RecordedEngine, **args):
    case = golden("claim-b-complete")
    args.setdefault("context", case["request"]["context"])
    args.setdefault("decisions", ["Payable amount"])
    return _api(recorded).evaluate_decision(None, args)  # type: ignore[arg-type]


def test_a_single_model_is_sent_by_its_definitions_name_not_its_key():
    recorded = RecordedEngine(golden("claim-b-complete")["response"])
    _evaluate(recorded, models={"cover": model("payable.dmn")})
    (request,) = recorded.requests
    assert request["modelName"] == "payable"
    assert request["namespace"] == PAYABLE_NS


def test_the_named_model_is_the_one_sent_when_there_are_several():
    recorded = RecordedEngine(golden("claim-b-complete")["response"])
    _evaluate(
        recorded,
        models={"payable": model("payable.dmn"), "edited": _other()},
        modelName="edited",
    )
    (request,) = recorded.requests
    assert request["modelName"] == "other"
    assert request["namespace"] == OTHER_NS


def test_several_models_without_a_model_name_are_refused_before_the_engine():
    recorded = RecordedEngine({"ok": True})
    with pytest.raises(wf.BadRequest, match="modelName is required"):
        _evaluate(
            recorded, models={"payable": model("payable.dmn"), "edited": _other()}
        )
    assert recorded.requests == []


@pytest.mark.parametrize("name", ["missing", 7, ""])
def test_a_model_name_that_is_not_a_key_is_refused(name):
    recorded = RecordedEngine({"ok": True})
    with pytest.raises(wf.BadRequest, match="modelName must be one of the keys"):
        _evaluate(recorded, models={"payable": model("payable.dmn")}, modelName=name)
    assert recorded.requests == []


def test_a_model_with_no_definitions_name_is_refused_naming_the_code():
    nameless = model("payable.dmn").replace(' name="payable"', "", 1)
    recorded = RecordedEngine({"ok": True})
    with pytest.raises(wf.ModelRefused, match="DMN model 'cover': NO_MODEL_NAME: "):
        _evaluate(recorded, models={"cover": nameless})
    assert recorded.requests == []


def test_two_models_sharing_an_identity_are_refused_naming_the_code():
    xml = model("payable.dmn")
    recorded = RecordedEngine({"ok": True})
    with pytest.raises(wf.ModelRefused, match="'b': DUPLICATE_MODEL_NAME: "):
        _evaluate(recorded, models={"a": xml, "b": xml}, modelName="a")
    assert recorded.requests == []
