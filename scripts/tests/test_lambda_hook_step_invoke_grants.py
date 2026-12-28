# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The functions behind the hook settings #2604, #2606 and #2608 added may invoke a hook.

Evaluation, rule validation, rule generation, discovery and Chat with Document take
``model: LambdaHook``. ``BedrockClient`` then invokes a ``GENAIIDP-`` function
directly, so a function that runs one of those steps without
``lambda:InvokeFunction`` on ``GENAIIDP-*`` accepts the configuration and fails the
call with ``AccessDeniedException``. Each grant here is paired with the Deny on
functions tagged ``idp:api-resolver`` that every ``GENAIIDP-*`` grant carries
(``test_resolver_invoke_grants.py`` holds that side).

``test_decision_model_invoke_grants.py`` derives its set from the pipeline
services' names; these steps run in other templates and through other services,
so the set is listed, one entry per function, with the step it runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO = Path(__file__).resolve().parents[2]
GRANT_RESOURCE = "function:GENAIIDP-*"

#: (template, logical id) -> the hookable step the function runs.
FUNCTIONS = {
    ("patterns/unified/template.yaml", "EvaluationFunction"): "evaluation.llm_method",
    ("patterns/unified/template.yaml", "RuleValidationFunction"): (
        "rule_validation.fact_extraction"
    ),
    ("patterns/unified/template.yaml", "RuleValidationOrchestrationFunction"): (
        "rule_validation.rule_validation_orchestrator, and Z3 value extraction"
    ),
    ("nested/api-resolvers/template.yaml", "ConfigurationResolverFunction"): (
        "rule_validation.z3_rule_translator (generateRuleJson)"
    ),
    ("nested/api-resolvers/template.yaml", "DiscoveryUploadResolverFunction"): (
        "discovery.auto_split (section auto-detection)"
    ),
    ("template.yaml", "DiscoveryProcessorFunction"): (
        "discovery.without_ground_truth, with_ground_truth, rules"
    ),
    ("nested/multi-doc-discovery/template.yaml", "MultiDocDiscoverySaveFunction"): (
        "discovery.multi_document reflection report"
    ),
    ("nested/multi-doc-discovery/template.yaml", "MultiDocDiscoveryEmbedFunction"): (
        "discovery.multi_document.embedding_model_id (embed requests)"
    ),
    # Chat with Document (#2608): the REST path's asynchronous processor, and the
    # streaming Function URL, which runs the vendored copy of the same processor.
    ("template.yaml", "ChatWithDocumentProcessorFunction"): "chat (REST path)",
    ("template.yaml", "ChatStreamProcessorFunction"): "chat (streaming path)",
}


class _CfnLoader(_YamlLoaderBase):
    """Reads CloudFormation's short-form tags as plain values."""


def _any_tag(loader, _suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CfnLoader.add_multi_constructor("!", _any_tag)


def _statements(template: str, name: str):
    resources = yaml.load(
        (REPO / template).read_text(encoding="utf-8"), Loader=_CfnLoader
    )["Resources"]
    assert name in resources, f"{template} has no {name}"
    for policy in resources[name].get("Properties", {}).get("Policies") or []:
        if isinstance(policy, dict):
            for statement in policy.get("Statement") or []:
                if isinstance(statement, dict):
                    yield statement


def _as_list(value):
    return value if isinstance(value, list) else [value]


@pytest.mark.unit
@pytest.mark.parametrize(
    "template,name", sorted(FUNCTIONS), ids=[n for _, n in sorted(FUNCTIONS)]
)
def test_the_function_may_invoke_a_hook_and_no_api_resolver(template, name):
    statements = list(_statements(template, name))
    allow = [
        s
        for s in statements
        if s.get("Effect") == "Allow"
        and "lambda:InvokeFunction" in _as_list(s.get("Action"))
        and any(GRANT_RESOURCE in str(r) for r in _as_list(s.get("Resource")))
    ]
    assert allow, (
        f"{name} runs {FUNCTIONS[(template, name)]}, which can be set to a "
        "LambdaHook, but has no lambda:InvokeFunction on GENAIIDP-*"
    )
    assert all("${AWS::Partition}" in str(s["Resource"]) for s in allow)
    deny = [
        s
        for s in statements
        if s.get("Effect") == "Deny"
        and "lambda:InvokeFunction" in _as_list(s.get("Action"))
        and "idp:api-resolver" in str(s.get("Condition"))
    ]
    assert deny, f"{name}'s GENAIIDP-* grant is not paired with the API-resolver Deny"
