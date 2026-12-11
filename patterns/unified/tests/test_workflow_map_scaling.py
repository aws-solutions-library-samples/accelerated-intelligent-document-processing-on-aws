# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Map in the workflow runs its iterations as child executions (#2498).

**The rule: a Map whose item count the document sets runs DISTRIBUTED, with
STANDARD child executions, and never INLINE.** An INLINE Map adds every
iteration's events to the execution that contains it, and a Standard execution
fails at 25,000 history events. ``ProcessSections`` was INLINE: about 31 events per
section put the ceiling near 800 sections, and a 1,508-page document classified into
912 sections failed after about 780 of them. Every Map in this definition iterates
a list the document sets (its sections, or the shards of one section), so the rule
is applied to every Map rather than to a list of the ones known today: a new Map
that is INLINE fails here on the day it is added.

The rest of this module holds the properties the change to DISTRIBUTED has to keep
or adds:

* each section Map still tolerates no failed section, keeps its concurrency, and
  has no Map-level retrier, as the INLINE Map did;
* its results are exported to S3 (``ResultWriter``) rather than held in the state,
  where an array of about 470 bytes per section passes the 256 KiB payload limit at
  around 500 sections, and the step after it reads that export;
* a state inside a child execution reads the document execution's ARN and input
  from the child's input, because there ``$$.Execution`` is the child's own;
* one section's child history stays far below 25,000 events in the worst case.

