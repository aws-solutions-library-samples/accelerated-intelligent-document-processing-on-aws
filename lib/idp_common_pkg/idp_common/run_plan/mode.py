# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The processing mode a document runs in: Pipeline mode or Blueprint mode.

``use_aws_blueprints`` in the document's configuration selects the mode, read at
the revision the document is pinned to. A profile that selects Blueprint mode but
has no blueprint project linked (a Bedrock Data Automation or a Textract Insights
project; both are stored in the same attribute) runs in Pipeline mode instead, and
fails at its first Pipeline step when it has no Pipeline classification prompt to
run with (:func:`blueprint_fallback_error`).
The mode value is still ``"bda"``, because it is a wire value other components read. The queue processor uses the answer to
route the run and to map the run plan's start step; reprocess eligibility uses it
to say which start steps exist for a document.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, List, Literal, Optional

from idp_common.models import ProcessingIssue

logger = logging.getLogger(__name__)

PIPELINE = "pipeline"
BDA = "bda"

#: The ``ProcessingIssue`` code recorded on a document whose profile selects BDA
#: mode and has no BDA project linked, so the run took Pipeline mode instead.
ISSUE_BDA_PROJECT_NOT_LINKED = "routing_bda_project_not_linked"


@dataclass(frozen=True)
class ProcessingMode:
    """The mode a run takes, and what it was decided from."""

    mode: Literal["pipeline", "bda"]
    bda_project_arn: Optional[str]
    #: The configuration at the pinned revision, or ``None`` when it could not
    #: be read.
    config: Any
    #: ``use_aws_blueprints`` was true but no blueprint project is linked to the
    #: profile, so the run takes Pipeline mode.
    fell_back: bool


def routing_configuration(
    manager: Any, config_version: str, config_revision: Optional[int]
) -> Any:
    """The configuration ``use_aws_blueprints`` routing is read from.

    The document's pinned revision when it has one, so that a save made while
    the document was queued cannot send it down a branch its own configuration
    does not select (#1619). With no pin, the profile head, as before revisions
    existed.

    A pinned read that fails falls back to the profile head, with a WARNING
    naming the revision, rather than to pipeline mode. The head is what routed
    every document before this read was pinned, so the fallback is never worse
    than that; defaulting to pipeline would send every BDA document on the
    stack down the wrong branch whenever the revision cannot be read, which is
    what an unreadable bucket did when this read was first pinned. The steps
    after routing load the pinned revision themselves and fail the document if
    it is gone, so a revision that is really unavailable is still reported.
    A head read that fails as well raises, into the handling every head-read
    failure has always had.
    """
    if config_revision is None:
        return manager.get_merged_configuration(config_version)
    try:
        return manager.get_merged_configuration(
            config_version, revision=config_revision
        )
    except Exception as e:
        logger.warning(
            f"Could not read revision r{config_revision} of configuration profile "
            f"'{config_version}' for routing: {e}. Routing from the profile head.",
            exc_info=True,
        )
        return manager.get_merged_configuration(config_version)


def runs_in_blueprint_mode(config: Any, bda_project_arn: Optional[str]) -> bool:
    """Whether a profile's documents run in Blueprint mode.

    ``use_aws_blueprints`` selects it, and a blueprint project must be linked to
    the profile: without one its documents run in Pipeline mode. The run
    (:func:`resolve_processing_mode`) and the save check of a routing rule's
    ``run_from`` action both decide the mode this way.
    """
    selects = bool(getattr(config, "use_aws_blueprints", False)) if config else False
    return selects and bool(bda_project_arn)


def resolve_processing_mode(
    manager: Any, version: str, revision: Optional[int]
) -> ProcessingMode:
    """The mode for a document pinned to ``version`` at ``revision``.

    Never raises: a configuration that cannot be read gives Pipeline mode with no
    configuration, and a WARNING. ``manager`` is a ``ConfigurationManager``.
    """
    try:
        # Read use_aws_blueprints from the full config (properly decompresses gzip
        # storage), at the revision the document is pinned to, so routing
        # agrees with every later step (#1619).
        config = routing_configuration(manager, version, revision)
        use_bda = getattr(config, "use_aws_blueprints", False) if config else False
        if not use_bda:
            logger.info(
                f"Config version '{version}': use_aws_blueprints=False, using pipeline mode"
            )
            return ProcessingMode(PIPELINE, None, config, False)

        # The per-version BDA project ARN is top-level metadata on the profile.
        bda_project_arn = manager.get_bda_project_arn(version)
        if runs_in_blueprint_mode(config, bda_project_arn):
            logger.info(
                f"Config version '{version}': use_aws_blueprints=True, "
                f"bda_project_arn={bda_project_arn}"
            )
            return ProcessingMode(BDA, bda_project_arn, config, False)

        # No BDA project linked — fall back to pipeline to avoid errors
        logger.warning(
            f"Config version '{version}' has use_aws_blueprints=True but no BDA project ARN "
            f"linked. Falling back to pipeline mode. Please sync the config "
            f"version to a BDA project."
        )
        return ProcessingMode(PIPELINE, None, config, True)
    except Exception as e:
        logger.warning(
            f"Could not read config from ConfigurationManager: {e}. "
            f"Defaulting to pipeline mode.",
            exc_info=True,
        )
        return ProcessingMode(PIPELINE, None, None, False)


