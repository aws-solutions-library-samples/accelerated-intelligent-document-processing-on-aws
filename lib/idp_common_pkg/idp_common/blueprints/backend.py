# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The two services Blueprint mode runs on, and what is common to both.

Blueprint mode (``use_aws_blueprints: true``) hands OCR, splitting,
classification and extraction to an AWS managed service that runs a project of
blueprints: Amazon Bedrock Data Automation or Amazon Textract Insights, chosen
per configuration profile with ``blueprint_service``. Both services have the
same model, so one sync (``idp_common.blueprints.service.BlueprintService``),
one invocation path and one results parser serve both. What differs is behind a
``BlueprintBackend``:

* ``idp_common.blueprints.bda_backend.BDABlueprintCreator``
* ``idp_common.blueprints.textract_insights.TextractInsightsBlueprintCreator``

This module holds the service-neutral parts: the backend identifiers, which
service a linked project belongs to, the S3 layout of each service's results,
and which project a sync of a profile writes to.

The protocol's method names are Bedrock Data Automation's operation names
(``create_data_automation_project``, ``bulk_update_data_automation_project``),
kept because the sync service and a large body of tests already use them; each
backend implements them with its own service's calls.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, Set, runtime_checkable

logger = logging.getLogger(__name__)

#: The ``blueprint_service`` value for Amazon Bedrock Data Automation.
BACKEND_BDA = "bedrock-data-automation"
#: The ``blueprint_service`` value for Amazon Textract Insights.
BACKEND_TEXTRACT_INSIGHTS = "textract-insights"
BACKENDS = (BACKEND_BDA, BACKEND_TEXTRACT_INSIGHTS)


def backend_for_project_arn(project_arn: Optional[str]) -> str:
    """The service a project ARN belongs to.

    ``arn:<partition>:textract:...:project/...`` is Textract Insights; anything
    else (``arn:<partition>:bedrock:...:data-automation-project/...``) is BDA,
    which is also the answer for no ARN, so existing deployments are unchanged.
    """
    if isinstance(project_arn, str):
        parts = project_arn.split(":")
        if len(parts) > 2 and parts[2] == "textract":
            return BACKEND_TEXTRACT_INSIGHTS
    return BACKEND_BDA


def normalize_backend(value: Any) -> str:
    """``value`` as one of ``BACKENDS``; unset or unknown reads as BDA."""
    if isinstance(value, str):
        v = value.strip().lower().replace("_", "-")
        if v in ("textract-insights", "textract"):
            return BACKEND_TEXTRACT_INSIGHTS
        if v and v not in ("bedrock-data-automation", "bda", "bedrock"):
            # A misspelling would otherwise run on BDA with nothing to say why.
            logger.warning(
                "Unrecognised blueprint service %r; using %s", value, BACKEND_BDA
            )
    return BACKEND_BDA


# --------------------------------------------------------------------- result layout


@dataclass(frozen=True)
class ResultLayout:
    """Where a finished job's results sit under its output prefix."""

    backend: str
    custom_dir: str
    standard_dir: str

    def normalize_segment(self, segment: Any) -> Any:
        """``segment`` from ``job_metadata.json`` with BDA's key names added.

        A BDA segment, or anything that is not a dict, is returned unchanged.
        """
        if not isinstance(segment, dict):
            return segment
        out: Dict[str, Any] = dict(segment)
        for textract_key, bda_key in (
            ("custom_path", "custom_output_path"),
            ("custom_status", "custom_output_status"),
            ("extraction_path", "standard_output_path"),
        ):
            if textract_key in out and bda_key not in out:
                out[bda_key] = out[textract_key]
        return out


BDA_LAYOUT = ResultLayout(BACKEND_BDA, "custom_output", "standard_output")
TEXTRACT_INSIGHTS_LAYOUT = ResultLayout(
    BACKEND_TEXTRACT_INSIGHTS, "custom", "extraction"
)


def layout_for_job_metadata(job_metadata: Any) -> ResultLayout:
    """The layout a ``job_metadata.json`` was written in.

    Read from the segment keys, which are the one place the two services name
    things differently in that file. A job with no segments reads as BDA.
    """
    if isinstance(job_metadata, dict):
        assets = job_metadata.get("output_metadata") or []
        if isinstance(assets, dict):
            assets = list(assets.values())
        for asset in assets if isinstance(assets, list) else []:
            for segment in (asset or {}).get("segment_metadata") or []:
                if not isinstance(segment, dict):
                    continue
                if "extraction_path" in segment or "custom_path" in segment:
                    return TEXTRACT_INSIGHTS_LAYOUT
                if "standard_output_path" in segment or "custom_output_path" in segment:
                    return BDA_LAYOUT
    return BDA_LAYOUT


