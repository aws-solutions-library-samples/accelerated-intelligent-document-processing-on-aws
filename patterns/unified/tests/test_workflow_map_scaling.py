# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The section Maps run INLINE up to a size, and DISTRIBUTED above it (#2498).

**The rule: a Map whose item count the document sets is DISTRIBUTED with STANDARD
child executions, or INLINE behind a size gate that sends every larger count to its
DISTRIBUTED twin.** An INLINE Map adds every iteration's events to the execution
that holds it, which fails at 25,000 history events, and its result array to that
execution's state, which fails at 256 KiB. The section loop was INLINE with no gate:
about 31 events per section put the ceiling near 800 sections, and a 1,508-page
document classified into 912 sections failed after about 780 of them.

The gate keeps an ordinary document on the INLINE Map, with one execution history,
no Map Run and no S3 export. ``test_the_threshold_keeps_the_inline_branch_inside_
both_limits`` derives the threshold from the two limits rather than trusting it.

The two twins of each pair must stay in step, so the DISTRIBUTED processor is
asserted to be exactly ``distributed_processor()`` of the INLINE one: the same
states, renamed with ``CHILD_WORD`` because a state machine may not hold two states
of one name, and reading the execution context from the child's input because
inside a child execution ``$$.Execution`` is the child's own. Change one processor
and the other must change with it.

