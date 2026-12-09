# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The compiler: golden ASL, structure, bindings, and the checks approval relies on.

The golden file is the compiled claim workflow. After a deliberate compiler change,
regenerate it and review the diff::

    IDP_WORKFLOWS_REGENERATE_GOLDEN=1 pytest tests/unit/workflows/test_compiler.py
"""

import copy
import json
import os
from pathlib import Path

import pytest

from idp_common.workflows.compiler import (
    BRANCH_REFER,
    INFO_NOT_FOUND,
    REFER,
    RETRY,
    CompileError,
    compile,
    rewrite,
    state_machine_name,
    structural_problems,
)
from idp_common.workflows.models import (
    WorkflowDefinition,
    WorkflowFormatError,
    parse_definition,
    static_export_keys,
    unshipped_steps,
    validate_definition,
)

from .workflow_fixtures import (
    STEP_FUNCTION_ARN,
    claim_definition,
    for_each_definition,
)

pytestmark = pytest.mark.unit

GOLDEN = Path(__file__).resolve().parent / "golden" / "claim.asl.json"


def _compile(definition=None):
    return compile(
        parse_definition(definition or claim_definition()),
        step_function_arn=STEP_FUNCTION_ARN,
        state_machine_name="idp-wf-claim-r1",
    )


def _all_states(asl):
    for name, state in asl["States"].items():
        yield name, state
        for branch in state.get("Branches") or []:
            yield from _all_states(branch)


def test_the_claim_workflow_compiles_to_the_golden_asl():
    asl = _compile()
    text = json.dumps(asl, indent=2, ensure_ascii=False) + "\n"
    if os.environ.get("IDP_WORKFLOWS_REGENERATE_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == asl, (
        "the compiled ASL changed; regenerate the golden file and review the diff"
    )


def test_compiling_is_pure():
    assert _compile() == _compile()


def test_the_asl_is_structurally_sound():
    asl = _compile()
    assert asl["QueryLanguage"] == "JSONata" and asl["StartAt"] == "Start"
    assert structural_problems(asl) == []


def test_the_structural_check_can_fail():
    asl = _compile()
    broken = copy.deepcopy(asl)
    broken["States"]["route"]["Default"] = "nowhere"
    broken["States"]["orphan"] = {"Type": "Succeed"}
    problems = structural_problems(broken)
    assert any("'nowhere'" in p for p in problems)
    assert any("'orphan' is unreachable" in p for p in problems)
    inner = copy.deepcopy(asl)
    branch = inner["States"]["gather"]["Branches"][0]["States"]
    branch["totals.route"]["Default"] = "Refer"  # a top-level state, out of scope
    assert any("not in its scope" in p for p in structural_problems(inner))


def test_every_task_retries_transient_lambda_errors_and_catches_everything():
    for name, state in _all_states(_compile()):
        if state["Type"] != "Task":
            continue
        assert state["Retry"] == RETRY, name
        (retry,) = state["Retry"]
        assert retry["MaxAttempts"] >= 3
        assert "States.ALL" not in retry["ErrorEquals"]
        assert "States.TaskFailed" not in retry["ErrorEquals"]
        assert [c["ErrorEquals"] for c in state["Catch"]] == [["States.ALL"]], name
        assert state["Resource"] == STEP_FUNCTION_ARN


def test_a_step_task_sends_the_case_the_step_and_its_evaluated_expressions():
    states = _compile()["States"]
    task = states["assess"]
    arguments = task["Arguments"]
    assert arguments["caseId"] == "{% $context.caseId %}"
    assert arguments["context"] == "{% $context %}"
    assert arguments["kind"] == "decision" and arguments["stepId"] == "assess"
    # The static step carries no expression: Step Functions would evaluate it.
    assert "inputs" not in arguments["step"] and "export" not in arguments["step"]
    assert arguments["step"]["required"] == ["Payable amount"]
    assert "$context.inputs.billed" in arguments["args"]
    assert task["Next"] == "assess.route"
    assert task["Catch"][0]["Next"] == "assess.error"
    route = states["assess.route"]
    assert [c["Next"] for c in route["Choices"]] == ["apply", INFO_NOT_FOUND]
    assert route["Default"] == REFER


def test_an_export_merges_over_the_context_and_cannot_touch_runtime_keys():
    assign = _compile()["States"]["policy"]["Assign"]["context"]
    assert assign.startswith("{% $states.result.status = 'ok' ? $merge([$context, (")
    assert "{'policy': $states.result.output}" in assign
    assert "'caseId': $context.caseId" in assign
    assert "{'ruleSet': $states.result.output.ruleSet}" in assign
    assert assign.endswith(": $context %}")


def test_a_fork_gives_each_branch_its_own_variable_and_joins_their_writes():
    states = _compile()["States"]
    fork = states["gather"]
    assert fork["Type"] == "Parallel"
    variables = [
        branch["States"][branch["StartAt"]]["Assign"] for branch in fork["Branches"]
    ]
    # Each branch also has its own last-step variable, seeded from the outer one.
    assert variables == [
        {"ctx_1": "{% $context %}", "last_1": "{% $last_step %}"},
        {"ctx_2": "{% $context %}", "last_2": "{% $last_step %}"},
    ]
    totals = fork["Branches"][0]["States"]["totals"]
    assert totals["Arguments"]["exportKeys"] == ["totals"]
    assert totals["Arguments"]["context"] == "{% $ctx_1 %}"
    assert totals["Arguments"]["previousStepId"] == "{% $last_1 %}"
    assert totals["Assign"]["last_1"] == "totals"
    assert fork["Assign"]["last_step"] == "gather"
    join = fork["Assign"]["context"]
    assert "$states.result[0].exports, $states.result[1].exports" in join
    catches = [(c["ErrorEquals"], c["Next"]) for c in fork["Catch"]]
    assert catches == [
        (["Workflow.InfoNotFound"], INFO_NOT_FOUND),
        ([BRANCH_REFER], REFER),
        (["States.ALL"], "gather.error"),
    ]


def test_every_task_names_the_step_before_it():
    states = _compile()["States"]
    assert states["Start"]["Assign"]["last_step"] == ""
    assert states["policy"]["Arguments"]["previousStepId"] == "{% $last_step %}"
    assert states["policy"]["Assign"]["last_step"] == "policy"
    # A switch that exports sets it too, so its export is recorded under its id.
    assert states["route"]["Assign"]["last_step"] == "route"
    for name, state in _all_states(_compile()):
        if state["Type"] == "Task":
            assert "previousStepId" in state["Arguments"], name


def test_a_switch_applies_its_export_on_every_path():
    route = _compile()["States"]["route"]
    assert route["Type"] == "Choice"
    assert route["Choices"][0]["Condition"] == (
        "{% $boolean($context.coverage.covered = true) %}"
    )
    assert route["Choices"][0]["Assign"] == route["Assign"]
    assert "{'routed': true}" in route["Assign"]["context"]


def test_a_switch_with_no_default_refers_with_a_reason():
    definition = claim_definition()
    del definition["steps"][2]["default"]
    states = _compile(definition)["States"]
    assert states["route"]["Default"] == "route.nomatch"
    assert states["route.nomatch"]["Output"]["status"] == "refer"
    assert states["route.nomatch"]["Next"] == REFER


def test_the_workflow_refer_step_receives_refers_but_not_its_own_errors():
    definition = claim_definition()
    definition["refer"] = "decline"
    states = _compile(definition)["States"]
    assert states["assess.route"]["Default"] == "decline"
    assert states["assess.error"]["Next"] == "decline"
    assert states["decline"]["Catch"][0]["Next"] == "decline.error"
    assert states["decline.error"]["Next"] == REFER


@pytest.mark.parametrize(
    ("expression", "variable", "expected"),
    [
        ("{% $context.a %}", "context", "$context.a"),
        ("{% $input.policy_number %}", "context", "$context.inputs.policy_number"),
        (
            "{% $merge([$context, {'x': $output}]) %}",
            "ctx_3",
            "$merge([$ctx_3, {'x': $states.result.output}])",
        ),
        ("{% '$context' & $contexts %}", "ctx_1", "'$context' & $contexts"),
        ("{% $inputs %}", "context", "$inputs"),
    ],
)
def test_only_the_three_bindings_are_rewritten(expression, variable, expected):
    assert rewrite(expression, variable) == expected


def test_a_name_longer_than_step_functions_allows_is_refused():
    assert state_machine_name("idp", "claim", 3) == "idp-wf-claim-r3"
    with pytest.raises(CompileError, match="80"):
        state_machine_name("s" * 40, "w" * 40, 1)


def test_an_unshipped_step_compiles_to_a_refer():
    definition = claim_definition()
    definition["steps"].insert(
        1,
        {
            "id": "read-bill",
            "type": "collect_set",
            "correlateBy": "claim_number",
            "model": "ruleset:claim-assessment",
            "decision": "complete",
        },
    )
    parsed = parse_definition(definition)
    assert list(unshipped_steps(parsed)) == ["read-bill"]
    states = compile(
        parsed, step_function_arn=STEP_FUNCTION_ARN, state_machine_name="x"
    )["States"]
    assert states["read-bill"]["Type"] == "Pass"
    assert states["read-bill"]["Output"]["status"] == "refer"
    assert states["read-bill"]["Next"] == REFER
    assert (
        "policy.route" in states
        and states["policy.route"]["Choices"][0]["Next"] == "read-bill"
    )


def test_a_decision_with_for_each_compiles_to_an_inline_map_and_a_join():
    """One item task per item, in a Map that catches its failures, then the step's task
    over the items' results, with the route and the writes of any decision step."""
    parsed = parse_definition(for_each_definition())
    assert unshipped_steps(parsed) == {}
    asl = _compile(for_each_definition())
    assert structural_problems(asl) == []
    states = asl["States"]
    assert states["route"]["Choices"][0]["Next"] == "lines"
    names = list(states)
    at = names.index("lines")
    assert names[at : at + 4] == ["lines", "lines.join", "lines.route", "lines.error"]
    mapped = states["lines"]
    assert mapped["Type"] == "Map" and mapped["MaxConcurrency"] == 10
    assert mapped["Items"] == "{% $append([], ($context.inputs.lines)) %}"
    assert mapped["ItemSelector"] == {
        "index": "{% $states.context.Map.Item.Index %}",
        "value": "{% $states.context.Map.Item.Value %}",
    }
    processor = mapped["ItemProcessor"]
    assert processor["ProcessorConfig"] == {"Mode": "INLINE"}
    assert processor["StartAt"] == "lines.item" and list(processor["States"]) == [
        "lines.item"
    ]
    item = processor["States"]["lines.item"]
    assert item["Type"] == "Task" and item["End"] is True and "Next" not in item
    assert item["Retry"] == RETRY and "Catch" not in item
    arguments = item["Arguments"]
    assert arguments["kind"] == "decision_item" and arguments["stepId"] == "lines"
    assert arguments["exportKeys"] == []
    assert arguments["args"]["index"] == "{% $states.input.index %}"
    inputs = arguments["args"]["inputs"]
    assert "'Billed amount': $states.input.value.billed" in inputs
    assert "$item" not in inputs and "$context.totals" in inputs
    assert arguments["step"]["required"] == ["Payable amount"]
    assert "forEach" not in arguments["step"] and "inputs" not in arguments["step"]
    assert mapped["Catch"] == [
        {
            "ErrorEquals": ["States.ALL"],
            "Next": "lines.error",
            "Output": "{% {'error': $states.errorOutput} %}",
        }
    ]
    assert mapped["Next"] == "lines.join"
    join = states["lines.join"]
    assert join["Arguments"]["kind"] == "decision"
    assert join["Arguments"]["args"] == "{% $states.input %}"
    assert join["Arguments"]["step"] == {**arguments["step"], "forEach": True}
    assert join["Next"] == "lines.route" and join["Catch"][0]["Next"] == "lines.error"
    assert join["Assign"]["last_step"] == "lines"
    assert "{'lines': $states.result.output}" in join["Assign"]["context"]
    assert (
        "{'linePayable': $states.result.output.'Payable amount'}"
        in (join["Assign"]["context"])
    )
    route = states["lines.route"]
    assert [c["Next"] for c in route["Choices"]] == ["assess", INFO_NOT_FOUND]
    assert route["Default"] == REFER


