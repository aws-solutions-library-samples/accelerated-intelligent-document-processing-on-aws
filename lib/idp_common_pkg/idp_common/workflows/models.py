# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflow definitions and rule sets: the ``idp-workflow/1`` and ``idp-ruleset/1`` formats.

Both are data. A definition holds steps, JSONata expressions over the case context, JSON
Schemas for its inputs and outputs, and DMN models; a rule set holds a policy form's typed,
cited terms and its DMN models. Neither can name code: DMN models are checked by
``dmn_guard`` before they are stored, JSONata runs only inside Step Functions, and FEEL runs
only inside the DMN engine. See ``docs/workflows-design.md`` for why the format is this one
and not the Open Workflow Specification DSL.

``validate_definition`` and ``validate_rule_set`` add the checks a schema cannot express
(references between steps resolve, every path ends, a template's requirements are met).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

WORKFLOW_FORMAT = "idp-workflow/1"
RULE_SET_FORMAT = "idp-ruleset/1"

#: Ids of workflows, rule sets, steps and models: lowercase words joined by ``-`` or ``_``.
ID_PATTERN = r"^[a-z][a-z0-9_-]{0,63}$"
#: A reference from a decision step to a rule set's models: ``ruleset:<name>``.
RULESET_REF = re.compile(r"^ruleset:([a-z][a-z0-9_-]{0,63})$")
#: A JSONata expression, written ``{% … %}`` as Step Functions' JSONata states write it.
JSONATA = re.compile(r"^\{%.*%\}$", re.DOTALL)

#: Largest DMN model accepted, in characters, as the engine and the DMN reader bound it.
MAX_MODEL_CHARS = 512 * 1024


class WorkflowFormatError(ValueError):
    """A definition or rule set that is well-formed JSON but not a usable one."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _jsonata(value: str) -> str:
    if not JSONATA.match(value):
        raise ValueError(
            f"expected a JSONata expression written {{% … %}}, got {value!r}"
        )
    return value


Expression = Annotated[
    str,
    Field(
        description="A JSONata expression over the case context, written {% … %}.",
        json_schema_extra={"pattern": r"^\{%[\s\S]*%\}$"},
    ),
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Citation(_Strict):
    """Where in a source document a term, row or step comes from."""

    doc: str = Field(default="policy", description="Which source: policy, sop, …")
    section: str
    page: Optional[int] = Field(default=None, ge=1)
    quote: str = Field(default="", description="Verbatim text from the cited section.")


class SchemaRef(_Strict):
    """A JSON Schema (2020-12), inline or by reference to a file in the revision."""

    schema_: Optional[dict[str, Any]] = Field(default=None, alias="schema")
    ref: Optional[str] = Field(
        default=None, description="Path of a schema file in the revision."
    )

    @model_validator(mode="after")
    def _one(self) -> "SchemaRef":
        if (self.schema_ is None) == (self.ref is None):
            raise ValueError("give exactly one of schema or ref")
        return self


class Export(_Strict):
    """Merges a step's output into the case context, as the Open Workflow DSL's ``export.as``."""

    as_: Expression = Field(alias="as")

    _check = field_validator("as_")(_jsonata)


class _Step(_Strict):
    id: str = Field(pattern=ID_PATTERN)
    title: str = ""
    #: The step that runs next. Empty means the next step in the list.
    next: str = ""
    cite: list[Citation] = Field(default_factory=list)
    export: Optional[Export] = None
    #: Where to go when the step fails. Empty means the workflow's default refer step.
    on_error: str = Field(default="", alias="onError")


class RunProfileStep(_Step):
    """Submits a document to the host pipeline under a profile and waits for its result."""

    type: Literal["run_profile"]
    profile: str = Field(min_length=1)
    revision: Optional[int] = Field(default=None, ge=1)
    document: Expression
    output: Optional[SchemaRef] = None
    timeout_seconds: int = Field(
        default=86400, ge=60, le=31536000, alias="timeoutSeconds"
    )
    on_timeout: str = Field(default="", alias="onTimeout")


class DecisionStep(_Step):
    """Evaluates DMN decisions with FEEL, from the workflow's models or a rule set's."""

    type: Literal["decision"]
    #: A model of this definition, or ``ruleset:<name>`` for the bound rule set's.
    model: str = Field(min_length=1)
    #: Decisions to evaluate, with their requirements. Empty for every decision.
    decisions: list[str] = Field(default_factory=list)
    #: Builds the DMN context: an object keyed by input data name.
    inputs: Expression
    #: Decisions whose result must not be null. A null one refers the case, or ends it
    #: in ``info_not_found`` when the null comes from a missing input.
    required: list[str] = Field(default_factory=list)
    #: Maps the decision over a list (compiled to a Map state).
    for_each: Optional[Expression] = Field(default=None, alias="forEach")
    #: Where a refer goes. Empty means the workflow's default refer step.
    on_refer: str = Field(default="", alias="onRefer")


class SwitchCase(_Strict):
    name: str = Field(pattern=ID_PATTERN)
    when: Expression
    then: str = Field(min_length=1)


class SwitchStep(_Step):
    """Takes the first case whose condition holds (a Choice state with JSONata conditions)."""

    type: Literal["switch"]
    cases: list[SwitchCase] = Field(min_length=1)
    #: Where to go when no case holds. Empty means refer.
    default: str = ""


class ForkBranch(_Strict):
    name: str = Field(pattern=ID_PATTERN)
    steps: list["Step"] = Field(min_length=1)


class ForkStep(_Step):
    """Runs well-nested branches in parallel and continues when all finish."""

    type: Literal["fork"]
    branches: list[ForkBranch] = Field(min_length=2)


class HumanTaskStep(_Step):
    """Creates a case-level review task and waits for its answer (M2)."""

    type: Literal["human_task"]
    task_type: str = Field(pattern=ID_PATTERN, alias="taskType")
    queue: str = ""
    context: Optional[Expression] = None
    timeout_seconds: int = Field(
        default=1209600, ge=60, le=31536000, alias="timeoutSeconds"
    )
    on_timeout: str = Field(default="", alias="onTimeout")


class WaitDocumentStep(_Step):
    """Waits for a correlated document, then runs its profile (M2)."""

    type: Literal["wait_document"]
    correlate_by: str = Field(min_length=1, alias="correlateBy")
    document_class: str = Field(default="", alias="documentClass")
    profile: str = ""
    timeout_seconds: int = Field(
        default=1209600, ge=60, le=31536000, alias="timeoutSeconds"
    )
    on_timeout: str = Field(default="", alias="onTimeout")


class CollectSetStep(_Step):
    """Waits until the case's documents satisfy a completeness decision (M5)."""

    type: Literal["collect_set"]
    correlate_by: str = Field(min_length=1, alias="correlateBy")
    model: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    timeout_seconds: int = Field(
        default=1209600, ge=60, le=31536000, alias="timeoutSeconds"
    )
    on_timeout: str = Field(default="", alias="onTimeout")


class LookupStep(_Step):
    """Reads a core service: a policy, accumulators, or prior cases."""

    type: Literal["lookup"]
    service: Literal["policy", "accumulator", "cases"]
    args: Expression
    #: Where to go when nothing is found. Empty means ``info_not_found``.
    on_not_found: str = Field(default="", alias="onNotFound")


class ActionStep(_Step):
    """Sends a message to a target bound in the approved revision (M2)."""

    type: Literal["action"]
    target: str = Field(pattern=ID_PATTERN)
    payload: Expression
    payload_schema: Optional[SchemaRef] = Field(default=None, alias="payloadSchema")


class AgentStep(_Step):
    """A Bedrock call with a declared prompt, context paths and output schema (M2)."""

    type: Literal["agent"]
    prompt: str = Field(min_length=1)
    reads: list[str] = Field(min_length=1)
    output: SchemaRef


class AccumulateStep(_Step):
    """Applies accumulator deltas for the case, conditionally and idempotently."""

    type: Literal["accumulate"]
    deltas: Expression


class VerdictStep(_Step):
    """Ends the case with a named verdict."""

    type: Literal["verdict"]
    verdict: str = Field(pattern=ID_PATTERN)
    label: str = ""
    amount: Optional[Expression] = None
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    reasons: Optional[Expression] = None


Step = Annotated[
    Union[
        RunProfileStep,
        DecisionStep,
        SwitchStep,
        ForkStep,
        HumanTaskStep,
        WaitDocumentStep,
        CollectSetStep,
        LookupStep,
        ActionStep,
        AgentStep,
        AccumulateStep,
        VerdictStep,
    ],
    Field(discriminator="type"),
]

ForkBranch.model_rebuild()

#: Step types the runtime executes in this release. The others validate, so a definition can
#: be authored ahead of them, but approval refuses a revision that uses one.
EXECUTABLE_STEP_TYPES = frozenset(
    {"run_profile", "decision", "switch", "fork", "lookup", "accumulate", "verdict"}
)


class Requirements(_Strict):
    """What a workflow template needs from the rule set bound at case start."""

    terms: dict[str, str] = Field(
        default_factory=dict, description="Term name to its type (money, percent, …)."
    )
    decisions: list[str] = Field(
        default_factory=list,
        description="Decision names the rule set's models must provide.",
    )


class WorkflowDefinition(_Strict):
    """One revision of a workflow."""

    format: Literal["idp-workflow/1"] = Field(alias="schema")
    id: str = Field(pattern=ID_PATTERN)
    name: str = ""
    version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")
    description: str = ""
    input: Optional[SchemaRef] = None
    output: Optional[SchemaRef] = None
    requires: Requirements = Field(default_factory=Requirements)
    #: Inputs whose values identify the case (claim number, policy number): indexed at
    #: case start for search and correlation, as if passed in ``startCase.identifiers``.
    identifiers: list[str] = Field(default_factory=list, max_length=10)
    #: DMN 1.3–1.5 models owned by this workflow, by name.
    models: dict[str, str] = Field(default_factory=dict)
    #: Schema files referenced by ``SchemaRef.ref``, by path.
    schemas: dict[str, dict[str, Any]] = Field(default_factory=dict)
    #: The step a refer goes to when a step names none. Empty means the runtime's built-in
    #: ``refer`` verdict.
    refer: str = ""
    steps: list[Step] = Field(min_length=1)


class Term(_Strict):
    """A typed policy value with the citation it came from."""

    type: Literal[
        "money", "percent", "number", "integer", "string", "boolean", "date", "list"
    ]
    value: Any
    cite: Citation

    @model_validator(mode="after")
    def _typed(self) -> "Term":
        value = self.value
        if self.type in ("money", "percent", "number"):
            if isinstance(value, bool) or isinstance(value, float):
                raise ValueError(
                    f"a {self.type} term is a decimal string or an integer, not {value!r}; "
                    "a float cannot hold an amount exactly"
                )
            try:
                Decimal(str(value))
            except InvalidOperation as error:
                raise ValueError(f"{value!r} is not a decimal") from error
        elif self.type == "integer" and (
            isinstance(value, bool) or not isinstance(value, int)
        ):
            raise ValueError(f"an integer term needs an integer, not {value!r}")
        elif self.type == "boolean" and not isinstance(value, bool):
            raise ValueError(f"a boolean term needs true or false, not {value!r}")
        elif self.type in ("string", "date") and not isinstance(value, str):
            raise ValueError(f"a {self.type} term needs text, not {value!r}")
        elif self.type == "list" and not isinstance(value, list):
            raise ValueError(f"a list term needs a list, not {value!r}")
        return self


class UnmappedClause(_Strict):
    section: str
    quote: str = ""
    classification: Literal["author_decision", "runtime_judgment", "out_of_scope"]
    question: str = ""


class RuleSet(_Strict):
    """One revision of a policy form's rules: terms, DMN models and unmapped clauses."""

    format: Literal["idp-ruleset/1"] = Field(alias="schema")
    id: str = Field(pattern=ID_PATTERN)
    policy_form: str = Field(min_length=1, alias="policyForm")
    terms: dict[str, Term] = Field(default_factory=dict)
    #: DMN models by name; a decision step names one as ``ruleset:<name>``.
    dmn: dict[str, str] = Field(default_factory=dict)
    declarations_override: list[str] = Field(
        default_factory=list, alias="declarationsOverride"
    )
    unmapped: list[UnmappedClause] = Field(default_factory=list)


def _walk(steps: list[Any]):
    for step in steps:
        yield step
        if isinstance(step, ForkStep):
            for branch in step.branches:
                yield from _walk(branch.steps)


def _targets(step: Any) -> list[tuple[str, str]]:
    """Every (field, step id) a step can transfer to."""
    out = []
    for field in ("next", "on_error", "on_timeout", "on_refer", "on_not_found"):
        value = getattr(step, field, "")
        if value:
            out.append((field, value))
    if isinstance(step, SwitchStep):
        out.extend((f"cases[{case.name}].then", case.then) for case in step.cases)
        if step.default:
            out.append(("default", step.default))
    return out


def validate_definition(definition: WorkflowDefinition) -> list[str]:
    """Problems a schema cannot catch. An empty list means the definition is usable."""
    from .dmn_guard import check_models

    problems: list[str] = []

    # Ids are unique across the whole definition, branches included.
    seen: dict[str, int] = {}
    for step in _walk(definition.steps):
        seen[step.id] = seen.get(step.id, 0) + 1
    problems.extend(
        f"step id {sid!r} is used {n} times" for sid, n in seen.items() if n > 1
    )

    def check_scope(steps: list[Any], where: str) -> None:
        ids = {step.id for step in steps}
        for index, step in enumerate(steps):
            for field, target in _targets(step):
                if target not in ids:
                    problems.append(
                        f"{where}step {step.id!r} {field} names {target!r}, "
                        "which is not a step in the same sequence"
                    )
            last = index == len(steps) - 1
            ends = isinstance(step, (VerdictStep, SwitchStep)) or step.next
            if last and not ends and where == "":
                problems.append(
                    f"step {step.id!r} is the last step and does not end the case: "
                    "make it a verdict or give it next"
                )
            if isinstance(step, ForkStep):
                for branch in step.branches:
                    check_scope(
                        branch.steps, f"fork {step.id!r} branch {branch.name!r}: "
                    )
                    if any(isinstance(s, VerdictStep) for s in branch.steps):
                        problems.append(
                            f"fork {step.id!r} branch {branch.name!r} contains a verdict; "
                            "a branch rejoins the fork, so only the main sequence ends a case"
                        )

    check_scope(definition.steps, "")
    if definition.refer and definition.refer not in {s.id for s in definition.steps}:
        problems.append(
            f"refer names {definition.refer!r}, which is not a top-level step"
        )

    # Every SchemaRef.ref resolves, and every decision step names a model that exists.
    for step in _walk(definition.steps):
        for field in ("output", "payload_schema"):
            ref = getattr(step, field, None)
            if (
                isinstance(ref, SchemaRef)
                and ref.ref
                and ref.ref not in definition.schemas
            ):
                problems.append(
                    f"step {step.id!r} {field} names schema {ref.ref!r}, which is missing"
                )
        if isinstance(step, (DecisionStep, CollectSetStep)):
            if (
                not RULESET_REF.match(step.model)
                and step.model not in definition.models
            ):
                problems.append(
                    f"step {step.id!r} names model {step.model!r}, which is neither one of "
                    "this definition's models nor ruleset:<name>"
                )
    for ref in (definition.input, definition.output):
        if ref and ref.ref and ref.ref not in definition.schemas:
            problems.append(f"schema {ref.ref!r} is missing")

    problems.extend(finding.message for finding in check_models(definition.models))
    return problems


def validate_rule_set(
    rule_set: RuleSet, requires: Optional[Requirements] = None
) -> list[str]:
    """Problems a schema cannot catch, including a template's requirements when given."""
    from .dmn_guard import check_models, decision_names

    problems = [finding.message for finding in check_models(rule_set.dmn)]
    for name in rule_set.declarations_override:
        if name not in rule_set.terms:
            problems.append(f"declarationsOverride names {name!r}, which is not a term")
    if requires is not None:
        for name, type_ in requires.terms.items():
            term = rule_set.terms.get(name)
            if term is None:
                problems.append(
                    f"the template requires term {name!r}, which the rule set lacks"
                )
            elif term.type != type_:
                problems.append(
                    f"the template requires term {name!r} as {type_}; the rule set has {term.type}"
                )
        if not problems:
            available = set()
            for xml in rule_set.dmn.values():
                available.update(decision_names(xml))
            for name in requires.decisions:
                if name not in available:
                    problems.append(
                        f"the template requires decision {name!r}, which no model in the rule set defines"
                    )
    return problems


def parse_definition(data: dict[str, Any]) -> WorkflowDefinition:
    """Parse and validate. Raises ``WorkflowFormatError`` listing every problem found."""
    definition = WorkflowDefinition.model_validate(data)
    problems = validate_definition(definition)
    if problems:
        raise WorkflowFormatError(problems)
    return definition


def parse_rule_set(
    data: dict[str, Any], requires: Optional[Requirements] = None
) -> RuleSet:
    """Parse and validate. Raises ``WorkflowFormatError`` listing every problem found."""
    rule_set = RuleSet.model_validate(data)
    problems = validate_rule_set(rule_set, requires)
    if problems:
        raise WorkflowFormatError(problems)
    return rule_set


def json_schemas() -> dict[str, dict[str, Any]]:
    """The JSON Schema (2020-12) of each format, as published under ``schemas/``."""
    out = {}
    for name, model in (
        ("idp-workflow-1", WorkflowDefinition),
        ("idp-ruleset-1", RuleSet),
    ):
        schema = model.model_json_schema(by_alias=True, mode="validation")
        out[name] = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"urn:idp:workflows:schema:{name}",
            **schema,
        }
    return out
