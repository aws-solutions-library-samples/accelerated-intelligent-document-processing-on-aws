# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# src/lambda/discovery_upload_resolver/index.py

import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
import idp_common.s3_targets as s3_targets
from idp_common.api_adapter import ResourceAccessDenied
from idp_common.config_scope import (
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
    scope_allows,
)
from idp_common.utils.log_sanitizer import sanitize_event_for_logging
from idp_common.cognito_groups import groups_from_claim

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Configure S3 client with S3v4 signature.
# When S3_ENDPOINT_URL is set (private VPC mode), switch to virtual-host
# addressing so SigV4 host signing matches the VPC endpoint DNS.
_s3_endpoint_url = os.environ.get("S3_ENDPOINT_URL") or None
_s3_addressing = "virtual" if _s3_endpoint_url else "path"
s3_config = Config(
    signature_version="s3v4",
    s3={"addressing_style": _s3_addressing},
)
s3_client = boto3.client("s3", endpoint_url=_s3_endpoint_url, config=s3_config)

# Which bucket and key this resolver may target. See s3_targets: one allow-list
# shared with get_file_contents_resolver (read) and upload_resolver (write).
ALLOWED_BUCKETS = s3_targets.resolve_allowed_buckets()
# The one bucket a discovery-document upload is for. The allow-list above is wider:
# this function also names the Configuration bucket, which it reads.
DISCOVERY_UPLOAD_DESTINATIONS = ("DISCOVERY_BUCKET",)
sqs_client = boto3.client('sqs')
dynamodb = boto3.resource('dynamodb')

sfn_client = boto3.client('stepfunctions')

# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache: dict = {}
_USER_SCOPE_CACHE_TTL = 60  # seconds


def _caller_config_scope(event):
    """The caller's ``allowedConfigVersions``, or None when unrestricted.

    Admins are unrestricted and never looked up, as in every other resolver that
    applies this rule. For everyone else the shared lookup fails CLOSED: a scope
    that cannot be evaluated is refused, never read as "unrestricted".
    """
    if _caller_in_groups(event, ("Admin",)):
        return None
    claims = (event.get("identity") or {}).get("claims") or {}
    try:
        return resolve_allowed_config_versions(
            caller_email_from_claims(claims),
            caller_sub=caller_sub_from_claims(claims),
            users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
            dynamodb=dynamodb,
            cache=_user_scope_cache,
            cache_ttl=_USER_SCOPE_CACHE_TTL,
        )
    except ScopeLookupError as e:
        logger.error(f"Denying discovery request: configuration scope could not be resolved: {e}")
        raise PermissionError(
            "Unauthorized: your configuration scope could not be verified"
        ) from e


def _assert_profile_in_scope(event, version, missing_means_active=False):
    """Refuse a configuration profile outside the caller's allowedConfigVersions.

    Every discovery operation reads the named profile's settings and most of them
    write the discovered schema back into it, so the rule is the one
    ``updateConfiguration`` and ``setActiveVersion`` apply: a scoped caller may name
    only a profile their scope admits, and an empty or missing name is refused for
    a scoped caller because it cannot be shown to be in scope.

    ``missing_means_active`` is for the one read-only operation that accepts no
    version and then reads the active profile: the check is then made on the
    profile that is actually read.
    """
    allowed = _caller_config_scope(event)
    if allowed is None:
        return
    if not version and missing_means_active:
        version = _active_version()
    if not scope_allows(allowed, version):
        logger.warning("Refusing discovery request: configuration profile is outside the caller's scope")
        raise ResourceAccessDenied(
            f"Unauthorized: configuration profile '{version}' is not in your allowed scope"
        )


def _assert_source_in_scope(event, bucket, prefix, is_zip_upload):
    """Refuse a scoped caller a multi-document source outside their scope.

    ``startMultiDocDiscovery`` reads every document under ``s3Bucket``/``s3Prefix``
    and saves a schema, example values included, into a profile the caller can
    read, so the documents it reads are held to the caller's scope as well as the
    profile it saves into. For a caller with a configuration scope:

    * the discovery bucket (including an uploaded zip) is not checked here: its
      uploads record no profile, and they are held to their uploader instead, for
      every caller, by :func:`_assert_prefix_source_allowed` and
      :func:`_assert_own_zip_key`;
    * an Input-bucket prefix is allowed only when a configuration prefix mapping
      covers the whole prefix (the prefix lies inside a ``prefix``-kind mapping),
      the mapping's profile is in scope, the mapping lets no document's own
      metadata pick another profile (``metadataPrecedence`` other than
      ``metadata``), and no more specific mapping under the prefix names a profile
      outside scope;
    * anything else — the Test Set bucket, an unmapped Input prefix, any other
      bucket — is refused, because nothing maps it to a profile or test set the
      caller holds. A mapping table that cannot be read refuses too.

    Admins and unscoped callers are not affected by this check. (An empty prefix is
    refused for every caller before it, by :func:`_assert_prefix_source_allowed`.)
    """
    allowed = _caller_config_scope(event)
    if allowed is None:
        return
    discovery_bucket = os.environ.get("DISCOVERY_BUCKET", "")
    if is_zip_upload or not bucket or bucket == discovery_bucket:
        return
    refusal = ResourceAccessDenied(
        "Unauthorized: that document source is outside your allowed configuration scope"
    )
    input_bucket = os.environ.get("SCOPED_SOURCE_INPUT_BUCKET", "")
    if not input_bucket or bucket != input_bucket or not prefix:
        logger.warning("Refusing multi-document discovery: source bucket is not mapped to the caller's scope")
        raise refusal

    from idp_common.config.prefix_mappings import (
        MATCH_PREFIX,
        PRECEDENCE_METADATA,
        PrefixMappingStore,
        canonical_key,
        find_match,
    )

    try:
        table = dynamodb.Table(os.environ["CONFIGURATION_TABLE_NAME"])
        mappings = PrefixMappingStore(table).list()
    except Exception as e:  # noqa: BLE001 — an unreadable mapping cannot admit
        logger.error(f"Refusing multi-document discovery: prefix mappings unreadable: {e}")
        raise refusal from e

    wanted = canonical_key(prefix)
    governing = find_match(prefix, mappings)
    if (
        governing is None
        or governing["matchKind"] != MATCH_PREFIX
        or governing["metadataPrecedence"] == PRECEDENCE_METADATA
        or not scope_allows(allowed, governing["configProfile"])
    ):
        logger.warning("Refusing multi-document discovery: the source prefix is not mapped into the caller's scope")
        raise refusal
    for entry in mappings:
        if not entry.get("enabled") or not entry.get("configProfile"):
            continue
        if not canonical_key(entry["prefix"]).startswith(wanted):
            continue
        if entry.get("metadataPrecedence") == PRECEDENCE_METADATA or not scope_allows(
            allowed, entry["configProfile"]
        ):
            logger.warning("Refusing multi-document discovery: a mapping under the source prefix is outside the caller's scope")
            raise refusal