def layout_for_backend(backend: str) -> ResultLayout:
    return (
        TEXTRACT_INSIGHTS_LAYOUT if backend == BACKEND_TEXTRACT_INSIGHTS else BDA_LAYOUT
    )


def configured_backend(config: Any) -> str:
    """The ``blueprint_service`` a merged configuration selects (BDA when unset)."""
    return normalize_backend(getattr(config, "blueprint_service", None))


def configured_backend_for_version(manager: Any, version: str) -> str:
    """The ``blueprint_service`` of profile ``version``'s head, BDA when unreadable.

    ``manager`` is a ``ConfigurationManager``. Used by the sync entry points to
    pick the service a new project is created on.
    """
    try:
        return configured_backend(manager.get_merged_configuration(version))
    except Exception as e:  # an unreadable profile keeps the historical behaviour
        logger.warning(
            f"Could not read blueprint_service for configuration profile '{version}': {e}. "
            "Using Bedrock Data Automation."
        )
        return BACKEND_BDA


def linked_project_for_sync(
    manager: Any, version: str, direction: str = "idp_to_bda"
) -> tuple:
    """``(project ARN or None, backend)`` for a sync of profile ``version``.

    The linked project is the one recorded on the profile, unless the profile now
    selects the other service and the sync writes to the service
    (``idp_to_bda`` or ``bidirectional``): then ``None``, so the caller creates a
    project on the selected service rather than writing the classes to the old
    one. The old project is left as it is.
    """
    backend = configured_backend_for_version(manager, version)
    arn = manager.get_bda_project_arn(version)
    if (
        arn
        and backend_for_project_arn(arn) != backend
        and direction in ("idp_to_bda", "bidirectional")
    ):
        logger.info(
            f"Profile '{version}' selects blueprint_service={backend} but is linked to "
            f"{arn}; a project on {backend} will be used instead"
        )
        arn = None
    return arn, backend


@runtime_checkable
class BlueprintBackend(Protocol):
    """What ``BlueprintService`` needs from a blueprint service.

    Arguments and return values are dicts in Bedrock Data Automation's shapes
    (``blueprintArn``, ``blueprintVersion``, ``customOutputConfiguration``),
    and schemas are passed in BDA's blueprint dialect; ``to_service_schema``
    gives a schema as the service stores it, and ``from_service_schema`` the
    reverse, so the sync can compare and read back in one dialect.
    """

    backend: str

    def to_service_schema(self, schema: Any) -> Dict[str, Any]: ...

    def from_service_schema(self, schema: Any) -> Dict[str, Any]: ...

    def get_project(self, project_arn: str) -> Dict[str, Any]: ...

    def delete_project(self, project_arn: str) -> None: ...

    def create_data_automation_project(
        self, project_name: str, description: str, blueprint_arn: Optional[str]
    ) -> Optional[Dict[str, Any]]: ...

    def list_blueprints(self, projectArn: str, projectStage: str = "LIVE") -> Any: ...

    def update_project_with_custom_configurations(
        self, projectArn: str, customConfiguration: Any
    ) -> Any: ...

    def bulk_update_data_automation_project(
        self, projectArn: str, blueprints: list
    ) -> Any: ...

    def create_blueprint(
        self, document_type: str, blueprint_name: str, schema: Any = None
    ) -> Dict[str, Any]: ...

    def create_blueprint_version_without_project_update(
        self, blueprint_arn: str
    ) -> Dict[str, Any]: ...

    def update_blueprint(
        self, blueprint_arn: str, stage: Any, schema: Any
    ) -> Dict[str, Any]: ...

    def get_blueprint(self, blueprint_arn: str, stage: Any) -> Dict[str, Any]: ...

    def delete_blueprint(
        self, blueprint_arn: str, blueprint_version: Any = None
    ) -> bool: ...

    def list_all_blueprints_with_prefix(
        self, prefix: str, *, strict: bool = False
    ) -> List[Dict[str, Any]]: ...

    def blueprints_associated_by_projects(
        self, *, except_live_of: Optional[str] = None
    ) -> Set[str]: ...


def create_backend(backend: str, region: Optional[str] = None) -> BlueprintBackend:
    """The ``BlueprintBackend`` for ``backend`` (one of ``BACKENDS``)."""
    if normalize_backend(backend) == BACKEND_TEXTRACT_INSIGHTS:
        from idp_common.blueprints.textract_insights import (
            TextractInsightsBlueprintCreator,
        )

        return TextractInsightsBlueprintCreator(region=region)
    from idp_common.blueprints.bda_backend import BDABlueprintCreator

    return BDABlueprintCreator(region=region)


def service_label(backend: str) -> str:
    """The service's name as a user reads it."""
    return (
        "Amazon Textract Insights"
        if normalize_backend(backend) == BACKEND_TEXTRACT_INSIGHTS
        else "Amazon Bedrock Data Automation"
    )
