#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deploy one release of the Terraform module, seed it, upgrade it in place to
another release, prove nothing was lost, and tear it down.

WHAT IT PROVES
--------------
This is the Terraform counterpart of the CloudFormation in-place upgrade test
(``.claude/skills/test-upgrade/SKILL.md``, release-validation tier E), and it answers the
one question a fresh deploy cannot: a customer who already runs release X and
points the module at release Y keeps their documents, configuration, users and
passwords, and the deployment still processes a document afterwards.

``terraform/translator/tests/test_upgrade_safety.py`` already checks the mechanisms
that make that work -- ``moved`` blocks for every renamed or relocated address, the
stateful address list, and the create-only properties a custom resource feeds -- but
it checks them against the translation, offline. Only a live run can show that the
plan Terraform actually produces against a deployed release replaces nothing, that
the buckets, tables, user pool and key come through the apply with the same physical
identities, and that the data in them is still there.

A refusal counts as a failure. ``idp-cli deploy --terraform`` refuses a plan that
would delete or replace a resource holding data or one CloudFormation retains, and
this run never passes ``--terraform-allow-replace-stateful``: if the upgrade is
refused, the phase fails and names the addresses, because that is exactly what a
customer would hit.

WHAT IT DOES NOT COVER
----------------------
* Upgrading a deployment made by the separate ``awslabs/genai-idp-terraform``
  repository: that is a migration, not an upgrade
  (``scripts/sdlc/terraform_migration_test.py``).
* The headless and GovCloud module variants. Both URLs may name a variant and the
  run records which, but the seeding and verification here assume the standard
  module's web API and Cognito pool, so a headless pair is refused.
* Skipping more than one release, a deployment older than this run, a hand-written
  root configuration, and a remote state backend. The deployment is the one
  ``idp-cli deploy --terraform`` writes, with its state in the work directory.
* The web UI, the knowledge base re-sync and the alerts subscription. An SRP
  sign-in proves the password; the UI is the UX tests' subject.

SAFETY
------
One deployment, one name. Everything the teardown deletes is either named in this
run's own Terraform state (recorded before the destroy) or starts with this run's
exact name prefix (``owned_prefixes``; never a substring, never case-folded).
Preflight runs the inventory the sweep and the leftover check use and refuses to
start when it finds anything, so the sweep cannot reach a deployment this run did
not create. No teardown runs unless this invocation's preflight passed (the name is
usable, the same as the work directory's run, unclaimed, right account) and the run
created something; ``--teardown-only`` checks the same. Passwords live only in
``<work-dir>/secrets.json``; every file the run writes, Terraform's state included,
is owner-only (umask 077).

USAGE
-----
    make stacktest-terraform-upgrade STACK_NAME=tfup1 \\
        ADMIN_EMAIL=you@example.com \\
        FROM_MODULE_URL=https://.../idp-terraform-<old>.zip \\
        TO_MODULE_URL=https://.../idp-terraform-<new>.zip

    python3 scripts/sdlc/terraform_upgrade_test.py --stack-name tfup1 \\
        --admin-email you@example.com \\
        --from-module-url <zip url> --to-module-url <zip url> \\
        --work-dir ~/scratch/tfup1 [--stop-after seed] [--resume] [--keep]

Budget about two and a half hours: the first apply is roughly half an hour, the
seed documents a few minutes each, the upgrade apply between ten minutes and half
an hour depending on how much the release changed, and the destroy about twenty
minutes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import terraform_migration_test as tmt  # noqa: E402

PhaseFailed = tmt.PhaseFailed

#: The configuration that switches Review Routing off in a profile, the file the
#: integration test and the GovCloud transform test upload
#: (``codebuild_deployment.REVIEW_ROUTING_OFF_CONFIG``). It sets ``hitl.enabled``
#: and nothing else, so no model id in it needs a regional swap.
REVIEW_ROUTING_OFF_CONFIG = HERE / "config" / "review-routing-off.yaml"

#: Where the module's resources sit in the root configuration ``idp-cli`` writes.
#: Spelled here rather than imported: ``idp_sdk._core`` is off limits outside the
#: SDK (ruff TID251), and this test reads the module's own files the way a customer
#: following docs/terraform.md would.
MODULE_PREFIX = "module.idp."
MANIFEST_NAME = "idp-terraform.json"

PHASES = (
    "preflight",
    "deploy-from",
    "seed",
    "snapshot-before",
    "upgrade",
    "replan",
    "verify",
    "destroy",
    "sweep",
    "leftover-check",
)

#: Phases after which the deployment's own resources are gone.
TEARDOWN_PHASES = ("destroy", "sweep", "leftover-check")

# There is deliberately no "resumed run may not continue past a failed phase" gate
# here, unlike the migration test's: every phase after ``verify`` is a teardown
# phase, and tearing down after a failed verification is the wanted behaviour, so
# such a gate could never fire. A control that cannot fire reads as protection that
# is not there.

#: The resource kinds whose physical identity an upgrade must preserve: the ones
#: that hold data. ``physical_names`` also reports roles and log groups, and those
#: are deliberately left out -- a release may rename either, and CloudFormation
#: replaces them on an update too, so a changed name there is not a data loss.
IDENTITY_KINDS = ("buckets", "tables", "user_pools", "kms_keys", "bda_projects")

#: Buckets whose objects are S3 server access logs rather than anything the
#: deployment stores. They are left out of the before/after snapshot for a timing
#: reason, not a trust one: S3 delivers access logs on its own schedule, minutes to
#: hours after the requests, so an object can land during the settle loop (which
#: waits for two identical snapshots) or between the two snapshots, and neither is
#: the upgrade's doing. The identity check still covers them -- a replaced logging
#: bucket is reported like any other -- and their contents are not customer data.
ACCESS_LOG_BUCKET_RESOURCES = ("logging_bucket",)

#: How the Terraform resource name of a table maps to the kind
#: ``tmt.compare_items`` knows, so a row an upgrade is meant to rewrite is not
#: reported as lost data.
TABLE_KINDS = {
    "configuration_table": "configuration",
    "tracking_table": "tracking_table",
}

#: The profile the seed edits and verify reads back. It is a profile of the test's
#: own rather than ``default``, because an upgrade re-saves ``default`` from the
#: release's shipped configuration by design (docs/configuration-profiles.md,
#: "Stack Upgrades and Profile Independence"): an edit saved there is kept as a
#: revision in its history, not as what the profile runs. A profile a user created
#: keeps every setting it holds through an upgrade, which is the promise to test.
EDITED_PROFILE = "tfup-edited"


@dataclass(frozen=True)
class UpgradeRewrite:
    """One kind of object an upgrade rewrites in a bucket by design.

    ``role`` is the bucket's resource name in the module, so the same rule covers
    the root module's bridge bucket and each nested module's. ``kind`` is the
    finding it accounts for: ``changed`` (same key, new ETag or size),
    ``reencrypted`` (same key and size, new ETag: the same bytes copied in place
    under another key; accounted for only when the upgrade also added an object
    :data:`WEB_UI_REENCRYPTION_MARKER` matches, which the build writes after a pass
    that re-encrypted every asset, so an asset changed in place by anything else,
    or resized, is still reported),
    ``reuploaded`` (same key and size, new ETag: the web UI deployment wrote the
    same content-hashed file again; accounted for only when the upgrade also
    rewrote :data:`WEB_UI_DEPLOYMENT_RECORD`, which that deployment writes on every
    run, so a resized asset, or one changed while the deployment did not run, is
    still reported), ``deployed`` (same key, new ETag or size: a file the web UI
    deployment writes on every run; accounted for only under the same condition,
    the deployment's record having been rewritten), or ``replaced``
    (the key is gone and a new key matching the same pattern was added, which is
    how a content-addressed object moves).

    ``physical_id``, when set, narrows a ``changed`` rule for a bridge record: the
    change is accounted for only when the physical id the record held before the
    upgrade and the one it holds after both match it (:meth:`Run.changed_record_ids`
    reads them), so the same record holding any other id is still reported."""

    name: str
    role: str
    kind: str
    pattern: "re.Pattern[str]"
    reason: str
    physical_id: Optional["re.Pattern[str]"] = None


#: The object the web UI deployment writes once every earlier asset is under the
#: deployment's key: ``assets/.encrypted-`` and the first 16 hexadecimal characters
#: of the SHA-256 of the key ARN (``marker_key`` in
#: ``src/lambda/webui_deployer/index.py``, which names it from a hash so the public
#: assets/ path does not disclose the key; the UI CodeBuild build of earlier
#: releases wrote the same marker). Its
#: appearance during the upgrade is what shows the pass ran.
WEB_UI_REENCRYPTION_MARKER = re.compile(r"assets/\.encrypted-[0-9a-f]{16}")

#: The web UI deployment's own record of the files it wrote
#: (``RECORD_KEY`` in ``src/lambda/webui_deployer/index.py``). The
#: ``Custom::IdpWebUIDeployment`` handler rewrites it on every Create and Update,
#: so its change during the upgrade is what shows that the deployment ran.
WEB_UI_DEPLOYMENT_RECORD = ".idp-webui-manifest.json"

#: A content-hashed file of the web UI build: ``assets/<name>-<8 characters>.<ext>``
#: (``HASHED_ASSET`` in ``src/lambda/webui_deployer/index.py``, the hashed files
#: under ``assets/``, one of the two sets it writes as immutable). The name changes
#: with the content, so the same key holding a file of another size is not the
#: same file.
WEB_UI_HASHED_ASSET = re.compile(r"assets/[^/]+-[A-Za-z0-9_-]{8}\.[A-Za-z0-9]+")

#: A file of the Monaco editor the web UI build copies in under its npm version:
#: ``monaco/<x.y.z>/...`` (``VERSIONED_EDITOR_ASSET`` in
#: ``src/lambda/webui_deployer/index.py``, the other set it writes as immutable).
#: A published npm version never changes its contents and another version is
#: another path, so the same key holding a file of another size is not the same
#: file either.
WEB_UI_VERSIONED_EDITOR_FILE = re.compile(
    r"monaco/\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?/[^/]+(?:/[^/]+)*"
)

#: The third-party notice the web UI build writes beside ``index.html``
#: (``UI_NOTICE_FILE`` in ``lib/idp_sdk/idp_sdk/_core/webui_bundle.py``). It is
#: build output under a fixed name outside ``src/ui/public``, so
#: :data:`WEB_UI_STATIC_FILES` does not name it.
WEB_UI_NOTICE_FILE = "THIRD-PARTY-LICENSES.txt"