def _assert_may_write_profile(event, version):
    """Refuse a discovery write into a profile only an Admin may write.

    Discovery saves what it finds into the named profile, so the rule is the one
    ``updateConfiguration`` applies (``ConfigurationManager.profile_write_refusal``):
    a caller who is not an Admin may not write ``default`` or a stack-managed
    profile, and may create a profile that does not exist yet only within their
    configuration scope (an unscoped Author any new name, a scoped Author a name
    one of their pattern entries matches). Checked before any upload URL is issued
    or any schema is cleared. Admins are never looked up.
    """
    if _caller_in_groups(event, ("Admin",)):
        return
    refusal = _profile_write_refusal(version, _caller_config_scope(event))
    if refusal:
        logger.warning(f"Rejecting discovery into profile '{version}': {refusal}")
        raise PermissionError(f"ROLE: {refusal}")


def _profile_write_refusal(version, creator_scope):
    from idp_common.config.configuration_manager import ConfigurationManager

    return ConfigurationManager().profile_write_refusal(version, creator_scope)


def _caller_email(event):
    """The verified caller's email, recorded on the revisions discovery cuts."""
    claims = (event.get("identity") or {}).get("claims") or {}
    return caller_email_from_claims(claims) or None


def _caller_sub(event):
    """The verified caller's Cognito ``sub``, or ``""`` when the claims carry none.

    Read from the verified claims only, never from the request arguments.
    """
    claims = (event.get("identity") or {}).get("claims") or {}
    return caller_sub_from_claims(claims)


def _assert_replace_allowed(version):
    """Refuse ``saveMode: replace`` against the profile documents are processed under.

    Replace clears the profile's discovered schema before discovery runs, so on the
    active profile every document arriving during the run would be classified
    against an empty class list. Augment is unaffected, and replace on any other
    profile is unaffected.
    """
    if version == _active_version():
        raise ValueError(
            f"'Replace' cannot be used on the active configuration profile '{version}'. "
            "Use 'Augment', or run discovery into another profile and activate it afterwards."
        )


def _clear_version_schema(version, discovery_type='classes', created_by=None):
    """Clear the discovered-schema list for a config version before discovery.

    Implements the "Replace" save mode: rather than augmenting the version's
    existing schema, we blank it out once here — up front, before any discovery
    jobs are enqueued — so the subsequent per-job merges (which append/dedupe by
    $id in ClassesDiscovery._merge_and_save_class) rebuild the list from scratch.

    Clearing once in the resolver (not per job) is what makes Replace correct for
    multi-section discovery, where a single submission spawns N jobs that each
    merge one class into the same version.

    - classes discovery clears ``classes``
    - rules/policy discovery clears ``policy_classes``

    A no-op if the version doesn't exist yet or has no config stored.

    The write is conditional on the profile as it was read here, and the profile
    is read again and the clear retried when a concurrent save wins, so only the
    one list is cleared and a change saved meanwhile (another section's routing
    rules, say) is kept. The revision it cuts is recorded as ``created_by``'s.
    """
    if not version:
        return

    key = 'policy_classes' if discovery_type == 'rules' else 'classes'
    try:
        from idp_common.config.configuration_manager import (
            DISCOVERY_SAVE_ATTEMPTS,
            ConfigurationConflictError,
            ConfigurationManager,
            ConfigurationValidationError,
            sleep_before_conflict_retry,
        )

        config_manager = ConfigurationManager()
        for attempt in range(1, DISCOVERY_SAVE_ATTEMPTS + 1):
            token = config_manager.read_profile_token(version)
            existing = config_manager.get_raw_configuration("Config", version=version) or {}
            current = existing.get(key) or []
            if not current:
                logger.info(
                    f"Replace mode: version '{version}' has no '{key}' to clear — nothing to do"
                )
                return
            logger.info(
                f"Replace mode: clearing {len(current)} '{key}' entries from version '{version}'"
            )
            existing[key] = []
            try:
                config_manager.save_raw_configuration(
                    "Config", existing, version=version,
                    created_by=created_by, expected_head=token,
                )
                return
            except ConfigurationConflictError:
                if attempt == DISCOVERY_SAVE_ATTEMPTS:
                    raise
                logger.info(f"Replace mode: '{version}' changed while clearing; re-reading it")
                sleep_before_conflict_retry(attempt)
            except ConfigurationValidationError as e:
                # A refused save (a hook-only profile that already breaks the
                # check, #2611) is written for the caller. Re-raised as a plain
                # ValueError: the dispatcher maps a resolver error to a status by
                # class NAME, and only ValueError keeps its message as a 400.
                raise ValueError(str(e)) from e
    except Exception as e:
        # Surface the failure — silently augmenting when the user asked to
        # replace would be worse than failing the request.
        logger.error(f"Failed to clear '{key}' for version '{version}': {e}")
        raise


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    The schema restricts these fields via @aws_cognito_user_pools(cognito_groups),
    but we also enforce the group server-side so the operation is never reachable
    by an unauthorized caller even if the schema directive is missing or
    misconfigured (e.g. the prior @aws_auth directive, which AppSync silently
    ignores on a multi-auth API).
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return bool(set(allowed).intersection(groups))


def handler(event, context):
    """
    Handles discovery-related GraphQL mutations:
    - uploadDiscoveryDocument: presigned URL + job creation
    - autoDetectSections: LLM-based section boundary detection
    - startMultiDocDiscovery: Start multi-document discovery pipeline
    - uploadMultiDocDiscoveryZip: Upload zip file for multi-doc discovery
    """
    logger.info(f"Received event: {json.dumps(sanitize_event_for_logging(event))}")

    # Route based on which GraphQL field is being resolved
    field_name = event.get('info', {}).get('fieldName', 'uploadDiscoveryDocument')

    # Defense-in-depth: all discovery mutations are Admin+Author operations.
    if not _caller_in_groups(event, ("Admin", "Author")):
        logger.warning(
            f"Forbidden: caller attempted '{field_name}' without Admin/Author group"
        )
        raise PermissionError(
            f"Unauthorized: '{field_name}' requires Admin or Author group"
        )

    if field_name == 'autoDetectSections':
        return handle_auto_detect_sections(event, context)
    elif field_name == 'startMultiDocDiscovery':
        return handle_start_multi_doc_discovery(event, context)
    elif field_name == 'uploadMultiDocDiscoveryZip':
        return handle_upload_multi_doc_discovery_zip(event, context)

    return handle_upload_discovery_document(event, context)


