# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Amazon Textract Insights as a Blueprint mode service (and its OCR output).

Textract Insights (``StartDocumentInsights`` and the project and blueprint
operations on the ``textract`` client, botocore 1.44.8 and later) has the same
model as Bedrock Data Automation: a project holds a list of blueprints and the
standard-output settings, an asynchronous job splits a packet, matches each
section to a blueprint and writes a ``job_metadata.json`` plus per-segment
results to S3, and completion is announced on EventBridge with a ``detail``
identical to BDA's. What is specific to Textract Insights is here:

* ``to_textract_schema`` / ``from_textract_schema``: the blueprint dialect.
  Textract's is BDA's with ``$defs`` instead of ``definitions``,
  ``description`` instead of ``instruction``, no ``integer`` type, no inline
  objects and no ``format``.
* ``TextractInsightsBlueprintCreator``: the ``BlueprintBackend`` for Textract
  Insights. It speaks BDA-shaped dicts to the sync service and Textract's
  PascalCase API to the service.
* ``start_document_insights`` and ``textract_client``.

The service-neutral parts (backend identifiers, result layouts, which project a
sync writes) are in ``idp_common.blueprints.backend``.
"""

from __future__ import annotations

import json
import logging
import uuid
from copy import deepcopy
from typing import Any, Dict, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from idp_common.blueprints.backend import BACKEND_TEXTRACT_INSIGHTS

logger = logging.getLogger(__name__)

#: The first botocore release whose ``textract`` model has the insights operations.
MIN_BOTOCORE_VERSION = "1.44.8"

#: Textract rejects a field ``description`` longer than this.
TEXTRACT_DESCRIPTION_MAX = 600

# Keys a Textract blueprint accepts on a field node and at the top level. Anything
# else (``format``, ``pattern``, ``minItems`` ...) makes CreateBlueprint reject
# the whole schema with "JSON schema incompatible with Textract Blueprint schema".
_FIELD_KEYS = {
    "type",
    "inferenceType",
    "description",
    "items",
    "properties",
    "$ref",
    "enum",
}
_TOP_KEYS = {"class", "description", "$defs", "properties", "type"}
_TEXTRACT_TYPES = {"string", "number", "boolean", "array", "object"}


#: Textract Insights job statuses that are not yet an outcome. The Blueprint mode
#: completion function (patterns/unified/src/bda_completion_function) keeps its own
#: copy, which a test compares with this one.
NON_TERMINAL_STATUSES = frozenset({"IN_PROGRESS", "STARTED", "CREATED", "QUEUED"})


def textract_client(
    region: Optional[str] = None, max_pool_connections: Optional[int] = None
):
    """A ``textract`` client that has the insights operations, or a clear error.

    ``max_pool_connections`` sizes the connection pool for a caller that shares one
    client across threads; botocore's default is 10.

    An older botocore builds the client fine and then fails on the first call
    with ``AttributeError: 'Textract' object has no attribute
    'start_document_insights'``, which names neither the cause nor the fix.
    """
    # Adaptive retries: the blueprint operations are rate limited tightly
    # (CreateBlueprint answered ProvisionedThroughputExceededException on the sixth
    # call in a second when measured), and the sync creates blueprints in parallel.
    client = boto3.client(
        "textract",
        region_name=region,
        config=Config(
            retries={"mode": "adaptive", "max_attempts": 10},
            **(
                {"max_pool_connections": max_pool_connections}
                if max_pool_connections
                else {}
            ),
        ),
    )
    if not hasattr(client, "start_document_insights"):
        import botocore

        raise RuntimeError(
            f"botocore {botocore.__version__} has no Amazon Textract Insights "
            f"operations; botocore {MIN_BOTOCORE_VERSION} or later is required "
            "for blueprint_service: textract-insights."
        )
    return client


# --------------------------------------------------------------------------- schema


def _clamp_description(text: Any) -> str:
    text = text if isinstance(text, str) else ""
    text = text.strip()
    if not text:
        return "-"
    if len(text) > TEXTRACT_DESCRIPTION_MAX:
        text = text[: TEXTRACT_DESCRIPTION_MAX - 3].rstrip() + "..."
    return text


def _field_to_textract(node: Any) -> Any:
    if not isinstance(node, dict):
        return node
    out: Dict[str, Any] = {}
    instruction = node.get("instruction")
    description = (
        instruction if isinstance(instruction, str) else node.get("description")
    )
    for key, value in node.items():
        if key in ("instruction", "description") or key not in _FIELD_KEYS:
            continue
        if key == "type":
            if isinstance(value, list):
                # The nullable form, ["string", "null"]. The blueprint sync
                # collapses it before this runs; a schema that reaches here
                # another way must not fail on an unhashable type.
                kinds = [k for k in value if k != "null"]
                value = kinds[0] if len(kinds) == 1 else "string"
            out["type"] = "number" if value == "integer" else value
            if out["type"] not in _TEXTRACT_TYPES:
                out["type"] = "string"
        elif key == "$ref" and isinstance(value, str):
            out["$ref"] = value.replace("#/definitions/", "#/$defs/")
        elif key == "items":
            out["items"] = _field_to_textract(value)
        elif key == "properties" and isinstance(value, dict):
            out["properties"] = {k: _field_to_textract(v) for k, v in value.items()}
        else:
            out[key] = deepcopy(value)
    # Every field that carries a description in BDA's dialect (leaves, arrays and
    # $ref properties) keeps one; a definition body ({type: object, properties})
    # has none in either dialect.
    if description is not None or ("inferenceType" in out):
        out["description"] = _clamp_description(description)
    return out


def to_textract_schema(schema: Any) -> Dict[str, Any]:
    """A BDA blueprint schema (``dict`` or JSON text) in Textract's dialect.

    Deterministic, so a blueprint built from an unchanged class compares equal to
    the one stored on the previous sync and is not re-versioned.
    """
    if isinstance(schema, str):
        schema = json.loads(schema)
    if not isinstance(schema, dict):
        raise ValueError("A blueprint schema must be a JSON object")
    out: Dict[str, Any] = {}
    for key in ("class", "description"):
        if key in schema:
            out[key] = schema[key]
    if "description" in out:
        out["description"] = _clamp_description(out["description"])
    defs = schema.get("$defs", schema.get("definitions"))
    if isinstance(defs, dict) and defs:
        out["$defs"] = {k: _field_to_textract(v) for k, v in defs.items()}
    props = schema.get("properties")
    out["properties"] = (
        {k: _field_to_textract(v) for k, v in props.items()}
        if isinstance(props, dict)
        else {}
    )
    out["type"] = "object"
    return {k: v for k, v in out.items() if k in _TOP_KEYS}


def _field_from_textract(node: Any) -> Any:
    if not isinstance(node, dict):
        return node
    out: Dict[str, Any] = {}
    for key, value in node.items():
        if key == "description" and "instruction" not in node:
            out["instruction"] = value
        elif key == "$ref" and isinstance(value, str):
            out["$ref"] = value.replace("#/$defs/", "#/definitions/")
        elif key == "items":
            out["items"] = _field_from_textract(value)
        elif key == "properties" and isinstance(value, dict):
            out["properties"] = {k: _field_from_textract(v) for k, v in value.items()}
        else:
            out[key] = deepcopy(value)
    return out


def from_textract_schema(schema: Any) -> Dict[str, Any]:
    """A Textract blueprint schema in BDA's dialect, for the BDA-to-IDP readers.

    A schema already in BDA's dialect comes back unchanged apart from a copy.
    """
    if isinstance(schema, str):
        schema = json.loads(schema)
    if not isinstance(schema, dict):
        raise ValueError("A blueprint schema must be a JSON object")
    # Already BDA's dialect: it uses `definitions`, or it has no `$defs` and no
    # field anywhere carries Textract's `description` without an `instruction`.
    if "definitions" in schema or (
        "$defs" not in schema and not _has_description_leaf(schema.get("properties"))
    ):
        return deepcopy(schema)
    out: Dict[str, Any] = {
        "$schema": "http://json-schema.org/draft-07/schema#",
    }
    for key in ("class", "description"):
        if key in schema:
            out[key] = schema[key]
    out["type"] = "object"
    defs = schema.get("$defs")
    if isinstance(defs, dict) and defs:
        out["definitions"] = {
            k: {"type": "object", **_field_from_textract(v)} for k, v in defs.items()
        }
    props = schema.get("properties")
    out["properties"] = (
        {k: _field_from_textract(v) for k, v in props.items()}
        if isinstance(props, dict)
        else {}
    )
    return out


def _has_description_leaf(props: Any) -> bool:
    """Whether any field under ``props``, at any depth, is in Textract's dialect
    (a ``description`` and no ``instruction``), including inline nested objects
    and array items."""
    if not isinstance(props, dict):
        return False
    for value in props.values():
        if not isinstance(value, dict):
            continue
        if "description" in value and "instruction" not in value:
            return True
        if _has_description_leaf(value.get("properties")):
            return True
        items = value.get("items")
        if isinstance(items, dict) and (
            ("description" in items and "instruction" not in items)
            or _has_description_leaf(items.get("properties"))
        ):
            return True
    return False


# ------------------------------------------------------------------- project settings


def default_extraction_configuration() -> Dict[str, Any]:
    """The standard output an IDP project asks for.

    The same as the BDA projects IDP creates: page and element granularity with
    Markdown text, which is what Blueprint mode's results step reads to build page
    text, and no bounding boxes on the standard output. Field geometry and
    confidence in the custom output do not depend on these settings. Asking for
    words, lines and bounding boxes as well made each page's standard output
    about 15 times larger (measured on the lending package: 160 KB against
    10 KB for page 1) and the results step three times slower, for data the
    results step does not read.
    """
    return {
        "BoundingBox": {"State": "DISABLED"},
        "Granularity": {"Types": ["PAGE", "ELEMENT"]},
        "OutputFormat": {
            "AdditionalFileFormat": {"State": "DISABLED"},
            "TextFormat": {"Types": ["MARKDOWN"]},
        },
    }


# ---------------------------------------------------------------------- the adapter


class TextractInsightsBlueprintCreator:
    """``BDABlueprintCreator``'s interface over Textract Insights.

    Method names, arguments and return shapes match ``BDABlueprintCreator`` so
    ``BlueprintService`` drives either. Schemas arrive in BDA's dialect and
    are translated with ``to_textract_schema``; schemas read back are returned in
    Textract's dialect, which is what ``to_service_schema`` produces, so the
    service's update check compares like with like.

    Blueprints have no stage in Textract, so ``stage`` arguments are accepted
    and ignored.
    """

    backend = BACKEND_TEXTRACT_INSIGHTS

    def __init__(self, region: Optional[str] = None):
        self.region = region
        self.client = textract_client(region)

    # -- schema dialect ---------------------------------------------------------

    @staticmethod
    def to_service_schema(schema: Any) -> Dict[str, Any]:
        return to_textract_schema(schema)

    @staticmethod
    def from_service_schema(schema: Any) -> Dict[str, Any]:
        return from_textract_schema(schema)

    # -- projects ---------------------------------------------------------------

    def get_project(self, project_arn: str) -> Dict[str, Any]:
        """The project, or ``ClientError`` (``ResourceNotFoundException`` when gone)."""
        return self.client.get_project(ProjectArn=project_arn)

    def create_data_automation_project(
        self, project_name: str, description: str, blueprint_arn: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Create a project; ``{"projectArn": ...}`` or ``None`` on a client error.

        A Textract project may be created with no blueprints, so
        ``blueprint_arn`` is optional and callers need no bootstrap blueprint.
        The splitter is on, as it is on the BDA projects IDP creates.
        """
        kwargs: Dict[str, Any] = {
            "ProjectName": project_name,
            "ProjectDescription": (description or "")[:300],
            "ExtractionConfiguration": default_extraction_configuration(),
            "SplitterConfiguration": {"State": "ENABLED"},
            "ClientRequestToken": uuid.uuid4().hex,
        }
        if blueprint_arn:
            kwargs["CustomConfiguration"] = {
                "Blueprints": [{"BlueprintArn": blueprint_arn}]
            }
        try:
            response = self.client.create_project(**kwargs)
        except ClientError as e:
            logger.error(f"Error creating Textract Insights project: {e}")
            return None
        if str(response.get("Status", "")).upper() == "FAILED":
            logger.error(f"Textract Insights project {project_name} creation FAILED")
            return None
        return {"projectArn": response["ProjectArn"]}

    def delete_project(self, project_arn: str) -> None:
        self.client.delete_project(ProjectArn=project_arn)

    def list_blueprints(self, projectArn: str, projectStage: str = "LIVE"):
        """The project's blueprint list as BDA's ``customOutputConfiguration``.

        ``projectStage`` is accepted for interface parity; Textract projects
        have one stage.
        """
        _ = projectStage
        project = self.client.get_project(ProjectArn=projectArn)
        custom = project.get("CustomConfiguration") or {}
        blueprints = [_to_bda_item(item) for item in custom.get("Blueprints") or []]
        return {"blueprints": blueprints} if custom else None

    def update_project_with_custom_configurations(
        self, projectArn: str, customConfiguration
    ):
        """Replace the project's blueprint list; ``None`` on a client error."""
        items = [
            _to_textract_item(bp)
            for bp in (customConfiguration or {}).get("blueprints") or []
        ]
        try:
            return self.client.update_project(
                ProjectArn=projectArn, CustomConfiguration={"Blueprints": items}
            )
        except ClientError as e:
            logger.error(f"Failed to update Textract Insights project: {e}")
            return None

    def bulk_update_data_automation_project(self, projectArn: str, blueprints: list):
        """Add or update ``blueprints`` in the project's list, keeping the rest."""
        current = (self.list_blueprints(projectArn) or {}).get("blueprints", [])
        merged = {bp.get("blueprintArn"): bp for bp in current}
        for bp in blueprints:
            arn = bp.get("blueprintArn")
            # A blueprint the sync left unchanged arrives with no version. Keep the
            # version the project already pins rather than dropping the pin, which
            # would point the project at the blueprint's mutable draft.
            version = bp.get("blueprintVersion") or (merged.get(arn) or {}).get(
                "blueprintVersion"
            )
            merged[arn] = {"blueprintArn": arn}
            if version:
                merged[arn]["blueprintVersion"] = version
        items = [_to_textract_item(bp) for bp in merged.values()]
        self.client.update_project(
            ProjectArn=projectArn, CustomConfiguration={"Blueprints": items}
        )
        return {"status": "success", "blueprints_count": len(items)}

    def update_data_automation_project(self, projectArn: str, blueprint):
        try:
            self.bulk_update_data_automation_project(projectArn, [blueprint])
        except ClientError as e:
            logger.error(f"Failed to update Textract Insights project: {e}")
            return None
        return {
            k: v
            for k, v in {
                "blueprintArn": blueprint.get("blueprintArn"),
                "blueprintVersion": blueprint.get("blueprintVersion"),
            }.items()
            if v
        }

    # -- blueprints -------------------------------------------------------------

    def create_blueprint(self, document_type, blueprint_name, schema=None):
        _ = document_type  # every Textract blueprint is a document blueprint
        if schema is None:
            raise ValueError("Schema cannot be None. Please provide a valid schema.")
        native = to_textract_schema(schema)
        response = self.client.create_blueprint(
            BlueprintName=blueprint_name,
            Schema=json.dumps(native),
            ClientRequestToken=uuid.uuid4().hex,
        )
        arn = response["BlueprintArn"]
        logger.info(f"Textract Insights blueprint created: {arn}")
        return {
            "status": "success",
            "blueprint": {
                "blueprintArn": arn,
                "blueprintName": blueprint_name,
                "schema": json.dumps(native),
            },
        }

    def create_blueprint_version_without_project_update(self, blueprint_arn):
        response = self.client.create_blueprint_version(BlueprintArn=blueprint_arn)
        return {
            "status": "success",
            "blueprint": {
                "blueprintArn": response["BlueprintArn"],
                "blueprintVersion": response["BlueprintVersion"],
            },
        }

    def create_blueprint_version(self, blueprint_arn, project_arn):
        result = self.create_blueprint_version_without_project_update(blueprint_arn)
        self.update_data_automation_project(project_arn, result["blueprint"])
        return result

    def update_blueprint(self, blueprint_arn, stage, schema):
        _ = stage
        native = to_textract_schema(schema)
        self.client.update_blueprint(
            BlueprintArn=blueprint_arn, Schema=json.dumps(native)
        )
        return {
            "status": "success",
            "blueprint": {"blueprintArn": blueprint_arn, "schema": json.dumps(native)},
        }

    def get_blueprint(self, blueprint_arn, stage=None, version: Optional[str] = None):
        _ = stage
        kwargs: Dict[str, Any] = {"BlueprintArn": blueprint_arn}
        if version:
            kwargs["BlueprintVersion"] = str(version)
        response = self.client.get_blueprint(**kwargs)
        blueprint = {
            "blueprintArn": response["BlueprintArn"],
            "blueprintName": response.get("BlueprintName"),
            "schema": response.get("Schema"),
        }
        if response.get("BlueprintVersion"):
            blueprint["blueprintVersion"] = response["BlueprintVersion"]
        return {"status": "success", "blueprint": blueprint}

    def delete_blueprint(self, blueprint_arn, blueprint_version=None):
        """Delete every version, then the blueprint itself. ``True`` on success.

        Textract refuses to delete a blueprint while a version exists, as BDA
        does, so the versions go first. ``blueprint_version`` is the latest
        version number when known; otherwise only the base is attempted.
        """
        if blueprint_version:
            try:
                latest = int(blueprint_version)
            except (TypeError, ValueError):
                latest = 0
            for version in range(1, latest + 1):
                try:
                    self.client.delete_blueprint(
                        BlueprintArn=blueprint_arn, BlueprintVersion=str(version)
                    )
                except ClientError as e:
                    logger.warning(
                        f"Failed to delete version {version} of {blueprint_arn}: {e}"
                    )
        try:
            self.client.delete_blueprint(BlueprintArn=blueprint_arn)
            return True
        except ClientError as e:
            logger.error(f"Failed to delete blueprint {blueprint_arn}: {e}")
            return False

    def blueprints_associated_by_projects(
        self, *, except_live_of: Optional[str] = None
    ) -> set:
        """Every blueprint ARN a project in the account pins, leaving out
        ``except_live_of`` (a Textract Insights project has one stage).

        Raises when the projects cannot be listed or one cannot be read. A
        project that is gone between the listing and the read pins nothing.
        """
        summaries: List[Dict[str, Any]] = []
        token = None
        while True:
            kwargs: Dict[str, Any] = {"MaxResults": 100}
            if token:
                kwargs["NextToken"] = token
            page = self.client.list_projects(**kwargs)
            summaries.extend(page.get("Projects") or [])
            token = page.get("NextToken")
            if not token:
                break
        pinned: set = set()
        for summary in summaries:
            arn = summary.get("ProjectArn")
            if not arn or arn == except_live_of:
                continue
            try:
                project = self.client.get_project(ProjectArn=arn)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") == (
                    "ResourceNotFoundException"
                ):
                    continue
                raise
            custom = project.get("CustomConfiguration") or {}
            for item in custom.get("Blueprints") or []:
                if item.get("BlueprintArn"):
                    pinned.add(item["BlueprintArn"])
        return pinned

    def list_all_blueprints_with_prefix(
        self, prefix: str, *, strict: bool = False
    ) -> List[Dict[str, Any]]:
        """The account's own blueprints whose name starts with ``prefix``.

        ``strict`` raises a failed listing instead of answering an empty list.
        """
        found: List[Dict[str, Any]] = []
        token = None
        try:
            while True:
                kwargs: Dict[str, Any] = {"ResourceOwner": "ACCOUNT", "MaxResults": 100}
                if token:
                    kwargs["NextToken"] = token
                page = self.client.list_blueprints(**kwargs)
                for bp in page.get("Blueprints", []):
                    name = bp.get("BlueprintName") or ""
                    if name.startswith(prefix):
                        found.append(
                            {
                                "blueprintArn": bp["BlueprintArn"],
                                "blueprintName": name,
                                "blueprintVersion": bp.get("BlueprintVersion"),
                            }
                        )
                token = page.get("NextToken")
                if not token:
                    break
        except ClientError as e:
            logger.error(f"Error listing blueprints with prefix '{prefix}': {e}")
            if strict:
                raise
        return found


