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
``definition_issues`` and ``rule_set_issues`` return the same problems as ``issues.Issue``
values, each with a JSON Pointer to the member it is about and a stable code.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from .issues import Issue, append, pointer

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
        # An error type of its own, which ``issues`` reports as expr.delimiters.
        raise PydanticCustomError(
            "jsonata_delimiters",
            "expected a JSONata expression written {% … %}, got {value}",
            {"value": repr(value)},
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
    #: Evaluates the decision once per item of this list (compiled to an inline Map
    #: state); ``inputs`` reads the item as ``$item``. The step's output is the list of
    #: the items' results, in order.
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
    ``matchFact`` (the identifier's name when empty). ``profile`` names the
    configuration profile the host must have processed the document under; a document
    processed under another one does not resolve the wait. Empty accepts the profile
    the upload selected (docs/workflows-design.md)."""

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
    """Reads a core service: a policy, accumulators, prior cases, or a JSON record."""

    type: Literal["lookup"]
    service: Literal["policy", "accumulator", "cases", "record"]
    #: A ``record`` lookup's folder under ``RECORD_ROOT``: the step reads
    #: ``<prefix><id>.json`` from the InputBucket, with ``id`` from ``args``.
    prefix: str = Field(default="", max_length=512)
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
    #: What the case still needs, as ``[{item, required_by?}]``: the shape a decision
    #: step names a missing input in. ``required_by`` is this step when not given.
    missing: Optional[Expression] = None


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
EXECUTABLE_LOOKUP_SERVICES = frozenset({"policy", "accumulator", "record"})
#: Lookups whose record can bind the case's rule set (``ruleSet: {id, revision?}``):
#: a policy, or a record that names one. A ``lookup`` term reads its field from it.
RULE_SET_LOOKUPS = ("policy", "record")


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


#: The InputBucket prefix every ``s3`` trigger's prefix lies under. The host does not
#: process an upload under it as an ordinary document (the case's own ``run_profile``
#: step submits it), and one EventBridge rule on this prefix feeds the trigger function
#: (``triggers``, ``docs/workflows-design.md``, "Triggers").
TRIGGER_INTAKE_ROOT = "workflow-intake/"
#: The InputBucket prefix every ``record`` lookup's prefix lies under. The host does not
#: process an object under it as a document: it is a JSON record a lookup reads.
RECORD_ROOT = "workflow-records/"
#: The most folders a trigger prefix may have, the root included: the trigger function
#: looks a key's claim up among this many of its folders in one read.
TRIGGER_MAX_DEPTH = 100
#: An input name a trigger maps: a JSON Schema property name a JSONata path can read.
TRIGGER_INPUT_NAME = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
#: A document attribute key (``idp_common.document_attributes.KEY_PATTERN``).
ATTRIBUTE_KEY_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,62}$"
#: The largest JSON file an ``s3`` trigger with ``body`` reads, in bytes. The case's
#: inputs travel in the context a task receives, which Step Functions limits to 256 KiB.
TRIGGER_BODY_MAX_BYTES = 64 * 1024


class ObjectUriSource(_Strict):
    """The arriving object as ``s3://<bucket>/<key>``, the form a run_profile step's
    ``document`` takes."""

    source: Literal["object_uri"] = Field(alias="from")


class KeySource(_Strict):
    """The arriving object's key."""

    source: Literal["key"] = Field(alias="from")


class KeySegmentSource(_Strict):
    """One ``/``-separated segment of the key: ``0`` is the first (the intake root's own
    name), ``-1`` the last (the file name). An index the key does not have leaves the
    input unset."""

    source: Literal["key_segment"] = Field(alias="from")
    index: int = Field(ge=-32, le=31)


class AttributeSource(_Strict):
    """A document attribute the object carries: ``x-amz-meta-idp-attr-<name>`` user
    metadata (``-`` in the metadata name is ``_`` in the attribute name) or its
    attributes sidecar, read as the host's intake reads them. An attribute the object
    does not carry leaves the input unset."""

    source: Literal["attribute"] = Field(alias="from")
    name: str = Field(pattern=ATTRIBUTE_KEY_PATTERN)


class UploadTimeSource(_Strict):
    """When the object was uploaded, from its ``Last-Modified``, in UTC: a date-time
    such as ``2026-12-08T10:22:31Z``, or with ``format`` ``date`` the date alone."""

    source: Literal["upload_time"] = Field(alias="from")
    format: Literal["date-time", "date"] = "date-time"


InputSource = Annotated[
    Union[
        ObjectUriSource, KeySource, KeySegmentSource, AttributeSource, UploadTimeSource
    ],
    Field(discriminator="source"),
]


class TriggerBody(_Strict):
    """A ``.json`` object's members are the case's ``inputs``, as an SQS message's body
    is (``triggers.body_inputs``)."""

    #: Inputs whose values are file names beside the JSON object, or lists of them. A
    #: name becomes the ``s3://`` URI of the file it names.
    documents: list[Annotated[str, Field(pattern=TRIGGER_INPUT_NAME)]] = Field(
        default_factory=list, max_length=50
    )


class S3Trigger(_Strict):
    """Starts a case when an object is created under ``prefix`` in the InputBucket."""

    id: str = Field(pattern=ID_PATTERN)
    kind: Literal["s3"]
    #: Under ``TRIGGER_INTAKE_ROOT`` and ending ``/``.
    prefix: str = Field(min_length=1, max_length=512)
    #: When set, only a ``.json`` object starts a case, and its body is the case's
    #: inputs.
    body: Optional[TriggerBody] = None
    #: Each workflow input the case starts with, and where its value comes from. With
    #: ``body``, these replace the body's members of the same name.
    inputs: dict[Annotated[str, Field(pattern=TRIGGER_INPUT_NAME)], InputSource] = (
        Field(default_factory=dict, max_length=50)
    )


class SqsTrigger(_Strict):
    """Starts a case for each message on an SQS queue the definition binds; the message
    body is the case's ``inputs``."""

    id: str = Field(pattern=ID_PATTERN)
    kind: Literal["sqs"]
    #: A key of the definition's ``bindings`` whose binding is an SQS queue.
    queue: str = Field(pattern=ID_PATTERN)


Trigger = Annotated[Union[S3Trigger, SqsTrigger], Field(discriminator="kind")]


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
    #: What starts a case besides ``startCase``: an object under an InputBucket prefix,
    #: or a message on a bound SQS queue. Wired when the revision is approved.
    triggers: list[Trigger] = Field(default_factory=list, max_length=10)
    #: The step a refer goes to when a step names none. Empty means the runtime's built-in
    #: ``refer`` verdict.
    refer: str = ""
    steps: list[Step] = Field(min_length=1)


TermType = Literal[
    "money", "percent", "number", "integer", "string", "boolean", "date", "list"
]
#: Where a term's value comes from. A term that names none is ``document``.
TermSource = Literal["document", "owner", "lookup", "computed"]
#: A term name: a lowercase word, as a DMN model reads it (``Parameters.<name>``).
TERM_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
#: A ``lookup`` term's field: a dotted path through the record's objects.
LOOKUP_FIELD = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$")


def term_value_error(type_: str, value: Any) -> Optional[str]:
    """Why ``value`` is not a value of a ``type_`` term, or None when it is. The message
    quotes the value, so it is for a rule set's author, never for a case's record."""
    if type_ in ("money", "percent", "number"):
        if isinstance(value, bool) or isinstance(value, float):
            return (
                f"a {type_} term is a decimal string or an integer, not {value!r}; "
                "a float cannot hold an amount exactly"
            )
        try:
            Decimal(str(value))
        except InvalidOperation:
            return f"{value!r} is not a decimal"
    elif type_ == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        return f"an integer term needs an integer, not {value!r}"
    elif type_ == "boolean" and not isinstance(value, bool):
        return f"a boolean term needs true or false, not {value!r}"
    elif type_ in ("string", "date") and not isinstance(value, str):
        return f"a {type_} term needs text, not {value!r}"
    elif type_ == "list" and not isinstance(value, list):
        return f"a list term needs a list, not {value!r}"
    return None


class TermLookup(_Strict):
    """Where a ``lookup`` term's value is read when a case runs."""

    service: str = Field(description="The record service: policy or record.")
    field: str = Field(
        description="A dotted path into the record, such as declarations.deductible_annual."
    )


class Term(_Strict):
    """A parameter: a named, typed value the rules read, and where it comes from.

    ``document`` (the default) holds a value from a source document and its ``cite``;
    ``owner`` holds a value the rule set's owner set, with a ``note`` saying why;
    ``lookup`` is read from a record when a case runs, with ``value`` as the default;
    ``computed`` has no value, and a DMN decision of the term's name works it out.
    Which members each source needs is checked by ``rule_set_issues``."""

    type: TermType
    value: Any = None
    cite: Optional[Citation] = None
    label: str = Field(default="", description="The name people see.")
    source: TermSource = "document"
    note: str = Field(default="", description="Why an owner set this value.")
    set_by: str = Field(
        default="", alias="setBy", description="Who set an owner-set value."
    )
    set_at: str = Field(
        default="", alias="setAt", description="When, as ISO 8601 date and time."
    )
    lookup: Optional[TermLookup] = None
    expression: str = Field(
        default="", description="A computed term's FEEL expression, shown to people."
    )

    @model_validator(mode="after")
    def _typed(self) -> "Term":
        if self.value is not None:
            problem = term_value_error(self.type, self.value)
            if problem:
                raise ValueError(problem)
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
    #: The parameters the rules read, by name. A decision step passes their values in
    #: (``'Parameters': $context.policy.terms``); see ``Term``.
    terms: dict[str, Term] = Field(default_factory=dict)
    #: DMN models by name; a decision step names one as ``ruleset:<name>``.
    dmn: dict[str, str] = Field(default_factory=dict)
    #: Terms the policy's declaration of the same name replaces: a ``lookup`` of
    #: ``declarations.<name>`` with the term's value as the default.
    declarations_override: list[str] = Field(
        default_factory=list, alias="declarationsOverride"
    )
    #: Running totals by accumulator name. The plan amount is the named money term's
    #: resolved value (a lookup's value, or the policy's declaration of it when the term
    #: is in ``declarationsOverride``); the policy service stores the amount used;
    #: remaining is derived, never stored.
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


def _walk_located(steps: list[Any], base: str = "/steps"):
    """``(step, pointer)`` for every step, branches included, as ``_walk`` orders them."""
    for index, step in enumerate(steps):
        here = f"{base}/{index}"
        yield step, here
        if isinstance(step, ForkStep):
            for number, branch in enumerate(step.branches):
                yield from _walk_located(
                    branch.steps, f"{here}/branches/{number}/steps"
                )


def _alias(model: Any, attribute: str) -> str:
    """The member name a field has in the document (its alias, or its own name)."""
    info = type(model).model_fields.get(attribute)
    return (info.alias if info is not None else None) or attribute


def _target_fields(step: Any) -> list[tuple[str, tuple[Any, ...], str]]:
    """Every (field, pointer tokens under the step, step id) a step can transfer to."""
    out: list[tuple[str, tuple[Any, ...], str]] = []
    for field in ("next", "on_error", "on_timeout", "on_refer", "on_not_found"):
        value = getattr(step, field, "")
        if value:
            out.append((field, (_alias(step, field),), value))
    if isinstance(step, SwitchStep):
        out.extend(
            (f"cases[{case.name}].then", ("cases", index, "then"), case.then)
            for index, case in enumerate(step.cases)
        )
        if step.default:
            out.append(("default", ("default",), step.default))
    return out


def _targets(step: Any) -> list[tuple[str, str]]:
    """Every (field, step id) a step can transfer to."""
    return [(field, target) for field, _, target in _target_fields(step)]


#: Context keys the runtime owns. No export may write them.
RESERVED_CONTEXT_KEYS = frozenset({"caseId", "workflow", "ruleSet", "verdict"})
#: Context keys the runtime writes as steps run (``decisions.<stepId>`` after a decision,
#: ``accumulators`` after an accumulate, ``ruleSet`` after a lookup that binds one).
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
    "missing",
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


def _expression_fields(step: Any) -> list[tuple[str, tuple[Any, ...], str]]:
    """Every (field, pointer tokens under the step, JSONata expression) a step carries."""
    out: list[tuple[str, tuple[Any, ...], str]] = [
        (field, (_alias(step, field),), getattr(step, field))
        for field in _EXPRESSION_FIELDS
        if isinstance(getattr(step, field, None), str)
    ]
    if step.export is not None:
        out.append(("export.as", ("export", "as"), step.export.as_))
    if isinstance(step, SwitchStep):
        out.extend(
            (f"cases[{case.name}].when", ("cases", index, "when"), case.when)
            for index, case in enumerate(step.cases)
        )
    return out


def step_expressions(step: Any) -> list[tuple[str, str]]:
    """Every (field, JSONata expression) a step carries."""
    return [(field, expression) for field, _, expression in _expression_fields(step)]


def _sequence_writers(
    steps: list[Any],
) -> tuple[list[tuple[str, Any, tuple[Any, ...]]], list[Any]]:
    """``(key, step, pointer tokens under the step)`` for every top-level context key a
    sequence (and the forks in it) writes, in order, and the steps whose export keys
    cannot be read statically."""
    writers: list[tuple[str, Any, tuple[Any, ...]]] = []
    dynamic: list[Any] = []
    for step in _walk(steps):
        if step.export is not None:
            found = static_export_keys(step.export.as_)
            if found is None:
                dynamic.append(step)
            else:
                writers.extend((key, step, ("export", "as")) for key in found)
        if isinstance(step, AccumulateStep):
            writers.append(("accumulators", step, ("deltas",)))
        if isinstance(step, LookupStep) and step.service in RULE_SET_LOOKUPS:
            writers.append(("ruleSet", step, ("service",)))
    return writers, dynamic


def sequence_writes(steps: list[Any]) -> tuple[set[str], list[str]]:
    """Top-level context keys a sequence (and the forks in it) writes, and the ids of
    steps whose export keys cannot be read statically."""
    writers, dynamic = _sequence_writers(steps)
    return {key for key, _, _ in writers}, [step.id for step in dynamic]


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


class _Found:
    """The issues one validation finds, with the pointer of every step it can name."""

    def __init__(self, definition: Optional[WorkflowDefinition] = None) -> None:
        self.items: list[Issue] = []
        self.paths: dict[int, str] = (
            {id(step): path for step, path in _walk_located(definition.steps)}
            if definition is not None
            else {}
        )

    def at(self, step: Any, *tokens: Any) -> str:
        """The pointer of ``step``, or of a member under it."""
        return append(self.paths[id(step)], *tokens)

    def add(
        self, path: str, code: str, message: str, step: Optional[Any] = None
    ) -> None:
        self.items.append(
            Issue(path, code, message, step.id if step is not None else None)
        )


def _check_expressions(definition: WorkflowDefinition, found: _Found) -> None:
    for step in _walk(definition.steps):
        for field, tokens, expression in _expression_fields(step):
            if not JSONATA.match(expression):
                # Parsing does not check the published schema's pattern, and the
                # compiler reads what lies between a value's first and last two
                # characters as JSONata: an amount of "486.00" would pay 6.
                found.add(
                    found.at(step, *tokens),
                    "expr.delimiters",
                    f"step {step.id!r} {field} is not a JSONata expression written "
                    "{% … %}",
                    step,
                )
                continue
            if references(expression, "states"):
                found.add(
                    found.at(step, *tokens),
                    "expr.states",
                    f"step {step.id!r} {field} reads $states, which is not part of the "
                    "definition language; use $context, $input or $output",
                    step,
                )
            if references(expression, "output") and (
                field != "export.as" or step.type not in STEPS_WITH_OUTPUT
            ):
                found.add(
                    found.at(step, *tokens),
                    "expr.output",
                    f"step {step.id!r} {field} reads $output, which only the export of "
                    "a step with a result can read",
                    step,
                )
            if references(expression, "item") and not (
                field == "inputs" and isinstance(step, DecisionStep) and step.for_each
            ):
                found.add(
                    found.at(step, *tokens),
                    "expr.item",
                    f"step {step.id!r} {field} reads $item, which only the inputs of "
                    "a decision with forEach can read",
                    step,
                )
        if step.export is not None:
            keys = static_export_keys(step.export.as_) or []
            reserved = sorted(set(keys) & RESERVED_CONTEXT_KEYS)
            if reserved:
                found.add(
                    found.at(step, "export", "as"),
                    "export.reserved_key",
                    f"step {step.id!r} exports {', '.join(reserved)}, which the runtime owns",
                    step,
                )


def _check_forks(steps: list[Any], found: _Found) -> None:
    for step in steps:
        if not isinstance(step, ForkStep):
            continue
        names = [branch.name for branch in step.branches]
        for name in sorted({n for n in names if names.count(n) > 1}):
            second = [i for i, n in enumerate(names) if n == name][1]
            found.add(
                found.at(step, "branches", second, "name"),
                "fork.duplicate_branch",
                f"fork {step.id!r} has two branches named {name!r}",
                step,
            )
        owner: dict[str, str] = {}
        for branch in step.branches:
            writers, dynamic = _sequence_writers(branch.steps)
            keys = {key for key, _, _ in writers}
            for inner in dynamic:
                found.add(
                    found.at(inner, "export", "as"),
                    "fork.dynamic_export",
                    f"fork {step.id!r} branch {branch.name!r}: step {inner.id!r} exports "
                    "with an expression whose keys are not literal; inside a fork write "
                    "$merge([$context, {'key': …}]) so the join knows what each branch "
                    "writes",
                    inner,
                )
            if "decisions" in keys:
                _, writer, tokens = next(w for w in writers if w[0] == "decisions")
                found.add(
                    found.at(writer, *tokens),
                    "fork.writes_decisions",
                    f"fork {step.id!r} branch {branch.name!r} exports decisions, which "
                    "the runtime writes",
                    writer,
                )
            for key in sorted(keys - {"decisions"}):
                if key in owner:
                    _, writer, tokens = next(w for w in writers if w[0] == key)
                    found.add(
                        found.at(writer, *tokens),
                        "fork.key_conflict",
                        f"fork {step.id!r}: branches {owner[key]!r} and {branch.name!r} "
                        f"both write {key!r}; the join merges branch exports, so each key "
                        "has one writer",
                        writer,
                    )
                else:
                    owner[key] = branch.name
            _check_forks(branch.steps, found)


def _check_task_types(definition: WorkflowDefinition, found: _Found) -> None:
    for type_id, task_type in definition.task_types.items():
        if not task_type.questionnaire.questions:
            found.add(
                pointer("taskTypes", type_id, "questionnaire"),
                "task.no_questions",
                f"task type {type_id!r} has no questions; a task is answered by its "
                "questionnaire",
            )
        if task_type.override is not None and references(
            task_type.override.when, "states"
        ):
            found.add(
                pointer("taskTypes", type_id, "override", "when"),
                "expr.states",
                f"task type {type_id!r} override.when reads $states, which is not part "
                "of the definition language; use $context, $input or $output",
            )
    for step in _walk(definition.steps):
        if not isinstance(step, HumanTaskStep):
            continue
        task_type = definition.task_types.get(step.task_type)
        if task_type is None:
            found.add(
                found.at(step, "taskType"),
                "ref.unknown_task_type",
                f"step {step.id!r} names taskType {step.task_type!r}, which is not "
                "one of this definition's taskTypes",
                step,
            )
            continue
        if step.queue and not re.match(TASK_QUEUE_PATTERN, step.queue):
            found.add(
                found.at(step, "queue"),
                "value.queue",
                f"step {step.id!r} queue {step.queue!r} is not a review queue id "
                "(lowercase letters, digits, _ . -)",
                step,
            )
        if task_type.sla_seconds and task_type.sla_seconds > step.timeout_seconds:
            # The task type's sla_seconds is always in the document; the step's
            # timeoutSeconds may be its default, and so absent.
            found.add(
                pointer("taskTypes", step.task_type, "sla_seconds"),
                "task.sla_after_timeout",
                f"step {step.id!r}: task type {step.task_type!r} is due after "
                f"{task_type.sla_seconds}s, later than the step's timeoutSeconds "
                f"({step.timeout_seconds}s), when the task expires",
                step,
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


def _schema_at(found: _Found, step: Any, field: str, ref: SchemaRef) -> str:
    """Where the schema a step's ``SchemaRef`` resolves to is written: inline under the
    step, or in the definition's ``schemas``."""
    if ref.schema_ is not None:
        return found.at(step, _alias(step, field), "schema")
    return pointer("schemas", ref.ref or "")


def _schema_problems(schema: Any) -> list[str]:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError

    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        return [f"is not a valid JSON Schema ({error.message[:200]})"]
    return []


def _check_actions_and_agents(definition: WorkflowDefinition, found: _Found) -> None:
    for step in _walk(definition.steps):
        if step.export is not None and AGENT_OUTPUTS_KEY in (
            static_export_keys(step.export.as_) or []
        ):
            found.add(
                found.at(step, "export", "as"),
                "export.reserved_key",
                f"step {step.id!r} exports {AGENT_OUTPUTS_KEY}, which the runtime writes",
                step,
            )
        if isinstance(step, ActionStep):
            if step.target not in definition.bindings:
                found.add(
                    found.at(step, "target"),
                    "ref.unknown_binding",
                    f"step {step.id!r} names target {step.target!r}, which is not one "
                    "of this definition's bindings",
                    step,
                )
            if step.payload_schema is not None:
                schema = _resolve_schema(definition, step.payload_schema)
                if schema is not None:
                    where = _schema_at(
                        found, step, "payload_schema", step.payload_schema
                    )
                    for p in _schema_problems(schema):
                        found.add(
                            where,
                            "json_schema.invalid",
                            f"step {step.id!r} payloadSchema {p}",
                            step,
                        )
        elif isinstance(step, AgentStep):
            dupes = sorted({r for r in step.reads if step.reads.count(r) > 1})
            if dupes:
                second = [i for i, r in enumerate(step.reads) if r == dupes[0]][1]
                found.add(
                    found.at(step, "reads", second),
                    "agent.duplicate_read",
                    f"step {step.id!r} reads {', '.join(dupes)} twice",
                    step,
                )
            for name in PROMPT_PLACEHOLDER.findall(step.prompt):
                if name not in step.reads:
                    found.add(
                        found.at(step, "prompt"),
                        "agent.unknown_placeholder",
                        f"step {step.id!r} prompt places {{{{ {name} }}}}, which is not "
                        "one of the step's reads",
                        step,
                    )
            schema = _resolve_schema(definition, step.output)
            if schema is None:
                continue
            where = _schema_at(found, step, "output", step.output)
            problems = _schema_problems(schema)
            if problems:
                for p in problems:
                    found.add(
                        where,
                        "json_schema.invalid",
                        f"step {step.id!r} output {p}",
                        step,
                    )
                continue
            if not isinstance(schema, dict) or schema.get("type") != "object":
                found.add(
                    where,
                    "agent.output_not_object",
                    f"step {step.id!r} output must be an object schema "
                    '({"type": "object", ...}): the model answers with a tool input',
                    step,
                )
                continue
            bad = sorted(
                k
                for k in (schema.get("properties") or {})
                if not _TOOL_PROPERTY.match(k)
            )
            if bad:
                found.add(
                    append(where, "properties", bad[0]),
                    "agent.output_property_name",
                    f"step {step.id!r} output property names {', '.join(map(repr, bad))} "
                    "are not accepted by Bedrock tool use (letters, digits, _ . -, at "
                    "most 64)",
                    step,
                )


def prefix_problem(prefix: str, root: str, kind: str) -> Optional[tuple[str, str]]:
    """``(code, message)`` when ``prefix`` is not a usable folder under ``root``: an
    ``s3`` trigger's under ``TRIGGER_INTAKE_ROOT`` (``kind`` ``trigger``), or a
    ``record`` lookup's under ``RECORD_ROOT`` (``kind`` ``lookup``). The code is
    ``<kind>.prefix_outside_root`` or ``<kind>.prefix_invalid``.

    A prefix lies under ``root``, below it rather than equal to it, ends ``/`` (so a
    trigger claims exactly the keys under one folder and finds a key's trigger among
    the key's own folders, and a lookup reads one folder), and is written in the
    canonical form host prefix mappings use: S3 treats ``a//b`` and ``a/./b`` as other
    keys, which the EventBridge rule's literal prefix would not match."""
    from ..config.prefix_mappings import canonical_key, prefix_rejection_reason

    if not prefix.startswith(root) or prefix == root:
        return (
            f"{kind}.prefix_outside_root",
            f"prefix {prefix!r} must be a folder under {root}, such as {root}claims/",
        )
    reason = prefix_rejection_reason(prefix)
    if reason:
        return f"{kind}.prefix_invalid", f"prefix {prefix!r}: {reason}"
    if not prefix.endswith("/"):
        return (
            f"{kind}.prefix_invalid",
            f"prefix {prefix!r} must end with '/': it names a folder",
        )
    if canonical_key(prefix) != prefix:
        return (
            f"{kind}.prefix_invalid",
            f"prefix {prefix!r} is not in canonical form ({canonical_key(prefix)!r})",
        )
    if prefix.count("/") > TRIGGER_MAX_DEPTH:
        return (
            f"{kind}.prefix_invalid",
            f"prefix {prefix!r} has more than {TRIGGER_MAX_DEPTH} folders",
        )
    return None


def _declared_inputs(definition: WorkflowDefinition) -> Optional[set[str]]:
    """The input names the input schema declares, or None when it does not close them
    (no object schema with properties, or additionalProperties that admits others)."""
    if definition.input is None:
        return None
    schema = _resolve_schema(definition, definition.input)
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return None
    extra = schema.get("additionalProperties")
    if extra is True or isinstance(extra, dict):
        return None
    return set(schema["properties"])


def _check_triggers(definition: WorkflowDefinition, found: _Found) -> None:
    seen: dict[str, int] = {}
    prefixes: list[tuple[int, str]] = []
    queues: dict[str, int] = {}
    declared = _declared_inputs(definition)
    for index, trigger in enumerate(definition.triggers):
        if trigger.id in seen:
            found.add(
                pointer("triggers", index, "id"),
                "trigger.duplicate_id",
                f"trigger id {trigger.id!r} is used more than once",
            )
        seen.setdefault(trigger.id, index)
        if isinstance(trigger, S3Trigger):
            problem = prefix_problem(trigger.prefix, TRIGGER_INTAKE_ROOT, "trigger")
            if problem:
                found.add(
                    pointer("triggers", index, "prefix"),
                    problem[0],
                    f"trigger {trigger.id!r} {problem[1]}",
                )
            else:
                for other_index, other in prefixes:
                    if other.startswith(trigger.prefix) or trigger.prefix.startswith(
                        other
                    ):
                        found.add(
                            pointer("triggers", index, "prefix"),
                            "trigger.prefix_overlap",
                            f"trigger {trigger.id!r} prefix {trigger.prefix!r} "
                            f"overlaps trigger "
                            f"{definition.triggers[other_index].id!r} prefix "
                            f"{other!r}: an object under both would match two triggers",
                        )
                        break
                prefixes.append((index, trigger.prefix))
            for name in trigger.inputs:
                if declared is not None and name not in declared:
                    found.add(
                        pointer("triggers", index, "inputs", name),
                        "trigger.unknown_input",
                        f"trigger {trigger.id!r} maps input {name!r}, which the "
                        "workflow's input schema does not declare",
                    )
            documents = trigger.body.documents if trigger.body else []
            for position, name in enumerate(documents):
                where = pointer("triggers", index, "body", "documents", position)
                if declared is not None and name not in declared:
                    found.add(
                        where,
                        "trigger.unknown_input",
                        f"trigger {trigger.id!r} names document input {name!r}, "
                        "which the workflow's input schema does not declare",
                    )
                elif name in trigger.inputs:
                    found.add(
                        where,
                        "trigger.document_mapped",
                        f"trigger {trigger.id!r} names input {name!r} as a document "
                        "and maps it from the upload, which would replace the document",
                    )
        else:
            binding = definition.bindings.get(trigger.queue)
            if binding is None:
                found.add(
                    pointer("triggers", index, "queue"),
                    "ref.unknown_binding",
                    f"trigger {trigger.id!r} names queue {trigger.queue!r}, which is "
                    "not one of this definition's bindings",
                )
            elif not isinstance(binding, SqsBinding):
                found.add(
                    pointer("triggers", index, "queue"),
                    "trigger.queue_not_sqs",
                    f"trigger {trigger.id!r} names binding {trigger.queue!r}, which "
                    "is not an SQS queue",
                )
            elif trigger.queue in queues:
                found.add(
                    pointer("triggers", index, "queue"),
                    "trigger.duplicate_queue",
                    f"trigger {trigger.id!r} names queue {trigger.queue!r}, which "
                    f"trigger {definition.triggers[queues[trigger.queue]].id!r} "
                    "already reads",
                )
            queues.setdefault(trigger.queue, index)


def _check_lookups(definition: WorkflowDefinition, found: _Found) -> None:
    """A ``record`` lookup's prefix is a folder under ``RECORD_ROOT``, and no other
    lookup has one."""
    for step in _walk(definition.steps):
        if not isinstance(step, LookupStep):
            continue
        if step.service == "record":
            problem = prefix_problem(step.prefix, RECORD_ROOT, "lookup")
            if problem:
                found.add(
                    found.at(step, "prefix"),
                    problem[0],
                    f"step {step.id!r} {problem[1]}",
                    step,
                )
        elif step.prefix:
            found.add(
                found.at(step, "prefix"),
                "lookup.unused_prefix",
                f"step {step.id!r} has a prefix, which only a record lookup reads",
                step,
            )


def definition_issues(definition: WorkflowDefinition) -> list[Issue]:
    """``validate_definition``'s problems as issues, one each and in the same order.

    Pointers name members by their aliases (``onError``); ``definitions.issues_of``
    rewrites one to the field name when the posted document used that instead."""
    from .dmn_guard import check_models

    found = _Found(definition)

    # Ids are unique across the whole definition, branches included. The pointer is the
    # id of the second step that uses one; the others are found by stepId.
    occurrences: dict[str, list[str]] = {}
    for step, path in _walk_located(definition.steps):
        occurrences.setdefault(step.id, []).append(path)
    for sid, paths in occurrences.items():
        if len(paths) > 1:
            found.items.append(
                Issue(
                    append(paths[1], "id"),
                    "id.duplicate",
                    f"step id {sid!r} is used {len(paths)} times",
                    sid,
                )
            )

    def check_scope(steps: list[Any], where: str) -> None:
        ids = {step.id for step in steps}
        for index, step in enumerate(steps):
            for field, tokens, target in _target_fields(step):
                if target not in ids:
                    found.add(
                        found.at(step, *tokens),
                        "ref.unknown_step",
                        f"{where}step {step.id!r} {field} names {target!r}, "
                        "which is not a step in the same sequence",
                        step,
                    )
            last = index == len(steps) - 1
            ends = isinstance(step, (VerdictStep, SwitchStep)) or step.next
            if last and not ends and where == "":
                found.add(
                    found.at(step),
                    "flow.no_end",
                    f"step {step.id!r} is the last step and does not end the case: "
                    "make it a verdict or give it next",
                    step,
                )
            if isinstance(step, ForkStep):
                for branch in step.branches:
                    check_scope(
                        branch.steps, f"fork {step.id!r} branch {branch.name!r}: "
                    )
                    verdict = next(
                        (s for s in branch.steps if isinstance(s, VerdictStep)), None
                    )
                    if verdict is not None:
                        found.add(
                            found.at(verdict),
                            "fork.verdict_in_branch",
                            f"fork {step.id!r} branch {branch.name!r} contains a verdict; "
                            "a branch rejoins the fork, so only the main sequence ends a case",
                            verdict,
                        )

    check_scope(definition.steps, "")
    if definition.refer and definition.refer not in {s.id for s in definition.steps}:
        found.add(
            pointer("refer"),
            "ref.unknown_step",
            f"refer names {definition.refer!r}, which is not a top-level step",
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
                found.add(
                    found.at(step, _alias(step, field), "ref"),
                    "ref.unknown_schema",
                    f"step {step.id!r} {field} names schema {ref.ref!r}, which is missing",
                    step,
                )
        if isinstance(step, (DecisionStep, CollectSetStep)):
            if (
                not RULESET_REF.match(step.model)
                and step.model not in definition.models
            ):
                found.add(
                    found.at(step, "model"),
                    "ref.unknown_model",
                    f"step {step.id!r} names model {step.model!r}, which is neither one of "
                    "this definition's models nor ruleset:<name>",
                    step,
                )
    # A wait_document step waits on a case identifier, and identifiers are stored as
    # lowercase words (cases.normalize_identifiers), which is also the shape a
    # document attribute key decodes to (idp-attr-claim-number is claim_number).
    for step in _walk(definition.steps):
        if isinstance(step, WaitDocumentStep) and not re.fullmatch(
            r"[a-z][a-z0-9_]{0,62}", step.correlate_by
        ):
            found.add(
                found.at(step, "correlateBy"),
                "value.identifier",
                f"step {step.id!r} correlateBy {step.correlate_by!r} is not an "
                "identifier name (a lowercase word: letters, digits, _)",
                step,
            )
    for member, ref in (("input", definition.input), ("output", definition.output)):
        if ref and ref.ref and ref.ref not in definition.schemas:
            found.add(
                pointer(member, "ref"),
                "ref.unknown_schema",
                f"schema {ref.ref!r} is missing",
            )

    _check_task_types(definition, found)
    _check_actions_and_agents(definition, found)
    _check_triggers(definition, found)
    _check_lookups(definition, found)

    _check_expressions(definition, found)
    _check_forks(definition.steps, found)
    for finding in check_models(definition.models):
        found.add(
            pointer("models", finding.model), f"dmn.{finding.code}", finding.message
        )
    return found.items


def validate_definition(definition: WorkflowDefinition) -> list[str]:
    """Problems a schema cannot catch. An empty list means the definition is usable."""
    return [issue.message for issue in definition_issues(definition)]


def _check_term(name: str, term: Term, decisions: set[str], found: _Found) -> None:
    """What a term's source needs: see ``Term``. Each message names the term and the
    member, never the term's value."""
    at = ("terms", name)
    if not TERM_NAME.match(name):
        found.add(
            pointer(*at),
            "term.name",
            f"term {name!r} is not a term name (a lowercase word of letters, digits "
            "and _, at most 64 characters, starting with a letter)",
        )
    source = term.source
    if source != "lookup" and term.lookup is not None:
        found.add(
            pointer(*at, "lookup"),
            "term.unused_member",
            f"term {name!r} has lookup, which only a lookup term reads; "
            f"its source is {source}",
        )
    if source != "computed" and term.expression:
        found.add(
            pointer(*at, "expression"),
            "term.unused_member",
            f"term {name!r} has an expression, which only a computed term has; "
            f"its source is {source}",
        )
    if source in ("document", "owner") and term.value is None:
        found.add(
            pointer(*at, "value"),
            "term.missing_value",
            f"term {name!r} has no value; a {source} term holds its value",
        )
    if source == "document":
        if term.cite is None:
            found.add(
                pointer(*at, "cite"),
                "term.missing_cite",
                f"term {name!r} has no cite; a document term cites the section "
                "its value comes from",
            )
        elif not term.cite.section.strip():
            found.add(
                pointer(*at, "cite", "section"),
                "term.missing_cite",
                f"term {name!r} cites no section; a document term cites the section "
                "its value comes from",
            )
    elif source == "owner" and not term.note.strip():
        found.add(
            pointer(*at, "note"),
            "term.missing_note",
            f"term {name!r} has no note; an owner-set term says why it has its value",
        )
    elif source == "lookup":
        if term.lookup is None:
            found.add(
                pointer(*at, "lookup"),
                "term.missing_lookup",
                f"term {name!r} has no lookup; a lookup term names the service and "
                "field its value is read from",
            )
        else:
            if term.lookup.service not in RULE_SET_LOOKUPS:
                found.add(
                    pointer(*at, "lookup", "service"),
                    "term.lookup_service",
                    f"term {name!r} looks up service {term.lookup.service!r}; a term "
                    "can look up only " + ", ".join(RULE_SET_LOOKUPS),
                )
            if not LOOKUP_FIELD.match(term.lookup.field):
                found.add(
                    pointer(*at, "lookup", "field"),
                    "term.lookup_field",
                    f"term {name!r} looks up field {term.lookup.field!r}, which is "
                    "not a dotted path (names of letters, digits, _ or -, joined by .)",
                )
    elif source == "computed":
        if term.value is not None:
            found.add(
                pointer(*at, "value"),
                "term.computed_value",
                f"term {name!r} is computed and has a value; the DMN decision "
                f"{name!r} works it out, so it has none",
            )
        if not term.expression.strip():
            found.add(
                pointer(*at, "expression"),
                "term.missing_expression",
                f"term {name!r} is computed and has no expression; it is shown to "
                "people as how the value is worked out",
            )
        if name not in decisions:
            found.add(
                pointer(*at),
                "term.missing_decision",
                f"term {name!r} is computed, and no model in the rule set has a "
                f"decision named {name!r} to work it out",
            )


def rule_set_issues(
    rule_set: RuleSet, requires: Optional[Requirements] = None
) -> list[Issue]:
    """``validate_rule_set``'s problems as issues, one each and in the same order.

    ``requires.missing_decision`` has no location in the rule set (no one model is where
    the decision belongs), so its path is ``""``."""
    from .dmn_guard import check_models, decision_names

    found = _Found()
    for finding in check_models(rule_set.dmn):
        found.add(pointer("dmn", finding.model), f"dmn.{finding.code}", finding.message)
    decisions: set[str] = set()
    for xml in rule_set.dmn.values():
        decisions.update(decision_names(xml))
    for name, term in rule_set.terms.items():
        _check_term(name, term, decisions, found)
    for index, name in enumerate(rule_set.declarations_override):
        term = rule_set.terms.get(name)
        if term is None:
            found.add(
                pointer("declarationsOverride", index),
                "ref.unknown_term",
                f"declarationsOverride names {name!r}, which is not a term",
            )
        elif term.source == "computed" or (
            term.source == "lookup"
            and term.lookup is not None
            and term.lookup.field != f"declarations.{name}"
        ):
            found.add(
                pointer("declarationsOverride", index),
                "term.override_source",
                f"declarationsOverride names {name!r}, which is a {term.source} term; "
                f"declarationsOverride reads declarations.{name}, so it can name only "
                "a document, owner-set or lookup term that reads that field",
            )
    for name, declaration in rule_set.accumulators.items():
        term = rule_set.terms.get(declaration.term)
        if term is None:
            found.add(
                pointer("accumulators", name, "term"),
                "ref.unknown_term",
                f"accumulator {name!r} names term {declaration.term!r}, which is not a term",
            )
        elif term.type != "money":
            found.add(
                pointer("accumulators", name, "term"),
                "accumulator.term_not_money",
                f"accumulator {name!r} names term {declaration.term!r}, which is "
                f"{term.type}; an accumulator's plan amount is a money term",
            )
        elif term.source == "computed":
            found.add(
                pointer("accumulators", name, "term"),
                "accumulator.term_computed",
                f"accumulator {name!r} names term {declaration.term!r}, which is "
                "computed by the DMN; an accumulator's plan amount needs a value when "
                "the policy is looked up",
            )
    if requires is not None:
        for name, type_ in requires.terms.items():
            term = rule_set.terms.get(name)
            if term is None:
                found.add(
                    pointer("terms", name),
                    "requires.missing_term",
                    f"the template requires term {name!r}, which the rule set lacks",
                )
            elif term.type != type_:
                found.add(
                    pointer("terms", name, "type"),
                    "requires.term_type",
                    f"the template requires term {name!r} as {type_}; the rule set has {term.type}",
                )
        # Reported alongside any term problem, so one refusal names everything missing.
        for name in requires.decisions:
            if name not in decisions:
                found.add(
                    "",
                    "requires.missing_decision",
                    f"the template requires decision {name!r}, which no model in the rule set defines",
                )
    return found.items


def validate_rule_set(
    rule_set: RuleSet, requires: Optional[Requirements] = None
) -> list[str]:
    """Problems a schema cannot catch, including a template's requirements when given."""
    return [issue.message for issue in rule_set_issues(rule_set, requires)]


def unmet_requirements(rule_set: RuleSet, requires: Requirements) -> list[str]:
    """What a rule set lacks of a workflow template's ``requires``: each required term it
    does not have or has as another type, and each required decision none of its models
    defines. The messages name terms, types and decisions, never a term's value."""
    return [
        issue.message
        for issue in rule_set_issues(rule_set, requires)
        if issue.code.startswith("requires.")
    ]


def field_names_by_alias() -> dict[str, tuple[str, ...]]:
    """Each alias the formats use, with the field names it stands for. Both are accepted
    in a document (``populate_by_name``), so a pointer built from the alias is rewritten
    to the field name when that is what a document wrote (``issues.as_posted``)."""
    out: dict[str, set[str]] = {}
    pending: list[type] = [_Strict]
    while pending:
        model = pending.pop()
        pending.extend(model.__subclasses__())
        for name, info in getattr(model, "model_fields", {}).items():
            if info.alias and info.alias != name:
                out.setdefault(info.alias, set()).add(name)
    return {alias: tuple(sorted(names)) for alias, names in out.items()}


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
