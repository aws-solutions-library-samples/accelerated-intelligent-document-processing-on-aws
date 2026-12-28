# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The reporting columns a document class produces, with their descriptions.

``SaveReportingData.save_document_sections`` flattens each section's
``result.json`` into one ``document_sections_<class>`` Glue table, and the
column names follow the class's JSON Schema: ``inference_result.<attribute>``
for a simple attribute, ``inference_result.<group>.<attribute>`` for an
attribute of a group, and a single ``inference_result.<list>`` column holding a
JSON array for a list. This module derives those columns, and the description
the configuration gives each one, from the class schema alone.

Two consumers read it and must agree, which is why it is one module:

* the reporting writer, which records each description as the Glue column's
  ``Comment``, so catalog consumers (Athena, AWS Context, Amazon Quick,
  SageMaker Catalog) see what a column means and not only its name;
* the analytics agent's schema prompt
  (``idp_common.agents.analytics.schema_provider``), which lists the same
  columns for the model to query.

Pure and dependency-free on purpose: no boto3 and no pyarrow, so the agent can
import it without the reporting extra.

The comments survive only because the scheduled ``DocumentSectionsCrawler`` in
``template.yaml``, which crawls the same tables, merges new columns rather than
replacing the column list (``"Tables": {"AddOrUpdateBehavior":
"MergeNewColumns"}``). A crawler that replaced columns would wipe the comments,
and the writer would refill them, one table version per crawl.
``scripts/tests/test_section_crawler_keeps_columns.py`` pins that setting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, Tuple

from idp_common.config.schema_constants import (
    DEFS_FIELD,
    ID_FIELD,
    REF_FIELD,
    SCHEMA_DESCRIPTION,
    SCHEMA_ITEMS,
    SCHEMA_PROPERTIES,
    SCHEMA_TYPE,
    TYPE_ARRAY,
    TYPE_OBJECT,
    X_AWS_IDP_DOCUMENT_TYPE,
)

#: The flattened prefix every extracted attribute's column carries.
INFERENCE_RESULT_PREFIX = "inference_result"

#: Glue's maximum length for a column ``Comment``.
GLUE_COLUMN_COMMENT_MAX = 255

#: Glue's maximum length for a table ``Description``.
GLUE_TABLE_DESCRIPTION_MAX = 2048

_DEFS_REF_PREFIX = f"#/{DEFS_FIELD}/"

#: Descriptions of the columns the writer adds to every section row, keyed by
#: column name. These are the writer's own columns, not the class schema's, so
#: they are described here rather than in configuration.
STANDARD_SECTION_COLUMN_COMMENTS: Dict[str, str] = {
    "document_id": (
        "Identifier of the processed document. Joins to document_id in the "
        "other reporting tables."
    ),
    "section_id": (
        "Identifier of the section within the document. A section is a run of "
        "pages classified as one document class."
    ),
    "section_classification": "Document class the section was classified as.",
    "section_confidence": (
        "Classification confidence for the section, stored as a string. NULL "
        "when the section was not scored."
    ),
    "timestamp": (
        "When the document was received for processing (UTC), or when it was "
        "reported if that time is unknown."
    ),
    "config_version": (
        "Configuration profile the document was processed with. The column keeps "
        "its older name, config_version."
    ),
    "record_index": (
        "Position of the row within its section, from 0, when one section "
        "produces several rows (a list result or a multi-instance class)."
    ),
    "document_class.type": "Document class recorded by the extraction step.",
    "value": (
        "The extraction result as text, for a section whose result is a single "
        "value rather than a set of attributes."
    ),
    "explainability_info": (
        "JSON describing how each extracted value was found, such as its "
        "confidence and location on the page."
    ),
    "review_status": ("Human review status, for documents routed to a review queue."),
    "reviewed_by": "Reviewer who completed the human review, if any.",
    "reviewed_at": "When the human review was completed, if it was.",
    "review_queue": "Review queue the document was routed to, if any.",
}


@dataclass(frozen=True)
class SchemaColumn:
    """One reporting column that a class schema attribute produces.

    ``path`` is the column name, lowercased, the way Glue stores it.
    ``item_names`` lists a list attribute's item properties, and is empty for
    every other kind.
    """

    path: str
    description: str
    is_list: bool = False
    item_names: Tuple[str, ...] = ()


def _resolve_ref(
    prop_schema: Mapping[str, Any], defs: Optional[Mapping[str, Any]]
) -> Mapping[str, Any]:
    """Resolve a ``#/$defs/<name>`` reference, letting the property override it."""
    ref = prop_schema.get(REF_FIELD)
    if not defs or not isinstance(ref, str) or not ref.startswith(_DEFS_REF_PREFIX):
        return prop_schema
    definition = defs.get(ref[len(_DEFS_REF_PREFIX) :])
    if not isinstance(definition, Mapping):
        return prop_schema
    resolved = {**definition, **prop_schema}
    resolved.pop(REF_FIELD, None)
    return resolved


