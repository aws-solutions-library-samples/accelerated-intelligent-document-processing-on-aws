# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Validation problems addressed by JSON Pointer, for an editor that marks the field.

A definition's or rule set's ``problems`` are prose. An ``Issue`` carries the same text
as ``message`` and adds where it is and what kind it is:

* ``path``: an RFC 6901 JSON Pointer into the document as it was posted
  (``/steps/2/cases/0/then``, ``/steps/3/branches/1/steps/0/model``,
  ``/dmn/claim~1assessment``). Pydantic's discriminator tag (the ``decision`` in its
  ``steps/0/decision/model``) is not a member of the document, so it is not in the
  pointer. A pointer to a member that is required and absent (``schema.required``,
  ``schema.discriminator``, ``requires.missing_term``, and a ``term.missing_*`` whose
  member is absent) names where it belongs: its parent resolves and the last token does
  not. ``""`` is the whole document.
* ``code``: one of ``CODES``, stable across releases; the message's wording is not.
* ``step_id`` (``stepId`` on the wire): the step the problem belongs to, when one does.

``validate_definition`` and ``validate_rule_set`` produce one issue per problem, in the
same order, so ``[issue.message for issue in issues] == problems`` always holds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

#: Every issue code, with what it means. The ``dmn.`` codes are ``dmn.`` followed by the
#: DMN guard's finding code (``dmn_guard``), listed here so the set is closed.
CODES: dict[str, str] = {
    # Schema: the document does not match idp-workflow/1 or idp-ruleset/1.
    "schema.required": "a required member is absent",
    "schema.extra": "a member the format does not have",
    "schema.type": "a value of the wrong JSON type",
    "schema.enum": "a value outside the allowed literals",
    "schema.discriminator": "a step's type or a binding's kind is absent or unknown",
    "schema.pattern": "a string, or an object key, that does not match its pattern",
    "schema.length": "a string, list or object that is too short or too long",
    "schema.range": "a number outside its bounds",
    "schema.value": "a value a field's own rule refuses (a term's value, a SchemaRef "
    "with both or neither of schema and ref, a questionnaire)",
    "schema.invalid": "any other schema failure",
    # References that do not resolve.
    "ref.unknown_step": "names a step that is not in the same sequence (or, for "
    "refer, not a top-level step)",
    "ref.unknown_schema": "names a schema file that is not in schemas",
    "ref.unknown_model": "names a model that is neither the definition's nor "
    "ruleset:<name>",
    "ref.unknown_task_type": "names a task type that is not in taskTypes",
    "ref.unknown_binding": "names a target that is not in bindings",
    "ref.unknown_term": "names a term that is not in terms",
    # Structure.
    "id.duplicate": "a step id used more than once in the definition",
    "flow.no_end": "the last top-level step neither ends the case nor names next",
    "fork.duplicate_branch": "two branches of one fork have the same name",
    "fork.verdict_in_branch": "a verdict inside a fork branch",
    "fork.dynamic_export": "an export inside a fork whose keys are not literal",
    "fork.writes_decisions": "a fork branch exports decisions",
    "fork.key_conflict": "two branches of one fork write the same context key",
    # Values.
    "value.identifier": "correlateBy is not an identifier name",
    "value.queue": "a queue that is not a review queue id",
    # Expressions and exports.
    "expr.delimiters": "an expression member whose value is not written {% … %}",
    "expr.states": "an expression reads $states",
    "expr.output": "an expression reads $output where it has none",
    "expr.item": "an expression reads $item outside the inputs of a decision with "
    "forEach",
    "export.reserved_key": "an export writes a context key the runtime owns",
    # Human task types.
    "task.no_questions": "a task type whose questionnaire has no questions",
    "task.sla_after_timeout": "a task type due after its step's timeout",
    # Agent steps and JSON Schemas.
    "json_schema.invalid": "a JSON Schema that is not a valid 2020-12 schema",
    "agent.duplicate_read": "an agent step reads a path twice",
    "agent.unknown_placeholder": "a prompt places a path the step does not read",
    "agent.output_not_object": "an agent step's output schema is not an object schema",
    "agent.output_property_name": "an output property name Bedrock tool use refuses",
    # Triggers.
    "trigger.duplicate_id": "two triggers of one definition have the same id",
    "trigger.prefix_outside_root": "an s3 trigger's prefix is not under the intake "
    "root",
    "trigger.prefix_invalid": "an s3 trigger's prefix is not a usable key prefix",
    "trigger.prefix_overlap": "two s3 triggers of one definition claim the same "
    "objects",
    "trigger.unknown_input": "a trigger maps an input the input schema does not "
    "declare",
    "trigger.document_mapped": "an s3 trigger names an input as a document and also "
    "maps it",
    "trigger.queue_not_sqs": "an sqs trigger names a binding that is not an SQS queue",
    "trigger.duplicate_queue": "two sqs triggers of one definition name the same queue",
    # Lookups.
    "lookup.prefix_outside_root": "a record lookup's prefix is absent or not under "
    "the records root",
    "lookup.prefix_invalid": "a record lookup's prefix is not a usable key prefix",
    "lookup.unused_prefix": "a prefix on a lookup that is not a record lookup",
    # Rule sets.
    "term.name": "a term name that is not a lowercase word",
    "term.missing_value": "a document or owner-set term with no value",
    "term.missing_cite": "a document term with no cite, or a cite with no section",
    "term.missing_note": "an owner-set term with no note",
    "term.missing_lookup": "a lookup term with no lookup",
    "term.lookup_service": "a lookup term that names a service other than policy "
    "or record",
    "term.lookup_field": "a lookup term whose field is not a dotted path",
    "term.computed_value": "a computed term that has a value",
    "term.missing_expression": "a computed term with no expression",
    "term.missing_decision": "a computed term that no model has a decision of the "
    "same name for",
    "term.unused_member": "a lookup on a term that is not a lookup, or an expression "
    "on one that is not computed",
    "term.override_source": "declarationsOverride names a computed term, or a lookup "
    "term that reads another field",
    "accumulator.term_not_money": "an accumulator's term is not a money term",
    "accumulator.term_computed": "an accumulator's term is computed",
    "requires.missing_term": "a term the template requires is absent",
    "requires.term_type": "a term the template requires has another type",
    "requires.missing_decision": "a decision the template requires is in no model",
    # DMN guard findings, at /models/<name> or /dmn/<name>.
    "dmn.EMPTY_MODEL": "the model has no content",
    "dmn.MODEL_TOO_LARGE": "the model is over the size bound",
    "dmn.DTD_REFUSED": "the model declares a DTD or entity",
    "dmn.NOT_XML": "the model is not XML",
    "dmn.NOT_DMN": "the model is not a DMN 1.3-1.5 definitions element",
    "dmn.NO_MODEL_NAME": "the definitions element has no name",
    "dmn.DUPLICATE_MODEL_NAME": "another model of the revision has the same namespace "
    "and definitions name",
    "dmn.NON_FEEL_LANGUAGE": "an expression language other than FEEL",
    "dmn.NON_FEEL_FUNCTION": "a function of kind Java or PMML",
    "dmn.UNREADABLE_FEEL": "a FEEL text the guard cannot check",
    "dmn.EXTERNAL_FUNCTION": "a FEEL external function",
    "dmn.FOREIGN_IMPORT": "an import of something other than a model of the revision",
}

