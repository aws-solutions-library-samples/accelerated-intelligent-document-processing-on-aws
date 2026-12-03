# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every role that can open a web UI page can send what the page sends, or it is recorded.

A Reviewer can open a Production queue's page and its Skip All Reviews by profile
dialog, whose profile list calls ``getConfigVersions``, which the API admits for Admin,
Author and Viewer only; the refusal reads as "No configuration profiles in your scope".
That is still open (GitHub issue 2314, recorded in :data:`OPEN_FINDINGS` below).
Nothing compared which roles reach a page with which roles the operations it sends
admit. This gate does, from source, on every run. It is not a security check (the API
enforces access); it finds pages that show a role a refusal.

**What it derives** (``ui_page_operations.py``, reading ``src/ui/src`` as text):

* *Pages, and the roles that reach each.* Rendering is followed from ``App.tsx``; every
  ``react-router`` ``<Routes>`` reached is expanded route by route, through nested
  routes and route containers, into leaf pages with their paths. A role reaches a page
  when every guard on the way admits it: a ``RequireRole`` element, a component that
  wraps its children in one, or a branch of a condition on a ``useUserRole()`` flag
  (which is how the Annotator-only shell is told apart). The roles are ``APP_GROUPS``,
  each read as a user in that group alone, and each flag is evaluated for such a user
  from its definition in ``use-user-role.ts``.
* *What a page can send.* From a page's route element, every top-level statement it
  names is followed, through imports, re-exports and barrels. A hook that returns an
  object literal is followed member by member, so a component reaches only the members
  it takes, plus what the hook runs on every render. An operation is sent where its
  GraphQL document is (the first field, as ``api/rest-client.ts`` reads it); a Function
  URL route where its path is quoted. Inside a statement, what runs is narrowed to the
  roles that can get there: the right of ``flag && x``, the branches of ``flag ? a : b``
  and ``if (flag)``, the rest of a block after ``if (!flag) return``, and the handlers
  of a control ``disabled={flag}``, where ``flag`` is a ``useUserRole()`` flag, a
  ``const`` built from flags, or a hook returning one; a function a statement defines
  runs for the roles of the places it is named, not where it is defined.
* *The pages each role's side navigation links*, by following ``navigation.tsx`` the
  same way and reading every ``href`` it renders that evaluates to a constant path.

**What it checks.** A role reaching a sending of an operation that
``scripts/api_rbac_expectations.yaml`` does not admit for it (``ANY`` and ``ANY_GROUP``
admit every group, ``IAM_ONLY`` none) is a mismatch, and every mismatch must be
recorded exactly once: as an :data:`OPEN_FINDINGS` or :data:`ACCEPTED_MISMATCHES` entry
for its call site (the nearest component on the path, the operation and the roles),
or else under :data:`OPEN_PAGE_FINDINGS` for its page and role. A recorded call-site
role that is no longer measured fails, as does a page entry that shields nothing, so
fixing a finding means deleting its entry. Every operation a page sends must be in the
expectations file, and every route container in the tree must be read.

**What it cannot see that makes the derived set larger** (a declaration, not a missed
mismatch): a role flag passed to a child as a prop, a gate computed by a helper or an
object (``documentActionGates``), React state only a gated control sets, a hook
argument nulled for some roles, a condition on data, and a flag read any other way
(``role.isAdmin``). An unread condition is taken to be possibly true.

**What it cannot see that makes it smaller** (a missed mismatch):

* a document built at run time, or a request sent other than through a GraphQL
  document or a quoted Function URL path;
* a page a feature's bundle routes at run time;
* a route declared other than as a ``react-router`` ``<Route>`` with an
  ``element``;
* a user in several groups, whom the API admits by the union and this reads group by
  group;
* scope. It reads an operation's ``groups`` and nothing else, so a role the groups
  admit that the server refuses, or answers with an empty list, because of the user's
  configuration-profile or test-set scope (``scope_filtered`` in the expectations
  file, ``allowedConfigVersions`` in ``use-user-role.ts``) shows the same symptom as a
  group refusal and is not seen.

``page_calls()`` keeps one path to each sending, so the chain a failure prints is an
example, not the only route.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from typing import Dict, List, Set, Tuple

import pytest
import ui_page_operations as derived

pytestmark = pytest.mark.unit

#: One call site: the component it is sent under, the operation, and the roles.
CallSite = Tuple[str, str, Tuple[str, ...]]

#: The GitHub issues that own the open findings below, one per cause. Every open entry
#: names one, and an issue no entry names any more has been fixed: delete it here and
#: close it.
TRACKING_ISSUES: Dict[int, str] = {
    2314: "Reviewers and Annotators are refused the configuration profile list",
    2315: "The configuration page offers actions the signed-in role cannot perform",
    2316: "A Reviewer can open document-area pages outside their navigation",
    2317: "Viewers can open pages whose operations are Admin and Author only",
}
ISSUES_URL = (
    "https://github.com/aws-solutions-library-samples/"
    "accelerated-intelligent-document-processing-on-aws/issues/"
)