def handle_auto_detect_sections(event, context):
    """
    Use ClassesDiscovery to auto-detect document section boundaries.
    Reads config from the selected version, sends PDF to Bedrock via idp_common.
    """
    from idp_common.discovery.classes_discovery import ClassesDiscovery

    arguments = event.get('arguments', {})
    document_key = arguments.get('documentKey')
    bucket = arguments.get('bucket')
    version = arguments.get('version')

    if not document_key or not bucket:
        raise ValueError("documentKey and bucket are required")

    # The profile's discovery settings (model, prompt) are read for this call. With
    # no version the active profile is read, which is a profile name too, so the
    # check runs on what is actually read.
    _assert_profile_in_scope(event, version, missing_means_active=True)

    # A read rather than a write, so the bucket allow-list applies and the write-once
    # key rule does not.
    s3_targets.assert_bucket_allowed(bucket, ALLOWED_BUCKETS, logger=logger)
    # The document read is one the caller uploaded: a key in the discovery bucket
    # under the caller's own upload area, for every caller, Admin included, as for
    # a multi-document zip.
    _assert_own_discovery_object(event, bucket, document_key, what="documentKey")

    logger.info(f"Auto-detecting sections for s3://{bucket}/{document_key}, version={version}")

    try:
        # Use ClassesDiscovery which reads config from DynamoDB (selected version)
        discovery = ClassesDiscovery(
            input_bucket=bucket,
            input_prefix=document_key,
            region=os.environ.get('AWS_REGION'),
            version=version,
        )

        sections = discovery.auto_detect_sections(
            input_bucket=bucket,
            input_prefix=document_key,
        )

        logger.info(f"Auto-detected {len(sections)} sections")
        return json.dumps(sections)

    except Exception as e:
        logger.error(f"Error auto-detecting sections: {str(e)}")
        raise


def _active_version():
    from idp_common.config.configuration_manager import ConfigurationManager

    return ConfigurationManager().resolve_active_version(raise_errors=True)


def handle_upload_discovery_document(event, context):
    """
    Generates a presigned POST URL for S3 uploads and manages discovery job tracking.
    """
    try:
        # Extract variables from the event
        arguments = event.get('arguments', {})
        file_name = arguments.get('fileName')
        content_type = arguments.get('contentType', 'application/octet-stream')
        prefix = arguments.get('prefix', '')
        ground_truth_file_name = arguments.get('groundTruthFileName')
        version = arguments.get('version')
        page_ranges = arguments.get('pageRanges') or []
        page_labels = arguments.get('pageLabels') or []
        skip_job_creation = arguments.get('skipJobCreation', False)
        discovery_type = arguments.get('discoveryType', 'classes')
        # saveMode: 'replace' clears the version's discovered schema up front so
        # discovery rebuilds it; 'augment' (default) keeps existing classes.
        save_mode = arguments.get('saveMode') or 'augment'
        policy_group = _policy_group_argument(arguments, discovery_type, save_mode, page_ranges)
        group_mode, superseded_rules = _policy_group_change_arguments(arguments, policy_group)

        if not file_name:
            raise ValueError("fileName is required")

        # A discovery job writes its result into this profile, so it has to be
        # named: falling back to whichever profile is active would write into a
        # profile the caller never chose. The presign-only call (skipJobCreation)
        # creates no job and writes nothing.
        if not skip_job_creation and not version:
            raise ValueError(
                "version is required: name the configuration profile to save the discovered schema to"
            )
        if version or not skip_job_creation:
            _assert_profile_in_scope(event, version)

        # The 'default' config version is read-only — discovery must target a
        # user-created version so the built-in defaults are never overwritten.
        if version == 'default':
            raise ValueError(
                "The 'default' configuration version is read-only. Create a new version to save the discovered schema."
            )

        if not skip_job_creation:
            _assert_may_write_profile(event, version)

        if save_mode == 'replace' and not skip_job_creation:
            _assert_replace_allowed(version)

        # After the scope check, so the group's rule names are revealed (in a
        # refusal) only to a caller who may read the profile anyway.
        if not skip_job_creation:
            _assert_policy_group_change_possible(version, policy_group, group_mode, superseded_rules)

        # Get bucket from arguments
        bucket_name = arguments.get('bucket')

        if not bucket_name:
            raise ValueError("bucket parameter is required")

        # Every key this operation issues sits under the uploader's sub, so the
        # operations that read an upload back can tell whose it is.
        owner_sub = _verified_upload_sub(event)
        object_key, presigned_post = create_s3_signed_post_url(
            bucket_name, content_type, file_name, 'document', prefix, owner_sub=owner_sub
        )
        # usePostMethod is a STRING ("true") per the schema; the UI parses it via
        # usePostMethod.toLowerCase() === 'true'. AppSync coerced a bool to a
        # string, but the REST dispatcher passes JSON verbatim, so a bool would
        # reach the UI as `true` and break .toLowerCase(). Keep it a string.
        response = {
            'presignedUrl': json.dumps(presigned_post),
            'objectKey': object_key,
            'usePostMethod': 'true'
        }
        gt_object_key = None
        if ground_truth_file_name:
            gt_object_key, gt_presigned_post = create_s3_signed_post_url(
                bucket_name, content_type, ground_truth_file_name, 'groundtruth', prefix,
                owner_sub=owner_sub,
            )
            response['groundTruthObjectKey'] = gt_object_key
            response['groundTruthPresignedUrl'] = json.dumps(gt_presigned_post)

        # Create discovery jobs — one per page range, or one for the whole document
        # skipJobCreation=True is used by the auto-detect sections flow which only needs
        # a presigned URL to upload the document, without creating any discovery jobs.
        if not skip_job_creation:
            # Replace mode: clear the target version's schema ONCE, before
            # enqueuing any jobs, so a multi-section submission (N jobs) rebuilds
            # the class list from scratch rather than each job clobbering the last.
            if save_mode == 'replace':
                _clear_version_schema(
                    version, discovery_type=discovery_type, created_by=_caller_email(event)
                )
            if page_ranges and len(page_ranges) > 0:
                logger.info(f"Creating {len(page_ranges)} discovery jobs for page ranges: {page_ranges}")
                for i, page_range in enumerate(page_ranges):
                    job_id = str(uuid.uuid4())
                    page_label = page_labels[i] if i < len(page_labels) else None
                    create_discovery_job(job_id, object_key, gt_object_key, version, page_range=page_range, class_name_hint=page_label,
                                         created_by=_caller_sub(event) or None)
            else:
                job_id = str(uuid.uuid4())
                create_discovery_job(
                    job_id, object_key, gt_object_key, version, discovery_type=discovery_type,
                    policy_group=policy_group, policy_group_mode=group_mode, superseded_rules=superseded_rules,
                    created_by=_caller_sub(event) or None,
                )
        else:
            logger.info("skipJobCreation=True — returning presigned URL only, no jobs created")

        # Return the presigned POST data and object key
        return response
    
    except Exception as e:
        logger.error(f"Error generating presigned URL: {str(e)}")
        raise