def test_a_decision_with_for_each_in_a_fork_branch_reads_the_branch_context():
    definition = claim_definition()
    cover = definition["steps"][1]["branches"][1]["steps"][0]
    cover.update(
        {"forEach": "{% $input.lines %}", "inputs": "{% {'Category': $item} %}"}
    )
    asl = _compile(definition)
    assert structural_problems(asl) == []
    (_, branch) = asl["States"]["gather"]["Branches"]
    states = branch["States"]
    assert states["cover"]["Items"] == "{% $append([], ($ctx_2.inputs.lines)) %}"
    item = states["cover"]["ItemProcessor"]["States"]["cover.item"]["Arguments"]
    assert item["context"] == "{% $ctx_2 %}" and item["exportKeys"] == []
    assert item["args"]["inputs"] == (
        "{% $exists(({'Category': $states.input.value})) ? "
        "({'Category': $states.input.value}) : null %}"
    )
    join = states["cover.join"]
    assert join["Arguments"]["exportKeys"] == ["coverage"]
    assert set(join["Assign"]) == {"ctx_2", "last_2"}
    # The fork's join takes the step's list with the branch's other decisions.
    assert "$k in ['cover']" in branch["States"]["gather.b1.end"]["Output"]


def test_a_structural_problem_inside_a_map_is_found():
    asl = _compile(for_each_definition())
    asl["States"]["lines"]["ItemProcessor"]["States"]["lines.item"]["Next"] = "Refer"
    assert any(
        "lines items: state 'lines.item' goes to 'Refer'" in p
        for p in structural_problems(asl)
    )