#: Pydantic error types, by the issue code they report as. A type not listed here is
#: ``schema.invalid``.
_SCHEMA_CODES: dict[str, str] = {
    "missing": "schema.required",
    "extra_forbidden": "schema.extra",
    "literal_error": "schema.enum",
    "union_tag_invalid": "schema.discriminator",
    "union_tag_not_found": "schema.discriminator",
    "string_pattern_mismatch": "schema.pattern",
    "string_too_short": "schema.length",
    "string_too_long": "schema.length",
    "too_short": "schema.length",
    "too_long": "schema.length",
    "greater_than": "schema.range",
    "greater_than_equal": "schema.range",
    "less_than": "schema.range",
    "less_than_equal": "schema.range",
    "value_error": "schema.value",
    "assertion_error": "schema.value",
    # An export's ``as`` or a task type's ``override.when`` not written {% … %}.
    "jsonata_delimiters": "expr.delimiters",
}
#: Pydantic error types that mean the value has the wrong JSON type.
_TYPE_ERRORS = frozenset(
    {
        "string_type",
        "int_type",
        "int_parsing",
        "int_from_float",
        "float_type",
        "float_parsing",
        "bool_type",
        "bool_parsing",
        "dict_type",
        "list_type",
        "model_type",
        "model_attributes_type",
        "decimal_type",
        "none_required",
    }
)
#: Where pydantic puts a discriminator tag in an error's location: after the index of a
#: step (``steps/<n>/<type>/…``, in the main sequence or a fork branch) and after the key
#: of a binding (``bindings/<id>/<kind>/…``), with the member that holds the tag.
_UNIONS = {"steps": "type", "bindings": "kind"}


@dataclass(frozen=True)
class Issue:
    path: str
    code: str
    message: str
    step_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "path": self.path,
            "code": self.code,
            "message": self.message,
        }
        if self.step_id:
            out["stepId"] = self.step_id
        return out


def escape(token: Any) -> str:
    """One RFC 6901 reference token: ``~`` as ``~0`` and ``/`` as ``~1``."""
    return str(token).replace("~", "~0").replace("/", "~1")


