# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Configuration-related models."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ConfigCreateResult(BaseModel):
    """Result of config template creation."""

    yaml_content: str = Field(description="Generated YAML configuration content")
    output_path: Optional[str] = Field(
        default=None, description="Path where config was written"
    )


class ConfigMigrateResult(BaseModel):
    """Result of migrating a configuration file to the current format."""

    yaml_content: str = Field(
        description=(
            "The migrated configuration as YAML, headed by a comment naming the "
            "format version and the source file"
        )
    )
    config_format_version: Optional[str] = Field(
        default=None,
        description="The config_format_version the configuration was migrated to",
    )
    output_path: Optional[str] = Field(
        default=None, description="Path where the migrated config was written"
    )


class ConfigValidationResult(BaseModel):
    """Result of configuration validation."""

    valid: bool = Field(description="Whether configuration is valid")
    document_loaded: bool = Field(
        default=True,
        description=(
            "Whether the file was read and parsed as YAML. False when it could not "
            "be read or is not valid YAML, in which case 'errors' says which, and "
            "when idp_common cannot be imported at all, since the file is then "
            "never opened."
        ),
    )
    class_count: Optional[int] = Field(
        default=None,
        description=(
            "Number of document classes the file itself defines, not counting the "
            "system defaults. None when the file did not load or its top level is "
            "not a mapping."
        ),
    )
    validation_available: bool = Field(
        default=True,
        description=(
            "False when this installation could not run the checks, so the "
            "configuration was not examined and 'errors' names the missing "
            "component instead of a finding. 'valid' is False as well, so a caller "
            "that gates only on 'valid' keeps refusing; branch on this to tell a "
            "wrong configuration from an installation that cannot check one."
        ),
    )
    errors: List[str] = Field(default_factory=list, description="Validation errors")
    warnings: List[str] = Field(default_factory=list, description="Validation warnings")
    deprecated_fields: List[str] = Field(
        default_factory=list,
        description=(
            "Dotted paths of deprecated fields found in the configuration file, at "
            "any depth (e.g. 'extraction.max_tokens'). Keys the loader relocates "
            "rather than drops are not listed here, since they are honoured."
        ),
    )
    unknown_fields: List[str] = Field(
        default_factory=list,
        description=(
            "Dotted paths of fields the configuration models will not read, at any "
            "depth (e.g. 'extraction.validation.enabld'). A path a consumer other "
            "than IDPConfig reads is not listed here."
        ),
    )
    merged_config: Optional[Dict[str, Any]] = Field(
        default=None, description="Merged configuration (if show_merged=True)"
    )


class ConfigDownloadResult(BaseModel):
    """Result of config download."""

    config: Dict[str, Any] = Field(description="Configuration dictionary")
    yaml_content: str = Field(description="Configuration as YAML string")
    output_path: Optional[str] = Field(
        default=None, description="Path where config was written"
    )
    revision: Optional[int] = Field(
        default=None,
        description=(
            "Revision the configuration was read from, when a specific revision "
            "was requested. None means the profile's current configuration."
        ),
    )


class ConfigUploadResult(BaseModel):
    """Result of config upload."""

    success: bool = Field(description="Whether upload succeeded")
    version: Optional[str] = Field(
        default=None, description="Configuration profile that was uploaded"
    )
    version_created: bool = Field(
        default=False,
        description="True if a new version was created; False if an existing version was updated",
    )
    revision: Optional[int] = Field(
        default=None,
        description=(
            "Revision number this upload produced — the value to pass as "
            "config_revision to pin processing to exactly what was just uploaded. "
            "None when the stack has no revision history (an older deployment). "
            "A save that changed nothing records no new revision, so this is then "
            "the revision already current."
        ),
    )
    error: Optional[str] = Field(default=None, description="Error message if failed")
    warnings: List[str] = Field(
        default_factory=list,
        description=(
            "Non-fatal findings from validating the configuration — the same list "
            "ConfigValidationResult.warnings holds for the file. Present when "
            "validation refuses the upload as well as on success, since an unread "
            "key is often the explanation for the error. Empty with validate=False "
            "and for a refusal before validation runs (a file that does not load, "
            "or managed: true), because nothing was checked."
        ),
    )