#: Calls a role is meant to make, from a page its route admits it to, that the server
#: refuses: open bugs. Each value is the page the call is measured on, what the user
#: sees, and the :data:`TRACKING_ISSUES` issue that owns it. Fixing one makes its roles
#: stop being measured, which fails until the entry is deleted.
OPEN_FINDINGS: Dict[CallSite, Tuple[str, str, int]] = {
    (
        "components/common/ReprocessDocumentModal.tsx::ReprocessDocumentModal",
        "getConfigVersions",
        ("Reviewer",),
    ): (
        "/documents/*",
        "DocumentList and DocumentDetails mount the reprocess dialog hidden, and its "
        "useConfigurationVersions reads the profile list on mount, so a Reviewer on a "
        "document's page sends a refused read for a dialog they are never offered.",
        2314,
    ),
    (
        "components/configuration-layout/ConfigurationLayout.tsx::ConfigurationLayout",
        "syncBdaIdp",
        ("Viewer",),
    ): (
        "/documents/config/:profile",
        "The Sync from/to BDA actions on a profile's page depend on the profile using "
        "BDA and not on role, so a Viewer's sync is sent and refused.",
        2315,
    ),
    (
        "components/configuration-layout/ConfigurationProfilesPage.tsx::ConfigurationProfilesPage",
        "deleteConfigVersion",
        ("Author", "Viewer"),
    ): (
        "/documents/config",
        "Delete Selected in ConfigurationVersionsTable has no role check while "
        "deleting a profile is Admin only, and the refusal is only logged to the "
        "console.",
        2315,
    ),
    (
        "components/configuration-layout/ConfigurationProfilesPage.tsx::ConfigurationProfilesPage",
        "setActiveVersion",
        ("Viewer",),
    ): (
        "/documents/config",
        "Activate in ConfigurationVersionsTable has no role check, so a Viewer's "
        "activation is sent and refused, and the refusal is only logged.",
        2315,
    ),
    (
        "components/configuration-layout/ConfigurationProfilesPage.tsx::ConfigurationProfilesPage",
        "syncBdaIdp",
        ("Viewer",),
    ): (
        "/documents/config",
        "Activate on a BDA profile syncs it to BDA first, which depends on the profile "
        "using BDA and not on role, so a Viewer's sync is sent and refused.",
        2315,
    ),
    (
        "components/document-list/DocumentList.tsx::DocumentList",
        "getConfigVersions",
        ("Reviewer",),
    ): (
        "/documents",
        "The document list reads the profile list on mount for every role; a Reviewer "
        "reaches the list from a document's breadcrumbs and the read is refused.",
        2314,
    ),
    (
        "components/document-panel/DocumentPanel.tsx::DocumentPanel",
        "getConfigVersions",
        ("Reviewer",),
    ): (
        "/documents/*",
        "The document page reads the profile list on mount for every role; a Reviewer "
        "reaches it from Home > Jobs results, and the refusal leaves the list empty, "
        "so the document's profile is shown as deleted (formatConfigVersionLink).",
        2314,
    ),
    (
        "components/edit-screen/TestSetItemEdit.tsx::TestSetItemEdit",
        "getConfigVersions",
        ("Annotator",),
    ): (
        "/review-queues/test-sets/:testSetId/items/:objectKey",
        "The test-set editor slots (test-set-editor-slots.tsx) read the profile list "
        "on mount with no role check; an Annotator opens this page from Tasks and "
        "Queues, and the refusal drops the active profile, so the class list falls "
        "back to the default.",
        2314,
    ),
    (
        "components/json-schema-builder/SchemaInspector.tsx::SchemaInspector",
        "generateRuleJson",
        ("Viewer",),
    ): (
        "/documents/config/:profile",
        "The schema builder has no read-only mode, so a Viewer opening a Z3 policy "
        "rule is offered Generate RuleJSON, which is refused.",
        2315,
    ),
    (
        "components/review-bulk/BulkSkipModal.tsx::ProfileSelect",
        "getConfigVersions",
        ("Reviewer",),
    ): (
        "/review-queues/queues/:queue",
        "Skip All Reviews by profile is offered under canReview on a queue page and "
        "the document list; its profile list reads getConfigVersions on mount, which "
        "refuses a Reviewer, and the refusal shows as 'No configuration profiles in "
        "your scope'.",
        2314,
    ),
}