def pointer(*tokens: Any) -> str:
    return "".join("/" + escape(t) for t in tokens)


def append(base: str, *tokens: Any) -> str:
    return base + pointer(*tokens)


def tokens_of(path: str) -> list[str]:
    """The reference tokens of a pointer, unescaped."""
    if path == "":
        return []
    if not path.startswith("/"):
        raise ValueError(f"a JSON Pointer starts with '/': {path!r}")
    return [t.replace("~1", "/").replace("~0", "~") for t in path[1:].split("/")]


def resolve(document: Any, path: str) -> Any:
    """The value ``path`` names in ``document``. Raises ``LookupError`` when it names none."""
    node = document
    for token in tokens_of(path):
        if isinstance(node, Mapping):
            if token not in node:
                raise LookupError(f"{path!r}: no member {token!r}")
            node = node[token]
        elif isinstance(node, Sequence) and not isinstance(node, str):
            if not token.isdigit() or (len(token) > 1 and token[0] == "0"):
                raise LookupError(f"{path!r}: {token!r} is not an array index")
            index = int(token)
            if index >= len(node):
                raise LookupError(f"{path!r}: index {index} is past the end")
            node = node[index]
        else:
            raise LookupError(f"{path!r}: {token!r} is inside a scalar")
    return node


def as_posted(document: Any, path: str, names: Mapping[str, Sequence[str]]) -> str:
    """``path``, with each member named by its alias rewritten to the field name the
    document actually used, when it used that instead (the formats accept both).

    ``names`` maps an alias to the field names it stands for. The walk stops at the first
    token that names nothing, and the rest of the pointer is kept as it is."""
    node = document
    out: list[str] = []
    tokens = tokens_of(path)
    for position, token in enumerate(tokens):
        if isinstance(node, Mapping):
            if token not in node:
                token = next((n for n in names.get(token, ()) if n in node), token)
            if token not in node:
                out.extend([token, *tokens[position + 1 :]])
                break
            node = node[token]
        elif (
            isinstance(node, Sequence)
            and not isinstance(node, str)
            and token.isdigit()
            and int(token) < len(node)
        ):
            node = node[int(token)]
        else:
            out.extend(tokens[position:])
            break
        out.append(token)
    return pointer(*out)


def schema_issue(document: Any, error: Mapping[str, Any], message: str) -> Issue:
    """The issue for one pydantic error, with its location as a pointer into ``document``."""
    loc = list(error.get("loc") or ())
    kind = str(error.get("type") or "")
    tokens: list[Any] = []
    node: Any = document
    index = 0
    while index < len(loc):
        token = loc[index]
        if (
            index >= 2
            and isinstance(loc[index - 2], str)
            and loc[index - 2] in _UNIONS
            and isinstance(node, Mapping)
            and node.get(_UNIONS[loc[index - 2]]) == token
        ):
            # The discriminator tag pydantic inserts: not a member of the document.
            index += 1
            continue
        if token == "[key]":  # nosec B105 - a location segment, not a credential
            # A dict key that fails its pattern: the member whose key it is.
            index += 1
            continue
        tokens.append(token)
        if isinstance(node, Mapping):
            node = node.get(token) if isinstance(token, str) else None
        elif isinstance(node, list) and isinstance(token, int) and token < len(node):
            node = node[token]
        else:
            node = None
        index += 1
    parent_key = loc[-2] if len(loc) >= 2 else None
    if kind in ("union_tag_invalid", "union_tag_not_found") and isinstance(
        parent_key, str
    ):
        tokens.append(_UNIONS.get(parent_key, "type"))
    if kind in _SCHEMA_CODES:
        code = _SCHEMA_CODES[kind]
    elif kind in _TYPE_ERRORS:
        code = "schema.type"
    else:
        code = "schema.invalid"
    return Issue(pointer(*tokens), code, message, _step_id_at(document, tokens))


def _step_id_at(document: Any, tokens: list[Any]) -> Optional[str]:
    """The id of the innermost step the tokens pass through, when it has one."""
    node, found = document, None
    for position, token in enumerate(tokens):
        if isinstance(node, Mapping):
            node = node.get(token) if isinstance(token, str) else None
        elif isinstance(node, list) and isinstance(token, int) and token < len(node):
            node = node[token]
            if position >= 1 and tokens[position - 1] == "steps":
                step_id = node.get("id") if isinstance(node, Mapping) else None
                found = step_id if isinstance(step_id, str) and step_id else None
        else:
            break
    return found


__all__ = [
    "CODES",
    "Issue",
    "append",
    "as_posted",
    "escape",
    "pointer",
    "resolve",
    "schema_issue",
    "tokens_of",
]