def bda_fallback_issue(version: str) -> ProcessingIssue:
    """The document-level warning for a run that fell back to Pipeline mode.

    Recorded when the profile ``version`` sets ``use_aws_blueprints: true`` and no
    blueprint project is linked to it. The run still completes, through Pipeline mode, so without
    this nothing on the document says it was not processed the way its
    configuration asks. The code is ``ISSUE_BDA_PROJECT_NOT_LINKED``.
    """
    return ProcessingIssue(
        stage="routing",
        severity="warning",
        code=ISSUE_BDA_PROJECT_NOT_LINKED,
        message=(
            f"The configuration profile '{version}' selects Blueprint mode, but no "
            "blueprint project is linked to it, so this document was processed in "
            "Pipeline mode. Sync the profile's blueprints (Sync blueprints on the "
            "Configuration page, or idp-cli config-sync-blueprints) and reprocess "
            "the document to process it in Blueprint mode."
        ),
        details={"config_version": version},
    )


class BlueprintProjectNotLinkedError(ValueError):
    """A Blueprint-mode document that fell back to Pipeline mode cannot be classified.

    Raised by the first Pipeline-mode step that needs a classification prompt the
    configuration does not have, in place of the classification step's generic
    missing-prompt error, so the reason the document failed names its cause.
    """


#: Spelled the way the profile and the docs spell each service.
_BLUEPRINT_SERVICE_NAMES = {
    "bedrock-data-automation": "Bedrock Data Automation",
    "textract-insights": "Amazon Textract Insights",
}


def _pipeline_can_classify(config: Any) -> bool:
    """Whether Pipeline-mode classification has the prompts it needs.

    Mirrors ``ClassificationService._stage_prompt``: every classification prompt
    falls back to the shipped one when empty, except the combined call's page
    prompts, which have no fallback. A Blueprint-mode profile is merged with
    defaults that carry no classification block, so unless the profile itself
    holds Pipeline prompts, a combined page-granularity reader has none.
    ``test_blueprint_fallback.py`` holds this equal to the service's own answer.
    """
    cls = getattr(config, "classification", None)
    if cls is None:
        return False
    if getattr(cls, "strategy", "combined") == "split_then_classify":
        return True
    combined = cls.combined
    if combined.granularity == "packet":
        return True
    return bool(combined.page.system_prompt) and bool(combined.page.task_prompt)


def blueprint_fallback_error(
    config: Any, version: Optional[str]
) -> Optional[BlueprintProjectNotLinkedError]:
    """The error to fail a fallen-back Blueprint-mode document with, or ``None``.

    Call it from a Pipeline-mode step. A configuration that sets
    ``use_aws_blueprints`` reaches one only by falling back (no blueprint project
    linked, see :func:`resolve_processing_mode`); when it also has no Pipeline
    classification prompt the fallback cannot succeed, and the document should
    fail with the profile, the service and the remedy (#2891). A profile that does
    carry Pipeline prompts keeps falling back and completes, with the
    ``routing_bda_project_not_linked`` warning on the document.
    """
    if config is None or getattr(config, "use_aws_blueprints", False) is not True:
        return None
    if _pipeline_can_classify(config):
        return None
    service = getattr(config, "blueprint_service", None) or "bedrock-data-automation"
    service_name = _BLUEPRINT_SERVICE_NAMES.get(service, service)
    profile = version or "default"
    return BlueprintProjectNotLinkedError(
        f"The configuration profile '{profile}' selects Blueprint mode on "
        f"{service_name} (blueprint_service: {service}), but no blueprint project is "
        "linked to it on this stack, and it has no Pipeline-mode classification "
        "prompt to fall back to. Sync the profile's blueprints (Sync blueprints on "
        "the Configuration page, or idp-cli config-sync-blueprints) and reprocess "
        "the document."
    )


def record_mode_issue(
    issues: List[ProcessingIssue], mode: ProcessingMode, version: str
) -> List[ProcessingIssue]:
    """``issues`` with the BDA fallback warning set to match ``mode``.

    Any earlier copy is dropped first, so a resubmitted document carries the
    warning only when this run fell back too, and never twice; every other issue
    is kept in order.
    """
    kept = [i for i in issues if i.code != ISSUE_BDA_PROJECT_NOT_LINKED]
    if mode.fell_back:
        kept.append(bda_fallback_issue(version))
    return kept
