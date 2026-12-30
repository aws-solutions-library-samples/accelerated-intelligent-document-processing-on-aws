# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from __future__ import annotations

import boto3
import datetime
import gzip
import hashlib
import json
import secrets
import time
from typing import Callable, Dict, Any, Optional, Sequence, Tuple, Union, List
from botocore.exceptions import ClientError
import logging
from dataclasses import dataclass
from boto3.dynamodb.types import Binary

from idp_common.aws_retry import DYNAMODB_RETRY_CONFIG
from idp_common.ddb_numbers import coerce_int

from .models import (
    IDPConfig,
    SchemaConfig,
    PricingConfig,
    ModelConfigLimitsConfig,
    ConfigurationRecord,
    ConfigMetadata,
    STORED_PRICING_CONTEXT,
)
from .merge_utils import (
    deep_update,
    get_diff_dict,
    model_region_findings,
    overlay_pricing_rows,
)
from .constants import (
    ACTIVE_POINTER_KEY,
    CONFIG_TYPE_CUSTOM_PRICING,
    CONFIG_TYPE_DEFAULT_PRICING,
    CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS,
    CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS,
    CONFIG_TYPE_SCHEMA,
    CONFIG_TYPE_CONFIG,
    RESERVED_VERSION_NAMES,
    STACK_MANAGED_PROFILE_NAMES,
    VALID_CONFIG_TYPES,
    DEFAULT_VERSION,
    PRE_HISTORY_NOTES,
)
from .flags import blueprint_mode_value, flag_is_true
from .revisions import ConfigRevisionStore, RevisionNotRecordedError

logger = logging.getLogger(__name__)


class ConfigurationValidationError(ValueError):
    """A configuration write breaks a rule checked at the write boundary.

    Raised for cross-field rules that are deliberately not model validators, so a
    stored configuration that breaks them still loads.
    """


class ConfigurationConflictError(RuntimeError):
    """A profile changed between this operation's read and its write.

    Every profile write is a read-modify-write: the stored configuration is read,
    the change is applied and checked (the write guard, the cross-field rules),
    and the whole configuration is written back. The write is conditional on the
    profile still being the one that was read, so a concurrent save can neither be
    lost nor be judged against a configuration it did not replace. Operations that
    can re-apply their change to the newer configuration retry; this is raised
    when they still could not, and the caller should reload and retry.
    """


@dataclass(frozen=True)
class ProfileToken:
    """What a profile head looked like when an operation read it.

    ``exists`` is False for a profile with no head item. ``updated_at`` is the
    head's ``UpdatedAt``, which every configuration write sets.
    """

    exists: bool
    updated_at: Optional[str] = None

    def matches(self, head: Optional[Dict[str, Any]]) -> bool:
        if head is None:
            return not self.exists
        return self.exists and head.get("UpdatedAt") == self.updated_at


#: Called before every configuration-profile save with
#: ``(config before the write or None, config about to be saved, profile)``.
#: It raises to refuse the write. ``handle_update_custom_configuration`` and
#: ``restore_revision`` accept one.
WriteGuard = Callable[[Optional[IDPConfig], IDPConfig, str], None]

# Marker field added to full-format config versions in DynamoDB
_FULL_CONFIG_MARKER = "_config_format"
_FULL_CONFIG_VALUE = "full"

# Compressed storage markers and fields
_COMPRESSED_STORAGE_MARKER = "_config_storage"
_COMPRESSED_STORAGE_VALUE = "compressed"
_COMPRESSED_DATA_FIELD = "_compressed_config"

# DynamoDB metadata fields that are stored as top-level attributes (not compressed)
_DYNAMODB_METADATA_FIELDS = {
    "Configuration",
    "CreatedAt",
    "UpdatedAt",
    "IsActive",
    "Description",
    "BdaProjectArn",
    "BdaSyncStatus",
    "BdaLastSyncedAt",
    "Managed",
    "LatestRevision",
    "PublishedRevision",
    # Whether the profile is hook-only (model_routing.require_lambda_hook), copied
    # from the configuration on every write so the profile list can show it
    # without decompressing every profile.
    "RequireLambdaHook",
}

# Head-item attributes that are maintained by targeted update_item calls rather
# than by to_dynamodb_item(). put_item replaces the whole item, so these must be
# read back and re-attached on every write or they would be silently dropped.
_PRESERVED_HEAD_FIELDS = (
    "BdaProjectArn",
    "BdaSyncStatus",
    "BdaLastSyncedAt",
    "LatestRevision",
    "PublishedRevision",
)

# Head-item attributes a profile write is conditional on. `UpdatedAt` changes on
# every configuration write; the rest are written by targeted updates (the
# revision counters, the BDA link, `IsActive`) and are copied onto the item a
# write puts, so the put must fail rather than restore a value that moved after
# it was read. Without that a concurrent revision cut's counter increment was
# rolled back and the next cut reused its number.
_HEAD_GUARD_FIELDS = ("UpdatedAt", "IsActive") + _PRESERVED_HEAD_FIELDS

# How many times a head write re-reads and retries when only a targeted field
# (a counter, the BDA link, `IsActive`) moved under it, and how many times an
# operation that can re-apply its change does so after a concurrent save.
_HEAD_WRITE_ATTEMPTS = 5
_PROFILE_WRITE_ATTEMPTS = 3

#: How many times a discovery job saves into a profile that concurrent saves keep
#: changing before it fails. Discovery of several documents at once is the normal
#: workflow and its jobs merge into one profile, so contention is expected; the
#: attempts are spaced by `sleep_before_conflict_retry` so writers that collided
#: do not collide again on the next attempt.
DISCOVERY_SAVE_ATTEMPTS = 6
_CONFLICT_BACKOFF_BASE_SECONDS = 0.2
_CONFLICT_BACKOFF_CAP_SECONDS = 5.0
_backoff_random = secrets.SystemRandom()


def conflict_backoff_seconds(attempt: int) -> float:
    """The wait after failed attempt `attempt` (1-based): full-jitter exponential.

    Uniform between zero and ``base * 2 ** (attempt - 1)``, the ceiling capped at
    `_CONFLICT_BACKOFF_CAP_SECONDS`.
    """
    ceiling = min(
        _CONFLICT_BACKOFF_CAP_SECONDS,
        _CONFLICT_BACKOFF_BASE_SECONDS * (2 ** max(0, attempt - 1)),
    )
    return _backoff_random.uniform(0.0, ceiling)


def sleep_before_conflict_retry(attempt: int) -> None:
    """Wait before retrying a save that lost to a concurrent one (see above)."""
    time.sleep(conflict_backoff_seconds(attempt))

# DynamoDB item size limit (400KB) with safety margin
_DYNAMODB_ITEM_SIZE_LIMIT = 400 * 1024
_DYNAMODB_ITEM_SIZE_WARNING = 350 * 1024  # Warn at 350KB

# Minimum number of top-level keys expected in a full IDP config
_MIN_FULL_CONFIG_KEYS = 4

EXPIRED_REVISION_REMEDY = (
    "If it is the profile's current revision and its body has expired, saving a "
    "change to the profile's configuration in the editor or with idp-cli "
    "config-upload cuts a new revision with a fresh body, and new documents are "
    "pinned to it. 'default' and stack-managed profiles cannot be saved in the "
    "editor: an administrator can change 'default' with Save as default from "
    "another profile or with idp-cli config-upload, and a stack-managed profile "
    "gets a new revision from a stack update that changes its configuration, so "
    "process its documents under an editable copy of it until then."
)


class _NoCreateScope:
    """The type of `NO_CREATE`: the caller's scope is not known."""

    def __repr__(self) -> str:  # pragma: no cover - for log lines only
        return "NO_CREATE"


#: The ``creator_scope`` of a caller whose configuration scope is not known. Every
#: create is then Admin-only, so a caller that omits the scope can never create a
#: profile it was not meant to.
NO_CREATE = _NoCreateScope()


def admin_only_write_reason(
    profile: str,
    *,
    exists: bool,
    managed: bool,
    creator_scope: Any = NO_CREATE,
) -> Optional[str]:
    """Why a caller who is not an Admin may not write `profile`, or None.

    The one statement of the rule:

    - ``default`` is written by Admins only.
    - A stack-managed profile is written by Admins only.
    - A profile that does not exist yet is created by the write. An Author may
      create one within their configuration scope, which ``creator_scope``
      carries (see :func:`profile_create_refusal`). Without a scope
      (``NO_CREATE``, the default) only an Admin may.

    `ConfigurationManager.profile_write_refusal` applies it to the stored profile
    before a write, and `list_config_versions` reports it per existing profile as
    `adminOnlyWrite`, which the web UI's profile pickers read.
    """
    if profile == DEFAULT_VERSION:
        return (
            f"Configuration Profile '{DEFAULT_VERSION}' can be changed by an "
            f"Admin only"
        )
    if not exists:
        return profile_create_refusal(profile, creator_scope)
    if managed:
        return (
            f"Configuration Profile '{profile}' is stack-managed and can be "
            f"changed by an Admin only"
        )
    return None


def profile_create_refusal(
    profile: str, creator_scope: Any = NO_CREATE
) -> Optional[str]:
    """Why a caller who is not an Admin may not create `profile`, or None.

    ``creator_scope`` is the caller's resolved configuration scope
    (``allowedConfigVersions``), the value every scope check reads:

    - ``None`` or empty: unrestricted. Any new name may be created, since the
      caller already reads and edits every profile an Author may write.
    - a list: the name must match one of its **pattern** entries (``claims-*``).
      The caller already reaches every profile that pattern matches, so the
      create widens nobody's access. An exact entry grants no create: it names a
      profile an Admin chose, not a family of them.
    - ``NO_CREATE`` (the default): the scope is unknown, so only an Admin may.

    Whatever the scope, ``default`` and the names a stack deployment writes as
    stack-managed profiles (`STACK_MANAGED_PROFILE_NAMES`) are created by Admins
    only. Under strict tenant isolation an unscoped caller resolves to a scope
    that matches nothing, so that caller creates nothing.
    """
    from fnmatch import fnmatchcase

    from idp_common.config_scope import (
        STRICT_UNSCOPED_DENY,
        is_pattern,
        normalize_scope,
    )

    if profile == DEFAULT_VERSION:
        return (
            f"Configuration Profile '{DEFAULT_VERSION}' can be changed by an "
            f"Admin only"
        )
    if profile in STACK_MANAGED_PROFILE_NAMES:
        return (
            f"Configuration Profile '{profile}' is the name of a stack-managed "
            f"profile, and only an Admin can create it"
        )
    if creator_scope is NO_CREATE:
        return (
            f"Configuration Profile '{profile}' does not exist, and only an "
            f"Admin can create one"
        )
    entries = normalize_scope(creator_scope)
    if not entries:
        return None
    if STRICT_UNSCOPED_DENY in entries:
        return (
            f"Configuration Profile '{profile}' does not exist, and you have no "
            f"configuration scope, so only an Admin can create it"
        )
    patterns = [entry for entry in entries if is_pattern(entry)]
    if any(fnmatchcase(profile, pattern) for pattern in patterns):
        return None
    if profile in entries:
        # In scope, but by an exact entry, which grants no create.
        return (
            f"Configuration Profile '{profile}' does not exist, and your scope "
            f"names it exactly rather than by a pattern, so only an Admin can "
            f"create it. Ask an Admin to create it, or to give you a scope "
            f"pattern that covers it"
        )
    if not patterns:
        return (
            f"Configuration Profile '{profile}' does not exist, and your scope "
            f"names profiles exactly ({', '.join(entries)}), so only an Admin can "
            f"create it. Ask an Admin to create it, or to give you a scope "
            f"pattern that covers it"
        )
    return (
        f"Configuration Profile '{profile}' is outside your scope "
        f"({', '.join(entries)}). Ask an Admin to add a scope entry that "
        f"covers it"
    )


@dataclass(frozen=True)
class ProfileWriteCheck:
    """`ConfigurationManager.profile_write_check`'s answer.

    ``refusal`` is why a caller who is not an Admin may not write the profile, or
    None; ``exists`` is whether the profile was stored when it was checked.
    """

    refusal: Optional[str]
    exists: bool


def label_change_refusal(
    stored: Optional[str], requested: Optional[str]
) -> Optional[str]:
    """Why a caller who is not an Admin may not make this label change, or None.

    ``stored`` is the revision's label as stored and ``requested`` the label the
    request would store (``None`` clears it). Setting a label on an unlabelled
    revision, and re-sending the stored one, are allowed; clearing or replacing
    an existing label is Admin-only, because a labelled revision is exempt from
    retention pruning and deleting a revision is Admin-only.
    """
    if not stored or requested == stored:
        return None
    return (
        "this revision is labelled, and only an Admin can clear or replace "
        "its label"
    )


def _is_full_config(raw_dict: Dict[str, Any]) -> bool:
    """
    Detect whether a raw config dict is a full configuration or a legacy sparse delta.

    Full configs have the explicit marker, OR have enough top-level config sections
    (ocr, classification, extraction, classes, etc.) to be a complete config.

    Args:
        raw_dict: Raw configuration dictionary from DynamoDB

    Returns:
        True if this appears to be a full configuration
    """
    if not raw_dict:
        return False
    # Explicit marker (new format)
    if raw_dict.get(_FULL_CONFIG_MARKER) == _FULL_CONFIG_VALUE:
        return True
    # Heuristic: full configs have many top-level sections
    config_sections = {
        "ocr",
        "classification",
        "extraction",
        "classes",
        "assessment",
        "summarization",
    }
    present = config_sections.intersection(raw_dict.keys())
    return len(present) >= _MIN_FULL_CONFIG_KEYS


