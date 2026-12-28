# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Assessment service for evaluating document extraction confidence using LLMs.

This module provides a service for assessing the confidence and accuracy of
extraction results by analyzing them against source documents using LLMs,
with support for text and image content.

Large list fields (e.g. hundreds of transaction rows) are assessed in batches of
``extraction.confidence.list_batch_size`` rows via
``idp_common.assessment.batching`` so the model reliably enumerates every row.
"""

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

from idp_common import bedrock, image, metrics, s3, utils
from idp_common.assessment.degradation import (
    AssessmentTimedOut,
    merge_assessment_issues_into_result,
    skip_section_no_confidence,
)
from idp_common.config import without_prompt_comments
from idp_common.config.models import IDPConfig
from idp_common.config.schema_constants import (
    SCHEMA_DESCRIPTION,
    SCHEMA_ITEMS,
    SCHEMA_PROPERTIES,
    SCHEMA_TYPE,
    TYPE_ARRAY,
    TYPE_OBJECT,
    TYPE_STRING,
    X_AWS_IDP_CONFIDENCE_THRESHOLD,
    X_AWS_IDP_LIST_ITEM_DESCRIPTION,
)
from idp_common.config.schema_utils import deref_schema
from idp_common.decision_model import DecisionModelRefused
from idp_common.empty_schema import (
    EMPTY_SCHEMA_CLASS_NOT_CONFIGURED,
    EMPTY_SCHEMA_NO_ATTRIBUTES,
    EMPTY_SCHEMA_REASON_KEY,
)
from idp_common.models import Document, ProcessingIssue
from idp_common.section_exclusion import SKIPPED_STATUS
from idp_common.utils import extract_json_from_text, repair_truncated_json

logger = logging.getLogger(__name__)


def _extraction_declared_no_fields(extraction_data: Dict[str, Any]) -> bool:
    """True when extraction wrote an empty ``inference_result`` deliberately.

    An empty result has several meanings and only some of them are a missing
    confidence surface worth reporting here:

    * **The class has no attributes to extract.** ``ExtractionService`` skips the
      LLM entirely for such a class and writes a stub carrying
      ``metadata.skipped_due_to_empty_attributes`` (``_handle_empty_schema``). An
      authoring choice: nothing was expected from the section, so nothing is
      missing. **Silent.**
    * **No class was determined for the section at all** — the ``unclassified``
      sentinel, which classification assigns to a blank page, to a page whose
      classification failed, and to every page of a deployment with no document
      types configured. No class of that name exists in configuration, so the
      effective schema is ``{}`` by construction. **Silent here**, because the
      confidence pass is the wrong stage to report it: a ``root_cause`` written
      from here would send the operator to Extraction, where nothing is wrong. The
      classification stage records it, with the severity only it can judge — an
      ordinary blank page is not the same event as a page whose classification
      errored after retries.
    * **The section's named class is absent from the configuration in force.** A
      class renamed or deleted while documents were in flight, or an old document
      reprocessed under a configuration that no longer defines its class. The
      section's fields were never extracted, and it has no confidence either.
      **Reported**, and extraction reports the extraction-stage half of it at the
      same time (``extraction_class_not_configured``).
    * **The class does have a schema and the model returned nothing anyway.** A
      real gap — the section's values, whatever they should have been, now have no
      confidence. **Reported.**

    Treating the first two as gaps would put an error-severity issue (a red
    indicator in the Sections panel) on documents their owner considers normal,
    and — because every one of them also publishes
    ``AssessmentConfidenceUnavailable`` — would page the on-call for a healthy
    fleet: a dozen documents each with one blank page clears the default threshold
    of ten in fifteen minutes on its own. An alarm that fires on healthy
    throughput is one operators turn off, which would cost the signal #996 exists
    to provide.

    The third case is bounded by operator configuration changes rather than by
    document content **only where the classification path guarantees a configured
    class** — ``multimodalPageLevelClassification`` with ``enforceValidClasses``
    on, which is the default. On ``textbasedHolisticClassification`` (no
    enforcement loop) and with ``enforceValidClasses: false``, an out-of-vocabulary
    prediction is stored verbatim, so the rate follows model output and can reach
    ``ConfidenceUnavailableThreshold`` — that parameter is the lever there. It is
    still reported: unlike the two silent cases, the section was expected to hold
    data and holds none.

    The distinction is made by the producer and read here:
    ``metadata.empty_schema_reason`` (see ``idp_common.empty_schema``). A stub
    written before that key existed has no reason at all and is treated as the
    attribute-less case, so stored results keep reading back exactly as they did.

    ``SKIPPED_STATUS`` is matched too, for the case where an excluded-class stub is
    read but the section object has lost its ``excluded`` flag (a document
    reassessed under a later configuration).

    Note what silence costs for the first two. The flag is recorded in the
    section's ``result.json`` in S3 and nowhere else a user looks: the Visual
    Editor's Processing Report tab renders an enumerated set of metadata keys that
    does not include it, so for this payload it reports "no issues detected", and
    the Sections panel's ``Skipped`` badge keys on the DynamoDB ``Excluded`` flag,
    which ``_handle_empty_schema`` does not set. The only visible clue is a field
    count of zero. For the ``unclassified`` case the classification stage's own
    issue now covers it; for a deliberately attribute-less class nothing is
    missing, so there is nothing to surface.
    """
    if not isinstance(extraction_data, dict):
        return False
    metadata = extraction_data.get("metadata") or {}
    if isinstance(metadata, dict) and metadata.get("skipped_due_to_empty_attributes"):
        return (
            metadata.get(EMPTY_SCHEMA_REASON_KEY, EMPTY_SCHEMA_NO_ATTRIBUTES)
            != EMPTY_SCHEMA_CLASS_NOT_CONFIGURED
        )
    return extraction_data.get("status") == SKIPPED_STATUS


def _extraction_class_not_configured(extraction_data: Dict[str, Any]) -> bool:
    """True when extraction skipped the model because the class is not in config.

    The one empty-result cause that is neither deliberate nor a model failure, so
    it gets its own skip reason: the remedy is a configuration change, not
    anything about the extraction call — which never happened.
    """
    if not isinstance(extraction_data, dict):
        return False
    metadata = extraction_data.get("metadata") or {}
    if not isinstance(metadata, dict):
        return False
    return metadata.get(EMPTY_SCHEMA_REASON_KEY) == EMPTY_SCHEMA_CLASS_NOT_CONFIGURED


def _extraction_content_filtered(extraction_data: Dict[str, Any]) -> bool:
    """True when extraction recorded that a content filter withheld its reply.

    Written by ``ExtractionService._handle_content_filtered`` (#2038). The empty
    result is then the filter's doing, not an extraction call that returned no
    fields, and the section already carries the extraction-stage issue saying so.
    """
    if not isinstance(extraction_data, dict):
        return False
    metadata = extraction_data.get("metadata") or {}
    return isinstance(metadata, dict) and metadata.get("content_filtered") is True


#: ``confidence_reason`` of a field the cut-off reply did not reach in the row the
#: cut fell in. Its ``confidence`` is None, which is what the missing-row retry
#: re-scores.
CUT_ROW_REASON = (
    "The confidence reply was cut off inside this row before this field was "
    "scored; it is re-scored by the missing-row retry when time allows."
)


def _mark_the_cut_row_unscored(
    assessment: Dict[str, Any], extraction_results: Dict[str, Any]
) -> None:
    """Give the row a cut-off reply ended in a null leaf for each field it missed.

    A truncated reply is salvaged up to its last complete field, so the last row
    of the list the reply was writing keeps the fields scored before the cut and
    has no leaf at all for the rest. A row judged by the leaves it carries then
    looks scored, and the missing-row retry never re-scored its other fields. A
    null leaf for each populated field without one makes the row unscored work
    for that retry, which re-scores the whole row when the deadline allows and
    otherwise leaves the scores the row has. Only the reply's last field can be
    partly written, so only when that field is a list, and only its last row;
    nested values are left as they are.
    """
    if not isinstance(assessment, dict) or not isinstance(extraction_results, dict):
        return
    if not assessment:
        return
    # The reply is cut in its last field; a list followed by another field is
    # complete. ``assessment`` keeps the reply's key order.
    field_name = next(reversed(assessment))
    if not isinstance(assessment[field_name], list) or not isinstance(
        extraction_results.get(field_name), list
    ):
        return
    rows, data = assessment[field_name], extraction_results[field_name]
    if not rows or len(rows) > len(data):
        return
    row, data_row = rows[-1], data[len(rows) - 1]
    if not isinstance(row, dict) or not isinstance(data_row, dict):
        return
    if "confidence" in row:  # scored as a whole
        return
    from idp_common.field_values import _is_populated_value

    for key, value in data_row.items():
        if key in row or isinstance(value, (dict, list)):
            continue
        if _is_populated_value(value):
            row[key] = {"confidence": None, "confidence_reason": CUT_ROW_REASON}


#: Why a group or simple field carries no score: the confidence reply gave it as
#: a list that cannot be read as the field (#3035).
UNREADABLE_LIST_REASON = (
    "The confidence reply gave this field as a list that does not match its "
    "schema, so it is not scored; the missing-field retry re-scores it."
)


def _is_confidence_leaf(node: Any) -> bool:
    return isinstance(node, dict) and "confidence" in node


def _group_children(
    schema: Dict[str, Any], root: Dict[str, Any]
) -> Dict[str, Dict[str, Any]]:
    """A group's declared fields, in schema order, each dereferenced."""
    props = deref_schema(schema, root).get(SCHEMA_PROPERTIES)
    if not isinstance(props, dict):
        return {}
    return {
        name: deref_schema(spec, root) if isinstance(spec, dict) else {}
        for name, spec in props.items()
    }


def _field_shape(schema: Dict[str, Any], root: Dict[str, Any]) -> Any:
    """What an assessment of a field of ``schema`` looks like, for comparing fields."""
    if schema.get(SCHEMA_TYPE) == TYPE_ARRAY:
        return "list"
    if schema.get(SCHEMA_TYPE) == TYPE_OBJECT:
        return frozenset(_group_children(schema, root))
    return "leaf"


def _fits_field(node: Any, schema: Dict[str, Any], root: Dict[str, Any]) -> bool:
    """Whether ``node`` has the shape of an assessment of a field of ``schema``."""
    if _is_confidence_leaf(node):
        return schema.get(SCHEMA_TYPE) != TYPE_ARRAY
    if schema.get(SCHEMA_TYPE) == TYPE_ARRAY:
        return isinstance(node, list)
    if schema.get(SCHEMA_TYPE) == TYPE_OBJECT and isinstance(node, dict) and node:
        return set(node) <= set(_group_children(schema, root))
    return False


def normalise_group_assessment(
    node: Any, schema: Dict[str, Any], root: Dict[str, Any]
) -> Any:
    """A group (object) field's assessment in the shape of the group, or None.

    The confidence model sometimes answers a group with a list (#3035). A list is
    read as the group when its shape says unambiguously which field each entry
    is for:

    - a one-element list holding a single confidence leaf is that leaf;
    - objects whose keys are the group's own fields, no key repeated, are merged
      into one object (this covers a one-element list holding the whole group);
    - one entry per field of the group, in the schema's order, where each entry
      has the shape of its field's assessment, is read positionally, but only when
      no two fields have the same shape. Where they do (``bha_1`` to ``bha_4``,
      each ``{vibration_feet}``), an entry out of order would put its score on the
      wrong field, so such a list is not read.

    Groups nested in the group are read the same way. A nested group that cannot
    be read gets a null-confidence leaf. Returns None when ``node`` itself cannot
    be read, so the caller can record it as unscored rather than guess.
    """
    children = _group_children(schema, root)
    if isinstance(node, list):
        if not node or not all(
            isinstance(entry, (dict, list)) and entry for entry in node
        ):
            return None
        if len(node) == 1 and _is_confidence_leaf(node[0]):
            return node[0]
        names = set(children)
        keyed = all(
            isinstance(entry, dict)
            and not _is_confidence_leaf(entry)
            and set(entry) <= names
            for entry in node
        )
        keys = [key for entry in node if isinstance(entry, dict) for key in entry]
        if keyed and len(keys) == len(set(keys)):
            node = {key: value for entry in node for key, value in entry.items()}
        elif (
            len(node) == len(children)
            and len({_field_shape(child, root) for child in children.values()})
            == len(children)
            and all(
                _fits_field(entry, child, root)
                for entry, child in zip(node, children.values(), strict=True)
            )
        ):
            node = dict(zip(children, node, strict=True))
        else:
            return None
    if not isinstance(node, dict) or _is_confidence_leaf(node):
        return node
    out: Dict[str, Any] = {}
    for key, value in node.items():
        child = children.get(key)
        if (
            child is not None
            and child.get(SCHEMA_TYPE) == TYPE_OBJECT
            and isinstance(value, (dict, list))
            and not _is_confidence_leaf(value)
        ):
            read = normalise_group_assessment(value, child, root)
            out[key] = (
                read
                if read is not None
                else {"confidence": None, "confidence_reason": UNREADABLE_LIST_REASON}
            )
        else:
            out[key] = value
    return out


def _safe_float_conversion(value: Any, default: float = 0.0) -> float:
    """
    Safely convert a value to float, handling strings, None and non-finite values.

    NaN and the infinities return ``default`` like any other unusable value
    (``utils.finite_float``): ``json.loads`` accepts them in a model response,
    and a NaN confidence compared with its threshold raised no alert, because
    ``nan < threshold`` is False.

    Args:
        value: Value to convert to float
        default: Default value if conversion fails

    Returns:
        Float value or default if conversion fails
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    number = utils.finite_float(value)
    if number is None:
        logger.warning(
            f"Could not convert {type(value)} '{value}' to a finite float, "
            f"using default {default}"
        )
        return default
    return number


@dataclass
class AssessmentCoreResult:
    """In-memory result of the pure assessment-inference core.

    This is what ``AssessmentService.assess_results`` returns so callers other
    than the S3/Document-bound ``process_document_section`` (notably the agentic
    in-shard assessment path) can reuse the exact same inference + threshold +
    alert logic without round-tripping S3. Geometry grounding is deliberately
    NOT applied here — the caller grounds against whatever page-data scope it
    owns (the standalone path grounds per section; the sharded path grounds once
    post-merge over the whole section), so the core stays scope-agnostic.
    """

    # ``{field: {confidence, confidence_reason, confidence_threshold, ...}}`` —
    # becomes ``explainability_info[0]`` once the caller has it.
    enhanced_assessment: Dict[str, Any] = field(default_factory=dict)
    # ``[{attribute_name, confidence, confidence_threshold}, ...]``
    confidence_threshold_alerts: List[Dict[str, Any]] = field(default_factory=list)
    metering: Dict[str, Any] = field(default_factory=dict)
    parsing_succeeded: bool = True
    duration_seconds: float = 0.0
    # True when the model response hit its max-output-tokens ceiling
    # (Converse ``stopReason == "max_tokens"``). A truncated response is usually
    # unparseable JSON, so callers must NOT treat the resulting default 0.5 /
    # null-placeholder scores as real — the batcher retries such a call over a
    # smaller row slice instead of accepting the placeholder.
    truncated: bool = False


class AssessmentService:
    """Service for assessing extraction result confidence using LLMs."""

    def __init__(
        self,
        region: str | None = None,
        config: Union[Dict[str, Any], IDPConfig, None] = None,
    ):
        """
        Initialize the assessment service.

        Args:
            region: AWS region for Bedrock
            config: Configuration dictionary or IDPConfig model
        """
        # Convert config to IDPConfig if needed
        if config is None:
            config_model = IDPConfig()
        elif isinstance(config, IDPConfig):
            config_model = config
        elif isinstance(config, dict):
            config_model = IDPConfig(**config)
        else:
            # Fallback: attempt conversion for other types
            try:
                config_model = IDPConfig(**config)
            except Exception as e:
                logger.error(f"Failed to convert config to IDPConfig: {e}")
                raise ValueError(
                    f"Invalid config type: {type(config)}. Expected None, dict, or IDPConfig instance."
                )

        # A directly handed configuration may carry {# ... #} prompt comments;
        # the prompt is split on {DOCUMENT_IMAGE} before format_prompt sees it,
        # so remove them once here (see ExtractionService.__init__).
        self.config = without_prompt_comments(config_model, as_model=True)
        self.region = region or os.environ.get("AWS_REGION")

        # Get model_id from typed config for logging (v0.6: extraction.confidence)
        model_id = self.config.extraction.confidence.model
        logger.info(f"Initialized assessment service with model {model_id}")

    def _get_class_schema(self, class_label: str) -> Dict[str, Any]:
        """
        Get the EFFECTIVE JSON Schema for a document class.

        Assessment reads the class schema **from config**, not from the
        extraction output, so it must derive the multi-instance wrapper
        independently (GitHub #715, plan D2). Doing it here — the single point
        assessment loads a schema from — is what makes the prompt's property
        descriptions, the per-attribute threshold lookup, the ``attr_type ==
        "list"`` branch that produces ``instances[i]`` row keys,
        ``resolve_array_item_thresholds`` and the batching module's
        ``_schema_field_mismatch_reason`` guard all see the same shape extraction
        produced. Without it, ``instances`` is an unknown key: the whole section
        collapses to one ``{"confidence": 0.5}`` leaf and the escalation ladder
        blacklists it permanently.

        A no-op (same object) for every unflagged class.

        Args:
            class_label: The document class name

        Returns:
            JSON Schema dict for the class, or empty dict if not found
        """
        from idp_common.config.schema_utils import find_class_schema
        from idp_common.schema.multi_instance import wrap_class_schema

        return (
            wrap_class_schema(find_class_schema(class_label, self.config.classes)) or {}
        )

    def _resolve_confidence_escalation_model(self, class_label: str) -> Optional[str]:
        """Pick the stronger confidence model the self-healing ladder escalates to.

        Precedence mirrors extraction's ``_resolve_escalation_model``: per-class
        ``x-aws-idp-confidence-escalation-model`` override > global
        ``extraction.confidence.escalation_model``. Returns None when neither is
        set, in which case the ladder's model-escalation rung is skipped (it stays
        at token-aware shrink + same-model retry).
        """
        from idp_common.config.schema_constants import (
            X_AWS_IDP_CONFIDENCE_ESCALATION_MODEL,
        )

        class_schema = self._get_class_schema(class_label)
        return (
            class_schema.get(X_AWS_IDP_CONFIDENCE_ESCALATION_MODEL)
            or self.config.extraction.confidence.escalation_model
        )

    def _format_property_descriptions(self, schema: Dict[str, Any]) -> str:
        """
        Format property descriptions from JSON Schema for the prompt.

        Group and list properties are commonly declared as a ``$ref`` into the
        class's ``$defs`` (this is what the UI's schema editor emits), so every
        subschema is dereferenced before its type/description is read — otherwise
        the group renders as a bare name with an empty description and the
        confidence model never sees what the field is supposed to contain.

        Args:
            schema: JSON Schema dict for the document class

        Returns:
            Formatted property descriptions as a string
        """
        properties = schema.get(SCHEMA_PROPERTIES, {})
        formatted_lines = []

        for prop_name, prop_schema in properties.items():
            prop_schema = deref_schema(prop_schema, schema)
            prop_type = prop_schema.get(SCHEMA_TYPE)
            description = prop_schema.get(SCHEMA_DESCRIPTION, "")

            if prop_type == TYPE_OBJECT:
                formatted_lines.append(f"{prop_name}  \t[ {description} ]")
                nested_props = prop_schema.get(SCHEMA_PROPERTIES, {})
                for nested_name, nested_schema in nested_props.items():
                    nested_desc = deref_schema(nested_schema, schema).get(
                        SCHEMA_DESCRIPTION, ""
                    )
                    formatted_lines.append(f"  - {nested_name}  \t[ {nested_desc} ]")

            elif prop_type == TYPE_ARRAY:
                formatted_lines.append(f"{prop_name}  \t[ {description} ]")
                items_schema = deref_schema(prop_schema.get(SCHEMA_ITEMS, {}), schema)

                item_desc = prop_schema.get(X_AWS_IDP_LIST_ITEM_DESCRIPTION, "")
                if item_desc:
                    formatted_lines.append(f"  Each item: {item_desc}")

                if items_schema.get(SCHEMA_TYPE) == TYPE_OBJECT:
                    item_props = items_schema.get(SCHEMA_PROPERTIES, {})
                    for item_name, item_schema in item_props.items():
                        item_prop_desc = deref_schema(item_schema, schema).get(
                            SCHEMA_DESCRIPTION, ""
                        )
                        formatted_lines.append(
                            f"  - {item_name}  \t[ {item_prop_desc} ]"
                        )
            else:
                formatted_lines.append(f"{prop_name}  \t[ {description} ]")

        return "\n".join(formatted_lines)

    def _enhance_dict_assessment(
        self, assessment_dict: Dict[str, Any], threshold: float
    ) -> Dict[str, Any]:
        """
        Enhance an assessment dictionary by adding confidence thresholds to confidence assessments.

        Args:
            assessment_dict: Dictionary containing assessment data
            threshold: Confidence threshold to add

        Returns:
            Enhanced assessment dictionary
        """
        # Safety check: ensure assessment_dict is actually a dictionary
        if not isinstance(assessment_dict, dict):
            logger.warning(
                f"Expected dictionary for assessment enhancement, got {type(assessment_dict)}. "
                f"Creating default assessment structure."
            )
            return {
                "confidence": 0.5,
                "confidence_reason": f"The confidence pass returned unexpected type {type(assessment_dict)} instead of dictionary. Using default confidence.",
                "confidence_threshold": threshold,
            }

        # Check if this dictionary itself is a confidence assessment
        if "confidence" in assessment_dict:
            # This is a direct confidence assessment - add threshold
            return {
                **assessment_dict,
                "confidence_threshold": threshold,
            }

        # Otherwise, check nested values for confidence assessments
        enhanced = {}
        for key, value in assessment_dict.items():
            if isinstance(value, dict) and "confidence" in value:
                # This is a nested confidence assessment - add threshold
                enhanced[key] = {
                    **value,
                    "confidence_threshold": threshold,
                }
            elif isinstance(value, dict):
                # Recursively process nested dictionaries
                enhanced[key] = self._enhance_dict_assessment(value, threshold)
            else:
                # Not a confidence assessment - pass through unchanged
                enhanced[key] = value
        return enhanced

    def _enhance_dict_assessment_with_field_thresholds(
        self,
        assessment_dict: Dict[str, Any],
        default_threshold: float,
        field_thresholds: Dict[str, float],
    ) -> Dict[str, Any]:
        """Enhance a list-item assessment dict using per-sub-field thresholds.

        Like ``_enhance_dict_assessment`` but looks up each sub-field's threshold
        from ``field_thresholds`` (resolved from ``$defs`` via
        ``resolve_array_item_thresholds``). Falls back to ``default_threshold``
        for sub-fields not in the map.

        Args:
            assessment_dict: A single list-item assessment (e.g. one W2 copy's
                per-field confidence data).
            default_threshold: Fallback threshold when a sub-field has no entry
                in ``field_thresholds``.
            field_thresholds: ``{sub_field_name: threshold}`` from the resolved
                item schema.

        Returns:
            Enhanced assessment dict with per-sub-field ``confidence_threshold``.
        """
        if not isinstance(assessment_dict, dict):
            logger.warning(
                f"Expected dictionary for assessment enhancement, got {type(assessment_dict)}. "
                f"Creating default assessment structure."
            )
            return {
                "confidence": 0.5,
                "confidence_reason": f"The confidence pass returned unexpected type {type(assessment_dict)} instead of dictionary. Using default confidence.",
                "confidence_threshold": default_threshold,
            }

        # If this dict itself is a confidence leaf (shouldn't happen for a list
        # item, but safety)
        if "confidence" in assessment_dict:
            return {
                **assessment_dict,
                "confidence_threshold": default_threshold,
            }

        # If no per-field thresholds resolved, fall back to uniform threshold
        if not field_thresholds:
            return self._enhance_dict_assessment(assessment_dict, default_threshold)

        # Apply per-sub-field thresholds
        enhanced = {}
        for key, value in assessment_dict.items():
            sub_threshold = field_thresholds.get(key, default_threshold)
            if isinstance(value, dict) and "confidence" in value:
                enhanced[key] = {
                    **value,
                    "confidence_threshold": sub_threshold,
                }
            elif isinstance(value, dict):
                # Nested dict without "confidence" — recurse with same sub_threshold
                enhanced[key] = self._enhance_dict_assessment(value, sub_threshold)
            else:
                enhanced[key] = value
        return enhanced

    def _check_confidence_alerts_with_field_thresholds(
        self,
        assessment_data: Dict[str, Any],
        attr_name: str,
        default_threshold: float,
        field_thresholds: Dict[str, float],
        alerts_list: List[Dict[str, Any]],
    ) -> None:
        """Check list-item assessment for threshold violations using per-sub-field thresholds.

        Like ``_check_confidence_alerts`` but uses ``field_thresholds`` to
        apply different thresholds per sub-field within a list item.

        Args:
            assessment_data: A single list-item assessment dict.
            attr_name: Prefix path (e.g. ``"w2_copies[0]"``).
            default_threshold: Fallback threshold for unresolved sub-fields.
            field_thresholds: ``{sub_field_name: threshold}`` from resolved schema.
            alerts_list: List to append alerts to (modified in place).
        """
        if not isinstance(assessment_data, dict):
            return

        # If this dict is itself a confidence leaf, alert on it — then still fall
        # through to the sub-field scan below. A dict can carry BOTH its own
        # ``confidence`` and nested per-field children; ``_check_confidence_alerts``
        # reports both levels, so returning early here would silently drop the
        # children's alerts relative to the uniform-threshold path.
        if "confidence" in assessment_data:
            confidence = _safe_float_conversion(
                assessment_data.get("confidence", 0.0), 0.0
            )
            if confidence < _safe_float_conversion(default_threshold, 0.9):
                alerts_list.append(
                    {
                        "attribute_name": attr_name,
                        "confidence": confidence,
                        "confidence_threshold": _safe_float_conversion(
                            default_threshold, 0.9
                        ),
                    }
                )

        # If no per-field thresholds, fall back to uniform check for the
        # sub-fields. Skip the leaf re-check (already handled above) by only
        # delegating when this dict is not itself a leaf.
        if not field_thresholds:
            if "confidence" not in assessment_data:
                self._check_confidence_alerts(
                    assessment_data, attr_name, default_threshold, alerts_list
                )
            else:
                for sub_attr_name, sub_assessment in assessment_data.items():
                    if (
                        isinstance(sub_assessment, dict)
                        and "confidence" in sub_assessment
                    ):
                        self._check_confidence_alerts(
                            sub_assessment,
                            f"{attr_name}.{sub_attr_name}",
                            default_threshold,
                            alerts_list,
                        )
            return

        # Check each sub-field against its specific threshold
        for sub_attr_name, sub_assessment in assessment_data.items():
            if isinstance(sub_assessment, dict) and "confidence" in sub_assessment:
                confidence = _safe_float_conversion(
                    sub_assessment.get("confidence", 0.0), 0.0
                )
                sub_threshold = _safe_float_conversion(
                    field_thresholds.get(sub_attr_name, default_threshold), 0.9
                )
                if confidence < sub_threshold:
                    alerts_list.append(
                        {
                            "attribute_name": f"{attr_name}.{sub_attr_name}",
                            "confidence": confidence,
                            "confidence_threshold": sub_threshold,
                        }
                    )

    def _check_confidence_alerts(
        self,
        assessment_data: Dict[str, Any],
        attr_name: str,
        threshold: float,
        alerts_list: List[Dict[str, Any]],
    ) -> None:
        """
        Check assessment data for confidence threshold violations and add alerts.

        Args:
            assessment_data: Dictionary containing assessment data
            attr_name: Name of the attribute being assessed
            threshold: Confidence threshold to check against
            alerts_list: List to append alerts to (modified in place)
        """
        # Safety check: ensure assessment_data is actually a dictionary
        if not isinstance(assessment_data, dict):
            logger.warning(
                f"Expected dictionary for confidence alert checking, got {type(assessment_data)} for attribute '{attr_name}'. "
                f"Skipping confidence alert check."
            )
            return

        # Safety check: ensure threshold is a valid float
        safe_threshold = _safe_float_conversion(threshold, 0.9)

        # First check if this assessment_data itself is a direct confidence assessment
        if "confidence" in assessment_data:
            confidence = _safe_float_conversion(
                assessment_data.get("confidence", 0.0), 0.0
            )
            if confidence < safe_threshold:
                alerts_list.append(
                    {
                        "attribute_name": attr_name,
                        "confidence": confidence,
                        "confidence_threshold": safe_threshold,
                    }
                )

        # Then check for nested sub-attributes (for group/complex attributes)
        for sub_attr_name, sub_assessment in assessment_data.items():
            if isinstance(sub_assessment, dict) and "confidence" in sub_assessment:
                confidence = _safe_float_conversion(
                    sub_assessment.get("confidence", 0.0), 0.0
                )
                if confidence < safe_threshold:
                    full_attr_name = (
                        f"{attr_name}.{sub_attr_name}"
                        if "." not in attr_name
                        else f"{attr_name}.{sub_attr_name}"
                    )
                    alerts_list.append(
                        {
                            "attribute_name": full_attr_name,
                            "confidence": confidence,
                            "confidence_threshold": safe_threshold,
                        }
                    )

    def _prepare_prompt_from_template(
        self,
        prompt_template: str,
        substitutions: Dict[str, str],
        required_placeholders: List[str] = None,
    ) -> str:
        """
        Prepare prompt from template by replacing placeholders with values.

        Args:
            prompt_template: The prompt template with placeholders
            substitutions: Dictionary of placeholder values
            required_placeholders: List of placeholder names that must be present in the template

        Returns:
            String with placeholders replaced by values

        Raises:
            ValueError: If a required placeholder is missing from the template
        """
        from idp_common.bedrock import format_prompt

        return format_prompt(prompt_template, substitutions, required_placeholders)

    def _build_content_with_or_without_image_placeholder(
        self,
        prompt_template: str,
        document_text: str,
        class_label: str,
        attribute_descriptions: str,
        extraction_results: str,
        ocr_text_confidence: str = "",
        image_content: Any = None,
    ) -> List[Dict[str, Any]]:
        """
        Build content array, automatically deciding whether to use image placeholder processing.

        Args:
            prompt_template: The prompt template that may contain {DOCUMENT_IMAGE}
            document_text: The document text content
            class_label: The document class label
            attribute_descriptions: Formatted attribute names and descriptions
            extraction_results: JSON string of extraction results to assess
            ocr_text_confidence: Raw OCR results with confidence scores
            image_content: Optional image content to insert

        Returns:
            List of content items with text and image content properly ordered
        """
        if "{DOCUMENT_IMAGE}" in prompt_template:
            return self._build_content_with_image_placeholder(
                prompt_template,
                document_text,
                class_label,
                attribute_descriptions,
                extraction_results,
                ocr_text_confidence,
                image_content,
            )
        else:
            return self._build_content_without_image_placeholder(
                prompt_template,
                document_text,
                class_label,
                attribute_descriptions,
                extraction_results,
                ocr_text_confidence,
                image_content,
            )

    def _build_content_with_image_placeholder(
        self,
        prompt_template: str,
        document_text: str,
        class_label: str,
        attribute_descriptions: str,
        extraction_results: str,
        ocr_text_confidence: str,
        image_content: Any = None,
    ) -> List[Dict[str, Any]]:
        """
        Build content array with image inserted at DOCUMENT_IMAGE placeholder if present.

        Args:
            prompt_template: The prompt template that may contain {DOCUMENT_IMAGE}
            document_text: The document text content
            class_label: The document class label
            attribute_descriptions: Formatted attribute names and descriptions
            extraction_results: JSON string of extraction results to assess
            ocr_text_confidence: Raw OCR results with confidence scores
            image_content: Optional image content to insert

        Returns:
            List of content items with text and image content properly ordered
        """
        from idp_common.document_image_placeholder import (
            DOCUMENT_IMAGE_PLACEHOLDER,
            check_document_image_placeholder,
        )

        # The rule validate_config applies to the same prompt.
        check_document_image_placeholder(prompt_template)

        # Split the prompt at the DOCUMENT_IMAGE placeholder
        parts = prompt_template.split(DOCUMENT_IMAGE_PLACEHOLDER)

        # Process the parts before and after the image placeholder
        before_image = self._prepare_prompt_from_template(
            parts[0],
            {
                "DOCUMENT_TEXT": document_text,
                "DOCUMENT_CLASS": class_label,
                "ATTRIBUTE_NAMES_AND_DESCRIPTIONS": attribute_descriptions,
                "EXTRACTION_RESULTS": extraction_results,
                "OCR_TEXT_CONFIDENCE": ocr_text_confidence,
            },
            required_placeholders=[],  # Don't enforce required placeholders for partial templates
        )

        after_image = self._prepare_prompt_from_template(
            parts[1],
            {
                "DOCUMENT_TEXT": document_text,
                "DOCUMENT_CLASS": class_label,
                "ATTRIBUTE_NAMES_AND_DESCRIPTIONS": attribute_descriptions,
                "EXTRACTION_RESULTS": extraction_results,
                "OCR_TEXT_CONFIDENCE": ocr_text_confidence,
            },
            required_placeholders=[],  # Don't enforce required placeholders for partial templates
        )

        # Build content array with image in the middle
        content = []

        # Add the part before the image
        if before_image.strip():
            content.append({"text": before_image})

        # Add the image if available
        if image_content:
            if isinstance(image_content, list):
                # Multiple images - no limit with latest Bedrock API
                logger.info(
                    f"Attaching {len(image_content)} images to assessment prompt"
                )
                for img in image_content:
                    content.append(image.prepare_bedrock_image_attachment(img))
            else:
                # Single image
                content.append(image.prepare_bedrock_image_attachment(image_content))

        # Add the part after the image
        if after_image.strip():
            content.append({"text": after_image})

        return content

    def _build_content_without_image_placeholder(
        self,
        prompt_template: str,
        document_text: str,
        class_label: str,
        attribute_descriptions: str,
        extraction_results: str,
        ocr_text_confidence: str,
        image_content: Any = None,
    ) -> List[Dict[str, Any]]:
        """
        Build content array without DOCUMENT_IMAGE placeholder (text-only processing).

        Args:
            prompt_template: The prompt template
            document_text: The document text content
            class_label: The document class label
            attribute_descriptions: Formatted attribute names and descriptions
            extraction_results: JSON string of extraction results to assess
            ocr_text_confidence: Raw OCR results with confidence scores
            image_content: Ignored - images are only attached when DOCUMENT_IMAGE placeholder is present

        Returns:
            List of content items with text content only
        """
        # Prepare the full prompt
        task_prompt = self._prepare_prompt_from_template(
            prompt_template,
            {
                "DOCUMENT_TEXT": document_text,
                "DOCUMENT_CLASS": class_label,
                "ATTRIBUTE_NAMES_AND_DESCRIPTIONS": attribute_descriptions,
                "EXTRACTION_RESULTS": extraction_results,
                "OCR_TEXT_CONFIDENCE": ocr_text_confidence,
            },
            required_placeholders=[],
        )

        # Return text content only - no images unless DOCUMENT_IMAGE placeholder is used
        return [{"text": task_prompt}]

    def _get_text_confidence_data(self, page) -> str:
        """
        Get text confidence data for a page from pre-generated text confidence files.

        Args:
            page: Page object containing OCR URIs

        Returns:
            JSON string of text confidence data, or empty string if unavailable
        """
        # First try to use the pre-generated text confidence file
        if hasattr(page, "text_confidence_uri") and page.text_confidence_uri:
            try:
                text_confidence_data = s3.get_json_content(page.text_confidence_uri)
                return json.dumps(text_confidence_data, indent=2)
            except Exception as e:
                logger.warning(
                    f"Failed to read text confidence data for page {page.page_id}: {str(e)}"
                )

        # Fallback: regenerate it from the raw OCR response. This needs the OCR
        # service's dependencies (pypdfium2), which the assessment function's
        # [assessment] extra does not install, so in that function it fails at
        # the import below and the page is reported as having no confidence.
        if page.raw_text_uri:
            try:
                raw_ocr_data = s3.get_json_content(page.raw_text_uri)
                if not isinstance(raw_ocr_data, dict) or "Blocks" not in raw_ocr_data:
                    # Not a Textract-shaped response (Blueprint mode's raw output is
                    # its own page JSON), so there is nothing to regenerate
                    # from; a header-only table would read as data supplied.
                    logger.warning(
                        f"Raw OCR output for page {page.page_id} has no Blocks; "
                        "no text confidence data can be generated from it"
                    )
                    return ""
                from idp_common.ocr.service import OcrService

                ocr_service = OcrService()
                text_confidence_data = ocr_service._generate_text_confidence_data(
                    raw_ocr_data
                )
                return json.dumps(text_confidence_data, indent=2)
            except Exception as e:
                logger.warning(
                    f"Failed to generate text confidence data for page {page.page_id}: {str(e)}"
                )

        return ""

    #: ``ProcessingIssue.code`` for a section whose confidence prompt asks for
    #: OCR confidence ({OCR_TEXT_CONFIDENCE}) while some of its pages, though they
    #: have OCR output, supplied none (#2258).
    OCR_CONFIDENCE_UNAVAILABLE_CODE = "assessment_ocr_confidence_unavailable"

    def _ocr_confidence_unavailable_issue(
        self,
        section_id: str,
        page_ids: List[str],
        page_count: int,
    ) -> Optional[ProcessingIssue]:
        """A warning when the confidence prompt was sent without OCR confidence.

        The shipped confidence prompt tells the model to "account for OCR
        confidence scores when provided". A page whose confidence block is
        missing is therefore scored with no OCR evidence, and nothing in the
        scores shows it: a document rebuilt for reprocessing without its
        ``textConfidence.json`` location came back with every populated field at
        1.0 and raised no alert. This records that on the section, where the
        Sections panel and the Processing Report show it.

        Returns ``None`` when every page supplied its confidence, or when the
        confidence pass would not have read it anyway: the decision-model method
        never sends it, and a prompt without ``{OCR_TEXT_CONFIDENCE}`` never asks
        for it.
        """
        if not page_ids:
            return None
        confidence_cfg = self.config.extraction.confidence
        if confidence_cfg.method != "llm":
            return None
        from idp_common.extraction.prompt_assembly import (
            select_confidence_task_prompt,
        )

        prompt_template = select_confidence_task_prompt(self.config.extraction) or ""
        if "{OCR_TEXT_CONFIDENCE}" not in prompt_template:
            return None
        return ProcessingIssue(
            stage="assessment",
            severity="warning",
            code=self.OCR_CONFIDENCE_UNAVAILABLE_CODE,
            message=(
                f"OCR confidence data was not available for {len(page_ids)} of "
                f"this section's {page_count} pages, so confidence for values on "
                "them was assessed without OCR confidence scores and may be "
                "overstated. Review these values before relying on their "
                "confidence."
            ),
            root_cause=(
                "No text confidence file could be read for pages "
                f"{', '.join(map(str, page_ids))}, and it could not be "
                "regenerated from the raw OCR output. Check that the OCR step's "
                "textConfidence.json exists for these pages."
            ),
            section_id=section_id,
            details={"page_ids": [str(p) for p in page_ids]},
        )

    def _convert_bbox_to_geometry(
        self, bbox_coords: List[float], page_num: int
    ) -> Dict[str, Any]:
        """
        Convert [x1,y1,x2,y2] coordinates to geometry format.

        Args:
            bbox_coords: List of 4 coordinates [x1, y1, x2, y2] in 0-1000 scale
            page_num: Page number where the bounding box appears

        Returns:
            Dictionary in geometry format compatible with pattern-1 UI
        """
        if len(bbox_coords) != 4:
            raise ValueError(f"Expected 4 coordinates, got {len(bbox_coords)}")

        x1, y1, x2, y2 = bbox_coords

        # Ensure coordinates are in correct order
        x1, x2 = min(x1, x2), max(x1, x2)
        y1, y2 = min(y1, y2), max(y1, y2)

        # Convert from normalized 0-1000 scale to 0-1
        left = x1 / 1000.0
        top = y1 / 1000.0
        width = (x2 - x1) / 1000.0
        height = (y2 - y1) / 1000.0

        return {
            "boundingBox": {"top": top, "left": left, "width": width, "height": height},
            "page": page_num,
        }

    def _process_single_assessment_geometry(
        self, attr_assessment: Dict[str, Any], attr_name: str = ""
    ) -> Dict[str, Any]:
        """
        Process geometry data for a single assessment (with confidence key).

        Args:
            attr_assessment: Single assessment dictionary with confidence data
            attr_name: Name of attribute for logging

        Returns:
            Enhanced assessment with geometry converted to proper format
        """
        enhanced_attr = attr_assessment.copy()

        # Check if this assessment includes bbox data
        if "bbox" in attr_assessment or "page" in attr_assessment:
            # Both bbox and page are required for valid geometry
            if "bbox" in attr_assessment and "page" in attr_assessment:
                try:
                    bbox_coords = attr_assessment["bbox"]
                    page_num = attr_assessment["page"]

                    # Validate bbox coordinates
                    if isinstance(bbox_coords, list) and len(bbox_coords) == 4:
                        # Convert to geometry format
                        geometry = self._convert_bbox_to_geometry(bbox_coords, page_num)
                        enhanced_attr["geometry"] = [geometry]

                        logger.debug(
                            f"Converted bounding box for {attr_name}: {bbox_coords} -> geometry format"
                        )
                    else:
                        logger.warning(
                            f"Invalid bounding box format for {attr_name}: {bbox_coords}"
                        )

                except Exception as e:
                    logger.warning(
                        f"Failed to process bounding box for {attr_name}: {str(e)}"
                    )
            else:
                # If only one of bbox/page exists, log a warning about incomplete data
                if "bbox" in attr_assessment and "page" not in attr_assessment:
                    logger.warning(
                        f"Found bbox without page for {attr_name} - removing incomplete bbox data"
                    )
                elif "page" in attr_assessment and "bbox" not in attr_assessment:
                    logger.warning(
                        f"Found page without bbox for {attr_name} - removing incomplete page data"
                    )

            # Always remove raw bbox/page data from output (whether processed or incomplete)
            enhanced_attr.pop("bbox", None)
            enhanced_attr.pop("page", None)

        return enhanced_attr

    def _extract_geometry_from_assessment(
        self, assessment_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Extract geometry data from assessment response and convert to proper format.
        Now supports recursive processing of nested group attributes.

        Args:
            assessment_data: Dictionary containing assessment results from LLM

        Returns:
            Enhanced assessment data with geometry information converted to proper format
        """
        enhanced_assessment = {}

        for attr_name, attr_assessment in assessment_data.items():
            if isinstance(attr_assessment, dict):
                # Check if this is a direct confidence assessment
                if "confidence" in attr_assessment:
                    # This is a direct assessment - process its geometry
                    enhanced_assessment[attr_name] = (
                        self._process_single_assessment_geometry(
                            attr_assessment, attr_name
                        )
                    )
                else:
                    # This is a group attribute (no direct confidence) - recursively process nested attributes
                    logger.debug(f"Processing group attribute: {attr_name}")
                    enhanced_assessment[attr_name] = (
                        self._extract_geometry_from_assessment(attr_assessment)
                    )

            elif isinstance(attr_assessment, list):
                # Handle list attributes - process each item recursively
                enhanced_list = []
                for i, item_assessment in enumerate(attr_assessment):
                    if isinstance(item_assessment, dict):
                        # Recursively process each list item
                        enhanced_item = self._extract_geometry_from_assessment(
                            item_assessment
                        )
                        enhanced_list.append(enhanced_item)
                    else:
                        # Non-dict items pass through unchanged
                        enhanced_list.append(item_assessment)
                enhanced_assessment[attr_name] = enhanced_list
            else:
                # Other types pass through unchanged
                enhanced_assessment[attr_name] = attr_assessment

        return enhanced_assessment

    def _confidence_output_budget(
        self, model_id: str, extraction_results: Dict[str, Any]
    ) -> Optional[int]:
        """The maxTokens to request for one confidence call (see ``assess_results``).

        Returns None — meaning "the model's full cap" — for every model WITHOUT a
        measured loop ceiling (``bedrock.sizing.model_list_batch_ceiling``): the
        budget exists to bound a degeneration that was measured on Nova Lite, and a
        reasoning model's thinking tokens count inside ``max_tokens``, so budgeting
        an escalation call to Sonnet 5 at ~3,000 tokens would cap the very rung that
        exists for its bigger output. Also None when the cap cannot be resolved.
        """
        from idp_common.bedrock.model_utils import get_model_max_output_tokens
        from idp_common.bedrock.sizing import (
            confidence_output_budget,
            model_list_batch_ceiling,
        )

        if model_list_batch_ceiling(model_id) is None:
            return None
        try:
            cap = get_model_max_output_tokens(model_id)
        except Exception as e:  # noqa: BLE001 - unknown model: no budget, full cap
            logger.debug(
                "Confidence output budget: no output cap known for %s (%s); "
                "requesting the model default",
                model_id,
                e,
            )
            return None
        budget = confidence_output_budget(
            extraction_results, self.config.extraction.geometry.mode, cap
        )
        logger.debug(
            "Confidence output budget: %d tokens for model %s (cap %d)",
            budget,
            model_id,
            cap,
        )
        return budget

    def assess_results(
        self,
        *,
        class_label: str,
        extraction_results: Dict[str, Any],
        document_text: str,
        page_images: List[Any],
        ocr_text_confidence: str = "",
        model_id_override: Optional[str] = None,
        page_texts: Optional[List[str]] = None,
    ) -> AssessmentCoreResult:
        """Run the pure assessment inference over in-memory inputs.

        This is the S3-free, Document-free core shared by both
        ``process_document_section`` (the standalone Assessment step) and the
        agentic in-shard assessment path. Given a class label, the extracted
        values, and the page text/images/OCR-confidence for the scope being
        assessed, it scores every field and enhances it with its confidence
        threshold and alerts, returning the result in memory. With
        ``extraction.confidence.method: llm`` it builds the assessment prompt,
        invokes Bedrock and parses the response; with ``decision_model`` it asks
        a decision model one yes/no question per value (``ocr_text_confidence``
        is not used, and a ``model_id_override`` is refused).

        Geometry grounding is NOT applied here; the caller grounds against the
        page-data scope it owns (see ``AssessmentCoreResult``).

        Args:
            class_label: Document class for schema/threshold lookup.
            extraction_results: The ``inference_result`` dict to assess.
            document_text: Concatenated OCR text for the assessed pages.
            page_images: Prepared page images (may be empty).
            ocr_text_confidence: Optional condensed OCR text-confidence block.
            model_id_override: When set, use this Bedrock model instead of the
                configured confidence model. Used by the self-healing escalation
                ladder to re-assess still-missing rows with a stronger model
                (bigger output cap) WITHOUT mutating config.
            page_texts: The OCR text of each assessed page, in the order of
                ``page_images``. Read only by the decision model, which asks
                about one page at a time; the LLM reads ``document_text``.

        Returns:
            An ``AssessmentCoreResult`` with the enhanced per-field assessment,
            confidence-threshold alerts, metering, parse-success flag, and the
            model invocation duration.
        """
        if not extraction_results:
            logger.warning("assess_results called with empty extraction_results")
            return AssessmentCoreResult()

        # Get confidence configuration (v0.6: extraction.confidence.*)
        confidence_cfg = self.config.extraction.confidence
        if confidence_cfg.method == "decision_model":
            if model_id_override:
                # The escalation ladder's override names a Bedrock model, which this
                # path does not call. Refused rather than ignored, so an escalation
                # cannot look as though it ran. Not reached in practice: this path
                # scores every value or raises, so nothing is left to escalate.
                raise ValueError(
                    "extraction.confidence.method is 'decision_model', which cannot "
                    f"run the Bedrock model override {model_id_override!r}"
                )
            # ocr_text_confidence is not sent: the decision model reads the page
            # image by default, and adding text to its state measured worse.
            return self._assess_with_decision_model(
                class_label=class_label,
                extraction_results=extraction_results,
                document_text=document_text,
                page_images=page_images,
                page_texts=page_texts,
            )
        model_id = model_id_override or confidence_cfg.model
        temperature = confidence_cfg.temperature
        top_k = confidence_cfg.top_k
        top_p = confidence_cfg.top_p
        reasoning_effort = confidence_cfg.reasoning_effort
        # max_tokens is not a config knob. Models with a measured loop ceiling
        # (Nova Lite/Micro) get a BUDGET for this call: what a correct answer over
        # these fields needs (one leaf per scalar and per list cell, plus overhead),
        # floored and capped at the model's maximum. Sending the full cap let a
        # degenerate response — Nova Lite at temperature 0 looping the same row
        # object 189 times on a 25-row batch — run for 10,000 tokens and ~60 s before
        # the batcher's truncation path recovered it; the budget cuts that loop at
        # ~2,000-4,600 tokens and the same recovery applies. Every other model keeps
        # requesting its maximum output (None). See
        # ``bedrock.sizing.confidence_output_budget``.
        max_tokens = self._confidence_output_budget(model_id, extraction_results)
        system_prompt = confidence_cfg.system_prompt

        # Get schema for this document class
        class_schema = self._get_class_schema(class_label)
        if not class_schema:
            raise ValueError(f"No schema found for document class: {class_label}")

        property_descriptions = self._format_property_descriptions(class_schema)

        # Select the CONFIDENCE-ONLY task prompt (extraction.task_prompt_confidence)
        # and compose the editable bbox block (extraction.task_prompt_bbox) ONLY for
        # the LLM-box geometry modes (llm, llm_grounded). In ocr_only (default) / off
        # the model is never asked for boxes — geometry comes from OCR
        # value-matching — so those directions are omitted, saving output tokens and
        # freeing long-list enumeration.
        from idp_common.extraction.prompt_assembly import (
            select_confidence_task_prompt,
        )

        prompt_template = select_confidence_task_prompt(self.config.extraction)
        extraction_results_str = json.dumps(extraction_results, indent=2)

        if not prompt_template:
            raise ValueError(
                "Assessment task_prompt is required in configuration but not found"
            )

        # The prompt decides whether images are sent: they are attached whenever
        # the active confidence template contains {DOCUMENT_IMAGE} (see
        # ``_build_content_with_or_without_image_placeholder``), and omitted when it
        # does not. Images were previously dropped whenever geometry.mode was
        # ``ocr_only``/``off`` on the theory that a confidence pass not asked for
        # bounding boxes has no use for the page image. That is wrong for any field
        # whose evidence is visual rather than textual — a signature/checkbox/stamp
        # boolean, a struck-through or handwritten value — where the image IS the
        # only way to check the extraction. It also silently contradicted the
        # configured prompt: the shipped template asks for {DOCUMENT_IMAGE}, so the
        # request went out with an empty <document-image> block. Callers that want
        # a cheaper text-only confidence pass remove the placeholder from the
        # template instead.
        try:
            content = self._build_content_with_or_without_image_placeholder(
                prompt_template,
                document_text,
                class_label,
                property_descriptions,
                extraction_results_str,
                ocr_text_confidence,
                page_images,
            )
        except ValueError as e:
            logger.error(f"Error formatting prompt template: {str(e)}")
            raise ValueError(f"Assessment prompt template formatting failed: {str(e)}")

        # Time the model invocation
        request_start_time = time.time()

        response_with_metering = bedrock.invoke_model(
            model_id=model_id,
            system_prompt=system_prompt,
            content=content,
            temperature=temperature,
            top_k=top_k,
            top_p=top_p,
            max_tokens=max_tokens,
            context="Assessment",
            model_lambda_hook_arn=confidence_cfg.model_lambda_hook_arn,
            reasoning_effort=reasoning_effort,
        )
        # A withheld reply (stopReason content_filtered / guardrail_intervened) is
        # raised here, where a blocked ValidationException is raised, so it
        # degrades the section the same way instead of being parsed.
        from idp_common.utils.bedrock_utils import raise_if_output_withheld

        raise_if_output_withheld(response_with_metering)

        total_duration = time.time() - request_start_time
        logger.info(f"Time taken for assessment: {total_duration:.2f} seconds")

        assessment_text = bedrock.extract_text_from_response(response_with_metering)
        metering = response_with_metering.get("metering", {})

        # Did the model hit its max-output-tokens ceiling? A truncated response
        # is almost always unparseable JSON; detecting it lets the batcher retry
        # over a smaller row slice instead of silently falling back to a
        # meaningless default 0.5 for every field. Recognize both the Bedrock
        # Converse signal (``stopReason == "max_tokens"``) and the OpenAI
        # Responses adapter's mapped ``status`` (``incomplete`` /
        # ``max_output_tokens``) so the guard holds across model families.
        # One matcher for the three callers that ask this question, so the set of
        # stop reasons cannot drift between them.
        from idp_common.utils.bedrock_utils import is_output_token_truncation

        truncated = is_output_token_truncation(response_with_metering)
        if truncated:
            logger.warning(
                "Assessment response truncated at max output tokens "
                "(stopReason=max_tokens) — %d field(s) in this call will be "
                "retried over smaller batches by the caller.",
                len(extraction_results),
            )

        # Parse response into JSON
        assessment_data: Dict[str, Any] = {}
        parsing_succeeded = True

        try:
            assessment_data = json.loads(extract_json_from_text(assessment_text))

            # Handle case where LLM returns a single-element array instead of dict
            if isinstance(assessment_data, list):
                if len(assessment_data) == 1:
                    logger.warning(
                        "LLM returned single-element array instead of object, unwrapping",
                        extra={"original_type": "list", "element_count": 1},
                    )
                    assessment_data = assessment_data[0]
                elif len(assessment_data) == 0:
                    raise ValueError("Received empty array instead of single object")
                else:
                    raise ValueError(
                        f"Received array with {len(assessment_data)} elements "
                        "instead of single object"
                    )
            # Valid JSON that is not an object (a bare number, string or null, or
            # a one-element array of one) carries no per-field assessment. It is
            # an unparseable reply like any other, not an error that fails the
            # section in _finalize_assessment.
            if not isinstance(assessment_data, dict):
                raise ValueError(
                    f"Received {type(assessment_data).__name__} instead of an object"
                )
        except Exception as e:
            # B4 — Salvage the VALIDATED PREFIX of a truncated response instead of
            # discarding the whole call. A truncated confidence body is well-formed
            # JSON up to the last complete row object; repair_truncated_json recovers
            # those rows and drops the partial tail. We keep only what parses into a
            # dict — the recovered rows carry real scores, and the caller re-scores
            # ONLY the still-missing remainder (see _splice_missing_rows), so the
            # ~10K output tokens the model already spent are not wasted. This is
            # safe even if the tail was run-away garbage: repair yields only the
            # clean prefix, and anything unrecovered stays a null placeholder that
            # the missing-row retry targets.
            salvaged: Dict[str, Any] = {}
            if truncated:
                try:
                    repaired, repair_info = repair_truncated_json(assessment_text)
                    if isinstance(repaired, dict) and repaired:
                        salvaged = repaired
                        logger.warning(
                            "Assessment output TRUNCATED at max output tokens; "
                            "salvaged %d top-level field(s) from the valid prefix "
                            "(method=%s). Unrecovered rows will be retried over a "
                            "smaller batch.",
                            repair_info.get("fields_recovered", len(repaired)),
                            repair_info.get("repair_method"),
                        )
                except Exception as re:  # noqa: BLE001 - salvage is best-effort
                    logger.warning("Truncated-response salvage failed: %s", re)
                if not salvaged:
                    logger.error(
                        "Assessment output was TRUNCATED at the model's max output "
                        "tokens and nothing could be salvaged. Assigning temporary "
                        "default scores; the caller retries over a smaller batch. "
                        "Error: %s",
                        e,
                    )
            else:
                # The output is model text about the document, so it is logged at
                # DEBUG only; the error line says why it failed and how long it was.
                logger.error(
                    f"Error parsing assessment LLM output - invalid JSON? "
                    f"({len(assessment_text)} chars): {e}"
                )
                logger.debug(f"Unparsed assessment output: {assessment_text}")

            if salvaged:
                # Keep the recovered rows; reconciliation downstream pads the
                # still-missing rows with null placeholders that the missing-row
                # retry (or escalation) then re-scores.
                assessment_data = salvaged
                # parsing_succeeded stays True: we DID parse a usable partial
                # result. ``truncated`` (already set) is what signals the caller to
                # retry the remainder — decoupled from parse success.
            else:
                logger.info("Using default confidence scores.")
                assessment_data = {}
                for attr_name in extraction_results.keys():
                    assessment_data[attr_name] = {
                        "confidence": 0.5,
                        "confidence_reason": "Unable to parse assessment response - default score assigned",
                    }
                parsing_succeeded = False

        result = self._finalize_assessment(
            assessment_data,
            class_schema,
            metering=metering,
            parsing_succeeded=parsing_succeeded,
            total_duration=total_duration,
            truncated=truncated,
        )
        if truncated and parsing_succeeded:
            # Marked after the alerts are built, so an unscored leaf raises none.
            _mark_the_cut_row_unscored(result.enhanced_assessment, extraction_results)
        return result

    def _assess_with_decision_model(
        self,
        *,
        class_label: str,
        extraction_results: Dict[str, Any],
        document_text: str,
        page_images: List[Any],
        page_texts: Optional[List[str]] = None,
    ) -> AssessmentCoreResult:
        """``extraction.confidence.method: decision_model``: one yes/no per value."""
        from idp_common.assessment.decision_model_confidence import (
            DecisionModelConfidenceScorer,
        )

        class_schema = self._get_class_schema(class_label)
        if not class_schema:
            raise ValueError(f"No schema found for document class: {class_label}")
        scorer = DecisionModelConfidenceScorer(
            self.config.extraction.confidence, region=self.region
        )
        assessment_data, metering, duration = scorer.score(
            extraction_results,
            class_schema,
            document_text,
            page_images,
            page_texts=page_texts,
        )
        return self._finalize_assessment(
            assessment_data,
            class_schema,
            metering=metering,
            parsing_succeeded=True,
            total_duration=duration,
            truncated=False,
        )

    def _finalize_assessment(
        self,
        assessment_data: Dict[str, Any],
        class_schema: Dict[str, Any],
        *,
        metering: Optional[Dict[str, Any]],
        parsing_succeeded: bool,
        total_duration: float,
        truncated: bool,
    ) -> AssessmentCoreResult:
        """Thresholds, alerts and the result, for a parsed assessment.

        Shared by the LLM confidence call and the decision-model one, so both
        produce exactly the same ``explainability_info`` shape and alerts.
        """
        # Convert any model-provided bbox into geometry — only in the LLM-box
        # geometry modes ('llm', 'llm_grounded'). In 'ocr_only' (default) and 'off'
        # we intentionally ignore model boxes (geometry comes solely from OCR
        # value-matching during grounding, or not at all), keeping hallucinated LLM
        # coordinates out of the result.
        if self.config.extraction.geometry.mode in ("llm", "llm_grounded"):
            try:
                assessment_data = self._extract_geometry_from_assessment(
                    assessment_data
                )
            except Exception as e:
                logger.warning(f"Failed to extract geometry data: {str(e)}")

        default_confidence_threshold = self.config.hitl.confidence_threshold

        enhanced_assessment_data: Dict[str, Any] = {}
        confidence_threshold_alerts: List[Dict[str, Any]] = []
        properties = class_schema.get(SCHEMA_PROPERTIES, {})

        for attr_name, attr_assessment in assessment_data.items():
            prop_schema = properties.get(attr_name, {})
            # NOTE: deliberately read off the RAW property, not the dereferenced
            # one. Honoring a threshold declared on the ``$defs`` definition
            # rather than the property is a change to threshold *inheritance*
            # semantics, which belongs with threshold_resolver's rules — not
            # here. See config/schema_utils.py.
            attr_threshold = _safe_float_conversion(
                prop_schema.get(
                    X_AWS_IDP_CONFIDENCE_THRESHOLD, default_confidence_threshold
                ),
                default_confidence_threshold,
            )

            # The type MUST be read off the dereferenced subschema: a property
            # declared as ``{"$ref": "#/$defs/TxnList"}`` carries no ``type``, so
            # the raw read defaulted an array to TYPE_STRING -> attr_type
            # "simple", and the list assessment below was collapsed to a single
            # default 0.5 leaf that reconciliation padded to N null placeholders
            # no model could ever fill.
            deref_prop_schema = deref_schema(prop_schema, class_schema)
            prop_type_json = deref_prop_schema.get(SCHEMA_TYPE, TYPE_STRING)
            if prop_type_json == TYPE_OBJECT:
                attr_type = "group"
            elif prop_type_json == TYPE_ARRAY:
                attr_type = "list"
            else:
                attr_type = "simple"

            # A group answered as a list, or with a nested group answered as one,
            # is read into the group's shape when its shape allows (#3035).
            if attr_type == "group" and isinstance(attr_assessment, (dict, list)):
                read = normalise_group_assessment(
                    attr_assessment, deref_prop_schema, class_schema
                )
                if read is not None and read != attr_assessment:
                    if isinstance(attr_assessment, list):
                        logger.info(
                            "Read the list the confidence reply gave for group "
                            "'%s' as the group",
                            attr_name,
                        )
                    attr_assessment = read
            elif (
                attr_type == "simple"
                and isinstance(attr_assessment, list)
                and len(attr_assessment) == 1
                and _is_confidence_leaf(attr_assessment[0])
            ):
                attr_assessment = attr_assessment[0]

            if isinstance(attr_assessment, dict):
                enhanced_assessment_data[attr_name] = self._enhance_dict_assessment(
                    attr_assessment, attr_threshold
                )
                self._check_confidence_alerts(
                    attr_assessment,
                    attr_name,
                    attr_threshold,
                    confidence_threshold_alerts,
                )
            elif isinstance(attr_assessment, list):
                if attr_type == "list":
                    # Resolve per-sub-field thresholds from $ref/$defs for array items
                    from idp_common.assessment.threshold_resolver import (
                        resolve_array_item_thresholds,
                    )

                    # Dereferenced: a ``$ref``-wrapped array property has no
                    # ``items`` of its own, so the raw schema yielded {} and every
                    # sub-field silently fell back to the uniform container
                    # threshold. Reachable only now that such a property is
                    # correctly typed "list" above.
                    item_thresholds = resolve_array_item_thresholds(
                        deref_prop_schema, class_schema, attr_threshold
                    )

                    enhanced_list = []
                    for i, item_assessment in enumerate(attr_assessment):
                        if isinstance(item_assessment, dict):
                            enhanced_item = (
                                self._enhance_dict_assessment_with_field_thresholds(
                                    item_assessment, attr_threshold, item_thresholds
                                )
                            )
                            enhanced_list.append(enhanced_item)
                            self._check_confidence_alerts_with_field_thresholds(
                                item_assessment,
                                f"{attr_name}[{i}]",
                                attr_threshold,
                                item_thresholds,
                                confidence_threshold_alerts,
                            )
                        else:
                            logger.warning(
                                f"List item {i} in attribute '{attr_name}' is not a "
                                f"dictionary. Expected dict, got {type(item_assessment)}. "
                                "Using default confidence."
                            )
                            default_item = {
                                "confidence": 0.5,
                                "confidence_reason": f"List item {i} in '{attr_name}' has unexpected format. Using default confidence.",
                                "confidence_threshold": attr_threshold,
                            }
                            enhanced_list.append(default_item)
                            if 0.5 < attr_threshold:
                                confidence_threshold_alerts.append(
                                    {
                                        "attribute_name": f"{attr_name}[{i}]",
                                        "confidence": 0.5,
                                        "confidence_threshold": attr_threshold,
                                    }
                                )
                    enhanced_assessment_data[attr_name] = enhanced_list
                else:
                    # Not a made-up score: a null leaf is what the missing-field
                    # retry re-scores, and what the section reports as unscored
                    # if the retry cannot (#3035).
                    logger.warning(
                        f"Attribute '{attr_name}' (type: {attr_type}) assessment is a "
                        "list that cannot be read as the field; it is left unscored "
                        "for the missing-field retry."
                    )
                    enhanced_assessment_data[attr_name] = {
                        "confidence": None,
                        "confidence_reason": UNREADABLE_LIST_REASON,
                        "confidence_threshold": attr_threshold,
                    }
            else:
                logger.warning(
                    f"Attribute '{attr_name}' assessment is of unexpected type "
                    f"{type(attr_assessment)}. Expected dictionary or list (for list "
                    "attributes). Using default confidence."
                )
                enhanced_assessment_data[attr_name] = {
                    "confidence": 0.5,
                    "confidence_reason": f"The confidence pass returned unexpected type {type(attr_assessment)} for attribute '{attr_name}'. Using default confidence (0.5) and threshold ({attr_threshold}).",
                    "confidence_threshold": attr_threshold,
                }

        return AssessmentCoreResult(
            enhanced_assessment=enhanced_assessment_data,
            confidence_threshold_alerts=confidence_threshold_alerts,
            metering=metering or {},
            parsing_succeeded=parsing_succeeded,
            duration_seconds=total_duration,
            truncated=truncated,
        )

    def process_document_section(
        self,
        document: Document,
        section_id: str,
        deadline_epoch: Optional[float] = None,
        abandon_event: Optional[threading.Event] = None,
    ) -> Document:
        """
        Process a single section from a Document object to assess extraction confidence.

        Args:
            document: Document object containing section to process
            section_id: ID of the section to process
            deadline_epoch: Absolute epoch seconds by which the invocation ends;
                bounds every model-call dispatch (see ``batching``).
            abandon_event: Set by a caller that has stopped waiting for this call
                (the Assessment Lambda's hard stop, #2568). When it is set the
                section's extraction result is NOT rewritten, so a pass that
                finishes after its caller has already recorded the section as
                having no confidence cannot overwrite that record; the call
                raises :class:`~idp_common.assessment.degradation.AssessmentTimedOut`
                instead, which nobody is waiting to read.

        Returns:
            Document: Updated Document object with assessment results appended to extraction results

        Raises:
            ValueError: if the document or the requested section is missing, i.e.
                the call cannot be carried out at all.

        **Every return without confidence scores leaves a trace (#1006).** A
        section can finish this method with no confidence for four reasons other
        than a failure: no extraction result to assess, no pages, an extraction
        result whose ``inference_result`` is empty, or none of its pages being
        present in the document. Each used to
        append to ``document.errors`` and return, which is not a signal —
        ``processresults_function`` reads a section document's ``errors`` only
        inside its ``Status.FAILED`` branch, so on a document that completes the
        list is never read, no ``ProcessingIssue`` was recorded, and
        ``AssessmentConfidenceUnavailable`` was never published. Those paths now
        call ``skip_section_no_confidence``, so a section without confidence
        looks the same to the Sections panel and to
        ``AssessmentConfidenceUnavailableAlarm`` however it got there.

        The all-pages-absent case is the one where silence was actively
        misleading rather than merely missing: the confidence pass used to run
        against ``document_text == ""`` and ``page_images == []`` and the section
        came back WITH a confidence number for every field, derived from nothing.
        It now skips instead. When only SOME pages are absent the pass still runs
        — partial evidence is not no evidence — and records a warning-severity
        ``assessment_pages_missing`` issue without publishing the metric, because
        the section does have confidence scores.

        The cases where nothing *can* be recorded on a section — no document, a
        document with no sections, or a ``section_id`` the document does not
        contain — raise instead: there is no section to carry an issue, and a
        caller asking for a section that is not there has a bug that should
        surface rather than resolve to a document which completed without
        confidence. (The Assessment Lambda already raises for a missing section
        before calling this, so that only changes what direct library callers
        see.)
        """
        # Check if confidence assessment is enabled (v0.6: extraction.confidence)
        enabled = self.config.extraction.confidence.enabled
        if not enabled:
            logger.info("Assessment is disabled via configuration")
            return document

        # Validate input document
        if not document:
            raise ValueError("No document provided for assessment")

        if not document.sections:
            raise ValueError("Document has no sections to process")

        # Find the section with the given ID
        section = None
        for s in document.sections:
            if s.section_id == section_id:
                section = s
                break

        if not section:
            raise ValueError(f"Section {section_id} not found in document")

        # Short-circuit: skip sections whose class is marked as excluded
        # (e.g., static instruction pages). No extraction ran, so no
        # assessment is needed or meaningful.
        from idp_common.section_exclusion import is_section_excluded

        if is_section_excluded(section):
            logger.info(
                "Assessment skipped for excluded section %s (class=%s, reason=%s)",
                section.section_id,
                section.classification,
                section.exclusion_reason or "excluded",
            )
            return document

        # Check if section has extraction results to assess
        if not section.extraction_result_uri:
            error_msg = f"Section {section_id} has no extraction results to assess"
            logger.error(error_msg)
            document.errors.append(error_msg)
            skip_section_no_confidence(
                document,
                section_id,
                "No extraction result was written for this section, so there was "
                "nothing to assess.",
                remedy=(
                    "Check the Extraction step for this section — a section "
                    "reaching assessment without an extraction result means "
                    "extraction did not complete for it."
                ),
            )
            return document

        # Extract information about the section
        class_label = section.classification

        # Check if the section has required pages
        if not section.page_ids:
            error_msg = f"Section {section_id} has no page IDs"
            logger.error(error_msg)
            document.errors.append(error_msg)
            skip_section_no_confidence(
                document,
                section_id,
                "The section lists no page IDs, so there was no document text or "
                "page image to assess its extracted values against.",
                remedy=(
                    "Check the Classification step's section boundaries for this "
                    "document — a section with no pages is malformed."
                ),
            )
            return document

        # Sort pages by page number
        sorted_page_ids = sorted(section.page_ids, key=int)
        start_page = int(sorted_page_ids[0])
        end_page = int(sorted_page_ids[-1])
        logger.info(
            f"Assessing {len(sorted_page_ids)} pages, class {class_label}: {start_page}-{end_page}"
        )

        # Track metrics
        metrics.put_metric("InputDocumentsForAssessment", 1)
        metrics.put_metric("InputDocumentPagesForAssessment", len(section.page_ids))

        try:
            # Read existing extraction results
            t0 = time.time()
            extraction_data = s3.get_json_content(section.extraction_result_uri)
            extraction_results = extraction_data.get("inference_result", {})

            # Skip assessment if no extraction results found. Nothing was
            # extracted for this section, so there is nothing to score — but the
            # section still comes back without confidence, which is what the
            # recorded issue and the metric report. This one used to return
            # silently, with not even a line in ``document.errors``.
            #
            # Except when extraction wrote the empty result ON PURPOSE, which is
            # an ordinary outcome and not a gap — see
            # ``_extraction_declared_no_fields``.
            if not extraction_results:
                if _extraction_declared_no_fields(extraction_data):
                    logger.info(
                        "Assessment skipped for section %s: extraction produced no "
                        "fields by design (class %s, reason %s), so there is no "
                        "confidence to report as missing.",
                        section_id,
                        class_label,
                        (extraction_data.get("metadata") or {}).get(
                            EMPTY_SCHEMA_REASON_KEY, EMPTY_SCHEMA_NO_ATTRIBUTES
                        ),
                    )
                    return document

                logger.warning(f"No extraction results found for section {section_id}")
                if _extraction_class_not_configured(extraction_data):
                    # Same empty result, a different cause and a different
                    # remedy: extraction found no class to extract against, so
                    # pointing the operator at "extraction returned no fields"
                    # would send them to look at a model call that never happened.
                    skip_section_no_confidence(
                        document,
                        section_id,
                        f"The section's class ('{class_label}') is not in the "
                        "configuration this document was processed under, so "
                        "extraction produced no fields and there were no values to "
                        "assess.",
                        remedy=(
                            "Add the class back to the configuration, or reclassify "
                            "the document under the current one. The section also "
                            "carries the extraction_class_not_configured issue from "
                            "the Extraction step."
                        ),
                    )
                    return document

                if _extraction_content_filtered(extraction_data):
                    skip_section_no_confidence(
                        document,
                        section_id,
                        "Amazon Bedrock's content filter withheld the extraction "
                        "model's reply for this section, so extraction produced no "
                        "fields and there were no values to assess.",
                        remedy=(
                            "See the extraction_failed issue from the Extraction "
                            "step, which names the block and the remedy."
                        ),
                    )
                    return document

                skip_section_no_confidence(
                    document,
                    section_id,
                    "The section's extraction result has an empty "
                    "inference_result, so there were no values to assess.",
                    remedy=(
                        "Check the Extraction step for this section — an empty "
                        "inference_result means extraction returned no fields."
                    ),
                )
                return document

            t1 = time.time()
            logger.info(f"Time taken to read extraction results: {t1 - t0:.2f} seconds")

            # Read document text from all pages in order
            document_texts = []
            missing_page_ids = []
            for page_id in sorted_page_ids:
                if page_id not in document.pages:
                    error_msg = f"Page {page_id} not found in document"
                    logger.error(error_msg)
                    document.errors.append(error_msg)
                    missing_page_ids.append(page_id)
                    continue

                page = document.pages[page_id]
                text_path = page.parsed_text_uri
                page_text = s3.get_text_content(text_path)
                document_texts.append(page_text)

            # EVERY page of the section is absent from the document, so there is
            # no text and (below) no image: the confidence pass would run against
            # no evidence whatsoever and still return a score per field. That is
            # worse than returning no confidence — a fabricated number is
            # indistinguishable in the UI, in HITL routing and in the reporting
            # lake from one the model derived from the page.
            #
            # So the pass does not run. The section is skipped through the same
            # mechanism as the other nothing-to-assess paths (#1006), which is
            # what makes it visible: until now the only record was the
            # per-page line appended to ``document.errors`` just above, and
            # ``processresults_function`` reads that list only for a document that
            # FAILED. The extraction result is already written and paid for, so
            # this deliberately does not fail the document (#901).
            if missing_page_ids and len(missing_page_ids) == len(sorted_page_ids):
                logger.error(
                    "None of section %s's %d page(s) %s are present in document %s; "
                    "skipping the confidence pass rather than scoring against no "
                    "page text and no page image.",
                    section_id,
                    len(sorted_page_ids),
                    sorted_page_ids,
                    document.id,
                )
                skip_section_no_confidence(
                    document,
                    section_id,
                    # map(str) because a page id only has to be int-CASTABLE to get
                    # this far: the sort above uses key=int and accepts integers,
                    # on which str.join raises TypeError. That would turn the
                    # reported skip this code exists to produce into an unhandled
                    # exception, on exactly the malformed input it is reporting.
                    "None of the section's pages "
                    f"({', '.join(map(str, sorted_page_ids))}) are present in the "
                    "document, so there was no page text and no page image to "
                    "assess its extracted values against.",
                    remedy=(
                        "Check the Classification step's section boundaries and the "
                        "OCR step's page list for this document — a section listing "
                        "page IDs the document does not contain is malformed."
                    ),
                )
                return document

            document_text = "\n".join(document_texts)
            t2 = time.time()
            logger.info(f"Time taken to read text content: {t2 - t1:.2f} seconds")

            # Read page images with configurable dimensions (v0.6: confidence.image)
            target_width = self.config.extraction.confidence.image.target_width
            target_height = self.config.extraction.confidence.image.target_height

            page_images = []
            for page_id in sorted_page_ids:
                if page_id not in document.pages:
                    continue

                page = document.pages[page_id]
                image_uri = page.image_uri
                # Just pass the values directly - prepare_image handles empty strings/None
                image_content = image.prepare_image(
                    image_uri, target_width, target_height
                )
                # Fit here rather than only at attachment, so a page padded to the
                # aspect ratio limit (#2435) is named in the warning; the fit at
                # attachment is then a pass-through. Without the padding, a page
                # Amazon Nova rejects for its shape fails the assessment of the
                # section holding it on every attempt.
                image_content, _fit = image.fit_image_to_bedrock_limit(
                    image_content, image_label=f"page {page_id}"
                )
                page_images.append(image_content)

            t3 = time.time()
            logger.info(f"Time taken to read images: {t3 - t2:.2f} seconds")

            # Read text confidence data for confidence information
            ocr_text_confidence = ""
            # Pages that have OCR output but whose OCR confidence could not be
            # read or regenerated. Reported on the section below (#2258).
            ocr_confidence_unavailable_page_ids: List[str] = []
            for page_id in sorted_page_ids:
                if page_id not in document.pages:
                    continue

                page = document.pages[page_id]
                text_confidence_data_str = self._get_text_confidence_data(page)
                if text_confidence_data_str:
                    ocr_text_confidence += (
                        f"\n--- Page {page_id} Text Confidence Data ---\n"
                    )
                    ocr_text_confidence += text_confidence_data_str
                elif page.text_confidence_uri or page.raw_text_uri:
                    ocr_confidence_unavailable_page_ids.append(page_id)

            t4 = time.time()
            logger.info(f"Time taken to read raw OCR results: {t4 - t3:.2f} seconds")

            # Run the pure inference + enhancement core (shared with the agentic
            # in-shard assessment path), batching large list fields so the model
            # reliably enumerates every row. A single call over a big list (e.g. a
            # 120-row statement) under-enumerates or omits it, leaving most rows
            # unassessed — this was previously the job of the (now retired) granular
            # service. ``assess_results_batched`` slices the largest oversized list
            # by ``extraction.confidence.list_batch_size``, assesses each chunk
            # sequentially with the shared scalars/context, and reconciles the
            # per-row assessments to full per-cell coverage. Falls back to a single
            # (still reconciled) call when no list exceeds the batch size.
            logger.info(
                f"Assessing extraction confidence for {class_label} document, "
                f"section {section_id}"
            )
            from idp_common.assessment.batching import assess_results_batched

            confidence_cfg = self.config.extraction.confidence
            batched = assess_results_batched(
                self,
                class_label=class_label,
                extraction_results=extraction_results,
                document_text=document_text,
                page_images=page_images,
                # Per page as well as joined: the decision model reads one page
                # at a time, and the whole section overflows its window.
                page_texts=document_texts,
                batch_size=confidence_cfg.list_batch_size,
                ocr_text_confidence=ocr_text_confidence,
                confidence_model_id=confidence_cfg.model,
                geometry_mode=self.config.extraction.geometry.mode,
                escalation_enabled=confidence_cfg.escalation_enabled,
                escalation_model=self._resolve_confidence_escalation_model(class_label),
                max_escalation_rounds=confidence_cfg.max_escalation_rounds,
                deadline_epoch=deadline_epoch,
                max_concurrent_batches=self.config.extraction.agentic.max_concurrent_batches,
                class_schema=self._get_class_schema(class_label),
                default_confidence_threshold=self.config.hitl.confidence_threshold,
            )
            enhanced_assessment_data = batched["assessment"]
            confidence_threshold_alerts = batched["alerts"]
            metering = batched["metering"]
            parsing_succeeded = batched["parsing_succeeded"]
            total_duration = batched["duration_seconds"]
            batched_split_stats = batched.get("split_stats")

            # Ground field geometry from OCR. In 'ocr_only' (default) geometry is
            # derived purely from OCR value-matching (model boxes were never
            # produced); in 'llm_grounded' real OCR boxes refine the model's
            # estimates. Skipped for 'llm' (boxes as-is) and 'off' (no geometry).
            geometry_mode = self.config.extraction.geometry.mode
            # Whether any page actually carried OCR geometry. The audit's rung needs
            # this to tell "nothing matched" from "nothing was available to match
            # against" — see audit_explainability's geometry_available.
            ocr_geometry_available: bool | None = None
            grounding_outcome = None
            if geometry_mode not in ("llm", "off"):
                try:
                    from idp_common.assessment.ocr_grounding import (
                        ground_assessment_geometry,
                        load_page_ocr_data,
                    )

                    page_data_by_page = load_page_ocr_data(
                        document.pages, sorted_page_ids
                    )
                    ocr_geometry_available = any(
                        isinstance(pd, dict) and pd.get("geometryAvailable")
                        for pd in (page_data_by_page or {}).values()
                    )
                    if page_data_by_page:
                        # Bounded by the pass's deadline less a reserve for the
                        # write below, so a long section's sweep cannot spend the
                        # scores the confidence pass just produced (#2957).
                        from idp_common.assessment.ocr_grounding import (
                            GroundingOutcome,
                            grounding_deadline,
                        )

                        outcome = GroundingOutcome()
                        enhanced_assessment_data = ground_assessment_geometry(
                            enhanced_assessment_data,
                            extraction_results,
                            page_data_by_page,
                            geometry_mode,
                            self._get_class_schema(class_label),
                            deadline_epoch=grounding_deadline(deadline_epoch),
                            outcome=outcome,
                        )
                        if outcome.stopped_at_deadline:
                            grounding_outcome = outcome
                        # A list-row score the model read off another line with
                        # the same text is replaced by the grounded line's OCR
                        # confidence, and its alert rebuilt to match.
                        from idp_common.assessment.repeated_text_confidence import (
                            apply_reconciled_alerts,
                            reconcile_repeated_text_confidence,
                        )

                        confidence_threshold_alerts = apply_reconciled_alerts(
                            confidence_threshold_alerts,
                            reconcile_repeated_text_confidence(
                                enhanced_assessment_data,
                                extraction_results,
                                page_data_by_page,
                            ),
                        )
                except Exception as e:
                    logger.warning(
                        f"OCR geometry grounding failed for section {section_id}; "
                        f"keeping LLM-estimated boxes: {e}"
                    )

            # Update the existing extraction result with enhanced assessment data
            extraction_data["explainability_info"] = [enhanced_assessment_data]
            extraction_data["metadata"] = extraction_data.get("metadata", {})
            extraction_data["metadata"]["assessment_time_seconds"] = total_duration
            extraction_data["metadata"]["assessment_parsing_succeeded"] = (
                parsing_succeeded
            )
            # Surface adaptive batch-splitting activity (only when the model
            # truncated output and batches had to shrink) for visibility.
            from idp_common.assessment.batching import (
                audit_explainability,
                build_assessment_issues,
                split_stats_are_notable,
            )

            if split_stats_are_notable(batched_split_stats):
                extraction_data["metadata"]["assessment_batch_split_stats"] = (
                    batched_split_stats
                )

            # Completeness gate (1.3) + structured issues (1.4): audit the final
            # assessment for coverage/structure, then translate the ladder's
            # split_stats + audit findings into user-surfacing ProcessingIssues.
            # Ladder issues FIRST: the audit's coverage rung is suppressed when the
            # ladder already reported an error for this section (same unscored rows,
            # but with a cause attached), so it needs them as input.
            ladder_issues = build_assessment_issues(
                batched_split_stats,
                section_id=section_id,
                confidence_model=confidence_cfg.model,
                geometry_mode=geometry_mode,
            )
            _gaps, audit_issues = audit_explainability(
                enhanced_assessment_data,
                extraction_results,
                geometry_mode=geometry_mode,
                section_id=section_id,
                ladder_issues=ladder_issues,
                geometry_available=ocr_geometry_available,
            )
            if grounding_outcome is not None:
                from idp_common.assessment.ocr_grounding import (
                    geometry_deadline_issue,
                )

                audit_issues = [
                    issue
                    for issue in audit_issues
                    if getattr(issue, "code", None) != "assessment_geometry_incomplete"
                ] + [geometry_deadline_issue(grounding_outcome, section_id)]
            processing_issues = ladder_issues + audit_issues

            # SOME of the section's pages were absent (the all-absent case
            # returned above). The confidence pass did run and did produce
            # scores, so this is not a no-confidence event and publishes no
            # metric — but the values that live on the missing pages were scored
            # without their evidence, and that has to be visible rather than
            # inferable only from a ``document.errors`` line nothing reads.
            # Warning severity, and added to the SAME list the assessment stage
            # owns, because the assignment further down replaces every
            # assessment-stage issue on the section: recording it earlier and
            # separately would have been silently overwritten here.
            if missing_page_ids:
                processing_issues = [
                    ProcessingIssue(
                        stage="assessment",
                        severity="warning",
                        code="assessment_pages_missing",
                        message=(
                            f"{len(missing_page_ids)} of this section's "
                            f"{len(sorted_page_ids)} pages are not present in the "
                            "document, so confidence for values appearing on them "
                            "was assessed without their page text or image and may "
                            "be unreliable. The extracted values are unchanged."
                        ),
                        root_cause=(
                            "Pages missing from the document: "
                            f"{', '.join(map(str, missing_page_ids))}. Check the "
                            "Classification step's section boundaries and the OCR "
                            "step's page list."
                        ),
                        section_id=section_id,
                        details={
                            "missing_page_ids": [str(p) for p in missing_page_ids]
                        },
                    )
                ] + processing_issues
            ocr_confidence_issue = self._ocr_confidence_unavailable_issue(
                section_id,
                ocr_confidence_unavailable_page_ids,
                len(sorted_page_ids),
            )
            if ocr_confidence_issue is not None:
                processing_issues = [ocr_confidence_issue] + processing_issues
            # MERGE, do not replace. Extraction already wrote its own issues here
            # (extraction_incomplete, extraction_validation_failed, ...); this step
            # owns only the assessment-stage ones. Replacing the list dropped
            # everything extraction had reported — which mattered most for the
            # on-by-default validation issue, because `separate` (the recommended
            # confidence mode) is exactly the mode where this step runs. Shared
            # with the degrade path, which writes its issue the same way.
            merge_assessment_issues_into_result(extraction_data, processing_issues)

            # Write the updated result back to S3 — unless the caller has stopped
            # waiting for this pass and recorded the section as degraded (#2568).
            if abandon_event is not None and abandon_event.is_set():
                raise AssessmentTimedOut(
                    f"Assessment of section {section_id} finished after its caller "
                    "had stopped waiting for it; its scores are not written."
                )
            bucket, key = utils.parse_s3_uri(section.extraction_result_uri)
            s3.write_content(
                extraction_data, bucket, key, content_type="application/json"
            )

            # Update the section in the document with confidence threshold alerts
            # and any structured processing issues.
            #
            # Deduped again here on purpose. The batched path already collapses
            # repeats at its merge, which is where the diagnosis lives; this is
            # the last statement before the list leaves for the tracking item,
            # which is where the FAILURE lives — a section that will not fit in
            # DynamoDB's 409,600-byte item ceiling fails the run and the document
            # is left unaccounted for. Guarding the boundary too means a future
            # accumulation path cannot reintroduce the fault silently.
            # dedupe_alerts is idempotent, so on the batched path this is a no-op.
            #
            # Imported here, as the other batching imports in this file are.
            from idp_common.assessment.batching import dedupe_alerts
            from idp_common.assessment.presence import (
                collect_missing_required_fields,
                exclude_absent_value_alerts,
            )

            # An absent value raises no confidence alert (#1527): its score and
            # reason stay in explainability_info, and a REQUIRED absent field is
            # listed separately below. Applied here, at the last statement before
            # the list is stored, so every producer upstream (the batched merge,
            # the per-core checks, the retry ladder) is covered by one filter.
            confidence_threshold_alerts = exclude_absent_value_alerts(
                confidence_threshold_alerts,
                enhanced_assessment_data,
                extraction_results,
            )
            missing_required_fields = collect_missing_required_fields(
                extraction_results,
                self._get_class_schema(class_label),
                enhanced_assessment_data,
            )

            for doc_section in document.sections:
                if doc_section.section_id == section_id:
                    doc_section.confidence_threshold_alerts = dedupe_alerts(
                        confidence_threshold_alerts
                    )
                    doc_section.missing_required_fields = missing_required_fields
                    # Replace only the assessment-stage issues, keep the rest.
                    # The section write that follows in the assessment Lambda
                    # REPLACES the whole section map, so an unconditional
                    # `= processing_issues` did not merely skip extraction's
                    # issues — it deleted them from DynamoDB. Verified live: with
                    # `confidence.mode: separate` a section whose extraction had
                    # raised extraction_validation_failed came back with
                    # ProcessingIssues absent, while the same run under
                    # `integrated` (no standalone assessment step) kept it.
                    doc_section.processing_issues = [
                        pi
                        for pi in (doc_section.processing_issues or [])
                        if getattr(pi, "stage", None) != "assessment"
                    ] + processing_issues
                    break

            # Update document with metering data
            document.metering = utils.merge_metering_data(
                document.metering, metering or {}
            )

            t5 = time.time()
            logger.info(
                f"Total assessment time for section {section_id}: {t5 - t0:.2f} seconds"
            )

        except Exception as e:
            if isinstance(e, DecisionModelRefused):
                # Deterministic, so the caller degrades the section rather than
                # retrying it. The error names the refused pages; this names the
                # section, so the two are found together.
                logger.warning(
                    "The decision model refused confidence requests for section %s "
                    "of document %s, so the section gets no confidence scores: %s",
                    section_id,
                    document.id,
                    e,
                )
            error_msg = (
                f"Error processing assessment for section {section_id}: {str(e)}"
            )
            logger.error(error_msg)
            document.errors.append(error_msg)
            raise

        return document

    def assess_document(self, document: Document) -> Document:
        """
        Assess extraction confidence for all sections in a document.

        Args:
            document: Document object with extraction results

        Returns:
            Document: Updated Document object with assessment results
        """
        logger.info(f"Starting assessment for document {document.id}")

        # Every section goes through process_document_section, including one with
        # no extraction result. Filtering those out here logged a warning and
        # nothing else, so a section left without confidence was reported on this
        # entry point and not on that one — the same silence #1006 closed inside
        # process_document_section, one level up. The skip is that method's
        # decision to make, and it records it.
        for section in document.sections:
            logger.info(f"Assessing section {section.section_id}")
            document = self.process_document_section(document, section.section_id)

        logger.info(f"Completed assessment for document {document.id}")
        return document