def _policy_group_argument(arguments, discovery_type, save_mode='augment', page_ranges=None):
    """The request's ``policyGroup``, validated, or None when it names none.

    A group means something only to Policy Discovery (uploads naming one append
    their rules to one policy class), so one sent with a classes discovery is
    refused rather than ignored. It is refused with ``saveMode: replace`` too:
    Replace clears every policy class in the profile before the job runs, so it
    would empty the group the upload is meant to add to — the opposite of what a
    group promises. And it is refused with ``pageRanges``, which this resolver
    turns into classes-discovery jobs that would drop the group. The name rule is
    ``normalize_policy_group``'s, shared with the discovery job that saves the
    rules. Raises ValueError (HTTP 400).
    """
    raw = arguments.get('policyGroup')
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    # Imported only for a request that names a group: the module pulls in the
    # whole discovery package, which no other upload needs.
    from idp_common.discovery.rules_discovery import normalize_policy_group

    policy_group = normalize_policy_group(raw)
    if policy_group and discovery_type != 'rules':
        raise ValueError("policyGroup applies only to Policy Discovery (discoveryType 'rules')")
    if policy_group and save_mode == 'replace':
        raise ValueError(
            "policyGroup cannot be combined with saveMode 'replace': Replace removes every "
            "policy class in the profile, including the group's, before discovery runs"
        )
    if policy_group and page_ranges:
        raise ValueError("policyGroup cannot be combined with pageRanges")
    return policy_group


def _policy_group_change_arguments(arguments, policy_group):
    """The request's ``policyGroupMode`` and ``supersededRules``, validated.

    Returns ``(mode, superseded_rules)``: ``append`` and ``[]`` when the request
    names neither. ``replace`` (the upload's rules become the group's whole
    ruleset) and ``supersede`` (the named rules are removed and the upload's
    added) need a ``policyGroup``; ``supersededRules`` belongs to ``supersede``
    only. The rule is ``normalize_policy_group_change``'s, shared with the job
    that saves the rules. Raises ValueError (HTTP 400).
    """
    mode = arguments.get('policyGroupMode')
    superseded = arguments.get('supersededRules')
    if not mode and not superseded:
        return 'append', []
    from idp_common.discovery.rules_discovery import normalize_policy_group_change

    return normalize_policy_group_change(policy_group, mode, superseded)


def _assert_policy_group_change_possible(version, policy_group, mode, superseded_rules):
    """Refuse a replace or supersede the profile's group cannot satisfy (HTTP 400).

    The group must exist in the profile, and every superseded rule must be one
    of its rules now: a supersession that matches nothing would leave the user
    believing a contradiction was resolved when it was not. The discovery job
    checks again under its save lease, since the group can change before it
    runs; this check is what turns the common case into an immediate refusal
    instead of a failed job minutes later.
    """
    if mode == 'append' or not policy_group:
        return
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_common.discovery.rules_discovery import (
        PolicyGroupChangeRefused,
        check_policy_group_change,
    )

    existing = ConfigurationManager().get_raw_configuration("Config", version=version) or {}
    policy_classes = existing.get('policy_classes') or []
    if not isinstance(policy_classes, list):
        policy_classes = []
    try:
        check_policy_group_change(policy_classes, policy_group, mode, superseded_rules, version)
    except PolicyGroupChangeRefused as e:
        # The dispatcher maps a resolver error to a status by its class NAME, and
        # only a plain ValueError (or KeyError) is a 400; the subclass would be a 500.
        raise ValueError(str(e)) from None


def create_s3_signed_post_url(bucket_name, content_type, file_name, file_type, prefix, *, owner_sub):
    """Presign a POST for one discovery upload, at a key under ``owner_sub``.

    The key is ``discovery-uploads/<owner sub>/[<prefix>/]<file type>/<timestamp>_<name>``
    (see :func:`discovery_upload_root`), so the caller's ``prefix`` only ever names
    a folder inside the uploader's own area.
    """
    if not isinstance(owner_sub, str) or not _SUB_PATTERN.fullmatch(owner_sub):
        raise PermissionError("Unauthorized: your identity could not be verified")
    # The name is one key segment and the whole key a canonical relative path, by the
    # rule every presigned-upload operation shares (s3_targets).
    s3_targets.assert_object_name(file_name)
    # Sanitize file name to avoid URL encoding issues
    sanitized_file_name = file_name.replace(' ', '_')
    # Build the object key with file type prefix
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    prefix = (prefix or '').strip('/')
    root = discovery_upload_root(owner_sub)
    if prefix:
        object_key = f"{root}{prefix}/{file_type}/{timestamp}_{sanitized_file_name}"
    else:
        object_key = f"{root}{file_type}/{timestamp}_{sanitized_file_name}"
    s3_targets.assert_relative_key(object_key, what="prefix")
    # Stored and served back to browsers, so it must be one media type.
    if not content_type:
        content_type = 'application/octet-stream'
    if s3_targets.media_type(content_type) is None:
        raise ValueError("contentType is not a valid media type")
    # An active type (HTML, XML, SVG, script) is stored as application/octet-stream,
    # the same rule uploadDocument applies (see s3_targets.safe_content_type).
    content_type = s3_targets.safe_content_type(content_type)

    # Constrain the target here, at the one choke point every presigned POST in this
    # module goes through, rather than at each caller. (The multi-document zip's
    # presigned PUT applies the same rules in handle_upload_multi_doc_discovery_zip.)
    # `bucket` and `prefix` are request arguments and this function's role holds
    # write on the discovery bucket, so the request is bounded here or not at all. Same allow-list the read path in
    # get_file_contents_resolver and the write path in upload_resolver use, plus the
    # write-once key rule. Raises PermissionError -> HTTP 403.
    s3_targets.assert_write_target_allowed(
        bucket_name, object_key, ALLOWED_BUCKETS, logger=logger
    )
    # Discovery documents go to the Discovery bucket and nowhere else. This function
    # is wired with the Configuration bucket as well, for reading profiles, and the
    # allow-list above admits it.
    s3_targets.assert_destination_bucket(
        bucket_name, DISCOVERY_UPLOAD_DESTINATIONS, logger=logger
    )

    # Generate a presigned POST URL for uploading
    logger.info(f"Generating presigned POST data for: {object_key} with content type: {content_type}")
    presigned_post = s3_client.generate_presigned_post(
        Bucket=bucket_name,
        Key=object_key,
        Fields={
            'Content-Type': content_type
        },
        Conditions=[
            ['content-length-range', 1, 104857600],  # 1 Byte to 100 MB
            {'Content-Type': content_type}
        ],
        ExpiresIn=900  # 15 minutes
    )
    logger.info(f"Generated presigned POST data: {json.dumps(presigned_post)}")
    return object_key, presigned_post