def _stored_content_hash(item: Dict[str, Any]) -> str:
    """Hash of a profile head item's stored configuration, excluding its metadata."""
    content = {k: v for k, v in item.items() if k not in _DYNAMODB_METADATA_FIELDS}
    canonical = json.dumps(content, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _parse_timestamp(value: Any) -> Optional[datetime.datetime]:
    """Parse the ISO-8601 timestamps written on head items and revision entries."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


#: Notes on the revision recorded when a profile is resolved against `default`
#: and that changes it (#1782).
RESOLVED_AGAINST_DEFAULT_NOTES = (
    "Resolved against default: settings this profile did not have were filled in "
    "from the default profile"
)


class ConfigurationManager:
    """
    Manages IDP configurations stored in DynamoDB.

    Configuration versions store FULL configurations (not sparse deltas).
    Each version is a complete, self-contained configuration snapshot *as of the
    schema it was saved under*.

    The UI can compute diffs between a version and the default for display purposes,
    but storage is always the complete configuration.

    ⚠️ Being stored in full does not make a profile complete against the CURRENT
    schema, so every profile is resolved against `default` on read: keys it holds
    win, keys it lacks are backfilled. That is what gives a field added in a later
    release its shipped value on an older profile. See
    `get_merged_configuration`.

    Example:
        manager = ConfigurationManager()

        # Get configuration (always returns IDPConfig)
        config = manager.get_configuration(CONFIG_TYPE_CONFIG, version="v1")

        # Save configuration (always saves full config)
        manager.save_configuration(CONFIG_TYPE_CONFIG, config, version="v1")
    """

    def __init__(
        self,
        table_name: Optional[str] = None,
        region: Optional[str] = None,
        bucket: Optional[str] = None,
    ):
        """
        Initialize the configuration manager.

        Args:
            table_name: Optional override for configuration table name.
                       If not provided, uses CONFIGURATION_TABLE_NAME, read
                       through ``idp_common.deployment_env.getenv`` (the value a
                       caller's ``deployment_scope`` binds, else the environment).
            bucket: Optional configuration bucket that holds revision bodies.
                   If not provided, uses CONFIGURATION_BUCKET the same way. A
                   caller serving several stacks in one process passes it (or
                   binds a scope), because a process-wide variable carries one
                   stack's bucket into another stack's save.
            region: Optional AWS region for the DynamoDB and S3 clients this
                   manager builds. ``None`` means the Region a
                   ``deployment_scope`` binds, and outside one "let boto3
                   resolve it" (AWS_REGION / AWS_DEFAULT_REGION / profile /
                   IMDS), which is what a Lambda wants — the runtime always sets
                   AWS_REGION.
                   A caller that resolved the table name in a specific region
                   MUST pass that same region: the table name is not
                   region-qualified, so reading it back under a different region
                   either raises ResourceNotFoundException or, on a multi-region
                   account, silently hits a same-named table in the wrong
                   region. That is how ``idp-cli config-upload --region`` used to
                   report success after writing to the wrong stack.

        Raises:
            ValueError: If table name cannot be determined
        """
        from idp_common import deployment_env

        table_name = table_name or deployment_env.getenv("CONFIGURATION_TABLE_NAME")
        if not table_name:
            raise ValueError(
                "Configuration table name not provided. Either set CONFIGURATION_TABLE_NAME "
                "environment variable or provide table_name parameter."
            )

        self.region = region or deployment_env.bound_region()
        self.dynamodb = boto3.resource(
            "dynamodb", region_name=self.region, config=DYNAMODB_RETRY_CONFIG
        )
        self.table = self.dynamodb.Table(table_name)  # pyright: ignore[reportAttributeAccessIssue]
        self.table_name = table_name
        # Revision history for Configuration Profiles. Disabled (no-op) when no
        # configuration bucket is configured, so an older deployment or a unit
        # test that does not exercise history keeps working unchanged. The region
        # is passed through for the same reason as above: the revision objects
        # live in the configuration bucket of the stack we just resolved.
        self.revisions = ConfigRevisionStore(
            self.table, bucket=bucket, region=self.region
        )
        logger.info(f"ConfigurationManager initialized with table: {table_name}")

    def get_configuration(
        self, config_type: str, version: Optional[str] = None
    ) -> Optional[
        Union[SchemaConfig, IDPConfig, PricingConfig, ModelConfigLimitsConfig]
    ]:
        """
        Retrieve configuration from DynamoDB.

        This method:
        1. Reads the DynamoDB item
        2. Deserializes into ConfigurationRecord (auto-migrates legacy format)
        3. Returns SchemaConfig for Schema type, PricingConfig for Pricing, IDPConfig for Config

        Args:
            config_type: Configuration type (Schema, Config, Pricing)
            version: Version identifier (for Config type)

        Returns:
            SchemaConfig for Schema type, PricingConfig for Pricing, IDPConfig for Config, or None if not found

        Raises:
            ClientError: If DynamoDB operation fails
        """
        try:
            record = self._read_record(config_type, version=version)
            if record is None:
                logger.info(
                    f"Configuration not found: {config_type}, version: {version}"
                )
                return None

            return record.config

        except ClientError as e:
            logger.error(f"Error retrieving configuration {config_type}: {e}")
            raise

    def get_raw_configuration(
        self, config_type: str, version: str
    ) -> Optional[Dict[str, Any]]:
        """
        Retrieve RAW configuration from DynamoDB without Pydantic validation.

        Used internally for reading configs that may be legacy sparse deltas
        (which can't pass Pydantic validation on their own).

        Supports both compressed and legacy inline storage formats.

        The head item's metadata attributes (`_DYNAMODB_METADATA_FIELDS`) are not
        part of the result, `Managed` included. Its result is the editor's
        `Custom` delta, which the UI merges into what it sends back on Save as
        Profile and Save as default, so the result is kept free of record
        metadata; `handle_update_custom_configuration` also drops any `managed`
        it is sent, so a copy of a stack-managed profile is a user profile.
        Saving this result back to the profile it was read from does not
        un-manage it: `save_configuration` keeps the flag on a profile stored
        as managed. `get_merged_configuration` needs the attribute and reads it
        through `_read_raw_configuration`.

        Args:
            config_type: Configuration type
            version: Version identifier

        Returns:
            Raw dict from DynamoDB, or None if not found

        Raises:
            ClientError: If DynamoDB operation fails
        """
        read = self._read_raw_configuration(config_type, version)
        return read[0] if read is not None else None

    def _read_raw_configuration(
        self, config_type: str, version: str
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
        """`get_raw_configuration`, plus the head item's metadata attributes.

        Returns ``(config_data, metadata)``, where ``metadata`` holds the keys of
        the decompressed item that are in `_DYNAMODB_METADATA_FIELDS`, or None if
        the item does not exist.
        """
        try:
            if version:
                key = {"Configuration": f"{config_type}#{version}"}
            else:
                key = {"Configuration": config_type}

            response = self.table.get_item(Key=key)
            item = response.get("Item")

            if item is None:
                logger.info(
                    f"Raw configuration not found: {config_type}, version: {version}"
                )
                return None

            # Decompress if stored in compressed format
            item = self._decompress_item(item)

            # Remove DynamoDB partition key and metadata fields - return only config data
            config_data = {
                k: v for k, v in item.items() if k not in _DYNAMODB_METADATA_FIELDS
            }
            metadata = {
                k: v for k, v in item.items() if k in _DYNAMODB_METADATA_FIELDS
            }

            # Relocate legacy-shaped keys to their current paths.
            #
            # "Raw" here means "no Pydantic DEFAULTS" — that is what preserves the
            # sparse-delta pattern this method exists for. It does NOT mean "the
            # stored bytes at whatever path they used to live". The migration chain
            # is a pure relocation of keys that are PRESENT and injects nothing, so
            # applying it keeps the delta just as sparse while putting each value
            # where today's readers look for it.
            #
            # Without this, the config editor breaks for every pre-existing custom
            # profile after a key MOVE: the editor renders the Schema (which
            # describes the new path) populated from this raw delta (which still
            # holds the value at the old path), so the panel shows the DEFAULT
            # while the runtime — which goes through get_merged_configuration and
            # therefore does migrate — uses the user's real value. Verified live
            # after the v0.7 move: the editor reported validation enabled/warn on
            # profiles the pipeline was running disabled/escalate, and a save from
            # that panel would have persisted the wrong value.
            #
            # Only for CONFIG_TYPE_CONFIG. The migrations describe the IDP config
            # shape; the other record types in this table (Schema, pricing, model
            # limits) are unrelated documents. Their key paths would never match,
            # but the chain unconditionally stamps `config_format_version`, so
            # running it would inject a meaningless key into a pricing or schema
            # record — which a subsequent save would then persist.
            if config_type == CONFIG_TYPE_CONFIG:
                from .migrations import migrate_config

                config_data = migrate_config(config_data)

            logger.info(
                f"Retrieved raw configuration for {config_type}, version: {version}"
            )
            return config_data, metadata

        except ClientError as e:
            logger.error(f"Error retrieving raw configuration {config_type}: {e}")
            raise

    def get_merged_configuration(
        self, version: str, revision: Optional[int] = None
    ) -> Optional[IDPConfig]:
        """
        Get the full configuration for a profile, ready for runtime processing.

        EVERY profile is resolved against the `default` profile: start from
        `default`, then let every key the profile HAS override it. A key it holds
        wins even when empty (absent is not cleared); a key it LACKS is
        backfilled. For a profile with no revision history, a resolution that
        changes it is saved back so the next read is a direct one. For a profile
        with history nothing is written here; the stack deployment records the
        resolution as a revision (`record_resolution_against_default`, #1782).

        ⚠️ Resolving applies to a "full" profile too, and that is the point rather
        than an accident: "full" means it carried every section AT THE TIME IT WAS
        SAVED, which says nothing about fields added since. Returned unresolved,
        every such field arrives from its Pydantic default — empty, for a prompt.

        The full/sparse distinction survives only as a fallback: a full profile
        validates on its own, so if the resolved configuration fails a cross-field
        validator the profile is returned unresolved rather than failing the read.

        Args:
            version: Configuration Profile to load. If None/empty, uses the active one.
            revision: Optional revision to load instead of the profile's current
                configuration. Used when a document or test run is pinned to a
                specific revision.

        Returns:
            IDPConfig ready for runtime use, or None if not found

        Raises:
            ClientError: If DynamoDB operation fails
            ValueError: If the requested revision is no longer retained
        """
        if revision is not None:
            # An explicitly pinned revision is authoritative. Note there is no
            # "published revision" branch: the profile head always holds the
            # published revision's content, and reading the head is one get_item
            # against an S3 GET, so the unpinned path below stays on the head.
            # It is resolved against `default` exactly as the head is (#1955).
            return self._load_revision_config(version, revision)

        if not version:
            # Find and use active version
            active_version: Optional[str] = None
            for version_dict in self.list_config_versions():
                if version_dict.get("isActive"):
                    active_version = version_dict.get("versionName")
                    logger.info(f"Using active version: {active_version}")
                    break

            if active_version:
                version = active_version
            else:
                logger.warning("No active version found, using default")
                version = DEFAULT_VERSION

        # ⚠️ A FULL config is merged onto `default` too, and that is the whole
        # point of this branch no longer returning early.
        #
        # "Full" means "has every top-level section", which is a statement about
        # the schema AT THE TIME IT WAS SAVED. It says nothing about fields added
        # since. Returned directly, every such field arrives from its **Pydantic**
        # default rather than the shipped one — and for a prompt the Pydantic
        # default is `""`.
        #
        # That shipped as a failure an operator could not diagnose: a profile
        # saved before `classification.packet` / `.segmentation` / `.labeling`
        # existed read back with all three prompts EMPTY, so switching it to
        # `strategy: split_then_classify` + `granularity: packet` fell back to the page
        # prompt, the model answered in page shape, the segments parser found
        # nothing, and every document FAILED in ~28s. A profile created after the
        # upgrade worked, which makes it look like the feature works and the
        # profile is cursed. The UI's only hint was an empty box with a "Restore
        # default" button beside it.
        #
        # So the two paths now differ only in a log line. `deep_update` keeps every
        # key the stored config HAS — including one deliberately set empty — and
        # fills only what it LACKS, which is exactly the distinction that matters:
        # absent is not cleared. This is a defect class rather than one field, and
        # it recurs on every future field that is added with a non-empty shipped
        # default.
        full_config_fallback: Optional[IDPConfig] = None
        raw_read: Optional[Tuple[Dict[str, Any], Dict[str, Any]]] = None
        raw_version: Optional[Dict[str, Any]] = None
        try:
            config = self.get_configuration(CONFIG_TYPE_CONFIG, version)
            if config is not None and isinstance(config, IDPConfig):
                # Kept and reused below rather than re-fetched: this record is
                # gzip-compressed precisely because it is large, and nothing on
                # this path is cached — `get_config()` builds a fresh manager per
                # call — so a second `get_item` is paid per invocation.
                raw_read = self._read_raw_configuration(CONFIG_TYPE_CONFIG, version)
                raw_version = raw_read[0] if raw_read is not None else None
                if raw_version and _is_full_config(raw_version):
                    # Keep it, in case `default` cannot be read below: returning a
                    # usable config beats returning None, which is what the merge
                    # path does when the default profile is missing.
                    full_config_fallback = config
        except Exception as e:
            logger.debug(f"Could not load version {version} as full config: {e}")

        if full_config_fallback is not None:
            logger.info(f"Loaded full configuration for version: {version}")
        else:
            logger.info(
                f"Version {version} appears to be legacy sparse format, merging with default"
            )

        default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
        if default_config is None or not isinstance(default_config, IDPConfig):
            if full_config_fallback is not None:
                # A full config with no backfill is what every release before this
                # one returned, so it is the right answer when there is nothing to
                # backfill from.
                logger.warning(
                    "Default configuration not readable; returning version %s "
                    "without backfilling fields added since it was saved",
                    version,
                )
                return full_config_fallback
            logger.warning(
                "Default configuration not found - cannot create merged config"
            )
            return None

        # Get version as RAW dict (no Pydantic defaults), reusing the read above
        # when it succeeded.
        if raw_read is None:
            raw_read = self._read_raw_configuration(CONFIG_TYPE_CONFIG, version)
        if raw_read is None or not raw_read[0]:
            raise ValueError(f"No Version {version} configuration found")
        version_dict, stored_metadata = raw_read
        from .hook_only import is_empty_profile_body

        # A body with no setting of its own follows `default` in every respect,
        # hook-only setting included (#2611). Writing its resolution back below
        # would freeze `default`'s values of this moment into it, so a later
        # change to `default` (making it hook-only, say) would stop reaching it.
        nothing_of_its_own = is_empty_profile_body(version_dict)

        # ⚠️ `managed` is the one `IDPConfig` field stored as a head-item
        # attribute (`Managed`) rather than in the body, so the raw read above
        # does not carry it. Left out, the merge fills it from `default`, which
        # is not managed: a stack-managed profile then never compares equal to
        # its stored self, and the write-back below fires on EVERY unpinned read
        # — persisting `Managed=False`, which un-manages the profile, wherever the
        # role can write the table, and failing with AccessDenied wherever it
        # cannot. It is record metadata, not a setting to inherit, so it is
        # resolved exactly as `ConfigurationRecord.from_dynamodb_item` resolves
        # it for the validated read the comparison is made against: the head
        # attribute when present, else a body key (older writers left it there),
        # else the field default (`_resolve_against_default`). Issue #1613.
        if "Managed" in stored_metadata:
            version_dict["managed"] = stored_metadata["Managed"]

        merged_config, resolved = self._resolve_against_default(
            version,
            version_dict,
            default_config,
            unresolved=lambda: full_config_fallback,
        )
        if merged_config is None or not resolved or nothing_of_its_own:
            return merged_config

        # ⚠️ Persist only when the resolution CHANGED something. Every read now
        # goes through the merge, so an unconditional save would rewrite every
        # profile head on every read — churning the record and its content hash
        # for nothing.
        # Compare the VALIDATED forms, not `merged_dict`: that one is still the
        # pre-validation dict, so it carries DynamoDB `Decimal`s and whatever the
        # raw record held, and would never equal a model dump.
        if full_config_fallback is not None and merged_config.model_dump(
            mode="python"
        ) == full_config_fallback.model_dump(mode="python"):
            return merged_config

        # A profile with revision history runs its published revision, so the
        # resolution reaches its documents only as a revision, and a read does
        # not record one: whether a process may write revisions is a property of
        # its IAM grants, which nothing here can see, and a read from a process
        # that holds `CONFIGURATION_BUCKET` with read-only access to it would
        # rewrite the head, consume a revision number and put the head back on
        # every read. The resolution applies to this read; the stack deployment
        # records it (`record_resolution_against_default`, #1782).
        if self.resolve_published_revision(version) is not None:
            return merged_config

        # No revision history: documents run the head, so writing the resolved
        # configuration back needs no revision. It makes the next read a direct
        # one and shows the backfilled fields in the form instead of empty boxes,
        # which is what made the split-then-classify failure undiagnosable.
        try:
            self.save_configuration(
                CONFIG_TYPE_CONFIG,
                merged_config,
                version=version,
                skip_sync=True,
                cut_revision=False,
            )
            logger.info(f"Auto-migrated version {version} from sparse to full format")
        except Exception as e:
            logger.warning(f"Failed to auto-migrate version {version}: {e}")

        return merged_config

    def _resolve_against_default(
        self,
        profile: str,
        stored: Dict[str, Any],
        default_config: Optional[IDPConfig],
        unresolved: Callable[[], Optional[IDPConfig]],
    ) -> Tuple[Optional[IDPConfig], bool]:
        """
        `stored` resolved against the `default` profile, for a head or a revision.

        The one merge every runtime read of a profile goes through: the head
        (`get_merged_configuration`) and a pinned revision (`_load_revision_config`)
        both call it, so a profile and the revision its documents are pinned to
        resolve identically (#1955). Start from `default`, then let every key
        `stored` HAS override it: a key it holds wins even when empty, so a stored
        `max_tokens: null` stays null (the model's maximum) rather than taking
        `default`'s cap, and a key it LACKS is filled from `default`. `stored` is
        never written anywhere by this.

        `unresolved` supplies the configuration validated on its own, and is called
        only when the resolution cannot be used: `default` is unreadable, or the
        merge of two individually valid configurations fails a cross-field
        validator. Returns ``(config, resolved)``; `resolved` is False when the
        answer is `unresolved()`, or None when that supplies nothing.

        Raises whatever `unresolved()` raises, and the merge's validation error
        when there is no unresolved configuration to return.
        """
        from copy import deepcopy

        from .migrations import migrate_config

        if default_config is None:
            fallback = unresolved()
            if fallback is not None:
                # A full config with no backfill is what every release before
                # this one returned, so it is the right answer when there is
                # nothing to backfill from.
                logger.warning(
                    "Default configuration not readable; returning %s without "
                    "backfilling fields added since it was saved",
                    profile,
                )
            else:
                logger.warning(
                    "Default configuration not found - cannot create merged config"
                )
            return fallback, False

        stored = dict(stored)
        # Remove format marker and discriminator if present; neither is a setting.
        stored.pop(_FULL_CONFIG_MARKER, None)
        stored.pop("config_type", None)

        # Migrate the stored configuration to the current format BEFORE merging.
        # The default is already current (`get_configuration` validates through
        # IDPConfig, which migrates), so migrating first keeps the merge a clean
        # current-over-current deep_update — a legacy `assessment.*` key correctly
        # overrides the default's, instead of a hybrid where it would be shadowed
        # by the default's new-home keys. Idempotent for a body already converted.
        stored = migrate_config(stored)

        # `managed` is record metadata, not a setting to inherit from `default`:
        # a caller that holds it elsewhere (the head's `Managed` attribute) has
        # already put it in, and otherwise the field default stands.
        stored.setdefault("managed", IDPConfig.model_fields["managed"].default)

        # Nor is `model_routing` (#2611). A hook-only profile is checked when it
        # is saved, and a profile stored before the setting existed was not: if
        # it inherited `require_lambda_hook: true` from a hook-only `default` it
        # would become hook-only with none of its settings checked, the routes
        # would refuse while its head reports it is not, and its next save would
        # be refused over settings its editor never touched. A profile without
        # the section is therefore not hook-only, whatever `default` says.
        from .hook_only import with_own_model_routing

        # A section without the key (`model_routing: {}`) gets it too.
        if isinstance(stored.get("model_routing"), dict):
            stored["model_routing"] = dict(stored["model_routing"])
        # A body with no setting of its own is left as it is, so it takes
        # `default`'s value (`is_empty_profile_body`).
        with_own_model_routing(stored)

        default_dict = default_config.model_dump(mode="python")
        merged_dict = deepcopy(default_dict)
        deep_update(merged_dict, stored)

        # ⚠️ A merge of two individually VALID configurations can be invalid, so
        # this validation is guarded. `IDPConfig` has cross-field validators, and
        # one side of the merge supplies a field the other does not: a profile
        # holding `packet.overlap_pages: 15` validates alone (against the model's
        # `window_pages` default of 20) and so does a default holding
        # `window_pages: 10` (against the `overlap_pages` default of 2), but
        # merged they trip `overlap_pages >= window_pages`. Measured, not
        # supposed.
        #
        # `ConfigurationReader.get_merged_configuration` re-raises, so an
        # unguarded failure here would fail documents on a configuration that
        # read cleanly on its own — "upgrade, then everything stops", on a path
        # EVERY configuration read takes. Backfilling is a convenience; never
        # being worse than not backfilling is the requirement. So a configuration
        # that validates on its own is returned on its own, and the refusal is
        # logged loudly enough to act on.
        try:
            merged_config = IDPConfig(**merged_dict)
        except Exception as exc:
            fallback = unresolved()
            if fallback is None:
                # A sparse profile has never been usable unmerged, so there is no
                # better answer than the error the caller already handles.
                raise
            logger.warning(
                "%s does not validate when resolved against the default profile "
                "(%s); returning it unresolved. Fields it does not carry will fall "
                "back to their code defaults, which for a prompt is empty — "
                "reconcile the two configurations.",
                profile,
                exc,
                exc_info=True,
            )
            return fallback, False

        # ⚠️ Top-level SECTIONS only. In the case that motivates this — a nested
        # key such as `classification.packet.task_prompt` appearing while
        # `classification` itself is present — this list is empty, so an empty
        # list does not mean nothing was backfilled.
        backfilled = sorted(set(default_dict) - set(stored))
        logger.info(
            "Resolved %s against the default profile%s",
            profile,
            f"; backfilled absent top-level section(s): {backfilled}"
            if backfilled
            else "",
        )
        return merged_config, True

    def save_configuration(
        self,
        config_type: str,
        config: Union[
            SchemaConfig,
            IDPConfig,
            PricingConfig,
            ModelConfigLimitsConfig,
            Dict[str, Any],
        ],
        version: Optional[str] = None,
        description: Optional[str] = None,
        skip_sync: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
        cut_revision: bool = True,
        created_by: Optional[str] = None,
        revision_notes: Optional[str] = None,
        expected_head: Optional[ProfileToken] = None,
    ) -> Optional[int]:
        """
        Save configuration to DynamoDB.

        For Config type versions, always saves the FULL configuration.
        Configuration Profiles are independent snapshots - updating the default
        does NOT auto-sync other profiles.

        Saving a Config profile also cuts an immutable **revision** recording
        what was saved, so the previous configuration is never lost. This is what
        makes an in-place save by a scoped Author non-destructive.

        Args:
            config_type: Configuration type (Schema, Config, DefaultPricing, CustomPricing)
            config: Configuration model or dict
            version: Configuration Profile name (for Config type)
            description: Optional description for the profile
            skip_sync: Unused (kept for backward compatibility of method signature)
            metadata: Optional metadata dict
            cut_revision: Whether to record a revision. False for internal
                rewrites that are not user intent (e.g. the legacy sparse-config
                auto-migration), which would otherwise fill history with noise.
            created_by: Email of the user whose save this is, recorded on the
                revision. None is recorded as "system".
            revision_notes: Optional note stored on the revision.
            expected_head: The profile head the caller read (`read_profile_token`)
                before computing `config`. The write is refused with
                `ConfigurationConflictError` when the profile changed since, so a
                read-modify-write never overwrites a concurrent save. Without one
                the head is written whatever it holds.

        Returns:
            The revision number this save cut, or None when it cut none.

        Raises:
            ValueError: If the profile name is reserved
            ConfigurationConflictError: If `expected_head` no longer matches
            ClientError: If DynamoDB operation fails
        """
        if config_type == CONFIG_TYPE_CONFIG and version in RESERVED_VERSION_NAMES:
            raise ValueError(
                f"'{version}' is a reserved name and cannot be used as a "
                f"configuration profile name"
            )
        # Convert dict to appropriate config type if needed (for backward compatibility)
        if isinstance(config, dict):
            # Remove format marker before validation
            config.pop(_FULL_CONFIG_MARKER, None)
            if config_type == CONFIG_TYPE_SCHEMA:
                config = SchemaConfig(**config)
            elif config_type in (
                CONFIG_TYPE_DEFAULT_PRICING,
                CONFIG_TYPE_CUSTOM_PRICING,
            ):
                config = PricingConfig(**config)
            elif config_type in (
                CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS,
                CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS,
            ):
                config = ModelConfigLimitsConfig(**config)
            else:
                config = IDPConfig(**config)

        if config_type == CONFIG_TYPE_CONFIG:
            import datetime

            timestamp = datetime.datetime.utcnow().isoformat() + "Z"

            # Get existing record to preserve metadata
            existing_item = self._read_item(CONFIG_TYPE_CONFIG, version)
            existing_record = (
                ConfigurationRecord.from_dynamodb_item(existing_item)
                if existing_item is not None
                else None
            )
            is_active_status = existing_record.is_active if existing_record else False

            # ⚠️ A save never clears `managed` on a profile stored as
            # stack-managed. The flag is the head's `Managed` attribute, not part
            # of the body, so every caller that reads a profile raw
            # (`get_raw_configuration`, which the discovery, BDA, bootstrap and
            # editor-update paths all use) and saves it back passes a body
            # without it — and the model's `False` default then un-managed the
            # profile on every such save. A save CAN set it: the stack's own
            # presets carry `managed: true`. The rule is a property of the
            # profile, not of the save, so it applies to a body that spells out
            # `managed: false` and to the stack's own saves too. "Stored as
            # managed" is what the validated read says (`from_dynamodb_item`:
            # the attribute, else a body key an older writer left), so a head
            # written by such a writer is kept managed and gains the attribute.
            # A new profile name has no head, so a copy takes the body's value.
            # Issue #1613.
            if (
                isinstance(config, IDPConfig)
                and not config.managed
                and existing_record is not None
                and getattr(existing_record.config, "managed", False) is True
            ):
                config = config.model_copy(update={"managed": True})

            if existing_record:
                # Existing config - preserve created_at, update updated_at
                record_metadata = {
                    "created_at": existing_record.metadata.created_at
                    if existing_record.metadata
                    else timestamp,
                    "updated_at": timestamp,
                }
                record = ConfigurationRecord(
                    configuration_type=config_type,
                    version=version,
                    is_active=is_active_status,
                    description=description
                    if description
                    else existing_record.description,
                    config=config,
                    metadata=ConfigMetadata(**record_metadata),
                )
            else:
                # New config - set both timestamps
                record_metadata = {"created_at": timestamp, "updated_at": timestamp}
                record = ConfigurationRecord(
                    configuration_type=config_type,
                    version=version,
                    is_active=is_active_status,
                    description=description,
                    config=config,
                    metadata=ConfigMetadata(**record_metadata),
                )
        else:
            record = ConfigurationRecord(configuration_type=config_type, config=config)

        # A profile that already has a published revision runs that revision: every
        # new document is pinned to it. A save there that records no revision
        # changes what the editor shows and not what processing uses, with nothing
        # failing (#1778), so for such a profile recording the revision is part of
        # the save. A profile with no history runs its head, and there history
        # stays best-effort: losing an entry is recoverable, refusing the save is
        # an outage.
        # Keyed on PublishedRevision, not on LatestRevision as `_record_revisions`'
        # backfill test is: a head with a published counter and no LatestRevision
        # (only reachable by hand) takes the backfill branch, which also cuts and
        # publishes this save, and the read-back below then applies to it.
        published_before = (
            coerce_int((existing_item or {}).get("PublishedRevision"))
            if config_type == CONFIG_TYPE_CONFIG
            else 0
        )
        # A save that changes nothing cuts no revision anyway (`_record_revisions`),
        # and rewriting the head with what documents already run creates no
        # divergence, so it is not held to this. What it changes is judged against
        # the published revision whenever that can be read
        # (`_published_configuration`), not against the head it replaces, which
        # can read differently after an upgrade. Stack deployments re-save every
        # managed profile on every update. `existing_record` exists only for a
        # profile save, so the type is checked first.
        published_config = (
            self._published_configuration(version, published_before)
            if config_type == CONFIG_TYPE_CONFIG and cut_revision
            else None
        )
        changes_configuration = config_type == CONFIG_TYPE_CONFIG and (
            existing_record is None
            or (
                published_config
                if published_config is not None
                else self._config_to_dict(existing_record.config)
            )
            != self._config_to_dict(config)
        )
        revision_required = bool(
            config_type == CONFIG_TYPE_CONFIG
            and version
            and cut_revision
            and published_before >= 1
            and changes_configuration
        )
        if revision_required and not self.revisions.enabled:
            raise RevisionNotRecordedError(
                f"Refusing to save configuration profile '{version}': it has revision "
                f"history, and this process cannot record a revision "
                f"(CONFIGURATION_BUCKET is not set). Saving it would change the "
                f"profile while new documents keep running r{published_before}."
            )
        raw_previous_head = (
            self.table.get_item(
                Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"}
            ).get("Item")
            if revision_required
            else None
        )

        # Write to DynamoDB (adds full config marker automatically)
        stored_hash = self._write_record(record, expected_head=expected_head)
        written_updated_at = record.metadata.updated_at if record.metadata else None

        cut: Optional[int] = None
        if config_type == CONFIG_TYPE_CONFIG and version and cut_revision:
            try:
                cut = self._record_revisions(
                    profile=version,
                    previous=existing_record,
                    config=config,
                    created_by=created_by,
                    notes=revision_notes,
                    stored_hash=stored_hash,
                    previous_head=existing_item,
                    published=published_config,
                )
                if revision_required and cut is not None:
                    # `set_published` logs rather than raises, so the head's
                    # counter is the evidence that documents now run this save.
                    self._require_published(version, cut)
            except Exception as e:  # noqa: BLE001
                if not revision_required:
                    logger.warning(
                        f"Saved profile '{version}' but could not record its revision: {e}"
                    )
                    return None
                # If the counter has already moved past the revision this save
                # started from, a revision was published after this head was
                # written: this save's (the failure came after its publish) or a
                # concurrent save's. Either way documents no longer run the old
                # revision, and restoring the old head would recreate the
                # divergence the other way round.
                now_published = self._published_counter(version)
                if now_published is not None and now_published > published_before:
                    logger.warning(
                        f"Saved profile '{version}' and r{now_published} is published, "
                        f"but a later step of recording it failed: {e}"
                    )
                    return None
                restored = self._restore_head(
                    version, raw_previous_head, written_updated_at
                )
                # A failure inside the cut never returned its number; the store
                # attaches it to the exception.
                if cut is None:
                    cut = getattr(e, "allocated_revision", None)
                if cut is not None:
                    self._mark_failed_revision(
                        version, cut, published_before, restored
                    )
                raise RevisionNotRecordedError(
                    f"Could not record a revision for configuration profile "
                    f"'{version}', so the save was "
                    + (
                        "undone"
                        if restored
                        else "NOT undone: the profile now differs from the revision "
                        f"new documents run (r{published_before} or later)"
                    )
                    + f". Cause: {e}"
                ) from e
        return cut

    def record_resolution_against_default(self, profile: str) -> Optional[int]:
        """
        Record what resolving `profile` against `default` changes, as a revision.

        Every profile is read against `default`, the head and a pinned revision
        alike (#1955), and a setting it lacks takes `default`'s value. A revision's
        stored body does not carry those values, so for a profile with revision
        history the body Revision History shows and downloads differs from what
        documents run whenever `default` fills something in (#1782). This saves
        the resolved configuration as a revision made by `system`, with
        `RESOLVED_AGAINST_DEFAULT_NOTES`, and publishes it, so the profile, its
        stored history and what new documents run agree.

        It records only when both of these hold, and otherwise writes nothing:

        - **The head is provably the published revision** (`head_matches_published`).
          The resolution starts from the head, so a head that differs for any
          other reason would be published under notes that describe only the
          fill-in. Such a profile is left for a person to save.
        - **The resolution changes what the published revision stores**, comparing
          against that revision's body validated on its own. An already
          converged profile is then a read, not a rewrite: no new `UpdatedAt`,
          and a published revision that has only the legacy `UpdatedAt <=
          createdAt` proof keeps it.

        Only for a process that can write revisions: its one caller is the
        stack-deployment custom resource, after saving `default`. Raises
        `RevisionNotRecordedError` like any save that cannot record its revision.
        Returns the new revision's number, or None when nothing was recorded.
        """
        published = self.resolve_published_revision(profile)
        if published is None:
            return None
        if self.head_matches_published(profile) is not True:
            logger.warning(
                f"Not recording the resolution of '{profile}' against default: its "
                f"stored configuration cannot be shown to be r{published}, the "
                f"revision its documents run"
            )
            return None
        resolved = self.get_merged_configuration(profile)
        body = self._read_revision_body(profile, published)
        if resolved is None or body is None:
            return None
        stored = IDPConfig(
            **{
                k: v
                for k, v in body.items()
                if k not in (_FULL_CONFIG_MARKER, "config_type")
            }
        )
        if self._config_to_dict(stored) == self._config_to_dict(resolved):
            return None
        self.save_configuration(
            CONFIG_TYPE_CONFIG,
            resolved,
            version=profile,
            skip_sync=True,
            created_by="system",
            revision_notes=RESOLVED_AGAINST_DEFAULT_NOTES,
        )
        now = self.resolve_published_revision(profile)
        return now if now is not None and now != published else None

    #: Notes written onto a revision whose save failed after it was recorded.
    FAILED_SAVE_NOTES = "Save failed; not published"

    def _mark_failed_revision(
        self, profile: str, revision: int, published: int, restored: bool
    ) -> None:
        """
        Say on a revision entry that its save failed and it was never published.

        History is append-only, so the entry is kept rather than deleted (#1784):
        without a note it is an unexplained extra revision beside a failed save,
        one the editor does not show and no document runs. Best effort, because
        the restore is what decides correctness.
        """
        try:
            self.revisions.update_entry(
                profile,
                revision,
                notes=(
                    f"{self.FAILED_SAVE_NOTES}. The profile was restored to "
                    f"r{published}, which new documents still run."
                    if restored
                    else f"{self.FAILED_SAVE_NOTES}. The profile could not be "
                    f"restored and no longer matches r{published}, which new "
                    f"documents still run."
                ),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"Could not mark r{revision} of '{profile}' as a failed save: {e}"
            )

    def _published_counter(self, profile: str) -> Optional[int]:
        """The head's `PublishedRevision`, or None if it cannot be read."""
        try:
            head = (
                self.table.get_item(
                    Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
                    ProjectionExpression="PublishedRevision",
                ).get("Item")
                or {}
            )
        except Exception:  # noqa: BLE001
            return None
        return coerce_int(head.get("PublishedRevision"))

    def _require_published(self, profile: str, revision: int) -> None:
        """Raise unless the profile head names `revision` (or later) as published."""
        head = (
            self.table.get_item(
                Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
                ProjectionExpression="PublishedRevision",
            ).get("Item")
            or {}
        )
        published = coerce_int(head.get("PublishedRevision"))
        # A concurrent save may already have published a later revision, which
        # also replaced this save's head; only an older counter is a failure.
        if published < revision:
            raise RevisionNotRecordedError(
                f"revision r{revision} was recorded but not published "
                f"(the profile still names r{published})"
            )

    def _restore_head(
        self,
        profile: str,
        raw_previous_head: Optional[Dict[str, Any]],
        written_updated_at: Optional[str] = None,
    ) -> bool:
        """
        Put back the head a failed save replaced, keeping its current head fields.

        Every field other writers own (`_PRESERVED_HEAD_FIELDS`, and `IsActive`) is
        taken from the head as it is now, not from the one being restored. For the
        counters that is load-bearing: a failed cut may already have allocated a
        revision number, and restoring the older `LatestRevision` would hand that
        number out again and overwrite its body. For the BDA fields it keeps a link
        made while the save was in flight. Returns whether the head was restored.

        The put is conditional, like every head write (`_head_put_condition`).
        `written_updated_at` is the `UpdatedAt` the failed save wrote: when the
        head no longer carries it, a concurrent save has written the head since,
        and that save is not overwritten with the older configuration. The caller
        also declines to restore once the published counter has moved.
        """
        if raw_previous_head is None:
            return False
        config_key = f"{CONFIG_TYPE_CONFIG}#{profile}"
        try:
            for _attempt in range(_HEAD_WRITE_ATTEMPTS):
                read = self.table.get_item(
                    Key={"Configuration": config_key}, **self._head_guard_projection()
                )
                current = read.get("Item")
                if not isinstance(current, dict) or (
                    written_updated_at is not None
                    and current.get("UpdatedAt") != written_updated_at
                ):
                    logger.error(
                        f"Not restoring configuration profile '{profile}' after a "
                        f"failed revision: it was written again since this save"
                    )
                    return False
                item = dict(raw_previous_head)
                for field in _PRESERVED_HEAD_FIELDS + ("IsActive",):
                    if field in current:
                        item[field] = current[field]
                try:
                    self.table.put_item(Item=item, **self._head_put_condition(current))
                    return True
                except ClientError as e:
                    if not self._is_condition_failure(e):
                        raise
            logger.error(
                f"Could not restore configuration profile '{profile}' after a failed "
                f"revision: its head kept changing"
            )
            return False
        except Exception as e:  # noqa: BLE001
            logger.error(
                f"Could not restore configuration profile '{profile}' after a failed "
                f"revision: {e}"
            )
            return False

    def _record_revisions(
        self,
        profile: str,
        previous: Optional[ConfigurationRecord],
        config: Union[SchemaConfig, IDPConfig, PricingConfig, ModelConfigLimitsConfig],
        created_by: Optional[str] = None,
        notes: Optional[str] = None,
        stored_hash: Optional[str] = None,
        previous_head: Optional[Dict[str, Any]] = None,
        published: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        """
        Cut the revision(s) for a just-completed profile save.

        On the first save after upgrading to a release with revision history, the
        configuration that was there *before* this save is cut as a revision
        first, so the pre-history state is not lost by the very change that
        introduced history. When that save changes nothing, the backfill is
        published, with the stored-content hash its own body implies rather than
        the hash of the head the save wrote: `True == 1`, so a save that swaps one
        for the other wherever the configuration model leaves a value untyped, as
        it does inside a class, counts as unchanged although the head it writes
        stores the configuration differently from the backfill.

        Any other save that does not change the configuration cuts no revision. Every
        stack deployment re-saves `default` and each managed profile whether or
        not the shipped configuration moved, so without this a handful of no-op
        upgrades would fill the retention window with identical revisions and
        push a user's real history out of it. "Does not change" is judged against
        `published`, the configuration of the revision new documents run
        (`_published_configuration`), and against the configuration `previous`
        held only when that is None. Such a save still refreshes the published
        revision's stored-content hash, from the revision's body or from
        `previous_head`, the decompressed head this save replaced (see
        `_refresh_published_stored_hash`).
        """
        if not self.revisions.enabled:
            return None

        head = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
            ProjectionExpression="LatestRevision",
        ).get("Item", {})
        has_history = bool(head.get("LatestRevision"))

        new_dict = self._config_to_dict(config)
        previous_dict = (
            self._config_to_dict(previous.config) if previous is not None else None
        )
        unchanged = previous_dict is not None and previous_dict == new_dict

        if previous is not None and not has_history:
            # First save since history was introduced: capture what was there
            # before this save.
            try:
                backfilled = self.revisions.cut(
                    profile,
                    previous_dict,
                    created_by="system",
                    notes=PRE_HISTORY_NOTES,
                    publish=unchanged,
                    stored_hash=self._stored_hash_of_body(profile, previous_dict)
                    if unchanged
                    else None,
                )
            except Exception as e:  # noqa: BLE001
                # Only the pre-history snapshot is lost: control falls through to
                # the cut below, which still records this save's own revision.
                logger.warning(
                    f"Could not backfill pre-history revision for '{profile}': {e}"
                )
            else:
                if unchanged:
                    # The save changed nothing `==` can see, so the backfill is
                    # published instead of a second, equal revision.
                    logger.info(
                        f"Profile '{profile}' is unchanged by this save; its pre-history "
                        f"snapshot r{backfilled} is the current revision"
                    )
                    return backfilled
        elif has_history and (
            unchanged if published is None else published == new_dict
        ):
            logger.info(
                f"Profile '{profile}' saved with no configuration change; "
                f"not recording a revision"
            )
            self._refresh_published_stored_hash(profile, previous_head)
            return None

        return self.revisions.cut(
            profile,
            new_dict,
            created_by=created_by,
            notes=notes,
            stored_hash=stored_hash,
        )

    @staticmethod
    def _config_to_dict(config: Any) -> Dict[str, Any]:
        """Serialize a config model (or passthrough a dict) for revision storage."""
        if isinstance(config, dict):
            body = dict(config)
        else:
            body = config.model_dump(mode="json")
        body.pop("config_type", None)
        return body

    # ===== Configuration Profile Revisions =====

    def list_revisions(self, profile: str) -> List[Dict[str, Any]]:
        """
        Revision history for a Configuration Profile, newest first.

        Each entry carries `revision`, `createdAt`, `createdBy`, `label`,
        `notes`, `sizeBytes`, `classFingerprint`, and `pinned`, plus `published`
        for the revision the profile head currently reflects.
        """
        entries = self.revisions.list(profile)
        head = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
            ProjectionExpression="PublishedRevision",
        ).get("Item", {})
        published = head.get("PublishedRevision")
        published_num = int(published) if published is not None else None
        for entry in entries:
            entry["published"] = entry["revision"] == published_num
        return entries

    def head_matches_published(self, profile: str) -> Optional[bool]:
        """
        Whether the profile's configuration is the revision new documents run.

        True when the head holds exactly its published revision, False when it has
        been changed since that revision was recorded (a save that cut none, as
        discovery's saves did before #1778), and None when there is nothing to
        compare: no head, no revision history, history disabled in this process, or
        no index entry for the published revision. The proof is the one a pinned
        read applies (`_head_is_revision`): the stored-content hash the revision
        recorded or, for a revision cut before that hash existed, the head not
        having been written since. A False is what the editor reports, so that the
        configuration it shows is never presented as the one documents run.
        """
        item = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"}
        ).get("Item")
        if not item:
            return None
        published = coerce_int(item.get("PublishedRevision"))
        if published < 1:
            return None
        entry = self.revisions.get_entry(profile, published)
        if entry is None:
            return None
        return self._head_is_revision(self._decompress_item(item), entry)

    def get_revision(self, profile: str, revision: int) -> Optional[Dict[str, Any]]:
        """
        Full configuration recorded in one revision, or None if not retained.

        In the current config format, like every other read of a stored
        configuration: a revision cut before the 0.9 classification nesting is
        stored flat, so returned raw it gives `config-download --config-revision
        N` a different shape from `config-download` of the profile head and from
        what Revision History shows for the same revision. The stored body is
        never rewritten (`_read_revision_body`).
        """
        return self._read_revision_body(profile, revision)

    def _read_revision_body(
        self, profile: str, revision: int
    ) -> Optional[Dict[str, Any]]:
        """
        A revision's body in the current config format, rebuilt from the profile
        head if it is the published revision and its object has expired.

        Revision bodies live in the Configuration bucket, whose lifecycle rule
        expires every object after DataRetentionInDays, while every new document is
        pinned to its profile's PublishedRevision. Without this, a profile whose
        published revision was cut more than DataRetentionInDays ago stops
        processing new documents. The head stands in only when it is provably that
        revision (`_head_is_revision`); any other missing body stays missing.

        Both sources are migrated, so one revision number does not change shape
        when its stored object expires: the head rebuild goes through
        `ConfigurationRecord`/`IDPConfig` and is therefore already current, while a
        stored body is in whatever format the release that cut it wrote.

        Migrated **in memory only**, never written back. A revision is an immutable
        record of the configuration that actually ran, which is why the pinned read
        (`_load_revision_config`) migrates the same way.
        """
        body = self.revisions.get_body(profile, revision)
        if body is None and self.revisions.enabled:
            body = self._published_body_from_head(profile, int(revision))
        return self._migrated_body(body)

    @staticmethod
    def _migrated_body(
        body: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """
        `body` in the current config format, leaving the stored object alone.

        A body the chain cannot convert is returned **as stored**, with a warning,
        rather than raising. The revision was read; only its normalisation failed,
        and every consumer of a converted body here is reading for the record, for
        display or for download.

        What decides it is the cost of each answer. `_capture_config` in the test
        runner reaches a pinned revision through `get_revision` and re-raises
        anything it throws as "Could not read revision r<n>", so raising here
        would fail a whole `startTestRun` over a body the caller only wanted to
        record — and the two sites that convert a *captured run* configuration
        (`test_runner._current_format` on the way in,
        `test_results_resolver._migrated_run_config` on the way back out) both
        record such a body as stored, so raising would also defeat a contract they
        state. Tolerating it, on the other hand, cannot let a document run under
        an unconverted configuration: every path that *executes* a configuration
        builds an `IDPConfig` (`_load_revision_config`, `restore_revision`), whose
        validator calls the same chain and raises on the same body. So the
        tolerance is confined to paths that only ever show or record what a
        revision held.

        ⚠️ Do not read this as the house style for `migrate_config`: callers over a
        stored configuration do both, and most of the ones outside the captured-run
        pair propagate. `configuration_resolver.handle_get_profile_revision`
        converts *this same body* a layer up and answers an error response. The
        closest precedent for tolerating is
        `update_configuration._migrated_or_original`, which does it in this shape
        on the deploy-time write path.
        """
        if body is None:
            return None
        from copy import deepcopy

        from .migrations import migrate_config

        # The deepcopy is belt-and-braces, not a guard against a known mutation:
        # every hop in the chain already copies before it transforms and returns
        # its input unchanged when it does not. Both of this function's callers
        # pass a freshly deserialised body, so there is nothing to protect today.

        try:
            return migrate_config(deepcopy(body))
        except Exception as e:  # noqa: BLE001 — a read must not fail on this
            logger.warning(
                f"Could not convert a stored configuration to the current format; "
                f"returning it as stored: {e}",
                exc_info=True,
            )
            return body

    def _published_body_from_head(
        self, profile: str, revision: int
    ) -> Optional[Dict[str, Any]]:
        """The head's configuration as `revision`'s body, or None if unproven."""
        item = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"}
        ).get("Item")
        if not item or not self._is_published_and_latest(item, revision):
            return None
        entry = self.revisions.get_entry(profile, revision)
        if entry is None:
            return None
        head = self._decompress_item(item)
        if not self._head_is_revision(head, entry):
            logger.warning(
                f"Revision r{revision} of configuration profile '{profile}' has no "
                f"stored body, and the profile head cannot be shown to be that "
                f"revision. {EXPIRED_REVISION_REMEDY}"
            )
            return None
        body = self._config_of_head(head)
        logger.warning(
            f"Revision r{revision} of configuration profile '{profile}' has no stored "
            f"body (expired under the Configuration bucket's DataRetentionInDays "
            f"lifecycle rule); using the profile head, which is that revision"
        )
        return body

    @staticmethod
    def _is_published_and_latest(item: Dict[str, Any], revision: int) -> bool:
        """Whether a head item names `revision` as both its published and newest."""
        return (
            coerce_int(item.get("PublishedRevision")) == revision
            and coerce_int(item.get("LatestRevision")) == revision
        )

    @classmethod
    def _config_of_head(cls, head: Dict[str, Any]) -> Dict[str, Any]:
        """The configuration a decompressed head item serves, shaped as a body."""
        return cls._config_to_dict(ConfigurationRecord.from_dynamodb_item(head).config)

    @staticmethod
    def _head_is_revision(head: Dict[str, Any], entry: Dict[str, Any]) -> bool:
        """
        Whether a decompressed head item holds exactly the revision `entry` records.

        Proven by the stored-content hash the revision recorded, or, for revisions
        cut before that hash existed, by the head not having been written since the
        revision was cut. The second rule accepts the head the revision's own save
        wrote, so it accepts it for a pre-history backfill an earlier release
        published on an unchanged save too, although that save may have stored the
        configuration differently from the backfill (`True` swapped for `1` where
        the configuration model leaves a value untyped, as in a class).
        """
        recorded = entry.get("storedHash")
        if recorded:
            return recorded == _stored_content_hash(head)
        written_at = _parse_timestamp(head.get("UpdatedAt"))
        cut_at = _parse_timestamp(entry.get("createdAt"))
        return written_at is not None and cut_at is not None and written_at <= cut_at

    def _stored_hash_of_body(self, profile: str, body: Dict[str, Any]) -> str:
        """The stored-content hash a head holding `body` would have."""
        config_dict = {k: v for k, v in body.items() if k != _FULL_CONFIG_MARKER}
        config_dict.pop("config_type", None)
        item = ConfigurationRecord(
            configuration_type=CONFIG_TYPE_CONFIG,
            version=profile,
            config=IDPConfig(**config_dict),
        ).to_dynamodb_item()
        item[_FULL_CONFIG_MARKER] = _FULL_CONFIG_VALUE
        return _stored_content_hash(item)

    def _published_configuration(
        self, profile: Optional[str], revision: int
    ) -> Optional[Dict[str, Any]]:
        """
        The configuration published revision `revision` of `profile` holds, read the
        way the head a save replaces is read, or None when its body cannot be read.

        A save is compared with this to decide whether it changes the profile,
        because new documents run the published revision, and a release can change
        what a stored head reads as without anyone saving it. The head leaves out
        an empty value while empty is that setting's default
        (`ConfigurationRecord._omit_rollback_hostile_defaults`), but a revision
        body holds it as `null`. Once a later release makes the default a value,
        the head reads that value and the revision, which documents run, still
        reads empty, so a save of the same settings changes nothing the head shows
        and does change what documents run. Validated on its own, as the head is,
        so a setting the revision lacks reads as its default on both sides and
        does not count as a change.

        Only the stored body is read. Once it has expired, the head can stand in
        for it only when the head is that revision (`_read_revision_body`), and
        then the head the save replaces is the same comparison. None as well when
        history is disabled or no revision is published; a read that fails is
        logged and also gives None.
        """
        if not profile or revision < 1 or not self.revisions.enabled:
            return None
        try:
            body = self._migrated_body(self.revisions.get_body(profile, revision))
            if body is None:
                return None
            return self._config_to_dict(
                IDPConfig(
                    **{
                        k: v
                        for k, v in body.items()
                        if k not in (_FULL_CONFIG_MARKER, "config_type")
                    }
                )
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"Could not read r{revision} of '{profile}' to compare a save with "
                f"it; comparing with the configuration the save replaces: {e}"
            )
            return None

    def _refresh_published_stored_hash(
        self, profile: str, previous_head: Optional[Dict[str, Any]] = None
    ) -> None:
        """
        Record the stored-content hash a head holding the published revision has
        under the current code.

        Computed from the revision's own body or, once that has expired, from the
        configuration in `previous_head`, the decompressed head the save replaced,
        provided that head passes the proof a pinned read applies. Never computed
        from the head the save wrote, so a head changed by a writer that cut no
        revision is never recorded as the published revision. Best effort: a save
        never fails because this could not be recorded.
        """
        try:
            published = self.resolve_published_revision(profile)
            if published is None:
                return
            entry = self.revisions.get_entry(profile, published)
            if entry is None:
                return
            body = self.revisions.get_body(profile, published)
            if body is None:
                if previous_head is None or not (
                    self._is_published_and_latest(previous_head, published)
                    and self._head_is_revision(previous_head, entry)
                ):
                    return
                body = self._config_of_head(previous_head)
            stored_hash = self._stored_hash_of_body(profile, body)
            if entry.get("storedHash") != stored_hash:
                self.revisions.update_entry(profile, published, storedHash=stored_hash)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"Could not refresh the stored-content hash of '{profile}': {e}"
            )

    def _load_revision_config(self, profile: str, revision: int) -> IDPConfig:
        """
        Load a pinned revision as a validated IDPConfig.

        Raises rather than falling back to the profile head: a document or test run
        pinned to r5 must never be silently processed under r9. A wrong-config run
        that looks successful is worse than a failed one, because its numbers go
        into a comparison. The head is used only when it provably *is* r5 and r5's
        body has expired (`_read_revision_body`).
        """
        body = self._read_revision_body(profile, revision)
        if body is None:
            raise ValueError(
                f"Revision r{revision} of configuration profile '{profile}' is not "
                f"available (deleted, pruned, expired under the Configuration "
                f"bucket's DataRetentionInDays lifecycle rule, or history is "
                f"disabled). {EXPIRED_REVISION_REMEDY}"
            )
        logger.info(f"Loaded configuration profile '{profile}' revision r{revision}")
        return self._resolved_revision(profile, revision, body)

    def _resolved_revision(
        self, profile: str, revision: int, body: Dict[str, Any]
    ) -> IDPConfig:
        """
        A revision body as documents pinned to it run it: resolved against the
        current `default` profile through `_resolve_against_default`, the merge the
        profile head goes through, so a setting the revision lacks (one added in a
        later release) takes `default`'s value rather than the model's own default,
        and every setting it holds is kept as saved, an empty one included (#1955).
        The stored body is not changed.
        """
        config_dict = {k: v for k, v in body.items() if k != _FULL_CONFIG_MARKER}
        config_dict.pop("config_type", None)
        default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
        resolved, _ = self._resolve_against_default(
            f"{profile} r{revision}",
            config_dict,
            default_config if isinstance(default_config, IDPConfig) else None,
            unresolved=lambda: IDPConfig(**config_dict),
        )
        if resolved is None:  # pragma: no cover — `unresolved` returns or raises
            raise ValueError(f"Revision r{revision} of '{profile}' did not resolve")
        return resolved

    def resolve_published_revision(self, profile: str) -> Optional[int]:
        """
        The revision a new document processed under this profile should be pinned to.

        Returns None when the profile has no revision history (an older deployment,
        or a profile untouched since the upgrade), in which case consumers fall back
        to the profile head — the pre-revision behavior.
        """
        try:
            item = (
                self.table.get_item(
                    Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
                    ProjectionExpression="PublishedRevision",
                ).get("Item")
                or {}
            )
        except ClientError as e:
            logger.warning(
                f"Could not resolve the published revision for '{profile}': {e}"
            )
            return None
        published = item.get("PublishedRevision")
        return int(published) if published is not None else None

    def restore_revision(
        self,
        profile: str,
        revision: int,
        created_by: Optional[str] = None,
        *,
        write_guard: Optional[WriteGuard] = None,
    ) -> int:
        """
        Restore an earlier revision by saving it as the profile's newest revision.

        Restoring never rewrites history: the restored configuration becomes a
        *new* revision, so the state being replaced remains inspectable. Returns
        the new revision number.

        Not subject to `_reject_inert_gating_hooks` (#982), for the same reason
        reset-to-default is not: the whole revision body is restored atomically, so
        `use_aws_blueprints` and any pipeline hook travel together and no combination is created
        that was not once live in this profile. Refusing would also make a revision
        unrestorable with no way to edit it first. The dispatcher's runtime audit
        still reports an inert hook on every document.

        ``write_guard`` (see :data:`WriteGuard`) is called with the profile's current
        configuration and the restored one before anything is saved.

        Raises:
            ValueError: If the revision is not retained or is unreadable
        """
        attempt = 0
        while True:
            attempt += 1
            # Read before the configuration the guard compares against, and write
            # conditionally on it, so the guard judges the configuration this
            # restore actually replaces.
            token = self.read_profile_token(profile)
            body = self._read_revision_body(profile, revision)
            if body is None:
                raise ValueError(
                    f"Revision r{revision} of profile '{profile}' is no longer available"
                )
            # Restored as a pinned read runs it, so the new head resolves exactly as
            # a document pinned to the restored revision does (#1955).
            restored = self._resolved_revision(profile, revision, body)
            if write_guard is not None:
                write_guard(
                    self._get_full_config_for_version(profile), restored, profile
                )
            try:
                cut = self.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    restored,
                    version=profile,
                    created_by=created_by,
                    revision_notes=f"Restored from r{revision}",
                    expected_head=token,
                )
            except ConfigurationConflictError:
                if attempt == _PROFILE_WRITE_ATTEMPTS:
                    raise
                logger.info(
                    f"Configuration profile '{profile}' changed during a restore "
                    f"(attempt {attempt}); restoring against the newer configuration"
                )
                continue
            if cut is not None:
                return cut
            # The restored configuration is what the profile already runs, so no
            # revision was cut: the published one is the answer.
            return self.resolve_published_revision(profile) or revision

    def label_revision(
        self,
        profile: str,
        revision: int,
        label: Optional[str] = None,
        notes: Optional[str] = None,
        may_replace_label: bool = True,
    ) -> bool:
        """
        Attach a label/notes to a revision.

        A labeled revision is exempt from retention pruning — labeling is how a
        user says "keep this one".

        With ``may_replace_label=False`` (a caller who is not an Admin) a label
        may be set on an unlabelled revision, but an existing label may not be
        cleared or replaced: clearing it would let retention delete the revision,
        and deleting a revision is Admin-only. Re-sending the stored label, and
        changing only ``notes``, are allowed. The stored label is read inside the
        same guarded write, so a label set concurrently is not overwritten.

        Raises:
            PermissionError: ``may_replace_label`` is False and the request would
                clear or replace the revision's existing label.
        """
        changes: Dict[str, Any] = {}
        if label is not None:
            changes["label"] = label[:100] or None
        if notes is not None:
            changes["notes"] = notes[:500] or None
        if not changes:
            return False
        guard: Optional[Callable[[Dict[str, Any]], None]] = None
        if not may_replace_label and "label" in changes:
            requested = changes["label"]

            def refuse_label_change(stored: Dict[str, Any]) -> None:
                refusal = label_change_refusal(stored.get("label"), requested)
                if refusal:
                    raise PermissionError(refusal)

            guard = refuse_label_change
        return self.revisions.update_entry(profile, revision, guard=guard, **changes)

    def mark_revision_pinned(self, profile: str, revision: int) -> bool:
        """Protect a revision from pruning because a test run scored against it."""
        return self.revisions.mark_pinned(profile, revision)

    def delete_revision(self, profile: str, revision: int) -> bool:
        """
        Delete one revision.

        Raises:
            ValueError: If the revision is the one the profile head reflects
        """
        head = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
            ProjectionExpression="PublishedRevision",
        ).get("Item", {})
        published = head.get("PublishedRevision")
        if published is not None and int(published) == int(revision):
            raise ValueError(
                f"Cannot delete r{revision}: it is the current configuration of "
                f"profile '{profile}'"
            )
        # A configuration prefix mapping that pins this revision would be left
        # naming a configuration that no longer exists, and every document
        # arriving under its prefix would fail. Refused like deleting a profile a
        # mapping names: the mapping is an operator's routing decision, so it is
        # repointed or deleted first rather than on their behalf. A read failure
        # propagates, because "cannot tell" must not read as "nothing pins it".
        from .prefix_mappings import PrefixMappingStore

        pinning = sorted(
            entry["prefix"]
            for entry in PrefixMappingStore(self.table).list()
            if entry["configProfile"] == profile
            and entry["configRevision"] == int(revision)
        )
        if pinning:
            raise ValueError(
                f"Cannot delete r{revision} of profile '{profile}': it is pinned by "
                f"{len(pinning)} configuration prefix mapping(s) "
                f"({', '.join(pinning)}). Repoint or delete them first."
            )
        return self.revisions.delete(profile, revision)

    def profile_write_refusal(
        self, profile: str, creator_scope: Any = NO_CREATE
    ) -> Optional[str]:
        """Why a caller who is not an Admin may not write this profile, or None.

        See :meth:`profile_write_check`, which this returns the refusal of.
        """
        return self.profile_write_check(profile, creator_scope).refusal

    def profile_write_check(
        self, profile: str, creator_scope: Any = NO_CREATE
    ) -> "ProfileWriteCheck":
        """Whether a caller who is not an Admin may write this profile.

        Two kinds of profile are written by Admins only, whichever operation
        writes them, and a third depends on the caller's scope:

        - ``default``, which an Admin changes with Save as Default;
        - a stack-managed profile, which a stack update revises;
        - a profile that does not exist yet, Admin-only unless the caller's configuration
          scope, ``creator_scope``, lets them create it (an unscoped Author may
          create any new name, a scoped Author a name one of their pattern entries
          matches; see :func:`profile_create_refusal`). Without a scope only an
          Admin creates a profile.

        Decided from the stored profile rather than from the request, so every
        route that writes a profile's configuration applies the same rule. The
        profile listing reports the same decision for each profile it lists as
        ``adminOnlyWrite`` (see :func:`admin_only_write_reason`). The result also
        says whether the profile existed, so the write can be held to the same
        state (``must_exist`` for an edit, ``must_be_new`` for a create).
        """
        if profile == DEFAULT_VERSION:
            return ProfileWriteCheck(
                admin_only_write_reason(profile, exists=True, managed=False),
                exists=True,
            )
        # Read consistently: an authorization decision must not be made from a
        # copy older than a write that just marked the profile stack-managed.
        item = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"},
            ConsistentRead=True,
        ).get("Item")
        record = (
            ConfigurationRecord.from_dynamodb_item(self._decompress_item(item))
            if isinstance(item, dict)
            else None
        )
        return ProfileWriteCheck(
            admin_only_write_reason(
                profile,
                exists=record is not None,
                managed=record is not None
                and getattr(record.config, "managed", False) is True,
                creator_scope=creator_scope,
            ),
            exists=record is not None,
        )

    def revision_run_refusal(
        self, profile: str, revision: Optional[int]
    ) -> Optional[str]:
        """Why a caller who is not an Admin may not run `profile` at `revision`, or None.

        Choosing which revision of a profile new documents run is the same
        decision as restoring that revision, so it follows the same rule
        (:meth:`profile_write_refusal`):

        - no revision named, or the profile's published revision: anyone who may
          use the profile may run it;
        - any other revision of a profile the caller may write: allowed, since the
          caller could restore that revision and run it anyway;
        - any other revision of ``default`` or of a stack-managed profile: Admins
          only.

        Upload and reprocess apply it to the revision the caller names, for a
        caller who is not an Admin.
        """
        if revision is None:
            return None
        try:
            number = int(revision)
        except (TypeError, ValueError):
            return "revision must be a whole number"
        published = self.resolve_published_revision(profile)
        if published is not None and number == published:
            return None
        if self.profile_write_refusal(profile) is None:
            return None
        return (
            f"Only an Admin can run a revision of Configuration Profile "
            f"'{profile}' other than its current one. Leave the revision unset to "
            f"run its current configuration."
        )

    def _stored_managed(self, profile: str, head: Dict[str, Any]) -> bool:
        """Whether a listed profile head is stored as stack-managed.

        Decided as `profile_write_refusal` decides it, so the listing and the write
        check cannot disagree. The head's `Managed` attribute, which every head
        written since the attribute was introduced carries, is parsed as the
        validated read parses it (a string such as "true" included). A head without
        it is read in full, since the validated read then falls back to a `managed`
        key an older writer left in the body. A value the validated read cannot
        parse raises, as it does there.

        The listing is not an authorization decision: its reads are not
        consistent, so a profile saved a moment ago can list with the decision
        it had before, and every write route decides again on its own consistent
        read. The full read costs one item per head without the attribute; a
        head gains the attribute on its next save.
        """
        if "Managed" in head:
            parsed = IDPConfig.model_validate({"managed": head["Managed"]})
            return parsed.managed is True
        item = self.table.get_item(
            Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{profile}"}
        ).get("Item")
        if not isinstance(item, dict):
            return False
        record = ConfigurationRecord.from_dynamodb_item(self._decompress_item(item))
        return getattr(record.config, "managed", False) is True

    def activate_version(self, version: str) -> None:
        """
        Activate a specific Config version and deactivate all others.

        Args:
            version: Version to activate

        Raises:
            ValueError: If version doesn't exist, or is a reserved name
            ClientError: If DynamoDB operation fails
        """
        if version in RESERVED_VERSION_NAMES:
            raise ValueError(
                f"'{version}' is a reserved name, not a configuration profile"
            )
        try:
            # Verify the version exists
            response = self.table.get_item(
                Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"}
            )
            if not response.get("Item"):
                raise ValueError(f"Config version {version} not found")

            # Deactivate all currently active versions
            for version_dict in self.list_config_versions():
                if version_dict.get("isActive"):
                    self.table.update_item(
                        Key={
                            "Configuration": f"{CONFIG_TYPE_CONFIG}#{version_dict.get('versionName')}"
                        },
                        UpdateExpression="SET IsActive = :false",
                        ExpressionAttributeValues={":false": False},
                    )

            # Activate the target version
            self.table.update_item(
                Key={"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"},
                UpdateExpression="SET IsActive = :true",
                ExpressionAttributeValues={":true": True},
            )
            self._write_active_pointer(version)
            logger.info(f"Activated Config version {version}")
        except ClientError as e:
            logger.error(f"Error activating version {version}: {e}")
            raise

    def _write_active_pointer(self, version: str) -> None:
        """
        Record the active profile in a sentinel item so resolving it is a single
        get_item.

        resolve_active_version() runs once per document at queue time. Deriving it
        from list_config_versions() means a full table scan on the hot path, and
        DynamoDB bills a scan on total item size regardless of the projection —
        so it got more expensive with every profile added. The pointer is a
        cache: IsActive on the profile items remains the source of truth, and a
        missing or stale pointer falls back to the scan.
        """
        try:
            self.table.put_item(
                Item={
                    "Configuration": ACTIVE_POINTER_KEY,
                    "ActiveVersion": version,
                    "UpdatedAt": datetime.datetime.now(datetime.timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z"),
                }
            )
        except ClientError as e:
            # Non-fatal: resolution falls back to the scan.
            logger.warning(f"Could not write the active-profile pointer: {e}")

    def active_version_from_pointer(self) -> Optional[str]:
        """The active profile's name from the pointer item alone, or None.

        One ``GetItem``, never a ``Scan``: for per-request callers that must not
        cost more as profiles are added (the hook-only refusals, #2611). None
        means the pointer is absent, which ``ensure_active_pointer`` makes
        unreachable on a deployed stack. A read error is raised.
        """
        pointer = self.table.get_item(
            Key={"Configuration": ACTIVE_POINTER_KEY},
            ProjectionExpression="ActiveVersion",
        ).get("Item")
        if pointer and pointer.get("ActiveVersion"):
            return str(pointer["ActiveVersion"])
        return None

    def ensure_active_pointer(self) -> Optional[str]:
        """Write the active-profile pointer when it is absent; return what it names.

        Run at deploy and upgrade time (the UpdateDefaultConfig custom resource),
        where one scan is acceptable, so a stack deployed before the pointer
        existed gets one and the per-request readers never need the scan
        fallback. An existing pointer is left alone. The profile marked
        ``IsActive`` is recorded, or ``default`` when none is, which is what
        ``resolve_active_version`` answers in that case.
        """
        existing = self.active_version_from_pointer()
        if existing:
            return existing
        active = None
        for version_dict in self.list_config_versions(raise_errors=True):
            if version_dict.get("isActive") and version_dict.get("versionName"):
                active = str(version_dict["versionName"])
                break
        version = active or DEFAULT_VERSION
        self._write_active_pointer(version)
        logger.info(f"Backfilled the active-profile pointer: {version}")
        return version

    def resolve_active_version(self, raise_errors: bool = False) -> str:
        """
        Resolve the configuration version a new document should be processed under.

        Returns the IsActive=true version's name, or DEFAULT_VERSION when no
        version is marked active. The latter is a NORMAL state, not an error: a
        freshly deployed stack writes Config#default with no IsActive attribute
        at all (the Create path calls activate_version, but inside a log-only
        except), so documents legitimately process under the default until an
        admin activates something.

        Callers should use this to STAMP document.config_version at queue time
        rather than leaving it None and letting each downstream consumer resolve
        it independently. Every consumer that re-resolved on its own was a place
        the resolution could disagree or silently fail — which is what issue #599
        was.

        Reads the active-profile pointer first (a single get_item), falling back
        to a paginated scan of every profile when the pointer is absent — which
        is the case on a stack deployed before the pointer existed, until the
        next activation writes it. The fallback paginates, so it cannot miss an
        active row that sorts late.

        Args:
            raise_errors: Raise when the profiles cannot be read instead of
                degrading to DEFAULT_VERSION. For a caller that must know the
                answer rather than have a usable one — `bda_routing` on behalf of
                the processChanges resolver, which refuses rather than guesses.
                A failed pointer read still falls back to the scan, which reads
                the same answer from the profiles.

        Returns:
            The active version name, or DEFAULT_VERSION if none is active.
        """
        try:
            pointer = self.table.get_item(
                Key={"Configuration": ACTIVE_POINTER_KEY},
                ProjectionExpression="ActiveVersion",
            ).get("Item")
            if pointer and pointer.get("ActiveVersion"):
                return str(pointer["ActiveVersion"])
        except Exception as e:  # noqa: BLE001
            # Not raised even under `raise_errors`: the scan below reads the same
            # answer from the profiles themselves, and raises if IT fails.
            logger.warning(
                f"Could not read the active-profile pointer ({e}); scanning instead"
            )

        try:
            for version_dict in self.list_config_versions(raise_errors=raise_errors):
                if version_dict.get("isActive"):
                    name = version_dict.get("versionName")
                    if name:
                        return name
        except Exception as e:  # noqa: BLE001
            if raise_errors:
                raise
            # Never fail a document over this — the default is always readable.
            logger.warning(
                f"Could not resolve the active config version ({e}); "
                f"falling back to '{DEFAULT_VERSION}'"
            )
            return DEFAULT_VERSION
        # Note: list_config_versions() swallows ClientError and returns [], so a
        # throttled scan also lands here rather than in the except above. It logs
        # its own error first, so the failure is still visible — but treat this
        # message as "no active version was FOUND", not proof none is set.
        logger.info(f"No active config version is set; using '{DEFAULT_VERSION}'")
        return DEFAULT_VERSION

    def list_config_versions(self, raise_errors: bool = False) -> List[Dict[str, Any]]:
        """
        List all Configuration Profiles.

        Sentinel records under the same `Config#` prefix (the active-profile
        pointer) are skipped — this list feeds the scope-filtered profile
        dropdowns, so a sentinel leaking in would appear to users as a profile
        with no configuration.

        Returns:
            List of profile info dicts with versionName, isActive, createdAt,
            updatedAt, description, bdaProjectArn, bdaSyncStatus,
            bdaLastSyncedAt, managed, adminOnlyWrite, latestRevision,
            publishedRevision, requireLambdaHook. ``adminOnlyWrite`` is True when only an Admin may
            write the profile, by the rule `profile_write_refusal` applies.
        """
        try:
            # DynamoDB scan returns at most 1MB per call, so paginate through
            # LastEvaluatedKey to ensure every config version is returned. Without
            # this loop, versions beyond the first page are silently dropped.
            scan_kwargs = {
                "FilterExpression": "begins_with(Configuration, :config_prefix)",
                "ExpressionAttributeValues": {
                    ":config_prefix": f"{CONFIG_TYPE_CONFIG}#"
                },
                "ProjectionExpression": "Configuration, IsActive, CreatedAt, UpdatedAt, Description, BdaProjectArn, BdaSyncStatus, BdaLastSyncedAt, Managed, LatestRevision, PublishedRevision, RequireLambdaHook, #storage, #format",
                # The storage markers say whether a head holds a configuration at
                # all: a record without either holds no settings, and follows
                # default's hook-only setting (#2611, is_empty_profile_body).
                "ExpressionAttributeNames": {
                    "#storage": _COMPRESSED_STORAGE_MARKER,
                    "#format": _FULL_CONFIG_MARKER,
                },
            }

            versions = []
            empty_heads: List[Dict[str, Any]] = []
            while True:
                response = self.table.scan(**scan_kwargs)
                for item in response.get("Items", []):
                    config_key = item.get("Configuration", "")
                    if "#" in config_key:
                        _, version = config_key.split("#", 1)
                        if version in RESERVED_VERSION_NAMES:
                            continue
                        latest = item.get("LatestRevision")
                        published = item.get("PublishedRevision")
                        try:
                            managed = self._stored_managed(version, item)
                            admin_only = (
                                admin_only_write_reason(
                                    version, exists=True, managed=managed
                                )
                                is not None
                            )
                        except Exception as e:  # noqa: BLE001 - one bad head must not hide every profile
                            # Undecidable. Listed as Admin-only, so a picker offers
                            # it only to an Admin (the write check decides on its
                            # own read), while `managed` keeps the attribute the
                            # head carries: readers of `managed` treat it as "the
                            # stack owns this", which an unknown is not.
                            logger.warning(
                                f"Could not tell whether profile '{version}' is "
                                f"stack-managed: {e}"
                            )
                            managed = item.get("Managed", False) is True
                            admin_only = True
                        versions.append(
                            {
                                "versionName": version,
                                "isActive": item.get("IsActive"),
                                "createdAt": item.get("CreatedAt"),
                                "updatedAt": item.get("UpdatedAt"),
                                "description": item.get("Description", ""),
                                "bdaProjectArn": item.get("BdaProjectArn"),
                                "bdaSyncStatus": item.get("BdaSyncStatus"),
                                "bdaLastSyncedAt": item.get("BdaLastSyncedAt"),
                                "managed": managed,
                                "adminOnlyWrite": admin_only,
                                "latestRevision": int(latest)
                                if latest is not None
                                else None,
                                "publishedRevision": int(published)
                                if published is not None
                                else None,
                                # Written by every save since hook-only profiles
                                # exist; an older head with a configuration has
                                # none and is not one. A head with no
                                # configuration is resolved below.
                                "requireLambdaHook": item.get("RequireLambdaHook")
                                is True,
                            }
                        )
                        if (
                            "RequireLambdaHook" not in item
                            and _COMPRESSED_STORAGE_MARKER not in item
                            and _FULL_CONFIG_MARKER not in item
                        ):
                            empty_heads.append(versions[-1])

                last_evaluated_key = response.get("LastEvaluatedKey")
                if not last_evaluated_key:
                    break
                scan_kwargs["ExclusiveStartKey"] = last_evaluated_key

            # A profile with nothing stored follows default's hook-only setting,
            # as the Configuration page and the per-request check read it.
            default_flag = next(
                (
                    v["requireLambdaHook"]
                    for v in versions
                    if v["versionName"] == DEFAULT_VERSION
                ),
                False,
            )
            for head in empty_heads:
                head["requireLambdaHook"] = default_flag
            return versions

        except ClientError as e:
            logger.error(f"Error listing config versions: {e}")
            # Callers that must tell "no profiles" from "could not read" (the review
            # queue directory fails closed) ask for the error instead of [].
            if raise_errors:
                raise
            return []

    # ===== BDA Project Tracking Methods =====

    def get_bda_project_arn(
        self, version: str, raise_errors: bool = False
    ) -> Optional[str]:
        """
        Get the BDA project ARN linked to a config version.

        Args:
            version: Config version name
            raise_errors: Raise a failed read instead of answering None, which
                reads as "no project linked" and so as pipeline mode.

        Returns:
            BDA project ARN string, or None if no project is linked
        """
        try:
            key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"}
            response = self.table.get_item(
                Key=key, ProjectionExpression="BdaProjectArn"
            )
            item = response.get("Item")
            if item:
                return item.get("BdaProjectArn")
            return None
        except ClientError as e:
            if raise_errors:
                raise
            logger.error(f"Error getting BDA project ARN for version {version}: {e}")
            return None

    def bda_project_owned_by(self, version: str, arn: str) -> bool:
        """Whether this deployment created the BDA project ``arn`` for ``version``
        and no other profile links it.

        A profile's ``BdaProjectArn`` may name any project in the account and
        Region (``syncBdaIdp`` links an explicit ARN), so it alone does not say
        the project belongs to this profile. The projects this deployment creates
        are recorded in a ``BdaProject#<version>`` row
        (``BlueprintService.get_or_create_project_for_version``). The project
        is owned when that row names ``arn`` and no other ``Config#`` head records
        it as ``BdaProjectArn``. Deleting a profile deletes its linked project
        only when this is True.

        Every read is consistent and a failed read raises, so "cannot tell" never
        reads as "owned".
        """
        if not arn:
            return False
        # Textract Insights projects are recorded under their own prefix (see
        # BlueprintService._tracking_prefix), so the row is chosen by the
        # service the ARN names.
        from idp_common.blueprints.backend import (
            BACKEND_TEXTRACT_INSIGHTS,
            backend_for_project_arn,
        )

        prefix = (
            "TextractInsightsProject#"
            if backend_for_project_arn(arn) == BACKEND_TEXTRACT_INSIGHTS
            else "BdaProject#"
        )
        row = self.table.get_item(
            Key={"Configuration": f"{prefix}{version}"},
            ConsistentRead=True,
        ).get("Item")
        if not isinstance(row, dict) or row.get("ProjectArn") != arn:
            return False
        own_key = f"{CONFIG_TYPE_CONFIG}#{version}"
        scan_kwargs: Dict[str, Any] = {
            "FilterExpression": (
                "begins_with(Configuration, :prefix) AND BdaProjectArn = :arn"
            ),
            "ExpressionAttributeValues": {
                ":prefix": f"{CONFIG_TYPE_CONFIG}#",
                ":arn": arn,
            },
            "ProjectionExpression": "Configuration",
            "ConsistentRead": True,
        }
        while True:
            response = self.table.scan(**scan_kwargs)
            for item in response.get("Items", []):
                if item.get("Configuration") != own_key:
                    return False
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return True
            scan_kwargs["ExclusiveStartKey"] = last_key

    def profiles_for_bda_project(self, arn: str) -> List[str]:
        """The profiles this deployment associates with the project ``arn``.

        A profile is associated when its head records ``arn`` as its
        ``BdaProjectArn``, or when this deployment created the project for it (its
        ``BdaProject#<profile>`` or ``TextractInsightsProject#<profile>`` row
        names ``arn``), whether or not it still links it, as long as the profile still
        exists: that row outlives a deleted profile. Sorted, without
        duplicates. Every read is consistent and a failed read raises, so "cannot
        tell" never reads as "no profile".
        """
        if not arn:
            return []
        head_prefix = f"{CONFIG_TYPE_CONFIG}#"
        created_prefixes = ("BdaProject#", "TextractInsightsProject#")
        scan_kwargs: Dict[str, Any] = {
            "FilterExpression": (
                "(begins_with(Configuration, :head) AND BdaProjectArn = :arn) OR "
                "((begins_with(Configuration, :bda) OR "
                "begins_with(Configuration, :textract)) AND ProjectArn = :arn)"
            ),
            "ExpressionAttributeValues": {
                ":head": head_prefix,
                ":bda": created_prefixes[0],
                ":textract": created_prefixes[1],
                ":arn": arn,
            },
            "ProjectionExpression": "Configuration",
            "ConsistentRead": True,
        }
        linked = set()
        created_for = set()
        while True:
            response = self.table.scan(**scan_kwargs)
            for item in response.get("Items", []):
                key = str(item.get("Configuration") or "")
                if key.startswith(head_prefix) and len(key) > len(head_prefix):
                    linked.add(key[len(head_prefix) :])
                    continue
                for prefix in created_prefixes:
                    if key.startswith(prefix) and len(key) > len(prefix):
                        created_for.add(key[len(prefix) :])
                        break
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            scan_kwargs["ExclusiveStartKey"] = last_key
        # A project-created row outlives a deleted profile, so only a profile that
        # still exists is associated through one.
        for profile in sorted(created_for - linked):
            head = self.table.get_item(
                Key={"Configuration": f"{head_prefix}{profile}"},
                ProjectionExpression="Configuration",
                ConsistentRead=True,
            ).get("Item")
            if head:
                linked.add(profile)
        return sorted(linked)

    def set_bda_project_arn(
        self, version: str, arn: str, sync_status: str = "synced"
    ) -> None:
        """
        Set or update the BDA project ARN and sync status for a config version.

        Args:
            version: Config version name
            arn: BDA project ARN to link
            sync_status: Sync status ("synced", "out-of-sync", "creating")
        """
        import datetime

        try:
            key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"}
            timestamp = datetime.datetime.utcnow().isoformat() + "Z"
            self.table.update_item(
                Key=key,
                UpdateExpression="SET BdaProjectArn = :arn, BdaSyncStatus = :status, BdaLastSyncedAt = :ts",
                ExpressionAttributeValues={
                    ":arn": arn,
                    ":status": sync_status,
                    ":ts": timestamp,
                },
            )
            logger.info(
                f"Set BDA project ARN for version {version}: {arn} (status: {sync_status})"
            )
        except ClientError as e:
            logger.error(f"Error setting BDA project ARN for version {version}: {e}")
            raise

    def clear_bda_project_arn(self, version: str) -> None:
        """
        Remove BDA project tracking for a config version (unlink).

        Args:
            version: Config version name
        """
        try:
            key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"}
            self.table.update_item(
                Key=key,
                UpdateExpression="REMOVE BdaProjectArn, BdaSyncStatus, BdaLastSyncedAt",
            )
            logger.info(f"Cleared BDA project ARN for version {version}")
        except ClientError as e:
            logger.error(f"Error clearing BDA project ARN for version {version}: {e}")
            raise

    def set_bda_sync_status(self, version: str, status: str) -> None:
        """
        Update just the BDA sync status for a config version.

        Args:
            version: Config version name
            status: New sync status ("synced", "needs-sync", "out-of-sync", "creating")
        """
        try:
            key = {"Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"}
            self.table.update_item(
                Key=key,
                UpdateExpression="SET BdaSyncStatus = :status",
                ExpressionAttributeValues={":status": status},
            )
            logger.info(f"Updated BDA sync status for version {version}: {status}")
        except ClientError as e:
            logger.error(f"Error updating BDA sync status for version {version}: {e}")
            raise

    def delete_configuration(
        self, config_type: str, version: Optional[str] = None
    ) -> None:
        """
        Delete configuration from DynamoDB.

        Args:
            config_type: Configuration type to delete
            version: Config version (required for Config type)

        Raises:
            ClientError: If DynamoDB operation fails
            ValueError: If version is required but not provided, or trying to delete active/default version
        """
        try:
            if config_type == CONFIG_TYPE_CONFIG:
                if version is None:
                    raise ValueError("Version is required for Config type")
                if version in RESERVED_VERSION_NAMES:
                    raise ValueError(
                        f"'{version}' is a reserved name, not a configuration profile"
                    )

                # Prevent deletion of default version
                if version.lower() == DEFAULT_VERSION.lower():
                    raise ValueError(
                        f"Cannot delete the '{DEFAULT_VERSION}' configuration version"
                    )

                record = self._read_record(CONFIG_TYPE_CONFIG, version)
                logger.info(
                    f"Checking version {version} for deletion. Record found: {record is not None}, Is active: {record.is_active if record else 'N/A'}"
                )
                if not record:
                    raise ValueError(f"Version: {version} not found in configurations")
                if record and record.is_active:
                    raise ValueError(
                        f"Cannot delete active version {version}. Activate another version first."
                    )
                key = f"{CONFIG_TYPE_CONFIG}#{version}"
            else:
                key = config_type
            self.table.delete_item(Key={"Configuration": key})
            logger.info(f"Deleted configuration: {key}")
            if config_type == CONFIG_TYPE_CONFIG and version:
                # Drop the profile's revision history too: leaving orphaned
                # bodies in S3 would keep paying storage for a profile nothing
                # can reach, and a later profile of the same name would appear
                # to inherit the deleted one's history.
                try:
                    self.revisions.delete_profile(version)
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        f"Could not delete revision history for '{version}': {e}"
                    )
        except ClientError as e:
            logger.error(f"Error deleting configuration {config_type}: {e}")
            raise

    # ===== Pricing Configuration Methods =====

    def get_merged_pricing(self) -> Optional[PricingConfig]:
        """
        Get the effective pricing configuration: DefaultPricing with CustomPricing laid over it.

        The saved rows are applied per model and per unit
        (``merge_utils.overlay_pricing_rows``): a saved unit replaces the default
        unit of the same name, a saved unit or entry the defaults lack is added,
        and a default entry or unit the saved table does not mention is kept. So a
        model a later release adds to the defaults is priced on a stack that saved
        the Pricing page earlier, and a default row deleted in the editor comes
        back. A saved rate still wins over a later corrected default for the same
        unit, until the record is deleted (``delete_custom_pricing``).

        Only this reader merges; the stored records are unchanged, and the Pricing
        page still saves the full table.

        Returns:
            Merged PricingConfig with custom overrides applied, or None if not found
        """
        from copy import deepcopy

        default_config = self.get_configuration(CONFIG_TYPE_DEFAULT_PRICING)
        if default_config is None:
            logger.warning("DefaultPricing not found in DynamoDB")
            return None

        if not isinstance(default_config, PricingConfig):
            logger.warning(
                f"Expected PricingConfig but got {type(default_config).__name__}"
            )
            return None

        custom_config = self.get_configuration(CONFIG_TYPE_CUSTOM_PRICING)
        if custom_config is None:
            logger.info("No CustomPricing found, returning DefaultPricing")
            return default_config

        if not isinstance(custom_config, PricingConfig):
            logger.warning(
                f"CustomPricing is not PricingConfig, returning DefaultPricing"
            )
            return default_config

        default_dict = default_config.model_dump(mode="python")
        custom_dict = custom_config.model_dump(mode="python")
        custom_rows = custom_dict.pop("pricing", None) or []
        merged_dict = deepcopy(default_dict)
        deep_update(merged_dict, custom_dict)
        merged_dict["pricing"] = overlay_pricing_rows(
            default_dict.get("pricing") or [], custom_rows
        )

        logger.info("Applied CustomPricing over DefaultPricing")
        # Both halves were read from storage, so an invalid stored price is
        # reported and left unpriced rather than failing every cost report.
        return PricingConfig.model_validate(merged_dict, context=STORED_PRICING_CONTEXT)

    def save_custom_pricing(
        self, pricing_deltas: Union[PricingConfig, Dict[str, Any]]
    ) -> bool:
        """Save the custom pricing table to DynamoDB; it is laid over the defaults per row."""
        if isinstance(pricing_deltas, dict):
            pricing_deltas = PricingConfig(**pricing_deltas)
        self.save_configuration(CONFIG_TYPE_CUSTOM_PRICING, pricing_deltas)
        logger.info("Saved CustomPricing configuration")
        return True

    def delete_custom_pricing(self) -> bool:
        """Delete custom pricing, effectively resetting to defaults."""
        try:
            self.delete_configuration(CONFIG_TYPE_CUSTOM_PRICING)
            logger.info("Deleted CustomPricing, pricing reset to defaults")
            return True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                logger.info("CustomPricing already deleted or never existed")
                return True
            raise

    # ===== Model Config Limits Methods =====

    def get_merged_model_config_limits(self) -> Optional[ModelConfigLimitsConfig]:
        """
        Get the effective model config limits (Custom if present, else Default).

        Custom is a FULL replacement list rather than deltas, and deliberately
        so: model_limits is an ordered first-match-wins list, so a partial merge
        could not preserve ordering intent. (Pricing, which has no ordering, is
        merged per model and unit instead; see get_merged_pricing.)

        Returns:
            Effective ModelConfigLimitsConfig, or None if no Default is seeded
        """
        default_config = self.get_configuration(CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS)
        if default_config is None:
            logger.info("DefaultModelConfigLimits not found in DynamoDB")
            return None

        if not isinstance(default_config, ModelConfigLimitsConfig):
            logger.warning(
                f"Expected ModelConfigLimitsConfig but got {type(default_config).__name__}"
            )
            return None

        custom_config = self.get_configuration(CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS)
        if custom_config is None:
            logger.info(
                "No CustomModelConfigLimits found, returning DefaultModelConfigLimits"
            )
            return default_config

        if not isinstance(custom_config, ModelConfigLimitsConfig):
            logger.warning(
                "CustomModelConfigLimits is not ModelConfigLimitsConfig, returning DefaultModelConfigLimits"
            )
            return default_config

        logger.info("Returning CustomModelConfigLimits (full replacement list)")
        return custom_config

    def save_custom_model_config_limits(
        self, limits: Union[ModelConfigLimitsConfig, Dict[str, Any]]
    ) -> bool:
        """Save custom model config limits (full replacement list) to DynamoDB."""
        if isinstance(limits, dict):
            limits = ModelConfigLimitsConfig(**limits)
        # Force the discriminator so a payload lacking config_type stores as Custom
        limits.config_type = "CustomModelConfigLimits"
        self.save_configuration(CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS, limits)
        logger.info("Saved CustomModelConfigLimits configuration")
        return True

    def delete_custom_model_config_limits(self) -> bool:
        """Delete custom model config limits, effectively resetting to defaults."""
        try:
            self.delete_configuration(CONFIG_TYPE_CUSTOM_MODEL_CONFIG_LIMITS)
            logger.info("Deleted CustomModelConfigLimits, limits reset to defaults")
            return True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                logger.info("CustomModelConfigLimits already deleted or never existed")
                return True
            raise

    # ===== Update Configuration Handler =====

    def handle_update_custom_configuration(
        self,
        custom_config: Union[str, Dict[str, Any], IDPConfig],
        version: Optional[str] = None,
        description: Optional[str] = None,
        created_by: Optional[str] = None,
        revision_notes: Optional[str] = None,
        *,
        write_guard: Optional[WriteGuard] = None,
        routing_queue_lookup: Optional[Callable[[str], Any]] = None,
        routing_allowed_profiles: Optional[Sequence[str]] = None,
        routing_engines: Optional[Sequence[str]] = None,
        warnings: Optional[List[str]] = None,
        must_exist: bool = False,
        must_be_new: bool = False,
    ) -> bool:
        """
        Handle the updateConfiguration GraphQL mutation.

        Every save this operation makes is conditional on the profile it read
        (see `ConfigurationConflictError`). When a concurrent save wins, the whole
        operation runs again against the newer configuration, so the change is
        re-applied to it and the write guard judges the configuration actually
        replaced; after `_PROFILE_WRITE_ATTEMPTS` it raises
        `ConfigurationConflictError`. `must_exist` refuses (``PermissionError``, a 403 at the API) a
        save to a profile that has no head, so a caller allowed to edit profiles
        but not to create one cannot create one by naming it. `must_be_new` is its
        mirror: it refuses a save to a profile that has a head, so a caller allowed
        to create this profile but not to edit it (it is stack-managed, say) cannot
        overwrite one created after their check. The other arguments are
        documented on `_update_custom_configuration_once`.
        """
        from copy import deepcopy

        collected_before = len(warnings) if warnings is not None else 0
        attempt = 0
        while True:
            attempt += 1
            try:
                return self._update_custom_configuration_once(
                    deepcopy(custom_config)
                    if isinstance(custom_config, dict)
                    else custom_config,
                    version,
                    description,
                    created_by,
                    revision_notes,
                    write_guard=write_guard,
                    routing_queue_lookup=routing_queue_lookup,
                    routing_allowed_profiles=routing_allowed_profiles,
                    routing_engines=routing_engines,
                    warnings=warnings,
                    must_exist=must_exist,
                    must_be_new=must_be_new,
                )
            except ConfigurationConflictError:
                if attempt == _PROFILE_WRITE_ATTEMPTS:
                    raise
                logger.info(
                    f"Configuration profile '{version}' changed during this save "
                    f"(attempt {attempt}); re-applying the change to it"
                )
                if warnings is not None:
                    del warnings[collected_before:]

    def _update_custom_configuration_once(
        self,
        custom_config: Union[str, Dict[str, Any], IDPConfig],
        version: Optional[str] = None,
        description: Optional[str] = None,
        created_by: Optional[str] = None,
        revision_notes: Optional[str] = None,
        *,
        write_guard: Optional[WriteGuard] = None,
        routing_queue_lookup: Optional[Callable[[str], Any]] = None,
        routing_allowed_profiles: Optional[Sequence[str]] = None,
        routing_engines: Optional[Sequence[str]] = None,
        warnings: Optional[List[str]] = None,
        must_exist: bool = False,
        must_be_new: bool = False,
    ) -> bool:
        """
        One attempt of `handle_update_custom_configuration`.

        NEW DESIGN: Versions store FULL configurations.
        - Frontend sends deltas which are applied to the current full config
        - The resulting full config is validated and saved
        - "Reset to default" copies the default config into the version

        Operations:
        - resetToDefault=True: Copy default config into this version
        - saveAsDefault=True: Copy this version's config as new default, then reset version to default
        - saveAsVersion=True: Save full config as a new version; ``copyOf`` names
          the profile it copies, if any (see `_validate_routing_of_copy`)
        - Normal update: Apply deltas to current full config, save full result

        Args:
            custom_config: Configuration as JSON string, dict, or IDPConfig
            version: Configuration Profile to update
            description: Optional description
            created_by: Email of the user making the change, recorded on the
                revision this save cuts
            revision_notes: What this change was, recorded on the revision — e.g.
                "raised topK to 20". Without it an ordinary edit records a revision
                with a timestamp and an author but nothing about the intent, which
                makes a profile's history unreadable for an automated loop that
                cuts many revisions. Applied to the normal-update and
                profile-created paths; the operation-specific notes ("Reset to
                default", "Saved as default", "Promoted from profile ...") are
                left as they are, since those describe what the operation WAS.
            write_guard: Called before EVERY save this operation makes, with the
                configuration before the write (``None`` when there is none), the
                configuration about to be saved and the profile it is saved to.
                It raises to refuse the write (see :data:`WriteGuard`). Without one
                the write is not role-checked, which is the case for IAM callers
                (CLI, SDK); the cross-field checks run either way.
            routing_queue_lookup: Returns a production review queue by id, or
                ``None`` when there is none
                (``routing_validation.QueueLookup``). When the write changes the
                ``routing`` section, the queues its rules name are checked with
                it. Without one, queue ids are checked for their form only, which
                is the case on a stack with no review table.
            routing_allowed_profiles: The saving caller's configuration scope
                (``allowedConfigVersions``), or ``None`` for a caller with no
                restriction. When the write changes the ``routing`` section, a
                ``run_from`` action must name a profile that exists, is in this
                scope and processes in the same mode (``routing_profile_lookup``).
                The run that follows has no caller, so this is where access to
                that profile is checked. An override's model id is checked
                against the models the stack's configuration schema offers for
                that setting (``routing_model_choices``).
            routing_engines: The engines the stack can run, when the caller knows
                (``routing_validation.validate_routing``'s ``engines``). A headless
                stack has no DMN engine, so a table at a hook stage that names
                ``kie`` is refused. Without it, an engine is checked for being
                registered.
            warnings: A list this operation adds to: what the configuration it
                saves will not do although the save is accepted
                (``routing_validation.routing_warnings``). Every save adds them,
                whether or not it changes the ``routing`` section, because
                turning policy rule validation off is what makes a stored
                routing rule stop matching. Reset to default adds none. The
                return value stays the success flag; without a list nothing is
                collected.

        Returns:
            True on success
        """
        from copy import deepcopy

        # Read BEFORE any configuration is read: every save below is conditional
        # on these, so a save landing after this point refuses this one rather
        # than being overwritten by a configuration computed without it.
        token = self.read_profile_token(version or "")
        if must_exist and not token.exists:
            raise PermissionError(
                f"ROLE: Configuration Profile '{version}' does not exist, and this "
                "save may not create it"
            )
        if must_be_new and token.exists:
            raise PermissionError(
                f"ROLE: Configuration Profile '{version}' was created while this "
                "save was being made, and this save may only create it"
            )

        # Parse input
        if isinstance(custom_config, str):
            config_dict = json.loads(custom_config)
        elif isinstance(custom_config, IDPConfig):
            config_dict = custom_config.model_dump(mode="python")
        else:
            config_dict = custom_config if custom_config else {}

        # Extract special flags
        save_as_default = (
            config_dict.pop("saveAsDefault", False)
            if isinstance(config_dict, dict)
            else False
        )
        reset_to_default = (
            config_dict.pop("resetToDefault", False)
            if isinstance(config_dict, dict)
            else False
        )
        save_as_version = (
            config_dict.pop("saveAsVersion", False)
            if isinstance(config_dict, dict)
            else False
        )
        # The profile a Save as copies, sent by the web UI's Create profile. It
        # says only where to look; see `_validate_routing_of_copy`.
        copy_of = (
            config_dict.pop("copyOf", None) if isinstance(config_dict, dict) else None
        )

        # Remove legacy pricing field if present
        if isinstance(config_dict, dict):
            config_dict.pop("pricing", None)
            config_dict.pop(_FULL_CONFIG_MARKER, None)
            # Whether a profile is stack-managed is decided by the stack, which
            # writes through `save_configuration` directly, and is kept by that
            # method on a profile already stored as managed. It is not a setting
            # this operation edits: honoured here, a delta or a Save as carrying
            # `managed: true` would make a user profile, or a copy of a managed
            # one, stack-managed and undeletable in the web UI (#1613).
            config_dict.pop("managed", None)

        # Migrate an incoming legacy-shaped config/delta to the current format BEFORE
        # it is merged onto a v0.6 default/current config below. If a v0.5-shaped upload
        # (top-level `assessment`, `extraction.assessment_integration`, ...) were
        # deep_update-merged onto a v0.6 dict first, the migration's "explicit v0.6 keys
        # win" rule would let the v0.6 DEFAULTS clobber the user's migrated legacy
        # customizations (pinned assessment model / list_batch_size / geometry_mode
        # reverting to default). Migration is idempotent, so this is a no-op for v0.6
        # input. (saveAsVersion/saveAsDefault/normal-update all merge, so migrate once
        # here at the single choke point.)
        #
        # `unstamped_is_current`: the input is a configuration being saved now. An
        # editor delta never carries `config_format_version`, so without it a
        # `max_log_events: 5` typed today would go through the v0.10 hop and be
        # saved as 10; see `migrations.migrate_config`.
        if isinstance(config_dict, dict) and config_dict:
            from .migrations import migrate_config

            config_dict = migrate_config(config_dict, unstamped_is_current=True)

        # The profiles a routing rule's run_from action may name, read only when
        # the write carries a routing section that names one.
        profile_lookup = self.routing_profile_lookup(routing_allowed_profiles)
        # The models the stack offers, read only when an override names a model.
        model_choices = self.routing_model_choices()

        # === Reset to default ===
        #
        # Deliberately NOT subject to _reject_inert_gating_hooks. This copies the
        # `default` row verbatim; if that row carries an inert gating hook (#982),
        # refusing the reset would wedge the admin — reset is the escape hatch from
        # a bad version, there is no in-UI way to edit `default` except through a
        # save that would itself be refused, and the copy introduces nothing that
        # was not already stored. The dispatcher's runtime audit still reports the
        # hook on every document. Covered by
        # tests/unit/config/test_hook_reachability.py.
        if reset_to_default:
            logger.info(f"Resetting version {version} to default")
            default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
            if default_config and isinstance(default_config, IDPConfig):
                if write_guard is not None:
                    before = self._get_full_config_for_version(version) or default_config
                    write_guard(before, default_config, version)
                self.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    default_config,
                    version=version,
                    description=description,
                    created_by=created_by,
                    revision_notes="Reset to default",
                    expected_head=token,
                )
                logger.info(
                    f"Version {version} reset to default (saved full default config)"
                )
            else:
                logger.error("Cannot reset to default: default config not found")
            return True

        # === Save as default ===
        if save_as_default:
            default_token = (
                token
                if version == DEFAULT_VERSION
                else self.read_profile_token(DEFAULT_VERSION)
            )
            # Frontend sends the complete config to become the new default
            config = IDPConfig(**config_dict)
            self._reject_inert_gating_hooks(config, config_dict)
            self._reject_multi_doc_analysis_hook(config_dict)
            self._reject_invalid_patterns(config_dict, version)
            self._reject_hook_only_violations(config)
            self._validate_routing(
                config,
                config_dict,
                routing_queue_lookup,
                profile=version,
                profile_lookup=profile_lookup,
                model_choices=model_choices,
                engines=routing_engines,
            )
            self._collect_routing_warnings(config, warnings)
            self._collect_model_region_warnings(config, config_dict, warnings)
            if write_guard is not None:
                write_guard(
                    self._get_full_config_for_version(DEFAULT_VERSION),
                    config,
                    DEFAULT_VERSION,
                )
                write_guard(self._get_full_config_for_version(version), config, version)
            # The profile is reset to the new default, which creates it when it
            # does not exist yet.
            if version != DEFAULT_VERSION:
                self._reject_uninvokable_functions_in_new_profile(
                    token, version, config
                )
            self.save_configuration(
                CONFIG_TYPE_CONFIG,
                config,
                version=DEFAULT_VERSION,
                created_by=created_by,
                revision_notes=f"Promoted from profile '{version}'",
                expected_head=default_token,
            )

            # Reset the current version to default. When it IS the default, the
            # save above already replaced the head `token` describes.
            self.save_configuration(
                CONFIG_TYPE_CONFIG,
                config,
                version=version,
                description=description,
                created_by=created_by,
                revision_notes="Saved as default",
                expected_head=None if version == DEFAULT_VERSION else token,
            )

            logger.info(f"Saved version {version} state as new default, version reset")
            return True

        # === Save as new version ===
        if save_as_version:
            logger.info(f"Save config as new version: {version}")

            # Build the full config: start with default, apply provided fields
            default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
            if default_config and isinstance(default_config, IDPConfig):
                default_dict = default_config.model_dump(mode="python")
                full_dict = deepcopy(default_dict)
                deep_update(full_dict, config_dict)
                # Validate
                full_config = IDPConfig(**full_dict)
                self._reject_inert_gating_hooks(full_config, config_dict)
                self._reject_multi_doc_analysis_hook(config_dict)
                self._reject_invalid_patterns(
                    config_dict, version, copy_of=copy_of
                )
                self._reject_hook_only_violations(full_config)
                self._validate_routing_of_copy(
                    full_config,
                    config_dict,
                    routing_queue_lookup,
                    copy_of,
                    warnings,
                    profile=version,
                    profile_lookup=profile_lookup,
                    model_choices=model_choices,
                    engines=routing_engines,
                )
                self._collect_routing_warnings(full_config, warnings)
                self._collect_model_region_warnings(
                    full_config, config_dict, warnings
                )
                if write_guard is not None:
                    write_guard(
                        self._get_full_config_for_version(version)
                        or self._copy_source_config(copy_of)
                        or default_config,
                        full_config,
                        version,
                    )
                self._reject_uninvokable_functions_in_new_profile(
                    token, version, full_config, copy_of=copy_of
                )
                self.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    full_config,
                    version=version,
                    description=description,
                    created_by=created_by,
                    revision_notes=revision_notes or "Profile created",
                    expected_head=token,
                )
                logger.info(f"Saved new version: {version} with full configuration")
            else:
                # No default available, try to save as-is
                config = IDPConfig(**config_dict)
                self._reject_inert_gating_hooks(config, config_dict)
                self._reject_multi_doc_analysis_hook(config_dict)
                self._reject_invalid_patterns(
                    config_dict, version, copy_of=copy_of
                )
                self._reject_hook_only_violations(config)
                self._validate_routing_of_copy(
                    config,
                    config_dict,
                    routing_queue_lookup,
                    copy_of,
                    warnings,
                    profile=version,
                    profile_lookup=profile_lookup,
                    model_choices=model_choices,
                    engines=routing_engines,
                )
                self._collect_routing_warnings(config, warnings)
                self._collect_model_region_warnings(config, config_dict, warnings)
                if write_guard is not None:
                    write_guard(
                        self._get_full_config_for_version(version)
                        or self._copy_source_config(copy_of),
                        config,
                        version,
                    )
                self._reject_uninvokable_functions_in_new_profile(
                    token, version, config, copy_of=copy_of
                )
                self.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    config,
                    version=version,
                    description=description,
                    created_by=created_by,
                    revision_notes=revision_notes or "Profile created",
                    expected_head=token,
                )
                logger.info(f"Saved new version: {version} (no default to merge with)")
            return True

        # === Normal update: apply deltas to current full config ===
        # Check if description changed
        existing_record = self._read_record(CONFIG_TYPE_CONFIG, version)
        existing_description = existing_record.description if existing_record else None
        description_updated = existing_description != description

        if not description_updated and (
            not config_dict or (isinstance(config_dict, dict) and len(config_dict) == 0)
        ):
            logger.info(
                "Empty configuration update with no special flags - no changes made"
            )
            return True

        # Get current full config for this version
        current_config = self._get_full_config_for_version(version)
        if current_config is None:
            # No existing config - start with default
            default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
            if default_config and isinstance(default_config, IDPConfig):
                current_dict = default_config.model_dump(mode="python")
            else:
                current_dict = {}
            logger.info(
                f"No existing config for version {version}, starting from default"
            )
        else:
            current_dict = current_config.model_dump(mode="python")

        # The state before this write, for the write guard. With no stored config
        # the version starts from the default, so that is what it is compared to.
        before_config = (
            current_config
            if current_config is not None or write_guard is None
            else IDPConfig(**deepcopy(current_dict))
        )

        # Apply deltas: handle null values as "restore to default"
        self._apply_deltas_with_default_restore(current_dict, config_dict, version)

        # Validate and save the full config
        updated_config = IDPConfig(**current_dict)
        self._reject_inert_gating_hooks(updated_config, config_dict)
        self._reject_multi_doc_analysis_hook(config_dict)
        self._reject_invalid_patterns(config_dict, version)
        self._reject_hook_only_violations(updated_config)
        self._validate_routing(
            updated_config,
            config_dict,
            routing_queue_lookup,
            profile=version,
            profile_lookup=profile_lookup,
            model_choices=model_choices,
            engines=routing_engines,
        )
        self._collect_routing_warnings(updated_config, warnings)
        self._collect_model_region_warnings(updated_config, config_dict, warnings)
        if write_guard is not None:
            write_guard(before_config, updated_config, version)
        self._reject_uninvokable_functions_in_new_profile(
            token, version, updated_config
        )
        self.save_configuration(
            CONFIG_TYPE_CONFIG,
            updated_config,
            version=version,
            description=description,
            created_by=created_by,
            revision_notes=revision_notes,
            expected_head=token,
        )
        logger.info(f"Updated version {version} configuration (full config saved)")

        return True

    # ===== Private Methods =====

    @staticmethod
    def _reject_multi_doc_analysis_hook(delta: Optional[Dict[str, Any]]) -> None:
        """Refuse a write that sets the multi-document analysis model to ``LambdaHook``.

        The cluster analysis agent has no hook path, so that value is sent to
        Bedrock as a model id and every analysis fails (#2778). Scoped to
        ``delta``, what this write submitted, like ``_reject_inert_gating_hooks``:
        an edit that does not submit the value is not refused over one already
        stored, which ``startMultiDocDiscovery`` refuses when a job is started.
        A write that sends the whole configuration (Save as, which the UI also
        uses to copy a profile, and Save as default) submits the stored value,
        so copying such a profile or saving it as default is refused until the
        value is changed. That is deliberate: it stops the value spreading.
        Like the other write-boundary rules this is not an ``IDPConfig``
        validator, so a stored profile always loads.

        Raises:
            ConfigurationValidationError: with
                ``lambda_hook_coverage.MULTI_DOC_ANALYSIS_HOOK_MESSAGE``.
        """
        from .lambda_hook_coverage import multi_doc_analysis_hook_refusal

        refusal = multi_doc_analysis_hook_refusal(delta)
        if refusal:
            raise ConfigurationValidationError(refusal)

    def _reject_invalid_patterns(
        self,
        delta: Any,
        version: str,
        *,
        check_length: bool = True,
        copy_of: Any = None,
    ) -> None:
        """Refuse a write that carries a new document name or page-content
        pattern that is too long or does not compile.

        Scoped to ``delta``, what this write submitted, and within it to
        patterns that ``version``, the default profile and ``copy_of`` (the
        profile a Save as copies) do not already store: copying a stored
        value is not a new write.
        The web UI resends every policy class and class on each save, and the
        raw writers resend whole lists, so a pattern stored before this check
        existed would otherwise refuse every edit to the profile. Every pattern
        key is read wherever it sits (classes, policy classes, page types, and
        the legacy spellings); see ``stored_patterns.pattern_refusals``. The
        stored profiles are read only when the write carries a pattern that
        would be refused.

        Classes discovery, whose classes a model writes, drops such a
        pattern from the class before it saves
        (``stored_patterns.drop_invalid_patterns``), so a discovery run is
        not failed by it.

        This is the WRITE boundary only, not an ``IDPConfig`` validator. A
        stored pattern that does not compile is ignored, and logged as an
        error, where it is compiled (``stored_patterns.compile_stored_pattern``),
        so the profile still loads and its documents still process.

        Raises:
            ConfigurationValidationError: naming every refused pattern.
        """
        from .stored_patterns import pattern_refusals, stored_pattern_values

        if not pattern_refusals(delta, check_length=check_length):
            return
        sources = [version, DEFAULT_VERSION]
        if isinstance(copy_of, str) and copy_of and copy_of not in sources:
            sources.append(copy_of)
        stored = stored_pattern_values(
            *(self.get_raw_configuration(CONFIG_TYPE_CONFIG, v) for v in sources)
        )
        refusals = pattern_refusals(delta, stored, check_length=check_length)
        if refusals:
            raise ConfigurationValidationError(
                "Invalid pattern: " + "; ".join(refusals)
            )

    @staticmethod
    def _reject_inert_gating_hooks(
        config: IDPConfig, delta: Optional[Dict[str, Any]] = None
    ) -> None:
        """Refuse a write that registers an `onError: fail` hook that can never fire.

        Three hook points — postOcr, postClassification, postExtraction — exist
        only on the Pipeline branch of the state machine, so with
        ``use_aws_blueprints: true`` a hook registered at one of them is never invoked and
        its `onError: fail` policy never gates anything (#982). Accepting that
        save is fail-open: the config record shows the hook, the UI shows the
        hook, and the execution history shows nothing, because the dispatcher was
        never called.

        `config` is the fully merged configuration about to be stored; `delta` is
        what this write actually asked to change. The refusal is scoped to the
        delta — see `hook_reachability.delta_touches_hook_registration` for why
        that matters, including the BDA class-sync callers that would otherwise be
        refused over a hook they never mentioned. Passing no delta checks
        everything, which suits a caller that supplies a whole configuration.

        Raised only for the GATING policy. An advisory hook (`continue` /
        `skip-remaining`) is logged and saved — a config may legitimately carry an
        observing hook for a mode it will be switched to later — and the
        dispatcher repeats the whole audit at runtime into
        `$.HookResults.preprocessing`, which is what covers both a `use_aws_blueprints` flip
        and a hook that was already stored when this check arrived.

        This is the WRITE boundary only. It is deliberately NOT an IDPConfig
        validator: a record already in the table with this shape (written by an
        earlier release, or by `register_feature_hooks` writing to DynamoDB
        directly) must still LOAD, or every Lambda that reads the configuration
        would start failing on upgrade.
        """
        from .hook_reachability import reject_inert_gating_hooks

        reject_inert_gating_hooks(
            config.model_dump(mode="python"), delta, log=logger
        )

    @classmethod
    def _reject_hook_only_raw_write(cls, config: IDPConfig, version: str) -> None:
        """`_reject_hook_only_violations` for `save_raw_configuration`'s writers.

        Classes discovery, the BDA blueprint optimizer, the synthesis bootstrap
        and discovery's replace-mode clear write through it. Their writes are
        classes and a few step switches, so a hook-only profile can be refused
        here only over a class-schema model override in what they write, or over
        settings the profile already broke. The refusal names the profile and
        is raised to the writer, which reports it: a write is never dropped and
        a hook-only profile is never stored unchecked.
        """
        try:
            cls._reject_hook_only_violations(config)
        except ConfigurationValidationError as e:
            raise ConfigurationValidationError(
                f"Configuration profile '{version}' was not saved: {e}"
            ) from e

    @staticmethod
    def _reject_hook_only_violations(config: IDPConfig) -> None:
        """Refuse a hook-only profile that selects a model call with no hook path.

        Runs only when the profile about to be stored sets
        ``model_routing.require_lambda_hook``; otherwise nothing is checked. The
        whole merged profile is checked, not only what this write changed, because
        the setting is a promise about every call the profile makes: turning it on
        over a profile that still names Bedrock models must name each of them.
        See ``idp_common.config.hook_only``.

        Like the other cross-field rules this is the WRITE boundary only, not an
        ``IDPConfig`` validator, so a stored profile always loads. Reset to default
        and ``restore_revision`` do not run it: both copy a body that was checked
        when it was saved, and both are how an Admin gets out of a bad profile.

        Raises:
            ConfigurationValidationError: naming every offending setting.
        """
        from .hook_only import HookOnlyProfileError, reject_hook_only_violations

        try:
            reject_hook_only_violations(config)
        except HookOnlyProfileError as e:
            raise ConfigurationValidationError(str(e)) from e

    def _reject_uninvokable_functions_in_new_profile(
        self,
        token: ProfileToken,
        profile: Optional[str],
        config: IDPConfig,
        copy_of: Any = None,
    ) -> None:
        """Refuse a save that creates ``profile`` naming a function the pipeline
        cannot invoke.

        Runs only when ``profile`` is named and ``token`` says it does not exist
        yet (a save that names no profile does not create one), and then
        checks every LambdaHook and ``lambda``-backend decision-model function the
        new profile names, not only the ones the save changed, so a name copied
        unchanged from another profile (Save as Profile with ``copyOf``, or any
        create built from a whole configuration) is refused rather than spread.
        An edit of an existing profile is held only to the changed-only rule the
        API's write guard applies. Runs for every caller, with or without a write
        guard. Reset to default and ``restore_revision`` do not run it. A
        refused value that is the same in the stored ``default`` or in the
        ``copy_of`` source is reported as coming from there. See
        ``idp_common.config.hook_function_names``.

        Raises:
            ConfigurationValidationError: naming every offending setting.
        """
        if not profile or token.exists:
            return
        from .hook_function_names import (
            check_new_profile_hook_function_names,
            new_profile_hook_function_name_problems,
        )

        if not new_profile_hook_function_name_problems(config):
            return
        # Refused: read where the values came from, to say so in the message.
        names = [DEFAULT_VERSION]
        if isinstance(copy_of, str) and copy_of and copy_of not in names:
            names.append(copy_of)
        sources = [(name, self._get_full_config_for_version(name)) for name in names]
        check_new_profile_hook_function_names(profile, config, sources)

    @staticmethod
    def _validate_routing(
        config: IDPConfig,
        delta: Optional[Dict[str, Any]],
        queue_lookup: Optional[Callable[[str], Any]],
        *,
        profile: Optional[str] = None,
        profile_lookup: Optional[Callable[[str], Any]] = None,
        model_choices: Optional[Callable[[str], Any]] = None,
        engines: Optional[Sequence[str]] = None,
    ) -> None:
        """Refuse a write whose ``routing`` section could not be evaluated.

        Runs only when the write itself carries ``routing``, except for the order of
        a table and the PII tokenizer, which a write of ``ocr.postHook`` can also
        break (``refuse_table_before_tokenizer``): `delta` is what this
        write asked to change, and a save that does not touch the section must
        not be refused over a routing table it never mentioned. A stored table
        can go stale without a save (a queue is deleted, a field leaves a class
        schema), and the routing step tolerates that at run time by falling back
        to the Default queue, so an Author must still be able to save the rest
        of the profile.

        Like ``_reject_inert_gating_hooks``, this is the WRITE boundary only and
        deliberately not an ``IDPConfig`` validator: a revision a document is
        pinned to must always load. Reset-to-default and ``restore_revision`` do
        not run it, for the same reason they skip the gating-hook check: both
        copy something that was valid when it was saved, and both must stay
        possible when a queue has since been deleted. A Save as that copies
        another profile's routing unchanged reports what it finds as a warning
        instead (see ``_validate_routing_of_copy``).

        A write that carries the single-outcome shape (a routing rule with
        ``outcome``, a ``default_outcome`` with ``kind`` or ``queue``) is refused
        first, on the raw ``delta``.

        Raises:
            ConfigurationValidationError: naming the table, the rule and the input.
        """
        if not isinstance(delta, dict):
            return
        from .routing_validation import (
            refuse_single_outcome_shape,
            refuse_table_before_tokenizer,
            validate_routing,
        )

        if "routing" not in delta:
            # Moving the PII tokenizer behind a stored table is the same gap as
            # putting a table in front of it.
            ocr = delta.get("ocr")
            if isinstance(ocr, dict) and "postHook" in ocr:
                refuse_table_before_tokenizer(config)
            return

        # On the section as the write carries it: the models drop the keys of the
        # single-outcome shape, so `config` does not show that it was written.
        refuse_single_outcome_shape(delta["routing"])
        validate_routing(
            config,
            queue_lookup=queue_lookup,
            profile=profile,
            profile_lookup=profile_lookup,
            model_choices=model_choices,
            engines=engines,
        )

    def _copy_source_config(self, copy_of: Any) -> Optional[IDPConfig]:
        """The stored configuration of the profile a Save as copies, or None.

        A new profile's write guard compares the copy with this rather than with
        `default`, so an Author's copy keeps the routing rules of the profile it
        copies (which only an Admin can change) instead of being refused for
        differing from `default`'s. The caller must have checked that ``copy_of``
        is within the caller's scope: the read here is not scope-checked.
        """
        if not isinstance(copy_of, str) or not copy_of:
            return None
        return self._get_full_config_for_version(copy_of)

    def _validate_routing_of_copy(
        self,
        config: IDPConfig,
        delta: Optional[Dict[str, Any]],
        queue_lookup: Optional[Callable[[str], Any]],
        copy_of: Any,
        warnings: Optional[List[str]],
        *,
        profile: Optional[str] = None,
        profile_lookup: Optional[Callable[[str], Any]] = None,
        model_choices: Optional[Callable[[str], Any]] = None,
        engines: Optional[Sequence[str]] = None,
    ) -> None:
        """``_validate_routing`` for a Save as, which may copy another profile.

        A save that does not touch ``routing`` is not checked, so a profile can
        keep routing rules that name a class it no longer has. Copying it sends
        the whole configuration, ``routing`` included, and was refused (#2365).
        A copy whose ``routing`` section is the one ``copy_of`` has stored adds
        nothing that is not already stored, as a restored revision does not, so
        what the check finds is a warning and the copy is saved. That includes a
        refusal of the routing section's shape (``refuse_single_outcome_shape``,
        for a stored source that still has the single-outcome shape), not only a
        failed save check: both are a ``ConfigurationValidationError`` from
        ``_validate_routing``, and the identical-section comparison bounds both.

        ``copy_of`` is only where to look. The section is compared with the one
        stored on that profile, and a section that differs, or a profile that does
        not exist, is refused as any write is. The source is read without a scope
        check here: the API refuses a ``copyOf`` outside the caller's scope before
        this runs (an Admin and an IAM caller are not scoped).
        """
        try:
            self._validate_routing(
                config,
                delta,
                queue_lookup,
                profile=profile,
                profile_lookup=profile_lookup,
                model_choices=model_choices,
                engines=engines,
            )
        except ConfigurationValidationError as refusal:
            source = (
                self._get_full_config_for_version(copy_of)
                if isinstance(copy_of, str) and copy_of
                else None
            )
            if (
                source is None
                or source.routing.model_dump() != config.routing.model_dump()
            ):
                raise
            message = (
                f"The routing rules copied unchanged from '{copy_of}' do not pass "
                f"the save checks: {refusal}"
            )
            logger.warning(message)
            if warnings is not None:
                warnings.append(message)

    @staticmethod
    def _collect_routing_warnings(
        config: IDPConfig, warnings: Optional[List[str]]
    ) -> None:
        """Add what the ``routing`` section of ``config`` will not do to ``warnings``.

        Unlike ``_validate_routing`` this does not look at the delta: a save that
        only turns policy rule validation off leaves the ``routing`` section as
        it was and still makes its routing rules that test a policy rule result
        stop matching. A caller that passes no list collects nothing.
        """
        if warnings is None:
            return
        from .routing_validation import routing_warnings

        warnings.extend(routing_warnings(config))

    def routing_profile_lookup(
        self, allowed_profiles: Optional[Sequence[str]] = None
    ) -> Callable[[str], Any]:
        """Looks up the profile a routing rule's ``run_from`` action names.

        The lookup returns ``routing_validation.ProfileInfo`` for a profile that
        exists and that ``allowed_profiles`` (a caller's
        ``allowedConfigVersions``; ``None`` for no restriction) permits, and
        ``None`` otherwise, so a scoped caller learns nothing about a profile
        outside the scope. It reads the profile head, the configuration a new
        document is processed with; the routing step checks the revision the
        run will be pinned to again when it runs. The mode is the one the
        profile's documents run in (``run_plan.mode.runs_in_blueprint_mode``):
        Blueprint mode needs a blueprint project linked. Nothing is read until
        the lookup is called.
        """
        from idp_common.config_scope import scope_allows
        from idp_common.run_plan.eligibility import preprocessing_hook_enabled
        from idp_common.run_plan.mode import runs_in_blueprint_mode

        from .routing_validation import ProfileInfo

        def lookup(name: str) -> Optional[ProfileInfo]:
            if not scope_allows(allowed_profiles, name):
                return None
            config = self._get_full_config_for_version(name)
            if config is None:
                return None
            project = self.get_bda_project_arn(name)
            return ProfileInfo(
                name=name,
                blueprint_mode=runs_in_blueprint_mode(config, project),
                has_preprocessing_hook=preprocessing_hook_enabled(config),
                project_linked=bool(project),
                config=config,
            )

        return lookup

    def routing_model_choices(self) -> Callable[[str], Optional[List[str]]]:
        """Looks up the models the stack offers for an override's model setting.

        The lookup returns the ``enum`` the configuration schema (the ``Schema``
        record the stack writes at deployment, already filtered for the Region)
        lists for that setting, such as ``extraction.model``, or ``None`` when it
        lists none. The record is read once, on the first call. A record that
        cannot be read is logged, and the model ids are then checked for their
        form only.
        """
        from .run_overrides import schema_model_choices

        read: Dict[str, Any] = {}

        def choices(key: str) -> Optional[List[str]]:
            if "schema" not in read:
                try:
                    record = self.get_configuration(CONFIG_TYPE_SCHEMA)
                    read["schema"] = (
                        record.model_dump(mode="python") if record is not None else {}
                    )
                except Exception:  # noqa: BLE001 — the form is still checked
                    logger.warning("event=routing_model_choices_unread", exc_info=True)
                    read["schema"] = {}
            return schema_model_choices(read["schema"], key)

        return choices

    @staticmethod
    def _collect_model_region_warnings(
        config: IDPConfig, delta: Any, warnings: Optional[List[str]]
    ) -> None:
        """Warn about each model ID ``delta`` sets that the stack's Region cannot call.

        The finding ``validate_config(region=...)`` reports as an error
        (``merge_utils.model_region_findings``): a cross-Region inference profile
        whose geography prefix the Region cannot call, such as an ``eu.`` profile
        on a stack in ``us-east-1``, so every call made with it fails. The Region is
        ``regional_models.stack_region``: ``AWS_REGION`` in the Lambdas, and on the
        SDK's upload path the Region ``_configure_config_env`` binds in a
        ``deployment_env`` scope from the stack lookup.

        Only an id that appears in ``delta``, what this write submitted, is
        reported: the rest of ``config`` is already stored, or is the stack's
        ``default`` profile, and a save is not the place to re-report it.

        A warning here rather than a refusal. A Save as sends the whole
        configuration it copies, so a refusal would refuse copying a profile that
        already holds such an id (stored by an earlier release, or by a write that
        skipped validation), the shape #2365 fixed for routing rules.
        ``idp-cli config-upload`` refuses before it gets here, because it
        validates with the stack's Region first. A caller that passes no list
        collects nothing.
        """
        if warnings is None:
            return
        from idp_common.regional_models import stack_region

        region = stack_region()
        merged = config.model_dump(mode="python")
        for finding in model_region_findings(merged, region, delta):
            message = f"{finding} The configuration was saved."
            logger.warning(message)
            warnings.append(message)

    def _get_full_config_for_version(self, version: str) -> Optional[IDPConfig]:
        """
        Get the full config for a version, handling both full and legacy sparse formats.

        Returns:
            IDPConfig or None
        """
        from copy import deepcopy

        raw = self.get_raw_configuration(CONFIG_TYPE_CONFIG, version)
        if raw is None:
            return None

        # Remove format marker before processing
        raw_clean = {k: v for k, v in raw.items() if k != _FULL_CONFIG_MARKER}

        if _is_full_config(raw):
            # Full config - parse directly
            try:
                return IDPConfig(**raw_clean)
            except Exception as e:
                logger.warning(f"Failed to parse version {version} as full config: {e}")

        # Legacy sparse - merge with default
        default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
        if default_config and isinstance(default_config, IDPConfig):
            default_dict = default_config.model_dump(mode="python")
            merged = deepcopy(default_dict)
            # Not inherited from default (#2611); see _resolve_against_default.
            from .hook_only import with_own_model_routing

            deep_update(merged, with_own_model_routing(deepcopy(raw_clean)))
            try:
                return IDPConfig(**merged)
            except Exception as e:
                logger.error(
                    f"Failed to create merged config for version {version}: {e}"
                )
                return None

        return None

    def _apply_deltas_with_default_restore(
        self, target: Dict[str, Any], deltas: Dict[str, Any], version: str
    ) -> None:
        """
        Apply deltas to a full config dict.

        Null values in deltas mean "restore this field to its default value".
        Other values are applied normally via deep_update.

        Args:
            target: Full config dict to update (modified in place)
            deltas: Delta dict (null values = restore to default)
            version: Version name (for looking up defaults)
        """
        from copy import deepcopy

        # Separate null values (restore to default) from real updates
        restore_fields: Dict[str, Any] = {}
        update_fields: Dict[str, Any] = {}

        for key, value in deltas.items():
            if value is None:
                restore_fields[key] = None
            elif isinstance(value, dict):
                update_fields[key] = value
            else:
                update_fields[key] = value

        # Apply real updates first
        if update_fields:
            deep_update(target, update_fields)

        # Restore null fields from default
        if restore_fields:
            default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
            if default_config and isinstance(default_config, IDPConfig):
                default_dict = default_config.model_dump(mode="python")
                for key in restore_fields:
                    if key in default_dict:
                        target[key] = deepcopy(default_dict[key])
                        logger.info(f"Restored field '{key}' to default value")

    def _read_record(
        self, configuration_type: str, version: str = ""
    ) -> Optional[ConfigurationRecord]:
        """
        Read ConfigurationRecord from DynamoDB using single key.

        Supports both compressed and legacy inline storage formats:
        - Compressed: config data stored as gzip-compressed Binary attribute
        - Legacy inline: config data stored as individual top-level DynamoDB attributes

        Args:
            configuration_type: Configuration type (Config, Schema, Pricing)
            version: Version identifier for Config type or "" for Schema/Pricing

        Returns:
            ConfigurationRecord or None if not found
        """
        item = self._read_item(configuration_type, version)
        if item is None:
            return None
        return ConfigurationRecord.from_dynamodb_item(item)

    def _read_item(
        self, configuration_type: str, version: str = ""
    ) -> Optional[Dict[str, Any]]:
        """The decompressed DynamoDB item `_read_record` parses, or None if absent."""
        response = self.table.get_item(
            Key={
                "Configuration": f"{CONFIG_TYPE_CONFIG}#{version}"
                if version
                else configuration_type
            }
        )
        item = response.get("Item")

        if item is None:
            return None

        # Decompress if stored in compressed format
        return self._decompress_item(item)

    def _write_record(
        self,
        record: ConfigurationRecord,
        identifier: Optional[str] = None,
        expected_head: Optional[ProfileToken] = None,
    ) -> str:
        """
        Write ConfigurationRecord to DynamoDB using single key.

        Returns the stored-content hash of what was written.

        Uses gzip compression to store config data as a Binary attribute,
        keeping only metadata fields as top-level DynamoDB attributes. This
        overcomes the DynamoDB 400KB item size limit, supporting configurations
        with hundreds of document classes.

        For Config type records, adds the full config format marker.

        The put is conditional on the head it replaces (`_head_put_condition`),
        so the fields copied from that head (the revision counters, the BDA link,
        `IsActive`) are never written back over a newer value; when only one of
        those moved, the write is retried with the new value. `expected_head` is
        the head the caller read before computing this record. When the stored
        head no longer matches it the write is refused with
        `ConfigurationConflictError`, because the record was computed from a
        configuration that is no longer the one it would replace.

        Backward compatibility:
        - New writes always use compressed format
        - Reads auto-detect compressed vs legacy inline format

        Args:
            record: ConfigurationRecord to write
            identifier: Optional identifier for logging
            expected_head: The head the caller read, or None for no such check
        """
        item = record.to_dynamodb_item()

        # Add full config format marker for Config type versions
        if record.configuration_type == CONFIG_TYPE_CONFIG:
            item[_FULL_CONFIG_MARKER] = _FULL_CONFIG_VALUE
            from .hook_only import requires_lambda_hook

            item["RequireLambdaHook"] = requires_lambda_hook(record.config)

        config_key = item["Configuration"]
        subject = (
            f"Configuration profile '{record.version}'"
            if record.configuration_type == CONFIG_TYPE_CONFIG and record.version
            else config_key
        )
        for _attempt in range(_HEAD_WRITE_ATTEMPTS):
            read = self.table.get_item(
                Key={"Configuration": config_key}, **self._head_guard_projection()
            )
            current = read.get("Item")
            if not isinstance(current, dict):
                current = None
            if expected_head is not None and not expected_head.matches(current):
                raise ConfigurationConflictError(
                    f"{subject} changed after it was read; reload it and retry"
                )
            # Preserve head-item metadata from the existing record (put_item
            # replaces the entire item, so fields set by set_bda_project_arn(), by
            # the revision counters or by activation would otherwise be lost).
            attempt_item = dict(item)
            if current is not None:
                for field in _PRESERVED_HEAD_FIELDS:
                    if field in current:
                        attempt_item[field] = current[field]
                if record.configuration_type == CONFIG_TYPE_CONFIG and (
                    "IsActive" in current
                ):
                    attempt_item["IsActive"] = current["IsActive"]

            # Compress config data to avoid DynamoDB 400KB item limit
            compressed_item = self._compress_item(attempt_item)
            try:
                self.table.put_item(
                    Item=compressed_item, **self._head_put_condition(current)
                )
                break
            except ClientError as e:
                if not self._is_condition_failure(e):
                    raise
        else:
            raise ConfigurationConflictError(
                f"{subject} kept changing while it was written; retry"
            )

        # Generate log identifier
        if identifier:
            log_id = identifier
        elif record.configuration_type == CONFIG_TYPE_CONFIG and record.version:
            log_id = f"{CONFIG_TYPE_CONFIG}#{record.version}"
        else:
            log_id = record.configuration_type

        logger.info(f"Saved configuration: {log_id}")
        return _stored_content_hash(item)

    @staticmethod
    def _head_guard_projection() -> Dict[str, Any]:
        """`get_item` arguments, beside the key, reading `_HEAD_GUARD_FIELDS`."""
        names = {f"#g{i}": f for i, f in enumerate(_HEAD_GUARD_FIELDS)}
        names["#k"] = "Configuration"
        return {
            "ProjectionExpression": ", ".join(names),
            "ExpressionAttributeNames": names,
            "ConsistentRead": True,
        }

    def _read_head_guard(self, config_key: str) -> Optional[Dict[str, Any]]:
        """The head's key and `_HEAD_GUARD_FIELDS`, read consistently, or None."""
        item = self.table.get_item(
            Key={"Configuration": config_key}, **self._head_guard_projection()
        ).get("Item")
        return item if isinstance(item, dict) else None

    @staticmethod
    def _head_put_condition(current: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """`put_item` arguments that hold the put to the head being `current`.

        `current` is what a `_head_guard_projection` read returned, None for an
        absent head. The put then fails with `ConditionalCheckFailedException`
        if any guarded attribute changed since (`_is_condition_failure`).
        """
        names: Dict[str, str] = {"#k": "Configuration"}
        values: Dict[str, Any] = {}
        if current is None:
            condition = "attribute_not_exists(#k)"
        else:
            clauses = ["attribute_exists(#k)"]
            for i, field in enumerate(_HEAD_GUARD_FIELDS):
                names[f"#g{i}"] = field
                if field in current:
                    values[f":g{i}"] = current[field]
                    clauses.append(f"#g{i} = :g{i}")
                else:
                    clauses.append(f"attribute_not_exists(#g{i})")
            condition = " AND ".join(clauses)
        kwargs: Dict[str, Any] = {
            "ConditionExpression": condition,
            "ExpressionAttributeNames": names,
        }
        if values:
            kwargs["ExpressionAttributeValues"] = values
        return kwargs

    @staticmethod
    def _is_condition_failure(error: ClientError) -> bool:
        return (
            error.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        )

    def read_profile_token(self, profile: str) -> ProfileToken:
        """What the profile head is now, for a later conditional write.

        Read it BEFORE reading the configuration a write is computed from, so a
        write landing between the two refuses the save instead of being lost.
        """
        head = self._read_head_guard(f"{CONFIG_TYPE_CONFIG}#{profile}")
        if head is None:
            return ProfileToken(exists=False)
        return ProfileToken(exists=True, updated_at=head.get("UpdatedAt"))

    # ===== Compression Helpers =====

    @staticmethod
    def _compress_item(item: Dict[str, Any]) -> Dict[str, Any]:
        """
        Compress a DynamoDB item's config data into a gzip Binary attribute.

        Separates the item into metadata fields (kept as top-level DynamoDB attributes
        for queryability) and config data (compressed into a single Binary attribute).
        This allows storing configurations that would otherwise exceed DynamoDB's
        400KB item size limit.

        Args:
            item: Full DynamoDB item dict from to_dynamodb_item()

        Returns:
            Compact DynamoDB item with metadata + compressed config Binary
        """
        # Separate metadata (kept as top-level attributes) from config data (compressed)
        metadata = {}
        config_data = {}
        for key, value in item.items():
            if key in _DYNAMODB_METADATA_FIELDS:
                metadata[key] = value
            else:
                config_data[key] = value

        # Serialize and compress config data
        config_json = json.dumps(config_data, default=str, separators=(",", ":"))
        compressed_bytes = gzip.compress(config_json.encode("utf-8"))

        compressed_size = len(compressed_bytes)
        original_size = len(config_json.encode("utf-8"))
        ratio = (1 - compressed_size / original_size) * 100 if original_size > 0 else 0
        logger.info(
            f"Compressed config: {original_size:,} bytes → {compressed_size:,} bytes "
            f"({ratio:.1f}% reduction)"
        )

        if compressed_size > _DYNAMODB_ITEM_SIZE_WARNING:
            logger.warning(
                f"Compressed config size ({compressed_size:,} bytes) is approaching "
                f"DynamoDB 400KB limit. Consider reducing the number of document classes."
            )

        if compressed_size > _DYNAMODB_ITEM_SIZE_LIMIT:
            raise ValueError(
                f"Configuration too large even after compression ({compressed_size:,} bytes). "
                f"DynamoDB limit is {_DYNAMODB_ITEM_SIZE_LIMIT:,} bytes. "
                f"Raw config size: {original_size:,} bytes."
            )

        # Build compact item: metadata + compressed blob + storage marker
        compact_item = {
            **metadata,
            _COMPRESSED_DATA_FIELD: compressed_bytes,
            _COMPRESSED_STORAGE_MARKER: _COMPRESSED_STORAGE_VALUE,
        }

        return compact_item

    @staticmethod
    def _decompress_item(item: Dict[str, Any]) -> Dict[str, Any]:
        """
        Decompress a DynamoDB item if it uses compressed storage format.

        If the item has the compressed storage marker, extracts and decompresses
        the config data from the Binary attribute and merges it with the metadata
        to reconstruct the original full item.

        If the item does not have the compressed marker (legacy inline format),
        returns it unchanged for backward compatibility.

        Args:
            item: Raw DynamoDB item dict from get_item()

        Returns:
            Full DynamoDB item dict with all config fields expanded
        """
        if item.get(_COMPRESSED_STORAGE_MARKER) != _COMPRESSED_STORAGE_VALUE:
            # Legacy inline format - return as-is
            return item

        # Extract compressed data
        compressed_data = item.get(_COMPRESSED_DATA_FIELD)
        if compressed_data is None:
            logger.error(
                "Compressed storage marker present but no compressed data found"
            )
            return item

        # Handle both Binary wrapper and raw bytes
        if isinstance(compressed_data, Binary):
            raw_bytes = bytes(compressed_data)
        elif isinstance(compressed_data, bytes):
            raw_bytes = compressed_data
        else:
            logger.error(f"Unexpected compressed data type: {type(compressed_data)}")
            return item

        # Decompress and parse
        try:
            decompressed_json = gzip.decompress(raw_bytes).decode("utf-8")
            config_data = json.loads(decompressed_json)
        except Exception as e:
            logger.error(f"Failed to decompress config data: {e}")
            return item

        # Reconstruct full item: metadata fields + decompressed config data
        full_item = {}
        for key, value in item.items():
            if key in _DYNAMODB_METADATA_FIELDS:
                full_item[key] = value
        full_item.update(config_data)

        logger.debug(
            f"Decompressed config: {len(raw_bytes):,} bytes → {len(decompressed_json):,} bytes"
        )
        return full_item

    # ===== Legacy Compatibility =====

    def save_raw_configuration(
        self,
        config_type: str,
        config_dict: Dict[str, Any],
        version: str,
        description: Optional[str] = None,
        *,
        created_by: Optional[str] = None,
        expected_head: Optional[ProfileToken] = None,
    ) -> None:
        """
        Save raw configuration dict to DynamoDB.

        LEGACY COMPATIBILITY: This method is kept for backward compatibility with
        code that still calls it directly. For new code, use save_configuration().

        If config_dict is a full config, it's saved as-is.
        If config_dict is None/empty, the version is reset to default.

        Args:
            config_type: Configuration type
            config_dict: Configuration dict to save, or None to reset to default
            version: Version to save
            description: Optional description
            created_by: Recorded on the revision the save cuts (else "system")
            expected_head: See `save_configuration`
        """
        if config_dict is None or (
            isinstance(config_dict, dict) and len(config_dict) == 0
        ):
            # Reset to default: copy default config into this version
            default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
            if default_config and isinstance(default_config, IDPConfig):
                self.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    default_config,
                    version=version,
                    description=description,
                    created_by=created_by,
                    expected_head=expected_head,
                )
                logger.info(
                    f"Reset version {version} to default (via save_raw_configuration)"
                )
            else:
                logger.warning(
                    f"Cannot reset version {version}: default config not found"
                )
            return

        # Every writer through here (classes discovery, the blueprint optimizer,
        # the synthesis bootstrap, the discovery upload) is refused over a
        # new pattern it writes that does not compile, as an edit is. The
        # length limit is for a person's edit and is not applied to them, so
        # a long pattern that works is never refused or dropped here.
        try:
            self._reject_invalid_patterns(config_dict, version, check_length=False)
        except ConfigurationValidationError as e:
            raise ConfigurationValidationError(
                f"Configuration profile '{version}' was not saved: {e}"
            ) from e

        # If it's a full config, save through normal path
        if _is_full_config(config_dict):
            config_dict_clean = {
                k: v for k, v in config_dict.items() if k != _FULL_CONFIG_MARKER
            }
            config = IDPConfig(**config_dict_clean)
            self._reject_hook_only_raw_write(config, version)
            self.save_configuration(
                CONFIG_TYPE_CONFIG,
                config,
                version=version,
                description=description,
                created_by=created_by,
                expected_head=expected_head,
            )
            return

        # Legacy sparse dict - merge with default first, then save full
        from copy import deepcopy

        default_config = self.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
        if default_config and isinstance(default_config, IDPConfig):
            default_dict = default_config.model_dump(mode="python")
            merged = deepcopy(default_dict)
            # #2611: the hook-only setting is not inherited from default by a
            # profile with settings of its own (see _resolve_against_default). A
            # profile with nothing stored yet is default in every respect, so its
            # first save (a discovered class, a bootstrap) takes default's
            # setting, as the Configuration page shows it, and is checked below.
            from .hook_only import is_empty_profile_body, with_own_model_routing

            update = deepcopy(config_dict)
            stored = self.get_raw_configuration(CONFIG_TYPE_CONFIG, version)
            if not is_empty_profile_body(stored):
                with_own_model_routing(update)
            deep_update(merged, update)
            config = IDPConfig(**merged)
            self._reject_hook_only_raw_write(config, version)
            self.save_configuration(
                CONFIG_TYPE_CONFIG,
                config,
                version=version,
                description=description,
                created_by=created_by,
                expected_head=expected_head,
            )
            logger.info(
                f"Saved version {version} (merged sparse delta with default into full config)"
            )
        else:
            # No default - try saving as-is (may fail validation)
            try:
                config = IDPConfig(**config_dict)
                self.save_configuration(
                    CONFIG_TYPE_CONFIG,
                    config,
                    version=version,
                    description=description,
                    created_by=created_by,
                    expected_head=expected_head,
                )
            except Exception as e:
                logger.error(f"Cannot save sparse config without default: {e}")
                raise

    def sync_custom_with_new_default(
        self, old_default: IDPConfig, new_default: IDPConfig, old_custom: IDPConfig
    ) -> IDPConfig:
        """
        LEGACY COMPATIBILITY: This method is kept for backward compatibility.

        In the new full-config design, versions are independent snapshots and
        don't auto-sync with default changes. This method simply returns the
        old_custom unchanged.

        Args:
            old_default: Previous default configuration (unused)
            new_default: New default configuration (unused)
            old_custom: Current custom configuration

        Returns:
            old_custom unchanged
        """
        logger.info("sync_custom_with_new_default called (no-op in full config mode)")
        return old_custom