Pure JSON and YAML parsing, plus one ``Document.compress`` with S3 stubbed: nothing
here reaches AWS.
"""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock, patch

import pytest
import yaml
from _workflow_definition import (
    PATTERN_ROOT,
    all_states,
    child_scoped,
    distributed_processor,
    is_distributed,
    load_definition,
    strings,
)

RULE = (
    "#2498: a Map whose item count the document sets runs DISTRIBUTED with STANDARD "
    "child executions, or INLINE behind a size gate that sends larger counts to its "
    "DISTRIBUTED twin"
)

DEFINITION = load_definition()
STATES = all_states(DEFINITION)
TOP = DEFINITION["States"]
MAPS = {q: s for q, s in STATES.items() if s.get("Type") == "Map"}

#: Each INLINE section Map, its DISTRIBUTED twin, the Pass that counts its items and
#: the Choice that routes on the count.
PAIRS = {
    "ProcessSections": (
        "ProcessSectionsDistributed",
        "SetSectionCount",
        "CheckSectionCount",
    ),
    "ValidatePolicyRulesBySection": (
        "ValidatePolicyRulesBySectionDistributed",
        "SetPolicyRuleSectionCount",
        "CheckPolicyRuleSectionCount",
    ),
}
TWINS = {inline: pair[0] for inline, pair in PAIRS.items()}

#: The handler that reads each section Map result, by the key the result lands at.
EXPORT_READERS = {
    "ExtractionResults": "processresults_function/index.py",
    "RuleValidationResults": "rule-validation-orchestration-function/index.py",
}

HISTORY_LIMIT = 25_000
PAYLOAD_LIMIT = 256 * 1024


def _processor(state):
    return state.get("ItemProcessor") or state.get("Iterator") or {}


def _mode(state):
    return (_processor(state).get("ProcessorConfig") or {}).get("Mode", "INLINE")


def _threshold(inline: str) -> int:
    _, _, choice = PAIRS[inline]
    (rule,) = TOP[choice]["Choices"]
    return rule["NumericGreaterThan"]


def _ways_in(name: str) -> set[str]:
    return {
        other_name
        for other_name, other in TOP.items()
        if name
        in [other.get("Next"), other.get("Default")]
        + [rule.get("Next") for rule in other.get("Choices") or []]
    }


def test_the_maps_this_rule_is_about_are_found():
    """Non-vacuity: both pairs, and the shard Map in each section processor."""
    for inline, twin in TWINS.items():
        assert {inline, twin} <= set(MAPS)
    assert "ProcessSections.ExtractionShardMap" in MAPS
    assert "ProcessSectionsDistributed.ChildExtractionShardMap" in MAPS


@pytest.mark.parametrize("qualified", sorted(MAPS))
def test_every_map_is_distributed_or_behind_its_size_gate(qualified):
    state = MAPS[qualified]
    if _mode(state) == "DISTRIBUTED":
        config = _processor(state)["ProcessorConfig"]
        assert config.get("ExecutionType") == "STANDARD", (
            f"{qualified} runs {config.get('ExecutionType')} children. {RULE}: an "
            "iteration runs Lambdas of up to 900 s with retry ladders, and an EXPRESS "
            "child execution stops at 5 minutes."
        )
        return
    assert qualified in PAIRS, (
        f"{qualified} is INLINE with no size gate. {RULE}: an INLINE Map adds every "
        "iteration's events to the execution that holds it, so a document with "
        "enough items exhausts that execution's 25,000-event history."
    )
    _, _, choice = PAIRS[qualified]
    assert _ways_in(qualified) == {choice}
    assert TOP[choice]["Default"] == qualified


@pytest.mark.parametrize("inline", sorted(PAIRS))
def test_the_gate_counts_the_items_the_maps_iterate(inline):
    twin, set_count, choice = PAIRS[inline]
    items = MAPS[inline]["ItemsPath"]
    assert MAPS[twin]["ItemsPath"] == items
    ((key, count),) = TOP[set_count]["Parameters"].items()
    assert count == f"States.ArrayLength({items})"
    (rule,) = TOP[choice]["Choices"]
    assert rule["Variable"] == f"{TOP[set_count]['ResultPath']}.{key[:-2]}"
    assert rule["Next"] == twin
    assert TOP[set_count]["Next"] == choice
    assert _ways_in(choice) == {set_count}
    assert _ways_in(twin) == {choice}
    assert _ways_in(set_count), f"nothing reaches {set_count}"


@pytest.mark.parametrize("inline", sorted(PAIRS))
def test_the_twins_hand_on_the_same_result_to_the_same_state(inline):
    """Downstream reads one path whichever twin ran."""
    twin = TWINS[inline]
    for field in ("ResultPath", "Next", "MaxConcurrency"):
        assert MAPS[twin][field] == MAPS[inline][field], field


@pytest.mark.parametrize("inline", sorted(PAIRS))
def test_the_distributed_processor_is_the_inline_one_made_a_child(inline):
    """The two processors cannot drift apart: one is a function of the other."""
    twin = TWINS[inline]
    expected = distributed_processor(_processor(MAPS[inline]))
    actual = {k: v for k, v in _processor(MAPS[twin]).items() if k != "ProcessorConfig"}
    assert actual == expected, (
        f"{twin}'s processor is not {inline}'s with each state name given the Child "
        "word and the execution context read from the child's input. Edit both "
        "together: patterns/unified/tests/_workflow_definition.py:"
        "distributed_processor() is the exact transformation."
    )


@pytest.mark.parametrize("inline", sorted(PAIRS))
def test_the_distributed_item_selector_only_adds_the_execution_context(inline):
    inline_selector = MAPS[inline]["ItemSelector"]
    twin_selector = MAPS[TWINS[inline]]["ItemSelector"]
    added = set(twin_selector) - set(inline_selector)
    assert {k: twin_selector[k] for k in inline_selector} == inline_selector
    assert added <= {"execution_input.$"}
    reads_input = any(
        "$$.Execution.Input.execution_input" in v
        for v in strings(_processor(MAPS[TWINS[inline]]))
    )
    assert reads_input == ("execution_input.$" in added)


@pytest.mark.parametrize("inline", sorted(PAIRS))
def test_failure_ends_the_document_on_both_twins(inline):
    """INLINE fails with the section's error; DISTRIBUTED ends at a named Fail."""
    state = MAPS[inline]
    assert "Catch" not in state and "Retry" not in state
    twin = MAPS[TWINS[inline]]
    assert twin.get("ToleratedFailurePercentage") == 0
    for field in (
        "ToleratedFailureCount",
        "ToleratedFailureCountPath",
        "ToleratedFailurePercentagePath",
        "Retry",
    ):
        assert field not in twin, f"{TWINS[inline]} sets {field}"
    catchers = twin.get("Catch") or []
    assert [c["ErrorEquals"] for c in catchers] == [
        ["States.ExceedToleratedFailureThreshold"]
    ]
    target = TOP[catchers[0]["Next"]]
    assert target["Type"] == "Fail" and "CausePath" in target


@pytest.mark.parametrize("inline", sorted(PAIRS))
def test_only_the_distributed_twin_exports_its_results(inline):
    assert "ResultWriter" not in MAPS[inline]
    writer = MAPS[TWINS[inline]].get("ResultWriter")
    assert writer, f"{TWINS[inline]} holds its result array in the state"
    assert writer["Resource"] == "arn:${Partition}:states:::s3:putObject"
    assert writer["Parameters"]["Bucket"] == "${WorkingBucket}"
    assert writer["Parameters"]["Prefix"].startswith("map_results/")
    assert "WriterConfig" not in writer, (
        "idp_common.s3.read_map_results parses the default export, whose entries "
        "carry each child's Output as a JSON string; a WriterConfig changes that shape"
    )


def test_every_section_map_result_is_read_through_the_reader():
    """The step after each pair reads an inline list or an export the same way."""
    assert {MAPS[i]["ResultPath"][2:] for i in PAIRS} == set(EXPORT_READERS)
    for key, source in EXPORT_READERS.items():
        text = (PATTERN_ROOT / "src" / source).read_text(encoding="utf-8")
        call = re.search(r"read_map_results\(\s*event\.get\(\"(\w+)\"\)", text)
        assert call and call.group(1) == key, (
            f"{source} does not read {key} through read_map_results"
        )


