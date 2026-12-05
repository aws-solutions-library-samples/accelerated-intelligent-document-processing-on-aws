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
    """Waits for a correlated document that arrives on its own, and reads its result.

    ``correlateBy`` names the case identifier the document must carry, as a document
    attribute of the same name or, failing that, as an extracted field named
    ``matchFact`` (the identifier's name when empty). ``profile`` is not used yet: the
    document is read as the host processed it (docs/workflows-design.md)."""

    type: Literal["wait_document"]
    correlate_by: str = Field(min_length=1, alias="correlateBy")
    document_class: str = Field(default="", alias="documentClass")
    match_fact: str = Field(default="", alias="matchFact")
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
    #: A key of the definition's ``bindings``.
    target: str = Field(pattern=ID_PATTERN)
    payload: Expression
    payload_schema: Optional[SchemaRef] = Field(default=None, alias="payloadSchema")


#: A dotted path into the case context that an agent step may read (no JSONata).
CONTEXT_PATH = r"^[A-Za-z_][A-Za-z0-9_-]{0,63}(\.[A-Za-z0-9_-]{1,64}){0,9}$"
#: A Bedrock inference profile id: geography, provider, model, optional version.
AGENT_MODEL_ID = (
    r"^(us|eu|apac|jp|au|ca|us-gov|global)\.[a-z0-9-]+\.[a-z0-9.-]+(:[0-9]+)?$"
)


class AgentStep(_Step):
    """A Bedrock call with a declared prompt, context paths and output schema (M2)."""

    type: Literal["agent"]
    #: The instruction. ``{{ path }}`` places the value of one of ``reads``.
    prompt: str = Field(min_length=1, max_length=20000)
    #: The context paths whose values are sent to the model, and nothing else.
    reads: list[Annotated[str, Field(pattern=CONTEXT_PATH)]] = Field(
        min_length=1, max_length=20
    )
    output: SchemaRef
    #: An inference profile id. Empty means the stack's ``WorkflowsAgentModelId``.
    model: str = Field(default="", pattern=r"^$|" + AGENT_MODEL_ID)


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
#: be authored ahead of them, but approval refuses a revision that uses one, and the
#: compiler turns one into a refer.
EXECUTABLE_STEP_TYPES = frozenset(
    {
        "decision",
        "switch",
        "fork",
        "lookup",
        "accumulate",
        "verdict",
        "run_profile",
        "human_task",
        "wait_document",
        # ``action`` steps run to SQS targets only (``unshipped_steps``).
        "action",
        "agent",
    }
)
#: Services a ``lookup`` step can read in this release (``cases`` ships later).
EXECUTABLE_LOOKUP_SERVICES = frozenset({"policy", "accumulator"})


#: The content parts a task can show, as the consumer's task view names them.
TaskPartType = Literal[
    "reason",
    "facts",
    "line_items",
    "policy_clause",
    "prior_cases",
    "accumulators",
    "draft",
    "document",
]
TASK_PART_TYPES: tuple[str, ...] = (
    "reason",
    "facts",
    "line_items",
    "policy_clause",
    "prior_cases",
    "accumulators",
    "draft",
    "document",
)
#: A task's queue: a review queue id, in the host review queues' id pattern.
TASK_QUEUE_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,63}$"


def _questionnaire(value: Any) -> Any:
    """The host questionnaire document format, checked by the host's own validator
    (``review_queues.questionnaire.spec_from_input``: question types, keys generated
    from labels, Show when rules, the 64 KB bound)."""
    from ..review_queues.exceptions import ReviewValidationError
    from ..review_queues.questionnaire import spec_from_input

    try:
        return spec_from_input(value)
    except ReviewValidationError as error:
        raise ValueError(error.message) from None


#: An SQS queue ARN (a FIFO queue's name ends ``.fifo``).
SQS_QUEUE_ARN = (
    r"^arn:aws[a-z-]*:sqs:[a-z0-9-]+:\d{12}:"
    r"([A-Za-z0-9_-]{1,75}\.fifo|[A-Za-z0-9_-]{1,80})$"
)
#: An EventBridge API destination ARN.
API_DESTINATION_ARN = (
    r"^arn:aws[a-z-]*:events:[a-z0-9-]+:\d{12}:api-destination/[A-Za-z0-9._-]{1,64}"
    r"(/[A-Za-z0-9-]{1,64})?$"
)


class SqsBinding(_Strict):
    """An SQS queue an ``action`` step may send to."""

    kind: Literal["sqs"]
    queue_arn: str = Field(pattern=SQS_QUEUE_ARN, alias="queueArn")


