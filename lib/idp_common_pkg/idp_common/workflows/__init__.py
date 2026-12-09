# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflows: policy-derived processes that run documents, decisions and people as a case.

``models`` holds the ``idp-workflow/1`` definition format and the ``idp-ruleset/1`` rule
set format, with their JSON Schemas; ``dmn_guard`` refuses DMN models that name code;
``decision`` applies a decision step's required-output rules to the DMN engine's answer.
Decisions are evaluated by the ``kie`` engine in ``idp_common.decision_tables``.
``compiler`` turns an approved revision into a Step Functions state machine, ``runtime``
creates it and starts cases on it, ``steps`` is what its Lambda-backed states do, and
``tasks`` holds the ids and tokens of the human tasks a ``human_task`` step waits on.

Names are loaded on first use, so importing this package costs nothing. See ``README.md``
and ``docs/workflows-design.md``.
"""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .decision import evaluate_decision_step as evaluate_decision_step
    from .models import RuleSet as RuleSet
    from .models import WorkflowDefinition as WorkflowDefinition
    from .models import parse_definition as parse_definition
    from .models import parse_rule_set as parse_rule_set

_LAZY = {
    "WorkflowDefinition": "models",
    "RuleSet": "models",
    "parse_definition": "models",
    "parse_rule_set": "models",
    "evaluate_decision_step": "decision",
}


def __getattr__(name: str):
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.{module}"), name)


__all__ = [
    "RuleSet",
    "WorkflowDefinition",
    "evaluate_decision_step",
    "parse_definition",
    "parse_rule_set",
]