def _execution_reads(state):
    """Every context-object path a state reads, outside its ``Comment`` prose."""
    fields = {k: v for k, v in state.items() if k != "Comment"}
    for key in ("Choices", "Catch", "Retry"):
        if key in fields:
            fields[key] = [
                {k: v for k, v in item.items() if k != "Comment"}
                for item in fields[key]
            ]
    return [
        path
        for value in strings(fields)
        for path in re.findall(r"\$\$\.Execution[\w.\[\]]*", value)
    ]


@pytest.mark.parametrize(
    "owner", sorted(q for q, s in MAPS.items() if is_distributed(s))
)
def test_a_child_reads_the_document_execution_from_its_own_input(owner):
    """Inside a child execution, ``$$.Execution`` is the child's own.

    Its ``Id`` is the child's ARN and its ``Input`` is the Map's ItemSelector output,
    so ``$$.Execution.Input.runPlan`` is absent there and a plan read would quietly
    see a run without a plan. A state in the child may read ``$$.Execution`` only as
    ``$$.Execution.Input.<key>`` for a key its Map's ItemSelector sets.
    """
    carried = {key.removesuffix(".$") for key in MAPS[owner].get("ItemSelector") or {}}
    offenders = []
    for qualified, scope in child_scoped(DEFINITION).items():
        if scope != owner:
            continue
        for path in _execution_reads(STATES[qualified]):
            match = re.fullmatch(r"\$\$\.Execution\.Input\.(\w+).*", path)
            if not match or match.group(1) not in carried:
                offenders.append(f"{qualified}: {path}")
    assert not offenders, "\n  ".join(offenders)


def test_the_section_children_do_read_what_their_map_carries():
    """Non-vacuity for the test above."""
    reads = {
        path
        for qualified, scope in child_scoped(DEFINITION).items()
        if scope == "ProcessSectionsDistributed"
        for path in _execution_reads(STATES[qualified])
    }
    assert "$$.Execution.Input.execution_arn" in reads
    assert any(p.startswith("$$.Execution.Input.execution_input") for p in reads)


def _events(state) -> int:
    """History events one state writes, with every retrier exhausted.

    Entry and exit are two; a task attempt is three more (scheduled, started, and
    succeeded or failed); a DISTRIBUTED Map writes its Map Run's start and end,
    twice per retry, and none of its iterations.
    """
    retries = sum(r.get("MaxAttempts", 3) for r in state.get("Retry") or [])
    if state["Type"] == "Task":
        return 2 + 3 * (1 + retries)
    if state["Type"] == "Map":
        assert is_distributed(state), "an INLINE Map has no fixed event count"
        return 2 + 2 * (1 + retries)
    return 2


def _longest_path(states: dict, start: str) -> int:
    """The most events one pass from ``start`` can write, every retrier exhausted."""
    memo: dict[str, int] = {}

    def visit(name: str) -> int:
        if name not in memo:
            state = states[name]
            ways = [state.get("Next"), state.get("Default")]
            ways += [r.get("Next") for r in state.get("Choices") or []]
            ways += [c.get("Next") for c in state.get("Catch") or []]
            memo[name] = _events(state) + max(
                (visit(w) for w in ways if isinstance(w, str)), default=0
            )
        return memo[name]

    return visit(start)


def _per_iteration(name: str) -> int:
    """One iteration's events: its start and end, and its longest path."""
    processor = _processor(MAPS[name])
    return 2 + _longest_path(processor["States"], processor["StartAt"])


def _rest_of_the_execution() -> int:
    """Every top-level state outside the section Maps, each with every retrier
    exhausted. Exclusive branches are all counted, so this is an upper bound."""
    section_maps = set(PAIRS) | set(TWINS.values())
    return 2 + sum(
        _events(state) for name, state in TOP.items() if name not in section_maps
    )


def _section_result(section_id: str, key: str, bucket: str) -> dict:
    """One section's Map result, as a section step returns it."""
    from idp_common.models import Document, Section, Status

    document = Document(
        id=key,
        input_bucket=bucket,
        input_key=key,
        output_bucket=bucket,
        status=Status.ASSESSING,
        num_pages=9999,
        config_version="a-configuration-version-name",
        config_revision=9999,
        sections=[Section(section_id=section_id, classification="c", page_ids=["1"])],
    )
    with patch("boto3.client", return_value=MagicMock()):
        wrapper = document.compress(bucket, f"rule_validation_skip_{section_id}")
    return {"document": wrapper, "section_id": section_id}