#: Calls the derivation reaches for a role that the UI does not send for that role, each
#: with what stops it. A role whose call is sent after all is an open finding, not this.
ACCEPTED_MISMATCHES: Dict[CallSite, str] = {
    (
        "components/agent-chat/AgentChatLayout.tsx::AgentChatLayout",
        "listDiscoveryJobs",
        ("Viewer",),
    ): (
        "Sent only by the Quick Start upload, which runs in quick_start mode; "
        "/agentchat sets chat mode, and Quick Start is offered to an Admin only."
    ),
    (
        "components/agent-chat/AgentChatLayout.tsx::AgentChatLayout",
        "setActiveVersion",
        ("Viewer",),
    ): (
        "Sent only by the Quick Start upload, which runs in quick_start mode; "
        "/agentchat sets chat mode, and Quick Start is offered to an Admin only."
    ),
    (
        "components/agent-chat/AgentChatLayout.tsx::AgentChatLayout",
        "startMultiDocDiscovery",
        ("Viewer",),
    ): (
        "Sent only by the Quick Start upload, which runs in quick_start mode; "
        "/agentchat sets chat mode, and Quick Start is offered to an Admin only."
    ),
    (
        "components/agent-chat/AgentChatLayout.tsx::AgentChatLayout",
        "uploadDiscoveryDocument",
        ("Viewer",),
    ): (
        "Sent only by the Quick Start upload, which runs in quick_start mode; "
        "/agentchat sets chat mode, and Quick Start is offered to an Admin only."
    ),
    (
        "components/agent-chat/AgentChatLayout.tsx::AgentChatLayout",
        "uploadMultiDocDiscoveryZip",
        ("Viewer",),
    ): (
        "Sent only by the Quick Start upload, which runs in quick_start mode; "
        "/agentchat sets chat mode, and Quick Start is offered to an Admin only."
    ),
    (
        "components/common/ConfigRevisionSelector.tsx::ConfigRevisionSelector",
        "listConfigProfileRevisions",
        ("Reviewer",),
    ): (
        "Loads revisions for a chosen profile, and the reprocess dialog that renders "
        "it chooses one only while visible; it opens from Reprocess, which "
        "DocumentList offers under canWrite and the document page's action gates "
        "(document-action-gates.ts) offer to Admin and Author."
    ),
    (
        "components/common/CreateConfigProfileModal.tsx::CreateConfigProfileModal",
        "updateConfiguration",
        ("Viewer",),
    ): (
        "Saves only from inside the dialog, which opens from Create profile, rendered "
        "only when ConfigurationVersionsTable's isAdmin prop is set."
    ),
    (
        "components/common/ProcessChangesConfirmModal.tsx::ProcessChangesConfirmModal",
        "getProcessChangesPlan",
        ("Annotator", "Author", "Viewer"),
    ): (
        "Opened by Process Changes, which direct-edit-model.tsx disables for anyone "
        "not Admin or Reviewer; a test-set item confirms a version instead and reads "
        "no plan."
    ),
    (
        "components/common/ReprocessDocumentModal.tsx::ReprocessDocumentModal",
        "getReprocessOptions",
        ("Reviewer", "Viewer"),
    ): (
        "Reads options only for a profile chosen while the dialog is visible; it "
        "opens from Reprocess, offered by DocumentList under canWrite and by the "
        "document page's action gates (document-action-gates.ts) to Admin and Author."
    ),
    (
        "components/config-routing/RoutingConditionsEditor.tsx::ConditionValidate",
        "validateRoutingCondition",
        ("Author", "Viewer"),
    ): (
        "Validate is rendered only while the condition editor is not read-only, and "
        "the configuration page passes routingReadOnly={!isAdmin}."
    ),
    (
        "components/config-routing/RoutingLayout.tsx::RoutingLayout",
        "listReviewQueues",
        ("Author", "Viewer"),
    ): (
        "The configuration page passes routingReadOnly={!isAdmin}, and RoutingLayout "
        "skips the queue list when read-only."
    ),
    (
        "components/config-routing/RoutingTestPanel.tsx::RoutingTestPanel",
        "testRoutingTable",
        ("Author", "Viewer"),
    ): (
        "RoutingLayout mounts the test panel only when not read-only, which the "
        "configuration page sets from !isAdmin."
    ),
    (
        "components/configuration-layout/ConfigRevisionHistoryPanel.tsx::ConfigRevisionHistoryPanel",
        "deleteConfigProfileRevision",
        ("Author", "Viewer"),
    ): (
        "Delete revision is disabled for anyone not Admin, and its confirmation opens "
        "only from that item."
    ),
    (
        "components/configuration-layout/ConfigRevisionHistoryPanel.tsx::ConfigRevisionHistoryPanel",
        "labelConfigProfileRevision",
        ("Viewer",),
    ): (
        "Add or edit label is disabled for a user who cannot write, so its dialog "
        "never opens."
    ),
    (
        "components/configuration-layout/ConfigRevisionHistoryPanel.tsx::ConfigRevisionHistoryPanel",
        "restoreConfigProfileRevision",
        ("Viewer",),
    ): (
        "Restore this revision is disabled for a user who cannot write, so its dialog "
        "never opens."
    ),
    (
        "components/configuration-layout/ConfigurationLayout.tsx::ConfigurationLayout",
        "updateConfiguration",
        ("Viewer",),
    ): (
        "Every save path is gated: Save changes and Restore default need write "
        "access, and Save as default and Save as profile are Admin only."
    ),
    (
        "components/configuration-layout/ConfigurationProfilesPage.tsx::ConfigurationProfilesPage",
        "updateConfiguration",
        ("Viewer",),
    ): (
        "Saves only from Import as New Profile, which ConfigurationVersionsTable "
        "renders only when its isAdmin prop is set."
    ),
    (
        "components/document-actions/EditPageTextDialog.tsx::EditPageTextDialog",
        "processChanges",
        ("Author", "Viewer"),
    ): (
        "Opens only from Edit Page Text, which the document page's action gates "
        "(document-action-gates.ts) offer to Admin only."
    ),
    (
        "components/document-actions/ReextractSectionsDialog.tsx::ReextractSectionsDialog",
        "processChanges",
        ("Author", "Viewer"),
    ): (
        "Opens only from Re-extract, which the document page's action gates "
        "(document-action-gates.ts) offer to Admin and Reviewer."
    ),
    (
        "components/document-actions/ResetPageClassDialog.tsx::ResetPageClassDialog",
        "processChanges",
        ("Author", "Viewer"),
    ): (
        "Opens only from Reset Page Class, which the document page's action gates "
        "(document-action-gates.ts) offer to Admin and Reviewer."
    ),
    (
        "components/document-list/CircuitBreakerBadge.tsx::CircuitBreakerBadge",
        "pauseCircuitBreaker",
        ("Author", "Reviewer", "Viewer"),
    ): (
        "Hands the action to CircuitBreakerPanel, which renders Pause only when "
        "isAdmin."
    ),
    (
        "components/document-list/CircuitBreakerBadge.tsx::CircuitBreakerBadge",
        "probeCircuitBreaker",
        ("Author", "Reviewer", "Viewer"),
    ): (
        "Hands the action to CircuitBreakerPanel, which renders Probe only when "
        "isAdmin."
    ),
    (
        "components/document-list/CircuitBreakerBadge.tsx::CircuitBreakerBadge",
        "resumeCircuitBreaker",
        ("Author", "Reviewer", "Viewer"),
    ): (
        "Hands the action to CircuitBreakerPanel, which renders Resume only when "
        "isAdmin."
    ),
    (
        "components/document-panel/DocumentPanel.tsx::DocumentPanel",
        "claimReview",
        ("Author", "Viewer"),
    ): (
        "Start Review is offered by the document page's action gates "
        "(document-action-gates.ts) to Admin and Reviewer only."
    ),
    (
        "components/document-panel/DocumentPanel.tsx::DocumentPanel",
        "copyToBaseline",
        ("Reviewer", "Viewer"),
    ): (
        "Use As Evaluation Baseline is offered by the document page's action gates "
        "(document-action-gates.ts) to Admin and Author only."
    ),
    (
        "components/document-panel/DocumentPanel.tsx::DocumentPanel",
        "processChanges",
        ("Author", "Viewer"),
    ): (
        "Sent from the page grouping board, which opens only from Regroup, offered by "
        "the document page's action gates (document-action-gates.ts) to Admin and "
        "Reviewer."
    ),
    (
        "components/document-panel/DocumentPanel.tsx::DocumentPanel",
        "skipAllSectionsReview",
        ("Author", "Viewer"),
    ): (
        "Skip All Reviews is offered by the document page's action gates "
        "(document-action-gates.ts) to Admin and Reviewer only."
    ),
    (
        "components/document-panel/DocumentPanel.tsx::DocumentPanel",
        "updateDocumentSections",
        ("Author", "Viewer"),
    ): (
        "Saved from the page grouping board, which opens only from Regroup, offered "
        "by the document page's action gates (document-action-gates.ts) to Admin and "
        "Reviewer."
    ),
    (
        "components/document-panel/DocumentVersionsPanel.tsx::DocumentVersionsPanel",
        "deleteDocumentVersion",
        ("Author", "Reviewer", "Viewer"),
    ): (
        "The Delete version item exists only when isAdmin, and the confirmation opens "
        "only from it."
    ),
    (
        "components/document-panel/EstimatedCostModal.tsx::EstimatedCostModal",
        "getPricing",
        ("Reviewer",),
    ): (
        "Mounts only when the Estimated Cost report is opened, which the document "
        "page's action gates (document-action-gates.ts) offer to Admin, Author and "
        "Viewer."
    ),
    (
        "components/document-panel/MeteringTable.tsx::MeteringTable",
        "getPricing",
        ("Reviewer",),
    ): (
        "Renders only inside EstimatedCostModal, which the document page's action "
        "gates (document-action-gates.ts) keep from a Reviewer."
    ),
    (
        "components/document-panel/TroubleshootModal.tsx::TroubleshootModal",
        "getAgentJobStatus",
        ("Reviewer",),
    ): (
        "Mounts only when the troubleshoot action is shown, which the document page's "
        "action gates (document-action-gates.ts) offer to Admin, Author and Viewer."
    ),
    (
        "components/document-panel/TroubleshootModal.tsx::TroubleshootModal",
        "listAvailableAgents",
        ("Reviewer",),
    ): (
        "Mounts only when the troubleshoot action is shown, which the document page's "
        "action gates (document-action-gates.ts) offer to Admin, Author and Viewer."
    ),
    (
        "components/document-panel/TroubleshootModal.tsx::TroubleshootModal",
        "submitAgentQuery",
        ("Reviewer",),
    ): (
        "Mounts only when the troubleshoot action is shown, which the document page's "
        "action gates (document-action-gates.ts) offer to Admin, Author and Viewer."
    ),
    (
        "components/edit-screen/DocumentEdit.tsx::DocumentEdit",
        "copyToBaseline",
        ("Annotator", "Reviewer", "Viewer"),
    ): (
        "direct-edit-model.tsx sets showBaseline from canWrite, so Use As Evaluation "
        "Baseline is not in the menu."
    ),
    (
        "components/edit-screen/DocumentEdit.tsx::DocumentEdit",
        "processChanges",
        ("Annotator", "Author", "Viewer"),
    ): (
        "direct-edit-model.tsx gives Process Changes a disabled reason for anyone not "
        "Admin or Reviewer."
    ),
    (
        "components/edit-screen/DocumentEdit.tsx::DocumentEdit",
        "saveSectionReviewEdits",
        ("Annotator", "Author", "Viewer"),
    ): (
        "Chosen only when the adapter's reviewerOnly is set "
        "(document-edit-adapter.ts); an Author saves by upload, and an Annotator's or "
        "Viewer's edit page is read-only."
    ),
    (
        "components/edit-screen/DocumentEdit.tsx::DocumentEdit",
        "updateDocumentSections",
        ("Author", "Viewer"),
    ): (
        "The regroup button has a disabled reason for anyone not Admin or Reviewer, "
        "and it is the only way to open the board."
    ),
    (
        "components/edit-screen/DocumentEdit.tsx::DocumentEdit",
        "saveDocumentSectionEdits",
        ("Annotator", "Reviewer", "Viewer"),
    ): (
        "An Annotator's or Viewer's edit page is read-only, so Save is disabled; a "
        "Reviewer's save goes through saveSectionReviewEdits instead "
        "(document-edit-save.ts, reviewerOnly)."
    ),
    (
        "components/edit-screen/DocumentEditPage.tsx::DocumentEditPage",
        "getReviewItem",
        ("Author", "Viewer"),
    ): (
        "needsItemRead in edit-mode.ts requires canWorkReviewQueues, so the review "
        "item is not read."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "claimReviewItem",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "completeReviewItem",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "copyToBaseline",
        ("Annotator", "Reviewer", "Viewer"),
    ): (
        "production-item-edit-model.tsx sets showBaseline from canWrite, so Use As "
        "Evaluation Baseline is not in the menu."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "getReviewItem",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "rejectReviewItem",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "releaseReviewItem",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "saveReviewAnswers",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "saveReviewDraft",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "sendBackReviewItem",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/ProductionItemEdit.tsx::ProductionItemEdit",
        "updateDocumentSections",
        ("Author", "Viewer"),
    ): (
        "Mounts only in queue mode, which decideEditMode (edit-mode.ts) gives only to "
        "a role that works review queues (canWorkReviewQueues)."
    ),
    (
        "components/edit-screen/TestSetItemEdit.tsx::TestSetItemEdit",
        "claimTestSetDocument",
        ("Admin", "Author"),
    ): (
        "Claim is shown only to a role that works test-set queues and is not Admin "
        "(test-set-item-edit-model.tsx), so neither is offered it."
    ),
    (
        "components/edit-screen/TestSetItemEdit.tsx::TestSetItemEdit",
        "completeSectionReview",
        ("Author",),
    ): (
        "Sent only for a review copy, where the model disables Process Changes for an "
        "Author; authored ground truth is saved with saveTestSetDocumentSection."
    ),
    (
        "components/edit-screen/TestSetItemEdit.tsx::TestSetItemEdit",
        "updateConfiguration",
        ("Annotator",),
    ): (
        "The editor slots take only mergedConfig from useConfiguration, and "
        "useConfigurationVersions calls updateConfiguration only from "
        "saveAsNewVersion, which they never call."
    ),
    (
        "components/feature-page/FeaturePage.tsx::FeaturePage",
        "getFeatureLaunchUrl",
        ("Author", "Reviewer", "Viewer"),
    ): (
        "FeaturePage reads isAdmin from its groups prop, and offers the install "
        "prompt and the update handler only to an Admin."
    ),
    (
        "components/feature-page/FeaturePage.tsx::FeaturePage",
        "subscribeFeature",
        ("Author", "Reviewer", "Viewer"),
    ): (
        "The subscribe handler is passed only for an Admin (isAdmin from the groups "
        "prop)."
    ),
    (
        "components/feature-page/FeaturePage.tsx::FeaturePage",
        "unsubscribeFeature",
        ("Author", "Reviewer", "Viewer"),
    ): ("Cancel is offered only to an Admin holding a simulated subscription."),
    (
        "components/genaiidp-layout/GenAIIDPLayout.tsx::GenAIIDPLayout",
        "abortWorkflow",
        ("Reviewer", "Viewer"),
    ): (
        "The layout only places abortWorkflows in DocumentsContext; DocumentList "
        "passes onAbort under canWrite and the document page's action gates "
        "(document-action-gates.ts) offer Abort to Admin and Author."
    ),
    (
        "components/genaiidp-layout/GenAIIDPLayout.tsx::GenAIIDPLayout",
        "deleteDocument",
        ("Reviewer", "Viewer"),
    ): (
        "The layout only places deleteDocuments in DocumentsContext; DocumentList "
        "passes onDelete under canWrite and the document page's action gates "
        "(document-action-gates.ts) offer Delete to Admin and Author."
    ),
    (
        "components/genaiidp-layout/GenAIIDPLayout.tsx::GenAIIDPLayout",
        "reprocessDocument",
        ("Reviewer", "Viewer"),
    ): (
        "The layout only places reprocessDocuments in DocumentsContext; DocumentList "
        "passes onReprocess under canWrite and the document page's action gates "
        "(document-action-gates.ts) offer Reprocess to Admin and Author."
    ),
    (
        "components/model-config-limits-layout/ModelConfigLimitsLayout.tsx::ModelConfigLimitsLayout",
        "restoreDefaultModelConfigLimits",
        ("Author", "Viewer"),
    ): (
        "Restore default (All), the only opener of its dialog, sits in an Admin-only "
        "block."
    ),
    (
        "components/pages-panel/PageTextEditorModal.tsx::PageTextEditorModal",
        "uploadDocument",
        ("Reviewer", "Viewer"),
    ): (
        "PagesPanel renders the editor without isReadOnly, which defaults to "
        "read-only, so Save is not rendered."
    ),
    (
        "components/pricing-layout/PricingLayout.tsx::PricingLayout",
        "restoreDefaultPricing",
        ("Author", "Viewer"),
    ): (
        "Restore default (All), the only opener of its dialog, sits in an Admin-only "
        "block."
    ),
    (
        "components/review-bulk/BulkSkipModal.tsx::BulkSkipModal",
        "bulkSkipAllReviews",
        ("Annotator", "Author", "Viewer"),
    ): (
        "The dialog opens only from Skip actions, which the queue page offers under "
        "canReview and DocumentList adds only when canReview."
    ),
    (
        "components/review-bulk/BulkSkipModal.tsx::ProfileSelect",
        "getConfigVersions",
        ("Annotator",),
    ): (
        "Mounts only in the dialog's profile mode, which opens from Skip actions the "
        "queue page offers under canReview, so an Annotator never opens it."
    ),
    (
        "components/review-bulk/SendToReviewModal.tsx::SendToReviewModal",
        "sendToReview",
        ("Author", "Viewer"),
    ): (
        "Opens from Send to review, which DocumentList adds when canReview and the "
        "document page's action gates (document-action-gates.ts) offer to Admin and "
        "Reviewer."
    ),
    (
        "components/review-queues/QueueDefinitionModal.tsx::QueueDefinitionModal",
        "createReviewQueue",
        ("Annotator", "Author", "Reviewer"),
    ): (
        "Sends only from Save or Reload while visible, and both the queue page and "
        "the test-set queue page open it only from their isAdmin Settings button."
    ),
    (
        "components/review-queues/QueueDefinitionModal.tsx::QueueDefinitionModal",
        "listReviewQueues",
        ("Annotator", "Author", "Reviewer"),
    ): (
        "Sends only from Save or Reload while visible, and both the queue page and "
        "the test-set queue page open it only from their isAdmin Settings button."
    ),
    (
        "components/review-queues/QueueDefinitionModal.tsx::QueueDefinitionModal",
        "updateReviewQueue",
        ("Annotator", "Author", "Reviewer"),
    ): (
        "Sends only from Save or Reload while visible, and both the queue page and "
        "the test-set queue page open it only from their isAdmin Settings button."
    ),
    (
        "components/review-queues/QueueDefinitionModal.tsx::QueueDefinitionModal",
        "updateTestSetQueue",
        ("Annotator", "Author", "Reviewer"),
    ): (
        "Sends only from Save or Reload while visible, and both the queue page and "
        "the test-set queue page open it only from their isAdmin Settings button."
    ),
    (
        "components/review-queues/ReviewCompletionModal.tsx::ReviewCompletionModal",
        "getReviewCompletionPlan",
        ("Author", "Viewer"),
    ): (
        "Rendered only to complete a queue item, and decideEditMode (edit-mode.ts) "
        "gives queue mode only to a role that works review queues."
    ),
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "forceReleaseReviewItem",
        ("Annotator", "Reviewer"),
    ): (
        "Sent only from the supervisor dialogs (use-supervisor-actions.tsx), which "
        "open from the Admin row menu and the Admin-only queue actions."
    ),
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "getReviewQueueReferences",
        ("Annotator", "Reviewer"),
    ): (
        "useQueueReferences is given isAdmin ? queueId : null and reads nothing for a "
        "null id."
    ),
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "listAnnotators",
        ("Reviewer",),
    ): ("Read only in openSettings and the supervisor assign dialog, both Admin only."),
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "moveReviewItem",
        ("Annotator", "Reviewer"),
    ): (
        "Sent only from the supervisor dialogs (use-supervisor-actions.tsx), which "
        "open from the Admin row menu and the Admin-only queue actions."
    ),
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "reassignReviewItem",
        ("Annotator", "Reviewer"),
    ): (
        "Sent only from the supervisor dialogs (use-supervisor-actions.tsx), which "
        "open from the Admin row menu and the Admin-only queue actions."
    ),
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "skipReviewItem",
        ("Annotator", "Reviewer"),
    ): (
        "Sent only from the supervisor dialogs (use-supervisor-actions.tsx), which "
        "open from the Admin row menu and the Admin-only queue actions."
    ),
    (
        "components/test-studio/AddDocumentsModals.tsx::AddDocumentsModals",
        "addDocumentsToTestSet",
        ("Author",),
    ): (
        "Sent from the bucket-pattern dialog, whose opener is disabled for anyone not "
        "Admin."
    ),
    (
        "components/test-studio/AddDocumentsModals.tsx::AddDocumentsModals",
        "listBucketFiles",
        ("Author",),
    ): (
        "Check Files is in the bucket-pattern dialog, whose opener is disabled for "
        "anyone not Admin."
    ),
    (
        "components/test-studio/AddProcessedDocumentsModal.tsx::AddProcessedDocumentsModal",
        "addDocumentsToTestSetByKey",
        ("Reviewer", "Viewer"),
    ): (
        "DocumentList mounts it only from onAddToTestSet, which it passes when isAdmin."
    ),
    (
        "components/test-studio/AddProcessedDocumentsModal.tsx::AddProcessedDocumentsModal",
        "getTestSets",
        ("Reviewer", "Viewer"),
    ): (
        "DocumentList mounts it only from onAddToTestSet, which it passes when isAdmin."
    ),
    (
        "components/test-studio/AnnotationWorkspace.tsx::AnnotationQueuePage",
        "assignTestSetDocuments",
        ("Annotator", "Author"),
    ): ("Sent from the assign dialog, which only isAdmin controls open."),
    (
        "components/test-studio/AnnotationWorkspace.tsx::AnnotationQueuePage",
        "claimTestSetDocument",
        ("Admin", "Author"),
    ): (
        "claimsWork is canWorkTestSetQueues and not Admin, so neither role is offered "
        "Claim."
    ),
    (
        "components/test-studio/AnnotationWorkspace.tsx::AnnotationQueuePage",
        "listAnnotators",
        ("Annotator", "Author"),
    ): ("Read only in openAssign and openSettings, which only isAdmin controls call."),
    (
        "components/test-studio/AnnotationWorkspace.tsx::AnnotationQueuePage",
        "listTestSetQueues",
        ("Author",),
    ): (
        "The mount effect returns early when not Admin, and the other reads are in "
        "the Admin-only dialogs."
    ),
    (
        "components/test-studio/AnnotationWorkspace.tsx::AnnotationQueuePage",
        "removeDocumentsFromTestSet",
        ("Annotator",),
    ): ("The delete row item that opens its confirmation is added only when isAdmin."),
    (
        "components/test-studio/CreateTestSetWizard.tsx::CreateTestSetWizard",
        "addTestSet",
        ("Author",),
    ): (
        "Sent only for the existing-files source, whose tile is offered to an Admin "
        "only."
    ),
    (
        "components/test-studio/CreateTestSetWizard.tsx::CreateTestSetWizard",
        "listBucketFiles",
        ("Author",),
    ): (
        "Check matching files is in the existing-files source, whose tile is offered "
        "to an Admin only."
    ),
}