def create_discovery_job(job_id, document_key, ground_truth_key, version, discovery_type='classes', page_range=None, class_name_hint=None, policy_group=None,
                         policy_group_mode='append', superseded_rules=None, created_by=None):
    """
    Create a new discovery job entry in DynamoDB.
    
    Args:
        job_id (str): Unique job identifier
        document_key (str): S3 key for the document file
        ground_truth_key (str): S3 key for the ground truth file
        version (str): Configuration version to use
        discovery_type (str): Type of discovery - "classes" or "rules"
        page_range (str, optional): Page range string (e.g., "1-3") for multi-section discovery
        policy_group (str, optional): Validated policy group for a rules job
        policy_group_mode (str): ``append``, ``replace`` or ``supersede``
        superseded_rules (list, optional): Rule names a ``supersede`` removes
        created_by (str, optional): The caller's verified Cognito ``sub``, recorded
            on a new row as ``createdBy``. It is the ownership key
            ``listDiscoveryJobs`` and ``deleteDiscoveryJob`` enforce for a caller
            who is not an Admin; a row written without it is visible to Admins
            only.
    """
    try:
        table_name = os.environ.get('DISCOVERY_TRACKING_TABLE')
        if not table_name:
            logger.warning("DISCOVERY_TRACKING_TABLE not configured, skipping job creation")
            return
        
        table = dynamodb.Table(table_name)

        #retrieve job from table
        item = table.get_item( Key={'jobId': job_id}).get('Item', None)
        if item is None:
            item = {
                'jobId': job_id,
                'status': 'PENDING',
                'createdAt': datetime.now().isoformat(),
                'updatedAt': datetime.now().isoformat(),
                'ExpiresAfter': int((datetime.now(timezone.utc) + timedelta(days=1)).timestamp())
            }
            if created_by:
                item['createdBy'] = created_by
        else:
            item['updatedAt'] = datetime.now().isoformat()
            document_key = item.get('documentKey', document_key)

        if document_key:
            item['documentKey'] = document_key

        if ground_truth_key:
            item['groundTruthKey'] = ground_truth_key
            
        if version:
            item['version'] = version

        if page_range:
            item['pageRange'] = page_range

        # Persist discovery type so the UI can distinguish policy-discovery
        # jobs (whose results live in policy_classes) from regular class
        # discovery (whose results live in classes).
        if discovery_type:
            item['discoveryType'] = discovery_type
            if discovery_type == 'rules':
                item['jobType'] = 'rules'

        if policy_group:
            item['policyGroup'] = policy_group
            if policy_group_mode and policy_group_mode != 'append':
                item['policyGroupMode'] = policy_group_mode
            if superseded_rules:
                item['supersededRules'] = list(superseded_rules)
        
        table.put_item(Item=item)
        logger.info(f"Created discovery job: {job_id}" + (f" (pages {page_range})" if page_range else ""))
        
        send_discovery_message(job_id, document_key, ground_truth_key, version, discovery_type=discovery_type, page_range=page_range, class_name_hint=class_name_hint, policy_group=policy_group,
                               policy_group_mode=policy_group_mode, superseded_rules=superseded_rules)
        
    except Exception as e:
        logger.error(f"Error creating discovery job: {str(e)}")
        # Don't fail the upload if job tracking fails

def send_discovery_message(job_id, document_key, ground_truth_key, version, discovery_type='classes', page_range=None, class_name_hint=None, policy_group=None,
                           policy_group_mode='append', superseded_rules=None):
    """
    Send a message to the discovery processing queue.
    
    Args:
        job_id (str): Unique job identifier
        document_key (str): S3 key for the document file
        ground_truth_key (str): S3 key for the ground truth file
        version (str): Configuration version to use
        discovery_type (str): Type of discovery - "classes" or "rules"
        page_range (str, optional): Page range string (e.g., "1-3") for multi-section discovery
    """
    try:
        queue_url = os.environ.get('DISCOVERY_QUEUE_URL')
        if not queue_url:
            logger.warning("DISCOVERY_QUEUE_URL not configured, skipping message send")
            return
        
        message = {
            'jobId': job_id,
            'documentKey': document_key,
            'groundTruthKey': ground_truth_key,
            'discoveryType': discovery_type,
            'bucket': os.environ.get('DISCOVERY_BUCKET'),
            'version': version,
            'timestamp': datetime.now().isoformat()
        }

        if page_range:
            message['pageRange'] = page_range

        if class_name_hint:
            message['classNameHint'] = class_name_hint

        if policy_group:
            message['policyGroup'] = policy_group
            if policy_group_mode and policy_group_mode != 'append':
                message['policyGroupMode'] = policy_group_mode
            if superseded_rules:
                message['supersededRules'] = list(superseded_rules)
        
        sqs_client.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(message)
        )
        
        logger.info(f"Sent discovery message for job: {job_id}")
        
    except Exception as e:
        logger.error(f"Error sending discovery message: {str(e)}")
        # Don't fail the upload if message sending fails


def _multi_doc_source_buckets():
    """The buckets a multi-document discovery job may read: the three the UI offers.

    Read from the environment on each call rather than folded into ``ALLOWED_BUCKETS``,
    which is the upload allow-list and deliberately excludes the Input and Test Set
    buckets.
    """
    return s3_targets.resolve_allowed_buckets(
        names=(
            "DISCOVERY_BUCKET",
            "SCOPED_SOURCE_INPUT_BUCKET",
            "MULTI_DOC_SOURCE_TEST_SET_BUCKET",
        )
    )