Pure JSON and text parsing: nothing here builds an AWS client.
"""

from __future__ import annotations

import re

import pytest
from _workflow_definition import (
    PATTERN_ROOT,
    all_states,
    child_scoped,
    is_distributed,
    load_definition,
    strings,
)

RULE = (
    "#2498: a Map whose item count the document sets runs DISTRIBUTED with STANDARD "
    "child executions, never INLINE"
)

DEFINITION = load_definition()
STATES = all_states(DEFINITION)
MAPS = {q: s for q, s in STATES.items() if s.get("Type") == "Map"}

#: The Maps that iterate the document's sections, and the list each one reads.
SECTION_MAPS = {
    "ProcessSections": "$.SectionItems.ids",
    "ValidatePolicyRulesBySection": "$.PolicyClassificationResult.document.sections",
}

#: The handler that reads each exported Map result, by the key the result lands at.
EXPORT_READERS = {
    "ExtractionResults": "processresults_function/index.py",
    "RuleValidationResults": "rule-validation-orchestration-function/index.py",
}

HISTORY_LIMIT = 25_000


def test_the_maps_this_rule_is_about_are_found():
    """Non-vacuity: the walk reaches both section Maps and the nested shard Map."""
    assert set(SECTION_MAPS) | {"ProcessSections.ExtractionShardMap"} <= set(MAPS)
    for name, items in SECTION_MAPS.items():
        assert MAPS[name]["ItemsPath"] == items, name


@pytest.mark.parametrize("qualified", sorted(MAPS))
def test_every_map_runs_distributed(qualified):
    state = MAPS[qualified]
    assert "Iterator" not in state, (
        f"{qualified} uses Iterator, which is INLINE only. {RULE}."
    )
    processor = state.get("ItemProcessor") or {}
    config = processor.get("ProcessorConfig") or {}
    assert config.get("Mode") == "DISTRIBUTED", (
        f"{qualified} is {config.get('Mode', 'INLINE')}. {RULE}: an INLINE Map adds "
        "every iteration's events to the execution that holds it, and a document with "
        "enough items exhausts that execution's 25,000-event history."
    )
    assert config.get("ExecutionType") == "STANDARD", (
        f"{qualified} runs {config.get('ExecutionType')} children. {RULE}: an "
        "iteration runs Lambdas of up to 900 s with retry ladders, and an EXPRESS "
        "child execution stops at 5 minutes."
    )


@pytest.mark.parametrize("name", sorted(SECTION_MAPS))
def test_a_section_map_tolerates_no_failed_section(name):
    """One failed section fails the Map, as one failed iteration failed it INLINE."""
    state = MAPS[name]
    assert state.get("ToleratedFailurePercentage") == 0, name
    for field in (
        "ToleratedFailureCount",
        "ToleratedFailureCountPath",
        "ToleratedFailurePercentagePath",
    ):
        assert field not in state, f"{name} sets {field}"


@pytest.mark.parametrize("name", sorted(SECTION_MAPS))
def test_a_section_map_keeps_its_concurrency_and_has_no_map_retrier(name):
    """What the INLINE Map did per document, unchanged by the move to DISTRIBUTED.

    Retrying a section Map would run every failed section's own retry ladder again
    (see ``ExtractionShardMap``'s retrier), and the INLINE Map never had one.
    """
    state = MAPS[name]
    assert state.get("MaxConcurrency") == 10, name
    assert "Retry" not in state, name


@pytest.mark.parametrize("name", sorted(SECTION_MAPS))
def test_a_section_map_failure_is_named(name):
    """A failed Map ends at a Fail state rather than a bare threshold error."""
    catchers = MAPS[name].get("Catch") or []
    assert [c["ErrorEquals"] for c in catchers] == [
        ["States.ExceedToleratedFailureThreshold"]
    ], name
    target = STATES[catchers[0]["Next"]]
    assert target["Type"] == "Fail" and "CausePath" in target, name


@pytest.mark.parametrize("name", sorted(SECTION_MAPS))
def test_a_section_map_exports_its_results(name):
    """The results go to S3, under the prefix the state machine role may write."""
    writer = MAPS[name].get("ResultWriter")
    assert writer, (
        f"{name} holds its result array in the state, which passes the 256 KiB "
        "payload limit at a few hundred sections"
    )
    assert writer["Resource"] == "arn:${Partition}:states:::s3:putObject"
    assert writer["Parameters"]["Bucket"] == "${WorkingBucket}"
    assert writer["Parameters"]["Prefix"].startswith("map_results/")
    assert "WriterConfig" not in writer, (
        "idp_common.s3.read_map_results parses the default export, whose entries "
        "carry each child's Output as a JSON string; a WriterConfig changes that shape"
    )
    template = (PATTERN_ROOT / "template.yaml").read_text(encoding="utf-8")
    assert "${WorkingBucket}/map_results/*" in template, (
        "the state machine role has no multipart-upload grant on the export prefix"
    )


def test_every_exported_result_is_read_through_the_export_reader():
    """Each step after a ResultWriter Map reads the export, not a list it expects."""
    exported = {
        state["ResultPath"][2:]: q
        for q, state in MAPS.items()
        if "ResultWriter" in state
    }
    assert set(exported) == set(EXPORT_READERS)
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
    return [v for v in strings(fields) if "$$.Execution" in v]


@pytest.mark.parametrize(
    "owner", sorted(q for q, s in MAPS.items() if is_distributed(s))
)
def test_a_child_reads_the_document_execution_from_its_own_input(owner):
    """Inside a child execution, ``$$.Execution`` is the child's own.

    Its ``Id`` is the child's ARN and its ``Input`` is the Map's ItemSelector output,
    so ``$$.Execution.Input.runPlan`` is absent there and a plan read would quietly
    see a run without a plan. A state in the child may read ``$$.Execution`` only
    as ``$$.Execution.Input.<key>`` for a key its Map's ItemSelector sets.
    """
    selector = MAPS[owner].get("ItemSelector") or {}
    carried = {key.removesuffix(".$") for key in selector}
    offenders = []
    for qualified, scope in child_scoped(DEFINITION).items():
        if scope != owner:
            continue
        for value in _execution_reads(STATES[qualified]):
            for path in re.findall(r"\$\$\.Execution[\w.\[\]]*", value):
                match = re.fullmatch(r"\$\$\.Execution\.Input\.(\w+).*", path)
                if not match or match.group(1) not in carried:
                    offenders.append(f"{qualified}: {path}")
    assert not offenders, (
        f"states inside {owner}'s child execution read the child's own context:\n  "
        + "\n  ".join(offenders)
    )


def test_the_section_map_carries_what_its_children_read():
    """Non-vacuity for the test above: the section children do read it."""
    reads = {
        path
        for qualified, scope in child_scoped(DEFINITION).items()
        if scope == "ProcessSections"
        for value in _execution_reads(STATES[qualified])
        for path in re.findall(r"\$\$\.Execution[\w.\[\]]*", value)
    }
    assert "$$.Execution.Input.execution_arn" in reads
    assert any(p.startswith("$$.Execution.Input.execution_input") for p in reads)


def _worst_case_events(states: dict) -> int:
    """An upper bound on the history events one pass over ``states`` can write.

    Every state is counted as though it ran, although the paths are exclusive, and
    every retrier as though it ran out. A state's entry and exit are two events; a
    task attempt is three more (scheduled, started, and succeeded or failed); a
    DISTRIBUTED Map writes its Map Run's start and end, twice per retry, and none of
    its iterations, which are child executions with histories of their own.
    """
    total = 2
    for state in states.values():
        retries = sum(r.get("MaxAttempts", 3) for r in state.get("Retry") or [])
        if state["Type"] == "Task":
            total += 2 + 3 * (1 + retries)
        elif state["Type"] == "Map":
            assert is_distributed(state), "an INLINE Map has no fixed bound here"
            total += 2 + 2 * (1 + retries)
        else:
            total += 2
    return total


def test_one_sections_child_history_stays_far_below_the_limit():
    """The bound that makes a section child safe at any document size.

    It does not depend on the number of shards: ``ExtractionShardMap`` is itself
    DISTRIBUTED, so each shard is a child execution of the section's child. The bound
    is a few hundred events against 25,000.
    """
    for name in SECTION_MAPS:
        bound = _worst_case_events(MAPS[name]["ItemProcessor"]["States"])
        assert bound < HISTORY_LIMIT // 25, f"{name}: {bound} events"