#: Pages a role reaches without its side navigation linking them, whose own calls the
#: server refuses for that role: pages of refusals that a route guard would hide. Each
#: shields every mismatch of its page and role that no call-site entry above records,
#: and its value is what the user sees and the :data:`TRACKING_ISSUES` issue that owns it.
OPEN_PAGE_FINDINGS: Dict[Tuple[str, str], Tuple[str, int]] = {
    ("/agentchat/*", "Reviewer"): (
        "Agent Chat reads the profile list on mount and sends chat turns, both "
        "refused to a Reviewer.",
        2316,
    ),
    ("/documents/agents", "Reviewer"): (
        "The document agents page lists the available agents on mount, refused to a "
        "Reviewer.",
        2316,
    ),
    ("/documents/agents/*", "Reviewer"): (
        "The document agents page lists the available agents on mount, refused to a "
        "Reviewer.",
        2316,
    ),
    ("/documents/capacity-planning", "Reviewer"): (
        "Capacity planning reads the profile list on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/config", "Reviewer"): (
        "The Configuration Profiles list reads the profile list on mount, refused to a "
        "Reviewer.",
        2316,
    ),
    ("/documents/config/:profile", "Reviewer"): (
        "A configuration profile's page reads the profile list on mount, refused to a "
        "Reviewer.",
        2316,
    ),
    ("/documents/custom-models", "Reviewer"): (
        "Custom models reads the test sets on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/custom-models", "Viewer"): (
        "Custom models reads the test sets on mount, refused to a Viewer.",
        2317,
    ),
    ("/documents/custom-models/:jobId", "Reviewer"): (
        "A fine-tuning job's page offers Delete and Create profile, both refused to a "
        "Reviewer.",
        2316,
    ),
    ("/documents/custom-models/:jobId", "Viewer"): (
        "A fine-tuning job's page offers Delete and Create profile to a Viewer, and "
        "both are refused.",
        2317,
    ),
    ("/documents/discovery", "Reviewer"): (
        "Discovery lists its jobs on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/discovery", "Viewer"): (
        "Discovery lists its jobs on mount, refused to a Viewer.",
        2317,
    ),
    ("/documents/discovery/job/:jobId", "Reviewer"): (
        "A discovery job's page lists the jobs on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/discovery/job/:jobId", "Viewer"): (
        "A discovery job's page lists the jobs on mount, refused to a Viewer.",
        2317,
    ),
    ("/documents/mcp", "Reviewer"): (
        "The MCP page reads the profile list on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/model-limits", "Reviewer"): (
        "Model limits reads the limits on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/prefix-mappings", "Reviewer"): (
        "Prefix mappings reads the profile list on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/pricing", "Reviewer"): (
        "Pricing reads the prices on mount, refused to a Reviewer.",
        2316,
    ),
    ("/documents/upload", "Reviewer"): (
        "Upload reads the profile list and the samples on mount, and its upload is "
        "refused to a Reviewer.",
        2316,
    ),
    ("/documents/upload", "Viewer"): (
        "Upload's purpose, uploading a document, is refused to a Viewer.",
        2317,
    ),
    ("/documents/users", "Reviewer"): (
        "User management reads the profile list on mount before its Admin check, "
        "refused to a Reviewer.",
        2316,
    ),
}