def _target_profile_hook_only_state(version):
    """The hook-only state of the profile discovery would save into.

    The same rule, and the same ``GetItem``-only read, as the active profile's
    check (``hook_only.profile_hook_only_state``): a profile with nothing stored
    of its own follows ``default``, and a missing ``default`` counts as hook-only.
    A failed read answers with the last state read for that profile, or
    ``POLICY_UNCONFIRMED`` when none was, which refuses with "retry". With no
    configuration table there is no profile to read, as for the active profile's
    check, so the answer is ``HOOK_ONLY_OFF``.
    """
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_common.config.hook_only import HOOK_ONLY_OFF, profile_hook_only_state

    try:
        manager = ConfigurationManager()
    except ValueError:  # no configuration table name: no profile to read
        return HOOK_ONLY_OFF
    return profile_hook_only_state(manager, version)


def _refuse_multi_doc_if_hook_only(version):
    """Refuse multi-document discovery for a hook-only profile (HTTP 400).

    Its analysis agent and embeddings call Bedrock directly and cannot go through
    a LambdaHook, so it is refused while the active profile is hook-only, and when
    the profile it would save into is, since that profile's own settings choose the
    models the pipeline calls.

    Raised as a plain ``ValueError``: the dispatcher maps a resolver error to a
    status by its class NAME, and only ``ValueError`` and ``KeyError`` are a 400;
    ``HookOnlyFeatureRefused`` by name would be a generic 500 with the message
    lost. ``HookOnlyPolicyUnconfirmed`` (the state could not be read, and none is
    known) is the exception: it is raised as it is, and the dispatcher maps that
    name to 503, so the caller can tell "retry" from "turned off".
    """
    from idp_common.config.hook_only import (
        HOOK_ONLY_OFF,
        POLICY_UNCONFIRMED,
        REQUIRE_LAMBDA_HOOK_SETTING,
        HookOnlyFeatureRefused,
        HookOnlyPolicyUnconfirmed,
        refuse_if_active_profile_is_hook_only,
    )

    try:
        refuse_if_active_profile_is_hook_only("multi_document_discovery")
    except HookOnlyPolicyUnconfirmed:
        raise
    except HookOnlyFeatureRefused as e:
        raise ValueError(str(e)) from None
    state = _target_profile_hook_only_state(version)
    if state == POLICY_UNCONFIRMED:
        raise HookOnlyPolicyUnconfirmed("multi_document_discovery")
    if state != HOOK_ONLY_OFF:
        logger.info(
            "event=hook_only_feature_refused feature=multi_document_discovery "
            "target=profile"
        )
        raise ValueError(
            f"Multi-document discovery cannot run for configuration profile "
            f"'{version}': it is hook-only ({REQUIRE_LAMBDA_HOOK_SETTING}: true) "
            "and this feature's model calls cannot go through a LambdaHook."
        )


def _refuse_multi_doc_analysis_hook(version):
    """Refuse a job whose profile sets the analysis model to ``LambdaHook`` (HTTP 400).

    The cluster analysis agent has no hook path, so that value would be sent to
    Bedrock as a model id and every cluster analysis would fail (#2778). A save
    that sets it is refused too; this covers a profile stored before that check,
    or written by a path that skips it. When the profile cannot be read the job
    starts as before, because this is not a policy control; no later step
    checks the value, so such a job fails at its cluster analysis as it did
    before this check. The read is a merged read, which may save the profile's
    resolution against ``default`` back, as the pipeline's own read would.
    """
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_common.config.lambda_hook_coverage import multi_doc_analysis_hook_refusal

    try:
        config = ConfigurationManager().get_merged_configuration(version)
    except Exception as e:  # noqa: BLE001 - not a policy check; the job starts as before
        logger.warning(
            f"Could not read profile '{version}' to check its analysis model: "
            f"{type(e).__name__}"
        )
        return
    refusal = multi_doc_analysis_hook_refusal(config)
    if refusal:
        raise ValueError(
            f"Multi-document discovery cannot run for configuration profile "
            f"'{version}': {refusal}"
        )