class ConfigActivateResult(BaseModel):
    """Result of a configuration profile activation."""

    success: bool = Field(description="Whether activation succeeded")
    activated_version: str = Field(description="The configuration profile activated")
    bda_synced: bool = Field(
        default=False,
        description="Whether BDA blueprint sync was performed",
    )
    bda_classes_synced: int = Field(
        default=0,
        description="Number of BDA classes successfully synced",
    )
    bda_classes_failed: int = Field(
        default=0,
        description="Number of BDA classes that failed to sync",
    )
    bda_orphaned_blueprint_arns: List[str] = Field(
        default_factory=list,
        description=(
            "Blueprints the sync removed from the BDA project but could not then "
            "delete. They are invisible to every project-scoped read, still count "
            "against the account's blueprint limit, and are removed only by the "
            "orphaned-blueprint cleanup. Not a class failure: the classes may all "
            "have synced."
        ),
    )
    bda_unsent_classes: List[str] = Field(
        default_factory=list,
        description=(
            "Classes not sent to BDA because none of their fields can be "
            "represented in a blueprint, and BDA rejects a blueprint with no "
            "fields. Not a failure, and not counted as synced: no blueprint "
            "exists for them."
        ),
    )
    error: Optional[str] = Field(default=None, description="Error message if failed")


class ConfigVersionInfo(BaseModel):
    """Information about a single configuration profile."""

    version_name: str = Field(description="Configuration profile name")
    is_active: bool = Field(
        default=False, description="Whether this is the currently active version"
    )
    created_at: Optional[str] = Field(
        default=None, description="ISO timestamp when version was created"
    )
    updated_at: Optional[str] = Field(
        default=None, description="ISO timestamp when version was last updated"
    )
    description: Optional[str] = Field(
        default=None, description="Optional description for this version"
    )
    managed: bool = Field(
        default=False,
        description=(
            "True when the profile is owned by a stack — a built-in preset from "
            "config_library, or one an extension installed. The Web UI refuses to "
            "delete a managed profile because the owning stack would recreate it; "
            "`idp-cli config-delete` can still remove one, which is how an "
            "extension's profiles are cleaned up after the extension is gone."
        ),
    )
    latest_revision: Optional[int] = Field(
        default=None,
        description=(
            "Highest revision number ever cut for this profile. None when the "
            "profile has no history (untouched since the stack was upgraded)."
        ),
    )
    published_revision: Optional[int] = Field(
        default=None,
        description=(
            "Revision the profile's current configuration reflects — the one a "
            "new document is pinned to. Usually equal to latest_revision; it "
            "differs while a restore is in flight."
        ),
    )


class ConfigListResult(BaseModel):
    """Result of listing configuration profiles."""

    versions: List[ConfigVersionInfo] = Field(
        description="List of configuration profiles"
    )
    count: int = Field(description="Total number of versions returned")


class ConfigRevisionInfo(BaseModel):
    """One immutable revision of a Configuration Profile."""

    revision: int = Field(description="Revision number (r7 is revision=7)")
    created_at: Optional[str] = Field(
        default=None, description="ISO timestamp when the revision was cut"
    )
    created_by: Optional[str] = Field(
        default=None,
        description="Email of the user whose save cut this, or 'system'",
    )
    label: Optional[str] = Field(
        default=None,
        description="User-applied label. A labeled revision is exempt from retention pruning.",
    )
    notes: Optional[str] = Field(
        default=None, description="Note recorded with the revision"
    )
    size_bytes: Optional[int] = Field(
        default=None, description="Uncompressed size of the recorded configuration"
    )
    published: bool = Field(
        default=False,
        description="True for the revision the profile's current configuration reflects",
    )
    pinned: bool = Field(
        default=False,
        description=(
            "True when a test run scored against this revision, which exempts it "
            "from retention pruning so the comparison stays reproducible."
        ),
    )
    class_fingerprint: Optional[str] = Field(
        default=None,
        description=(
            "Hash of the document classes and their schemas. Two revisions with "
            "the same fingerprint extract the same fields, so their accuracy "
            "numbers are directly comparable."
        ),
    )


class ConfigRevisionListResult(BaseModel):
    """Revision history of one Configuration Profile, newest first."""

    profile: str = Field(description="Configuration profile these revisions belong to")
    revisions: List[ConfigRevisionInfo] = Field(
        default_factory=list, description="Retained revisions, newest first"
    )
    count: int = Field(default=0, description="Number of retained revisions")