#: The case that motivated this gate, measured through the dialog that sends it. It
#: goes with its :data:`OPEN_FINDINGS` entry when the bug is fixed.
SKIP_BY_PROFILE = (
    "components/review-bulk/BulkSkipModal.tsx::ProfileSelect",
    "getConfigVersions",
    "Reviewer",
    "/review-queues/queues/:queue",
    (
        "components/review-queues/ReviewQueuePage.tsx::ReviewQueuePage",
        "components/review-bulk/BulkSkipModal.tsx::BulkSkipModal",
        "components/review-bulk/BulkSkipModal.tsx::ProfileSelect",
        "hooks/use-configuration-versions.ts::useConfigurationVersions()",
        "graphql/generated/index.ts::getConfigVersions",
    ),
)


def _call_site_roles() -> Dict[Tuple[str, str, str], str]:
    """Each recorded (component, operation, role), and the constant recording it."""
    found: Dict[Tuple[str, str, str], str] = {}
    for name, entries in (
        ("OPEN_FINDINGS", OPEN_FINDINGS),
        ("ACCEPTED_MISMATCHES", ACCEPTED_MISMATCHES),
    ):
        for owner, operation, roles in entries:
            for role in roles:
                found.setdefault((owner, operation, role), name)
    return found


def _describe(mismatch: derived.Mismatch) -> str:
    return (
        f"{mismatch.path} {mismatch.role}: {mismatch.operation} under "
        f"{mismatch.owner}, via {' > '.join(mismatch.chain)}"
    )