def test_the_threshold_keeps_the_inline_branch_inside_both_limits():
    """The derivation of the threshold, from the two limits an INLINE Map spends.

    **History.** One INLINE iteration writes its start and end plus its longest
    path, and every retrier on that path is taken to be exhausted: about 180 events
    for an extraction section and about 50 for a rule-validation section, against
    about 31 and 9 when nothing retries. Both Maps run in one execution, beside every
    other state of it, which is also counted with every retrier exhausted and every
    exclusive branch included. So the bound holds even for the run in which every
    section of a document at the threshold retries as long as it may.

    **Payload.** A section result is the compressed document reference a section
    step returns, sized with a 63-character bucket name and a 200-character object
    key, near the longest a deployment uses, and both arrays are held when rule
    validation runs. Half of the 256 KiB is reserved for the rest of the state: the
    document references every earlier step leaves there, each carrying the
    section-id list.

    The threshold is a round count both bounds admit.
    """
    threshold = _threshold("ProcessSections")
    assert _threshold("ValidatePolicyRulesBySection") == threshold

    per_section_events = _per_iteration("ProcessSections") + _per_iteration(
        "ValidatePolicyRulesBySection"
    )
    history_bound = (HISTORY_LIMIT - _rest_of_the_execution()) // per_section_events

    one_result = len(json.dumps(_section_result("9999", "k" * 200, "b" * 63)))
    payload_bound = (PAYLOAD_LIMIT // 2) // (2 * one_result)

    assert threshold <= history_bound, (
        f"{threshold} sections can write {threshold * per_section_events} events in "
        f"the section Maps alone; the history admits {history_bound}"
    )
    assert threshold <= payload_bound, (
        f"{threshold} sections hold {threshold * 2 * one_result} bytes of results; "
        f"half the payload limit admits {payload_bound}"
    )
    assert threshold >= 50, "a threshold this low sends ordinary documents to a Map Run"


def test_one_sections_child_history_stays_far_below_the_limit():
    """A section's child execution has a few hundred events at most, at any size.

    The shards of a sharded section are child executions of ``ChildExtractionShardMap``
    in turn, so the bound does not depend on the shard count.
    """
    for twin in TWINS.values():
        assert _per_iteration(twin) < HISTORY_LIMIT // 25, twin


class _CfnLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that keeps CloudFormation short-form tags as data."""


def _tag(loader, tag, node):
    if isinstance(node, yaml.ScalarNode):
        return {tag: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {tag: loader.construct_sequence(node, deep=True)}
    return {tag: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


def _state_machine_statements() -> list[dict]:
    text = (PATTERN_ROOT / "template.yaml").read_text(encoding="utf-8")
    template = yaml.load(text, Loader=_CfnLoader)  # nosec B506 - SafeLoader subclass
    policies = template["Resources"]["DocumentProcessingStateMachine"]["Properties"][
        "Policies"
    ]
    return [
        statement
        for policy in policies
        if isinstance(policy, dict) and "Statement" in policy
        for statement in policy["Statement"]
    ]


def _actions(statement: dict) -> set[str]:
    actions = statement.get("Action")
    return {actions} if isinstance(actions, str) else set(actions or [])


def _resources(statement: dict) -> list:
    resources = statement.get("Resource")
    return resources if isinstance(resources, list) else [resources]


def test_the_role_may_write_the_export_with_a_multipart_upload():
    """The two multipart actions, on exactly the prefix the ResultWriters use."""
    prefixes = {
        MAPS[twin]["ResultWriter"]["Parameters"]["Prefix"].split("/")[0]
        for twin in TWINS.values()
    }
    assert prefixes == {"map_results"}
    statements = _state_machine_statements()
    grants = [
        s
        for s in statements
        if {"s3:ListMultipartUploadParts", "s3:AbortMultipartUpload"} <= _actions(s)
    ]
    assert len(grants) == 1, grants
    (grant,) = grants
    assert grant["Effect"] == "Allow"
    assert _resources(grant) == [
        {"Sub": "arn:${AWS::Partition}:s3:::${WorkingBucket}/map_results/*"}
    ]
    assert any(
        {"s3:PutObject", "s3:GetObject"} <= _actions(s)
        and {"Sub": "arn:${AWS::Partition}:s3:::${WorkingBucket}/*"} in _resources(s)
        for s in statements
    )


def test_the_role_may_use_the_bucket_key_only_through_s3():
    grants = [
        s for s in _state_machine_statements() if "kms:GenerateDataKey" in _actions(s)
    ]
    assert len(grants) == 1, grants
    (grant,) = grants
    assert grant["Effect"] == "Allow"
    assert _actions(grant) == {"kms:GenerateDataKey", "kms:Encrypt", "kms:Decrypt"}
    assert _resources(grant) == [{"Ref": "CustomerManagedEncryptionKeyArn"}]
    assert grant["Condition"] == {
        "StringLike": {"kms:ViaService": {"Sub": "s3.${AWS::Region}.${AWS::URLSuffix}"}}
    }