class ConfigDeleteResult(BaseModel):
    """Result of deleting a configuration profile."""

    success: bool = Field(description="Whether deletion succeeded")
    deleted_version: str = Field(
        description="The configuration profile that was deleted"
    )
    error: Optional[str] = Field(default=None, description="Error message if failed")
    message: Optional[str] = Field(
        default=None,
        description=(
            "What happened to the profile's linked Blueprint mode project, as the "
            "web UI reports it; None when the profile links none"
        ),
    )
    project_arn: Optional[str] = Field(
        default=None,
        description="The Bedrock Data Automation or Textract Insights project the profile linked",
    )
    project_deleted: bool = Field(
        default=False,
        description=(
            "Whether that project was deleted: only when this deployment created it "
            "for the profile and no other profile links it"
        ),
    )
    blueprints_deleted: List[str] = Field(
        default_factory=list, description="ARNs of the project's blueprints deleted"
    )
    blueprints_kept: List[str] = Field(
        default_factory=list,
        description=(
            "ARNs of the project's blueprints left in place: not created by this "
            "stack, used by another project, or not deleted"
        ),
    )


class ConfigBootstrapResult(BaseModel):
    """Result of authoring a document class from a prompt into a new profile.

    The fields are ``idp_common.synthesis.bootstrap.BootstrapResult``'s, which the
    operation returns unchanged.
    """

    success: bool = Field(description="Whether the profile was written")
    config_profile: Optional[str] = Field(
        default=None, description="The configuration profile the class was saved to"
    )
    class_schema: Optional[Dict[str, Any]] = Field(
        default=None, description="The authored document-class JSON Schema"
    )
    resolution_tier: str = Field(
        default="none",
        description="catalog_adapt (adapted a catalog class), pure_llm, or failed",
    )
    catalog_match: Optional[str] = Field(
        default=None, description="The catalog class the schema was adapted from"
    )
    test_set_id: Optional[str] = Field(
        default=None, description="Synthetic test set registered, if any"
    )
    docs_generated: int = Field(default=0, description="Synthetic documents made")
    generator_available: bool = Field(
        default=False, description="Whether the document generator was available"
    )
    messages: List[str] = Field(default_factory=list, description="Progress lines")
    error: Optional[str] = Field(
        default=None,
        description="Failure, or a non-fatal note when success is true",
    )


class ConfigSyncBdaResult(BaseModel):
    """Result of BDA blueprint synchronization."""

    success: bool = Field(description="Whether sync succeeded")
    direction: str = Field(
        description=(
            "Sync direction: 'bidirectional', 'bda_to_idp', 'idp_to_bda', or "
            "'cleanup_orphaned'"
        )
    )
    mode: str = Field(
        default="replace",
        description="Sync mode: 'replace' or 'merge'",
    )
    classes_synced: int = Field(
        default=0, description="Number of classes successfully synced"
    )
    classes_failed: int = Field(
        default=0, description="Number of classes that failed to sync"
    )
    processed_classes: List[str] = Field(
        default_factory=list, description="Names of processed classes"
    )
    refused: bool = Field(
        default=False,
        description=(
            "True when the sync or cleanup was refused before it read or wrote "
            "anything (a configuration profile that does not exist, or none), so "
            "nothing changed. A failure after the sync started is `False`: by then "
            "it may already have deleted blueprints."
        ),
    )
    unsent_classes: List[str] = Field(
        default_factory=list,
        description=(
            "Classes not sent to BDA because none of their fields can be "
            "represented in a blueprint, and BDA rejects a blueprint with no "
            "fields. Not a failure, and not counted as synced: no blueprint "
            "exists for them."
        ),
    )
    orphaned_blueprint_arns: List[str] = Field(
        default_factory=list,
        description=(
            "Blueprints the sync removed from the BDA project but could not then "
            "delete. They are invisible to every project-scoped read, still count "
            "against the account's blueprint limit, and are removed only by the "
            "orphaned-blueprint cleanup. Not a class failure: the classes may all "
            "have synced, so this is reported alongside `success` rather than "
            "instead of it."
        ),
    )
    cleanup_deleted_count: Optional[int] = Field(
        default=None,
        description=(
            "Blueprints the orphaned-blueprint cleanup deleted. `None` for the three "
            "sync directions, which delete blueprints only as part of aligning a "
            "class list and report that through the class counts. Kept separate from "
            "`classes_synced` because a blueprint belongs to no class once it is "
            "orphaned, so counting one as a synced class would be a wrong answer "
            "rather than an imprecise one."
        ),
    )
    cleanup_failed_count: Optional[int] = Field(
        default=None,
        description=(
            "Blueprints the orphaned-blueprint cleanup tried and failed to delete. "
            "`None` for the three sync directions. A non-zero value means the "
            "blueprints are still in the account and still counting against its "
            "blueprint limit."
        ),
    )
    error: Optional[str] = Field(default=None, description="Error message if failed")