def test_no_call_site_role_is_recorded_twice() -> None:
    seen: Dict[Tuple[str, str, str], List[str]] = {}
    for name, entries in (
        ("OPEN_FINDINGS", OPEN_FINDINGS),
        ("ACCEPTED_MISMATCHES", ACCEPTED_MISMATCHES),
    ):
        for owner, operation, roles in entries:
            assert len(set(roles)) == len(roles), f"{name} repeats a role: {roles}"
            for role in roles:
                seen.setdefault((owner, operation, role), []).append(name)
    twice = {key: names for key, names in seen.items() if len(names) > 1}
    assert not twice, f"recorded more than once: {twice}"


def test_every_mismatch_is_recorded() -> None:
    """Universe closure: a mismatch no entry records is unaccounted for."""
    recorded = _call_site_roles()
    unaccounted = [
        _describe(m)
        for m in derived.mismatches()
        if (m.owner, m.operation, m.role) not in recorded
        and (m.path, m.role) not in OPEN_PAGE_FINDINGS
    ]
    assert not unaccounted, (
        "A role can reach a page that sends an operation the API refuses it, and no "
        "entry records it. Fix the page, or record the call site in OPEN_FINDINGS (it "
        "is sent and refused) or ACCEPTED_MISMATCHES (with what stops it being sent):"
        "\n" + "\n".join(sorted(set(unaccounted)))
    )