@dataclass(frozen=True)
class BdaRouting:
    """Which branch of the unified workflow a document is routed to.

    ``version`` is the profile the routing was read for, ``requested`` that
    profile's ``use_aws_blueprints``, and ``project_arn`` the BDA project linked to it (read
    only when BDA is requested).
    """

    version: str
    requested: bool
    project_arn: Optional[str] = None

    @property
    def bda(self) -> bool:
        """True when the run goes down the BDA branch."""
        return self.requested and bool(self.project_arn)


def bda_routing(
    manager: "ConfigurationManager",
    config_version: Optional[str],
    raise_errors: bool = False,
    config_revision: Optional[int] = None,
) -> BdaRouting:
    """How a document processed under ``config_version`` is routed.

    The queue processor's routing rule (``resolve_processing_mode`` in
    ``idp_common.run_plan.mode``, which ``start_workflow`` calls), stated here
    for the processChanges resolver, which must know before it requeues a
    document whether the run will be a BDA one: a BDA run keeps the sections a
    document already has, so an edit that clears a section's values is not carried
    through it. The queue processor does not come through here; its unit suites
    stub ``idp_common.config`` as a plain module, so routing it through here is a
    change to those suites.

    The rule: an unpinned document is processed under the ACTIVE profile (the
    queue processor pins it before routing). ``use_aws_blueprints`` is read from the revision
    the document is pinned to (``config_revision``), or from the profile head when
    it has none, and the run goes down the BDA branch when it is set and a BDA
    project is linked to the profile — a profile that asks for BDA with no project
    falls back to the pipeline.

    A pinned revision that cannot be read is where the two callers differ. Lenient
    (the queue processor's behaviour), the profile head is read instead. Strict
    (``raise_errors``), the failure is raised: the head may disagree with the
    revision the requeued run will route by whenever the revision becomes readable
    again, so it is not an answer a caller that refuses rather than guesses can
    use.

    Args:
        manager: A ``ConfigurationManager`` for the configuration table.
        config_version: The profile the document is pinned to, or None.
        raise_errors: Raise on any failed read instead of degrading to an answer.
            The queue processor degrades to the pipeline; the resolver refuses.
        config_revision: The revision of that profile the document is pinned to,
            or None to read the profile head.
    """
    version = config_version or manager.resolve_active_version(
        raise_errors=raise_errors
    )
    if config_revision is None:
        config = manager.get_merged_configuration(version)
    else:
        try:
            config = manager.get_merged_configuration(
                version, revision=config_revision
            )
        except Exception as e:  # noqa: BLE001 — strict raises, lenient reads the head
            if raise_errors:
                raise
            logger.warning(
                f"Could not read revision r{config_revision} of configuration "
                f"profile '{version}' for routing: {e}. Routing from the profile head."
            )
            config = manager.get_merged_configuration(version)
    requested = flag_is_true(blueprint_mode_value(config)) if config else False
    if not requested:
        return BdaRouting(version=version, requested=False)
    return BdaRouting(
        version=version,
        requested=True,
        project_arn=manager.get_bda_project_arn(version, raise_errors=raise_errors)
        or None,
    )