def handle_start_multi_doc_discovery(event, context):
    """
    Start a multi-document discovery pipeline via Step Functions.

    Creates a tracking entry in DynamoDB and starts the state machine execution.
    Supports two modes:
    - S3 path: directly analyze documents at an S3 location
    - Zip upload: documents were previously uploaded as a zip file
    """
    arguments = event.get('arguments', {})
    s3_bucket = arguments.get('s3Bucket')
    s3_prefix = arguments.get('s3Prefix', '')
    config_version = arguments.get('configVersion')
    zip_file_name = arguments.get('zipFileName')
    zip_file_size = arguments.get('zipFileSize')
    save_mode = arguments.get('saveMode') or 'augment'

    if not config_version:
        raise ValueError("configVersion is required")

    _assert_profile_in_scope(event, config_version)

    # The 'default' config version is read-only — discovery must target a
    # user-created version so the built-in defaults are never overwritten.
    if config_version == 'default':
        raise ValueError(
            "The 'default' configuration version is read-only. Create a new version to save the discovered schema."
        )

    if not s3_bucket and not zip_file_name:
        raise ValueError("Either s3Bucket/s3Prefix or zipFileName is required")

    _assert_may_write_profile(event, config_version)

    # Before anything is cleared, recorded or started (#2611).
    _refuse_multi_doc_if_hook_only(config_version)
    _refuse_multi_doc_analysis_hook(config_version)

    # The pipeline lists and reads whatever bucket it is given, so a bucket outside
    # the ones the multi-document panel offers is refused here, before a job is
    # recorded or an execution started. A zip upload always reads the discovery
    # bucket and names none.
    if s3_bucket and not zip_file_name:
        s3_targets.assert_bucket_allowed(
            s3_bucket, _multi_doc_source_buckets(), logger=logger
        )
        # A prefix job names a folder, never a whole bucket, and in the discovery
        # bucket only a folder of the caller's own uploads.
        _assert_prefix_source_allowed(event, s3_bucket, s3_prefix)

    _assert_source_in_scope(event, s3_bucket, s3_prefix, bool(zip_file_name))

    # A zip start names the key uploadMultiDocDiscoveryZip returned, and that key
    # must be one minted for this caller and this file name. The Prepare step
    # extracts the zip and then deletes it, so a key the caller did not upload
    # would read, and remove, another upload. Checked before the replace-mode
    # clear, so a refused start changes nothing.
    if zip_file_name:
        s3_targets.assert_object_name(zip_file_name, what="zipFileName")
        _assert_own_zip_key(event, s3_prefix, zip_file_name)

    # Replace mode: clear the version's classes before the Step Functions
    # pipeline runs, so the Save step (which merges each discovered class via
    # ClassesDiscovery._merge_and_save_class) rebuilds the list from scratch.
    if save_mode == 'replace':
        _assert_replace_allowed(config_version)
        _clear_version_schema(
            config_version, discovery_type='classes', created_by=_caller_email(event)
        )

    job_id = str(uuid.uuid4())
    bucket = s3_bucket or os.environ.get('DISCOVERY_BUCKET', '')
    is_zip_upload = bool(zip_file_name)
    prefix = s3_prefix

    # For a zip upload the prefix is the zip's key in the discovery bucket, which
    # _assert_own_zip_key has already matched to this caller and this file name.
    if is_zip_upload:
        bucket = os.environ.get('DISCOVERY_BUCKET', '')

    logger.info(
        f"Starting multi-doc discovery job {job_id}: "
        f"bucket={bucket}, prefix={prefix}, "
        f"configVersion={config_version}, isZip={is_zip_upload}"
    )

    # Create tracking entry in DynamoDB
    table_name = os.environ.get('DISCOVERY_TRACKING_TABLE')
    if table_name:
        table = dynamodb.Table(table_name)
        now = datetime.now(timezone.utc)
        item = {
            'jobId': job_id,
            'status': 'QUEUED',
            'jobType': 'multi-document',
            'currentStep': 'Queued',
            'version': config_version,
            'createdAt': now.isoformat(),
            'updatedAt': now.isoformat(),
            'ExpiresAfter': int((now + timedelta(days=7)).timestamp()),
        }
        created_by = _caller_sub(event)
        if created_by:
            item['createdBy'] = created_by
        if s3_bucket:
            item['documentKey'] = f"s3://{bucket}/{prefix}"
        if zip_file_name:
            item['documentKey'] = zip_file_name
        table.put_item(Item=item)

    # Start Step Functions execution
    state_machine_arn = os.environ.get('MULTI_DOC_DISCOVERY_STATE_MACHINE_ARN')
    if not state_machine_arn:
        raise ValueError("MULTI_DOC_DISCOVERY_STATE_MACHINE_ARN not configured")

    sfn_input = {
        'jobId': job_id,
        'bucket': bucket,
        'prefix': prefix,
        'configVersion': config_version,
        'isZipUpload': is_zip_upload,
    }

    execution = sfn_client.start_execution(
        stateMachineArn=state_machine_arn,
        name=f"multi-doc-{job_id[:8]}",
        input=json.dumps(sfn_input),
    )

    logger.info(f"Started Step Functions execution: {execution['executionArn']}")

    return {
        'jobId': job_id,
        'status': 'QUEUED',
        'configVersion': config_version,
        'currentStep': 'Queued',
        'createdAt': datetime.now(timezone.utc).isoformat(),
        'updatedAt': datetime.now(timezone.utc).isoformat(),
    }


MULTI_DOC_UPLOAD_PREFIX = "multi-doc-discovery/uploads/"

# A Cognito ``sub`` is a UUID; anything else is not used to build a key.
_SUB_PATTERN = re.compile(r"[A-Za-z0-9-]{1,128}")
_UPLOAD_ID_PATTERN = r"[0-9a-f-]{36}"

#: The refusal for a zip start whose s3Prefix is not this caller's upload.
ZIP_KEY_REFUSAL = (
    "s3Prefix must be the objectKey uploadMultiDocDiscoveryZip returned to you "
    "for this zipFileName"
)


#: Where uploadDiscoveryDocument puts each caller's documents in the discovery
#: bucket: ``discovery-uploads/<caller sub>/...``.
DISCOVERY_UPLOAD_PREFIX = "discovery-uploads/"

#: The refusal for a discovery-bucket key or prefix outside the caller's own uploads.
#: It names the caller's own upload areas once the caller is known, so the caller
#: can see which prefixes are theirs; it never names anyone else's.
OWN_UPLOAD_REFUSAL = (
    "Unauthorized: {what} must name one of your own discovery uploads"
)

#: The refusal for a multi-document prefix job that names no folder.
EMPTY_PREFIX_REFUSAL = (
    "s3Prefix is required: name the folder to read, not the whole bucket"
)


def discovery_upload_root(caller_sub):
    """The key prefix every single-document discovery upload by ``caller_sub`` sits under."""
    return f"{DISCOVERY_UPLOAD_PREFIX}{caller_sub}/"


def caller_upload_roots(caller_sub):
    """The caller's own upload areas in the discovery bucket.

    Single-document uploads (:func:`discovery_upload_root`) and multi-document zip
    uploads (:func:`multi_doc_zip_key`). Both are keyed by the uploader's verified
    ``sub``, so a key under one of these was issued to that caller and to no one
    else. Each root ends in ``/``, so one ``sub`` never matches as the start of
    another.
    """
    return (
        discovery_upload_root(caller_sub),
        f"{MULTI_DOC_UPLOAD_PREFIX}{caller_sub}/",
    )


def _assert_own_discovery_object(event, bucket, key, *, what, is_prefix=False):
    """Refuse a discovery-bucket key or prefix outside the caller's own uploads.

    The one rule for every operation that reads an upload back by a key the caller
    supplies: the bucket is the discovery bucket, and the key (or, with
    ``is_prefix``, the folder) starts with one of :func:`caller_upload_roots`,
    trailing ``/`` included. It
    holds for every caller, Admin included, as the zip route's key rule does: the
    upload areas say whose a document is, and nothing else in the bucket does.
    A request whose claims carry no usable ``sub`` is refused.
    """
    refusal = ResourceAccessDenied(OWN_UPLOAD_REFUSAL.format(what=what))
    discovery_bucket = os.environ.get("DISCOVERY_BUCKET", "")
    if not discovery_bucket or bucket != discovery_bucket:
        logger.warning(f"Refusing discovery read: {what} is not in the discovery bucket")
        raise refusal
    caller_sub = _verified_upload_sub(event)
    if not isinstance(key, str):
        raise refusal
    canonical = key[:-1] if is_prefix and key.endswith("/") else key
    s3_targets.assert_relative_key(canonical, what=what)
    roots = caller_upload_roots(caller_sub)
    for root in roots:
        # The whole root, trailing "/" included: S3 lists a prefix by string match,
        # so "discovery-uploads/<sub>" would also list a longer sub's uploads.
        if key.startswith(root) and (is_prefix or len(key) > len(root)):
            return
    logger.warning(f"Refusing discovery read: {what} is outside the caller's own uploads")
    raise ResourceAccessDenied(
        OWN_UPLOAD_REFUSAL.format(what=what)
        + " (in the discovery bucket, a key starting with "
        + " or ".join(f"'{root}'" for root in roots)
        + ")"
    )