# --- validation the compiler relies on ----------------------------------------------


@pytest.mark.parametrize(
    ("member", "value", "field"),
    [
        ("forEach", "{% $item.lines %}", "for_each"),
        ("export", {"as": "{% $merge([$context, {'x': $item}]) %}"}, "export.as"),
    ],
)
def test_only_the_inputs_of_a_decision_with_for_each_read_item(member, value, field):
    definition = for_each_definition()
    assert validate_definition(WorkflowDefinition.model_validate(definition)) == []
    definition["steps"][3][member] = value
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert problems == [
        f"step 'lines' {field} reads $item, which only the inputs of a decision with "
        "forEach can read"
    ]


def test_two_branches_writing_one_key_is_a_problem():
    definition = claim_definition()
    branch = definition["steps"][1]["branches"][1]["steps"][0]
    branch["export"]["as"] = "{% $merge([$context, {'totals': $output}]) %}"
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert any("both write 'totals'" in p for p in problems)


def test_a_record_lookup_writes_the_rule_set_as_a_policy_lookup_does():
    """A record that names a rule set binds it, so a record lookup assigns ruleSet from
    its output, and inside a fork it counts as writing ruleSet: the join carries it,
    and two branches that look records up both write it."""
    definition = claim_definition()
    record = {
        "id": "clinic",
        "type": "lookup",
        "service": "record",
        "prefix": "workflow-records/clinics/",
        "args": "{% {'id': $input.clinic_id} %}",
    }
    definition["steps"].insert(0, dict(record))
    definition["steps"][2]["branches"][0]["steps"].append({**record, "id": "clinic2"})
    assert validate_definition(WorkflowDefinition.model_validate(definition)) == []
    states = _compile(definition)["States"]
    assign = states["clinic"]["Assign"]["context"]
    assert "{'ruleSet': $states.result.output.ruleSet}" in assign
    branch = states["gather"]["Branches"][0]["States"]
    assert "'ruleSet'" in branch["gather.b0.end"]["Output"]
    definition["steps"][2]["branches"][1]["steps"].append({**record, "id": "clinic3"})
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert any("both write 'ruleSet'" in p for p in problems), problems


