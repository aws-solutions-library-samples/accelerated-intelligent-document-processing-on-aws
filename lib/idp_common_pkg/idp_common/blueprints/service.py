# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# `reportArgumentType` is off repo-wide (about 416 findings across the tree, its own
# change with its own ratchet). It is on for this file, which has none: the
# `Optional[str]` project ARN that used to reach nine `str` parameters from here is
# read through `_project_arn`.
#
# ⚠️ This catches a new site only where the *callee* is annotated. Reverting one of
# the `list_blueprints(self._project_arn, "LIVE")` calls to the raw attribute produces
# **zero** diagnostics, because `BDABlueprintCreator.list_blueprints` carries no
# annotations at all — the third hiding mechanism, alongside this rule being off and
# the attribute being Optional. So this half is not sufficient on its own: what
# catches that case is `_project_arn` raising at runtime, which the tests in
# `TestProjectArnIsRequiredWhereItIsUsed` assert per method. The two halves overlap
# deliberately; neither covers the other's blind spot.
#
# This is the inverse of an exemption — a rule enabled locally, not disabled — so it
# is not registered in scripts/tests/gate_exemptions.json. What it needs is to stay at
# zero, which `make typecheck` enforces, and to stay *present*, which
# `test_the_reportargumenttype_pragma_is_still_here` enforces: deleting this line
# leaves every gate green while silently withdrawing the protection.
# pyright: reportArgumentType=error
import contextvars
import json
import logging
import os
import threading
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from botocore.exceptions import ClientError
from deepdiff import DeepDiff

from idp_common.blueprints.backend import (
    BACKEND_BDA,
    BACKEND_TEXTRACT_INSIGHTS,
    backend_for_project_arn,
    normalize_backend,
    service_label,
)
from idp_common.blueprints.bda_backend import BDABlueprintCreator
from idp_common.blueprints.blueprint_class import (
    BDA_CLASS_MAX_LENGTH,
    BDA_TEXT_CHARS,
    from_blueprint_class,
    to_blueprint_class,
)
from idp_common.blueprints.textract_insights import TextractInsightsBlueprintCreator
from idp_common.config.class_names import sanitize_class_name
from idp_common.config.configuration_manager import ConfigurationManager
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

logger = logging.getLogger(__name__)

#: The ``BlueprintBackend`` implementations, for the dialect checks below.
_BACKEND_CLASSES = (BDABlueprintCreator, TextractInsightsBlueprintCreator)

# The characters CreateBlueprint takes in a blueprint's text values; defined,
# with its measurements, in blueprint_class because the blueprint ``class``
# takes the same set.
_BDA_TEXT_CHARS = BDA_TEXT_CHARS

# Replacements that keep the meaning of a character outside _BDA_TEXT_CHARS.
# Anything not listed here is reduced through NFKD (which turns "ý" into "y" and
# a full-width letter into its ASCII form); whatever is still outside the set
# after that is removed, and the removal is recorded as a per-class warning.
_BDA_TEXT_REPLACEMENTS = {
    **dict.fromkeys("‐‑‒–—―−﹘﹣", "-"),
    **dict.fromkeys("‘‚‛′`", "'"),
    **dict.fromkeys("„‟″«»", '"'),
    # No-break, en/em/thin/hair and other fixed-width spaces, and the
    # ideographic space.
    **dict.fromkeys(
        "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
        "\u2008\u2009\u200a\u202f\u205f\u3000",
        " ",
    ),
    # Soft hyphen, zero-width non-joiner, joiner, word joiner, BOM.
    **dict.fromkeys("\u00ad\u200c\u200d\u2060\ufeff", ""),
    **dict.fromkeys("•‣⁃∙◦·", "-"),
    "…": "...",
    "×": "x",
    "÷": "/",
    "⁄": "/",
    "→": "->",
    "←": "<-",
    "↔": "<->",
    "⇒": "=>",
    "{": "(",
    "}": ")",
}


# Item types of an array CreateBlueprint was measured to accept inside a
# definition (see BlueprintService._is_primitive_array). ``integer`` is listed
# because it reaches BDA as ``number`` (see _convert_integer_types).
_PRIMITIVE_ARRAY_ITEM_TYPES = ("string", "number", "integer")

# CreateBlueprint rejects ``"type": "integer"`` wherever it appears — a leaf, an
# array's items, a member of a definition — and accepts ``number`` in each of
# those places (measured; catalog blueprints use only string, number and
# boolean). An integer is therefore sent as a number, and this note is added to
# its instruction so the whole-number meaning is not lost.
_WHOLE_NUMBER_HINT = "(a whole number)"
_WHOLE_NUMBERS_HINT = "(whole numbers)"


# The warning ``type`` of a class that was not sent to BDA at all, because its
# blueprint would have had no properties (see _skip_if_nothing_to_send).
EMPTY_BLUEPRINT_WARNING = "empty_blueprint"

#: The tracking-row attribute (``BdaProject#<version>``,
#: ``TextractInsightsProject#<version>``) recording the blueprints a replace-mode
#: sync removed from that project but could not delete. It is what ties such a
#: blueprint to this stack once no project associates it any more.
ORPHANED_BLUEPRINTS_ATTRIBUTE = "OrphanedBlueprintArns"

#: An AWS-managed (public) blueprint's ARN carries this; one is never deleted.
AWS_MANAGED_BLUEPRINT_MARKER = ":aws:blueprint/"


def collapse_nullable_types(node: Any) -> None:
    """Replace every list-valued ``type`` with a single type, in place.

    ``["string", "null"]`` becomes ``"string"``: a blueprint field is always
    nullable, because a value that is not on the page comes back empty, so the
    ``null`` member adds nothing a blueprint can express. A list with more than
    one non-null type has no blueprint equivalent and becomes ``"string"``,
    which holds any of them as text; a list of only ``"null"`` does too.
    """
    if isinstance(node, dict):
        value = node.get("type")
        if isinstance(value, list):
            kinds = [k for k in value if k != "null"]
            node["type"] = kinds[0] if len(kinds) == 1 else "string"
        for child in node.values():
            collapse_nullable_types(child)
    elif isinstance(node, list):
        for child in node:
            collapse_nullable_types(child)


def classes_not_sent(statuses: object) -> list:
    """The classes a sync's status list reports as not sent to BDA.

    Such a class's entry is a ``success`` — nothing went wrong, and there is
    nothing to retry — but no blueprint exists for it, so a caller counting
    synced classes should count it apart. Recognised by its
    ``EMPTY_BLUEPRINT_WARNING`` warning.
    """
    if not isinstance(statuses, list):
        return []
    return [
        entry.get("class")
        for entry in statuses
        if isinstance(entry, dict)
        and entry.get("status") == "success"
        and any(
            isinstance(w, dict) and w.get("type") == EMPTY_BLUEPRINT_WARNING
            for w in entry.get("warnings") or []
        )
    ]


def missing_profile_refusal(
    config_manager: Any, version: Optional[str], direction: str
) -> Optional[str]:
    """Why a blueprint operation on profile ``version`` must not run, or None.

    Every blueprint operation reads the profile's classes, and
    ``get_configuration`` answers ``None`` for a profile that does not exist,
    which the callers used to reduce to an empty class list. An empty class list
    from a profile that exists is a real instruction: keep nothing. From a profile
    that does not exist it means "could not find out", and the two have opposite
    safe actions. The orphaned-blueprint cleanup took the second for the first and
    deleted every blueprint the stack owns; a sync created a project and a profile
    record for a name no profile has, and in replace mode from the service wrote an
    empty class list into it.

    ``version`` falsy is refused too: ``get_configuration`` reads the bare
    ``Config`` key for it, a record that describes no profile.

    Reads only. Raises what ``get_configuration`` raises, which every caller
    treats as a failed operation, so a profile whose existence cannot be read is
    not operated on either.
    """
    if version and (
        config_manager.get_configuration(config_type="Config", version=version)
        is not None
    ):
        return None
    return missing_profile_message(version, direction)


def missing_profile_message(version: Optional[str], direction: str) -> str:
    """The refusal :func:`missing_profile_refusal` gives, for a caller that has
    already read the profile and found it absent."""
    cleanup = direction == "cleanup_orphaned"
    if not version:
        return (
            "Orphaned-blueprint cleanup needs a configuration profile: its classes "
            "are what decide which blueprints are kept, and none was named. Running "
            "without one would treat every blueprint the stack owns as an orphan "
            "and delete it. No blueprint was deleted."
            if cleanup
            else "Blueprint sync needs a configuration profile, and none was named."
        )
    if cleanup:
        return (
            f"Configuration profile '{version}' does not exist on this stack, so "
            "the orphaned-blueprint cleanup cannot tell which blueprints to keep "
            "— it would treat every blueprint the stack owns as an orphan and "
            "delete it, including the ones belonging to profiles that do exist. "
            "No blueprint was deleted."
        )
    return (
        f"Configuration profile '{version}' does not exist on this stack, so "
        "there are no document classes to sync with a blueprint project. "
        "Nothing was created or changed."
    )


def _has_visible_text(text: str) -> bool:
    """False for text that is empty, whitespace, or zero-width spaces only."""
    return bool(text.replace("\u200b", "").strip())


@dataclass
class _DropRecording:
    """One class's collection of properties the transform dropped.

    Created by ``BlueprintService._recording_drops_for`` and reachable only from
    the thread that entered it, which is what makes the ``class_name`` label
    trustworthy: the transform is a deep call tree and the recorder sits at the
    bottom of it, so the label has to be ambient rather than passed, but an ambient
    value on the *instance* is shared by every sync worker thread.
    """

    class_name: Optional[str]
    drops: list = field(default_factory=list)
    # False for a trial conversion whose drops may be discarded
    # (``_skip_if_nothing_to_send``), so they are not also appended to the
    # instance's ``_skipped_properties`` unless the trial's result is used.
    mirrored: bool = True


# The recording in force for the calling thread, or None when the transform is being
# run outside any per-class recording (``BlueprintOptimizer``, and direct calls to the
# transform helpers). A ContextVar rather than an instance attribute because a new
# thread starts with an empty context, so a worker running ``_process_single_class``
# cannot see — or overwrite — the label a sibling worker is using. A
# ``threading.local()`` would isolate the threads too but not the tasks: an executor
# reuses its threads, so the second class a worker picked up would inherit the first
# one's drops. Resetting the token on exit is what bounds a recording to one
# invocation. Issue #1193.
_drop_recording: contextvars.ContextVar[Optional[_DropRecording]] = (
    contextvars.ContextVar("idp_bda_drop_recording", default=None)
)