#: The physical id ``ImageBootstrap`` reports: ``images-`` and 16 hexadecimal
#: characters of the SHA-256 of the release's image digests (``generation_id`` in
#: ``lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py``).
IMAGE_GENERATION_ID = re.compile(r"images-[0-9a-f]{16}")

#: The files the web UI bundle carries verbatim from ``src/ui/public`` at the top of
#: the bucket under fixed names, apart from the entry page, which has its own rule.
#: Read from the source tree, so a file added there is covered without an edit.
WEB_UI_STATIC_FILES = frozenset(
    str(path.relative_to(REPO_ROOT / "src" / "ui" / "public"))
    for path in (REPO_ROOT / "src" / "ui" / "public").rglob("*")
    if path.is_file() and path.name != "index.html"
)

#: Custom resources whose physical id is the id of the run they start, so an
#: upgrade that runs them again records a new one, and whose old physical
#: resource is nothing that persists: a file copy or a settings write.
#: ``CodeBuildRun`` and ``DockerBuildRun`` are not here: up to 0.6.18 they
#: reported the random id crhelper generates, which
#: :func:`defaulted_physical_id_keys` accounts for, and 0.7.0 declares neither
#: (its images are built when it is published). Each is listed by its
#: logical id before and after 0.7.0 renamed it (``G2``): an upgrade from an earlier
#: release forgets the old record, which then stays as it was, and creates the new
#: one, which is an added object and not judged; an upgrade from 0.7.0 on rewrites
#: the ``G2`` record.
BRIDGE_PER_RUN_PHYSICAL_IDS = frozenset(
    (
        "CopyConfigurationFiles",
        "CopySampleFiles",
        "UpdateSettingsValues",
        "CopyConfigurationFilesG2",
        "CopySampleFilesG2",
        "UpdateSettingsValuesG2",
    )
)


#: What an upgrade is expected to rewrite, one entry per kind of object. Everything
#: else in every snapshotted bucket must come through unchanged; in particular the
#: configuration bucket's ``config_revisions/`` (the stored revision bodies, a
#: user's saved edits among them) has no entry, so a changed or missing revision is
#: still reported.
UPGRADE_REWRITES = (
    UpgradeRewrite(
        "bridge-custom-resource-record",
        "cfn_bridge",
        "changed",
        re.compile(
            r"state/[^/]+/(?:"
            + "|".join(sorted(BRIDGE_PER_RUN_PHYSICAL_IDS))
            + r")\.json"
        ),
        "the bridge keeps each custom resource's physical id at "
        "state/<stack>/<LogicalId>.json (terraform/bridge/index.py), so the record "
        "changes only when the id does, and for an Update the bridge then deletes "
        "the old physical resource. Only the custom resources in "
        "BRIDGE_PER_RUN_PHYSICAL_IDS are covered: each returns a new id per run "
        "and owns nothing that persists. A record whose old id was a Lambda log "
        "stream name or a crhelper-generated id is accounted for by "
        "defaulted_physical_id_keys instead. Any other record that changed is "
        "reported",
    ),
    UpgradeRewrite(
        "bridge-image-bootstrap-generation",
        "cfn_bridge",
        "changed",
        re.compile(r"state/[^/]+/ImageBootstrap\.json"),
        "ImageBootstrap's physical id is a generation id computed from the set of "
        "image digests alone (generation_id in "
        "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py), so a release with "
        "new images reports a new id and the bridge rewrites the record; the "
        "Delete the bridge then sends for the old id is a no-op in every mode and "
        "stack status, and whether the functions run on the delivered images is "
        "what verify's new-document check measures. Accounted for only when the "
        "id before and "
        "after both have the generation-id shape",
        physical_id=IMAGE_GENERATION_ID,
    ),
    UpgradeRewrite(
        "bridge-resource-directory",
        "cfn_bridge",
        "changed",
        re.compile(r"terraform/cfn-resource-directory\.json"),
        "the directory of the label stack's resources, which the module rewrites "
        "on every apply that changes one of them",
    ),
    UpgradeRewrite(
        "bridge-label-template",
        "cfn_bridge",
        "replaced",
        re.compile(r"terraform/label-template-[0-9a-f]{32}\.json"),
        "the label stack's template, stored under its content hash: a release "
        "that changes the template uploads a new key and removes the old one",
    ),
    UpgradeRewrite(
        "config-library-copy",
        "configuration_bucket",
        "changed",
        re.compile(r"config_library/.+"),
        "CopyConfigurationFilesG2 copies the release's configuration library over "
        "the previous release's copy",
    ),
    UpgradeRewrite(
        "sample-documents-copy",
        "configuration_bucket",
        "changed",
        re.compile(r"samples/.+"),
        "CopySampleFilesG2 copies the release's sample documents over the previous "
        "release's copy",
    ),
    UpgradeRewrite(
        "web-ui-asset-reencrypted",
        "web_ui_bucket",
        "reencrypted",
        re.compile(r"assets/(?!\.encrypted-[0-9a-f]{16}$).+"),
        "the web UI deployment copies each earlier build's asset in place under "
        "the deployment's KMS key, once per key (reencrypt in "
        "src/lambda/webui_deployer/index.py, as the UI CodeBuild build of earlier "
        "releases did), which gives it a new ETag and the same "
        "size; a deployment of a release that wrote its assets under another key "
        "has every asset copied on its first build after the upgrade. Accounted "
        "for only when that build's marker was added during the upgrade",
    ),
    UpgradeRewrite(
        "web-ui-hashed-asset-reuploaded",
        "web_ui_bucket",
        "reuploaded",
        WEB_UI_HASHED_ASSET,
        "the web UI deployment (src/lambda/webui_deployer/index.py) uploads every "
        "file of the release's bundle on each Create and Update, and an object "
        "stored under SSE-KMS gets a new ETag on every upload even when its bytes "
        "are the same, so a content-hashed asset both releases ship is written "
        "again under the same name. Accounted for only when the size is unchanged "
        "and the deployment's record was rewritten during the upgrade",
    ),
    UpgradeRewrite(
        "web-ui-editor-file-reuploaded",
        "web_ui_bucket",
        "reuploaded",
        WEB_UI_VERSIONED_EDITOR_FILE,
        "the web UI deployment uploads the Monaco editor's files under "
        "monaco/<npm version>/ with the rest of the bundle on each Create and "
        "Update, so a release that ships the same editor version as the one "
        "before writes each file again under the same name and SSE-KMS gives it a "
        "new ETag. Accounted for only when the size is unchanged and the "
        "deployment's record was rewritten during the upgrade",
    ),
    UpgradeRewrite(
        "web-ui-deployment-record",
        "web_ui_bucket",
        "changed",
        re.compile(re.escape(WEB_UI_DEPLOYMENT_RECORD)),
        "the web UI deployment rewrites its record of the files it wrote, this "
        "deployment's list and the previous one's, on every Create and Update",
    ),
    UpgradeRewrite(
        "web-ui-bundle-manifest",
        "web_ui_bucket",
        "deployed",
        re.compile(r"webui-manifest\.json"),
        "the web UI deployment writes the release bundle's own file list beside "
        "index.html, so a release with another bundle has another list",
    ),
    UpgradeRewrite(
        "web-ui-runtime-config",
        "web_ui_bucket",
        "deployed",
        re.compile(r"runtime-config\.json"),
        "the web UI deployment writes runtime-config.json from its RuntimeConfig "
        "property on every Create and Update; it holds stack values the UI reads, "
        "not user data",
    ),
    UpgradeRewrite(
        "web-ui-notice-file",
        "web_ui_bucket",
        "deployed",
        re.compile(re.escape(WEB_UI_NOTICE_FILE)),
        "the web UI build writes its third-party notice beside index.html and the "
        "deployment uploads it with the bundle on every Create and Update; it "
        "changes whenever the UI's npm dependencies do",
    ),
    UpgradeRewrite(
        "web-ui-entry-page",
        "web_ui_bucket",
        "changed",
        re.compile(r"index\.html"),
        "the web UI build rewrites its entry page to load the release's assets, "
        "which are added beside the old ones under content-hashed names",
    ),
    UpgradeRewrite(
        "web-ui-static-file",
        "web_ui_bucket",
        "changed",
        re.compile(
            "|".join(re.escape(name) for name in sorted(WEB_UI_STATIC_FILES)) or r"(?!)"
        ),
        "every web UI deployment uploads the whole bundle (and an earlier "
        "release's UI build uploaded its whole output), so the files src/ui/public "
        "copies verbatim under fixed names are written again, and an object stored "
        "under SSE-KMS gets a new ETag on every upload even when its bytes are the "
        "same; they are build output, like the entry page, not user data",
    ),
)


#: A bridge record: ``state/<stack>/<LogicalId>.json`` holding the physical id.
BRIDGE_RECORD = re.compile(r"state/[^/]+/[^/]+\.json")

#: The name of a Lambda invocation's log stream: ``YYYY/MM/DD/[<version>]<32 hex>``,
#: with the function's name before the bracket when the function logs to a group
#: of its own choosing. ``cfnresponse`` sends it as the physical id when the
#: handler chooses none, and it changes with every new execution environment.
LAMBDA_LOG_STREAM_NAME = re.compile(
    r"\d{4}/\d{2}/\d{2}/[^\s\[\]/]*\[(?:\$LATEST|\d+)\][0-9a-f]{32}"
)

#: The id crhelper generates when a handler reports none, or reports ``True``:
#: ``<stack name>_<logical id>_<8 characters of A-Z0-9>``. Releases up to 0.6.18
#: reported it for ``Custom::CodeBuildRun`` and ``Custom::DockerBuild`` on every
#: run; 0.7.0 declares neither. Matched against the record's own stack and logical id, so a chosen id
#: that happens to contain underscores is not mistaken for one.
CRHELPER_GENERATED_SUFFIX = re.compile(r"_[A-Z0-9]{8}")

#: The rule name :func:`compare_bucket` reports a record under when the record's
#: id before the upgrade was one the handler did not choose.
DEFAULTED_PHYSICAL_ID_RULE = "bridge-defaulted-physical-id"


def crhelper_generated_id(key: str, physical_id: str) -> bool:
    """Whether ``physical_id`` is the id crhelper generates for the resource
    whose bridge record is ``key`` (``state/<stack>/<LogicalId>.json``)."""
    parts = key.split("/")
    if len(parts) != 3 or parts[0] != "state" or not parts[2].endswith(".json"):
        return False
    prefix = f"{parts[1]}_{parts[2][: -len('.json')]}"
    return physical_id.startswith(prefix) and bool(
        CRHELPER_GENERATED_SUFFIX.fullmatch(physical_id[len(prefix) :])
    )