def test_a_branch_export_with_computed_keys_is_a_problem():
    definition = claim_definition()
    branch = definition["steps"][1]["branches"][0]["steps"][0]
    branch["export"]["as"] = "{% $merge([$context, $output]) %}"
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert any("keys are not literal" in p for p in problems)


@pytest.mark.parametrize(
    ("field", "value", "needle"),
    [
        ("args", "{% {'policyNumber': $states.input.x} %}", "reads $states"),
        ("args", "{% {'policyNumber': $output.x} %}", "reads $output"),
        ("export", {"as": "{% $merge([$context, {'caseId': 'x'}]) %}"}, "runtime owns"),
    ],
)
def test_bindings_outside_the_language_are_problems(field, value, needle):
    definition = claim_definition()
    definition["steps"][0][field] = value
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert any(needle in p for p in problems), problems


def test_a_bare_amount_is_a_problem_and_a_delimited_one_compiles_whole():
    """``"amount": "486.00"`` used to validate and compile to the JSONata ``6.``, the
    characters between its first and last two, so the case was paid 6."""
    definition = claim_definition()
    definition["steps"][5]["amount"] = "486.00"
    with pytest.raises(WorkflowFormatError) as raised:
        parse_definition(definition)
    assert raised.value.problems == [
        "step 'approve' amount is not a JSONata expression written {% … %}"
    ]
    definition["steps"][5]["amount"] = "{% 486.00 %}"
    args = _compile(definition)["States"]["approve"]["Arguments"]["args"]
    assert args["amount"] == "{% $exists((486.00)) ? (486.00) : null %}"


def test_a_switch_export_cannot_read_output():
    definition = claim_definition()
    definition["steps"][2]["export"]["as"] = "{% $merge([$context, {'x': $output}]) %}"
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert any("reads $output" in p for p in problems)


@pytest.mark.parametrize(
    ("expression", "keys"),
    [
        ("{% $merge([$context, {'a': 1, \"b\": {'c': 2}}]) %}", ["a", "b"]),
        ("{% $merge([ $context , { 'a' : [1, {'z': 2}] } ]) %}", ["a"]),
        ("{% $merge([$context, {}]) %}", []),
        ("{% $merge([$context, $output]) %}", None),
        ("{% $x ? $merge([$context, {'a': 1}]) : $context %}", None),
    ],
)
def test_static_export_keys(expression, keys):
    assert static_export_keys(expression) == keys


def test_a_title_with_an_apostrophe_compiles_without_a_single_quote_escape():
    """Step Functions' JSONata refuses \\' in a single-quoted string; such a literal is a
    JSON string instead, so the approval of a revision titled with an apostrophe works."""
    import json as _json

    from idp_common.workflows.compiler import _literal

    assert _literal("plain") == "'plain'"
    assert _literal("the claim's document") == '"the claim\'s document"'
    assert _literal("a\\b") == '"a\\\\b"'
    assert "\\'" not in _json.dumps(_literal("it's"))