class BlueprintService:
    """Syncs a configuration profile's document classes to a blueprint service.

    Drives a ``BlueprintBackend`` (``idp_common.blueprints.backend``): Amazon
    Bedrock Data Automation or Amazon Textract Insights, chosen by ``backend``
    or read from the project ARN. ``BdaBlueprintService`` is the name this class
    had before Blueprint mode served two services, and remains an alias.
    """

    def __init__(
        self,
        dataAutomationProjectArn: Optional[str] = None,
        region: Optional[str] = None,
        backend: Optional[str] = None,
        stack_name: Optional[str] = None,
        configuration_table_name: Optional[str] = None,
        configuration_bucket: Optional[str] = None,
    ):
        """
        Args:
            dataAutomationProjectArn: The project to sync, when known.
            region: See ``BDABlueprintCreator``.
            backend: ``bedrock-data-automation`` or ``textract-insights``
                (``blueprint_service`` in the configuration). When omitted it is read
                from ``dataAutomationProjectArn``, and with neither it is BDA,
                so every existing caller is unchanged.
            stack_name: The stack whose name starts every project and blueprint
                name this service creates or recognises. When omitted it is read
                from ``STACK_NAME``, which every Lambda in the stack has. A caller
                serving several stacks in one process (the SDK) passes it, because
                a process-wide variable would carry one stack's name into the next
                stack's call.
            configuration_table_name: The configuration table this service reads
                and writes, both through its ``ConfigurationManager`` and directly
                (the ``BdaProject#`` records). When omitted it is
                ``CONFIGURATION_TABLE_NAME`` as ``idp_common.deployment_env.getenv``
                reads it. Captured here, once, because the per-class sync runs on
                worker threads, which do not inherit a caller's scope.
            configuration_bucket: The configuration bucket for the revisions the
                manager cuts, on the same terms.
        """
        from idp_common import deployment_env

        # The Region a caller's deployment scope binds when none is passed (the
        # SDK binds one per call); outside a scope ``None``, boto3's own answer.
        region = region or deployment_env.bound_region()
        self.dataAutomationProjectArn = dataAutomationProjectArn
        self.region = region
        self.backend = (
            normalize_backend(backend)
            if backend
            else backend_for_project_arn(dataAutomationProjectArn)
        )
        self.blueprint_creator = (
            TextractInsightsBlueprintCreator(region=region)
            if self.backend == BACKEND_TEXTRACT_INSIGHTS
            else BDABlueprintCreator(region=region)
        )
        self.blueprint_name_prefix = stack_name or os.environ.get("STACK_NAME", "")
        # This service WRITES the BDA-derived document classes back to the
        # configuration table, so the region matters as much here as on the read:
        # `idp-cli config-sync-blueprints --region eu-west-1` resolved the table name in
        # eu-west-1 and used to write the classes to the ambient region.
        self.configuration_table_name = (
            configuration_table_name
            or deployment_env.getenv("CONFIGURATION_TABLE_NAME")
            or None
        )
        self.config_manager = ConfigurationManager(
            table_name=self.configuration_table_name,
            region=region,
            bucket=configuration_bucket,
        )
        self.max_workers = int(os.environ.get("BDA_SYNC_MAX_WORKERS", "5"))
        # Every property the transform has dropped on this instance, in the order it
        # was dropped, for diagnostics. What a caller is *reported* comes from the
        # per-class recording instead (`_recording_drops_for`), so nothing reads this
        # list to decide what a class's warnings are — a read filtered by class name
        # is what turned a mislabelled drop into a missing one. Issue #1193.
        self._skipped_properties = []
        # Blueprints the most recent replace-mode sync removed from the BDA project
        # but could not then delete, so they are orphaned in the account: invisible
        # to every project-scoped read, still counting against blueprint limits and
        # still matchable by name prefix. Set by
        # `create_blueprints_from_custom_configuration`, which resets it at the start
        # of every sync, and read by its callers afterwards.
        #
        # A separate channel rather than an entry in the per-class status list that
        # sync returns, because callers *count* that list into "classes synced" and
        # "classes failed" — an entry for something that is not a class would corrupt
        # both, and every class really did sync. Issue #1194.
        self.orphaned_blueprint_arns: list = []

        return

    @property
    def is_textract_insights(self) -> bool:
        return getattr(self, "backend", BACKEND_BDA) == BACKEND_TEXTRACT_INSIGHTS

    @property
    def _service_label(self) -> str:
        return service_label(getattr(self, "backend", BACKEND_BDA))

    def _tracking_prefix(self) -> str:
        """The ConfigurationTable key prefix recording the projects this
        deployment created, one per backend, so a profile switched between the
        two services never reuses the other service's project."""
        return (
            "TextractInsightsProject#" if self.is_textract_insights else "BdaProject#"
        )

    def _to_service_schema(self, schema: dict) -> dict:
        """``schema`` (BDA's dialect) as the service stores it."""
        # A concrete-class check, not the runtime-checkable protocol: a test's
        # MagicMock satisfies any protocol and would hand back a mock schema.
        if isinstance(self.blueprint_creator, _BACKEND_CLASSES):
            return self.blueprint_creator.to_service_schema(schema)
        return schema

    def _from_service_schema(self, schema: dict) -> dict:
        """A stored schema in BDA's dialect, which the readers below expect."""
        if isinstance(self.blueprint_creator, _BACKEND_CLASSES):
            return self.blueprint_creator.from_service_schema(schema)
        return schema

    def _get_project(self, project_arn: str) -> None:
        """Raise ``ClientError`` unless ``project_arn`` exists on this service."""
        self.blueprint_creator.get_project(project_arn)

    @property
    def _project_arn(self) -> str:
        """The project ARN this service operates on, guaranteed to be a string.

        The attribute is ``Optional[str]`` because the service is legitimately
        constructed without one — the caller may be about to create the project,
        or may only want the schema transforms, which touch no project at all.
        Every method that *does* need the ARN reads it from here rather than from
        the attribute, so the narrowing is done once and is real at runtime.

        Nine call sites used to pass the attribute straight into a parameter
        declared ``str``: ``bulk_update_data_automation_project``,
        ``update_project_with_custom_configurations`` and
        ``_retrieve_all_blueprints``. A ``None`` reaching any of them produces
        either a botocore ``ParamValidationError`` or a ``TypeError`` several
        frames away, naming neither this class nor the missing ARN. One of the
        nine already carried a guard for the consequence, which is what marked the
        rest as oversights rather than a convention.

        Raises:
            RuntimeError: if no project ARN was given at construction and none has
                been assigned since.
        """
        if not self.dataAutomationProjectArn:
            raise RuntimeError(
                "This BlueprintService has no BDA project ARN, so it cannot "
                "read or write a project's blueprints. Construct it with "
                "dataAutomationProjectArn=…, or call "
                "get_or_create_project_for_version() and assign the result."
            )
        return self.dataAutomationProjectArn

    def _sanitize_project_name(self, name: str) -> str:
        """Sanitize a string for use in BDA project names.

        BDA project names must be alphanumeric with hyphens only.
        """
        import re

        # Replace non-alphanumeric chars (except hyphens) with hyphens
        sanitized = re.sub(r"[^a-zA-Z0-9-]", "-", name)
        # Collapse multiple hyphens
        sanitized = re.sub(r"-+", "-", sanitized)
        # Trim to reasonable length (BDA limit)
        return sanitized[:128].strip("-")

    @staticmethod
    def _sanitize_class_name(name: str) -> str:
        """Sanitize a document class id for use inside a BDA blueprint name.

        ``CreateBlueprint`` requires ``blueprintName`` to match
        ``[a-zA-Z0-9-_]+``, but a class id is user- or LLM-authored and may
        contain spaces or punctuation (Discovery has been observed emitting
        ``Task cards``), which fails the API call for every affected class.

        Deliberately not ``_sanitize_project_name``: that one maps ``_`` to
        ``-``, while BDA permits underscores in a blueprint name. A class id
        that BDA already accepts must render byte-identically here, otherwise
        ``_blueprint_lookup`` would stop recognizing the blueprint it created
        for e.g. ``Bank_Statement`` and orphan cleanup would delete it as
        unexpected. Only ids that could never have produced a blueprint change.
        """
        return sanitize_class_name(name)

    def get_or_create_project_for_version(self, version_name: str) -> str:
        """Get or create a BDA project for a specific config version.

        Each config version gets its own BDA project to enable isolated
        blueprint configurations. Project ARNs are stored in DynamoDB
        (ConfigurationTable) with key 'BdaProject#{version_name}'.

        Args:
            version_name: Config version name (e.g., 'default', 'v1', 'production')

        Returns:
            BDA project ARN for this version — always a string. Callers pass this
            straight into BDA APIs that require one, so every failure here raises
            rather than returning ``None``: there is no degraded mode in which a
            caller can proceed without a project. ``_retrieve_all_blueprints``
            would return ``None`` for an absent ARN and the caller would fail two
            frames later on an unrelated ``TypeError``.

        Raises:
            RuntimeError: if the configuration table is not configured, or if the
                project can be neither found nor created.
            ClientError: if the recorded project can be neither confirmed to exist
                nor confirmed to be gone — a throttle or an AccessDenied on
                ``GetDataAutomationProject``. Creating a second project on an
                inconclusive answer orphans the first one's blueprints, so this
                raises rather than falling through to creation. Only
                ``ResourceNotFoundException`` means "create a replacement".
        """
        import boto3

        table_name = self.configuration_table_name
        if not table_name:
            # Reaching this means the object was built without the table this
            # method reads, which `__init__` already refuses: it constructs a
            # `ConfigurationManager`, and that raises `ValueError` when
            # CONFIGURATION_TABLE_NAME is unset and no table name is passed. So
            # this is a guard on an invariant established at construction, kept
            # because it is the one path that could otherwise hand a caller a
            # `None` ARN.
            raise RuntimeError(
                "CONFIGURATION_TABLE_NAME is not set, so the BDA project for "
                f"version '{version_name}' can be neither looked up nor recorded."
            )

        # self.region, not boto3's default. This reads the ConfigurationTable
        # DIRECTLY rather than through ConfigurationManager, so it needs the region
        # threaded for the same reason: the table name is not region-qualified, and
        # `idp-cli config-sync-blueprints --region` resolved that name in the requested
        # region.
        dynamodb = boto3.resource("dynamodb", region_name=self.region)
        table = dynamodb.Table(table_name)

        # Look up stored project ARN for this version
        # Spelled out rather than built from _tracking_prefix(), so the literal
        # row-key prefix is visible to scripts/tests/test_config_head_writers.py,
        # which tells this row family from a profile head by it.
        db_key = f"BdaProject#{version_name}"
        if self.is_textract_insights:
            db_key = f"TextractInsightsProject#{version_name}"
        item = None
        try:
            response = table.get_item(Key={"Configuration": db_key})
            item = response.get("Item")
        except ClientError as e:
            logger.warning(
                f"Error looking up BDA project for version '{version_name}': {e}"
            )

        # The verification below is deliberately NOT inside the try above. Its
        # `raise` for a non-NotFound error used to be caught by the enclosing
        # `except ClientError`, which only warns — so a ThrottlingException or an
        # AccessDeniedException on GetDataAutomationProject was handled
        # identically to "the project is gone": a second project was created for
        # a version that already had one, the tracking row was overwritten, and
        # the first project's blueprints were orphaned while the version's config
        # named the new, empty one. Only ResourceNotFoundException may fall
        # through to creation.
        if item and item.get("ProjectArn"):
            project_arn = item["ProjectArn"]
            logger.info(
                f"Found existing {self._service_label} project for version "
                f"'{version_name}': {project_arn}"
            )
            try:
                self._get_project(project_arn)
                return project_arn
            except ClientError as e:
                if e.response["Error"]["Code"] != "ResourceNotFoundException":
                    raise
                logger.warning(
                    f"Stored BDA project {project_arn} no longer exists, creating new one"
                )

        # Create a new project for this version
        sanitized_version = self._sanitize_project_name(version_name)
        project_name = f"{self.blueprint_name_prefix}-{sanitized_version}"
        project_description = (
            f"{self._service_label} project for config version '{version_name}' "
            f"in stack {self.blueprint_name_prefix}"
        )

        bootstrap_arn = None
        if self.is_textract_insights:
            # A Textract Insights project may be created with no blueprints, so it
            # needs none of the bootstrap blueprint below.
            result = self.blueprint_creator.create_data_automation_project(
                project_name=project_name,
                description=project_description,
                blueprint_arn=None,
            )
        else:
            # Create a minimal blueprint to bootstrap the project
            # (BDA requires at least one blueprint for project creation)
            bootstrap_schema = json.dumps(
                {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "class": "Bootstrap",
                    "description": "Temporary bootstrap blueprint for project creation",
                    "type": "object",
                    "properties": {
                        "placeholder": {
                            "type": "string",
                            "inferenceType": "explicit",
                            "instruction": "Temporary placeholder field",
                        }
                    },
                }
            )
            bootstrap_blueprint = self.blueprint_creator.create_blueprint(
                document_type="DOCUMENT",
                blueprint_name=f"{project_name}-bootstrap-{uuid.uuid4().hex[:8]}",
                schema=bootstrap_schema,
            )

            if not bootstrap_blueprint:
                raise RuntimeError(
                    f"Failed to create bootstrap blueprint for project {project_name}"
                )

            bootstrap_arn = bootstrap_blueprint.get("blueprint", {}).get("blueprintArn")

            result = self.blueprint_creator.create_data_automation_project(
                project_name=project_name,
                description=project_description,
                blueprint_arn=bootstrap_arn,
            )

        if not result:
            raise RuntimeError(
                f"Failed to create {self._service_label} project for version "
                f"'{version_name}'"
            )

        project_arn = result.get("projectArn")
        if not project_arn:
            raise RuntimeError(
                f"No projectArn returned when creating BDA project for version '{version_name}'"
            )

        # Store the project ARN in DynamoDB. The orphans the previous project's
        # sync recorded are carried over: they are still this stack's, and the
        # record is the only thing that lets the cleanup find them.
        row = {
            "Configuration": db_key,
            "ProjectArn": project_arn,
            "ProjectName": project_name,
            "VersionName": version_name,
        }
        if item and item.get(ORPHANED_BLUEPRINTS_ATTRIBUTE):
            row[ORPHANED_BLUEPRINTS_ATTRIBUTE] = item[ORPHANED_BLUEPRINTS_ATTRIBUTE]
        try:
            table.put_item(Item=row)
            logger.info(
                f"Stored BDA project ARN for version '{version_name}': {project_arn}"
            )
        except ClientError as e:
            logger.error(f"Failed to store BDA project ARN: {e}")
            # Don't fail - project was created successfully

        # Clean up bootstrap blueprint (it will be replaced by real ones during sync)
        if bootstrap_arn:
            try:
                self.blueprint_creator.delete_blueprint(bootstrap_arn)
                logger.info(f"Cleaned up bootstrap blueprint: {bootstrap_arn}")
            except Exception as e:
                logger.warning(f"Failed to clean up bootstrap blueprint: {e}")

        return project_arn

    def _normalize_aws_blueprint_schema(self, blueprint_schema: dict) -> dict:
        """
        Normalize AWS blueprint schema by fixing common issues.

        Handles:
        1. Missing $schema field (should be draft-07)
        2. Missing type fields (root and definitions)
        3. Missing instruction fields on $ref properties
        4. Array items with BDA fields (inferenceType, instruction)
        5. Double-escaped quotes in instruction strings

        Args:
            blueprint_schema: Raw schema from AWS API

        Returns:
            Normalized schema with fixes applied
        """
        # A Textract Insights schema is read in BDA's dialect first: the fixes
        # below look for `definitions` and `instruction`, and on Textract's
        # `$defs` and `description` they would add an `instruction: "-"` over
        # the field's real description.
        schema = deepcopy(self._from_service_schema(blueprint_schema))

        # Add $schema if missing (BDA uses draft-07)
        if "$schema" not in schema:
            schema["$schema"] = "http://json-schema.org/draft-07/schema#"
            logger.debug("Added missing '$schema' field to root schema")

        # Add root type if missing
        if "properties" in schema and "type" not in schema:
            schema["type"] = "object"
            logger.debug("Added missing 'type': 'object' to root schema")

        # Add type to definitions and fix their properties
        if "definitions" in schema:
            for def_name, def_value in schema["definitions"].items():
                if isinstance(def_value, dict):
                    # Add type if missing
                    if "properties" in def_value and "type" not in def_value:
                        def_value["type"] = "object"
                        logger.debug(
                            f"Added missing 'type': 'object' to definition '{def_name}'"
                        )

                    # Fix properties within definitions
                    if "properties" in def_value:
                        self._normalize_properties(
                            def_value["properties"], f"definitions.{def_name}"
                        )

        # Fix root-level properties
        if "properties" in schema:
            self._normalize_properties(schema["properties"], "root")

        return schema

    def _normalize_properties(self, properties: dict, path: str = "") -> None:
        """
        Normalize properties by fixing common issues.

        Args:
            properties: Properties dict to normalize (modified in-place)
            path: Current path for logging purposes
        """
        for prop_name, prop_value in properties.items():
            if not isinstance(prop_value, dict):
                continue

            current_path = f"{path}.{prop_name}" if path else prop_name

            # Fix $ref properties missing instruction
            if "$ref" in prop_value and "instruction" not in prop_value:
                prop_value["instruction"] = "-"
                logger.debug(
                    f"Added missing 'instruction': '-' to $ref property '{current_path}'"
                )

            # Fix double-escaped quotes in instruction strings
            if "instruction" in prop_value and isinstance(
                prop_value["instruction"], str
            ):
                original = prop_value["instruction"]
                # Replace double-escaped quotes (\") with single quotes (")
                fixed = original.replace('\\"', '"')
                if fixed != original:
                    prop_value["instruction"] = fixed
                    logger.debug(
                        f"Fixed double-escaped quotes in instruction for '{current_path}'"
                    )

            # Fix array items with BDA fields
            if prop_value.get("type") == "array" and "items" in prop_value:
                items = prop_value["items"]
                if isinstance(items, dict):
                    # Remove BDA fields from array items - keep only the type, or
                    # the reference for an array of objects. Replacing a `$ref`
                    # with `{"type": "string"}` turned every array of objects in
                    # a profile into an array of strings on a bda_to_idp sync,
                    # and the next sync to BDA wrote that back to the blueprint.
                    if isinstance(items.get("$ref"), str):
                        prop_value["items"] = {"$ref": items["$ref"]}
                    else:
                        type_str = items.get("type", "string")
                        prop_value["items"] = {"type": type_str}
                    # Ensure the array itself has instruction and inferenceType fields
                    if "instruction" not in prop_value:
                        prop_value["instruction"] = "-"
                        logger.debug(
                            f"Added missing 'instruction' to array property '{current_path}'"
                        )
                    if "inferenceType" not in prop_value:
                        prop_value["inferenceType"] = "explicit"
                        logger.debug(
                            f"Added missing 'inferenceType' to array property '{current_path}'"
                        )

            # Recursively fix nested object properties
            if prop_value.get("type") == "object" and "properties" in prop_value:
                self._normalize_properties(prop_value["properties"], current_path)

    def transform_bda_blueprint_to_idp_class_schema(
        self, blueprint_schema: dict
    ) -> dict:
        """
        Transform BDA blueprint schema to IDP class schema format.

        This is the reverse transformation of _transform_json_schema_to_bedrock_blueprint.

        BDA Blueprint Format (input):
        - Uses JSON Schema draft-07
        - Has "definitions" (not "$defs")
        - References use "#/definitions/"
        - Leaf properties have "inferenceType" and "instruction" fields
        - Object/array types do NOT have BDA-specific fields
        - Array properties MUST have "instruction" field

        IDP Class Schema Format (output):
        - Uses JSON Schema draft 2020-12
        - Has "$defs" (not "definitions")
        - References use "#/$defs/"
        - Uses "description" instead of "instruction"
        - No "inferenceType" field

        Args:
            blueprint_schema: BDA blueprint schema in draft-07 format

        Returns:
            IDP class schema in draft 2020-12 format

        Raises:
            ValueError: If blueprint schema is invalid or array properties missing instruction
        """
        if not isinstance(blueprint_schema, dict):
            raise ValueError("Blueprint schema must be a dictionary")

        # Work on a copy to avoid mutating the input. A Textract Insights schema
        # is read in BDA's dialect, which is what everything below expects.
        schema_copy = deepcopy(self._from_service_schema(blueprint_schema))

        # Validate that array properties have instruction field
        self._validate_bda_array_instruction_requirements(schema_copy)

        # Create base IDP schema structure. The class id is read back through
        # the reverse of the escaping the IDP -> BDA direction applies.
        class_id = from_blueprint_class(str(schema_copy.get("class", "Document")))
        idp_schema: dict = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": class_id,
            "x-aws-idp-document-type": class_id,
            "type": "object",
        }

        # Add description if present
        if "description" in schema_copy:
            idp_schema["description"] = schema_copy["description"]

        # Transform definitions to $defs
        if "definitions" in schema_copy:
            idp_schema["$defs"] = {}
            for def_name, def_value in schema_copy["definitions"].items():
                idp_schema["$defs"][def_name] = self._transform_bda_definition_to_idp(
                    def_value
                )

        # Transform properties
        if "properties" in schema_copy:
            idp_schema["properties"] = {}
            for prop_name, prop_value in schema_copy["properties"].items():
                idp_schema["properties"][prop_name] = (
                    self._transform_bda_property_to_idp(prop_value)
                )

        return idp_schema

    def _validate_bda_array_instruction_requirements(
        self, blueprint_schema: dict
    ) -> None:
        """
        Validate that all array properties in BDA blueprint have the required 'instruction' field.

        Args:
            blueprint_schema: BDA blueprint schema to validate (works in-place on the copy)

        Raises:
            ValueError: If any array property is missing the 'instruction' field
        """

        def validate_properties(properties: dict, path: str = ""):
            """Recursively validate properties for array instruction requirements."""
            for prop_name, prop_value in properties.items():
                current_path = f"{path}.{prop_name}" if path else prop_name

                if not isinstance(prop_value, dict):
                    continue

                # Check if this is an array property
                if prop_value.get("type") == "array":
                    # Array properties must have instruction field
                    if "instruction" not in prop_value:
                        prop_value["instruction"] = "-"  # default it

                # Recursively check nested object properties
                if prop_value.get("type") == "object" and "properties" in prop_value:
                    validate_properties(prop_value["properties"], current_path)

        # Validate main properties
        if "properties" in blueprint_schema:
            validate_properties(blueprint_schema["properties"])

        # Validate definitions properties
        definitions = blueprint_schema.get("definitions", {})
        for def_name, def_value in definitions.items():
            if isinstance(def_value, dict) and "properties" in def_value:
                validate_properties(def_value["properties"], f"definitions.{def_name}")

    def _transform_bda_definition_to_idp(self, definition: dict) -> dict:
        """
        Transform a BDA definition to IDP format.

        Args:
            definition: BDA definition schema

        Returns:
            IDP definition schema
        """
        if not isinstance(definition, dict):
            return definition

        result = deepcopy(definition)

        # Infer type if missing but properties exist
        if "properties" in result and "type" not in result:
            result["type"] = "object"
            logger.debug("Inferred 'type': 'object' for definition with properties")

        # Transform properties if present
        if "properties" in result:
            transformed_properties = {}
            for prop_name, prop_value in result["properties"].items():
                transformed_properties[prop_name] = self._transform_bda_property_to_idp(
                    prop_value
                )
            result["properties"] = transformed_properties

        return result

    def _transform_bda_property_to_idp(self, property_schema: dict) -> dict:
        """
        Transform a BDA property to IDP format.

        Args:
            property_schema: BDA property schema

        Returns:
            IDP property schema
        """
        if not isinstance(property_schema, dict):
            return property_schema

        result = deepcopy(property_schema)

        # Handle $ref properties - convert definitions to $defs, and carry the
        # field's instruction as its description as for every other field.
        if "$ref" in result:
            result["$ref"] = result["$ref"].replace("/definitions/", "/$defs/")
            if "instruction" in result:
                result["description"] = result.pop("instruction")
            return result

        # Convert BDA-specific fields to IDP format
        if "instruction" in result:
            # Convert instruction to description
            result["description"] = result.pop("instruction")

        # Remove BDA-specific fields
        if "inferenceType" in result:
            result.pop("inferenceType")

        # Handle array items
        if result.get("type") == "array" and "items" in result:
            result["items"] = self._transform_bda_property_to_idp(result["items"])

        # Handle object properties
        if result.get("type") == "object" and "properties" in result:
            transformed_properties = {}
            for prop_name, prop_value in result["properties"].items():
                transformed_properties[prop_name] = self._transform_bda_property_to_idp(
                    prop_value
                )
            result["properties"] = transformed_properties

        return result

    def _retrieve_all_blueprints(
        self, project_arn: str, include_aws_standard: bool = False
    ) -> list:
        """
        Retrieve the blueprints a BDA project associates, with their schemas.

        Args:
            project_arn (str): ARN of the data automation project to read.
            include_aws_standard (bool): If True, includes AWS standard blueprints. Default False.

        Returns:
            list: One entry per blueprint, as ``GetBlueprint`` returns it, with
            ``blueprintVersion`` carried over from the project's own listing.
            An empty list means the project associates no blueprints.

        Raises:
            ValueError: if no project ARN is given. There is no useful answer:
                an empty list would claim the project is empty and ``None``
                (which this returned before) fails two frames later in
                ``_blueprint_lookup`` on an unrelated ``TypeError``.
            ClientError: if the project cannot be read. **This must not be
                answered with an empty list.** An empty list is how the caller
                learns that a project has no blueprints, and in replace mode that
                clears every IDP class; returning it for a throttle or an
                AccessDenied therefore deleted the user's configuration on a
                transient error. In phase 2 it also made every existing blueprint
                invisible to ``_blueprint_lookup``, so the sync created a second
                blueprint for every class.
        """
        if not project_arn:
            raise ValueError(
                "A BDA project ARN is required to retrieve its blueprints. "
                "Use get_or_create_project_for_version() to obtain one."
            )

        all_blueprints = []
        blueprint_response = self.blueprint_creator.list_blueprints(
            projectArn=project_arn, projectStage="LIVE"
        )
        # `customOutputConfiguration` is optional on GetDataAutomationProject, so
        # a project configured for standard output only answers None here. That is
        # a project with no blueprints, not a failure to read one.
        blueprints = (blueprint_response or {}).get("blueprints", [])

        for blueprint in blueprints:
            blueprint_arn = blueprint.get("blueprintArn")
            if not blueprint_arn:
                # Defensive: the service model declares blueprintArn required on
                # this response. Skipping the entry rather than letting the
                # comparison below raise keeps one malformed entry from hiding
                # every other blueprint in the project.
                logger.warning(
                    f"Ignoring an entry with no blueprintArn in project {project_arn}"
                )
                continue
            # Skip AWS standard blueprints unless explicitly requested
            if not include_aws_standard and "aws:blueprint" in blueprint_arn:
                continue
            response = self.blueprint_creator.get_blueprint(
                blueprint_arn=blueprint_arn, stage="LIVE"
            )
            _blueprint = response.get("blueprint")
            # Add blueprintVersion with default if missing
            _blueprint["blueprintVersion"] = blueprint.get("blueprintVersion", "1")
            all_blueprints.append(_blueprint)

        logger.info(f"{len(all_blueprints)} blueprints retrieved for {project_arn}")
        return all_blueprints

    def _sanitize_property_names(self, schema: dict) -> tuple[dict, dict]:
        """
        Sanitize property names by removing special characters that BDA doesn't support.

        Special characters like &, /, and others can cause blueprint creation failures.
        This method removes these characters and creates a mapping for reference.

        Args:
            schema: JSON Schema to sanitize (will be modified in-place)

        Returns:
            Tuple of (sanitized_schema, name_mapping) where name_mapping is
            {original_name: sanitized_name}
        """
        import re

        name_mapping = {}

        def sanitize_name(name: str) -> str:
            """Remove special characters from property name."""
            # Replace special characters with empty string or underscore
            # Keep alphanumeric, hyphens, and underscores
            sanitized = re.sub(r"[^a-zA-Z0-9_-]", "", name)

            # If name changed, log it
            if sanitized != name:
                logger.info(f"Sanitized property name: '{name}' -> '{sanitized}'")
                name_mapping[name] = sanitized

            return sanitized

        def sanitize_properties(properties: dict) -> dict:
            """Recursively sanitize property names in a properties dict."""
            sanitized = {}
            for prop_name, prop_value in properties.items():
                new_name = sanitize_name(prop_name)

                if isinstance(prop_value, dict):
                    # Recursively sanitize nested object properties. A missing
                    # "type" counts as an object, as it does in the transform,
                    # which hoists such an object with its member names intact.
                    if self._is_inline_object(prop_value) and isinstance(
                        prop_value["properties"], dict
                    ):
                        prop_value["properties"] = sanitize_properties(
                            prop_value["properties"]
                        )

                    # Recursively sanitize array item properties (a missing
                    # "type" beside "items" counts as an array).
                    if (
                        prop_value.get(
                            "type", "array" if "items" in prop_value else None
                        )
                        == "array"
                        and "items" in prop_value
                    ):
                        items = prop_value["items"]
                        if isinstance(items, dict) and "properties" in items:
                            items["properties"] = sanitize_properties(
                                items["properties"]
                            )

                sanitized[new_name] = prop_value

            return sanitized

        # Sanitize root properties
        if "properties" in schema:
            schema["properties"] = sanitize_properties(schema["properties"])

        # Sanitize $defs properties
        if "$defs" in schema:
            for def_name, def_value in schema["$defs"].items():
                if isinstance(def_value, dict) and "properties" in def_value:
                    def_value["properties"] = sanitize_properties(
                        def_value["properties"]
                    )

        # Sanitize definitions properties (for draft-07 schemas)
        if "definitions" in schema:
            for def_name, def_value in schema["definitions"].items():
                if isinstance(def_value, dict) and "properties" in def_value:
                    def_value["properties"] = sanitize_properties(
                        def_value["properties"]
                    )

        return schema, name_mapping

    def _strip_idp_extension_fields(self, schema: dict) -> dict:
        """
        Recursively strip IDP-specific extension fields that BDA doesn't understand.

        BDA's CreateBlueprint API rejects schemas containing unknown fields.
        IDP schemas use custom extension fields (x-aws-idp-*) for evaluation,
        classification, and other IDP-specific metadata. These must be removed
        before sending to BDA.

        Fields stripped:
        - x-aws-idp-* (evaluation-method, list-item-description, document-type, etc.)
        - format (JSON Schema format field not supported in BDA blueprint schemas)
        - required (not used in BDA blueprint schemas at property level)

        Args:
            schema: JSON Schema dict to strip (modified in-place)

        Returns:
            The same schema dict with extension fields removed
        """
        if not isinstance(schema, dict):
            return schema

        # Collect keys to remove (can't modify dict during iteration)
        keys_to_remove = []
        for key in schema:
            if key.startswith("x-aws-idp"):
                keys_to_remove.append(key)

        # Remove format field (BDA doesn't support JSON Schema format on properties)
        if "format" in schema:
            keys_to_remove.append("format")

        # Remove required field (not used in BDA blueprint property definitions)
        if "required" in schema:
            keys_to_remove.append("required")

        for key in keys_to_remove:
            removed_val = schema.pop(key)
            logger.debug(f"Stripped field '{key}' (value: {removed_val})")

        # Recurse into nested structures
        for key, value in schema.items():
            if isinstance(value, dict):
                self._strip_idp_extension_fields(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        self._strip_idp_extension_fields(item)

        return schema

    def _sanitize_def_names(self, schema: dict) -> dict:
        """
        Sanitize $defs / definitions key names that contain special characters.

        BDA blueprint definition names must not contain spaces, commas, or other
        special characters. This method sanitizes the keys and updates all $ref
        paths that reference them.

        Args:
            schema: JSON Schema dict (modified in-place)

        Returns:
            The same schema dict with sanitized definition key names
        """
        import re

        defs_field = (
            "$defs"
            if "$defs" in schema
            else "definitions"
            if "definitions" in schema
            else None
        )
        if not defs_field:
            return schema

        defs = schema[defs_field]
        ref_prefix = f"#/{defs_field}/"

        # Build mapping of old name -> new name
        name_mapping = {}
        for def_name in list(defs.keys()):
            sanitized = re.sub(r"[^a-zA-Z0-9_-]", "", def_name)
            if sanitized != def_name:
                name_mapping[def_name] = sanitized
                logger.info(f"Sanitized definition name: '{def_name}' -> '{sanitized}'")

        # Rename definition keys
        for old_name, new_name in name_mapping.items():
            defs[new_name] = defs.pop(old_name)

        # Update all $ref paths in the schema
        if name_mapping:
            self._update_ref_paths(schema, ref_prefix, name_mapping)

        return schema

    def _update_ref_paths(self, obj: any, ref_prefix: str, name_mapping: dict) -> None:
        """Recursively update $ref paths based on definition name mapping."""
        if isinstance(obj, dict):
            if "$ref" in obj:
                ref_val = obj["$ref"]
                if ref_val.startswith(ref_prefix):
                    old_def_name = ref_val[len(ref_prefix) :]
                    if old_def_name in name_mapping:
                        obj["$ref"] = f"{ref_prefix}{name_mapping[old_def_name]}"
                        logger.debug(f"Updated $ref: '{ref_val}' -> '{obj['$ref']}'")
            for value in obj.values():
                self._update_ref_paths(value, ref_prefix, name_mapping)
        elif isinstance(obj, list):
            for item in obj:
                self._update_ref_paths(item, ref_prefix, name_mapping)

    def _transform_json_schema_to_bedrock_blueprint(self, json_schema: dict) -> dict:
        """
        Transform JSON Schema (draft 2020-12) to BDA blueprint format (draft-07).

        Handles two input patterns:
        1. Schemas with $defs (from migration.py)
        2. Flat nested schemas (from classes_discovery.py)

        BDA requirements based on working schemas:
        - Uses "definitions" (not "$defs") - JSON Schema draft-07
        - References use "#/definitions/" (not "#/$defs/")
        - Only LEAF properties get "inferenceType" and "instruction"
        - Object/array types do NOT get these fields
        - Array properties MUST have "instruction" field
        - Property names must not contain special characters like &, /
        - No IDP extension fields (x-aws-idp-*) allowed
        - No JSON Schema 'format' or 'required' fields allowed

        Args:
            json_schema: JSON Schema from configuration (should already be sanitized)

        Returns:
            Blueprint schema in BDA-compatible draft-07 format

        Raises:
            ValueError: If array properties are missing required instruction field
        """
        # Work on a deep copy to avoid mutating the input
        schema_copy = deepcopy(json_schema)

        # Extract class name BEFORE stripping extension fields, since x-aws-idp-document-type
        # is used as a fallback for the "class" field in the BDA blueprint
        preserved_class = schema_copy.get(
            ID_FIELD, schema_copy.get(X_AWS_IDP_DOCUMENT_TYPE, "Document")
        )

        # Strip IDP-specific extension fields that BDA doesn't understand
        # This MUST happen before transformation to prevent x-aws-idp-*, format,
        # and required fields from leaking into the BDA blueprint schema
        self._strip_idp_extension_fields(schema_copy)

        # A blueprint field has one type. JSON Schema's nullable form
        # (``"type": ["string", "null"]``) is rejected by BDA as an invalid
        # schema, and every later step compares ``type`` to a single name, so it
        # is collapsed here, before any of them runs.
        collapse_nullable_types(schema_copy)

        # Restore $id so _create_base_blueprint_structure can use it for the "class" field
        if ID_FIELD not in schema_copy:
            schema_copy[ID_FIELD] = preserved_class

        # Sanitize $defs key names (remove spaces, commas, etc.)
        self._sanitize_def_names(schema_copy)

        # Validate array properties have instruction field
        self._validate_array_instruction_requirements(schema_copy)

        blueprint = self._create_base_blueprint_structure(schema_copy)

        defs = schema_copy.get(DEFS_FIELD, {})
        properties = schema_copy.get(SCHEMA_PROPERTIES, {})

        if defs:
            blueprint.update(self._process_schema_with_defs(defs, properties))
        else:
            blueprint.update(self._process_flat_schema(properties))

        self._drop_arrays_from_item_definitions(blueprint)

        self._convert_integer_types(blueprint)

        # Last, so every path above (and every default it filled in) is covered.
        self._normalize_blueprint_text(blueprint)

        return blueprint

    def _drop_arrays_from_item_definitions(self, blueprint: dict) -> None:
        """Drop array members from a definition that is used as array items.

        CreateBlueprint accepts a primitive array inside a definition referenced
        by an object property, but rejects the same definition when an array's
        ``items`` references it, which would nest one array in another (both
        measured; no catalog blueprint uses the second form). Which kind of
        reference a definition gets is known only once the blueprint is built, so
        this runs over the finished blueprint and records each drop.
        """
        definitions = blueprint.get("definitions") or {}
        prefix = "#/definitions/"
        item_defs: dict[str, None] = {}
        for prop in (blueprint.get(SCHEMA_PROPERTIES) or {}).values():
            if not isinstance(prop, dict) or prop.get(SCHEMA_TYPE) != TYPE_ARRAY:
                continue
            items = prop.get(SCHEMA_ITEMS)
            ref = items.get(REF_FIELD) if isinstance(items, dict) else None
            if isinstance(ref, str) and ref.startswith(prefix):
                item_defs[ref[len(prefix) :]] = None
        for def_name in item_defs:
            members = (definitions.get(def_name) or {}).get(SCHEMA_PROPERTIES)
            if not isinstance(members, dict):
                continue
            for name in [
                n
                for n, m in members.items()
                if isinstance(m, dict) and m.get(SCHEMA_TYPE) == TYPE_ARRAY
            ]:
                del members[name]
                self._record_skipped_property(
                    name,
                    "nested_array",
                    f"Property '{name}' skipped - BDA does not support an array "
                    f"inside a definition used as array items "
                    f"('{def_name}')",
                )
            if not members:
                # Nothing representable is left. A definition with no
                # properties is never sent, so every property that refers to it
                # is dropped and recorded too, as the hoisting paths do.
                del definitions[def_name]
                self._drop_properties_referring_to(blueprint, def_name)
        if "definitions" in blueprint and not definitions:
            # Nothing references an empty object, so it is not sent at all.
            del blueprint["definitions"]

    def _convert_integer_types(self, blueprint: dict) -> None:
        """Send every ``integer`` in the finished blueprint as ``number``.

        CreateBlueprint rejects the whole blueprint over one ``"type": "integer"``
        (issue #1755: four classes of the shipped ``ocr-benchmark`` preset), and
        accepts ``number`` in the same place. The property keeps its whole-number
        meaning through a note appended to its instruction. Only schema positions
        are visited — ``properties`` values, ``items`` and definitions — so a
        property that happens to be named ``type`` is never rewritten.
        """
        nodes = list((blueprint.get(SCHEMA_PROPERTIES) or {}).values())
        for definition in (blueprint.get("definitions") or {}).values():
            if isinstance(definition, dict):
                nodes.extend((definition.get(SCHEMA_PROPERTIES) or {}).values())
        for node in nodes:
            if not isinstance(node, dict):
                continue
            items = node.get(SCHEMA_ITEMS)
            if node.get(SCHEMA_TYPE) == "integer":
                node[SCHEMA_TYPE] = "number"
                hint = _WHOLE_NUMBER_HINT
            elif isinstance(items, dict) and items.get(SCHEMA_TYPE) == "integer":
                items[SCHEMA_TYPE] = "number"
                hint = _WHOLE_NUMBERS_HINT
            else:
                continue
            instruction = node.get("instruction")
            if not isinstance(instruction, str) or not _has_visible_text(
                instruction.replace("-", "")
            ):
                node["instruction"] = hint
            elif hint not in instruction:
                node["instruction"] = f"{instruction.rstrip()} {hint}"

    def _drop_properties_referring_to(self, blueprint: dict, def_name: str) -> None:
        """Drop and record every top-level property that refers to ``def_name``."""
        ref = f"#/definitions/{def_name}"
        properties = blueprint.get(SCHEMA_PROPERTIES) or {}
        for name, prop in list(properties.items()):
            if not isinstance(prop, dict):
                continue
            items = prop.get(SCHEMA_ITEMS)
            if prop.get(REF_FIELD) == ref:
                kind = "nested_object"
            elif isinstance(items, dict) and items.get(REF_FIELD) == ref:
                kind = "nested_array"
            else:
                continue
            del properties[name]
            self._record_skipped_property(
                name,
                kind,
                f"Property '{name}' skipped - none of its members can be "
                f"represented in a BDA blueprint",
            )

    def _normalize_blueprint_text(self, node: object, path: str = "") -> None:
        """Make every ``instruction`` and ``description`` text BDA-acceptable.

        CreateBlueprint rejects the whole blueprint over one character outside
        ``_BDA_TEXT_CHARS`` in any of these values (issue #1741: an em dash in one
        preset field's instruction). Walks the finished blueprint in place, so it
        covers user classes, shipped presets and the converter's own defaults
        alike. Only string values are touched, so a property that happens to be
        named ``description`` is still recursed into rather than overwritten.
        """
        if isinstance(node, dict):
            for key, value in node.items():
                child = f"{path}.{key}" if path else key
                if key in ("instruction", SCHEMA_DESCRIPTION) and isinstance(
                    value, str
                ):
                    node[key] = self._normalize_bda_text(value, child)
                else:
                    self._normalize_blueprint_text(value, child)

    def _normalize_bda_text(self, text: str, path: str) -> str:
        """Return ``text`` with every character BDA rejects replaced or removed.

        Text BDA already accepts is returned unchanged, so a blueprint that synced
        before is not re-versioned by the next sync's update check. Otherwise the
        text is composed (NFC), each remaining character outside
        ``_BDA_TEXT_CHARS`` is replaced from ``_BDA_TEXT_REPLACEMENTS``, or else
        reduced through NFKD; a character that leaves nothing acceptable behind is
        removed and recorded as a warning for the class. A text that is blank, or
        left blank, becomes ``"-"``, because CreateBlueprint rejects a blank
        instruction.
        """
        if all(ch in _BDA_TEXT_CHARS for ch in text):
            # A blank instruction is rejected too, and cannot have synced.
            return text if _has_visible_text(text) else "-"
        kept: list[str] = []
        removed: list[str] = []
        for ch in unicodedata.normalize("NFC", text):
            if ch in _BDA_TEXT_CHARS:
                kept.append(ch)
            elif ch in _BDA_TEXT_REPLACEMENTS:
                kept.append(_BDA_TEXT_REPLACEMENTS[ch])
            else:
                reduced = "".join(
                    c if c in _BDA_TEXT_CHARS else _BDA_TEXT_REPLACEMENTS.get(c, "")
                    for c in unicodedata.normalize("NFKD", ch)
                )
                kept.append(reduced)
                if not reduced:
                    removed.append(ch)
        result = "".join(kept)
        if not _has_visible_text(result):
            result = "-"
        logger.info(f"Normalized text at '{path}' for BDA: {text!r} -> {result!r}")
        if removed:
            shown = ", ".join(f"{c!r} U+{ord(c):04X}" for c in dict.fromkeys(removed))
            self._record_skipped_property(
                path,
                "unsupported_characters",
                f"Text at '{path}' had characters a BDA blueprint cannot hold; "
                f"removed {len(removed)} ({shown})",
            )
        return result

    def _validate_array_instruction_requirements(self, json_schema: dict) -> None:
        """
        Ensure that all array properties have the required 'instruction' field.
        If not present, this will default it to "-" during transformation.

        BDA requires all array properties to have an 'instruction' field for proper
        blueprint creation. This method ensures compliance by defaulting missing instructions.

        Args:
            json_schema: JSON Schema to validate and update (works in-place on the copy)

        Note: This method works in-place on the provided schema (which should be a copy).
        """

        def add_missing_instructions(properties: dict, path: str = ""):
            """Recursively add missing instruction fields to array properties."""
            for prop_name, prop_value in properties.items():
                current_path = f"{path}.{prop_name}" if path else prop_name

                if not isinstance(prop_value, dict):
                    continue

                # Check if this is an array property
                if prop_value.get("type") == "array":
                    # Array properties must have instruction field - default to "-" if missing
                    if (
                        "instruction" not in prop_value
                        and "description" not in prop_value
                    ):
                        prop_value["instruction"] = "-"
                    elif (
                        "description" in prop_value and "instruction" not in prop_value
                    ):
                        # Use description as instruction if available
                        prop_value["instruction"] = prop_value["description"]

                    # Ensure items only contains "type" field for simple types
                    # But preserve complex objects with properties for extraction
                    if "items" in prop_value and isinstance(prop_value["items"], dict):
                        items = prop_value["items"]
                        # Only normalize if items is not a $ref and not a complex object
                        if "$ref" not in items and "properties" not in items:
                            type_str = items.get("type", "string")
                            prop_value["items"] = {"type": type_str}

                # Recursively check nested object properties
                if prop_value.get("type") == "object" and "properties" in prop_value:
                    add_missing_instructions(prop_value["properties"], current_path)

        # Add missing instructions to main properties
        if "properties" in json_schema:
            add_missing_instructions(json_schema["properties"])

        # Add missing instructions to $defs properties
        defs = json_schema.get("$defs", {})
        for def_name, def_value in defs.items():
            if isinstance(def_value, dict) and "properties" in def_value:
                add_missing_instructions(def_value["properties"], f"$defs.{def_name}")

    def _create_base_blueprint_structure(self, json_schema: dict) -> dict:
        """Create the base blueprint structure.

        The class id is carried in ``class`` through ``to_blueprint_class``, which
        escapes the characters BDA rejects there reversibly, so a BDA → IDP sync
        restores the id exactly (issue #1755).
        """
        return {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "class": to_blueprint_class(
                str(
                    json_schema.get(
                        ID_FIELD, json_schema.get(X_AWS_IDP_DOCUMENT_TYPE, "Document")
                    )
                )
            ),
            "description": json_schema.get(
                SCHEMA_DESCRIPTION, "Document schema for data extraction"
            ),
            "type": TYPE_OBJECT,
        }

    def _process_schema_with_defs(self, defs: dict, properties: dict) -> dict:
        """Process schema that has $defs (Pattern 1: from migration.py)."""
        result = {"definitions": {}, "properties": {}}

        # Process definitions
        for def_name, def_value in defs.items():
            result["definitions"][def_name] = self._add_bda_fields_to_schema(def_value)

        # Process properties and update $ref paths
        for prop_name, prop_value in properties.items():
            if REF_FIELD in prop_value:
                # $ref properties should have instruction: "-" based on correct_format.json
                result["properties"][prop_name] = {
                    REF_FIELD: self._normalize_ref_path(prop_value[REF_FIELD]),
                    "instruction": "-",
                }
            elif self._is_inline_object_shape(prop_value):
                self._hoist_inline_object_property(prop_name, prop_value, result)
            else:
                result["properties"][prop_name] = self._add_bda_fields_to_schema(
                    prop_value
                )

        return result

    @staticmethod
    def _is_inline_object(schema: object) -> bool:
        """True for an object schema written inline (with properties, no $ref)."""
        return (
            isinstance(schema, dict)
            and REF_FIELD not in schema
            and SCHEMA_PROPERTIES in schema
            and schema.get(SCHEMA_TYPE, TYPE_OBJECT) == TYPE_OBJECT
        )

    def _is_inline_object_shape(self, prop_value: object) -> bool:
        """True when a top-level property carries an object BDA needs hoisted.

        BDA rejects a blueprint with an object written inline under
        ``properties``, either as the property itself or as an array's ``items``
        ("Request has invalid blueprint schema", issue #1732). It accepts the same
        object moved into ``definitions`` and referenced with ``$ref``, which is
        the only form any catalog blueprint uses.
        """
        if not isinstance(prop_value, dict):
            return False
        if self._is_inline_object(prop_value):
            return True
        return prop_value.get(
            SCHEMA_TYPE, TYPE_ARRAY if SCHEMA_ITEMS in prop_value else None
        ) == TYPE_ARRAY and self._is_inline_object(prop_value.get(SCHEMA_ITEMS))

    def _hoist_inline_object_property(
        self, prop_name: str, prop_value: dict, result: dict
    ) -> None:
        """Move an inline object property into ``result["definitions"]``.

        On this path an inline object is treated exactly as if it had been
        written under ``$defs``: it becomes a definition, processed by
        ``_add_bda_fields_to_schema`` like every other definition (so a member
        BDA cannot represent is dropped and recorded individually), and the
        property becomes a ``$ref`` to it. An array whose ``items`` is an inline
        object gets the same treatment for its items, under ``<name>Item``.

        The property keeps its name, so extraction output paths are unchanged;
        only the definition name is new, and it is made unique against the
        definitions already present. A definition left with no properties at
        all is not sent: the property is dropped and recorded instead.
        """
        is_array = not self._is_inline_object(prop_value)
        # A missing "type" is inferred as object from "properties" here.
        definition = self._add_bda_fields_to_schema(
            prop_value[SCHEMA_ITEMS] if is_array else prop_value
        )
        if not definition.get(SCHEMA_PROPERTIES):
            self._record_skipped_property(
                prop_name,
                "nested_array" if is_array else "nested_object",
                f"Property '{prop_name}' skipped - none of its members can be "
                f"represented in a BDA blueprint",
            )
            return

        base_name = f"{prop_name}Item" if is_array else prop_name
        def_name = base_name
        suffix = 2
        while def_name in result["definitions"]:
            def_name = f"{base_name}{suffix}"
            suffix += 1
        result["definitions"][def_name] = definition

        ref = {REF_FIELD: f"#/definitions/{def_name}"}
        if is_array:
            # A missing "type" is inferred as array from "items" here.
            result["properties"][prop_name] = self._add_bda_fields_to_schema(
                {**prop_value, SCHEMA_ITEMS: ref}
            )
        else:
            # Same form as every other $ref property on this path.
            result["properties"][prop_name] = {**ref, "instruction": "-"}

    def _process_flat_schema(self, properties: dict) -> dict:
        """Process flat nested schema (Pattern 2: from classes_discovery.py)."""
        simple_properties, extracted_definitions = self._extract_complex_objects(
            properties
        )

        result = {"properties": {}}

        # Add definitions if any were extracted
        if extracted_definitions:
            result["definitions"] = {}
            for def_name, def_value in extracted_definitions.items():
                result["definitions"][def_name] = self._add_bda_fields_to_schema(
                    def_value
                )

        # Transform simple properties
        for prop_name, prop_value in simple_properties.items():
            if REF_FIELD in prop_value:
                # This is a $ref to an extracted definition
                result["properties"][prop_name] = {REF_FIELD: prop_value[REF_FIELD]}
            else:
                # Handle arrays and simple properties
                prop_type = prop_value.get(SCHEMA_TYPE, "string")
                if prop_type == TYPE_ARRAY and SCHEMA_ITEMS in prop_value:
                    result["properties"][prop_name] = (
                        self._process_array_property_simple(prop_value)
                    )
                else:
                    result["properties"][prop_name] = self._add_bda_fields_to_schema(
                        prop_value
                    )

        return result

    def _normalize_ref_path(self, ref_path: str) -> str:
        """Convert $defs references to definitions references."""
        return ref_path.replace("/$defs/", "/definitions/")

    def _add_bda_fields_to_leaf_property(
        self, prop_schema: dict, original_description: Optional[str] = None
    ) -> dict:
        """Add BDA fields (inferenceType, instruction) to a leaf property."""
        result = {
            "type": prop_schema.get(SCHEMA_TYPE, "string"),
            "inferenceType": prop_schema.get("inferenceType", "explicit"),
        }

        if "instruction" in prop_schema:
            result["instruction"] = prop_schema["instruction"]
        elif original_description:
            result["instruction"] = original_description
        else:
            result["instruction"] = "Extract this field from the document"

        return result

    @contextmanager
    def _recording_drops_for(
        self, docu_class: Optional[str]
    ) -> Iterator[_DropRecording]:
        """Collect the properties the transform drops while processing one class.

        Yields the recording itself, so the caller reads back exactly what was
        recorded inside the block rather than filtering a shared list by class name,
        and can name the class once it knows it (``_process_single_class`` derives the
        class id inside the block, where a malformed schema is already handled, and so
        passes ``None`` here and assigns ``recording.class_name`` a few statements
        later). ``docu_class`` therefore has no default, deliberately: opening a
        recording with no class has to be a decision at the call site rather than
        something a caller can do by omission.

        The recording is visible only to the calling thread and only for the duration
        of the block, which is what lets ``_process_classes_parallel`` run one of these
        per worker without the labels colliding (issue #1193).

        Nesting is safe: the previous recording is restored on exit, including when the
        block raises.
        """
        recording = _DropRecording(class_name=docu_class)
        token = _drop_recording.set(recording)
        try:
            yield recording
        finally:
            _drop_recording.reset(token)

    def _record_skipped_property(self, name: str, kind: str, message: str) -> None:
        """Record a property dropped from a blueprint, and say so in the log.

        Every entry recorded inside a ``_recording_drops_for`` block reaches the
        caller as a per-class warning (``_process_single_class`` returns the list that
        context manager yields), and the sync resolver surfaces them in its response.
        A drop that is only logged is invisible: the class is reported ``success`` with
        no warnings while a whole section has left its extraction contract.

        Outside such a block — ``BlueprintOptimizer``, or a direct call to one of the
        transform helpers — there is no class to attribute the drop to, so it is
        logged and appended to ``_skipped_properties`` with a ``class`` of ``None``.
        Nothing reads it there; the transform still has to be able to drop a property
        without a recording open.

        Note that the update path records each drop twice: ``_check_for_updates`` runs
        the transform to diff, and the update runs it again. Nothing de-duplicates.
        """
        recording = _drop_recording.get()
        class_name = recording.class_name if recording is not None else None
        entry = {
            "class": class_name,
            "property": name,
            "type": kind,
            "message": message,
        }
        if recording is not None:
            recording.drops.append(entry)
        # Also kept on the instance as an ordered record of everything dropped,
        # independently of which class was being processed.
        if recording is None or recording.mirrored:
            self._skipped_properties.append(entry)
        if class_name is None:
            logger.warning(message)
        else:
            logger.warning(f"Class '{class_name}': {message}")

    def _process_object_properties(self, properties: dict) -> dict:
        """
        Process object properties, adding BDA fields to leaf properties only.

        BDA Limitations (as of current version):
        - Nested objects, and $ref members, are not supported
        - Arrays of objects within object definitions are not supported; an array
          of a scalar type is, and is kept

        TODO: When BDA supports nested structures, re-enable processing of:
        - TYPE_OBJECT properties with nested properties
        - TYPE_ARRAY properties of objects within object definitions
        """
        processed_properties = {}

        for name, value in properties.items():
            # A $ref here would put one definition inside another, which
            # CreateBlueprint rejects ("Request has invalid blueprint schema",
            # measured, with or without an instruction beside it). Dropped and
            # recorded like the nested object it stands for.
            if REF_FIELD in value:
                self._record_skipped_property(
                    name,
                    "nested_object",
                    f"Property '{name}' skipped - BDA does not support a $ref "
                    f"inside a definition",
                )
                continue

            # Skip nested objects - BDA doesn't support them
            # TODO: Re-enable when BDA supports nested objects
            if self._schema_type(value) == TYPE_OBJECT:
                self._record_skipped_property(
                    name,
                    "nested_object",
                    f"Property '{name}' skipped - BDA does not support nested objects",
                )
                continue

            # A primitive array is kept: CreateBlueprint accepts one inside a
            # definition (measured; catalog blueprints such as receipt carry it).
            if self._is_primitive_array(value):
                processed_properties[name] = self._add_bda_fields_to_schema(value)
                continue

            # Any other array nests an object or a $ref inside the definition,
            # which BDA rejects.
            if self._schema_type(value) == TYPE_ARRAY:
                self._record_skipped_property(
                    name,
                    "nested_array",
                    f"Property '{name}' skipped - BDA does not support arrays of "
                    f"objects within definitions",
                )
                continue

            # Process leaf property (non-array, non-object)
            processed_properties[name] = self._add_bda_fields_to_leaf_property(
                value, value.get(SCHEMA_DESCRIPTION)
            )

        return processed_properties

    @staticmethod
    def _schema_type(schema: dict) -> Optional[str]:
        """A schema's declared ``type``, or the one its structure implies.

        An object is often written with ``properties`` and no ``type``, and an
        array with ``items`` and no ``type``. Reading only the declared type
        turned such an object inside a definition into a string field, and such
        array items on the path without ``$defs`` into ``{"type": "string"}``,
        with no warning (issue #1742). A declared type always wins.
        """
        declared = schema.get(SCHEMA_TYPE)
        if declared is not None:
            return declared
        if SCHEMA_PROPERTIES in schema:
            return TYPE_OBJECT
        if SCHEMA_ITEMS in schema:
            return TYPE_ARRAY
        return None

    @staticmethod
    def _is_primitive_array(schema: object) -> bool:
        """True for an array of strings or numbers (integers included).

        Such an array is representable inside a definition; an array of objects
        or of ``$ref`` items is not. Only ``string`` and ``number`` items were
        probed there; ``integer`` items count because they are sent as
        ``number`` (``_convert_integer_types``). Any other item type is not
        treated as primitive and is dropped as before. ``items`` must be
        present: an array with no ``items`` inside a definition was not probed.
        """
        if (
            not isinstance(schema, dict)
            or BlueprintService._schema_type(schema) != TYPE_ARRAY
        ):
            return False
        items = schema.get(SCHEMA_ITEMS)
        return (
            isinstance(items, dict)
            and REF_FIELD not in items
            and SCHEMA_PROPERTIES not in items
            and (BlueprintService._schema_type(items) or "string")
            in _PRIMITIVE_ARRAY_ITEM_TYPES
        )

    def _process_array_property_simple(self, prop_value: dict) -> dict:
        """Process array properties for simple cases."""
        items = prop_value[SCHEMA_ITEMS]
        if isinstance(items, dict) and REF_FIELD in items:
            # Array with $ref items - preserve array description as instruction
            array_property = {
                SCHEMA_TYPE: TYPE_ARRAY,
                SCHEMA_ITEMS: {REF_FIELD: items[REF_FIELD]},
            }
            # Ensure instruction field is present
            if "instruction" in prop_value:
                array_property["instruction"] = prop_value["instruction"]
            elif SCHEMA_DESCRIPTION in prop_value:
                array_property["instruction"] = prop_value[SCHEMA_DESCRIPTION]
            else:
                # Default instruction to "-" if not present
                array_property["instruction"] = "-"
            return array_property
        else:
            # Array with simple items - ensure instruction field is added but NO inferenceType
            result = self._add_bda_fields_to_schema(prop_value)
            # `_add_bda_fields_to_schema` has already defaulted an array's
            # `instruction`, from the description or to "-", so only the
            # inferenceType removal is left to do here.
            if result.get(SCHEMA_TYPE) == TYPE_ARRAY:
                # Arrays should not have inferenceType
                result.pop("inferenceType", None)
            return result

    def _process_array_property(
        self, prop_name: str, prop_value: dict, extracted_definitions: dict
    ) -> dict:
        """
        Process array properties, extracting complex item types to definitions.

        BDA Limitations (as of current version):
        - Arrays with complex nested object items are not supported if those objects contain nested structures

        TODO: When BDA supports nested structures, re-enable processing of complex nested array items.

        An array whose items nest further is not handled here. Its only caller,
        ``_extract_complex_objects``, drops that shape before delegating — on the
        same four conditions — and records the drop as a warning. This method used
        to carry a second, unreachable answer for it: degrade the array to a typed
        array with no ``items`` at all, which is a different extraction contract
        from dropping it and was never what the caller produced.
        """
        items = prop_value.get(SCHEMA_ITEMS, {})

        if (
            isinstance(items, dict)
            and self._schema_type(items) == TYPE_OBJECT
            and SCHEMA_PROPERTIES in items
        ):
            # Array of simple objects - extract to definition
            item_def_name = f"{prop_name}Item"

            item_definition = {
                SCHEMA_TYPE: TYPE_OBJECT,
                SCHEMA_PROPERTIES: self._process_object_properties(
                    items[SCHEMA_PROPERTIES]
                ),
            }

            if SCHEMA_DESCRIPTION in items:
                item_definition[SCHEMA_DESCRIPTION] = items[SCHEMA_DESCRIPTION]

            extracted_definitions[item_def_name] = item_definition

            # Return array with $ref to definition
            array_property = {
                SCHEMA_TYPE: TYPE_ARRAY,
                SCHEMA_ITEMS: {REF_FIELD: f"#/definitions/{item_def_name}"},
            }

            # Ensure instruction field is present
            if "instruction" in prop_value:
                array_property["instruction"] = prop_value["instruction"]
            elif SCHEMA_DESCRIPTION in prop_value:
                array_property["instruction"] = prop_value[SCHEMA_DESCRIPTION]
            else:
                # Default instruction to "-" if not present
                array_property["instruction"] = "-"

            return array_property
        else:
            # Array of simple items - ensure instruction field is added
            result = deepcopy(prop_value)
            if result.get(SCHEMA_TYPE) == TYPE_ARRAY and "instruction" not in result:
                if SCHEMA_DESCRIPTION in result:
                    result["instruction"] = result[SCHEMA_DESCRIPTION]
                else:
                    result["instruction"] = "-"
            return result

    def _extract_complex_objects(self, properties: dict) -> tuple[dict, dict]:
        """
        Extract complex objects from flat nested schema properties.

        BDA Limitations (as of current version):
        - Nested objects within objects are not supported
        - Nested arrays within objects are not supported

        This method will skip complex nested structures that BDA cannot handle.
        TODO: When BDA supports nested structures, re-enable extraction of complex nested objects.

        Args:
            properties: Properties dict from flat nested schema

        Returns:
            tuple: (simple_properties, extracted_definitions)
                - simple_properties: Properties with complex objects replaced by $ref
                - extracted_definitions: Complex objects extracted to definitions
        """
        simple_properties = {}
        extracted_definitions = {}

        for prop_name, prop_value in properties.items():
            if not isinstance(prop_value, dict):
                # A property value that is not a schema object cannot be described
                # to BDA at all. Passing it through used to hand a `None` or a bare
                # string to `_process_flat_schema`, which failed the whole class
                # with a raw TypeError or AttributeError naming neither the class
                # nor the property.
                self._record_skipped_property(
                    prop_name,
                    "invalid_property_schema",
                    f"Property '{prop_name}' skipped - its value is "
                    f"{type(prop_value).__name__}, not a JSON Schema object",
                )
                continue

            prop_type = self._schema_type(prop_value) or "string"

            if prop_type == TYPE_OBJECT and SCHEMA_PROPERTIES in prop_value:
                # Check if this object has nested complex structures
                has_nested_complex = self._has_nested_complex_structures(
                    prop_value[SCHEMA_PROPERTIES]
                )

                if has_nested_complex:
                    # Skip objects with nested complex structures - BDA doesn't
                    # support them. Recorded, not just logged: this is a whole
                    # section leaving the extraction contract, and reporting the
                    # class as `success` with no warning is how a user lost one
                    # without being told.
                    self._record_skipped_property(
                        prop_name,
                        "nested_object",
                        f"Property '{prop_name}' skipped - BDA does not support "
                        f"objects nested inside objects",
                    )
                    continue

                # This is a simple object - extract to definitions
                definition_name = prop_name

                # Create the definition for this object
                object_definition = {
                    SCHEMA_TYPE: TYPE_OBJECT,
                    SCHEMA_PROPERTIES: self._process_object_properties(
                        prop_value[SCHEMA_PROPERTIES]
                    ),
                }

                # Preserve description if present
                if SCHEMA_DESCRIPTION in prop_value:
                    object_definition[SCHEMA_DESCRIPTION] = prop_value[
                        SCHEMA_DESCRIPTION
                    ]

                extracted_definitions[definition_name] = object_definition

                # Replace with $ref in simple properties
                simple_properties[prop_name] = {
                    REF_FIELD: f"#/definitions/{definition_name}"
                }

            elif prop_type == TYPE_ARRAY and SCHEMA_ITEMS in prop_value:
                # Check if array items are complex objects with nested structures
                items = prop_value.get(SCHEMA_ITEMS, {})
                if (
                    isinstance(items, dict)
                    and self._schema_type(items) == TYPE_OBJECT
                    and SCHEMA_PROPERTIES in items
                    and self._has_nested_complex_structures(items[SCHEMA_PROPERTIES])
                ):
                    # Skip arrays with complex nested item structures. Recorded for
                    # the same reason as the object case above: this is typically a
                    # whole line-items section, and it left silently.
                    self._record_skipped_property(
                        prop_name,
                        "nested_array",
                        f"Property '{prop_name}' skipped - BDA does not support "
                        f"arrays whose items nest further",
                    )
                    continue

                # Handle arrays using the dedicated array processor
                simple_properties[prop_name] = self._process_array_property(
                    prop_name, prop_value, extracted_definitions
                )
            else:
                # Simple property - keep as is
                simple_properties[prop_name] = prop_value

        return simple_properties, extracted_definitions

    def _has_nested_complex_structures(self, properties: dict) -> bool:
        """
        Check if properties contain nested complex structures (objects, or
        arrays other than an array of a scalar type).

        BDA doesn't support:
        - Objects within objects
        - Arrays of objects within objects

        Args:
            properties: Properties dict to check

        Returns:
            bool: True if nested complex structures are found
        """
        for prop_name, prop_value in properties.items():
            if not isinstance(prop_value, dict):
                continue

            prop_type = self._schema_type(prop_value) or "string"

            # Check for nested objects
            if prop_type == TYPE_OBJECT:
                logger.debug(f"Found nested object property '{prop_name}'")
                return True

            # Check for nested arrays. A primitive array is not one: it is kept
            # inside the definition (see _process_object_properties).
            if prop_type == TYPE_ARRAY and not self._is_primitive_array(prop_value):
                logger.debug(f"Found nested array property '{prop_name}'")
                return True

        return False

    def _add_bda_fields_to_schema(self, schema: dict) -> dict:
        """
        Add BDA fields (inferenceType, instruction) ONLY to leaf properties.
        Ensure array properties have instruction field but NOT inferenceType.

        Critical BDA requirements (based on working schemas):
        - Pure $ref properties: ONLY the $ref field (when inside definitions)
        - Object/array types: ONLY type and properties (NO description, inferenceType)
        - Array types: MUST have instruction field but NO inferenceType
        - Leaf types: type, inferenceType, instruction (NO description)

        Args:
            schema: Property or definition schema

        Returns:
            Schema with BDA fields, description removed
        """
        if not isinstance(schema, dict):
            return schema

        # Make deep copy to avoid mutation
        result = deepcopy(schema)

        # Remove description field - BDA doesn't use it (only instruction)
        original_description = result.pop(SCHEMA_DESCRIPTION, None)

        # Infer type from structure if missing
        if SCHEMA_TYPE not in result:
            if SCHEMA_PROPERTIES in result:
                result[SCHEMA_TYPE] = TYPE_OBJECT
                logger.debug("Inferred 'type': 'object' from properties")
            elif SCHEMA_ITEMS in result:
                result[SCHEMA_TYPE] = TYPE_ARRAY
                logger.debug("Inferred 'type': 'array' from items")
            else:
                result[SCHEMA_TYPE] = "string"  # Default for leaf properties

        prop_type = result.get(SCHEMA_TYPE)

        # Add BDA fields ONLY for leaf/primitive types
        if prop_type not in [TYPE_OBJECT, TYPE_ARRAY]:
            # This is a leaf property - use the dedicated helper
            return self._add_bda_fields_to_leaf_property(result, original_description)

        # Handle object types - process properties using helper method
        if prop_type == TYPE_OBJECT and SCHEMA_PROPERTIES in result:
            result[SCHEMA_PROPERTIES] = self._process_object_properties(
                result[SCHEMA_PROPERTIES]
            )

        # Handle array items (but don't add BDA fields to the array itself)
        if prop_type == TYPE_ARRAY and SCHEMA_ITEMS in result:
            # Special handling for $ref items - preserve the $ref structure
            items = result[SCHEMA_ITEMS]
            if isinstance(items, dict) and REF_FIELD in items:
                # For $ref items, just normalize the path and preserve the structure
                result[SCHEMA_ITEMS] = {
                    REF_FIELD: self._normalize_ref_path(items[REF_FIELD])
                }
            elif isinstance(items, dict):
                # For primitive items (string, number, etc.), keep only type
                item_type = items.get("type", "string")
                # Only process recursively if items has nested structure (object with properties)
                if items.get("type") == "object" and "properties" in items:
                    result[SCHEMA_ITEMS] = self._add_bda_fields_to_schema(items)
                else:
                    # For primitive types, keep only the type field
                    result[SCHEMA_ITEMS] = {"type": item_type}

            # Ensure array has instruction field but NO inferenceType
            if "instruction" not in result:
                if original_description:
                    result["instruction"] = original_description
                else:
                    result["instruction"] = "-"

            # Remove inferenceType if it was added (arrays should not have it)
            result.pop("inferenceType", None)

        return result

    def _check_for_updates(self, custom_class: dict, blueprint: dict):
        """
        Check if the custom_class JSON Schema differs from the existing blueprint.
        Transform both to Bedrock format and then compare.
        """
        # Parse the blueprint schema
        blueprint_schema = blueprint["schema"]
        if isinstance(blueprint_schema, str):
            blueprint_schema = json.loads(blueprint_schema)

        # Sanitize before transforming, exactly as the create and update paths
        # do: the blueprint being compared against was built from the sanitized
        # class, so comparing the unsanitized one reports a difference in every
        # renamed property name even when nothing changed (issue #1742).
        sanitized_class, _ = self._sanitize_property_names(deepcopy(custom_class))
        transformed_custom = self._transform_json_schema_to_bedrock_blueprint(
            sanitized_class
        )

        # Compare in the service's own dialect: the stored schema is what the
        # service holds, which for Textract Insights is not BDA's dialect.
        transformed_custom = self._to_service_schema(transformed_custom)

        # Use DeepDiff to compare the schemas
        diff = DeepDiff(blueprint_schema, transformed_custom, ignore_order=True)

        updates_found = bool(diff)

        if updates_found:
            logger.info("Schema changes detected between custom class and blueprint")
            # Log specific differences for debugging
            logger.info(f"Differences found: {diff}")

        return updates_found

    def _process_single_class(
        self, custom_class: dict, existing_blueprints: list
    ) -> dict:
        """
        Process a single document class (create or update blueprint).
        Thread-safe method designed for parallel execution.

        Note: This method does NOT associate blueprints with the BDA project to avoid
        race conditions. The association is done after all parallel processing completes.

        Args:
            custom_class: Document class schema to process
            existing_blueprints: List of existing blueprints for lookup

        Returns:
            dict: Status information with class, blueprint_arn, blueprint_version, status, direction, classes_modified, warnings
        """
        # One recording per invocation, entered before anything the transform
        # can reach. `_process_classes_parallel` runs this method on up to
        # BDA_SYNC_MAX_WORKERS threads, and the recording is bound to the calling
        # thread, so the class a dropped property is filed under can no longer be
        # whichever sibling assigned an instance attribute most recently.
        with self._recording_drops_for(None) as recording:
            try:
                blueprint_arn = custom_class.get("blueprint_arn", None)
                blueprint_name = custom_class.get("blueprint_name", None)
                docu_class = custom_class.get(
                    ID_FIELD, custom_class.get(X_AWS_IDP_DOCUMENT_TYPE, "")
                )

                # A blueprint name must match [a-zA-Z0-9-_]+, so a class id
                # carrying a space or punctuation has to be reduced before it goes
                # into one — otherwise CreateBlueprint fails with a raw
                # ValidationException for every affected class and the version is
                # left with a project and zero blueprints.
                bda_class_name = self._sanitize_class_name(docu_class)
                if not bda_class_name:
                    raise ValueError(
                        f"Document class '{docu_class}' has no characters that are "
                        f"valid in a BDA blueprint name ([a-zA-Z0-9-_]). Rename the "
                        f"class in your configuration before syncing to BDA."
                    )
                if bda_class_name != docu_class:
                    logger.warning(
                        "Class '%s' is not a valid BDA blueprint name component; "
                        "using '%s' for its blueprint name.",
                        docu_class,
                        bda_class_name,
                    )

                # Name the recording now that the class id is known, so every drop
                # below is attributed to it.
                recording.class_name = docu_class

                blueprint_class = to_blueprint_class(str(docu_class))
                if len(blueprint_class) > BDA_CLASS_MAX_LENGTH:
                    raise ValueError(
                        f"Document class '{docu_class}' is too long for BDA: a "
                        f"blueprint's class holds at most {BDA_CLASS_MAX_LENGTH} "
                        f"characters, and this one needs {len(blueprint_class)}"
                        + (
                            " once the characters BDA does not accept are escaped"
                            if blueprint_class != docu_class
                            else ""
                        )
                        + ". Use a shorter class name before syncing to BDA."
                    )

                skipped = self._skip_if_nothing_to_send(custom_class, recording)
                if skipped is not None:
                    return skipped

                blueprint_exists = self._blueprint_lookup(
                    existing_blueprints, docu_class
                )
                if blueprint_exists:
                    blueprint_arn = blueprint_exists.get("blueprintArn")
                    blueprint_name = blueprint_exists.get("blueprintName")

                classes_modified = False
                blueprint_version = None

                if blueprint_arn:
                    if blueprint_exists is None:
                        # `blueprint_arn` came from the class's own `blueprint_arn`
                        # key rather than from the lookup, so there is no blueprint to
                        # compare the schema against. Nothing in this repository writes
                        # that key, so this is unreached today; without the check the
                        # comparison below subscripts None and the class is reported
                        # failed with a bare TypeError.
                        raise ValueError(
                            f"Class '{docu_class}' names blueprint {blueprint_arn} in "
                            f"its own schema, but no blueprint for it is associated "
                            f"with the BDA project, so there is nothing to compare "
                            f"its schema against."
                        )
                    # Check for updates on existing blueprint
                    if self._check_for_updates(
                        custom_class=custom_class, blueprint=blueprint_exists
                    ):
                        # Sanitize the class before transformation
                        sanitized_class, name_mapping = self._sanitize_property_names(
                            deepcopy(custom_class)
                        )
                        if name_mapping:
                            custom_class.clear()
                            custom_class.update(sanitized_class)
                            classes_modified = True

                        blueprint_schema = (
                            self._transform_json_schema_to_bedrock_blueprint(
                                custom_class
                            )
                        )

                        self.blueprint_creator.update_blueprint(
                            blueprint_arn=blueprint_arn,
                            stage="LIVE",
                            schema=json.dumps(blueprint_schema),
                        )
                        # Create version but don't associate with project yet (to avoid race condition)
                        version_result = self.blueprint_creator.create_blueprint_version_without_project_update(
                            blueprint_arn=blueprint_arn
                        )
                        blueprint_version = version_result["blueprint"].get(
                            "blueprintVersion"
                        )
                        logger.info(f"Updated blueprint for class {docu_class}")

                else:
                    # Create new blueprint
                    sanitized_class, name_mapping = self._sanitize_property_names(
                        deepcopy(custom_class)
                    )
                    if name_mapping:
                        custom_class.clear()
                        custom_class.update(sanitized_class)
                        classes_modified = True

                    blueprint_name = (
                        f"{self.blueprint_name_prefix}-{bda_class_name}-"
                        f"{uuid.uuid4().hex[:8]}"
                    )
                    blueprint_schema = self._transform_json_schema_to_bedrock_blueprint(
                        custom_class
                    )

                    result = self.blueprint_creator.create_blueprint(
                        document_type="DOCUMENT",
                        blueprint_name=blueprint_name,
                        schema=json.dumps(blueprint_schema),
                    )
                    status = result["status"]
                    if status != "success":
                        raise Exception(f"Failed to create blueprint: {result}")

                    blueprint_arn = result["blueprint"]["blueprintArn"]
                    blueprint_name = result["blueprint"]["blueprintName"]

                    # Create version but don't associate with project yet (to avoid race condition)
                    version_result = self.blueprint_creator.create_blueprint_version_without_project_update(
                        blueprint_arn=blueprint_arn
                    )
                    blueprint_version = version_result["blueprint"].get(
                        "blueprintVersion"
                    )
                    logger.info(f"Created blueprint for class {docu_class}")

                # Collect the warnings this invocation recorded. Read from the
                # recording rather than filtered out of a shared list by class name:
                # the filter is what turned a drop labelled with a sibling's name into
                # a drop reported against no class at all.
                class_warnings = list(recording.drops)

                return {
                    "class": docu_class,
                    "status": "success",
                    "warnings": class_warnings,
                    "_internal": {
                        "blueprint_arn": blueprint_arn,
                        "blueprint_version": blueprint_version,
                        "classes_modified": classes_modified,
                    },
                }

            except Exception as e:
                class_name = (
                    custom_class.get(
                        ID_FIELD, custom_class.get(X_AWS_IDP_DOCUMENT_TYPE, "unknown")
                    )
                    if custom_class
                    else "unknown"
                )
                logger.error(f"Error processing class {class_name}: {e}")
                logger.error(f"Dump class {json.dumps(custom_class)}")
                return {
                    "class": class_name,
                    "status": "failed",
                    # Carry the reason with the result. Callers previously reported
                    # only a failed count, so a per-class cause (an API
                    # ValidationException, say) was visible only in CloudWatch.
                    "error": str(e),
                }

    def _skip_if_nothing_to_send(
        self, custom_class: dict, recording: _DropRecording
    ) -> Optional[dict]:
        """Skip a class whose blueprint would have no properties.

        CreateBlueprint rejects a blueprint with no properties — an empty
        ``properties``, none at all, or only ``definitions`` (measured). A class
        with no fields, or whose every field is dropped as unrepresentable, used to
        be sent anyway and reported failed with a bare ValidationException (issue
        #1755: three shipped preset classes). It is now not sent, and the result is
        a success carrying an ``empty_blueprint`` warning, on the same channel as a
        dropped property, together with the drops that emptied it. No blueprint is
        created or updated for it, so in replace mode a blueprint synced for it
        earlier is removed like that of a deleted class.

        The conversion here runs in its own recording, so when the class is *not*
        skipped its drops are not reported twice: the create or update path that
        follows runs the transform again and records them itself.

        Returns:
            The class's result if it is skipped, otherwise None.
        """
        with self._recording_drops_for(recording.class_name) as trial:
            trial.mirrored = False
            sanitized, _ = self._sanitize_property_names(deepcopy(custom_class))
            candidate = self._transform_json_schema_to_bedrock_blueprint(sanitized)
        if candidate.get(SCHEMA_PROPERTIES):
            return None
        recording.drops.extend(trial.drops)
        self._skipped_properties.extend(trial.drops)
        reason = (
            "it has no properties"
            if not trial.drops
            else "none of its properties can be represented in a BDA blueprint"
        )
        self._record_skipped_property(
            str(recording.class_name),
            EMPTY_BLUEPRINT_WARNING,
            f"Class '{recording.class_name}' was not sent to BDA: {reason}, and "
            f"BDA rejects a blueprint with no fields.",
        )
        return {
            "class": recording.class_name,
            "status": "success",
            "warnings": list(recording.drops),
        }

    def _process_classes_parallel(
        self, classess: list, existing_blueprints: list
    ) -> tuple:
        """
        Process multiple document classes in parallel using ThreadPoolExecutor.

        Args:
            classess: List of document class schemas to process
            existing_blueprints: List of existing blueprints for lookup

        Returns:
            tuple: (classess_status, blueprints_updated, classes_modified)
        """
        classess_status = []
        blueprints_updated = []
        blueprints_to_associate = []  # Collect blueprints to associate with project
        classes_modified = False
        status_lock = threading.Lock()

        # Submitted without copying the caller's context: the workers read only
        # values this instance captured in `__init__` (Region, configuration table
        # and manager). Anything added here that reads `deployment_env.getenv` must
        # enter `deployment_env.restored(...)` in each task, as discovery does.
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(
                    self._process_single_class, custom_class, existing_blueprints
                ): custom_class
                for custom_class in classess
            }

            for future in as_completed(futures):
                try:
                    result = future.result()
                    with status_lock:
                        # Include warnings in the status for reporting
                        status_entry = {
                            "status": result["status"],
                            "class": result["class"],
                        }
                        # Include warnings if present
                        if result.get("warnings"):
                            status_entry["warnings"] = result["warnings"]
                        if result.get("error"):
                            status_entry["error"] = result["error"]
                        classess_status.append(status_entry)

                        if result["status"] == "success" and "_internal" in result:
                            internal = result["_internal"]
                            blueprints_updated.append(internal["blueprint_arn"])
                            # Collect blueprint info for project association
                            blueprints_to_associate.append(
                                {
                                    "blueprintArn": internal["blueprint_arn"],
                                    "blueprintVersion": internal.get(
                                        "blueprint_version"
                                    ),
                                }
                            )
                            if internal.get("classes_modified"):
                                classes_modified = True
                except Exception as e:
                    logger.error(f"Thread execution error: {e}")

        # After all parallel processing is complete, update the BDA project once
        # This avoids race conditions from multiple threads updating the project simultaneously
        if blueprints_to_associate:
            logger.info(
                f"Associating {len(blueprints_to_associate)} blueprints with BDA project"
            )
            try:
                self.blueprint_creator.bulk_update_data_automation_project(
                    self._project_arn, blueprints_to_associate
                )
            except Exception as e:
                logger.error(
                    f"Error associating blueprints with project: {e}", exc_info=True
                )
                # The blueprints exist in the account but are absent from the
                # project's customOutputConfiguration, so BDA will not recognise
                # any of these document types. Every class was about to be
                # reported `success`, which is the one outcome that hides this: a
                # clean sync report and nothing extracting.
                for entry in classess_status:
                    if entry.get("status") == "success":
                        entry["status"] = "failed"
                        entry["error"] = (
                            "Blueprint created, but associating it with the BDA "
                            "project failed, so this document type will not be "
                            f"recognised: {e}"
                        )

        return classess_status, blueprints_updated, classes_modified

    def _convert_single_aws_blueprint(
        self, aws_blueprint: dict, existing_classes: list
    ) -> dict:
        """
        Convert a single AWS standard blueprint to custom blueprint.
        Thread-safe method designed for parallel execution.

        Note: This method does NOT associate blueprints with the BDA project to avoid
        race conditions. The association is done after all parallel processing completes.

        Args:
            aws_blueprint: AWS standard blueprint to convert
            existing_classes: List of existing custom classes

        Returns:
            dict: Conversion result with status, class, and internal data
        """
        try:
            blueprint_arn = aws_blueprint.get("blueprintArn", "")
            blueprint_name = aws_blueprint.get("blueprintName", "")
            blueprint_schema = aws_blueprint.get("schema")

            if isinstance(blueprint_schema, str):
                blueprint_schema = json.loads(blueprint_schema)
            if not isinstance(blueprint_schema, dict):
                # Named here rather than crashing on `.get` two lines down, which
                # reported the class failed with a bare AttributeError.
                raise ValueError(
                    f"Blueprint '{blueprint_name}' has no usable schema "
                    f"({type(blueprint_schema).__name__}), so it cannot be "
                    f"converted to an IDP document class."
                )

            docu_class = blueprint_schema.get("class", None)
            if isinstance(docu_class, str):
                docu_class = from_blueprint_class(docu_class)
            class_exists = False

            if docu_class:
                class_exists = any(
                    cls.get(ID_FIELD, cls.get(X_AWS_IDP_DOCUMENT_TYPE, ""))
                    == docu_class
                    for cls in existing_classes
                )

            if class_exists:
                return {
                    "status": "success",  # Treat skipped as success
                    "class": docu_class,
                    "_internal": {
                        "skipped": True,
                    },
                }

            # Normalize and transform
            blueprint_schema = self._normalize_aws_blueprint_schema(blueprint_schema)
            idp_class_schema = self.transform_bda_blueprint_to_idp_class_schema(
                blueprint_schema
            )
            docu_class = idp_class_schema.get(
                ID_FIELD, idp_class_schema.get(X_AWS_IDP_DOCUMENT_TYPE, "Document")
            )

            # Create new custom blueprint
            new_blueprint_name = (
                f"{self.blueprint_name_prefix}-"
                f"{self._sanitize_class_name(docu_class)}-{uuid.uuid4().hex[:8]}"
            )

            result = self.blueprint_creator.create_blueprint(
                document_type="DOCUMENT",
                blueprint_name=new_blueprint_name,
                schema=json.dumps(blueprint_schema),
            )

            status = result.get("status")
            if status != "success":
                raise Exception(f"Failed to create custom blueprint: {result}")

            new_blueprint_arn = result["blueprint"]["blueprintArn"]

            # Create version but don't associate with project yet (to avoid race condition)
            version_result = (
                self.blueprint_creator.create_blueprint_version_without_project_update(
                    blueprint_arn=new_blueprint_arn
                )
            )
            blueprint_version = version_result["blueprint"].get("blueprintVersion")

            return {
                "status": "success",
                "class": docu_class,
                "_internal": {
                    "idp_class_schema": idp_class_schema,
                    "new_blueprint_arn": new_blueprint_arn,
                    "blueprint_version": blueprint_version,
                    "aws_blueprint_arn": blueprint_arn,
                },
            }

        except Exception as e:
            blueprint_name = aws_blueprint.get("blueprintName", "unknown")
            logger.error(f"Error converting AWS blueprint {blueprint_name}: {e}")
            return {
                "status": "failed",
                "class": blueprint_name,
            }

    def _convert_aws_standard_blueprints_parallel(
        self, project_bda_blueprints: list, existing_classes: list
    ) -> dict:
        """
        Convert AWS standard blueprints to custom blueprints in parallel.

        Args:
            project_bda_blueprints: List of AWS standard blueprints
            existing_classes: List of existing custom classes

        Returns:
            dict: Conversion results with converted classes and status
        """
        converted_classes = []
        conversion_status = []
        new_custom_blueprint_arns = []
        blueprints_to_associate = []  # Collect blueprints to associate with project
        aws_blueprint_arns_to_remove = []
        status_lock = threading.Lock()

        with ThreadPoolExecutor(max_workers=min(3, self.max_workers)) as executor:
            futures = {
                executor.submit(
                    self._convert_single_aws_blueprint, aws_blueprint, existing_classes
                ): aws_blueprint
                for aws_blueprint in project_bda_blueprints
            }

            for future in as_completed(futures):
                try:
                    result = future.result()
                    with status_lock:
                        conversion_status.append(
                            {"status": result["status"], "class": result["class"]}
                        )
                        if result["status"] == "success" and "_internal" in result:
                            internal = result["_internal"]
                            if not internal.get("skipped", False):
                                converted_classes.append(internal["idp_class_schema"])
                                new_custom_blueprint_arns.append(
                                    internal["new_blueprint_arn"]
                                )
                                # Collect blueprint info for project association
                                blueprints_to_associate.append(
                                    {
                                        "blueprintArn": internal["new_blueprint_arn"],
                                        "blueprintVersion": internal.get(
                                            "blueprint_version"
                                        ),
                                    }
                                )
                                aws_blueprint_arns_to_remove.append(
                                    internal["aws_blueprint_arn"]
                                )
                except Exception as e:
                    logger.error(f"Thread execution error during conversion: {e}")

        # After all parallel processing is complete, update the BDA project once
        # This avoids race conditions from multiple threads updating the project simultaneously
        if blueprints_to_associate:
            logger.info(
                f"Associating {len(blueprints_to_associate)} converted blueprints with BDA project"
            )
            try:
                self.blueprint_creator.bulk_update_data_automation_project(
                    self._project_arn, blueprints_to_associate
                )
            except Exception as e:
                logger.error(
                    f"Error associating converted blueprints with project: {e}",
                    exc_info=True,
                )
                # Same reasoning as in `_process_classes_parallel`: the new custom
                # blueprints exist but are not in the project, so none of these
                # document types is recognised and reporting per-class success
                # would be the only sign the user ever saw.
                for entry in conversion_status:
                    if entry.get("status") == "success":
                        entry["status"] = "failed"
                        entry["error"] = (
                            "Converted blueprint created, but associating it with "
                            "the BDA project failed, so this document type will "
                            f"not be recognised: {e}"
                        )

        return {
            "converted_classes": converted_classes,
            "conversion_status": conversion_status,
            "new_custom_blueprint_arns": new_custom_blueprint_arns,
            "aws_blueprint_arns_to_remove": aws_blueprint_arns_to_remove,
        }

    def _blueprint_lookup(
        self, existing_blueprints: list, doc_class: str
    ) -> Optional[dict]:
        # Create a lookup dictionary for existing blueprints by name prefix.
        # The class id is sanitized the same way it is when a blueprint is
        # created, so lookup keeps matching the name that was actually used.
        _blueprint_prefix = (
            f"{self.blueprint_name_prefix}-{self._sanitize_class_name(doc_class)}"
        )
        logger.info(f"blueprint lookup using name {_blueprint_prefix}")
        for blueprint in existing_blueprints:
            blueprint_name = blueprint.get("blueprintName", "")
            if blueprint_name.startswith(_blueprint_prefix):
                return blueprint
        return None

    def _convert_aws_standard_blueprints_to_custom(self, version: str):
        """
        Convert all AWS standard blueprints in the project to custom blueprints.

        This method:
        1. Retrieves all AWS standard blueprints from the project
        2. Converts each to an IDP class schema (in parallel)
        3. Creates new custom blueprints from the schemas
        4. Removes AWS standard blueprints from the project
        5. Saves the new IDP classes to configuration
        Args:
            version: config version name
        Returns:
            dict: Status information with converted blueprints

        Raises:
            Exception: If conversion fails
        """
        if not version:
            raise ValueError("Converting AWS standard blueprints error missing version")

        logger.info(
            f"Converting AWS standard blueprints to custom blueprints for version {version}"
        )

        try:
            # Retrieve ALL blueprints including AWS standard ones
            project_bda_blueprints = self._retrieve_all_blueprints(
                self._project_arn, include_aws_standard=True
            )

            if not project_bda_blueprints:
                return []  # Return empty list for consistency

            # Get existing custom configuration
            config_item = self.config_manager.get_configuration(
                config_type="Config", version=version
            )
            existing_classes = (
                getattr(config_item, "classes", []) if config_item else []
            )

            # Convert blueprints in parallel
            conversion_results = self._convert_aws_standard_blueprints_parallel(
                project_bda_blueprints, existing_classes
            )

            converted_classes = conversion_results["converted_classes"]
            conversion_status = conversion_results["conversion_status"]
            aws_blueprint_arns_to_remove = conversion_results[
                "aws_blueprint_arns_to_remove"
            ]

            # Remove AWS standard blueprints from project if any were converted
            if aws_blueprint_arns_to_remove:
                logger.info(
                    f"Removing {len(aws_blueprint_arns_to_remove)} AWS standard blueprints from project version: {version}"
                )

                try:
                    response = self.blueprint_creator.list_blueprints(
                        self._project_arn, "LIVE"
                    )
                    current_blueprints = (response or {}).get("blueprints", [])

                    updated_blueprints = [
                        bp
                        for bp in current_blueprints
                        if bp.get("blueprintArn") not in aws_blueprint_arns_to_remove
                    ]

                    updated_config = {"blueprints": updated_blueprints}
                    self.blueprint_creator.update_project_with_custom_configurations(
                        self._project_arn,
                        customConfiguration=updated_config,
                    )

                except Exception as e:
                    logger.error(
                        f"Error removing AWS standard blueprints from project: {e}"
                    )

            # Save converted classes to custom configuration
            if converted_classes:
                all_classes = existing_classes + converted_classes
                self.config_manager.handle_update_custom_configuration(
                    custom_config={"classes": all_classes}, version=version
                )

            return {
                "status": "success",
                "converted_count": len(converted_classes),
                "conversion_details": conversion_status,
            }

        except Exception as e:
            logger.error(
                f"Error converting AWS standard blueprints: {e}", exc_info=True
            )
            raise Exception(f"Failed to convert AWS standard blueprints: {str(e)}")

    def create_blueprints_from_custom_configuration(
        self,
        version: str,
        sync_direction: str = "bidirectional",
        sync_mode: str = "replace",
    ):
        """
        Synchronize blueprints between BDA and IDP based on the specified direction.
        Uses parallel processing for improved performance.

        Args:
            version: config version
            sync_direction: Direction of synchronization
                - "bda_to_idp": Sync from BDA blueprints to IDP classes (read BDA, update IDP)
                - "idp_to_bda": Sync from IDP classes to BDA blueprints (read IDP, update BDA)
                - "bidirectional": Sync both directions (default, backward compatible)
            sync_mode: Mode of synchronization
                - "replace": Full replacement — target is aligned to match source exactly.
                  For bda_to_idp: IDP classes not in BDA are removed.
                  For idp_to_bda: BDA blueprints not in IDP are removed (current default behavior).
                - "merge": Additive merge — source items are added to target without removing existing items.
                  For bda_to_idp: BDA blueprints are added to IDP classes (existing classes kept).
                  For idp_to_bda: IDP classes are pushed to BDA (existing BDA-only blueprints kept).

        Returns:
            list: one status entry per document class processed. A replace-mode sync
            may additionally leave orphaned blueprints, which are **not** in that list
            — they belong to no class — and are reported on
            ``self.orphaned_blueprint_arns`` for the caller to surface.

        Raises:
            Exception: If blueprint creation fails
        """
        logger.info(
            f"Starting blueprint synchronization with direction: {sync_direction}, mode: {sync_mode}"
        )
        # Cleared per sync so a caller cannot read a previous sync's orphans as this
        # one's, and so a sync that leaves none says so.
        self.orphaned_blueprint_arns = []

        try:
            # Validate sync direction and mode
            valid_directions = ["bda_to_idp", "idp_to_bda", "bidirectional"]
            if sync_direction not in valid_directions:
                raise ValueError(
                    f"Invalid sync_direction: {sync_direction}. Must be one of {valid_directions}"
                )
            valid_modes = ["replace", "merge"]
            if sync_mode not in valid_modes:
                raise ValueError(
                    f"Invalid sync_mode: {sync_mode}. Must be one of {valid_modes}"
                )

            # Refused before the project is read or the profile written: a profile
            # that does not exist is not one with no classes (see
            # `missing_profile_refusal`).
            config_item = (
                self.config_manager.get_configuration(
                    config_type="Config", version=version
                )
                if version
                else None
            )
            if config_item is None:
                raise ValueError(missing_profile_message(version, sync_direction))
            classess = getattr(config_item, "classes", None) or []

            classess_status = []

            # ========================================================================
            # PHASE 1: BDA → IDP Synchronization
            # Convert BDA blueprints (including AWS standard) to IDP classes
            # ========================================================================
            if sync_direction in ["bda_to_idp", "bidirectional"]:
                # For explicit bda_to_idp direction, use the requested sync_mode.
                # For bidirectional, always use merge (legacy additive behavior) to preserve backward compatibility.
                effective_phase1_mode = (
                    sync_mode if sync_direction == "bda_to_idp" else "merge"
                )
                logger.info(
                    f"Phase 1: Synchronizing BDA blueprints to IDP classes (mode: {effective_phase1_mode})"
                )

                if effective_phase1_mode == "replace":
                    # REPLACE mode: BDA project is the source of truth for IDP classes.
                    # All BDA blueprints become IDP classes, IDP classes not in BDA are removed.
                    try:
                        # Retrieve ALL blueprints from the BDA project (including AWS standard)
                        all_project_blueprints = self._retrieve_all_blueprints(
                            self._project_arn, include_aws_standard=True
                        )

                        if all_project_blueprints:
                            # Convert all BDA blueprints to IDP class schemas
                            new_classes = []
                            for blueprint in all_project_blueprints:
                                try:
                                    blueprint_schema = blueprint.get("schema")
                                    if isinstance(blueprint_schema, str):
                                        blueprint_schema = json.loads(blueprint_schema)

                                    # Normalize and transform to IDP format
                                    blueprint_schema = (
                                        self._normalize_aws_blueprint_schema(
                                            blueprint_schema
                                        )
                                    )
                                    idp_class_schema = self.transform_bda_blueprint_to_idp_class_schema(
                                        blueprint_schema
                                    )
                                    docu_class = idp_class_schema.get(
                                        ID_FIELD,
                                        idp_class_schema.get(
                                            X_AWS_IDP_DOCUMENT_TYPE, "Document"
                                        ),
                                    )
                                    new_classes.append(idp_class_schema)
                                    classess_status.append(
                                        {"status": "success", "class": docu_class}
                                    )
                                    logger.info(
                                        f"Converted BDA blueprint to IDP class: {docu_class}"
                                    )
                                except Exception as e:
                                    blueprint_name = blueprint.get(
                                        "blueprintName", "unknown"
                                    )
                                    logger.error(
                                        f"Error converting blueprint {blueprint_name}: {e}"
                                    )
                                    classess_status.append(
                                        {"status": "failed", "class": blueprint_name}
                                    )

                            # Replace IDP classes entirely with the BDA-derived classes
                            if new_classes or not all_project_blueprints:
                                removed_classes = []
                                new_class_ids = {
                                    cls.get(
                                        ID_FIELD, cls.get(X_AWS_IDP_DOCUMENT_TYPE, "")
                                    )
                                    for cls in new_classes
                                }
                                for old_cls in classess:
                                    old_id = old_cls.get(
                                        ID_FIELD,
                                        old_cls.get(X_AWS_IDP_DOCUMENT_TYPE, ""),
                                    )
                                    if old_id not in new_class_ids:
                                        removed_classes.append(old_id)

                                if removed_classes:
                                    logger.info(
                                        f"Replace mode: Removing {len(removed_classes)} IDP classes not in BDA: {removed_classes}"
                                    )

                                classess = new_classes
                                self.config_manager.handle_update_custom_configuration(
                                    custom_config={"classes": classess}, version=version
                                )
                                logger.info(
                                    f"Replaced IDP classes with {len(new_classes)} classes from BDA"
                                )

                                # Refresh config_item for Phase 2
                                config_item = self.config_manager.get_configuration(
                                    config_type="Config", version=version
                                )
                        else:
                            # No blueprints in BDA project — clear all IDP classes
                            logger.info(
                                "Replace mode: No blueprints in BDA project, clearing IDP classes"
                            )
                            classess = []
                            self.config_manager.handle_update_custom_configuration(
                                custom_config={"classes": classess}, version=version
                            )
                            config_item = self.config_manager.get_configuration(
                                config_type="Config", version=version
                            )

                    except Exception as e:
                        # Raised, not logged. Replace mode aligns IDP to BDA, so
                        # everything left in this block either read the project or
                        # wrote the aligned class list; a failure in either means
                        # the alignment did not happen. Reporting success for it
                        # left the user with the pre-sync classes and no sign that
                        # the sync they asked for had not run.
                        logger.error(
                            f"Error during replace-mode BDA→IDP sync: {e}",
                            exc_info=True,
                        )
                        raise

                else:
                    # MERGE mode: Add BDA blueprints to IDP classes without removing existing ones.
                    # This is the original/legacy behavior.
                    try:
                        conversion_result = (
                            self._convert_aws_standard_blueprints_to_custom(
                                version=version
                            )
                        )

                        if (
                            conversion_result
                            and conversion_result.get("converted_count", 0) > 0
                        ):
                            logger.info(
                                f"Converted {conversion_result.get('converted_count', 0)} AWS standard blueprints"
                            )
                            # Refresh classes list as new classes were added
                            config_item = self.config_manager.get_configuration(
                                config_type="Config", version=version
                            )
                            classess_status.extend(
                                conversion_result.get("conversion_details", [])
                            )

                    except Exception as e:
                        logger.error(f"Error converting AWS standard blueprints: {e}")

            # ========================================================================
            # PHASE 2: IDP → BDA Synchronization
            # Create/update BDA blueprints from IDP classes (in parallel)
            # ========================================================================
            blueprints_updated = []
            classes_modified = False

            if sync_direction in ["idp_to_bda", "bidirectional"]:
                logger.info(
                    f"Phase 2: Synchronizing IDP classes to BDA blueprints (mode: {sync_mode})"
                )

                # Retrieve all blueprints for this project. A read failure raises
                # rather than answering `[]`: an empty view here makes every
                # existing blueprint invisible to `_blueprint_lookup`, so the sync
                # would create a second blueprint for every class.
                existing_blueprints = self._retrieve_all_blueprints(self._project_arn)

                if not config_item:
                    return []  # Return empty list for consistency

                # version is stored as sparse so it wont have class for default clone versions
                # Let empty versions proceed to _synchronize_deletes to clear BDA

                # Process classes in parallel
                status, updated, modified = self._process_classes_parallel(
                    classess, existing_blueprints
                )
                classess_status.extend(status)
                blueprints_updated.extend(updated)
                classes_modified = classes_modified or modified

                # Synchronize deletes only in replace mode (remove BDA blueprints not in IDP)
                # In merge mode, keep existing BDA-only blueprints alive
                if sync_mode == "replace":
                    # A blueprint that could not be deleted is already out of the
                    # project by the time the delete is attempted, so nothing
                    # project-scoped will offer it again and only the orphaned-blueprint
                    # cleanup will remove it. Recorded for the caller to surface: a
                    # failure that reaches only CloudWatch is a failure the user who
                    # asked for the sync never learns about.
                    self.orphaned_blueprint_arns = self._synchronize_deletes(
                        existing_blueprints=existing_blueprints,
                        blueprints_updated=blueprints_updated,
                    )
                    # The record is what lets the cleanup tell this stack's
                    # orphan from another stack's of the same name prefix.
                    self._record_orphaned_blueprints(
                        f"{self._tracking_prefix()}{version}",
                        self.orphaned_blueprint_arns,
                    )
                else:
                    logger.info(
                        "Merge mode: Skipping blueprint deletion — existing BDA-only blueprints will be kept"
                    )

                # Remove any remaining AWS standard blueprints from the project
                # so the project only contains custom blueprints matching the IDP config
                self._remove_aws_standard_blueprints_from_project()

            # Save the classes back if property names had to be sanitized for BDA.
            # Classes gained from BDA are written by the phase-1 branches above.
            if classes_modified:
                logger.info("Saving classes whose property names were sanitized")
                self.config_manager.handle_update_custom_configuration(
                    custom_config={"classes": classess}, version=version
                )

            return classess_status

        except Exception as e:
            logger.error(f"Error processing blueprint creation: {e}", exc_info=True)
            raise Exception(f"Failed to process blueprint creation: {str(e)}")

    def delete_project(self, project_arn: str) -> bool:
        """
        Delete a BDA project and clean up its tracking entry in DynamoDB.

        This is used when deleting a config version that has a linked BDA project.
        It deletes the BDA project from AWS and removes the DynamoDB tracking entry.

        Args:
            project_arn: The ARN of the BDA project to delete

        Returns:
            True if deletion was successful, False otherwise
        """
        import boto3

        try:
            logger.info(f"Deleting BDA project: {project_arn}")

            # Delete the project from the service that owns it, which is read
            # from the ARN rather than assumed to be this service's.
            owner = backend_for_project_arn(project_arn)
            if owner != getattr(self, "backend", None):
                self.backend = owner
                self.blueprint_creator = (
                    TextractInsightsBlueprintCreator(region=self.region)
                    if owner == BACKEND_TEXTRACT_INSIGHTS
                    else BDABlueprintCreator(region=self.region)
                )
            self.blueprint_creator.delete_project(project_arn)
            logger.info(f"Successfully deleted BDA project from AWS: {project_arn}")

            # Clean up DynamoDB tracking entry
            configuration_table_name = self.configuration_table_name
            if configuration_table_name:
                try:
                    # See get_or_create_project_for_version: a direct read of the
                    # ConfigurationTable needs the region as much as one through
                    # ConfigurationManager does.
                    dynamodb = boto3.resource("dynamodb", region_name=self.region)
                    table = dynamodb.Table(configuration_table_name)
                    # Find and delete BdaProject# entries that reference this ARN.
                    # Must paginate: DynamoDB bounds the 1MB page by items
                    # EXAMINED, not items matching FilterExpression, so a single
                    # call can miss the very entry being cleaned up and leave an
                    # orphaned tracking row pointing at a deleted BDA project.
                    scan_kwargs = {
                        "FilterExpression": "begins_with(Configuration, :prefix)",
                        "ExpressionAttributeValues": {
                            ":prefix": self._tracking_prefix()
                        },
                    }
                    while True:
                        response = table.scan(**scan_kwargs)
                        for item in response.get("Items", []):
                            if item.get("ProjectArn") == project_arn:
                                table.delete_item(
                                    Key={"Configuration": item["Configuration"]}
                                )
                                logger.info(
                                    f"Deleted DynamoDB tracking entry: {item['Configuration']}"
                                )
                        last_key = response.get("LastEvaluatedKey")
                        if not last_key:
                            break
                        scan_kwargs["ExclusiveStartKey"] = last_key
                except Exception as db_e:
                    logger.warning(
                        f"Failed to clean up DynamoDB tracking for {project_arn}: {db_e}"
                    )

            return True

        except Exception as e:
            logger.error(f"Failed to delete BDA project {project_arn}: {e}")
            return False

    def _recorded_ownership(self):
        """What this stack's configuration table records as its own: the
        projects it created (``ProjectArn`` of every tracking row of this
        service) and the blueprints a replace-mode sync removed from one of them
        but could not delete (``OrphanedBlueprintArns``), each mapped to the rows
        that record it. Consistent reads; raises when the table cannot be read.
        """
        prefix = self._tracking_prefix()
        projects: Dict[str, List[str]] = {}
        orphans: Dict[str, List[str]] = {}
        scan_kwargs: Dict[str, Any] = {
            "ConsistentRead": True,
            "FilterExpression": "begins_with(#c, :p)",
            "ExpressionAttributeNames": {"#c": "Configuration"},
            "ExpressionAttributeValues": {":p": prefix},
        }
        while True:
            response = self.config_manager.table.scan(**scan_kwargs)
            for item in response.get("Items", []):
                key = str(item.get("Configuration") or "")
                if not key.startswith(prefix):
                    continue
                if item.get("ProjectArn"):
                    projects.setdefault(str(item["ProjectArn"]), []).append(key)
                for arn in item.get(ORPHANED_BLUEPRINTS_ATTRIBUTE) or ():
                    orphans.setdefault(str(arn), []).append(key)
            last_key = response.get("LastEvaluatedKey")
            if not isinstance(last_key, dict) or not last_key:
                return projects, orphans
            scan_kwargs["ExclusiveStartKey"] = last_key

    def _record_orphaned_blueprints(self, key: str, arns: list) -> None:
        """Record on tracking row ``key`` the blueprints removed from this
        stack's project but not deleted, which is what lets
        ``cleanup_orphaned_blueprints`` tell them apart from another stack's.

        Only when the row records the project this service runs against, so a
        profile linked to a project this stack did not create records nothing.
        Never raises: the ARNs have already been reported to the caller.
        """
        if not arns:
            return
        try:
            self.config_manager.table.update_item(
                Key={"Configuration": key},
                UpdateExpression="ADD #o :a",
                ConditionExpression="ProjectArn = :p",
                ExpressionAttributeNames={"#o": ORPHANED_BLUEPRINTS_ATTRIBUTE},
                ExpressionAttributeValues={
                    ":a": set(arns),
                    ":p": self._project_arn,
                },
            )
        except Exception as e:  # noqa: BLE001 - reported, the sync result stands
            logger.warning(
                f"Could not record the orphaned blueprints {arns} on {key}, so "
                f"the orphaned-blueprint cleanup will not delete them: {e}"
            )

    def _forget_orphaned_blueprint(self, arn: str, rows: List[str]) -> None:
        for key in rows:
            try:
                self.config_manager.table.update_item(
                    Key={"Configuration": key},
                    UpdateExpression="DELETE #o :a",
                    ExpressionAttributeNames={"#o": ORPHANED_BLUEPRINTS_ATTRIBUTE},
                    ExpressionAttributeValues={":a": {arn}},
                )
            except Exception as e:  # noqa: BLE001 - a stale record deletes nothing
                logger.warning(f"Could not clear {arn} from {key}: {e}")

    @staticmethod
    def _cleanup_answer(success: bool, message: str, **extra: Any) -> dict:
        answer = {
            "success": success,
            "message": message,
            "deleted_count": 0,
            "failed_count": 0,
            "details": [],
        }
        answer.update(extra)
        return answer

    def cleanup_orphaned_blueprints(self, version: str) -> dict:
        """Delete the blueprints this stack owns that profile ``version``'s
        classes no longer account for.

        A blueprint is deleted only when all of these hold (#3101):

        * this stack owns it: the profile's project is one this stack's
          configuration table records and that project associates it, or a
          replace-mode sync recorded it as removed from such a project but not
          deleted (``OrphanedBlueprintArns`` on the tracking row);
        * its name starts with ``<stack>-`` and it is not AWS-managed;
        * no class of the profile accounts for it;
        * no other project in the account associates it, in either stage.

        A name prefix alone is not ownership: ``<stack>-`` also starts every
        blueprint of a stack whose name extends this one (``IDP1`` and
        ``IDP1-TF``). Whatever cannot be read deletes nothing.

        Args:
            version: config version name
        Returns:
            dict: Status information with deleted_count, failed_count, and details
        """
        prefix = self.blueprint_name_prefix
        logger.info(f"Starting orphaned blueprint cleanup for stack {prefix}")
        if not prefix:
            return self._cleanup_answer(
                False,
                "The stack name is not known, so this stack's blueprints cannot "
                "be told apart; no blueprint was deleted",
            )

        try:
            # 0. The profile whose classes decide what is kept. Read first, so a
            #    profile that does not exist is refused before anything else is
            #    read or written; read as an empty class list it deleted every
            #    blueprint the stack owns.
            config_item = (
                self.config_manager.get_configuration(
                    config_type="Config", version=version
                )
                if version
                else None
            )
            if config_item is None:
                refusal = missing_profile_message(version, "cleanup_orphaned")
                logger.warning(f"Rejecting orphaned blueprint cleanup: {refusal}")
                return self._cleanup_answer(False, refusal)

            # 1. Ownership, from this stack's own records. A failed read raises
            #    into the "Cleanup failed" answer below.
            projects, recorded_orphans = self._recorded_ownership()
            project_arn = self.dataAutomationProjectArn
            candidates: Dict[str, Any] = {}
            project_blueprints: List[Dict[str, Any]] = []
            if project_arn and project_arn in projects:
                listing = (
                    self.blueprint_creator.list_blueprints(project_arn, "LIVE") or {}
                )
                project_blueprints = list(listing.get("blueprints") or [])
                for item in project_blueprints:
                    if item.get("blueprintArn"):
                        candidates[item["blueprintArn"]] = item.get("blueprintVersion")
            elif project_arn:
                # A profile can link any project in the account, so this one's
                # blueprints cannot be told apart from another stack's. Said
                # rather than answered as "nothing to clean up".
                logger.info(
                    f"Project {project_arn} is not one stack {prefix} recorded, so "
                    "none of its blueprints is a candidate"
                )
                return self._cleanup_answer(
                    False,
                    f"The profile's project {project_arn} was not created by this "
                    "stack, so its blueprints were not examined and none was "
                    "deleted. Delete that project's orphaned blueprints yourself",
                )
            for arn in recorded_orphans:
                candidates.setdefault(arn, None)

            if not candidates:
                return self._cleanup_answer(True, "No orphaned blueprints found")

            # 2. Names: `<stack>-`, read from the account listing (strict, so a
            #    failed listing is a failed cleanup rather than no orphans).
            named = {
                bp.get("blueprintArn"): bp
                for bp in self.blueprint_creator.list_all_blueprints_with_prefix(
                    f"{prefix}-", strict=True
                )
                or []
                if bp and bp.get("blueprintArn")
            }
            # 3. The profile's classes (read in step 0), sanitized as the creation
            #    path does, or a class whose id needed sanitizing would never match
            #    its own blueprint and cleanup would delete a live one.
            current_classes = getattr(config_item, "classes", None) or []
            expected_prefixes = set()
            for cls in current_classes:
                doc_class = cls.get(ID_FIELD, cls.get(X_AWS_IDP_DOCUMENT_TYPE, ""))
                if doc_class:
                    expected_prefixes.add(
                        f"{prefix}-{self._sanitize_class_name(doc_class)}"
                    )
            logger.info(
                f"Found {len(expected_prefixes)} expected class prefixes from IDP config"
            )

            orphaned_blueprints = []
            for arn, project_version in candidates.items():
                blueprint = named.get(arn)
                if not blueprint or AWS_MANAGED_BLUEPRINT_MARKER in arn:
                    continue
                name = blueprint.get("blueprintName", "")
                if any(name.startswith(p) for p in expected_prefixes):
                    continue
                orphaned_blueprints.append(
                    {
                        "blueprintArn": arn,
                        "blueprintName": name,
                        "blueprintVersion": blueprint.get("blueprintVersion")
                        or project_version
                        or "1",
                    }
                )

            # 4. A blueprint any other project in the account associates, in
            #    either stage, is not an orphan whatever the profile says. When
            #    that cannot be read, nothing is deleted.
            if orphaned_blueprints:
                try:
                    in_use = self.blueprint_creator.blueprints_associated_by_projects(
                        except_live_of=project_arn if project_arn in projects else None
                    )
                except Exception as e:  # noqa: BLE001 - fail closed
                    logger.warning(
                        f"Could not read which blueprints the other projects use: {e}"
                    )
                    return self._cleanup_answer(
                        False,
                        "Could not read which blueprints the other projects use, "
                        "so no blueprint was deleted",
                    )
                orphaned_blueprints = [
                    bp for bp in orphaned_blueprints if bp["blueprintArn"] not in in_use
                ]

            logger.info(
                f"Found {len(orphaned_blueprints)} orphaned blueprints to delete"
            )
            if not orphaned_blueprints:
                return self._cleanup_answer(True, "No orphaned blueprints found")

            # 5. Remove them from the profile's project first: BDA refuses to
            #    delete an associated blueprint. The listing read in step 1 is
            #    the one the candidates came from, so it is the one rewritten.
            orphaned_arns = {bp["blueprintArn"] for bp in orphaned_blueprints}
            if project_arn and project_arn in projects:
                try:
                    updated_blueprints = [
                        bp
                        for bp in project_blueprints
                        if bp.get("blueprintArn") not in orphaned_arns
                    ]
                    if len(updated_blueprints) < len(project_blueprints):
                        logger.info(
                            f"Removing {len(project_blueprints) - len(updated_blueprints)} orphaned blueprints from project"
                        )
                        self.blueprint_creator.update_project_with_custom_configurations(
                            project_arn,
                            customConfiguration={"blueprints": updated_blueprints},
                        )
                except Exception as e:
                    logger.warning(
                        f"Could not update project to remove orphaned blueprints: {e}"
                    )

            # 6. Delete them.
            deleted_count = 0
            failed_count = 0
            details = []
            for blueprint in orphaned_blueprints:
                blueprint_arn = blueprint["blueprintArn"]
                blueprint_name = blueprint["blueprintName"]
                entry = {"name": blueprint_name, "arn": blueprint_arn}
                try:
                    success = self.blueprint_creator.delete_blueprint(
                        blueprint_arn, blueprint["blueprintVersion"]
                    )
                except Exception as e:
                    success = False
                    entry["error"] = str(e)
                    logger.error(
                        f"Failed to delete orphaned blueprint {blueprint_name}: {e}"
                    )
                if success:
                    deleted_count += 1
                    details.append({**entry, "status": "deleted"})
                    logger.info(f"Deleted orphaned blueprint: {blueprint_name}")
                    if blueprint_arn in recorded_orphans:
                        self._forget_orphaned_blueprint(
                            blueprint_arn, recorded_orphans[blueprint_arn]
                        )
                else:
                    failed_count += 1
                    details.append({**entry, "status": "failed"})
                    if project_arn and project_arn in projects:
                        # Out of the project now, so only the record ties it to
                        # this stack for the next cleanup.
                        for key in projects[project_arn]:
                            self._record_orphaned_blueprints(key, [blueprint_arn])

            message = f"Deleted {deleted_count} orphaned blueprints"
            if failed_count > 0:
                message += f", {failed_count} failed"

            return {
                "success": failed_count == 0,
                "message": message,
                "deleted_count": deleted_count,
                "failed_count": failed_count,
                "details": details,
            }

        except Exception as e:
            logger.error(f"Error during orphaned blueprint cleanup: {e}", exc_info=True)
            return self._cleanup_answer(False, f"Cleanup failed: {str(e)}")

    def _remove_aws_standard_blueprints_from_project(self):
        """
        Remove AWS standard blueprints from the BDA project's custom output configuration.

        When syncing IDP → BDA, the project should only contain custom blueprints
        that match the IDP config. AWS standard blueprints (with 'aws:blueprint' in ARN)
        that were added during initial project creation should be disassociated.
        """
        try:
            response = self.blueprint_creator.list_blueprints(self._project_arn, "LIVE")
            all_project_blueprints = (response or {}).get("blueprints", [])

            # Filter out AWS standard blueprints
            custom_only = [
                bp
                for bp in all_project_blueprints
                if "aws:blueprint" not in bp.get("blueprintArn", "")
            ]

            removed_count = len(all_project_blueprints) - len(custom_only)
            if removed_count > 0:
                logger.info(
                    f"Removing {removed_count} AWS standard blueprints from project"
                )
                self.blueprint_creator.update_project_with_custom_configurations(
                    self._project_arn,
                    customConfiguration={"blueprints": custom_only},
                )
            else:
                logger.debug("No AWS standard blueprints to remove from project")

        except Exception as e:
            logger.warning(
                f"Failed to remove AWS standard blueprints from project: {e}"
            )

    def _synchronize_deletes(self, existing_blueprints, blueprints_updated) -> list:
        """Delete this stack's blueprints that the IDP configuration no longer has.

        Returns:
            list: the ARNs that could not be deleted. They have already been
            removed from the project — BDA refuses to delete an associated
            blueprint, so disassociation has to come first — which means a
            failure here leaves an orphan that the project-scoped retrieval can no
            longer see. The caller records them on the tracking row
            (``_record_orphaned_blueprints``), which is how
            ``cleanup_orphaned_blueprints`` finds them, and they are returned and
            logged rather than discarded.
        """
        # remove all blueprints which are not in custom class
        blueprints_to_delete = []
        blueprints_arn_to_delete = []
        for blueprint in existing_blueprints:
            blueprint_name = blueprint.get("blueprintName", "")
            blueprint_arn = blueprint.get("blueprintArn", "")
            if blueprint_arn in blueprints_updated:
                continue
            # `<stack>-`: the bare stack name also starts another stack's.
            if self.blueprint_name_prefix and blueprint_name.startswith(
                f"{self.blueprint_name_prefix}-"
            ):
                # delete detected - remove the blueprint
                blueprints_to_delete.append(blueprint)
                blueprints_arn_to_delete.append(blueprint_arn)

        failed_arns = []
        if len(blueprints_to_delete) > 0:
            # remove the blueprints marked for deletion for the project first before deleting them.
            response = self.blueprint_creator.list_blueprints(self._project_arn, "LIVE")
            custom_configurations = (response or {}).get("blueprints", [])
            new_custom_configurations = []
            for custom_blueprint in custom_configurations:
                if custom_blueprint.get("blueprintArn") not in blueprints_arn_to_delete:
                    new_custom_configurations.append(custom_blueprint)
            new_custom_configurations = {"blueprints": new_custom_configurations}
            self.blueprint_creator.update_project_with_custom_configurations(
                self._project_arn,
                customConfiguration=new_custom_configurations,
            )

            # One try per iteration. A single try around the whole loop let the
            # first failure abandon every later orphan, and they are already
            # disassociated by the rewrite above, so nothing project-scoped would
            # offer to delete them again.
            for _blueprint_delete in blueprints_to_delete:
                arn = _blueprint_delete.get("blueprintArn")
                try:
                    # `delete_blueprint` reports failure by returning False rather
                    # than raising, so the return value is what has to be read.
                    deleted = self.blueprint_creator.delete_blueprint(
                        arn,
                        _blueprint_delete.get("blueprintVersion"),
                    )
                except Exception as e:
                    logger.error(f"Error deleting blueprint {arn}: {e}")
                    deleted = False
                if not deleted:
                    failed_arns.append(arn)

            if failed_arns:
                logger.error(
                    f"{len(failed_arns)} blueprint(s) were removed from the project "
                    f"but could not be deleted, and are now orphaned: {failed_arns}. "
                    f"Run the orphaned-blueprint cleanup to remove them."
                )

        return failed_arns


#: The name ``BlueprintService`` had before Blueprint mode served two services.
BdaBlueprintService = BlueprintService