def defaulted_physical_id_keys(
    before_ids: Dict[str, Any], after_ids: Dict[str, Any]
) -> List[str]:
    """The bridge records whose only change is a per-run physical id.

    ``before_ids`` and ``after_ids`` map a record's key to the physical id it
    held (:meth:`Run.bridge_record_ids`). A record qualifies when its id before
    the upgrade was a Lambda log stream name, or the random id crhelper
    generates (:func:`crhelper_generated_id`), which means its handler never
    chose one: such an id names no resource, so the Delete the bridge sends for
    it after the Update cannot be pointed at anything by it, and what that
    Delete did to the deployment's data is in the rest of the snapshot. Derived
    from the records rather than listed by name, so a handler that reports a
    stable id (every packaged custom resource, since the vendored
    ``cfnresponse`` defaults to one) is held to it: its record changing is still reported."""
    keys = []
    for key, before in sorted(before_ids.items()):
        after = after_ids.get(key)
        if (
            isinstance(before, str)
            and isinstance(after, str)
            and before != after
            and (
                LAMBDA_LOG_STREAM_NAME.fullmatch(before)
                or crhelper_generated_id(key, before)
            )
        ):
            keys.append(key)
    return keys


def upgrade_rewrite(
    role: str,
    key: str,
    kind: str,
    added: Sequence[str],
    same_size: bool = False,
    reuploaded: bool = False,
    ids: Optional[Sequence[Any]] = None,
    deployed: bool = False,
) -> Optional[UpgradeRewrite]:
    """The rule that accounts for ``key``'s ``kind`` of change in a bucket of
    ``role``, or None. A missing key is accounted for only by a ``replaced`` rule
    and only when a key matching the same pattern was added; :func:`compare_bucket`
    spends each added key on one missing key. A ``reencrypted`` rule accounts for a
    change only when the object's size is unchanged (``same_size``), and a
    ``reuploaded`` rule only when its size is unchanged and the web UI deployment
    ran (``reuploaded``), and a ``deployed`` rule only when the deployment ran
    (``deployed``). A rule with a ``physical_id`` accounts for a change only
    when ``ids``, the record's physical id before and after, both match it."""
    for rule in UPGRADE_REWRITES:
        if rule.role != role or not rule.pattern.fullmatch(key):
            continue
        if rule.physical_id is not None and not (
            ids is not None
            and len(ids) == 2
            and all(isinstance(i, str) and rule.physical_id.fullmatch(i) for i in ids)
        ):
            continue
        if kind == "changed" and rule.kind == "changed":
            return rule
        if kind == "changed" and rule.kind == "reencrypted" and same_size:
            return rule
        if kind == "changed" and rule.kind == "reuploaded" and reuploaded:
            return rule
        if kind == "changed" and rule.kind == "deployed" and deployed:
            return rule
        if (
            kind == "missing"
            and rule.kind == "replaced"
            and any(rule.pattern.fullmatch(k) for k in added)
        ):
            return rule
    return None


def compare_bucket(
    role: str,
    before: Dict[str, Dict[str, Any]],
    after: Dict[str, Dict[str, Any]],
    defaulted_ids: Sequence[str] = (),
    record_ids: Optional[Dict[str, Sequence[Any]]] = None,
) -> Dict[str, Any]:
    """``tmt.compare_objects``, with each change :data:`UPGRADE_REWRITES` accounts
    for moved out of ``missing``/``changed`` into ``expectedRewrites`` under the
    rule's name, so the report still shows it. ``defaulted_ids`` are the bridge
    records :func:`defaulted_physical_id_keys` found, accounted for in a bridge
    bucket only. ``record_ids`` maps a changed bridge record to the physical id
    it held before and after (:meth:`Run.changed_record_ids`), which a rule with a
    ``physical_id`` reads; a record missing from it is not accounted for by one."""
    cmp = tmt.compare_objects(before, after)
    added = [k for k in after if k not in before]
    reencrypted = any(WEB_UI_REENCRYPTION_MARKER.fullmatch(k) for k in added)
    redeployed = (
        WEB_UI_DEPLOYMENT_RECORD in after
        and before.get(WEB_UI_DEPLOYMENT_RECORD) != after[WEB_UI_DEPLOYMENT_RECORD]
    )
    expected = []
    for kind in ("missing", "changed"):
        unexplained = []
        for key in cmp[kind]:
            size_before = before[key].get("size")
            unchanged_size = kind == "changed" and size_before == after[key].get("size")
            same_size = reencrypted and unchanged_size
            rule = upgrade_rewrite(
                role,
                key,
                kind,
                added,
                same_size,
                reuploaded=redeployed and unchanged_size,
                ids=(record_ids or {}).get(key),
                deployed=redeployed,
            )
            if rule and kind == "missing":
                added.remove(next(k for k in added if rule.pattern.fullmatch(k)))
            if rule:
                expected.append({"key": key, "kind": kind, "rule": rule.name})
            elif kind == "changed" and role == "cfn_bridge" and key in defaulted_ids:
                expected.append(
                    {"key": key, "kind": kind, "rule": DEFAULTED_PHYSICAL_ID_RULE}
                )
            else:
                unexplained.append(key)
        cmp[kind] = unexplained
    cmp["expectedRewrites"] = expected
    return cmp


def retired_bridge_buckets(
    buckets: Sequence[str],
    roles: Dict[str, str],
    modules: Dict[str, str],
    state: Dict[str, Any],
) -> List[str]:
    """The snapshotted custom-resource bridge buckets the upgraded state no longer
    holds. A nested module keeps a bridge only while it has a custom resource, so
    a release that removes a module's last one (the multi-document stack's image
    build, on the image release) removes that module's bridge and its bucket,
    which holds nothing but the bridge's records of those custom resources. Any
    other bucket that is gone is still a finding, the root module's bridge
    bucket included: ``modules`` (recorded before the upgrade) must place the
    bucket in a nested module that has no bridge bucket after the upgrade, so a
    replaced bridge bucket is reported."""
    present = set(bucket_roles(state))
    after_roles = bucket_roles(state)
    bridged = {
        module
        for bucket, module in bucket_modules(state).items()
        if after_roles.get(bucket) == "cfn_bridge"
    }
    return [
        b
        for b in buckets
        if roles.get(b) == "cfn_bridge"
        and b not in present
        and modules.get(b, MODULE_PREFIX.rstrip(".")).count("module.") > 1
        and modules[b] not in bridged
    ]


def buckets_to_read_after(
    buckets: Sequence[str], retired: Sequence[str], state: Dict[str, Any]
) -> List[str]:
    """The snapshotted buckets to read again after the upgrade: every one the
    upgraded state still holds, less the retired bridge buckets. A bucket the
    upgrade deleted is not read (its listing would fail with NoSuchBucket and end
    the verify before it reported anything); it is reported by the identity check
    and, its objects missing, by the data comparison."""
    present = set(bucket_roles(state))
    return [b for b in buckets if b not in set(retired) and b in present]


def bucket_modules(state: Dict[str, Any]) -> Dict[str, str]:
    """Physical bucket name -> the module path that holds it."""
    out = {}
    for inst in tmt.state_instances(state):
        if inst["type"] not in ("aws_s3_bucket", "awscc_s3_bucket"):
            continue
        name = inst["attributes"].get("bucket") or inst["attributes"].get("bucket_name")
        if name:
            out[name] = inst.get("module") or ""
    return out


def bucket_roles(state: Dict[str, Any]) -> Dict[str, str]:
    """Physical bucket name -> the bucket's resource name in the module."""
    roles = {}
    for inst in tmt.state_instances(state):
        if inst["type"] not in ("aws_s3_bucket", "awscc_s3_bucket"):
            continue
        name = inst["attributes"].get("bucket") or inst["attributes"].get("bucket_name")
        if name:
            roles[name] = inst["name"]
    return roles


#: The attributes of a ``Config#<profile>`` row a stack deployment's save writes:
#: the stored configuration, its timestamp, the two revision counters, and
#: ``RequireLambdaHook``, which every write of a ``Config`` row copies from the
#: configuration (``ConfigurationManager``'s write path, ``requires_lambda_hook``),
#: so a row saved before that attribute existed gains it on its next save. Being
#: derived from the stored configuration, its value on a custom profile is bounded
#: by ``keeps_every_setting`` on that configuration, not by this set.
STACK_SAVE_ATTRIBUTES = frozenset(
    (
        "_compressed_config",
        "UpdatedAt",
        "LatestRevision",
        "PublishedRevision",
        "RequireLambdaHook",
    )
)
#: The attributes of a ``ConfigRevIndex#<profile>`` row a new revision writes.
REVISION_INDEX_ATTRIBUTES = frozenset(("Revisions", "IndexSeq", "UpdatedAt"))
#: Who records the revisions an upgrade adds: the stack deployment for ``default``
#: and the stack-managed profiles, and ``system`` for a custom profile that had
#: settings filled in from ``default`` (docs/configuration-profiles.md, "Settings
#: filled in from default are recorded as a revision").
UPGRADE_REVISION_AUTHORS = frozenset(("stack-deployment", "system"))


def _changed_attributes(before: Dict[str, Any], after: Dict[str, Any]) -> set:
    return {a for a in set(before) | set(after) if before.get(a) != after.get(a)}