def test_every_recorded_call_site_role_is_still_measured() -> None:
    """Staleness: a recorded role the derivation no longer measures must be deleted."""
    measured = {(m.owner, m.operation, m.role) for m in derived.mismatches()}
    stale = sorted(
        f"{name}: {key}"
        for key, name in _call_site_roles().items()
        if key not in measured
    )
    assert not stale, (
        "These call sites no longer send the operation for the role; delete them: "
        + "; ".join(stale)
    )


def test_every_page_entry_still_shields_a_refusal() -> None:
    recorded = _call_site_roles()
    shielded: Set[Tuple[str, str]] = {
        (m.path, m.role)
        for m in derived.mismatches()
        if (m.owner, m.operation, m.role) not in recorded
    }
    vacuous = sorted(set(OPEN_PAGE_FINDINGS) - shielded)
    assert not vacuous, (
        f"each of these page entries shields nothing; delete it: {vacuous}"
    )


@pytest.mark.parametrize("page, role", sorted(OPEN_PAGE_FINDINGS))
def test_a_page_entry_is_one_its_role_is_not_linked_to(page: str, role: str) -> None:
    """A page the role's side navigation links is one the role is meant to use, so its
    refusals are recorded call site by call site, not as a page."""
    assert role in derived.pages_by_path()[page], f"{role} does not reach {page}"
    assert role not in derived.navigation_pages().get(page, frozenset()), (
        f"the side navigation links {page} for a {role}; record its refusals per call site"
    )


def test_the_side_navigation_is_read_per_role() -> None:
    """The premise above is only as good as this reading, which would pass every page
    entry vacuously if it found no links."""
    linked = derived.navigation_pages()
    assert linked.get("/documents/users") == {"Admin"}
    assert {"Admin", "Author", "Viewer"} <= linked.get("/documents/config", frozenset())
    assert "Reviewer" not in linked.get("/documents/config", frozenset())
    assert {"Annotator", "Reviewer"} <= linked.get("/my-work/tasks", frozenset())


@pytest.mark.parametrize("site", sorted(OPEN_FINDINGS), ids=lambda s: f"{s[0]}-{s[1]}")
def test_every_open_finding_is_measured_on_its_page(site: CallSite) -> None:
    owner, operation, roles = site
    page = OPEN_FINDINGS[site][0]
    measured = {
        m.role
        for m in derived.mismatches()
        if m.owner == owner and m.operation == operation and m.path == page
    }
    assert set(roles) <= measured, f"not measured on {page}: {set(roles) - measured}"


def test_every_open_finding_names_a_tracking_issue() -> None:
    """Ownership: every open entry names its issue, and every listed issue owns one."""
    cited = [value[-1] for value in OPEN_FINDINGS.values()] + [
        value[-1] for value in OPEN_PAGE_FINDINGS.values()
    ]
    unknown = sorted({issue for issue in cited if issue not in TRACKING_ISSUES})
    assert not unknown, (
        f"name an issue listed in TRACKING_ISSUES ({ISSUES_URL}<number>): {unknown}"
    )
    fixed = sorted(set(TRACKING_ISSUES) - set(cited))
    assert not fixed, (
        "no open entry names these issues any more; delete them from TRACKING_ISSUES "
        f"and close them: {[ISSUES_URL + str(issue) for issue in fixed]}"
    )


def test_function_url_routes_sharing_a_path_keep_the_groups_both_admit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routes = {"POST /x": {"groups": ["Admin", "Author"]}}
    routes["GET /x"] = {"groups": ["Admin", "Viewer"]}
    monkeypatch.setattr(
        derived,
        "expectations",
        lambda: {"function_url_endpoints": {"e": {"routes": routes}}},
    )
    derived.function_url_routes.cache_clear()
    try:
        assert derived.function_url_routes() == {"/x": frozenset({"Admin"})}
    finally:
        derived.function_url_routes.cache_clear()


def test_the_skip_by_profile_case_is_measured_through_its_dialog() -> None:
    owner, operation, role, page, chain = SKIP_BY_PROFILE
    found = [
        m
        for m in derived.mismatches()
        if (m.owner, m.operation, m.role, m.path) == (owner, operation, role, page)
    ]
    assert found, f"the derivation no longer finds {role} > {operation} on {page}"
    assert found[0].chain[-len(chain) :] == chain, found[0].chain


def test_every_operation_a_page_sends_is_in_the_expectations_file() -> None:
    unknown = sorted(
        {
            call.operation
            for _, calls in derived.page_calls()
            for call in calls
            if derived.operation_groups(call.operation) is None
        }
    )
    assert not unknown, (
        f"the UI sends operations the expectations file lacks: {unknown}"
    )


def test_every_route_container_in_the_tree_is_read() -> None:
    """A ``<Routes>`` the walk never reaches would hide every page under it."""
    containers = {
        chunk.key
        for module in derived.modules().values()
        for chunk in module.chunks
        if derived.is_container(chunk.key)
    }
    read = set(derived.expanded_containers())
    for page in derived.pages():
        read |= {
            (node[0], node[1]) for node, _ in derived.walk(page.roots, False).roles
        }
    unread = sorted(containers - read)
    assert containers and not unread, f"route containers no page reads: {unread}"


def test_the_queue_page_admits_the_roles_its_guard_names() -> None:
    guard = derived.evaluate_name("routes/ReviewQueuesRoutes.tsx", "QUEUE_ROLES")
    assert isinstance(guard, tuple)
    assert derived.pages_by_path()["/review-queues/queues/:queue"] == frozenset(guard)


def test_the_annotator_only_shell_has_no_document_list() -> None:
    reach = derived.pages_by_path()
    assert "Annotator" not in reach["/documents"]
    assert "Annotator" in reach["/my-work/tasks"]


def test_every_role_flag_the_user_role_hook_defines_is_read() -> None:
    """A flag the derivation cannot read is a condition it treats as possibly true."""
    key = derived.statement(derived.USER_ROLE_HOOK, "default")
    chunk = derived.chunk_of(key)
    code = derived.modules()[key[0]].views.code[chunk.start : chunk.end]
    defined = set(re.findall(r"^  const ((?:is|can)[A-Z]\w*) = ", code, re.M))
    returned = defined & set(derived.body(key).members or ())
    assert returned and returned <= set(derived.flag_roles()), returned - set(
        derived.flag_roles()
    )
    assert derived.flag_roles()["isAnnotatorOnly"] == {"Annotator"}
    assert derived.flag_roles()["canReview"] == {"Admin", "Reviewer"}