class HttpsBinding(_Strict):
    """An HTTPS endpoint behind an EventBridge API destination. Validated; this release
    does not send to one, and approval refuses a revision whose action uses one."""

    kind: Literal["https"]
    api_destination_arn: str = Field(
        pattern=API_DESTINATION_ARN, alias="apiDestinationArn"
    )


Binding = Annotated[Union[SqsBinding, HttpsBinding], Field(discriminator="kind")]


def binding_arn(binding: Any) -> str:
    """The ARN a binding names, whatever its kind."""
    return (
        binding.queue_arn
        if isinstance(binding, SqsBinding)
        else binding.api_destination_arn
    )


class TaskOverride(_Strict):
    """When a person's answer to a task of this type overrides what the workflow routed.

    ``when`` is evaluated in the state machine once the task is answered, over the
    context with the answer merged (``$context.answers.<stepId>``, and the outcome that
    routed the case to the task, such as ``$context.decisions.<stepId>``) and the answer
    itself as ``$output``. True counts one ``ReviewerOverride`` metric; a condition that
    fails or is not true counts nothing and never fails the case."""

    when: Expression

    _check = field_validator("when")(_jsonata)


class TaskType(_Strict):
    """A kind of case-level human task: what it shows and what it asks (SPEC H-3)."""

    title: str = Field(min_length=1, max_length=200)
    #: The review queue its tasks wait in. Empty means the workflow's own queue,
    #: ``wf-<workflowId>``.
    queue: str = Field(default="", pattern=r"^$|" + TASK_QUEUE_PATTERN)
    #: The host questionnaire format (snake_case, as review queues store it).
    questionnaire: Any = Field(
        json_schema_extra={
            "type": "object",
            "description": "A questionnaire in the host review queues' format: "
            "{questions: [...]}, as docs/review-queues.md describes.",
        }
    )
    #: The content part types its tasks show, in display order.
    content: list[TaskPartType] = Field(default_factory=list, max_length=8)
    #: When a task is due, in seconds after it is created. A due date only: a task
    #: expires when its step's ``timeoutSeconds`` passes.
    sla_seconds: Optional[int] = Field(default=None, ge=60, le=31536000)
    #: When an answer counts as a reviewer override (the ``ReviewerOverride`` metric).
    override: Optional[TaskOverride] = None

    _check_questionnaire = field_validator("questionnaire", mode="before")(
        _questionnaire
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
    #: Human task types by id; a ``human_task`` step names one as ``taskType``.
    task_types: dict[Annotated[str, Field(pattern=ID_PATTERN)], TaskType] = Field(
        default_factory=dict, alias="taskTypes"
    )
    #: The targets ``action`` steps send to, by id; an action step names one as
    #: ``target``. Only an approved revision's bindings are ever sent to.
    bindings: dict[Annotated[str, Field(pattern=ID_PATTERN)], Binding] = Field(
        default_factory=dict, max_length=20
    )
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


#: An accumulator name: a word, as the policy service stores it.
ACCUMULATOR_NAME = r"^[a-z][a-z0-9_]{0,63}$"


class AccumulatorDeclaration(_Strict):
    """A running total a policy keeps per policy year, whose plan amount is a money term."""

    term: str = Field(pattern=ID_PATTERN)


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
    #: Running totals by accumulator name. The plan amount is the named money term (or
    #: the policy's declaration of it, when the term is in ``declarationsOverride``); the
    #: policy service stores the amount used; remaining is derived, never stored.
    accumulators: dict[
        Annotated[str, Field(pattern=ACCUMULATOR_NAME)], AccumulatorDeclaration
    ] = Field(default_factory=dict)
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


#: Context keys the runtime owns. No export may write them.
RESERVED_CONTEXT_KEYS = frozenset({"caseId", "workflow", "ruleSet", "verdict"})
#: Context keys the runtime writes as steps run (``decisions.<stepId>`` after a decision,
#: ``accumulators`` after an accumulate, ``ruleSet`` after a policy lookup).
RUNTIME_CONTEXT_KEYS = frozenset({"decisions", "accumulators", "ruleSet"})
#: Step types whose export may read ``$output``: the ones that produce a result.
STEPS_WITH_OUTPUT = frozenset(
    {
        "run_profile",
        "decision",
        "human_task",
        "wait_document",
        "collect_set",
        "lookup",
        "action",
        "agent",
        "accumulate",
    }
)
#: Expression-valued fields of a step, by attribute name.
_EXPRESSION_FIELDS = (
    "document",
    "inputs",
    "for_each",
    "context",
    "args",
    "payload",
    "deltas",
    "amount",
    "reasons",
)


def expression_body(expression: str) -> str:
    """The JSONata between ``{%`` and ``%}``."""
    return expression.strip()[2:-2]


def _blank_literals(text: str) -> str:
    """``text`` with string literals, backtick names and comments replaced by spaces, so a
    scan for ``$name`` finds references only."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" and c != "`" else 1
            out.append(" " * (min(j, n - 1) - i + 1))
            i = j + 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(" " * (j - i))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def references(expression: str, name: str) -> bool:
    """Whether a JSONata expression reads the variable ``$name``."""
    return bool(
        re.search(
            r"\$" + re.escape(name) + r"(?![A-Za-z0-9_])",
            _blank_literals(expression_body(expression)),
        )
    )


def static_export_keys(expression: str) -> Optional[list[str]]:
    """The keys an export writes, when it is ``$merge([$context, {'k': …, …}])`` with
    literal keys; None for any other shape, whose keys are known only at run time."""
    body = expression_body(expression)
    code = _blank_literals(body)
    match = re.fullmatch(
        r"\s*\$merge\(\s*\[\s*\$context\s*,\s*(\{.*\})\s*\]\s*\)\s*", code, re.DOTALL
    )
    if not match:
        return None
    start, end = match.span(1)
    keys: list[str] = []
    depth, expect_key, i = 0, False, start
    while i < end:
        c = code[i]
        if expect_key and not body[i].isspace() and body[i] != "}":
            quote = body[i]
            if quote not in "'\"":
                return None
            j = i + 1
            while j < end and body[j] != quote:
                j += 2 if body[j] == "\\" else 1
            key = body[i + 1 : j]
            if "\\" in key or not code[j + 1 : end].lstrip().startswith(":"):
                return None
            keys.append(key)
            expect_key = False
            i = j + 1
            continue
        if c in "{[(":
            depth += 1
            expect_key = depth == 1 and c == "{"
        elif c in "}])":
            depth -= 1
        elif depth == 1 and c == ",":
            expect_key = True
        i += 1
    return keys


def step_expressions(step: Any) -> list[tuple[str, str]]:
    """Every (field, JSONata expression) a step carries."""
    out = [
        (field, getattr(step, field))
        for field in _EXPRESSION_FIELDS
        if isinstance(getattr(step, field, None), str)
    ]
    if step.export is not None:
        out.append(("export.as", step.export.as_))
    if isinstance(step, SwitchStep):
        out.extend((f"cases[{case.name}].when", case.when) for case in step.cases)
    return out


def sequence_writes(steps: list[Any]) -> tuple[set[str], list[str]]:
    """Top-level context keys a sequence (and the forks in it) writes, and the ids of
    steps whose export keys cannot be read statically."""
    keys: set[str] = set()
    dynamic: list[str] = []
    for step in _walk(steps):
        if step.export is not None:
            found = static_export_keys(step.export.as_)
            if found is None:
                dynamic.append(step.id)
            else:
                keys.update(found)
        if isinstance(step, AccumulateStep):
            keys.add("accumulators")
        if isinstance(step, LookupStep) and step.service == "policy":
            keys.add("ruleSet")
    return keys, dynamic


def unshipped_steps(definition: WorkflowDefinition) -> dict[str, str]:
    """Step id to why that step cannot run in this release. Empty when every step can."""
    out: dict[str, str] = {}
    for fork in _walk(definition.steps):
        if isinstance(fork, ForkStep):
            for branch in fork.branches:
                for inner in _walk(branch.steps):
                    if isinstance(inner, HumanTaskStep):
                        out[inner.id] = (
                            f"step {inner.id!r} is a human_task inside fork {fork.id!r}"
                        )
    for step in _walk(definition.steps):
        if step.id in out:
            continue
        if step.type not in EXECUTABLE_STEP_TYPES:
            out[step.id] = f"step {step.id!r} is a {step.type} step"
        elif (
            isinstance(step, LookupStep)
            and step.service not in EXECUTABLE_LOOKUP_SERVICES
        ):
            out[step.id] = f"step {step.id!r} looks up {step.service}"
        elif isinstance(step, DecisionStep) and step.for_each:
            out[step.id] = f"step {step.id!r} uses forEach"
    _unshipped_actions_and_agents(definition, out)
    return out


def _unshipped_actions_and_agents(
    definition: WorkflowDefinition, out: dict[str, str]
) -> None:
    """An action to a target that is not an SQS queue, and an agent step inside a fork
    (the join does not merge the ``agentOutputs`` provenance a branch writes)."""
    for fork in _walk(definition.steps):
        if isinstance(fork, ForkStep):
            for branch in fork.branches:
                for inner in _walk(branch.steps):
                    if isinstance(inner, AgentStep) and inner.id not in out:
                        out[inner.id] = (
                            f"step {inner.id!r} is an agent step inside fork {fork.id!r}"
                        )
    for step in _walk(definition.steps):
        if step.id in out or not isinstance(step, ActionStep):
            continue
        binding = definition.bindings.get(step.target)
        if binding is not None and binding.kind != "sqs":
            out[step.id] = (
                f"step {step.id!r} sends to {binding.kind} target {step.target!r}"
            )


def _check_expressions(definition: WorkflowDefinition, problems: list[str]) -> None:
    for step in _walk(definition.steps):
        for field, expression in step_expressions(step):
            if references(expression, "states"):
                problems.append(
                    f"step {step.id!r} {field} reads $states, which is not part of the "
                    "definition language; use $context, $input or $output"
                )
            if references(expression, "output") and (
                field != "export.as" or step.type not in STEPS_WITH_OUTPUT
            ):
                problems.append(
                    f"step {step.id!r} {field} reads $output, which only the export of "
                    "a step with a result can read"
                )
        if step.export is not None:
            keys = static_export_keys(step.export.as_) or []
            reserved = sorted(set(keys) & RESERVED_CONTEXT_KEYS)
            if reserved:
                problems.append(
                    f"step {step.id!r} exports {', '.join(reserved)}, which the runtime owns"
                )


def _check_forks(steps: list[Any], problems: list[str]) -> None:
    for step in steps:
        if not isinstance(step, ForkStep):
            continue
        names = [branch.name for branch in step.branches]
        for name in sorted({n for n in names if names.count(n) > 1}):
            problems.append(f"fork {step.id!r} has two branches named {name!r}")
        owner: dict[str, str] = {}
        for branch in step.branches:
            keys, dynamic = sequence_writes(branch.steps)
            for sid in dynamic:
                problems.append(
                    f"fork {step.id!r} branch {branch.name!r}: step {sid!r} exports with "
                    "an expression whose keys are not literal; inside a fork write "
                    "$merge([$context, {'key': …}]) so the join knows what each branch writes"
                )
            if "decisions" in keys:
                problems.append(
                    f"fork {step.id!r} branch {branch.name!r} exports decisions, which "
                    "the runtime writes"
                )
            for key in sorted(keys - {"decisions"}):
                if key in owner:
                    problems.append(
                        f"fork {step.id!r}: branches {owner[key]!r} and {branch.name!r} "
                        f"both write {key!r}; the join merges branch exports, so each key "
                        "has one writer"
                    )
                else:
                    owner[key] = branch.name
            _check_forks(branch.steps, problems)


def _check_task_types(definition: WorkflowDefinition, problems: list[str]) -> None:
    for type_id, task_type in definition.task_types.items():
        if not task_type.questionnaire.questions:
            problems.append(
                f"task type {type_id!r} has no questions; a task is answered by its "
                "questionnaire"
            )
        if task_type.override is not None and references(
            task_type.override.when, "states"
        ):
            problems.append(
                f"task type {type_id!r} override.when reads $states, which is not part "
                "of the definition language; use $context, $input or $output"
            )
    for step in _walk(definition.steps):
        if not isinstance(step, HumanTaskStep):
            continue
        task_type = definition.task_types.get(step.task_type)
        if task_type is None:
            problems.append(
                f"step {step.id!r} names taskType {step.task_type!r}, which is not "
                "one of this definition's taskTypes"
            )
            continue
        if step.queue and not re.match(TASK_QUEUE_PATTERN, step.queue):
            problems.append(
                f"step {step.id!r} queue {step.queue!r} is not a review queue id "
                "(lowercase letters, digits, _ . -)"
            )
        if task_type.sla_seconds and task_type.sla_seconds > step.timeout_seconds:
            problems.append(
                f"step {step.id!r}: task type {step.task_type!r} is due after "
                f"{task_type.sla_seconds}s, later than the step's timeoutSeconds "
                f"({step.timeout_seconds}s), when the task expires"
            )


#: ``{{ path }}`` in an agent step's prompt.
PROMPT_PLACEHOLDER = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
#: The context key the runtime writes after each agent step: the ids of the agent
#: steps whose output the case holds, in the order they ran.
AGENT_OUTPUTS_KEY = "agentOutputs"
#: Property names a Bedrock tool's input schema accepts.
_TOOL_PROPERTY = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")


def _resolve_schema(definition: WorkflowDefinition, ref: SchemaRef) -> Any:
    return (
        ref.schema_
        if ref.schema_ is not None
        else definition.schemas.get(ref.ref or "")
    )


def _schema_problems(schema: Any) -> list[str]:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        return [f"is not a valid JSON Schema ({error.message[:200]})"]
    return []


def _check_actions_and_agents(
    definition: WorkflowDefinition, problems: list[str]
) -> None:
    for step in _walk(definition.steps):
        if step.export is not None and AGENT_OUTPUTS_KEY in (
            static_export_keys(step.export.as_) or []
        ):
            problems.append(
                f"step {step.id!r} exports {AGENT_OUTPUTS_KEY}, which the runtime writes"
            )
        if isinstance(step, ActionStep):
            if step.target not in definition.bindings:
                problems.append(
                    f"step {step.id!r} names target {step.target!r}, which is not one "
                    "of this definition's bindings"
                )
            if step.payload_schema is not None:
                schema = _resolve_schema(definition, step.payload_schema)
                if schema is not None:
                    problems.extend(
                        f"step {step.id!r} payloadSchema {p}"
                        for p in _schema_problems(schema)
                    )
        elif isinstance(step, AgentStep):
            dupes = sorted({r for r in step.reads if step.reads.count(r) > 1})
            if dupes:
                problems.append(f"step {step.id!r} reads {', '.join(dupes)} twice")
            for name in PROMPT_PLACEHOLDER.findall(step.prompt):
                if name not in step.reads:
                    problems.append(
                        f"step {step.id!r} prompt places {{{{ {name} }}}}, which is not "
                        "one of the step's reads"
                    )
            schema = _resolve_schema(definition, step.output)
            if schema is None:
                continue
            found = _schema_problems(schema)
            if found:
                problems.extend(f"step {step.id!r} output {p}" for p in found)
                continue
            if not isinstance(schema, dict) or schema.get("type") != "object":
                problems.append(
                    f"step {step.id!r} output must be an object schema "
                    '({"type": "object", ...}): the model answers with a tool input'
                )
                continue
            bad = sorted(
                k
                for k in (schema.get("properties") or {})
                if not _TOOL_PROPERTY.match(k)
            )
            if bad:
                problems.append(
                    f"step {step.id!r} output property names {', '.join(map(repr, bad))} "
                    "are not accepted by Bedrock tool use (letters, digits, _ . -, at "
                    "most 64)"
                )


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
    # A wait_document step waits on a case identifier, and identifiers are stored as
    # lowercase words (cases.normalize_identifiers), which is also the shape a
    # document attribute key decodes to (idp-attr-claim-number is claim_number).
    for step in _walk(definition.steps):
        if isinstance(step, WaitDocumentStep) and not re.fullmatch(
            r"[a-z][a-z0-9_]{0,62}", step.correlate_by
        ):
            problems.append(
                f"step {step.id!r} correlateBy {step.correlate_by!r} is not an "
                "identifier name (a lowercase word: letters, digits, _)"
            )
    for ref in (definition.input, definition.output):
        if ref and ref.ref and ref.ref not in definition.schemas:
            problems.append(f"schema {ref.ref!r} is missing")

    _check_task_types(definition, problems)
    _check_actions_and_agents(definition, problems)

    _check_expressions(definition, problems)
    _check_forks(definition.steps, problems)
    problems.extend(finding.message for finding in check_models(definition.models))
    return problems


def validate_rule_set(
    rule_set: RuleSet, requires: Optional[Requirements] = None
) -> list[str]:
    """Problems a schema cannot catch, including a template's requirements when given."""
    from .dmn_guard import check_models

    problems = [finding.message for finding in check_models(rule_set.dmn)]
    for name in rule_set.declarations_override:
        if name not in rule_set.terms:
            problems.append(f"declarationsOverride names {name!r}, which is not a term")
    for name, declaration in rule_set.accumulators.items():
        term = rule_set.terms.get(declaration.term)
        if term is None:
            problems.append(
                f"accumulator {name!r} names term {declaration.term!r}, which is not a term"
            )
        elif term.type != "money":
            problems.append(
                f"accumulator {name!r} names term {declaration.term!r}, which is "
                f"{term.type}; an accumulator's plan amount is a money term"
            )
    if requires is not None:
        problems.extend(unmet_requirements(rule_set, requires))
    return problems


def unmet_requirements(rule_set: RuleSet, requires: Requirements) -> list[str]:
    """What a rule set lacks of a workflow template's ``requires``: each required term it
    does not have or has as another type, and each required decision none of its models
    defines. The messages name terms, types and decisions, never a term's value."""
    from .dmn_guard import decision_names

    problems = []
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
    available: set[str] = set()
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