def iter_schema_columns(
    properties: Mapping[str, Any],
    defs: Optional[Mapping[str, Any]] = None,
    parent_path: str = INFERENCE_RESULT_PREFIX,
) -> Iterator[SchemaColumn]:
    """Yield the columns a class schema's ``properties`` produce, in order.

    A group (``type: object``) produces no column of its own, only its leaf
    attributes. A list (``type: array``) produces one column, because the
    writer stores the whole array as a JSON string.
    """
    for prop_name, raw_schema in properties.items():
        if not isinstance(raw_schema, Mapping):
            continue
        prop_schema = _resolve_ref(raw_schema, defs)
        prop_type = prop_schema.get(SCHEMA_TYPE)
        description = prop_schema.get(SCHEMA_DESCRIPTION) or ""
        path = f"{parent_path}.{prop_name.lower()}"

        if prop_type == TYPE_OBJECT:
            yield from iter_schema_columns(
                prop_schema.get(SCHEMA_PROPERTIES) or {}, defs, path
            )
        elif prop_type == TYPE_ARRAY:
            items = prop_schema.get(SCHEMA_ITEMS) or {}
            item_props = items.get(SCHEMA_PROPERTIES) or {}
            yield SchemaColumn(
                path, description, is_list=True, item_names=tuple(item_props)
            )
        else:
            yield SchemaColumn(path, description)


def find_class_schema(
    classes: Optional[Iterable[Any]], class_label: Optional[str]
) -> Optional[Dict[str, Any]]:
    """The class schema whose ``$id`` or document type matches ``class_label``.

    The comparison ignores case, as the section's classification and the
    configuration's class name can differ in case.
    """
    if not class_label:
        return None
    wanted = class_label.lower()
    for class_obj in classes or []:
        if not isinstance(class_obj, dict):
            continue
        class_id = class_obj.get(ID_FIELD) or class_obj.get(X_AWS_IDP_DOCUMENT_TYPE)
        if isinstance(class_id, str) and class_id.lower() == wanted:
            return class_obj
    return None


def to_glue_text(text: Any, limit: int) -> str:
    """Make ``text`` acceptable as a Glue comment or description.

    Glue rejects line breaks in a column comment and caps its length, and a
    description written in YAML often spans lines. Whitespace runs collapse to
    one space and an over-long value is cut at ``limit`` with an ellipsis.
    """
    if not isinstance(text, str):
        return ""
    single_line = re.sub(r"\s+", " ", text).strip()
    if len(single_line) <= limit:
        return single_line
    return single_line[: limit - 1].rstrip() + "…"


def section_column_comments(
    class_schema: Optional[Mapping[str, Any]],
) -> Dict[str, str]:
    """Glue column comments for a class's section table, keyed by lowercased name.

    Covers the writer's standard columns and every attribute the class schema
    describes. An attribute with no description gets no entry, so its column is
    left without a comment rather than given an empty one.
    """
    comments = {
        name: to_glue_text(text, GLUE_COLUMN_COMMENT_MAX)
        for name, text in STANDARD_SECTION_COLUMN_COMMENTS.items()
    }
    if class_schema:
        for column in iter_schema_columns(
            class_schema.get(SCHEMA_PROPERTIES) or {},
            defs=class_schema.get(DEFS_FIELD) or {},
        ):
            text = column.description
            if column.is_list and text:
                text = f"JSON array. {text}"
            comment = to_glue_text(text, GLUE_COLUMN_COMMENT_MAX)
            if comment:
                comments[column.path] = comment
    return comments


def legacy_section_table_description(section_type: str) -> str:
    """The description the writer gave every section table before this module."""
    return f"Document sections table for type: {section_type}"


def section_table_description(
    section_type: str, class_schema: Optional[Mapping[str, Any]]
) -> str:
    """The Glue table description for a class's section table.

    Uses the class's description from configuration when it has one, and the
    legacy generic text otherwise.
    """
    class_description = (
        to_glue_text(class_schema.get(SCHEMA_DESCRIPTION), GLUE_TABLE_DESCRIPTION_MAX)
        if class_schema
        else ""
    )
    if not class_description:
        return legacy_section_table_description(section_type)
    return to_glue_text(
        f"Data extracted by IDP from '{section_type}' document sections. Each row "
        f"is one section, or one record of a section when record_index is set. "
        f"Document class: {class_description}",
        GLUE_TABLE_DESCRIPTION_MAX,
    )