def test_the_role_guard_admits_a_user_in_any_of_its_roles() -> None:
    """The derivation reads ``RequireRole`` as admitting a user in any listed group."""
    key = derived.statement(*derived.ROLE_GUARD)
    chunk = derived.chunk_of(key)
    text = derived.modules()[key[0]].views.skeleton[chunk.start : chunk.end]
    assert "groups.some((g) => roles.includes(g))" in text


FIXTURE = {
    "App.tsx": """
        import Routes from './routes/Routes';

        const App = (): React.JSX.Element => <Routes />;

        export default App;
    """,
    "routes/Routes.tsx": """
        import AuthRoutes from './AuthRoutes';

        const Routes = (): React.JSX.Element => <AuthRoutes />;

        export default Routes;
    """,
    "routes/AuthRoutes.tsx": """
        import { Route, Routes } from 'react-router';

        import QueuePage from '../components/QueuePage';
        import RequireRole from './RequireRole';

        const QUEUE_ROLES = ['Admin', 'Reviewer', 'Viewer'] as const;

        const AuthRoutes = (): React.JSX.Element => (
          <Routes>
            <Route
              path="/queues/:queue"
              element={
                <RequireRole roles={QUEUE_ROLES}>
                  <QueuePage />
                </RequireRole>
              }
            />
          </Routes>
        );

        export default AuthRoutes;
    """,
    "routes/RequireRole.tsx": """
        import useUserRole from '../hooks/use-user-role';

        const RequireRole = ({ roles, children }: Props): React.JSX.Element => {
          const { groups } = useUserRole();
          if (!groups.some((g) => roles.includes(g))) {
            return <p />;
          }
          return <>{children}</>;
        };

        export default RequireRole;
    """,
    "hooks/use-user-role.ts": """
        export const APP_GROUPS = ['Admin', 'Author', 'Reviewer', 'Viewer'];

        const useUserRole = () => {
          const groups = readGroups();
          const isAdmin = groups.includes('Admin');
          const isReviewer = groups.includes('Reviewer');
          const canReview = isAdmin || isReviewer;
          return {
            groups,
            isAdmin,
            canReview,
          };
        };

        export default useUserRole;
    """,
    "api/client.ts": """
        export const generateClient = () => ({ graphql: async (request: unknown) => request });
    """,
    "graphql/generated/index.ts": """
        export const getQueue = /* GraphQL */ `
          query GetQueue {
            getQueue {
              id
            }
          }
        `;

        export const listThings = /* GraphQL */ `
          query ListThings {
            listThings {
              id
            }
          }
        `;

        export const removeThing = /* GraphQL */ `
          mutation RemoveThing($id: String!) {
            removeThing(id: $id)
          }
        `;

        export const adminThing = /* GraphQL */ `
          mutation AdminThing {
            adminThing
          }
        `;
    """,
    "hooks/use-things.ts": """
        import { useEffect, useState } from 'react';

        import { generateClient } from '../api/client';
        import { listThings, removeThing } from '../graphql/generated';

        const client = generateClient();

        const useThings = () => {
          const [things, setThings] = useState([]);
          const load = async () => {
            setThings(await client.graphql({ query: listThings }));
          };
          const remove = async (id: string) => {
            await client.graphql({ query: removeThing, variables: { id } });
          };
          useEffect(() => {
            load();
          }, []);
          return {
            things,
            remove,
          };
        };

        export default useThings;
    """,
    "components/QueuePage.tsx": """
        import { useEffect } from 'react';

        import { generateClient } from '../api/client';
        import { getQueue } from '../graphql/generated';
        import useUserRole from '../hooks/use-user-role';
        import AdminPanel from './AdminPanel';
        import SkipDialog from './SkipDialog';

        const client = generateClient();

        const QueuePage = (): React.JSX.Element => {
          const { isAdmin, canReview } = useUserRole();
          useEffect(() => {
            client.graphql({ query: getQueue });
          }, []);
          return (
            <div>
              {canReview && <SkipDialog />}
              {isAdmin && <AdminPanel />}
            </div>
          );
        };

        export default QueuePage;
    """,
    "components/SkipDialog.tsx": """
        import useThings from '../hooks/use-things';

        const SkipDialog = (): React.JSX.Element => {
          const { things } = useThings();
          return <ul>{things.length}</ul>;
        };

        export default SkipDialog;
    """,
    "components/AdminPanel.tsx": """
        import { generateClient } from '../api/client';
        import { adminThing } from '../graphql/generated';

        const client = generateClient();

        const AdminPanel = (): React.JSX.Element => {
          const run = async () => {
            await client.graphql({ query: adminThing });
          };
          return <button onClick={run} />;
        };

        export default AdminPanel;
    """,
}

FIXTURE_EXPECTATIONS = """
operations:
  getQueue:
    groups: [Admin, Reviewer, Viewer]
  listThings:
    groups: [Admin, Author, Viewer]
  removeThing:
    groups: [Admin]
  adminThing:
    groups: [Admin]
function_url_endpoints: {}
"""


def test_a_dialog_s_mount_read_refusing_a_role_its_page_admits_is_found(
    tmp_path: Path,
) -> None:
    """The shape of the Skip All Reviews by profile case, in a tree of its own: a guard
    admitting Author out of the page (its mount read refuses Author), a dialog shown
    under ``canReview`` whose hook reads on mount what refuses a Reviewer, a hook member
    the dialog does not take, and an ``isAdmin`` panel. Exactly one mismatch exists."""
    source = tmp_path / "src"
    for rel, text in FIXTURE.items():
        target = source / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    expectations = tmp_path / "expectations.yaml"
    expectations.write_text(FIXTURE_EXPECTATIONS, encoding="utf-8")
    with derived.reading(source, expectations):
        found = derived.mismatches()
    assert [(m.path, m.role, m.operation, m.owner) for m in found] == [
        (
            "/queues/:queue",
            "Reviewer",
            "listThings",
            "components/SkipDialog.tsx::SkipDialog",
        )
    ]
    assert found[0].chain[-4:] == (
        "components/QueuePage.tsx::QueuePage",
        "components/SkipDialog.tsx::SkipDialog",
        "hooks/use-things.ts::useThings()",
        "graphql/generated/index.ts::listThings",
    )