def _stored_config(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The configuration a snapshotted ``Config#`` row stores, or None when it is
    not in the compressed form the snapshot can read."""
    import base64
    import gzip

    blob = (row.get("_compressed_config") or {}).get("B") or {}
    try:
        value = json.loads(gzip.decompress(base64.b64decode(blob["base64"])))
    except (KeyError, TypeError, ValueError, OSError):
        return None
    return value if isinstance(value, dict) else None


def keeps_every_setting(before: Any, after: Any, top: bool = True) -> bool:
    """True when every setting ``before`` holds is in ``after`` with the same
    value; settings ``after`` adds are allowed. ``config_format_version`` at the
    top is left out, since a release that moves the format stamps it."""
    if isinstance(before, dict):
        if not isinstance(after, dict):
            return False
        return all(
            k in after and keeps_every_setting(v, after[k], top=False)
            for k, v in before.items()
            if not (top and k == "config_format_version")
        )
    return before == after


def _same_format(
    old: Dict[str, Any], new: Dict[str, Any]
) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """``old`` and ``new`` in one configuration format. When the upgrade moved the
    format, a migration relocates settings, so both are brought to the current
    format with ``idp_common``'s own ``migrate_config`` before they are compared.
    None when that cannot be done, which the caller reads as a change it cannot
    account for."""
    if old.get("config_format_version") == new.get("config_format_version"):
        return old, new
    try:
        from idp_common.config.migrations import migrate_config
    except ImportError:
        return None
    try:
        return migrate_config(old), migrate_config(new)
    except Exception:  # noqa: BLE001 - an unreadable body is an unexplained change
        return None


def _only_stored_hash_refreshed(old: Sequence[Any], new: Sequence[Any]) -> bool:
    """Whether the revisions ``old`` listed are unchanged in ``new``, apart from at
    most one whose only difference is its ``storedHash``.

    A stack deployment's save re-records the published revision's ``storedHash``
    under the release's code, so a pinned read of that revision can still be
    served from the head once its body expires (``_refresh_published_stored_hash``
    in ``idp_common.config.configuration_manager``). Only one revision of a profile
    is published, so a second rewritten entry, or any other attribute changed, is
    still reported."""
    refreshed = 0
    for was, now in zip(old, new):
        if was == now:
            continue
        was_m, now_m = (was.get("M") or {}), (now.get("M") or {})
        if _changed_attributes(was_m, now_m) != {"storedHash"}:
            return False
        if not ((now_m.get("storedHash") or {}).get("S")):
            return False
        refreshed += 1
    return refreshed <= 1


def upgrade_item_change(
    table_kind: str,
    before: Dict[str, Any],
    after: Dict[str, Any],
    restored: Sequence[str] = (),
) -> bool:
    """Whether a configuration-table row's change is one an upgrade makes by
    design, on top of what ``tmt.allowed_item_change`` already accepts.

    * ``Config#default``: re-saved from the release's shipped configuration on
      every stack update, as a new revision when what it runs changes
      (docs/configuration-profiles.md, "Stack Upgrades and Profile Independence").
    * A stack-managed ``Config#<profile>`` (``Managed`` true before and after):
      overwritten with the release's version ("Managed vs Custom Profiles").
    * Any other ``Config#<profile>``: may gain settings filled in from
      ``default``, and must keep every setting it held.
    * ``ConfigRevIndex#<profile>``: may gain revisions, recorded by the stack
      deployment or by ``system``; every revision it listed stays as it was,
      except that the published one may have its ``storedHash`` re-recorded.

    In each case only the attributes such a save writes may differ."""
    if tmt.allowed_item_change(table_kind, before, after, restored):
        return True
    if table_kind != "configuration":
        return False
    key = (before.get("Configuration") or {}).get("S", "")
    changed = _changed_attributes(before, after)
    if key.startswith("Config#"):
        if not changed <= STACK_SAVE_ATTRIBUTES:
            return False
        if key == "Config#default":
            return True
        managed = before.get("Managed") == {"BOOL": True}
        if managed and after.get("Managed") == {"BOOL": True}:
            return True
        old, new = _stored_config(before), _stored_config(after)
        pair = _same_format(old, new) if old is not None and new is not None else None
        return pair is not None and keeps_every_setting(*pair)
    if key.startswith("ConfigRevIndex#"):
        if not changed <= REVISION_INDEX_ATTRIBUTES:
            return False
        old = (before.get("Revisions") or {}).get("L") or []
        new = (after.get("Revisions") or {}).get("L") or []
        if len(new) < len(old) or not _only_stored_hash_refreshed(old, new[: len(old)]):
            return False
        return all(
            ((r.get("M") or {}).get("createdBy") or {}).get("S")
            in UPGRADE_REVISION_AUTHORS
            for r in new[len(old) :]
        )
    return False


_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")
#: ``idp-terraform-0.6.15.zip`` and ``idp-terraform-headless-0.6.15.zip``.
_MODULE_URL_RE = re.compile(
    r"idp-terraform-(?:(?P<variant>headless|govcloud)-)?(?P<version>[^/]+?)\.zip$"
)
#: A plan's summary line. It leads with ``N to import, `` when the plan imports
#: (every upgrade that adopts awscc resources does) and ends with ``, N to forget``
#: when it forgets (every upgrade through a ``removed`` block does), under both
#: Terraform and OpenTofu.
_PLAN_LINE_RE = re.compile(
    r"^Plan: (?:(?P<import>\d+) to import, )?(?P<add>\d+) to add, "
    r"(?P<change>\d+) to change, (?P<destroy>\d+) to destroy"
    r"(?:, (?P<forget>\d+) to forget)?",
    re.MULTILINE,
)
_REFUSED_RE = re.compile(r"^\s+- (?P<address>module\.idp\.\S+)", re.MULTILINE)
#: A plan's per-resource header for a resource the apply removes: ``# <address>
#: will be destroyed``, ``must be replaced`` or ``will be replaced`` (the last for
#: ``replace_triggered_by``), including ``is tainted, so must be replaced`` and
#: ``(deposed object <id>) will be destroyed``.
_DESTRUCTIVE_RE = re.compile(
    r"^\s*# (?P<address>module\.idp\.\S+) "
    r"(?:is tainted, so |\(deposed object \S+\) )?"
    r"(?P<action>will be destroyed|must be replaced|will be replaced)",
    re.MULTILINE,
)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def module_coordinates(url: str) -> Tuple[Optional[str], Optional[str]]:
    """``(version, variant)`` read from a module zip URL; ``(None, None)`` when the
    URL does not name one. The variant is None for the standard module."""
    match = _MODULE_URL_RE.search(url or "")
    if not match:
        return None, None
    return match.group("version"), match.group("variant")


def validate_stack_name(name: str) -> List[str]:
    """Reasons the deployment name cannot be used; empty when it can.

    It becomes ``stack_name``, which is part of every resource name the module
    creates, and the leftover sweep matches by that name. 25 characters is the
    module's own limit for a name it prefixes IAM roles with.
    """
    problems = []
    if not _NAME_RE.match(name or ""):
        problems.append(
            f"the stack name {name!r} must be lowercase letters, digits and "
            "hyphens, starting with a letter"
        )
    if len(name or "") > 25:
        problems.append(f"the stack name {name!r} is longer than 25 characters")
    return problems


def module_pair_problems(from_url: str, to_url: str) -> List[str]:
    """Why this pair of module URLs cannot be an upgrade."""
    problems = []
    if from_url == to_url:
        problems.append("the two module URLs are the same, so there is no upgrade")
    from_version, from_variant = module_coordinates(from_url)
    to_version, to_variant = module_coordinates(to_url)
    for label, url, version in (
        ("--from-module-url", from_url, from_version),
        ("--to-module-url", to_url, to_version),
    ):
        if version is None:
            problems.append(
                f"{label} {url!r} does not end in idp-terraform[-<variant>]-<version>.zip"
            )
    if from_variant != to_variant:
        problems.append(
            f"the modules are different variants ({from_variant} -> {to_variant}); "
            "an upgrade stays on one"
        )
    elif from_variant is not None:
        # Seeding and verification here go through the web API and the Cognito
        # pool, and the headless module has neither; the GovCloud module has both
        # but serves them through API Gateway, which this run has not been tried
        # against.
        problems.append(
            f"the {from_variant} variant is not covered by this test; it seeds and "
            "verifies through the standard module's API and user pool"
        )
    return problems


def stored_name_problems(ctx: Dict[str, Any], stack_name: str) -> List[str]:
    """Why this invocation's name differs from the one the work directory recorded.
    A teardown deletes by that name, so a mismatch must refuse rather than
    overwrite it."""
    stored = ctx.get("stackName")
    if stored and stored != stack_name:
        return [
            f"stackName is {stack_name!r} here but {stored!r} in this work "
            "directory's run"
        ]
    return []


def plain_text(text: Optional[str]) -> str:
    """A deploy log without its colour codes. ``idp-cli deploy --terraform`` runs
    ``terraform plan`` without ``-no-color``, so the plan in the log is coloured:
    ``\x1b[1m  # <address>\x1b[0m must be \x1b[1m\x1b[31mreplaced`` and
    ``\x1b[1mPlan:\x1b[0m ...`` (measured on Terraform and OpenTofu)."""
    return tmt._ANSI.sub("", text or "")


#: The counts a plan line can carry, in the order Terraform prints them. ``import``
#: and ``forget`` are present only when the plan line has them.
PLAN_COUNTS = ("import", "add", "change", "destroy", "forget")


def plan_summary(text: str) -> Optional[Dict[str, int]]:
    """The last ``Plan: N to add, M to change, K to destroy`` of a deploy log,
    with its import and forget counts when the line has them.

    The last one, not the first: ``idp-cli deploy --terraform`` plans once, and a
    log that holds an earlier plan too (a resumed work directory's log is appended
    to) is reporting this invocation's plan at the end.
    """
    matches = list(_PLAN_LINE_RE.finditer(plain_text(text)))
    if not matches:
        return None
    last = matches[-1]
    summary = {
        key: int(last.group(key)) for key in PLAN_COUNTS if last.group(key) is not None
    }
    return summary


def refused_addresses(text: str) -> List[str]:
    """The addresses the deploy guard listed when it refused a plan, so the phase's
    failure names them instead of only pointing at a log."""
    return sorted({m.group("address") for m in _REFUSED_RE.finditer(text or "")})


def destructive_changes(text: str) -> Dict[str, List[str]]:
    """``{"destroy": [...], "replace": [...]}``: the addresses the last plan in a
    deploy log deletes or replaces, from the plan's per-resource headers, with the
    colour codes removed. Only the text after the last ``Terraform will perform``
    (``OpenTofu will perform`` under OpenTofu) is read, for the reason
    plan_summary reads the last plan line."""
    text = plain_text(text)
    start = max(
        text.rfind("Terraform will perform"), text.rfind("OpenTofu will perform")
    )
    found: Dict[str, List[str]] = {"destroy": [], "replace": []}
    for m in _DESTRUCTIVE_RE.finditer(text[start:] if start >= 0 else text):
        key = "destroy" if m.group("action") == "will be destroyed" else "replace"
        if m.group("address") not in found[key]:
            found[key].append(m.group("address"))
    return found


def read_manifest(directory: Path) -> Dict[str, Any]:
    """The ``idp-terraform.json`` of the module ``terraform init`` installed in
    ``directory``; empty when there is none to read."""
    modules_json = directory / ".terraform" / "modules" / "modules.json"
    if not modules_json.is_file():
        return {}
    try:
        entries = json.loads(modules_json.read_text()).get("Modules", [])
    except ValueError:
        return {}
    for mod in entries:
        if mod.get("Key") != "idp":
            continue
        path = directory / mod.get("Dir", "") / MANIFEST_NAME
        if path.is_file():
            try:
                return json.loads(path.read_text())
            except ValueError:
                return {}
    return {}


def identity_losses(
    before: Dict[str, List[str]], after: Dict[str, List[str]]
) -> List[str]:
    """Every data-holding resource present before the upgrade and gone after it.

    Matching is by physical name across the whole kind rather than by Terraform
    address, so a resource a ``moved`` block relocated is still found: its address
    changed and its identity did not. An address that gained a resource is not a
    finding; an identity that disappeared is a replacement, which loses its data.
    """
    losses = []
    for kind in IDENTITY_KINDS:
        gone = sorted(set(before.get(kind) or []) - set(after.get(kind) or []))
        losses += [
            f"{kind[:-1] if kind.endswith('s') else kind} {name}" for name in gone
        ]
    return losses


def table_kinds(state: Dict[str, Any]) -> Dict[str, str]:
    """Physical table name -> the kind ``tmt.compare_items`` understands, read from
    the deployment's own state rather than from a migration plan."""
    kinds = {}
    for inst in tmt.state_instances(state):
        if inst["type"] not in ("aws_dynamodb_table", "awscc_dynamodb_table"):
            continue
        name = inst["attributes"].get("name") or inst["attributes"].get("table_name")
        if name:
            kinds[name] = TABLE_KINDS.get(inst["name"], "unknown")
    return kinds


def summarise(result: Dict[str, Any]) -> str:
    """The run's verdict, findings first: a chat post or a job log keeps the start
    of a summary and cuts the rest."""
    lines = [f"Terraform upgrade test: {result['status']}"]
    lines.append(
        f"  deployment {result['stackName']} in {result['region']}, "
        f"{result.get('fromVersion') or '?'} -> {result.get('toVersion') or '?'}"
    )
    for url in ("fromModuleUrl", "toModuleUrl"):
        lines.append(f"  {url}: {result.get(url)}")
    if result.get("findings"):
        lines.append("\nFindings:")
        lines += [f"  ✗ {f}" for f in result["findings"]]
    if result.get("previousFindings"):
        lines.append(
            f"\n(an earlier attempt in this work directory reported "
            f"{len(result['previousFindings'])} finding(s))"
        )
    if result.get("upgradePlan"):
        p = result["upgradePlan"]
        lines.append(
            "\nUpgrade plan: "
            + ", ".join(f"{p[k]} to {k}" for k in PLAN_COUNTS if k in p)
        )
    removed = result.get("upgradeDestructive") or {}
    for key, label in (("replace", "Replaced"), ("destroy", "Destroyed")):
        if removed.get(key):
            lines.append(f"  {label}: " + ", ".join(removed[key]))
    if result.get("replan"):
        lines.append(f"Re-plan after the upgrade: {result['replan']}")
    if result.get("leftovers"):
        lines.append("\nLeftovers after teardown: " + ", ".join(result["leftovers"]))
    elif result.get("leftovers") == []:
        lines.append("\nLeftovers after teardown: 0")
    lines.append("\nPhases:")
    for p in result.get("phases", []):
        took = f"{p.get('seconds', 0) / 60:6.1f} min"
        lines.append(
            f"  {p['status']:<8} {took}  {p['phase']}"
            + (f"  - {p['detail']}" if p.get("detail") else "")
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    stack_name: str
    admin_email: str
    region: str
    work_dir: Path
    terraform_bin: str
    from_module_url: str
    to_module_url: str
    parameters: Optional[str] = None
    assume_role_arn: Optional[str] = None
    keep: bool = False
    resume: bool = False
    stop_after: Optional[str] = None
    teardown_only: bool = False
    expected_account: Optional[str] = None
    #: One deployment at a time, so it needs roughly half of what the migration
    #: test's two need.
    min_role_headroom: int = 200
    document_timeout: int = 2400
    #: Seconds from the start of this invocation after which no forward phase
    #: starts, so that the teardown fits inside an outer time limit (CI's build).
    deadline_seconds: Optional[int] = None
    #: Inherited plumbing reads this; this test keeps its state in its work
    #: directory, so there is no mirror and no flag for one.
    state_mirror: Optional[str] = field(default=None, init=False)
    #: The migration test's settings for its variant and upstream IAM path. The
    #: inherited sweep's ``Sweeper._gateways`` reads ``variant`` during preflight
    #: (to decide whether to look for AgentCore gateways). Every reader of
    #: ``upstream_iam_path`` (identity_problems, execute, prepare_old_root) is on a
    #: path this driver overrides or does not run; it is defined beside
    #: ``variant`` because the two are read together there. This test deploys
    #: the standard module and pre-creates nothing, so both hold the migration
    #: test's base values and neither is a flag. ``variant`` here is the
    #: migration test's seeding variant (base, mcp, mcp-datasets); the module
    #: variant (headless, govcloud) is read from the module URLs and recorded as
    #: ``ctx["variant"]``.
    variant: str = field(default=tmt.BASE_VARIANT, init=False)
    upstream_iam_path: Optional[str] = field(default=None, init=False)

    # The inherited sweep and leftover check take the run's names from these two.
    # One deployment owns one name, so both are it.
    @property
    def old_name(self) -> str:
        return self.stack_name

    @property
    def new_name(self) -> str:
        return self.stack_name


class Run(tmt.Run):
    """One upgrade run.

    It inherits the migration test's plumbing -- the work directory and its context
    file, the subprocess wrappers for ``terraform`` and ``idp-cli``, the REST
    dispatcher client, the SRP sign-in, the tracking-table poll, the bucket, table,
    user and group snapshot, and the leftover sweep -- and adds the phases of an
    upgrade. There is deliberately one implementation of "make a deployment, seed
    it, snapshot it, sweep up after it" for both live Terraform tests.
    """

    @property
    def dir(self) -> Path:
        """The deployment directory ``idp-cli deploy --terraform`` writes and keeps
        the state in."""
        return self.work / "deployment" / self.s.stack_name

    # -- hooks the inherited plumbing calls ------------------------------------

    def snapshot_pool(self) -> str:
        return self.ctx.get("handles", {}).get("pool") or ""

    def snapshot_targets(self) -> Dict[str, List[str]]:
        """Every bucket and table of this deployment, read from its state. Recorded
        on the first call so the comparison after the upgrade covers exactly what
        was snapshotted before it, even if the upgrade added a bucket."""
        if "snapshotTargets" not in self.ctx:
            state = self.state()
            names = tmt.physical_names(state)
            logs = {
                inst["attributes"].get("bucket")
                for inst in tmt.state_instances(state)
                if inst["type"] == "aws_s3_bucket"
                and inst["name"] in ACCESS_LOG_BUCKET_RESOURCES
            }
            self.ctx["snapshotTargets"] = {
                "buckets": [b for b in (names.get("buckets") or []) if b not in logs],
                "tables": names.get("tables") or [],
            }
        return self.ctx["snapshotTargets"]

    def identity_problems(self) -> List[str]:
        """Why this invocation must not act on this work directory: the name is
        unusable, differs from the one the work directory's run used, or the
        credentials are for another account than it ran in."""
        problems = validate_stack_name(self.s.stack_name)
        problems += stored_name_problems(self.ctx, self.s.stack_name)
        account = self.boto("sts").get_caller_identity()["Account"]
        if self.ctx.get("account") and self.ctx["account"] != account:
            problems.append(
                f"credentials are for account {account}, but this work directory's "
                f"run was in {self.ctx['account']}"
            )
        if self.s.expected_account and account != self.s.expected_account:
            problems.append(
                f"credentials are for account {account}, not {self.s.expected_account}"
            )
        self._account = account
        return problems

    # -- plumbing of its own ---------------------------------------------------

    def state(self) -> Dict[str, Any]:
        if not (self.dir / "main.tf").is_file():
            return {}
        try:
            return json.loads(self.terraform_capture(self.dir, "state", "pull") or "{}")
        except PhaseFailed:
            return {}

    def record_names(self) -> Dict[str, List[str]]:
        """Merge this deployment's physical names into the context, so a teardown
        after a failed destroy still knows what to sweep."""
        self.ctx["names"] = tmt.merge_names(
            self.ctx.get("names") or {}, tmt.physical_names(self.state())
        )
        self.save()
        return self.ctx["names"]

    def bridge_record_ids(
        self, snap: Dict[str, Any], keys: Optional[Sequence[str]] = None
    ) -> Dict[str, Dict[str, Any]]:
        """Bridge bucket -> record key -> the physical id the record holds, for
        every record in ``snap`` (or only ``keys``). A record that cannot be
        read or parsed maps to None, which no rule accepts."""
        roles = self.ctx.get("bucketRoles") or {}
        s3 = self.boto("s3")
        out: Dict[str, Dict[str, Any]] = {}
        for bucket, objects in snap["buckets"].items():
            if roles.get(bucket) != "cfn_bridge":
                continue
            ids: Dict[str, Any] = {}
            for key in objects:
                if not BRIDGE_RECORD.fullmatch(key) or (
                    keys is not None and key not in keys
                ):
                    continue
                try:
                    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
                    ids[key] = json.loads(body).get("PhysicalResourceId")
                except Exception:  # noqa: BLE001 - an unread record is reported
                    ids[key] = None
            out[bucket] = ids
        return out

    def changed_record_ids(
        self, before: Dict[str, Any], after: Dict[str, Any]
    ) -> Dict[str, Dict[str, List[Any]]]:
        """Bridge bucket -> changed record -> ``[id before, id after]``, for each
        record that changed and whose id was recorded before the upgrade. Reads
        back only the records that changed. A work directory whose snapshot
        predates the recorded ids has none, so no rule that reads an id accounts
        for any record, and each such record is reported, as before."""
        before_ids = self.ctx.get("bridgeRecordIds") or {}
        changed = {
            bucket: [
                k
                for k in tmt.compare_objects(objects, after["buckets"].get(bucket, {}))[
                    "changed"
                ]
                if k in (before_ids.get(bucket) or {})
            ]
            for bucket, objects in before["buckets"].items()
        }
        wanted = [k for keys in changed.values() for k in keys]
        after_ids = self.bridge_record_ids(after, wanted) if wanted else {}
        return {
            bucket: {
                k: [before_ids[bucket][k], (after_ids.get(bucket) or {}).get(k)]
                for k in keys
            }
            for bucket, keys in changed.items()
            if keys
        }

    def defaulted_record_ids(
        self,
        before: Dict[str, Any],
        after: Dict[str, Any],
        record_ids: Optional[Dict[str, Dict[str, List[Any]]]] = None,
    ) -> Dict[str, List[str]]:
        """Bridge bucket -> the changed records whose only change is a per-run
        physical id (:func:`defaulted_physical_id_keys`), from ``record_ids``
        (:meth:`changed_record_ids`, read here when not given)."""
        if record_ids is None:
            record_ids = self.changed_record_ids(before, after)
        return {
            bucket: defaulted_physical_id_keys(
                {k: pair[0] for k, pair in ids.items()},
                {k: pair[1] for k, pair in ids.items() if pair[1] is not None},
            )
            for bucket, ids in record_ids.items()
        }

    def bucket(self, resource_name: str) -> str:
        for inst in tmt.state_instances(self.state()):
            if inst["type"] == "aws_s3_bucket" and inst["name"] == resource_name:
                return inst["attributes"]["bucket"]
        raise PhaseFailed(f"the state holds no aws_s3_bucket.{resource_name}")

    def deploy(self, module_url: str, log: str, first: bool) -> Tuple[int, str]:
        """``idp-cli deploy --terraform`` against this deployment's directory.

        Never with ``--terraform-allow-replace-stateful``: a plan the guard refuses
        is the failure this test exists to find.
        """
        args = [
            "deploy",
            "--terraform",
            "--stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--terraform-module-url",
            module_url,
            "--terraform-dir",
            str(self.dir),
            "--terraform-bin",
            self.s.terraform_bin,
        ]
        if first:
            # The upgrade passes neither: idp-cli remembers the values of the
            # previous deploy by CloudFormation parameter name, and an upgrade that
            # had to repeat them would not be testing that.
            args += ["--admin-email", self.s.admin_email]
            if self.s.parameters:
                args += ["--parameters", self.s.parameters]
        if self.s.assume_role_arn:
            args += ["--terraform-assume-role-arn", self.s.assume_role_arn]
        code, _ = self.idp_cli(*args, log=log, check=False)
        text = (self.work / "logs" / log).read_text(errors="replace")
        return code, text

    def switch_off_review_routing(self, log: str) -> None:
        """Switch Review Routing off in the ``default`` profile, the one every
        document this test uploads is processed under.

        A deployment of 0.6.16 or later has Review Routing on, so a document with
        a field under its confidence threshold waits in a review queue for a
        reviewer and never reaches a final status, and the wait would run out
        ``document_timeout`` and fail as if the deployment could not process it.
        The upload changes that one setting and keeps the rest of the profile."""
        code, _ = self.idp_cli(
            "config-upload",
            "--stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--config-file",
            str(REVIEW_ROUTING_OFF_CONFIG),
            "--config-version",
            tmt.SCOPED_CONFIG_VERSION,
            log=log,
            check=False,
        )
        if code != 0:
            raise PhaseFailed(
                f"could not switch Review Routing off in the "
                f"{tmt.SCOPED_CONFIG_VERSION!r} profile: idp-cli config-upload "
                f"exited {code}; see logs/{log}; last lines:\n"
                f"{tmt.log_tail(self.work / 'logs' / log)}"
            )

    def verify_processing(self, handles: Dict[str, Any], findings: List[str]) -> None:
        """Switch Review Routing off, then check one new document. A failed
        switch-off is one more finding rather than a raise, so it cannot hide
        the findings phase_verify already holds, and the document check is
        skipped rather than left to wait for a reviewer."""
        try:
            self.switch_off_review_routing("review-routing-off-after.log")
        except PhaseFailed as e:
            findings.append(f"no document was processed after the upgrade: {e}")
            self.ctx["newDocument"] = {"key": None, "status": "NOT RUN", "runs": 0}
            return
        self.check_new_document(handles, findings)

    def check_new_document(self, handles: Dict[str, Any], findings: List[str]) -> None:
        """Upload one document to the upgraded deployment and add a finding unless
        it completes through a state machine execution of its own."""
        key = f"upgrade-check/{self.ctx['runId']}-{Path(tmt.NEW_DOCUMENT).name}"
        started = datetime.now(timezone.utc)
        self.boto("s3").upload_file(
            str(REPO_ROOT / tmt.NEW_DOCUMENT), handles["inputBucket"], key
        )
        statuses = self.wait_documents(handles["trackingTable"], [key])
        if statuses[key] != "COMPLETED":
            findings.append(
                f"the document uploaded after the upgrade ended {statuses[key]}"
            )
        time.sleep(30)
        runs = self._executions_since(handles["stateMachine"], started, key)
        if not runs:
            findings.append(
                "the upgraded deployment's state machine ran no execution for it"
            )
        self.ctx["newDocument"] = {
            "key": key,
            "status": statuses[key],
            "runs": len(runs),
        }

    # -- phases ----------------------------------------------------------------

    def phase_preflight(self) -> str:
        self.preflight_passed = False
        problems = self.identity_problems()
        problems += module_pair_problems(self.s.from_module_url, self.s.to_module_url)
        if problems:
            raise PhaseFailed("; ".join(problems))
        self.ctx["account"] = self._account
        from_version, variant = module_coordinates(self.s.from_module_url)
        to_version, _ = module_coordinates(self.s.to_module_url)
        self.ctx.update(fromVersion=from_version, toVersion=to_version, variant=variant)
        summary = self.boto("iam").get_account_summary()["SummaryMap"]
        headroom = summary["RolesQuota"] - summary["Roles"]
        if headroom < self.s.min_role_headroom:
            raise PhaseFailed(
                f"only {headroom} IAM roles below the account quota; the deployment "
                f"needs about {self.s.min_role_headroom}"
            )
        version = self.terraform_capture(self.work, "version", "-json")
        self.ctx["terraformVersion"] = json.loads(version)["terraform_version"]
        if not self.ctx.get("deployStarted"):
            clashes = tmt.Sweeper(self, {}).inventory()
            if clashes:
                raise PhaseFailed(
                    "resources already carrying this run's name exist or could not be "
                    "listed, so the sweep could reach something this run did not create: "
                    + ", ".join(clashes[:10])
                )
        self.preflight_passed = True
        return (
            f"account ok, {headroom} roles of headroom, terraform "
            f"{self.ctx['terraformVersion']}, {from_version} -> {to_version}"
        )

    def phase_deploy_from(self) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        # Before the apply, not after: a partial apply still created resources, and
        # the teardown runs only for a run the context says created something.
        self.ctx["deployStarted"] = True
        self.ctx["created"] = True
        self.save()
        code, text = self.deploy(self.s.from_module_url, "deploy-from.log", first=True)
        if code != 0:
            raise PhaseFailed(
                f"the first deploy exited {code}; see logs/deploy-from.log; last "
                f"lines:\n{tmt.log_tail(self.work / 'logs' / 'deploy-from.log')}"
            )
        self.ctx["handles"] = self.new_handles()
        self.record_names()
        installed = read_manifest(self.dir).get("version")
        if installed and installed != self.ctx["fromVersion"]:
            raise PhaseFailed(
                f"the installed module reports version {installed}, not "
                f"{self.ctx['fromVersion']} as its URL says"
            )
        self.ctx["identityBefore"] = {
            k: v
            for k, v in (self.ctx.get("names") or {}).items()
            if k in IDENTITY_KINDS
        }
        plan = plan_summary(text)
        self.ctx["firstPlan"] = plan
        created = f"{plan['add']} resources" if plan else "the deployment"
        return f"{self.ctx['fromVersion']} deployed, {created} created"

    def phase_seed(self) -> str:
        handles = self.ctx["handles"]
        pool, client, api = handles["pool"], handles["client"], handles["api"]
        if not (pool and client and api):
            raise PhaseFailed(f"the deployment's outputs are incomplete: {handles}")
        cognito, s3 = self.boto("cognito-idp"), self.boto("s3")
        sec = self.secrets()
        users = sec.get("users") or [
            {
                "username": f"tfup-{self.s.stack_name}-admin@example.com",
                "persona": "Admin",
                "password": tmt.make_password(),
            },
            {
                "username": f"tfup-{self.s.stack_name}-author@example.com",
                "persona": "Author",
                "password": tmt.make_password(),
                "allowedConfigVersions": [tmt.SCOPED_CONFIG_VERSION],
            },
        ]
        self.save_secrets({"users": users})
        admin, author = users

        # The Admin, directly in Cognito: someone has to exist to call the API.
        try:
            cognito.admin_create_user(
                UserPoolId=pool,
                Username=admin["username"],
                UserAttributes=[
                    {"Name": "email", "Value": admin["username"]},
                    {"Name": "email_verified", "Value": "true"},
                ],
                MessageAction="SUPPRESS",
            )
        except cognito.exceptions.UsernameExistsException:
            pass
        cognito.admin_set_user_password(
            UserPoolId=pool,
            Username=admin["username"],
            Password=admin["password"],
            Permanent=True,
        )
        cognito.admin_add_user_to_group(
            UserPoolId=pool, Username=admin["username"], GroupName="Admin"
        )
        token = self.sign_in(pool, client, admin["username"], admin["password"])

        # The Author, through the deployment's own API, so the users-table row and
        # the scope are written by the product rather than by this test.
        try:
            cognito.admin_get_user(UserPoolId=pool, Username=author["username"])
        except cognito.exceptions.UserNotFoundException:
            self.api(
                api,
                token,
                "createUser",
                {
                    "email": author["username"],
                    "persona": author["persona"],
                    "allowedConfigVersions": author["allowedConfigVersions"],
                },
            )
        cognito.admin_set_user_password(
            UserPoolId=pool,
            Username=author["username"],
            Password=author["password"],
            Permanent=True,
        )

        # Documents, processed by the release being upgraded from, unattended.
        self.switch_off_review_routing("review-routing-off.log")
        keys = []
        for rel in tmt.SAMPLE_DOCUMENTS:
            key = tmt.SEED_PREFIX + Path(rel).name
            s3.upload_file(
                str(REPO_ROOT / rel),
                handles["inputBucket"],
                key,
                ExtraArgs={"Metadata": {"config-version": tmt.SCOPED_CONFIG_VERSION}},
            )
            keys.append(key)
        statuses = self.wait_documents(handles["trackingTable"], keys)
        if any(v != "COMPLETED" for v in statuses.values()):
            raise PhaseFailed(
                f"the deployment did not complete the seed documents: {statuses}"
            )
        self.ctx["seedKeys"] = keys

        # One configuration edit, through the API as the web UI makes it: a
        # profile of the test's own, created from `default` with the marker in
        # it (the editor's "Save current edits as new profile"). See
        # EDITED_PROFILE for why it is not `default` itself.
        marker = f"terraform-upgrade-test {self.ctx['runId']}"
        updated = self.api(
            api,
            token,
            "updateConfiguration",
            {
                "versionName": EDITED_PROFILE,
                "customConfig": json.dumps({"saveAsVersion": True, "notes": marker}),
                "description": "edited by the Terraform upgrade test",
            },
        )
        if not tmt._success(updated):
            raise PhaseFailed(
                f"updateConfiguration answered {json.dumps(updated)[:400]}"
            )
        self.ctx["configMarker"] = marker

        # An evaluation baseline and a test set: both write to buckets of their own,
        # so the upgrade is checked against more than the input and output buckets.
        self.api(api, token, "copyToBaseline", {"objectKey": keys[0]})
        self._wait_prefix(
            self.bucket("evaluation_baseline_bucket"), keys[0] + "/", "baseline copy"
        )
        test_set = self.api(
            api,
            token,
            "addTestSet",
            {
                "name": f"{self.s.stack_name}-seed-set",
                "description": "Terraform upgrade test seed",
                "filePattern": tmt.SEED_PREFIX + "*",
                "bucketType": "input",
                "fileCount": len(keys),
            },
        )
        test_set_id = tmt._find_value(test_set, "id")
        if not test_set_id:
            raise PhaseFailed(
                f"addTestSet returned no id: {json.dumps(test_set)[:300]}"
            )
        self._wait_prefix(self.bucket("test_set_bucket"), f"{test_set_id}/", "test set")
        self.ctx["testSetId"] = test_set_id

        # Each user's profile, as the release being upgraded from reports it.
        profiles = {}
        for user in users:
            t = self.sign_in(pool, client, user["username"], user["password"])
            profiles[user["username"]] = (
                tmt._find_value(self.api(api, t, "getMyProfile", {}), None) or {}
            )
        self.ctx["profilesBefore"] = profiles
        if (
            profiles[author["username"]].get("allowedConfigVersions")
            != author["allowedConfigVersions"]
        ):
            raise PhaseFailed(
                "the Author's scope is "
                f"{profiles[author['username']].get('allowedConfigVersions')!r} "
                "on the deployment itself, before any upgrade"
            )
        return (
            f"{len(keys)} documents COMPLETED, 2 users, 1 config edit, baseline and "
            f"test set {test_set_id}"
        )

    def phase_snapshot_before(self) -> str:
        """Taken only once the deployment is quiet: it keeps writing to a COMPLETED
        document's rows and manifest for minutes after the status is final, and a
        snapshot taken during that reads those writes as changes the upgrade made.
        """
        self.snapshot_targets()
        previous = None
        for _attempt in range(tmt.SETTLE_ATTEMPTS):
            snap = self.snapshot("before")
            if previous is not None and tmt._comparable(snap) == tmt._comparable(
                previous
            ):
                break
            previous = snap
            time.sleep(tmt.SETTLE_SECONDS)
        else:
            raise PhaseFailed(
                "the deployment's data kept changing for "
                f"{tmt.SETTLE_ATTEMPTS * tmt.SETTLE_SECONDS // 60} minutes"
            )
        state = self.state()
        self.ctx["tableKinds"] = table_kinds(state)
        self.ctx["bucketRoles"] = bucket_roles(state)
        self.ctx["bucketModules"] = bucket_modules(state)
        self.ctx["bridgeRecordIds"] = self.bridge_record_ids(snap)
        objects = sum(len(v) for v in snap["buckets"].values())
        items = sum(len(v) for v in snap["tables"].values())
        return (
            f"{len(snap['buckets'])} buckets ({objects} objects), "
            f"{len(snap['tables'])} tables ({items} items), {len(snap['users'])} users"
        )

    def phase_upgrade(self) -> str:
        code, text = self.deploy(self.s.to_module_url, "upgrade.log", first=False)
        plan = plan_summary(text)
        self.ctx["upgradePlan"] = plan
        # What the plan deletes or replaces, recorded whether or not the guard
        # refused it, so a refusal and an applied replacement both name them.
        self.ctx["upgradeDestructive"] = destructive_changes(text)
        self.save()
        if code != 0:
            refused = refused_addresses(text)
            detail = (
                "the deploy refused the plan for "
                + ", ".join(refused[:12])
                + (f" and {len(refused) - 12} more" if len(refused) > 12 else "")
                if refused
                else "see logs/upgrade.log; last lines:\n"
                + tmt.log_tail(self.work / "logs" / "upgrade.log")
            )
            raise PhaseFailed(f"the upgrade exited {code}: {detail}")
        self.record_names()
        installed = read_manifest(self.dir).get("version")
        if installed and installed != self.ctx["toVersion"]:
            raise PhaseFailed(
                f"after the upgrade the installed module reports version "
                f"{installed}, not {self.ctx['toVersion']}"
            )
        changed = (
            f"{plan['add']} to add, {plan['change']} to change, {plan['destroy']} to "
            "destroy"
            if plan
            else "plan summary not in the log"
        )
        return (
            f"{self.ctx['fromVersion']} -> {self.ctx['toVersion']} applied ({changed})"
        )

    def phase_replan(self) -> str:
        """The re-plan straight after the upgrade's apply must be empty.

        The same check as the Terraform nightly's re-plan after its fresh apply
        (check_terraform_convergence in codebuild_deployment.py), imported rather
        than restated, so the two runs cannot disagree about what converged means.
        A plan that did not answer fails as drift does: whether the upgraded
        deployment converges is then unknown."""
        from types import SimpleNamespace

        import codebuild_deployment as cbd

        # A resumed run that already reached a teardown phase has no deployment
        # left to re-plan; a plan against it would want to create everything.
        torn_down = [p for p in TEARDOWN_PHASES if p in self.ctx.get("completed", [])]
        if torn_down:
            self.ctx["replan"] = "not run"
            return (
                f"not run: {', '.join(torn_down)} already completed in this work "
                "directory, so there is no deployment to re-plan"
            )

        verdict = cbd.check_terraform_convergence(
            SimpleNamespace(binary=self.s.terraform_bin, directory=str(self.dir))
        )
        self.ctx["replan"] = verdict["status"]
        self.save()
        if verdict["status"] != "converged":
            raise PhaseFailed(
                f"the re-plan after the upgrade did not converge: {verdict['detail']}"
            )
        return verdict["detail"]

    def phase_verify(self) -> str:
        if "bucketRoles" not in self.ctx:
            raise PhaseFailed(
                "this work directory's snapshot was taken by an earlier version of "
                "the driver, which recorded no bucket roles and seeded its "
                "configuration edit into another profile, so its comparison "
                "would report the upgrade's own rewrites as lost data; start a "
                "new run in a fresh work directory"
            )
        findings: List[str] = []
        handles = self.new_handles()
        before_handles = self.ctx["handles"]
        for key, label in (
            ("pool", "user pool"),
            ("inputBucket", "input bucket"),
            ("trackingTable", "tracking table"),
        ):
            if before_handles.get(key) and handles.get(key) != before_handles[key]:
                findings.append(
                    f"the {label} is {handles.get(key)!r} after the upgrade, not "
                    f"{before_handles[key]!r}"
                )

        # A bridge bucket the release removes with the last custom resource of its
        # module (retired_bridge_buckets) is not a loss.
        roles = self.ctx["bucketRoles"]
        retired = retired_bridge_buckets(
            self.snapshot_targets()["buckets"],
            roles,
            self.ctx.get("bucketModules") or {},
            self.state(),
        )

        # Every data-holding resource still has the identity it had before.
        after_identity = {
            k: v
            for k, v in tmt.physical_names(self.state()).items()
            if k in IDENTITY_KINDS
        }
        self.ctx["identityAfter"] = after_identity
        losses = identity_losses(self.ctx.get("identityBefore") or {}, after_identity)
        losses = [x for x in losses if x not in {f"bucket {b}" for b in retired}]
        if losses:
            findings.append(
                f"{len(losses)} data-holding resource(s) were replaced or deleted: "
                + ", ".join(losses[:10])
            )

        # The label stack carries the new version, as docs/terraform.md says.
        stack = self.boto("cloudformation").describe_stacks(
            StackName=self.s.stack_name
        )["Stacks"][0]
        if self.ctx["toVersion"] not in (stack.get("Description") or ""):
            findings.append(
                f"the label stack's description does not name {self.ctx['toVersion']}: "
                f"{(stack.get('Description') or '')[:160]!r}"
            )

        # The data itself.
        before = json.loads((self.work / "snapshot-before.json").read_text())
        targets = self.ctx["snapshotTargets"]
        kept = buckets_to_read_after(targets["buckets"], retired, self.state())
        self.ctx["snapshotTargets"] = dict(targets, buckets=kept)
        try:
            after = self.snapshot("after")
        finally:
            self.ctx["snapshotTargets"] = targets
        kinds = self.ctx.get("tableKinds") or {}
        report: Dict[str, Any] = {"buckets": {}, "tables": {}}
        report["retiredBridgeBuckets"] = sorted(retired)
        record_ids = self.changed_record_ids(before, after)
        defaulted = self.defaulted_record_ids(before, after, record_ids)
        for bucket, objects in before["buckets"].items():
            if bucket in retired:
                continue
            cmp = compare_bucket(
                roles.get(bucket, "unknown"),
                objects,
                after["buckets"].get(bucket, {}),
                defaulted.get(bucket, []),
                record_ids.get(bucket),
            )
            report["buckets"][bucket] = cmp
            if cmp["missing"] or cmp["changed"]:
                findings.append(
                    f"bucket {bucket}: {len(cmp['missing'])} objects missing, "
                    f"{len(cmp['changed'])} changed"
                )
        for table, items in before["tables"].items():
            cmp = tmt.compare_items(
                kinds.get(table, "unknown"),
                items,
                after["tables"].get(table, {}),
                judge=upgrade_item_change,
            )
            report["tables"][table] = cmp
            if cmp["missing"] or cmp["changed"]:
                attributes = sorted(
                    {a for c in cmp["changed"] for a in c["attributes"]}
                )
                findings.append(
                    f"table {table}: {len(cmp['missing'])} items missing, "
                    f"{len(cmp['changed'])} changed ({', '.join(attributes)[:300]})"
                )
        if before["users"] != after["users"]:
            findings.append(
                f"pool users changed: {before['users']} -> {after['users']}"
            )
        if before["groups"] != after["groups"]:
            findings.append(
                f"group memberships changed: {before['groups']} -> {after['groups']}"
            )
        (self.work / "snapshot-compare.json").write_text(json.dumps(report, indent=1))

        # Both users sign in with the passwords they had, and keep their scope.
        self.check_users(handles, findings)

        # The configuration edit is still in the profile it was saved to.
        admin = self.secrets()["users"][0]
        token = self.sign_in(
            handles["pool"], handles["client"], admin["username"], admin["password"]
        )
        config = self.api(
            handles["api"],
            token,
            "getConfigVersion",
            {"versionName": EDITED_PROFILE},
        )
        if self.ctx["configMarker"] not in json.dumps(config):
            findings.append(
                "the configuration edit made before the upgrade is not in the "
                f"{EDITED_PROFILE!r} profile of the upgraded deployment"
            )

        # And it still processes a document. Review Routing is switched off again
        # first, after the check above, so the document measures processing even
        # if the upgrade's config rewrite reset that one setting; whether the
        # profile's own edits survived is what the marker check measures.
        self.verify_processing(handles, findings)

        if findings:
            raise PhaseFailed("; ".join(findings))
        added = sum(c["added"] for c in report["buckets"].values())
        return (
            f"every bucket, table, pool and key kept its identity; data preserved "
            f"({added} objects added since); both users sign in with their old "
            f"passwords; config edit kept; a new document reached {self.ctx['newDocument']['status']}"
        )

    # -- teardown --------------------------------------------------------------

    def phase_destroy(self) -> str:
        if not (self.dir / "main.tf").is_file():
            return "no deployment directory"
        self.record_names()
        # A running Glue crawler cannot be destroyed (issue #2742).
        self.stop_crawlers(self.state(), self.s.stack_name)
        args = [
            "delete",
            "--terraform",
            "--stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--terraform-dir",
            str(self.dir),
            "--terraform-bin",
            self.s.terraform_bin,
            "--force",
        ]
        if self.s.assume_role_arn:
            args += ["--terraform-assume-role-arn", self.s.assume_role_arn]
        self.idp_cli(*args, log="delete.log")
        self.ctx["destroyed"] = True
        return "idp-cli delete --terraform completed"

    def phase_sweep(self) -> str:
        deleted, errors = tmt.Sweeper(self, self.ctx.get("names") or {}).sweep()
        self.ctx["swept"] = deleted
        if errors:
            raise PhaseFailed(
                f"{len(errors)} leftovers could not be deleted: "
                + "; ".join(errors[:10])
            )
        return f"{len(deleted)} retained resources deleted"

    def phase_leftover_check(self) -> str:
        left = tmt.Sweeper(self, self.ctx.get("names") or {}).inventory()
        if (self.dir / ".terraform").is_dir():
            try:
                listed = self.terraform_capture(self.dir, "state", "list").split()
            except PhaseFailed:
                listed = []
            managed = tmt.managed_addresses(listed)
            if managed:
                left.append(f"the state still lists {len(managed)} resources")
        self.ctx["leftovers"] = left
        if left:
            raise PhaseFailed(
                f"{len(left)} resources still stand or could not be listed: "
                + ", ".join(left[:15])
            )
        return "nothing left"

    def emergency_teardown(self) -> None:
        """After a failure: destroy what exists, then sweep by name."""
        print("⚠ a phase failed; tearing down", flush=True)
        if "destroy" not in self.ctx["completed"] and (
            self.ctx.get("deployStarted") or (self.dir / "main.tf").is_file()
        ):
            self._attempt("destroy")
        self._attempt("sweep")
        self._attempt("leftover-check")

    # -- driver ----------------------------------------------------------------

    def execute(self) -> int:
        stored = stored_name_problems(self.ctx, self.s.stack_name)
        if stored:
            # Refuse before touching the context: overwriting its name would let a
            # later teardown sweep for another deployment.
            print("✗ " + "; ".join(stored), flush=True)
            return 2
        self.ctx.pop("leftovers", None)
        self.ctx.update(
            stackName=self.s.stack_name,
            region=self.s.region,
            fromModuleUrl=self.s.from_module_url,
            toModuleUrl=self.s.to_module_url,
        )
        failed = False
        stopped = False
        try:
            for name in PHASES:
                if name in self.ctx["completed"] and name != "preflight":
                    continue
                if name not in TEARDOWN_PHASES and self.past_deadline():
                    raise PhaseFailed(
                        f"the run's deadline passed before {name}; tearing down so "
                        "that the teardown fits the outer time limit"
                    )
                self.run_phase(name)
                if self.s.stop_after == name:
                    stopped = True
                    print(
                        f"⏸ stopped after {name}; rerun with --resume to continue",
                        flush=True,
                    )
                    break
        except Exception:  # noqa: BLE001 - recorded by run_phase
            failed = True
        finally:
            if failed and not self.s.keep:
                refusal = self.teardown_permitted()
                if refusal:
                    print(f"⚠ no teardown: {refusal}", flush=True)
                else:
                    self.emergency_teardown()
            self.write_result(failed, stopped)
        return 1 if failed or (self.ctx["findings"] and not stopped) else 0

    def teardown_only(self) -> int:
        """Destroy what this work directory's run created and sweep, without any
        forward phase: for a run whose own teardown did not finish."""
        problems = self.identity_problems()
        if not self.ctx.get("created"):
            problems.append("the work directory's run created nothing")
        if problems:
            print("✗ teardown refused: " + "; ".join(problems), flush=True)
            return 2
        self.preflight_passed = True
        self.ctx.pop("leftovers", None)
        self.emergency_teardown()
        left = self.ctx.get("leftovers")
        # Its own files: a teardown-only pass must not rewrite the run's verdict.
        self.write_result(
            failed=bool(left) or left is None, stopped=False, name="teardown"
        )
        return 0 if left == [] else 1

    def write_result(self, failed: bool, stopped: bool, name: str = "result") -> None:
        status = (
            "FAIL"
            if failed or self.ctx["findings"]
            else ("STOPPED" if stopped else "PASS")
        )
        result = {
            "status": status,
            "runId": self.ctx["runId"],
            "stackName": self.s.stack_name,
            "region": self.s.region,
            "fromModuleUrl": self.s.from_module_url,
            "toModuleUrl": self.s.to_module_url,
            "fromVersion": self.ctx.get("fromVersion"),
            "toVersion": self.ctx.get("toVersion"),
            "terraformVersion": self.ctx.get("terraformVersion"),
            "firstPlan": self.ctx.get("firstPlan"),
            "upgradePlan": self.ctx.get("upgradePlan"),
            "upgradeDestructive": self.ctx.get("upgradeDestructive"),
            "replan": self.ctx.get("replan"),
            "newDocument": self.ctx.get("newDocument"),
            "phases": self.ctx["phases"],
            "findings": self.ctx["findings"],
            # An earlier attempt's findings: a run that passed only on a retry says so.
            "previousFindings": self.ctx.get("previousFindings") or [],
            "leftovers": self.ctx.get("leftovers"),
        }
        (self.work / f"{name}.json").write_text(
            json.dumps(result, indent=1, default=str)
        )
        text = summarise(result)
        summary_file = "summary.txt" if name == "result" else f"{name}-summary.txt"
        (self.work / summary_file).write_text(text)
        print("\n" + text, flush=True)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> Settings:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--stack-name", required=True, help="the deployment's name")
    p.add_argument("--admin-email", required=True, help="the first deploy's AdminEmail")
    p.add_argument("--region", default=os.environ.get("AWS_REGION") or "us-west-2")
    p.add_argument(
        "--from-module-url",
        required=True,
        help="the module zip of the release to deploy first",
    )
    p.add_argument(
        "--to-module-url",
        required=True,
        help="the module zip to upgrade that deployment to",
    )
    p.add_argument("--work-dir", help="default: ./scratch/terraform-upgrade/<stack>")
    p.add_argument(
        "--terraform-bin", default=os.environ.get("IDP_TERRAFORM_BIN") or "terraform"
    )
    p.add_argument(
        "--parameters",
        help='"K=V,K2=V2" by CloudFormation parameter name, for the first deploy; '
        "the upgrade deliberately repeats none of them",
    )
    p.add_argument(
        "--terraform-assume-role-arn", help="role both providers assume, if any"
    )
    p.add_argument("--expected-account", help="refuse to run in any other account")
    p.add_argument("--min-role-headroom", type=int, default=200)
    p.add_argument(
        "--deadline-seconds",
        type=int,
        help="start no forward phase after this many seconds (teardown still runs)",
    )
    p.add_argument(
        "--stop-after", choices=PHASES, help="stop (without teardown) after this phase"
    )
    p.add_argument("--keep", action="store_true", help="never tear down")
    p.add_argument(
        "--resume", action="store_true", help="continue from <work-dir>/context.json"
    )
    p.add_argument(
        "--teardown-only",
        action="store_true",
        help="with --resume: only destroy what the run created and sweep",
    )
    a = p.parse_args(argv)
    problems = validate_stack_name(a.stack_name) + module_pair_problems(
        a.from_module_url, a.to_module_url
    )
    if problems:
        p.error("; ".join(problems))
    work = (
        Path(a.work_dir).expanduser()
        if a.work_dir
        else REPO_ROOT / "scratch" / "terraform-upgrade" / a.stack_name
    )
    tf_bin = a.terraform_bin
    if os.sep in tf_bin:
        tf_bin = str(Path(tf_bin).expanduser().resolve())
    elif not shutil.which(tf_bin):
        p.error(f"{tf_bin} is not on PATH; pass --terraform-bin")
    return Settings(
        stack_name=a.stack_name,
        admin_email=a.admin_email,
        region=a.region,
        work_dir=work.resolve(),
        terraform_bin=tf_bin,
        from_module_url=a.from_module_url,
        to_module_url=a.to_module_url,
        parameters=a.parameters,
        assume_role_arn=a.terraform_assume_role_arn,
        keep=a.keep,
        resume=a.resume,
        stop_after=a.stop_after,
        teardown_only=a.teardown_only,
        expected_account=a.expected_account,
        min_role_headroom=a.min_role_headroom,
        deadline_seconds=a.deadline_seconds,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    # Terraform's own state file, the snapshots and every log are owner-only.
    os.umask(0o077)
    settings = parse_args(argv)
    run = Run(settings)
    return run.teardown_only() if settings.teardown_only else run.execute()


if __name__ == "__main__":
    sys.exit(main())
