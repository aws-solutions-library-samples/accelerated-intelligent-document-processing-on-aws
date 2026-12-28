# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Headless template transformation for IDP CloudFormation templates.

Transforms a standard IDP CloudFormation template into a headless version
by removing UI, the UI REST API, Cognito, WAF, Agent, HITL, and Knowledge
Base resources. The resulting template is suitable for API-only deployments
(e.g., GovCloud regions or headless use cases).
"""

import logging
import os
import re
from typing import Any, Dict, List, NamedTuple, Optional, Set

import yaml

logger = logging.getLogger(__name__)

#: The root template's upgrade neutraliser, ordered after every other resource by
#: ``DependsOn`` and, for conditional resources, ``OrderAfter`` (``Fn::If`` entries
#: holding a ``Ref``). A transform that removes resources or conditions removes them
#: from that ordering too (:func:`prune_upgrade_neutraliser_ordering`).
UPGRADE_NEUTRALISER = "UpgradeNeutraliser"

#: The top-level ``Metadata`` key in which the main template declares the layout
#: these transformers are written for, and the one value they read. A template's
#: removal and rewrite rules name logical ids, so a transformer applied to a
#: template of another layout removes the wrong set without noticing: the release
#: that made every function a container image renamed or replaced the resources the
#: earlier transformers name, and one of those, run over it, writes a template
#: CloudFormation refuses. A release whose template change would make a transformer
#: of the previous value write a wrong or invalid template raises the value in
#: ``template.yaml`` and here together; a change that only adds something the older
#: transformer leaves in place harmlessly (an unused parameter, a condition or rule
#: whose parameters are still declared) does not. ``test_template_transform_format.py``
#: holds the two equal.
TRANSFORM_FORMAT_KEY = "IdpTransformFormat"
#: 3: section vector search (#2176) added resources both transforms remove.
SUPPORTED_TRANSFORM_FORMAT = 3


class TemplateFormatError(ValueError):
    """The template declares a transform format this transformer does not read."""


def check_transform_format(template: Dict[str, Any], variant: str) -> None:
    """Refuse a template whose declared transform format is not the supported one.

    A newer format means the template comes from a later release than this
    ``idp_sdk``, which is what an older ``idp-cli deploy --headless`` or
    ``--govcloud`` meets when it downloads the latest published template. No
    declaration means a release before the format was declared, whose resources
    this transformer does not name either.
    """
    metadata = template.get("Metadata")
    declared = (
        metadata.get(TRANSFORM_FORMAT_KEY) if isinstance(metadata, dict) else None
    )
    description = str(template.get("Description") or "")
    release = re.search(r"\(v([0-9][^)]*)\)\s*$", description)
    source = (
        f"the template of release {release.group(1)}" if release else "the template"
    )
    if declared is None:
        raise TemplateFormatError(
            f"{source} declares no {TRANSFORM_FORMAT_KEY} in its Metadata, so it "
            "comes from a release before the one this idp-cli was made for, and the "
            f"{variant} transform of this idp-cli would remove the wrong resources "
            "from it. Transform it with the idp-cli of that release, or deploy that "
            "release with --from-code from its own checkout."
        )
    if isinstance(declared, bool) or not isinstance(declared, int):
        raise TemplateFormatError(
            f"{source} declares {TRANSFORM_FORMAT_KEY}: {declared!r} in its "
            "Metadata, which is not a whole number; it was not made by an IDP "
            "release, and the transform does not read it."
        )
    if declared > SUPPORTED_TRANSFORM_FORMAT:
        raise TemplateFormatError(
            f"{source} declares transform format {declared}, and this idp-cli reads "
            f"format {SUPPORTED_TRANSFORM_FORMAT} only, so its {variant} transform "
            "would remove the wrong resources. Upgrade idp-cli to the release of "
            "the template (check out that release and run `make setup`; see "
            "docs/idp-cli.md#installation), or deploy with --from-code from that "
            "release's checkout."
        )
    if declared < SUPPORTED_TRANSFORM_FORMAT:
        raise TemplateFormatError(
            f"{source} declares transform format {declared}, older than the format "
            f"{SUPPORTED_TRANSFORM_FORMAT} this idp-cli reads, so its {variant} "
            "transform would remove the wrong resources. Transform it with the "
            "idp-cli of that release, or deploy that release with --from-code "
            "from its own checkout."
        )


#: The condition that creates section vector search's resources (#2176).
SECTION_VECTORS_CONDITION = "ShouldCreateSectionVectors"
#: The stack parameter that sets it.
SECTION_VECTORS_PARAMETER = "SectionVectorSearch"


def _collapse_section_vector_ifs(node: Any) -> Any:
    """Each ``Fn::If [ShouldCreateSectionVectors, a, b]`` replaced by ``b``."""
    if isinstance(node, dict):
        branch = node.get("Fn::If")
        if (
            len(node) == 1
            and isinstance(branch, list)
            and len(branch) == 3
            and branch[0] == SECTION_VECTORS_CONDITION
        ):
            return _collapse_section_vector_ifs(branch[2])
        return {k: _collapse_section_vector_ifs(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_collapse_section_vector_ifs(v) for v in node]
    return node


def force_section_vectors_off(template: Dict[str, Any]) -> None:
    """Leave section vector search (#2176) out of a transformed template.

    Both transforms leave it out: headless removes the agents that search it, and
    GovCloud has no multimodal embedding model to write it and no
    ``AWS::S3Vectors::*`` resource types (cfn-lint's us-gov-west-1 registry), so
    a resource left under a false condition still fails E3006 there. The
    resources and outputs under ``ShouldCreateSectionVectors`` are removed, every
    ``Fn::If`` on it takes its else branch, and the condition itself stays, made
    false, for the conditions built on it. Call it before
    ``prune_upgrade_neutraliser_ordering``, which drops the removed names from
    the neutraliser's ordering.
    """
    conditions = template.get("Conditions", {})
    if SECTION_VECTORS_CONDITION not in conditions:
        return
    for section in ("Resources", "Outputs"):
        entries = template.get(section) or {}
        for name in [
            n
            for n, body in entries.items()
            if isinstance(body, dict)
            and body.get("Condition") == SECTION_VECTORS_CONDITION
        ]:
            del entries[name]
    for section in ("Resources", "Outputs"):
        if section in template:
            template[section] = _collapse_section_vector_ifs(template[section])
    conditions[SECTION_VECTORS_CONDITION] = {"Fn::Equals": ["false", "true"]}
    # The parameter now selects nothing: offering it would invite a setting that
    # is silently ignored. The condition reads it, so it is pinned there instead.
    parameters = template.get("Parameters") or {}
    if SECTION_VECTORS_PARAMETER in parameters:
        del parameters[SECTION_VECTORS_PARAMETER]
    interface = (template.get("Metadata") or {}).get(
        "AWS::CloudFormation::Interface"
    ) or {}
    interface.get("ParameterLabels", {}).pop(SECTION_VECTORS_PARAMETER, None)
    if interface.get("ParameterGroups"):
        for group in interface["ParameterGroups"]:
            names = group.get("Parameters") or []
            if SECTION_VECTORS_PARAMETER in names:
                names.remove(SECTION_VECTORS_PARAMETER)
        interface["ParameterGroups"] = [
            g for g in interface["ParameterGroups"] if g.get("Parameters")
        ]
    logger.info(f"Removed section vector search ({SECTION_VECTORS_CONDITION})")


def _named_in(node: Any) -> Set[str]:
    """Every resource or condition name ``node`` refers to through ``Ref``, ``GetAtt``
    or the first argument of ``If``, in short or long form."""
    found: Set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("Ref", "!Ref") and isinstance(value, str):
                found.add(value)
            elif key in ("Fn::GetAtt", "!GetAtt"):
                target = value.split(".", 1)[0] if isinstance(value, str) else value[0]
                found.add(str(target))
            elif key in ("Fn::If", "!If") and isinstance(value, list) and value:
                found.add(str(value[0]))
                for item in value[1:]:
                    found |= _named_in(item)
            else:
                found |= _named_in(value)
    elif isinstance(node, list):
        for item in node:
            found |= _named_in(item)
    return found


def prune_upgrade_neutraliser_ordering(template: Dict[str, Any]) -> int:
    """Drop the neutraliser's ordering entries that name what the template no longer
    declares, and the ``OrderAfter`` entries that order nothing (the GovCloud
    transform collapses ``If [UseCloudFrontHosting, Ref <a CloudFront resource>,
    Ref AWS::NoValue]`` to a bare ``Ref AWS::NoValue``). Returns how many were
    dropped."""
    resources = template.get("Resources") or {}
    body = resources.get(UPGRADE_NEUTRALISER)
    if not isinstance(body, dict):
        return 0
    known = set(resources) | set(template.get("Conditions") or {})
    known |= set(template.get("Parameters") or {})
    dropped = 0
    deps = body.get("DependsOn")
    if isinstance(deps, list):
        kept = [d for d in deps if d in resources]
        dropped += len(deps) - len(kept)
        body["DependsOn"] = kept
    props = body.get("Properties") or {}
    order = props.get("OrderAfter")
    if isinstance(order, list):
        kept_order = [
            entry
            for entry in order
            if all(n in known or n.startswith("AWS::") for n in _named_in(entry))
            and any(n in resources for n in _named_in(entry))
        ]
        dropped += len(order) - len(kept_order)
        props["OrderAfter"] = kept_order
    if dropped:
        logger.info(
            f"Dropped {dropped} upgrade-neutraliser ordering entries that name a "
            "removed resource or order nothing"
        )
    return dropped


class PolicyStatementRemoval(NamedTuple):
    """Statements a transform dropped from one IAM or bucket policy document.

    ``resource_identifier`` names the template resource the statements came from
    — for a role's inline policy, ``<RoleLogicalId>.<PolicyName>`` — so a
    permission the transform dropped can be traced back to the role it changed.
    ``narrowed`` counts statements that survived with a shortened principal or
    resource list, which changes the role's effective permissions just as a
    deletion does.
    """

    resource_identifier: str
    reason: str
    removed: int
    narrowed: int = 0


class _PolicyStatementRemovalReporter:
    """Records and reports the policy statements a transform deletes.

    Dropping a statement from a policy document cannot fail at deploy time: a
    policy with fewer statements is still a valid policy, so CloudFormation
    creates the role happily. An over-deletion therefore surfaces only later, as
    an access-denied at runtime in whichever partition the transformed template
    was deployed to, with nothing tying it back to a transform that ran on a
    developer's machine or in a pipeline.

    So every deletion is logged at INFO naming the resource it came from, and
    totalled in a summary line at the end of the transform — the same level at
    which both transformers already report their other removal counts
    (resources, parameters, outputs, conditions, rules).

    ⚠️ INFO is not necessarily *visible*. In-tree, CLI-driven invocations do
    configure it: ``idp_cli.cli`` calls ``logging.basicConfig(level=INFO)`` at
    import, and ``HeadlessTemplateTransformer.__init__`` does so itself. But
    ``GovCloudTemplateTransformer`` configures no logging, and importing
    ``idp_sdk`` configures none either, so a program that instantiates it in a
    fresh interpreter and transforms a template sees nothing — logging's
    last-resort handler only passes WARNING and above, which suppresses the
    pre-existing removal counts just the same. That is why the records also stay
    on the instance: ``policy_statement_removals`` is readable regardless of how
    logging is set up, and is the reliable way for an SDK caller to audit what
    the transform dropped.
    """

    # Lazily created, so the two transformers need no __init__ cooperation.
    _policy_statement_removals: Optional[List[PolicyStatementRemoval]] = None

    @property
    def policy_statement_removals(self) -> List[PolicyStatementRemoval]:
        """Policy-statement deletions this transform made, in removal order."""
        if self._policy_statement_removals is None:
            self._policy_statement_removals = []
        return self._policy_statement_removals

    def _reset_policy_statement_removals(self) -> None:
        """Clear the record, so a reused transformer instance does not accrete."""
        self._policy_statement_removals = []

    def _record_policy_statement_removal(
        self,
        resource_identifier: str,
        reason: str,
        removed: int,
        narrowed: int = 0,
    ) -> None:
        """Record and log statements dropped from one policy document."""
        if removed <= 0 and narrowed <= 0:
            return
        self.policy_statement_removals.append(
            PolicyStatementRemoval(resource_identifier, reason, removed, narrowed)
        )
        detail = f"removed {removed} statement(s)"
        if narrowed:
            detail += f", narrowed {narrowed}"
        logger.info(f"Policy {resource_identifier}: {detail} ({reason})")

    def _log_policy_statement_removal_summary(self) -> None:
        """Log one summary line covering every policy statement dropped."""
        removals = self.policy_statement_removals
        if not removals:
            logger.info("Removed 0 policy statements")
            return
        total = sum(r.removed for r in removals)
        narrowed = sum(r.narrowed for r in removals)
        detail = ", ".join(
            f"{r.resource_identifier} ({r.removed}"
            + (f", {r.narrowed} narrowed" if r.narrowed else "")
            + f": {r.reason})"
            for r in removals
        )
        suffix = f"; narrowed {narrowed} statement(s)" if narrowed else ""
        logger.info(
            f"Removed {total} policy statement(s) from {len(removals)} policy "
            f"document(s){suffix} — {detail}"
        )


class HeadlessTemplateTransformer(_PolicyStatementRemovalReporter):
    """Transform IDP CloudFormation templates for headless (no-UI) deployment.

    This class extracts and removes AWS services that are not needed for
    headless/API-only deployments: CloudFront, the UI REST API, Cognito, WAF,
    Agent/MCP, HITL/A2I, and Knowledge Base resources.

    Usage:
        transformer = HeadlessTemplateTransformer()
        success = transformer.transform(input_path, output_path)

        # Or transform in-memory:
        template = transformer.load_template(input_path)
        template = transformer.apply_transforms(template)
        transformer.save_template(template, output_path)
    """

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        if verbose:
            logging.basicConfig(
                level=logging.DEBUG, format="%(levelname)s: %(message)s"
            )
        else:
            logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

        # ---- Resource sets to remove ----

        self.ui_resources: Set[str] = {
            "CloudFrontDistribution",
            "CloudFrontOriginAccessControl",
            "SecurityHeadersPolicy",
            "WebUIBucket",
            "WebUIBucketPolicy",
            # The prebuilt UI's deployer (src/lambda/webui_deployer).
            "WebUIDeployerRole",
            "WebUIDeployerLogGroup",
            "WebUIDeployerFunction",
            "WebUIDeployment",
            # Checks that a supplied KMS key lets CloudFrontDistribution read
            # WebUIBucket; both are gone in headless mode. The image function
            # and log group serve that check alone.
            "CustomerManagedKmsKeyCloudFrontGrantCheck",
            "CustomerManagedKmsKeyGrantCheckFunction",
            "CustomerManagedKmsKeyGrantCheckFunctionLogGroup",
        }

        # UI-API resources to strip for headless. AWS AppSync has been removed;
        # the interactive UI API is now an API Gateway REST API hosted in the
        # APIRESOLVERSTACK nested stack (its dispatcher invokes these resolver
        # Lambdas). Headless = no UI API, so strip the nested stack and the
        # UI-only resolver Lambdas it fronts. (The former AppSync
        # DataSource/Resolver/GraphQLApi resources no longer exist in the base
        # template, so they are not listed here anymore.)
        self.appsync_resources: Set[str] = {
            # Nested stack hosting the REST API dispatcher + UI resolver Lambdas.
            "APIRESOLVERSTACK",
            # UI-only resolver Lambdas defined in the main template (capacity
            # planning, version check, fine-tuning) — only reachable via the
            # (stripped) UI API, so remove them in headless mode.
            "CalculateCapacityResolverFunction",
            "CalculateCapacityResolverFunctionLogGroup",
            "VersionCheckResolverFunction",
            "VersionCheckResolverFunctionLogGroup",
            # API-Gateway Web UI hosting (WebUIHosting=APIGateway). These only
            # exist to serve the Web UI as an S3 proxy on the UI REST API and to
            # register its Cognito OAuth callback URLs — meaningless in headless
            # mode, and they reference removed resources (APIRESOLVERSTACK,
            # UserPool, UserPoolClient, WebUIBucket), so strip them.
            "WebUIProxyRole",
            "WebUIClientOAuthUrlsG2",
            "WebUIClientOAuthUrlsFunction",
            "WebUIClientOAuthUrlsRole",
            "WebUIClientOAuthUrlsLogGroup",
        }

        self.auth_resources: Set[str] = {
            "UserPool",
            "UserPoolClient",
            "UserPoolDomain",
            "IdentityPool",
            "CognitoIdentityPoolSetRole",
            "CognitoAuthorizedRole",
            "AdminUser",
            "AdminGroup",
            "AuthorGroup",
            "ViewerGroup",
            "PiiRevealerGroup",
            "ReviewerGroup",
            "AnnotatorGroup",
            "AdminUserToGroupAttachment",
            "GetDomainG2",
            "GetDomainUserPoolReadPolicy",
            "CognitoUserPoolEmailDomainVerifyFunction",
            "CognitoUserPoolEmailDomainVerifyFunctionLogGroup",
            "CognitoUserPoolEmailDomainVerifyPermission",
            "CognitoUserPoolEmailDomainVerifyPermissionReady",
            # External Identity Provider (SAML/OIDC) — depends on UserPool
            "ExternalIdentityProvider",
            "ExternalIdentityProviderReady",
            "ExternalIdPGroupMappingFunction",
            "ExternalIdPGroupMappingFunctionLogGroup",
            "ExternalIdPGroupMappingCognitoPolicy",
            "ExternalIdPGroupMappingPermission",
            # Email subscription of AdminEmail to AlertsTopic (#922). Not a
            # Cognito resource, but it is keyed to the same removed parameter:
            # AdminEmail is stripped below, and a resource left Ref'ing a deleted
            # parameter is a HARD template error at validate time.
            #
            # Listing it here is belt-and-braces rather than strictly required:
            # stripping its guard condition (ShouldSubscribeAdminToAlerts, in the
            # condition set further down) already drops the resource, and that
            # entry IS load-bearing — removing it alone fails
            # test_headless_transform_leaves_no_unresolved_parameter_reference and
            # the headless cfn-lint test. Naming the resource explicitly keeps the
            # removal correct if the guard is ever changed or dropped.
            #
            # The topic and EVERY alarm stay -- no count is stated here on
            # purpose, because the earlier version of this comment said "all 12
            # alarms" and template.yaml has since grown more; a number restated
            # in a comment nothing derives is a number that goes stale silently.
            #
            # So a headless deployment ships alarms wired to a topic with no
            # subscriber. That is a DECIDED accepted gap, not an oversight: an
            # optional AlertsEmail parameter was considered and rejected (issue
            # #984) because headless operators are automating and mostly attach a
            # pager, chat webhook or existing operational topic through their own
            # IaC. The obligation that replaces it is documentation -- subscribing
            # to the SNSAlertsTopicARN output is called out as a REQUIRED
            # post-deploy step in docs/headless-deployment.md,
            # docs/monitoring.md and docs/govcloud-operations.md, and
            # test_headless_alert_delivery_is_documented asserts all three still
            # say so, because "we documented it" is the whole mitigation here.
            "AlertsTopicAdminEmailSubscription",
        }

        # Every id in these sets is one the main template declares, which
        # test_template_transform_format.py checks: the transform reads only
        # templates of SUPPORTED_TRANSFORM_FORMAT, so an id the template no longer
        # declares can never match, and only hides a renamed resource that would
        # then survive the transform.

        self.agent_resources: Set[str] = {
            "AgentTable",
            "AgentProcessorFunction",
            "AgentProcessorLogGroup",
            "ExternalMCPAgentsSecret",
            "AgentCoreGatewayManagerFunction",
            "AgentCoreGatewayManagerLogGroup",
            "AgentCoreGatewayExecutionRole",
            "AgentCoreGatewayG2",
            "ExternalAppClient",
            "AgentCoreMCPHandlerFunction",
            "AgentCoreMCPHandlerLogGroup",
            "MCPConnectorClient",
            "MCPResourceServer",
            "McpIdentityInterceptorFunction",
            "McpIdentityInterceptorLogGroup",
            "McpCallerSigningSecret",
            "McpGatewayInterceptorAttachmentG2",
            "McpInterceptorAttachFunction",
            "McpInterceptorAttachLogGroup",
            "McpCredentialsTable",
            "McpConnectorClientSecret",
            "McpUserClientSecret",
            "McpDefaultCredentialG2",
            "McpDefaultCredentialFunction",
            "McpDefaultCredentialLogGroup",
            "McpCredentialManagerFunction",
            "McpCredentialManagerLogGroup",
            "McpCredentialSweepSchedule",
            "McpCredentialsCleanupG2",
            "McpCredentialSweepPermission",
        }

        self.hitl_resources: Set[str] = {
            "UsersTable",
            "UserManagementFunctionLogGroup",
            "UserManagementFunction",
            "UserSyncFunctionLogGroup",
            "UserSyncFunction",
            "CompleteSectionReviewFunctionLogGroup",
            "CompleteSectionReviewFunction",
        }

        self.kb_resources: Set[str] = {
            "DOCUMENTKB",
        }

        # Feature Platform nested stack — gated on EnableFeaturePlatform=true.
        # Its parameters wire in the UI REST API (in APIRESOLVERSTACK), UserPool,
        # UserPoolClient, WebUIBucket, and DiscoveryBucket — all removed in
        # headless mode — and it DependsOn the (removed) APIRESOLVERSTACK. Left in
        # place, its references to those removed resources would fail at deploy
        # time ("Fn::GetAtt references undefined resource"). EnableFeaturePlatform
        # defaults to 'false' in _remove_parameters so a headless deploy does not
        # ask for the stripped nested stack.
        self.feature_platform_resources: Set[str] = {
            "FeaturePlatformStack",
            # The host values only the main template can write (the rest are in
            # FeaturePlatformStack). They read CloudFrontDistribution and
            # APIRESOLVERSTACK, which headless mode removes, and exist only for
            # extensions, which need the platform.
            "HostValueApplicationWebUrlParameter",
            "HostValueHostVersionParameter",
            "HostValueHttpApiFieldFunctionMapParameterNameParameter",
        }

        # Workflows nested stack — gated on EnableWorkflows=true. Its people reach
        # it through the UI REST API (APIRESOLVERSTACK) and it reads that stack's
        # HttpApiEndpoint output, which headless mode removes, so it goes with it;
        # EnableWorkflows defaults to 'false' in _remove_parameters. The DMN
        # engine's stack goes too: the engine's other callers are the routing
        # step's review queues and testRoutingTable, which headless mode also
        # removes, so nothing would call it. _clean_nested_stack_params drops
        # PATTERNSTACK's engine ARN.
        self.workflows_resources: Set[str] = {
            "WORKFLOWSSTACK",
            "DMNENGINESTACK",
        }

        self.discovery_resources: Set[str] = {
            "DiscoveryBucket",
            "DiscoveryBucketPolicy",
            "DiscoveryDLQ",
            # The TLS-only deny policies for the two queues, on the same footing
            # as DiscoveryBucketPolicy above: each names its queue via Ref and
            # Fn::GetAtt, so leaving it behind dangles on a removed resource.
            "DiscoveryDLQPolicy",
            "DiscoveryQueue",
            "DiscoveryQueuePolicy",
            "DiscoveryTrackingTable",
            "DiscoveryProcessorFunction",
            "DiscoveryProcessorFunctionLogGroup",
            "BlueprintOptimizationFunction",
            "BlueprintOptimizationFunctionLogGroup",
            "MultiDocDiscoveryPrepareFunction",
            "MultiDocDiscoveryPrepareFunctionLogGroup",
            "MultiDocDiscoveryStateMachine",
            "MultiDocDiscoveryStateMachineRole",
            "MULTIDOCDISCOVERYSTACK",
        }

        # Inbox (idp_common.notifications). Only the UI API reads the table and
        # no producer is wired in headless mode, where create_notification_service()
        # returns None and notify() is a no-op.
        self.inbox_resources: Set[str] = {
            "NotificationsTable",
        }

        # HITL review queues (idp_common.review_queues). Reviewers work queues in
        # the Web UI, which headless mode removes, so the queue table and the
        # resources that serve it go too; with no table, routing stays in the
        # legacy HITL flow.
        self.review_queue_resources: Set[str] = {
            "HITLTable",
            "ReviewQueueSweeperFunction",
            "ReviewQueueSweeperFunctionLogGroup",
            "ReviewQueueSweepRule",
            "ReviewQueueSweepPermission",
        }

        self.appsync_dependent_resources: Set[str] = {
            # Invoked async only by the UI REST API dispatcher in the (removed)
            # APIRESOLVERSTACK; with no caller, the function and its log group are
            # dead weight in headless mode and their dangling refs to removed
            # UI resources (e.g. UsersTable) would block stack updates.
            "ChatWithDocumentProcessorFunction",
            "ChatWithDocumentProcessorLogGroup",
            # Chat streaming endpoint (Function URL + LWA). UI-only: reached
            # directly by the browser via the runtime config's streamUrl (written
            # only by the removed WebUIDeployment), invoked by the removed
            # CognitoAuthorizedRole, and it references the removed UsersTable
            # (RBAC scope) — so a dangling "Fn::GetAtt UsersTable" would block
            # headless deploys. Strip the whole family.
            "ChatStreamProcessorFunction",
            "ChatStreamProcessorLogGroup",
            "ChatStreamProcessorUrl",
            "ChatStreamProcessorUrlPermission",
        }

        # ---- Parameters to remove ----

        self.parameters_to_remove: Set[str] = {
            "AdminEmail",
            "AllowedSignUpEmailDomain",
            "CloudFrontPriceClass",
            "CloudFrontAllowedGeos",
            "WAFAllowedIPv4Ranges",
            "DocumentKnowledgeBase",
            "KnowledgeBaseVectorStore",
            "KnowledgeBaseEmbeddingModel",
            "KnowledgeBaseModelId",
            # External Identity Provider (SAML/OIDC) — depends on Cognito
            "ExternalIdPType",
            "ExternalIdPName",
            "ExternalIdPMetadataURL",
            "ExternalIdPOIDCIssuer",
            "ExternalIdPOIDCClientId",
            "ExternalIdPOIDCClientSecretArn",
            "ExternalIdPGroupAttributeName",
            "ExternalIdPAdminGroupName",
            "ExternalIdPAuthorGroupName",
            "ExternalIdPReviewerGroupName",
            "ExternalIdPAnnotatorGroupName",
            "ExternalIdPViewerGroupName",
            "ExternalIdPPiiRevealerGroupName",
            "ExternalIdPAutoLogin",
            "ExternalIdPEmailMutable",
            # The web UI client's refresh-token lifetime; no client in headless
            "RefreshTokenValidityHours",
            # How the web UI's user pool sends email (#2794); no pool in headless
            "CognitoEmailSesIdentityArn",
            "CognitoEmailFromAddress",
            # Public-template version-check (UI-only feature — resolver
            # removed above in self.appsync_resources). Drop the params so
            # the headless template doesn't expose unused UI configuration.
            "PublicArtifactsBucket",
            "PublicArtifactsPrefix",
            # Only APIRESOLVERSTACK (removed above) reads it: it decides whether
            # the UI REST API's stack sets the Region's API Gateway logging role.
            "ManageApiGatewayAccountSettings",
        }

        # ---- Outputs to remove ----

        self.outputs_to_remove: Set[str] = {
            # The DMN engine (DMNENGINESTACK is removed above).
            "DmnEngineFunctionArn",
            "HITLTableName",
            "ApplicationWebURL",
            "WebUITestEnvFile",
            "WebUIRuntimeConfigUrl",
            "MCPServerEndpoint",
            "MCPClientId",
            "MCPClientSecretArn",
            "MCPUserPool",
            "MCPTokenURL",
            "MCPAuthorizationURL",
            "DynamoDBAgentTableName",
            "DynamoDBAgentTableConsoleURL",
            "ExternalMCPAgentsSecretConsoleURL",
            "MCPConnectorClientId",
            "MCPConnectorClientSecretArn",
            "S3DiscoveryBucketName",
            "S3DiscoveryBucketConsoleURL",
            # Inbox table (removed with inbox_resources).
            "NotificationsTableName",
        }

        # ---- Conditions to remove ----

        self.conditions_to_remove: Set[str] = {
            "ShouldAllowSignUpEmailDomain",
            "ShouldEnableGeoRestriction",
            "ShouldCreateDocumentKnowledgeBase",
            "ShouldUseDocumentKnowledgeBase",
            # External Identity Provider (SAML/OIDC) — depends on Cognito
            "HasExternalIdP",
            "IsExternalIdPSAML",
            "IsExternalIdPOIDC",
            "HasExternalIdPGroupMapping",
            "ShouldMapExternalIdPGroups",
            "ExternalIdPEmailIsMutable",  # reads ExternalIdPEmailMutable (#835)
            "CreateExternalAppClient",
            # Reads RefreshTokenValidityHours, a web UI client setting (removed below)
            "HasCustomRefreshTokenValidity",
            # Read the user pool's email parameters (removed above); the pool was
            # their only consumer
            "UseSesForCognitoEmail",
            "HasCognitoEmailFromAddress",
            # Used only by the removed VersionCheckResolverFunction (AppSync UI feature)
            "HasPublicArtifactsBucket",
            # Tests the AdminEmail parameter against the CI sentinel to suppress
            # the Cognito invite email. AdminEmail is removed above, and this
            # condition's only consumer was AdminUser's MessageAction (also
            # removed) — but a Condition left referencing a deleted parameter is a
            # HARD template error, not dead weight:
            #   Template format error: Unresolved dependencies [AdminEmail].
            #   Cannot reference resources in the Conditions block of the template
            # CloudFormation rejects the whole template at validate/create time,
            # so every headless deploy failed before creating a single resource.
            "SuppressAdminInvite",
            # Same failure mode: guards AlertsTopicAdminEmailSubscription and
            # reads both AdminEmail and SuppressAdminInvite, all removed here.
            "ShouldSubscribeAdminToAlerts",
            # Same failure mode: reads KnowledgeBaseModelId (removed above), and
            # its only consumer is APIRESOLVERSTACK (also removed).
            "UseCanadaKnowledgeBaseModel",
        }

        # ---- Rules to remove ----

        self.rules_to_remove: Set[str] = {
            # Asserts ExternalIdPGroupAttributeName, removed with the IdP parameters
            "TenantGrantFromIdpClaimNeedsGroupAttribute",
            # Reads the user pool's email parameters, removed with the pool. An
            # older idp-cli leaves these parameters, conditions and rule in place
            # harmlessly, so this needs no IdpTransformFormat change.
            "CognitoEmailFromAddressNeedsSesIdentity",
        }

        # ---- Parameter groups to remove ----

        self.parameter_groups_to_remove: Set[str] = {
            "User Authentication",
            "Security Configuration",
            "Document Knowledge Base",
            "External Identity Provider (Federation)",
        }

    @property
    def all_resources_to_remove(self) -> Set[str]:
        """Combined set of all resources that should be removed."""
        return (
            self.ui_resources
            | self.appsync_resources
            | self.appsync_dependent_resources
            | self.auth_resources
            | self.agent_resources
            | self.hitl_resources
            | self.kb_resources
            | self.discovery_resources
            | self.feature_platform_resources
            | self.workflows_resources
            | self.inbox_resources
            | self.review_queue_resources
        )

    # ---- Public API ----

    def transform(
        self,
        input_path: str,
        output_path: str,
        *,
        update_govcloud_config: bool = False,
    ) -> bool:
        """Transform a template file to headless and save to output_path.

        Args:
            input_path: Path to the source CloudFormation YAML template.
            output_path: Path to write the headless template.
            update_govcloud_config: If True, update configuration maps and
                defaults for GovCloud-specific config presets.

        Returns:
            True if transformation and basic validation succeeded.

        Raises:
            TemplateFormatError: the template declares a transform format other
                than :data:`SUPPORTED_TRANSFORM_FORMAT`, or none.
        """
        try:
            logger.info("🔧 Starting headless template transformation")
            template = self.load_template(input_path)
            check_transform_format(template, "--headless")
            template = self.apply_transforms(
                template, update_govcloud_config=update_govcloud_config
            )
            self.save_template(template, output_path)

            if not self.validate_template_basic(template):
                return False

            logger.info("🎉 Headless template transformation completed successfully!")
            return True

        except TemplateFormatError:
            raise
        except Exception as e:
            logger.error(f"❌ Failed to generate headless template: {e}")
            if self.verbose:
                import traceback

                logger.debug(traceback.format_exc())
            return False

    def apply_transforms(
        self,
        template: Dict[str, Any],
        *,
        update_govcloud_config: bool = False,
    ) -> Dict[str, Any]:
        """Apply all headless transformations to an in-memory template dict.

        Does not check the template's transform format; :meth:`transform` does, and a
        caller holding a template it did not build calls :func:`check_transform_format`
        first.

        Args:
            template: Parsed CloudFormation template dictionary.
            update_govcloud_config: If True, update config maps for GovCloud.

        Returns:
            The transformed template dictionary.
        """
        self._reset_policy_statement_removals()
        template = self._remove_resources(template)
        template = self._remove_parameters(template)
        template = self._remove_outputs(template)
        template = self._remove_conditions(template)
        template = self._remove_rules(template)
        template = self._clean_for_headless_deployment(template)
        prune_upgrade_neutraliser_ordering(template)
        template = self._clean_parameter_groups(template)
        if update_govcloud_config:
            template = self._update_configuration_maps_for_govcloud(template)
        template = self._update_arn_partitions(template)
        template = self._update_description(template)
        self._log_policy_statement_removal_summary()
        return template

    # ---- I/O helpers ----

    def load_template(self, input_file: str) -> Dict[str, Any]:
        """Load CloudFormation template from YAML file."""
        logger.info(f"Loading template from {input_file}")
        if not os.path.exists(input_file):
            raise FileNotFoundError(f"Input template file not found: {input_file}")
        try:
            with open(input_file, "r", encoding="utf-8") as f:
                template = yaml.safe_load(f)
            logger.debug(
                f"Loaded template with {len(template.get('Resources', {}))} resources"
            )
            return template
        except yaml.YAMLError as e:
            raise ValueError(f"Failed to parse YAML template: {e}")

    def save_template(self, template: Dict[str, Any], output_file: str) -> None:
        """Save CloudFormation template to YAML file."""
        logger.info(f"Saving headless template to {output_file}")
        os.makedirs(
            os.path.dirname(output_file) if os.path.dirname(output_file) else ".",
            exist_ok=True,
        )
        try:
            with open(output_file, "w", encoding="utf-8") as f:
                yaml.dump(template, f, default_flow_style=False, width=120, indent=2)
            logger.info("✅ Headless template saved successfully")
        except Exception as e:
            raise ValueError(f"Failed to save template: {e}")

    # ---- Validation ----

    def validate_template_basic(self, template: Dict[str, Any]) -> bool:
        """Perform basic template validation."""
        logger.info("Validating generated template")
        issues: List[str] = []

        required_sections = ["AWSTemplateFormatVersion", "Resources"]
        for section in required_sections:
            if section not in template:
                issues.append(f"Missing required section: {section}")

        resources = template.get("Resources", {})
        core_resources = {
            "InputBucket",
            "OutputBucket",
            "WorkingBucket",
            "TrackingTable",
            "ConfigurationTable",
            "CustomerManagedEncryptionKey",
        }
        missing_core = core_resources - set(resources.keys())
        if missing_core:
            issues.append(f"Missing core resources: {', '.join(missing_core)}")

        if "PATTERNSTACK" not in resources:
            issues.append(
                "Missing PATTERNSTACK - unified pattern nested stack should be present"
            )

        if issues:
            logger.error("Basic template validation failed:")
            for issue in issues:
                logger.error(f"  - {issue}")
            return False

        logger.info("✅ Basic template validation passed")
        return True

    # ---- Internal transformation methods ----

    def _remove_resources(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove resources not supported in headless deployment."""
        resources = template.get("Resources", {})
        original_count = len(resources)

        removed_resources: List[str] = []
        for resource_name in list(resources.keys()):
            resource_def = resources[resource_name]

            if resource_name in self.all_resources_to_remove:
                del resources[resource_name]
                removed_resources.append(resource_name)
                continue

            # Remove if resource depends on a condition that we're removing
            if isinstance(resource_def, dict) and "Condition" in resource_def:
                condition_name = resource_def["Condition"]
                if condition_name in self.conditions_to_remove:
                    del resources[resource_name]
                    removed_resources.append(
                        f"{resource_name} (depends on removed condition: {condition_name})"
                    )

        logger.info(
            f"Removed {len(removed_resources)} resources ({original_count} → {len(resources)})"
        )
        logger.debug(f"Removed resources: {', '.join(removed_resources)}")
        return template

    def _remove_parameters(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove parameters related to unsupported services."""
        parameters = template.get("Parameters", {})
        original_count = len(parameters)

        removed: List[str] = []
        for param_name in list(parameters.keys()):
            if param_name in self.parameters_to_remove:
                del parameters[param_name]
                removed.append(param_name)

        # Set EnableMCP default to false (MCP depends on Cognito/AgentCore)
        if "EnableMCP" in parameters:
            parameters["EnableMCP"]["Default"] = "false"
            logger.info("Modified EnableMCP parameter default to 'false'")

        # Default Feature Platform off — its nested stack (removed above) wires
        # in AppSync/Cognito/WebUI/Discovery resources that don't exist in
        # headless mode. This changes the DEFAULT only: the parameter is still
        # declared, so a deployer who passes 'true' explicitly gets a stack whose
        # IsFeaturePlatformEnabled condition is true with no FeaturePlatformStack
        # to create. Nothing imports the `<StackName>-TrackingTableName` export in
        # headless mode either — only feature stacks do, and those need the
        # platform.
        if "EnableFeaturePlatform" in parameters:
            parameters["EnableFeaturePlatform"]["Default"] = "false"
            logger.info("Modified EnableFeaturePlatform parameter default to 'false'")

        # Workflows likewise: its nested stack is removed above.
        if "EnableWorkflows" in parameters:
            parameters["EnableWorkflows"]["Default"] = "false"
            logger.info("Modified EnableWorkflows parameter default to 'false'")

        logger.info(
            f"Removed {len(removed)} parameters ({original_count} → {len(parameters)})"
        )
        return template

    def _remove_outputs(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove outputs related to unsupported services."""
        outputs = template.get("Outputs", {})
        original_count = len(outputs)

        removed: List[str] = []
        for output_name in list(outputs.keys()):
            if output_name in self.outputs_to_remove:
                del outputs[output_name]
                removed.append(output_name)

        logger.info(
            f"Removed {len(removed)} outputs ({original_count} → {len(outputs)})"
        )
        return template

    def _remove_conditions(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove conditions related to unsupported services."""
        conditions = template.get("Conditions", {})
        original_count = len(conditions)

        # Force IsS3VectorsVectorStore to always false (S3 Vectors not available headless)
        if "IsS3VectorsVectorStore" in conditions:
            conditions["IsS3VectorsVectorStore"] = {"Fn::Equals": ["false", "true"]}
            logger.info("Forced IsS3VectorsVectorStore to always False")
        force_section_vectors_off(template)

        removed: List[str] = []
        for condition_name in list(conditions.keys()):
            if condition_name in self.conditions_to_remove:
                del conditions[condition_name]
                removed.append(condition_name)

        if removed:
            logger.info(
                f"Removed {len(removed)} conditions ({original_count} → {len(conditions)})"
            )
        return template

    def _remove_rules(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove rules that validate removed parameters."""
        rules = template.get("Rules", {})
        if not rules:
            return template

        original_count = len(rules)
        removed: List[str] = []
        for rule_name in list(rules.keys()):
            if rule_name in self.rules_to_remove:
                del rules[rule_name]
                removed.append(rule_name)

        if removed:
            logger.info(
                f"Removed {len(removed)} rules ({original_count} → {len(rules)})"
            )

        if not rules:
            del template["Rules"]
            logger.debug("Removed empty Rules section")

        return template

    def _clean_for_headless_deployment(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Clean template for headless deployment.

        - Remove CloudFront policy statements
        - Remove CORS from S3 buckets
        - Strip dangling references to removed resources from kept Lambda
          functions (e.g. ExternalMCPAgentsSecret policy statements)
        - Clean nested stack parameters
        - Fix Knowledge Base condition references
        - Clean UpdateSettingsValuesG2 custom resource
        - Clean outputs referencing removed resources
        """
        logger.info("Cleaning template for headless deployment")
        resources = template.get("Resources", {})

        # Remove CloudFront policy statements
        template = self._clean_cloudfront_policy_statements(template)

        # Remove CORS from all S3 buckets (no web UI)
        for resource_name, resource_def in resources.items():
            if (
                isinstance(resource_def, dict)
                and resource_def.get("Type") == "AWS::S3::Bucket"
            ):
                properties = resource_def.get("Properties", {})
                if "CorsConfiguration" in properties:
                    del properties["CorsConfiguration"]
                    logger.debug(f"Removed CORS configuration from {resource_name}")

        # Tidy backend functions that survive in headless mode. The base
        # template already tracks via DynamoDB (DOCUMENT_TRACKING_MODE=dynamodb,
        # APPSYNC_API_URL=""), so there is no AppSync→DynamoDB conversion to do.
        # What still matters: drop the now-empty APPSYNC_API_URL env var and
        # strip any policy statements that reference resources we removed (e.g.
        # the ExternalMCPAgentsSecret on the agent-chat function, or a stray
        # appsync:GraphQL action) so no dangling refs remain.
        functions_to_clean = [
            "QueueSender",
            "QueueProcessor",
            "WorkflowTracker",
            "EvaluationFunction",
            "AgentChatProcessorFunction",
            "AgentProcessorFunction",
            "DiscoveryProcessorFunction",
            # The circuit-breaker manager still does real work in headless mode
            # (state management, alarm processing); we keep it but drop the
            # empty APPSYNC_API_URL env var and any appsync:GraphQL policy.
            "CircuitBreakerManagerFunction",
            # Test sets stay in headless mode; their queue summaries (HITLTable)
            # don't, and the copier skips the summary build without HITL_TABLE_NAME.
            "TestSetFileCopierFunction",
        ]
        for func_name in functions_to_clean:
            if func_name in resources:
                self._clean_tracking_function(resources, func_name)

        # Kept functions that read a removed resource but need nothing added: the
        # post-processing decompressor reads review results from HITLTable, which
        # headless mode removes, so its env var and that statement go.
        for func_name in ("PostProcessingDecompressor",):
            if func_name in resources:
                self._strip_removed_references(resources[func_name], func_name)

        # Clean nested stack parameters (PATTERNSTACK)
        for stack_name in ["PATTERNSTACK"]:
            if stack_name in resources:
                self._clean_nested_stack_params(resources, stack_name)

        # Fix ShouldUseDocumentKnowledgeBase condition references
        template = self._fix_kb_condition_references(template)

        # Re-fetch resources after potential yaml reload
        resources = template.get("Resources", {})

        # Clean outputs referencing removed resources
        self._clean_orphaned_outputs(template)

        # Fix UpdateSettingsValuesG2 custom resource
        self._clean_update_settings_values(template)

        return template

    def _strip_removed_references(
        self, func_def: Dict[str, Any], func_name: str
    ) -> None:
        """Drop a kept function's env vars and policy statements that name a
        removed resource, and nothing else."""
        removed = self.all_resources_to_remove
        properties = func_def.get("Properties", {})
        env_vars = properties.get("Environment", {}).get("Variables", {})
        for name in [
            n for n, v in env_vars.items() if self._mentions_removed(v, removed)
        ]:
            del env_vars[name]
            logger.debug(f"Removed env var {name} (removed resource) from {func_name}")
        kept: List[Any] = []
        for policy in properties.get("Policies", []) or []:
            if isinstance(policy, dict) and isinstance(policy.get("Statement"), list):
                statements = [
                    st
                    for st in policy["Statement"]
                    if not self._mentions_removed(st, removed)
                ]
                if len(statements) != len(policy["Statement"]):
                    self._record_policy_statement_removal(
                        func_name,
                        "names a removed resource",
                        removed=len(policy["Statement"]) - len(statements),
                    )
                if not statements:
                    continue
                policy["Statement"] = statements
            elif self._mentions_removed(policy, removed):
                continue
            kept.append(policy)
        if "Policies" in properties:
            properties["Policies"] = kept

    def _clean_tracking_function(
        self, resources: Dict[str, Any], func_name: str
    ) -> None:
        """Tidy a kept Lambda function for headless deployment.

        The base template already tracks documents via DynamoDB directly
        (DOCUMENT_TRACKING_MODE=dynamodb, TRACKING_TABLE set, APPSYNC_API_URL=""),
        so this is no longer an AppSync→DynamoDB conversion. It just drops the
        now-empty APPSYNC_API_URL env var, ensures a DynamoDB CRUD policy is
        present, and strips any policy statements that reference removed
        resources (ExternalMCPAgentsSecret) or stale appsync:GraphQL actions.
        """
        func_def = resources[func_name]
        env_vars = (
            func_def.get("Properties", {}).get("Environment", {}).get("Variables", {})
        )

        # Drop the leftover (empty) APPSYNC_API_URL env var. The base template
        # already sets DOCUMENT_TRACKING_MODE=dynamodb and TRACKING_TABLE, so we
        # only backfill them defensively if they are somehow missing.
        if "APPSYNC_API_URL" in env_vars:
            del env_vars["APPSYNC_API_URL"]
            env_vars.setdefault("DOCUMENT_TRACKING_MODE", "dynamodb")
            env_vars.setdefault("TRACKING_TABLE", {"Ref": "TrackingTable"})
            logger.debug(f"Removed empty APPSYNC_API_URL env var from {func_name}")

        # Drop environment variables that point at a removed resource (e.g. the
        # review queue and Inbox tables on the WorkflowTracker). Generic, so a
        # new reference to a stripped resource can't leave a dangling Ref.
        removed = self.all_resources_to_remove
        for name in [
            n for n, v in env_vars.items() if self._mentions_removed(v, removed)
        ]:
            del env_vars[name]
            logger.debug(f"Removed env var {name} (removed resource) from {func_name}")

        # Add DynamoDB CRUD policy if not present
        policies = func_def.get("Properties", {}).get("Policies", [])
        has_dynamodb = any(
            isinstance(p, dict) and "DynamoDBCrudPolicy" in p for p in policies
        )
        if not has_dynamodb:
            policies.append(
                {"DynamoDBCrudPolicy": {"TableName": {"Ref": "TrackingTable"}}}
            )
            logger.debug(f"Added DynamoDB CRUD permissions for {func_name}")

        # Clean AppSync and MCP-related policy statements
        cleaned_policies: List[Any] = []
        for policy in policies:
            if isinstance(policy, dict) and "Statement" in policy:
                cleaned = self._clean_policy_statements(policy, func_name)
                if cleaned is not None:
                    cleaned_policies.append(cleaned)
            else:
                cleaned_policies.append(policy)
        func_def["Properties"]["Policies"] = cleaned_policies

    def _clean_policy_statements(
        self, policy: Dict[str, Any], func_name: str
    ) -> Optional[Dict[str, Any]]:
        """Drop a kept function's dead policy statements.

        Returns None if the whole policy should go. Each removal is reported
        with the reason that matched, for the same reason as the CloudFront
        cleaner above: a dropped statement is a permission the deployed role no
        longer has, and nothing downstream of here will notice.
        """
        statement = policy["Statement"]

        if isinstance(statement, dict):
            reason = self._statement_removal_reason(statement)
            if reason:
                self._record_policy_statement_removal(func_name, reason, removed=1)
                return None
            return policy

        if isinstance(statement, list):
            cleaned: List[Any] = []
            reasons: List[str] = []
            for s in statement:
                if not isinstance(s, dict):
                    # Unchanged behaviour: a non-dict entry is not a statement
                    # this transform can reason about, and is dropped.
                    reasons.append("malformed (non-object) statement")
                    continue
                reason = self._statement_removal_reason(s)
                if reason:
                    reasons.append(reason)
                else:
                    cleaned.append(s)
            self._record_policy_statement_removal(
                func_name,
                "; ".join(sorted(set(reasons))),
                removed=len(statement) - len(cleaned),
            )
            if not cleaned:
                return None
            policy["Statement"] = cleaned
            return policy

        return policy

    # The only reason that matches anything in a template this repository
    # builds: the agent-chat function's secretsmanager:GetSecretValue on
    # ExternalMCPAgentsSecret, which the transform removes. Named "..._GRANT_..."
    # rather than "..._SECRET_...": Bandit's B105 hardcoded-password check keys on
    # the assigned name, so a constant called *_SECRET_* is reported as a
    # credential however plainly its value is a log message.
    _MCP_GRANT_REASON = "grant on ExternalMCPAgentsSecret, a removed resource"
    # A GraphQL data-plane grant. No template this repository builds contains
    # one — the GraphQL API was retired in 0.6.0 and no `appsync:` action string
    # appears in template.yaml — so this arm matches nothing in normal use.
    #
    # It is retained rather than deleted because the public SDK entry point
    # (`publish.transform_template_headless`) accepts an arbitrary template
    # path, including an older published one, where the grant does exist AND the
    # API it names is in this transform's own removal set. Dropping the API
    # while keeping a statement that Refs it leaves a dangling reference that
    # CloudFormation rejects outright, so deleting this arm would turn a clean
    # transform of an older template into an undeployable one. Retire it when
    # transforming a pre-0.6.0 template is no longer a supported input.
    _GRAPHQL_GRANT_REASON = "data-plane grant for a retired GraphQL API"

    def _statement_removal_reason(self, stmt: Dict[str, Any]) -> Optional[str]:
        """Why this statement is dead in a headless template, or None to keep it.

        The predicate is unchanged from returning a bool; it now names which arm
        matched, so the reported removal says what the role actually lost.
        """
        action = stmt.get("Action")
        resource = stmt.get("Resource")

        if isinstance(action, str) and "appsync:GraphQL" in action:
            return self._GRAPHQL_GRANT_REASON
        if isinstance(action, list) and any(
            "appsync:GraphQL" in str(a) for a in action
        ):
            return self._GRAPHQL_GRANT_REASON

        if self._references_removed_resource(resource, "ExternalMCPAgentsSecret"):
            return self._MCP_GRANT_REASON

        if resource is not None and self._mentions_removed(
            resource, self.all_resources_to_remove
        ):
            return self._REMOVED_RESOURCE_GRANT_REASON

        return None

    # A grant on a resource this transform removes (the review queue and Inbox
    # tables, their indexes): the Ref/GetAtt would dangle.
    _REMOVED_RESOURCE_GRANT_REASON = "grant on a resource the transform removes"

    @classmethod
    def _mentions_removed(cls, value: Any, removed: Set[str]) -> bool:
        """Whether a Ref, GetAtt or Sub anywhere in ``value`` names a removed resource."""
        if isinstance(value, dict):
            if value.get("Ref") in removed:
                return True
            get_att = value.get("Fn::GetAtt")
            if isinstance(get_att, list) and get_att and get_att[0] in removed:
                return True
            if isinstance(get_att, str) and get_att.split(".", 1)[0] in removed:
                return True
            sub = value.get("Fn::Sub")
            text = sub[0] if isinstance(sub, list) and sub else sub
            if isinstance(text, str):
                for token in re.findall(r"\$\{([^}!]+)\}", text):
                    if token.split(".", 1)[0] in removed:
                        return True
            return any(cls._mentions_removed(v, removed) for v in value.values())
        if isinstance(value, list):
            return any(cls._mentions_removed(v, removed) for v in value)
        return False

    def _should_remove_statement(self, stmt: Dict[str, Any]) -> bool:
        """Whether a policy statement is dead in a headless template."""
        return self._statement_removal_reason(stmt) is not None

    def _references_removed_resource(self, resource: Any, ref_name: str) -> bool:
        """Check if a resource reference points to a removed resource."""
        if isinstance(resource, dict) and resource.get("Ref") == ref_name:
            return True
        if isinstance(resource, list):
            return any(
                isinstance(r, dict) and r.get("Ref") == ref_name for r in resource
            )
        return False

    def _clean_nested_stack_params(
        self, resources: Dict[str, Any], stack_name: str
    ) -> None:
        """Clean nested stack parameters for headless deployment."""
        stack_params = resources[stack_name].get("Properties", {}).get("Parameters", {})

        if "EnableHITL" in stack_params:
            stack_params["EnableHITL"] = "false"
            logger.debug(f"Hardcoded EnableHITL to false in {stack_name}")

        if "SageMakerA2IReviewPortalURL" in stack_params:
            stack_params["SageMakerA2IReviewPortalURL"] = '""'
            logger.debug(
                f"Hardcoded SageMakerA2IReviewPortalURL to empty in {stack_name}"
            )

        if "AppSyncApiUrl" in stack_params:
            del stack_params["AppSyncApiUrl"]
            logger.debug(f"Removed AppSyncApiUrl parameter from {stack_name}")

        if "AppSyncApiArn" in stack_params:
            del stack_params["AppSyncApiArn"]
            logger.debug(f"Removed AppSyncApiArn parameter from {stack_name}")

        # Discovery-related parameters (resources removed in headless)
        # The nested stack declares Default: "" for DiscoveryBucket and
        # DiscoveryTrackingTable, so we can simply delete the parameters
        # and let CloudFormation use the defaults.
        for param in [
            "DiscoveryBucket",
            "DiscoveryTrackingTable",
            "DiscoveryBucketName",
            "DiscoveryTrackingTableName",
            "MultiDocDiscoveryStateMachineArn",
            # Review queues are stripped in headless; the nested stacks default
            # HITLTableName to "", which keeps routing on the legacy flow.
            "HITLTableName",
            # The DMN engine goes with them (workflows_resources); the pattern
            # stack defaults the ARN to "", which gives the routing step no
            # engine and no grant to invoke one.
            "DmnEngineFunctionArn",
        ]:
            if param in stack_params:
                del stack_params[param]
                logger.debug(f"Removed {param} parameter from {stack_name}")

        # Remove dependencies on GraphQLApi
        stack_deps = resources[stack_name].get("DependsOn", [])
        if isinstance(stack_deps, list) and "GraphQLApi" in stack_deps:
            resources[stack_name]["DependsOn"] = [
                dep for dep in stack_deps if dep != "GraphQLApi"
            ]
            logger.debug(f"Removed GraphQLApi dependency from {stack_name}")
        elif stack_deps == "GraphQLApi":
            del resources[stack_name]["DependsOn"]
            logger.debug(f"Removed GraphQLApi dependency from {stack_name}")

    def _fix_kb_condition_references(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Fix ShouldUseDocumentKnowledgeBase condition references."""
        template_str = yaml.dump(template, default_flow_style=False)
        if "ShouldUseDocumentKnowledgeBase" in template_str:
            template_str = re.sub(
                r"ShouldUseDocumentKnowledgeBase:\s*\n\s*Fn::If:\s*\n\s*-\s*ShouldUseDocumentKnowledgeBase\s*\n\s*-\s*true\s*\n\s*-\s*false",
                "ShouldUseDocumentKnowledgeBase: false",
                template_str,
                flags=re.MULTILINE,
            )
            template = yaml.safe_load(template_str)
            logger.warning(
                "⚠️  Fixed ShouldUseDocumentKnowledgeBase condition reference"
            )
            logger.warning(
                "   Note: Knowledge Base functionality disabled for headless deployment"
            )
        return template

    def _clean_orphaned_outputs(self, template: Dict[str, Any]) -> None:
        """Remove outputs that reference removed resources."""
        outputs = template.get("Outputs", {})
        outputs_to_clean: List[str] = []

        for output_name, output_def in outputs.items():
            if isinstance(output_def, dict):
                output_value = output_def.get("Value", {})
                if isinstance(output_value, dict):
                    if output_value.get("Ref") in ("AgentTable", "WebUIBucket"):
                        outputs_to_clean.append(output_name)
                    elif "AgentTable" in str(output_value):
                        outputs_to_clean.append(output_name)

        for output_name in outputs_to_clean:
            if output_name in outputs:
                del outputs[output_name]
                logger.debug(
                    f"Removed output {output_name} (references removed resource)"
                )

    def _clean_update_settings_values(self, template: Dict[str, Any]) -> None:
        """Fix UpdateSettingsValuesG2 custom resource — remove references to removed resources."""
        resources = template.get("Resources", {})
        if "UpdateSettingsValuesG2" not in resources:
            return

        update_settings = resources["UpdateSettingsValuesG2"]
        settings_kvp = update_settings.get("Properties", {}).get(
            "SettingsKeyValuePairs", {}
        )

        if "KnowledgeBaseId" in settings_kvp:
            settings_kvp["KnowledgeBaseId"] = ""
            logger.debug("Replaced KnowledgeBaseId with empty string")

        if "ShouldUseDocumentKnowledgeBase" in settings_kvp:
            settings_kvp["ShouldUseDocumentKnowledgeBase"] = False
            logger.debug("Set ShouldUseDocumentKnowledgeBase to False")

        # The MCP Configuration page's settings name the gateway and the Cognito
        # domain, both removed here; a headless stack has no MCP and no UI.
        for key in ("McpServerEndpoint", "McpTokenUrl", "McpUserClientId"):
            if key in settings_kvp:
                del settings_kvp[key]

        if "AllowedSignUpEmailDomains" in settings_kvp:
            del settings_kvp["AllowedSignUpEmailDomains"]
            logger.debug(
                "Removed AllowedSignUpEmailDomains from UpdateSettingsValuesG2"
            )

        # Remove Discovery-related settings (resources removed in headless)
        # plus the public-template version-check settings (UI-only feature
        # whose resolver and parameters are removed in headless mode).
        for key in [
            "DiscoveryBucket",
            "PublicArtifactsBucket",
            "PublicArtifactsPrefix",
        ]:
            if key in settings_kvp:
                del settings_kvp[key]
                logger.debug(f"Removed {key} from UpdateSettingsValuesG2")

    def _clean_cloudfront_policy_statements(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Remove CloudFront-related policy statements from remaining resources."""
        logger.info("Removing CloudFront policy statements from remaining resources")
        resources = template.get("Resources", {})

        for resource_name, resource_def in resources.items():
            if not isinstance(resource_def, dict):
                continue

            if resource_def.get("Type") == "AWS::S3::BucketPolicy":
                policy_doc = resource_def.get("Properties", {}).get(
                    "PolicyDocument", {}
                )
                self._clean_policy_document_cloudfront(policy_doc, resource_name)

            elif resource_def.get("Type") == "AWS::KMS::Key":
                # The stack key lets CloudFront decrypt the web UI bucket. The
                # statement is wrapped in Fn::If [UseCloudFrontHosting, ...], so
                # unwrap a conditional CloudFront statement first; a headless
                # stack has no distribution to grant.
                key_policy = resource_def.get("Properties", {}).get("KeyPolicy", {})
                self._drop_conditional_cloudfront_statements(key_policy, resource_name)
                self._clean_policy_document_cloudfront(key_policy, resource_name)

            elif resource_def.get("Type") == "AWS::IAM::Role":
                policies = resource_def.get("Properties", {}).get("Policies", [])
                for policy in policies:
                    if isinstance(policy, dict) and "PolicyDocument" in policy:
                        # A PolicyName may be an intrinsic rather than a string;
                        # this identifier is operator-facing, so do not render a
                        # dict repr into it.
                        raw_name = policy.get("PolicyName", "unnamed")
                        policy_name = (
                            raw_name if isinstance(raw_name, str) else "<computed>"
                        )
                        self._clean_policy_document_cloudfront(
                            policy["PolicyDocument"],
                            f"{resource_name}.{policy_name}",
                        )

        return template

    def _drop_conditional_cloudfront_statements(
        self, policy_doc: Dict[str, Any], resource_identifier: str
    ) -> None:
        """Drop ``Fn::If [cond, <CloudFront statement>, AWS::NoValue]`` items.

        Only that exact shape is dropped: the true branch's only service
        principal is CloudFront and the false branch adds nothing, so the item
        grants nothing once CloudFront is gone.
        """
        if not isinstance(policy_doc, dict):
            return
        statements = policy_doc.get("Statement")
        if not isinstance(statements, list):
            return
        kept: List[Any] = []
        for item in statements:
            branches = item.get("Fn::If") if isinstance(item, dict) else None
            if (
                isinstance(branches, list)
                and len(branches) == 3
                and branches[2] == {"Ref": "AWS::NoValue"}
                and isinstance(branches[1], dict)
            ):
                probe = {"Statement": [branches[1]]}
                self._clean_policy_document_cloudfront(probe, resource_identifier)
                if not probe["Statement"]:
                    continue
            kept.append(item)
        policy_doc["Statement"] = kept

    def _clean_policy_document_cloudfront(
        self, policy_doc: Dict[str, Any], resource_identifier: str
    ) -> None:
        """Clean CloudFront-related statements from a policy document.

        Every statement dropped, and every principal list shortened, is reported
        against ``resource_identifier`` — see
        :class:`_PolicyStatementRemovalReporter` for why a silent deletion here
        is only discoverable as a runtime access-denied much later.
        """
        if not isinstance(policy_doc, dict) or "Statement" not in policy_doc:
            return

        statements = policy_doc["Statement"]
        if not isinstance(statements, list):
            return

        narrowed = 0
        cleaned_statements: List[Any] = []
        for statement in statements:
            if not isinstance(statement, dict):
                cleaned_statements.append(statement)
                continue

            principal = statement.get("Principal", {})
            should_remove = False

            if isinstance(principal, dict):
                service = principal.get("Service")
                if isinstance(service, str) and "cloudfront." in service.lower():
                    should_remove = True
                elif isinstance(service, dict) and "Fn::Sub" in service:
                    fn_sub_value = service["Fn::Sub"]
                    if (
                        isinstance(fn_sub_value, str)
                        and "cloudfront." in fn_sub_value.lower()
                    ):
                        should_remove = True
                elif isinstance(service, list):
                    filtered = []
                    for s in service:
                        keep = True
                        if isinstance(s, str) and "cloudfront." in s.lower():
                            keep = False
                        elif isinstance(s, dict) and "Fn::Sub" in s:
                            fn_sub = s["Fn::Sub"]
                            if (
                                isinstance(fn_sub, str)
                                and "cloudfront." in fn_sub.lower()
                            ):
                                keep = False
                        if keep:
                            filtered.append(s)
                    if not filtered:
                        should_remove = True
                    elif len(filtered) != len(service):
                        narrowed += 1
                        statement = statement.copy()
                        statement["Principal"] = principal.copy()
                        statement["Principal"]["Service"] = filtered

            if not should_remove:
                cleaned_statements.append(statement)

        policy_doc["Statement"] = cleaned_statements
        self._record_policy_statement_removal(
            resource_identifier,
            "CloudFront service principal",
            removed=len(statements) - len(cleaned_statements),
            narrowed=narrowed,
        )

    def _clean_parameter_groups(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Clean parameter groups in Metadata to remove references to deleted parameters."""
        metadata = template.get("Metadata", {})
        interface = metadata.get("AWS::CloudFormation::Interface", {})
        parameter_groups = interface.get("ParameterGroups", [])

        if not parameter_groups:
            return template

        cleaned_groups: List[Any] = []
        for group in parameter_groups:
            group_label = group.get("Label", {}).get("default", "")
            if group_label in self.parameter_groups_to_remove:
                logger.debug(f"Removing parameter group: {group_label}")
                continue

            original_params = group.get("Parameters", [])
            cleaned_params = [
                p for p in original_params if p not in self.parameters_to_remove
            ]
            if cleaned_params:
                group["Parameters"] = cleaned_params
                cleaned_groups.append(group)

        interface["ParameterGroups"] = cleaned_groups

        # Clean parameter labels
        parameter_labels = interface.get("ParameterLabels", {})
        for param_name in list(parameter_labels.keys()):
            if param_name in self.parameters_to_remove:
                del parameter_labels[param_name]

        return template

    def _update_configuration_maps_for_govcloud(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Update configuration maps and parameters for GovCloud defaults."""
        logger.info("Updating configuration maps for GovCloud deployment")

        mappings = template.get("Mappings", {})
        parameters = template.get("Parameters", {})

        if "ConfigurationMap" in mappings:
            mappings["ConfigurationMap"]["lending-package-sample-govcloud"] = {
                "ConfigPath": "lending-package-sample-govcloud"
            }
            logger.debug("Added lending-package-sample-govcloud to ConfigurationMap")

        if "ConfigurationPreset" in parameters:
            parameters["ConfigurationPreset"]["Default"] = (
                "lending-package-sample-govcloud"
            )
            allowed_values = parameters["ConfigurationPreset"].get("AllowedValues", [])
            if "lending-package-sample-govcloud" not in allowed_values:
                allowed_values.insert(0, "lending-package-sample-govcloud")
                parameters["ConfigurationPreset"]["AllowedValues"] = allowed_values
            logger.info(
                "Updated ConfigurationPreset default to 'lending-package-sample-govcloud'"
            )

        return template

    def _update_arn_partitions(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Check and fix any hard-coded ARN partitions."""
        logger.info("Checking ARN partitions")
        template_str = yaml.dump(template, default_flow_style=False)

        remaining_arns = len(
            re.findall(
                r"arn:aws:(?!\$\{AWS::Partition\})", template_str
            )  # arn-partition-ok: regex that DETECTS this pattern
        )
        if remaining_arns > 0:
            logger.warning(f"Found {remaining_arns} hard-coded ARN references — fixing")
            template_str = re.sub(
                r"arn:aws:(?!\$\{AWS::Partition\})",  # arn-partition-ok: regex that DETECTS this pattern
                "arn:${AWS::Partition}:",
                template_str,
            )
            template = yaml.safe_load(template_str)
            logger.info(f"Fixed {remaining_arns} hard-coded ARN references")
        else:
            logger.info("✅ All ARN references are already partition-aware")

        return template

    def _update_description(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Update template description to indicate headless version."""
        current_description = template.get("Description", "")
        if (
            "Headless" not in current_description
            and "GovCloud" not in current_description
        ):
            template["Description"] = current_description + " (Headless)"
            logger.debug("Updated template description for headless deployment")
        return template


class GovCloudTemplateTransformer(_PolicyStatementRemovalReporter):
    """Transform an IDP CloudFormation template for GovCloud (CloudFront-free).

    Unlike :class:`HeadlessTemplateTransformer` (which removes the entire UI),
    this transform KEEPS the full Web UI but makes it hostable in GovCloud,
    where the ``AWS::CloudFront::*`` resource types do not exist. cfn-lint /
    CloudFormation reject a template that merely *declares* those types even
    behind a false ``Condition`` (e.g. ``E3006 Resource type
    'AWS::CloudFront::Distribution' does not exist in 'us-gov-west-1'``), so the
    resources must be physically removed and the sole hosting option forced to
    API Gateway (see the ``WebUIHosting=APIGateway`` S3-proxy hosting mode).

    The transform:
      1. Collapses every ``Fn::If`` whose condition is ``UseCloudFrontHosting``
         to its else-branch (the API-Gateway path). This rewrites all CloudFront
         *references* — ``${CloudFrontDistribution.DomainName}``, the OAC/CSP
         refs, ``WebUIDeployment``'s ``DistributionId`` and ``cloudFrontDomain``,
         etc. — to their non-CloudFront values in one pass.
      2. Deletes the three CloudFront resources (``CloudFrontDistribution``,
         ``CloudFrontOriginAccessControl``, ``SecurityHeadersPolicy``) and the
         now-unused ``UseCloudFrontHosting`` condition and CloudFront-only
         parameters (``CloudFrontPriceClass``, ``CloudFrontAllowedGeos``).
      3. Forces ``WebUIHosting`` to ``APIGateway`` (removes ``CloudFront`` from
         AllowedValues and sets it as the Default) so the API-Gateway S3-proxy
         hosting is the only option.
      4. Fixes hard-coded ARN partitions (``arn:aws`` -> ``arn:${AWS::Partition}``)
         and updates the template description.

    Usage::

        transformer = GovCloudTemplateTransformer()
        transformer.transform(input_path, output_path)
    """

    # The AWS::CloudFront::* logical resources to remove.
    CLOUDFRONT_RESOURCES = {
        "CloudFrontDistribution",
        "CloudFrontOriginAccessControl",
        "SecurityHeadersPolicy",
    }
    # CloudFront-only parameters that become dead once CloudFront is removed.
    CLOUDFRONT_PARAMETERS = {
        "CloudFrontPriceClass",
        "CloudFrontAllowedGeos",
    }
    # Conditions that reference CloudFront and are removed after collapsing.
    CLOUDFRONT_CONDITIONS = {
        "UseCloudFrontHosting",
        "ShouldEnableGeoRestriction",
    }
    # The condition whose Fn::If blocks are collapsed to the else-branch.
    HOSTING_CONDITION = "UseCloudFrontHosting"

    # The image recipe (``Metadata.IdpImage.recipe``, see images/recipes and
    # scripts/image_inventory.py) of a function that runs behind the AWS Lambda
    # Web Adapter. The adapter is inside the image, so the function itself could
    # be created in GovCloud, but it exists only to serve a Lambda Function URL,
    # which GovCloud does not offer and step 3 removes. So the function goes,
    # with its log group, its permissions and every grant naming it, exactly as
    # the layer-based handler did before functions became images.
    LWA_RECIPE = "python-lwa"
    # The deprecated parameter that once overrode the adapter's layer ARN. Nothing
    # in the template reads it, so it is dropped once nothing references it.
    LWA_PARAMETERS = {"LambdaWebAdapterLayerArn"}

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        # Logical ids this transform deleted. Nothing in the output template may
        # still reference them (validated in validate_no_cloudfront).
        self._removed_logical_ids: Set[str] = set()

    # ---- Entry points ----

    def transform(self, input_path: str, output_path: str) -> bool:
        """Transform a template file for GovCloud and write it to output_path.

        Returns True on success. Raises :class:`TemplateFormatError` when the
        template declares a transform format other than
        :data:`SUPPORTED_TRANSFORM_FORMAT`, or none.
        """
        try:
            logger.info("🔧 Starting GovCloud (CloudFront-free) transformation")
            template = self.load_template(input_path)
            check_transform_format(template, "--govcloud")
            template = self.apply_transforms(template)
            self.save_template(template, output_path)
            if not self.validate_no_cloudfront(template):
                return False
            logger.info("🎉 GovCloud template transformation completed successfully!")
            return True
        except TemplateFormatError:
            raise
        except Exception as e:
            logger.error(f"❌ Failed to generate GovCloud template: {e}")
            if self.verbose:
                import traceback

                logger.debug(traceback.format_exc())
            return False

    def apply_transforms(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Apply all GovCloud transformations to an in-memory template dict.

        Does not check the transform format; see :meth:`transform`.
        """
        self._removed_logical_ids = set()
        self._reset_policy_statement_removals()
        # 1. Collapse Fn::If[UseCloudFrontHosting] -> else-branch everywhere.
        n_collapsed = [0]
        template = self._collapse_hosting_ifs(template, n_collapsed)
        logger.info(
            f"Collapsed {n_collapsed[0]} Fn::If[{self.HOSTING_CONDITION}] to the "
            "API-Gateway (else) branch"
        )
        # 2. Remove CloudFront resources / condition / params / outputs.
        template = self._remove_cloudfront_resources(template)
        template = self._remove_cloudfront_parameters(template)
        template = self._remove_cloudfront_conditions(template)
        template = self._remove_cloudfront_outputs(template)
        template = self._remove_cloudfront_policy_statements(template)
        template = self._clean_parameter_groups(template)
        # 3. Remove AWS::Lambda::Url resources — Lambda Function URLs are NOT
        #    available in GovCloud (per the AWS GovCloud Lambda docs), so they
        #    also raise E3006. The only one is the chat-streaming endpoint; the
        #    UI degrades gracefully (chat streaming disabled) when its
        #    stream URL (runtime config ``streamUrl``) is empty.
        template = self._remove_lambda_function_urls(template)
        # 3b. Remove the functions built by the python-lwa recipe (LWA_RECIPE):
        #     each exists only to serve a Function URL, which step 3 removed, so
        #     its handler must not be left behind (#677, from when the adapter
        #     was a commercial-only layer). The Web UI's chat still
        #     works: it auto-detects the empty streamUrl and falls back to
        #     the polling transport, which is served by the (retained)
        #     AgentChatProcessorFunction / ChatWithDocumentProcessorFunction via
        #     the UI REST API — the streaming function is not in that path.
        template = self._remove_lwa_dependent_functions(template)
        # 3c. Section vector search (#2176): GovCloud has no AWS::S3Vectors::*
        #     resource types and no multimodal embedding model to write it.
        force_section_vectors_off(template)
        prune_upgrade_neutraliser_ordering(template)
        # 4. Force WebUIHosting=APIGateway.
        template = self._force_apigateway_hosting(template)
        # 5. Default the Knowledge Base vector store to OpenSearch Serverless —
        #    S3 Vectors is not yet supported for Bedrock Knowledge Bases in
        #    GovCloud (ValidationException: "KnowledgeBase storage type
        #    S3_VECTORS is not supported"), so the commercial default would
        #    fail DOCUMENTKB creation on every GovCloud deploy.
        template = self._force_opensearch_vector_store(template)
        # 6. Default ConfigurationPreset to the GovCloud-safe sample config.
        #    The commercial default (lending-package-sample) pins Bedrock
        #    model IDs (e.g. us.amazon.nova-2-lite-v1:0) that either don't
        #    exist or aren't offered in GovCloud regions, so every processing
        #    invocation would fail with ValidationException: "The provided
        #    model identifier is invalid." until a caller manually selects
        #    lending-package-sample-govcloud.
        template = self._update_configuration_maps_for_govcloud(template)
        # 7. Default KnowledgeBaseModelId to a GovCloud-verified model. The
        #    commercial default (us.amazon.nova-pro-v1:0) uses a us. cross-
        #    region inference-profile prefix that doesn't exist in GovCloud
        #    (ValidationException: "The provided model identifier is
        #    invalid."), which would fail every Knowledge Base query.
        template = self._force_govcloud_kb_model(template)
        # 8. Partition + description.
        template = self._update_arn_partitions(template)
        template = self._update_description(template)
        self._log_policy_statement_removal_summary()
        return template

    # ---- I/O (packaged templates use long-form Fn:: intrinsics) ----

    def load_template(self, input_file: str) -> Dict[str, Any]:
        logger.info(f"Loading template from {input_file}")
        if not os.path.exists(input_file):
            raise FileNotFoundError(f"Input template file not found: {input_file}")
        with open(input_file, "r", encoding="utf-8") as f:
            template = yaml.safe_load(f)
        logger.debug(
            f"Loaded template with {len(template.get('Resources', {}))} resources"
        )
        return template

    def save_template(self, template: Dict[str, Any], output_file: str) -> None:
        logger.info(f"Saving GovCloud template to {output_file}")
        os.makedirs(
            os.path.dirname(output_file) if os.path.dirname(output_file) else ".",
            exist_ok=True,
        )
        with open(output_file, "w", encoding="utf-8") as f:
            yaml.dump(template, f, default_flow_style=False, width=120, indent=2)
        logger.info("✅ GovCloud template saved successfully")

    # ---- Fn::If collapsing ----

    def _collapse_hosting_ifs(self, node: Any, counter: List[int]) -> Any:
        """Recursively collapse Fn::If[UseCloudFrontHosting] to its else-branch.

        A CloudFormation ``Fn::If`` is ``{"Fn::If": [condition, then, else]}``.
        For the hosting condition we always take the else-branch (index 2), which
        is the API-Gateway path in this template. All other Fn::If nodes are left
        intact (their subtrees are still recursed into).
        """
        if isinstance(node, dict):
            if (
                "Fn::If" in node
                and isinstance(node["Fn::If"], list)
                and len(node["Fn::If"]) == 3
                and node["Fn::If"][0] == self.HOSTING_CONDITION
            ):
                counter[0] += 1
                # Recurse into the chosen (else) branch in case of nesting.
                return self._collapse_hosting_ifs(node["Fn::If"][2], counter)
            return {k: self._collapse_hosting_ifs(v, counter) for k, v in node.items()}
        if isinstance(node, list):
            return [self._collapse_hosting_ifs(v, counter) for v in node]
        return node

    # ---- Removal helpers ----

    def _remove_cloudfront_resources(self, template: Dict[str, Any]) -> Dict[str, Any]:
        resources = template.get("Resources", {})
        for name in self.CLOUDFRONT_RESOURCES:
            if name in resources:
                del resources[name]
                logger.debug(f"Removed CloudFront resource: {name}")
        # Defensive: drop any remaining AWS::CloudFront::* resource by type.
        for name in list(resources.keys()):
            rtype = (
                resources[name].get("Type", "")
                if isinstance(resources[name], dict)
                else ""
            )
            if isinstance(rtype, str) and rtype.startswith("AWS::CloudFront::"):
                del resources[name]
                logger.debug(f"Removed CloudFront-typed resource: {name} ({rtype})")
        return template

    def _remove_cloudfront_parameters(self, template: Dict[str, Any]) -> Dict[str, Any]:
        params = template.get("Parameters", {})
        for name in self.CLOUDFRONT_PARAMETERS:
            if name in params:
                del params[name]
                logger.debug(f"Removed CloudFront parameter: {name}")
        return template

    def _remove_cloudfront_conditions(self, template: Dict[str, Any]) -> Dict[str, Any]:
        conditions = template.get("Conditions", {})
        for name in self.CLOUDFRONT_CONDITIONS:
            if name in conditions:
                del conditions[name]
                logger.debug(f"Removed CloudFront condition: {name}")
        return template

    def _remove_cloudfront_outputs(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove Outputs whose Condition was a removed CloudFront condition."""
        outputs = template.get("Outputs", {})
        for name in list(outputs.keys()):
            out = outputs[name]
            if (
                isinstance(out, dict)
                and out.get("Condition") in self.CLOUDFRONT_CONDITIONS
            ):
                del outputs[name]
                logger.debug(f"Removed CloudFront-conditioned output: {name}")
        return template

    def _remove_lambda_function_urls(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Remove AWS::Lambda::Url resources (unavailable in GovCloud).

        Also removes the associated AWS::Lambda::Permission statements that grant
        lambda:InvokeFunctionUrl for those URLs, drops any Outputs that GetAtt the
        removed URL's FunctionUrl, and blanks the remaining references (the
        deployer's ``RuntimeConfig.streamUrl``, the test-env output) so nothing
        dangles. The Web UI degrades
        gracefully — the only Function URL here is the chat-streaming endpoint,
        which is simply disabled when its stream URL is empty.
        """
        resources = template.get("Resources", {})
        url_resources = {
            name
            for name, res in resources.items()
            if isinstance(res, dict) and res.get("Type") == "AWS::Lambda::Url"
        }
        if not url_resources:
            return template

        # Remove the URL resources themselves.
        for name in url_resources:
            del resources[name]
            logger.debug(f"Removed AWS::Lambda::Url resource: {name}")

        # Remove Lambda permissions that grant InvokeFunctionUrl (they only exist
        # to authorize the now-removed Function URLs).
        for name in list(resources.keys()):
            res = resources[name]
            if (
                not isinstance(res, dict)
                or res.get("Type") != "AWS::Lambda::Permission"
            ):
                continue
            action = res.get("Properties", {}).get("Action", "")
            if action == "lambda:InvokeFunctionUrl":
                del resources[name]
                logger.debug(f"Removed InvokeFunctionUrl permission: {name}")

        # Remove Outputs that reference a removed URL's .FunctionUrl.
        outputs = template.get("Outputs", {})
        for name in list(outputs.keys()):
            if self._references_function_url(outputs[name], url_resources):
                del outputs[name]
                logger.debug(
                    f"Removed output referencing a removed Function URL: {name}"
                )

        # Blank remaining .FunctionUrl references (WebUIDeployment's
        # RuntimeConfig.streamUrl, or Fn::Sub'd values) so nothing dangles. The UI
        # treats an empty streamUrl as "chat streaming disabled".
        removed = self._blank_function_url_refs(resources, url_resources)
        removed += self._blank_function_url_refs(outputs, url_resources)
        if removed:
            logger.info(
                f"Blanked {removed} reference(s) to removed Lambda Function URL(s)"
            )
        logger.info(
            f"Removed {len(url_resources)} AWS::Lambda::Url resource(s) "
            "(not available in GovCloud)"
        )
        return template

    @staticmethod
    def _references_function_url(node: Any, url_names: Set[str]) -> bool:
        """True if node contains a GetAtt/Sub referencing <url>.FunctionUrl."""
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "Fn::GetAtt":
                    parts = v if isinstance(v, list) else str(v).split(".")
                    if (
                        len(parts) >= 2
                        and parts[0] in url_names
                        and parts[1] == "FunctionUrl"
                    ):
                        return True
                if k == "Fn::Sub":
                    s = v[0] if isinstance(v, list) else v
                    if isinstance(s, str):
                        for u in url_names:
                            if f"{u}.FunctionUrl" in s:
                                return True
                if GovCloudTemplateTransformer._references_function_url(v, url_names):
                    return True
        elif isinstance(node, list):
            return any(
                GovCloudTemplateTransformer._references_function_url(x, url_names)
                for x in node
            )
        return False

    def _blank_function_url_refs(self, node: Any, url_names: Set[str]) -> int:
        """Replace {Fn::GetAtt: [url, FunctionUrl]} / Fn::Sub with "" in-place.

        Returns the number of references blanked.
        """
        count = 0
        if isinstance(node, dict):
            for k, v in list(node.items()):
                if isinstance(v, dict) and "Fn::GetAtt" in v:
                    ga = v["Fn::GetAtt"]
                    parts = ga if isinstance(ga, list) else str(ga).split(".")
                    if (
                        len(parts) >= 2
                        and parts[0] in url_names
                        and parts[1] == "FunctionUrl"
                    ):
                        node[k] = ""
                        count += 1
                        continue
                if isinstance(v, dict) and "Fn::Sub" in v:
                    s = v["Fn::Sub"]
                    sub_str = s[0] if isinstance(s, list) else s
                    if isinstance(sub_str, str) and any(
                        f"{u}.FunctionUrl" in sub_str for u in url_names
                    ):
                        # Replace the ${url.FunctionUrl} token with empty string.
                        for u in url_names:
                            sub_str = sub_str.replace(f"${{{u}.FunctionUrl}}", "")
                        node[k] = sub_str
                        count += 1
                        continue
                count += self._blank_function_url_refs(v, url_names)
        elif isinstance(node, list):
            # A reference can also be a list ELEMENT — an `Fn::If` branch such as
            # `!If [Cond, "", !GetAtt Url.FunctionUrl]` — which the dict branch
            # above never sees, because it only replaces dict values. Wrapping the
            # element in a one-key dict lets that branch decide, then unwraps it.
            for i, x in enumerate(node):
                holder = {"_": x}
                count += self._blank_function_url_refs(holder, url_names)
                node[i] = holder["_"]
        return count

    # ---- Removal of the functions behind the adapter (see LWA_RECIPE) ----

    def _remove_lwa_dependent_functions(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Remove the functions built by the ``python-lwa`` image recipe.

        Each serves a Function URL, which GovCloud does not have. Removing the
        function is not enough on its own: its log group, its Lambda permissions,
        the IAM statements that grant invoke on it, and any output referencing it
        must go too, and an inline IAM policy left with ``Statement: []`` is
        itself rejected by IAM ("Syntax errors in policy", 400), so emptied
        policies are dropped entirely rather than left behind.
        """
        resources = template.get("Resources", {})
        functions = {
            name for name, res in resources.items() if self._runs_behind_lwa(res)
        }
        if not functions:
            return template

        log_groups = self._referenced_log_groups(resources, functions)

        for name in functions:
            del resources[name]
            logger.debug(f"Removed Lambda Web Adapter function: {name}")

        # Drop each function's log group, but only if nothing else uses it.
        orphaned_log_groups = set()
        for lg in log_groups:
            if lg not in resources:
                continue
            definition = resources.pop(lg)
            if self._logical_id_referenced(template, lg):
                resources[lg] = definition  # still used elsewhere — keep it
            else:
                orphaned_log_groups.add(lg)
                logger.debug(f"Removed orphaned log group: {lg}")

        self._removed_logical_ids |= functions | orphaned_log_groups
        self._prune_references_to(template, self._removed_logical_ids)
        self._remove_lwa_parameters(template)

        logger.info(
            f"Removed {len(functions)} function(s) built by the {self.LWA_RECIPE} "
            f"recipe (they serve a Function URL, which GovCloud does not have): "
            f"{', '.join(sorted(functions))}"
        )
        return template

    @classmethod
    def _runs_behind_lwa(cls, resource: Any) -> bool:
        """True if ``resource`` is a function whose image recipe is ``python-lwa``."""
        if not isinstance(resource, dict):
            return False
        rtype = resource.get("Type")
        if rtype not in ("AWS::Serverless::Function", "AWS::Lambda::Function"):
            return False
        image = (resource.get("Metadata") or {}).get("IdpImage")
        return isinstance(image, dict) and image.get("recipe") == cls.LWA_RECIPE

    @staticmethod
    def _referenced_log_groups(
        resources: Dict[str, Any], function_names: Set[str]
    ) -> Set[str]:
        """Logical ids of log groups named by the given functions' LoggingConfig."""
        found: Set[str] = set()
        for name in function_names:
            logging_config = (
                resources.get(name, {}).get("Properties", {}).get("LoggingConfig", {})
            )
            log_group = (
                logging_config.get("LogGroup")
                if isinstance(logging_config, dict)
                else None
            )
            if not isinstance(log_group, dict):
                continue
            ref = log_group.get("Ref", log_group.get("!Ref"))
            if isinstance(ref, str):
                found.add(ref)
        return found

    @staticmethod
    def _logical_id_referenced(template: Dict[str, Any], logical_id: str) -> bool:
        """True if logical_id appears anywhere in the (already-pruned) template.

        The caller pops the resource's own definition first, so a hit here means
        a genuine Ref/GetAtt/Sub/DependsOn from some other place. The upgrade
        neutraliser's ordering names every resource and needs none of them, so it is
        not a reason to keep one (:func:`prune_upgrade_neutraliser_ordering` drops
        the entries afterwards).
        """
        resources = template.get("Resources") or {}
        neutraliser = resources.get(UPGRADE_NEUTRALISER)
        if isinstance(neutraliser, dict):
            neutraliser = dict(neutraliser)
            neutraliser.pop("DependsOn", None)
            props = dict(neutraliser.get("Properties") or {})
            props.pop("OrderAfter", None)
            neutraliser["Properties"] = props
            template = dict(template)
            template["Resources"] = dict(
                resources, **{UPGRADE_NEUTRALISER: neutraliser}
            )
        return logical_id in yaml.dump(template, default_flow_style=False)

    def _prune_references_to(self, template: Dict[str, Any], removed: Set[str]) -> None:
        """Strip every remaining reference to the removed logical ids.

        Handles the four shapes that actually occur: Lambda permissions targeting
        a removed function, IAM policy statements whose Resource points at one,
        DependsOn entries, and Outputs.
        """
        if not removed:
            return
        # Snapshot: pruning can itself remove resources (a Lambda permission
        # targeting a removed function), and those names must be pruned from
        # DependsOn/Outputs too — but `removed` may be the instance's own set, so
        # grow a local copy rather than the set being iterated against.
        targets = set(removed)
        resources = template.get("Resources", {})

        # 1. Lambda permissions whose FunctionName is a removed function.
        for name in list(resources.keys()):
            res = resources[name]
            if (
                isinstance(res, dict)
                and res.get("Type") == "AWS::Lambda::Permission"
                and self._node_references(
                    res.get("Properties", {}).get("FunctionName"), targets
                )
            ):
                del resources[name]
                self._removed_logical_ids.add(name)
                targets.add(name)
                logger.debug(f"Removed Lambda permission for removed function: {name}")

        # 2. IAM statements / policies. An inline policy emptied of statements is
        #    dropped: IAM rejects `Statement: []` with a 400 syntax error.
        for name in list(resources.keys()):
            res = resources[name]
            if not isinstance(res, dict):
                continue
            props = res.get("Properties", {})
            if not isinstance(props, dict):
                continue

            # Role-style inline policies: Properties.Policies[*].PolicyDocument
            policies = props.get("Policies")
            if isinstance(policies, list):
                kept_policies = []
                dropped_any = False
                for policy in policies:
                    if not isinstance(policy, dict):
                        kept_policies.append(policy)
                        continue
                    doc = policy.get("PolicyDocument")
                    if not isinstance(doc, dict):
                        kept_policies.append(policy)
                        continue
                    # A PolicyName may be an intrinsic (Fn::Sub) rather than a
                    # string; keep the identifier readable instead of rendering
                    # a dict repr into the operator-facing line.
                    raw_name = policy.get("PolicyName", "<unnamed>")
                    policy_name = (
                        raw_name if isinstance(raw_name, str) else "<computed>"
                    )
                    if self._prune_statements(doc, targets, f"{name}.{policy_name}"):
                        kept_policies.append(policy)
                    else:
                        dropped_any = True
                        logger.debug(
                            f"Dropped now-empty inline policy {policy_name} on "
                            f"{name} (IAM rejects Statement: [])"
                        )
                # Only rewrite Policies when this pass actually dropped one.
                # Touching it unconditionally rewrote unrelated resources (e.g.
                # stripping an intentional `Policies: []`), which widened the
                # GovCloud template diff and made the transform harder to audit.
                if dropped_any:
                    if kept_policies:
                        props["Policies"] = kept_policies
                    else:
                        props.pop("Policies", None)
                        logger.debug(f"Dropped now-empty Policies list on {name}")

            # Standalone policy documents (ManagedPolicy, IAM::Policy, bucket
            # policies): Properties.PolicyDocument. Only remove the resource if
            # pruning is what emptied it — a policy that was already statement-
            # less is not ours to delete.
            doc = props.get("PolicyDocument")
            if isinstance(doc, dict) and doc.get("Statement"):
                if not self._prune_statements(doc, targets, name):
                    del resources[name]
                    self._removed_logical_ids.add(name)
                    targets.add(name)
                    logger.debug(f"Removed policy resource emptied by pruning: {name}")

        # 3. DependsOn entries pointing at removed resources.
        for res in resources.values():
            if not isinstance(res, dict) or "DependsOn" not in res:
                continue
            deps = res["DependsOn"]
            if isinstance(deps, str):
                if deps in targets:
                    del res["DependsOn"]
            elif isinstance(deps, list):
                kept = [d for d in deps if d not in targets]
                if kept:
                    res["DependsOn"] = kept
                else:
                    del res["DependsOn"]

        # 4. Outputs referencing a removed resource.
        outputs = template.get("Outputs", {})
        for name in list(outputs.keys()):
            if self._node_references(outputs[name], targets):
                del outputs[name]
                logger.debug(f"Removed output referencing a removed resource: {name}")

    def _prune_statements(
        self, doc: Dict[str, Any], removed: Set[str], resource_identifier: str
    ) -> bool:
        """Prune statements referencing removed ids. Returns True if any remain.

        A statement whose ``Resource`` list only partly references removed ids
        keeps its surviving entries; one left with no resources at all is
        dropped, since an Allow with an empty Resource is invalid. Both outcomes
        are reported against ``resource_identifier``, for the reason given on
        :class:`_PolicyStatementRemovalReporter`.
        """
        statements = doc.get("Statement")
        if isinstance(statements, dict):
            statements = [statements]
        if not isinstance(statements, list):
            return True

        narrowed = 0
        kept: List[Any] = []
        for stmt in statements:
            if not isinstance(stmt, dict):
                kept.append(stmt)
                continue
            resource = stmt.get("Resource")
            if isinstance(resource, list):
                surviving = [
                    r for r in resource if not self._node_references(r, removed)
                ]
                if not surviving:
                    continue
                if len(surviving) != len(resource):
                    narrowed += 1
                    stmt = {**stmt, "Resource": surviving}
            elif self._node_references(resource, removed):
                continue
            kept.append(stmt)

        doc["Statement"] = kept
        self._record_policy_statement_removal(
            resource_identifier,
            "reference to a resource this transform removed",
            removed=len(statements) - len(kept),
            narrowed=narrowed,
        )
        return bool(kept)

    @classmethod
    def _node_references(cls, node: Any, names: Set[str]) -> bool:
        """True if node contains a Ref/GetAtt/Sub pointing at one of names."""
        if not names:
            return False
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "Ref" and isinstance(value, str) and value in names:
                    return True
                if key == "Fn::GetAtt":
                    parts = value if isinstance(value, list) else str(value).split(".")
                    if parts and parts[0] in names:
                        return True
                if key == "Fn::Sub":
                    text = value[0] if isinstance(value, list) else value
                    # Match the WHOLE logical id, not a prefix: "${FooAlarm}" is
                    # NOT a reference to a removed "Foo". A ${...} token either
                    # closes with "}" or continues with ".Attribute", so require
                    # one of those to follow the name — otherwise a surviving
                    # resource whose name merely starts with a removed one would
                    # have its IAM statement silently pruned.
                    if isinstance(text, str) and any(
                        f"${{{n}}}" in text or f"${{{n}." in text for n in names
                    ):
                        return True
                if cls._node_references(value, names):
                    return True
        elif isinstance(node, list):
            return any(cls._node_references(x, names) for x in node)
        return False

    def _remove_lwa_parameters(self, template: Dict[str, Any]) -> None:
        """Drop the deprecated adapter-layer parameter once nothing uses it.

        ``LambdaWebAdapterLayerArn`` overrode a layer no function uses any more,
        and the GovCloud template never had a working value for it (no GovCloud
        publication of the layer exists), so it is not advertised there. It is
        removed only when nothing outside ``Parameters`` and ``Metadata`` names it.
        """
        params = template.get("Parameters", {})
        for name in self.LWA_PARAMETERS:
            if name in params and not self._parameter_still_used(template, name):
                del params[name]
                logger.debug(f"Removed dead LWA parameter: {name}")
        # Tidy the console UI so no group/label points at a removed parameter.
        interface = template.get("Metadata", {}).get(
            "AWS::CloudFormation::Interface", {}
        )
        for group in interface.get("ParameterGroups", []) or []:
            plist = group.get("Parameters", [])
            group["Parameters"] = [p for p in plist if p in params]
        labels = interface.get("ParameterLabels", {}) or {}
        for p in list(labels.keys()):
            if p in self.LWA_PARAMETERS and p not in params:
                del labels[p]

    @staticmethod
    def _parameter_still_used(template: Dict[str, Any], name: str) -> bool:
        """True if anything outside Parameters/Metadata still uses name.

        Parameters holds the declaration itself; Metadata only holds console
        groups/labels, which are tidied separately. Rules ARE probed — a Rule
        referencing a deleted parameter is a template error.
        """
        probe = {
            k: v for k, v in template.items() if k not in ("Parameters", "Metadata")
        }
        return name in yaml.dump(probe, default_flow_style=False)

    def _remove_cloudfront_policy_statements(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Drop IAM/bucket policy statements scoped to the CloudFront service.

        The LoggingBucket grants ``cloudfront.<urlsuffix>`` log-delivery write
        access (Sid ``AllowCloudFrontLogs``). With CloudFront removed this is
        dead, and the CloudFront service principal does not exist in GovCloud —
        some IAM validators reject an Allow to a nonexistent service principal —
        so strip any statement whose Principal.Service resolves to the
        CloudFront service.
        """
        resources = template.get("Resources", {})
        for name, res in resources.items():
            if not isinstance(res, dict):
                continue
            props = res.get("Properties", {})
            policy = props.get("PolicyDocument", {})
            statements = policy.get("Statement") if isinstance(policy, dict) else None
            if not isinstance(statements, list):
                continue
            kept = []
            for stmt in statements:
                if isinstance(stmt, dict) and self._is_cloudfront_service_statement(
                    stmt
                ):
                    continue
                kept.append(stmt)
            policy["Statement"] = kept
            self._record_policy_statement_removal(
                name,
                "CloudFront service principal",
                removed=len(statements) - len(kept),
            )
        return template

    @staticmethod
    def _is_cloudfront_service_statement(stmt: Dict[str, Any]) -> bool:
        principal = stmt.get("Principal")
        if not isinstance(principal, dict):
            return False
        service = principal.get("Service")
        candidates = service if isinstance(service, list) else [service]
        for svc in candidates:
            # Service may be a plain string or an Fn::Sub dict.
            text = ""
            if isinstance(svc, str):
                text = svc
            elif isinstance(svc, dict):
                text = str(svc.get("Fn::Sub", svc))
            if "cloudfront." in text:
                return True
        return False

    def _force_apigateway_hosting(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Force WebUIHosting to APIGateway (the only GovCloud-viable option)."""
        params = template.get("Parameters", {})
        webui = params.get("WebUIHosting")
        if isinstance(webui, dict):
            webui["AllowedValues"] = ["APIGateway"]
            webui["Default"] = "APIGateway"
            webui["Description"] = (
                "Frontend hosting method. Fixed to APIGateway for GovCloud "
                "(CloudFront is not available in GovCloud regions). The Web UI is "
                "served as an S3 proxy on the REST API; set "
                "ApiGatewayVisibility=PRIVATE for VPC-only access."
            )
            logger.info("Forced WebUIHosting=APIGateway (CloudFront removed)")
        return template

    def _force_opensearch_vector_store(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Default KnowledgeBaseVectorStore to OpenSearch Serverless.

        S3 Vectors is not yet supported for Bedrock Knowledge Bases in GovCloud
        regions. The commercial template defaults to S3_VECTORS; override the
        default here so a GovCloud deploy that doesn't explicitly pass this
        parameter still succeeds. Both AllowedValues are kept (not forced,
        unlike WebUIHosting) since S3_VECTORS may become available later and
        OpenSearch Serverless requires its own IAM/network setup.
        """
        params = template.get("Parameters", {})
        vector_store = params.get("KnowledgeBaseVectorStore")
        if (
            isinstance(vector_store, dict)
            and vector_store.get("Default") != "OPENSEARCH_SERVERLESS"
        ):
            vector_store["Default"] = "OPENSEARCH_SERVERLESS"
            logger.info(
                "Defaulted KnowledgeBaseVectorStore=OPENSEARCH_SERVERLESS "
                "(S3 Vectors unsupported for Bedrock Knowledge Bases in GovCloud)"
            )
        return template

    # GovCloud-verified value for KnowledgeBaseModelId (see the AllowedValues
    # comment in template.yaml for how these were verified).
    GOVCLOUD_KB_MODEL_DEFAULT = "amazon.nova-pro-v1:0"

    def _force_govcloud_kb_model(self, template: Dict[str, Any]) -> Dict[str, Any]:
        """Default KnowledgeBaseModelId to a GovCloud-verified model.

        The commercial default (us.amazon.nova-pro-v1:0) uses a us.
        cross-region inference-profile prefix that returns ValidationException
        ("The provided model identifier is invalid.") in GovCloud regions —
        none of the us./eu./global. prefixed AllowedValues work there. Only
        override the Default; AllowedValues already carries the GovCloud-safe
        entries (added alongside the commercial ones in template.yaml) so a
        caller can still pick a different verified model explicitly.
        """
        params = template.get("Parameters", {})
        kb_model = params.get("KnowledgeBaseModelId")
        if (
            isinstance(kb_model, dict)
            and kb_model.get("Default") != self.GOVCLOUD_KB_MODEL_DEFAULT
        ):
            kb_model["Default"] = self.GOVCLOUD_KB_MODEL_DEFAULT
            logger.info(
                f"Defaulted KnowledgeBaseModelId={self.GOVCLOUD_KB_MODEL_DEFAULT} "
                "(commercial us./eu./global. inference-profile prefixes are "
                "invalid in GovCloud)"
            )
        return template

    # ---- Parameter-group tidy (drop dangling CloudFront param labels) ----

    def _clean_parameter_groups(self, template: Dict[str, Any]) -> Dict[str, Any]:
        metadata = template.get("Metadata", {})
        interface = metadata.get("AWS::CloudFormation::Interface", {})
        groups = interface.get("ParameterGroups", [])
        removed = self.CLOUDFRONT_PARAMETERS
        for group in groups:
            plist = group.get("Parameters", [])
            group["Parameters"] = [p for p in plist if p not in removed]
        labels = interface.get("ParameterLabels", {})
        for p in list(labels.keys()):
            if p in removed:
                del labels[p]
        return template

    # ---- Configuration preset default (mirrors HeadlessTemplateTransformer's
    # ---- helper of the same name — kept independent since the two classes
    # ---- transform disjoint templates and neither imports the other) ----

    def _update_configuration_maps_for_govcloud(
        self, template: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Default ConfigurationPreset to the GovCloud-safe sample config.

        The commercial default (lending-package-sample) pins Bedrock model
        IDs that either don't exist or aren't offered in GovCloud regions
        (e.g. ``us.amazon.nova-2-lite-v1:0``), so document processing fails
        with ``ValidationException: The provided model identifier is
        invalid.`` until ``lending-package-sample-govcloud`` — which pins
        GovCloud-available models — is selected instead.
        """
        logger.info("Updating configuration maps for GovCloud deployment")

        mappings = template.get("Mappings", {})
        parameters = template.get("Parameters", {})

        if "ConfigurationMap" in mappings:
            mappings["ConfigurationMap"]["lending-package-sample-govcloud"] = {
                "ConfigPath": "lending-package-sample-govcloud"
            }
            logger.debug("Added lending-package-sample-govcloud to ConfigurationMap")

        if "ConfigurationPreset" in parameters:
            parameters["ConfigurationPreset"]["Default"] = (
                "lending-package-sample-govcloud"
            )
            allowed_values = parameters["ConfigurationPreset"].get("AllowedValues", [])
            if "lending-package-sample-govcloud" not in allowed_values:
                allowed_values.insert(0, "lending-package-sample-govcloud")
                parameters["ConfigurationPreset"]["AllowedValues"] = allowed_values
            logger.info(
                "Updated ConfigurationPreset default to 'lending-package-sample-govcloud'"
            )

        return template

    # ---- ARN partition + description (mirror the headless helpers) ----

    def _update_arn_partitions(self, template: Dict[str, Any]) -> Dict[str, Any]:
        template_str = yaml.dump(template, default_flow_style=False)
        remaining = len(
            re.findall(r"arn:aws:(?!\$\{AWS::Partition\})", template_str)
        )  # arn-partition-ok: regex that DETECTS this pattern
        if remaining > 0:
            logger.warning(f"Found {remaining} hard-coded ARN references — fixing")
            template_str = re.sub(
                r"arn:aws:(?!\$\{AWS::Partition\})",  # arn-partition-ok: regex that DETECTS this pattern
                "arn:${AWS::Partition}:",
                template_str,
            )
            template = yaml.safe_load(template_str)
        return template

    def _update_description(self, template: Dict[str, Any]) -> Dict[str, Any]:
        current = template.get("Description", "")
        if "GovCloud" not in current:
            template["Description"] = current + " (GovCloud - CloudFront removed)"
        return template

    # ---- Validation ----

    # Resource types that do not exist in GovCloud regions and would raise
    # cfn-lint E3006 (and fail deployment) if left in the template.
    GOVCLOUD_UNSUPPORTED_TYPE_PREFIXES = ("AWS::CloudFront::",)
    GOVCLOUD_UNSUPPORTED_TYPES = frozenset({"AWS::Lambda::Url"})

    def validate_no_cloudfront(self, template: Dict[str, Any]) -> bool:
        """Assert no GovCloud-unsupported resource types or dangling refs remain.

        Checks for AWS::CloudFront::* and AWS::Lambda::Url (both raise E3006 in
        GovCloud), plus dangling references to the removed CloudFront resources /
        condition. (Name kept for backwards compatibility.)
        """
        issues: List[str] = []
        resources = template.get("Resources", {})
        for name, res in resources.items():
            rtype = res.get("Type", "") if isinstance(res, dict) else ""
            if isinstance(rtype, str) and (
                rtype.startswith(self.GOVCLOUD_UNSUPPORTED_TYPE_PREFIXES)
                or rtype in self.GOVCLOUD_UNSUPPORTED_TYPES
            ):
                issues.append(
                    f"GovCloud-unsupported resource type still present: {name} ({rtype})"
                )

        # No reference to a removed CloudFront logical id should survive.
        template_str = yaml.dump(template, default_flow_style=False)
        for ref in self.CLOUDFRONT_RESOURCES:
            if ref in template_str:
                issues.append(
                    f"Dangling reference to removed CloudFront resource: {ref}"
                )
        if self.HOSTING_CONDITION in template_str:
            issues.append(
                f"Dangling reference to removed condition: {self.HOSTING_CONDITION}"
            )

        # Nothing may still reference a resource this transform deleted (e.g. the
        # LWA-dependent chat streaming function, its log group, or the IAM
        # statement that granted invoke on it). A survivor here is a guaranteed
        # deploy-time rollback, so fail the publish instead.
        #
        # Matched on a word boundary, not a raw substring: a SURVIVING resource
        # whose logical id merely contains a removed one (e.g. a retained
        # "FooAlarm" after "Foo" was removed) must not fail the publish for a
        # non-reason. Surviving logical ids are excluded from the haystack for the
        # same reason.
        surviving = set(resources) | set(template.get("Outputs", {}) or {})
        for ref in sorted(self._removed_logical_ids):
            if any(s != ref and ref in s for s in surviving):
                # A retained id contains this name, so a raw scan would false-
                # positive. Fall back to structural reference detection.
                if self._node_references(template, {ref}):
                    issues.append(f"Dangling reference to removed resource: {ref}")
                continue
            if re.search(rf"\b{re.escape(ref)}\b", template_str):
                issues.append(f"Dangling reference to removed resource: {ref}")

        # An inline IAM policy emptied by pruning must be dropped, not left with
        # an empty statement list — IAM rejects it with "Syntax errors in policy"
        # (400) and the stack rolls back at a different, confusing place.
        for name, res in resources.items():
            if not isinstance(res, dict):
                continue
            props = res.get("Properties", {})
            if not isinstance(props, dict):
                continue
            docs = [
                p.get("PolicyDocument")
                for p in (props.get("Policies") or [])
                if isinstance(p, dict)
            ]
            docs.append(props.get("PolicyDocument"))
            for doc in docs:
                if isinstance(doc, dict) and doc.get("Statement") == []:
                    issues.append(f"Empty IAM policy Statement list on {name}")

        if issues:
            for issue in issues:
                logger.error(f"GovCloud validation issue: {issue}")
            return False
        logger.info(
            "✅ GovCloud template contains no CloudFront / Lambda-URL resources or "
            "dangling refs"
        )
        return True