def _assert_prefix_source_allowed(event, bucket, prefix):
    """Refuse a multi-document prefix job that names no folder, or another user's.

    For every bucket the panel offers, the prefix must name a folder: an empty
    prefix (or one that is only ``/`` or blanks) would read the whole bucket and is
    refused for every caller. In the discovery bucket the folder must also lie in
    the caller's own upload area (:func:`_assert_own_discovery_object`). The Input
    and Test Set buckets are held to the caller's configuration scope by
    :func:`_assert_source_in_scope`, as before.
    """
    if not isinstance(prefix, str) or not prefix.strip().strip("/").strip():
        logger.warning("Refusing multi-document discovery: no source prefix")
        raise ValueError(EMPTY_PREFIX_REFUSAL)
    s3_targets.assert_relative_key(
        prefix[:-1] if prefix.endswith("/") else prefix, what="s3Prefix"
    )
    if bucket == os.environ.get("DISCOVERY_BUCKET", ""):
        _assert_own_discovery_object(event, bucket, prefix, what="s3Prefix", is_prefix=True)


def _sanitized_zip_name(file_name):
    return file_name.replace(' ', '_')


def _verified_upload_sub(event):
    """The caller's verified ``sub`` for a discovery upload key, or a refusal.

    Every upload key is bound to its uploader, so a request whose claims carry no
    usable ``sub`` gets no key, reads no upload back and starts nothing.
    """
    caller_sub = _caller_sub(event)
    if not _SUB_PATTERN.fullmatch(caller_sub):
        logger.warning("Refusing discovery request: the caller has no verified sub")
        raise PermissionError("Unauthorized: your identity could not be verified")
    return caller_sub


def multi_doc_zip_key(caller_sub, file_name, upload_id=None):
    """
    Build the S3 key for one multi-document discovery zip upload.

    ``multi-doc-discovery/uploads/<caller sub>/<upload id>/<file name>``: one key
    per upload, under the uploader's ``sub``, so two uploads with the same file
    name, by the same user or by different users, never share a key.
    uploadMultiDocDiscoveryZip returns the key as ``objectKey`` and
    startMultiDocDiscovery takes it back as ``s3Prefix``
    (see :func:`_assert_own_zip_key`).

    Args:
        caller_sub (str): The uploader's verified Cognito ``sub``.
        file_name (str): Original zip file name from the UI.
        upload_id (str, optional): A UUID; a new one is generated when omitted.

    Returns:
        str: S3 object key under the discovery bucket.
    """
    upload_id = upload_id or str(uuid.uuid4())
    return f"{MULTI_DOC_UPLOAD_PREFIX}{caller_sub}/{upload_id}/{_sanitized_zip_name(file_name)}"


def _assert_own_zip_key(event, s3_prefix, zip_file_name):
    """Refuse a zip start unless ``s3Prefix`` is a key minted for this caller.

    The key must be exactly ``multi_doc_zip_key(<caller sub>, zipFileName, <uuid>)``.
    A start naming only ``zipFileName``, another user's key, or any other key is
    refused for every caller, Admin included: the Prepare step deletes the zip it
    extracts, so the key decides whose upload is consumed.
    """
    caller_sub = _verified_upload_sub(event)
    pattern = (
        re.escape(f"{MULTI_DOC_UPLOAD_PREFIX}{caller_sub}/")
        + _UPLOAD_ID_PATTERN
        + re.escape(f"/{_sanitized_zip_name(zip_file_name)}")
    )
    if not isinstance(s3_prefix, str) or not re.fullmatch(pattern, s3_prefix):
        logger.warning("Refusing multi-document discovery: s3Prefix is not the caller's zip upload")
        raise ValueError(ZIP_KEY_REFUSAL)


def handle_upload_multi_doc_discovery_zip(event, context):
    """
    Generate a presigned PUT URL for uploading a zip file for multi-doc discovery.

    The UI uploads with an HTTP PUT (fetch(url, {method: 'PUT', body: file})),
    so this returns a plain presigned PUT URL — not a presigned POST form.
    The object key is new for every upload and sits under the caller's ``sub``
    (see multi_doc_zip_key); the caller passes it back to startMultiDocDiscovery
    as ``s3Prefix``.

    Args:
        event (dict): Resolver event with arguments fileName, fileSize,
            configVersion.
        context: Lambda context (unused).

    Returns:
        dict: TestSetUploadResponse-shaped dict with testSetId, presignedUrl
            (a plain URL string), and objectKey.
    """
    arguments = event.get('arguments', {})
    file_name = arguments.get('fileName')
    file_size = arguments.get('fileSize', 0)
    config_version = arguments.get('configVersion')

    # A file name, not a path: the key below ends in it, and
    # startMultiDocDiscovery checks the key against the same name.
    s3_targets.assert_object_name(file_name)
    if not file_name.lower().endswith('.zip'):
        raise ValueError("File must be a .zip file")
    if not config_version:
        raise ValueError("configVersion is required")

    _assert_profile_in_scope(event, config_version)
    # The zip is uploaded only to be discovered into this profile, so it is
    # refused here, before the upload, rather than only when discovery starts.
    _assert_may_write_profile(event, config_version)

    bucket = os.environ.get('DISCOVERY_BUCKET', '')
    object_key = multi_doc_zip_key(_verified_upload_sub(event), file_name)
    s3_targets.assert_relative_key(object_key, what="fileName")
    s3_targets.assert_write_target_allowed(
        bucket, object_key, ALLOWED_BUCKETS, logger=logger
    )

    logger.info(
        f"Generating presigned PUT URL for multi-doc zip: "
        f"bucket={bucket}, key={object_key}, size={file_size}"
    )

    # Presigned PUT URL to match the UI's fetch(..., {method: 'PUT'}) upload.
    # ContentType must match the Content-Type header the UI sends so the
    # request signature validates.
    presigned_url = s3_client.generate_presigned_url(
        ClientMethod='put_object',
        Params={
            'Bucket': bucket,
            'Key': object_key,
            'ContentType': 'application/zip',
        },
        ExpiresIn=900,  # 15 minutes
    )

    return {
        'testSetId': object_key,  # Reuses TestSetUploadResponse type
        'presignedUrl': presigned_url,
        'objectKey': object_key,
    }