def _to_bda_item(item: Dict[str, Any]) -> Dict[str, Any]:
    out = {"blueprintArn": item.get("BlueprintArn")}
    if item.get("BlueprintVersion"):
        out["blueprintVersion"] = item["BlueprintVersion"]
    return out


def _to_textract_item(item: Dict[str, Any]) -> Dict[str, Any]:
    out = {"BlueprintArn": item.get("blueprintArn")}
    if item.get("blueprintVersion"):
        out["BlueprintVersion"] = str(item["blueprintVersion"])
    return out


# ---------------------------------------------------------------------- invocation


def start_document_insights(
    project_arn: str,
    input_s3_uri: str,
    output_s3_uri: str,
    client=None,
) -> Dict[str, Any]:
    """Start a job on ``project_arn`` with EventBridge notification on.

    Returns ``{"jobArn": ..., "invocationArn": ...}``; ``invocationArn`` is the
    same value under the key BDA's response uses, for callers that log it.
    ``output_s3_uri`` has any trailing ``/`` removed, because Textract appends
    ``/<job id>`` itself and a trailing slash leaves ``//`` in every key.
    """
    client = client or textract_client()
    response = client.start_document_insights(
        ProjectArn=project_arn,
        InputConfiguration={"S3Uri": input_s3_uri},
        OutputConfiguration={"S3Uri": output_s3_uri.rstrip("/")},
        NotificationConfiguration={"EventBridgeConfiguration": {"State": "ENABLED"}},
    )
    job_arn = response["JobArn"]
    return {"jobArn": job_arn, "invocationArn": job_arn}
