# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Orphaned resources cleanup module for IDP CLI.

Safely identifies and cleans up orphaned IDP resources from deleted stacks.

Safety features:
- Only touches resources belonging to verified IDP stacks, identified by a
  CloudFormation Description beginning with "AWS GenAI IDP Accelerator" and
  never by the stack's name
- A live stack of any solution protects the resources named after it
- Only deletes resources from stacks in DELETE_COMPLETE state
- Multi-region stack discovery for global resources (CloudFront, IAM)
- A Region whose stack listing failed part-way may lack a live stack, so
  nothing whose owner depends on it is deleted (``_discovery_gap``)
- Confirmation prompts by default (use --yes to skip)
- Stack ID tracking for audit trail
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import boto3
import click
from botocore.config import Config
from rich.console import Console
from rich.markup import escape
from rich.progress import Progress, SpinnerColumn, TextColumn

logger = logging.getLogger(__name__)
console = Console()

# Regions to check for IDP stacks when the caller names none and the Regions
# enabled for the account cannot be listed. A superset of the
# Regions releases are published to (`scripts/aws-release.sh`), because a customer
# can deploy from source anywhere — but every published Region belongs here, or
# the orphaned resources of a deleted stack in it are skipped and leak.
#
# ⚠️ This is only the fallback for a run that names no Regions (the SDK's
# `regions=None`, the CLI without `--check-stack-regions`) and whose
# ec2:DescribeRegions call failed. Such a run otherwise scans every Region enabled
# for the account (OrphanedResourceCleanup._enabled_regions), which is the only
# coverage under which a global resource may be deleted; after the fallback none
# is (_discovery_gap).
IDP_REGIONS = [
    "us-east-1",
    "us-west-2",
    "eu-central-1",
    "eu-west-1",
    "ap-southeast-1",
    "ap-northeast-1",
    "ca-central-1",
]

#: Error text of a throttled AWS call. A stack read that failed this way is an
#: error, not a warning, in ``cleanup_lambda_enis``.
THROTTLING_MARKERS = (
    "Throttling",
    "ThrottlingException",
    "Rate exceeded",
    "TooManyRequests",
    "RequestLimitExceeded",
)

# IDP solution identifier in CloudFormation Description. The root template and
# the nested stacks whose resources the sweeps attribute (patterns/unified and
# the templates under nested/) begin their Description with it; the Feature
# Platform's nested stack and the extension stacks do not, and are not treated
# as IDP stacks (the Feature Platform stack's log groups are swept as its root
# stack's, see OrphanedResourceCleanup._attribute_to_stack). The --headless
# and --govcloud transforms only append to it.
# ListStacks returns TemplateDescription for a DELETE_COMPLETE stack: in a
# development account in December 2026, all 1,342 deleted stacks the solution
# deployed, root and nested and from releases back to 0.5.x, carried it at the
# start of their Description.
IDP_DESCRIPTION_MARKER = "AWS GenAI IDP Accelerator"


# What follows a stack's name in the names of the log groups it creates. A log
# group is attributed to the longest name of a stack CloudFormation lists in the
# log group's Region (live or deleted, of any solution), and only when the rest of
# the name is one of these shapes; see extract_stack_name_from_log_group.
#
# `<RootStack>-<LogicalId>-<suffix>` is how CloudFormation names a nested stack;
# the suffix is about twelve upper-case letters and digits.
_NESTED_STACK_REMAINDER = re.compile(r"[A-Za-z0-9]+-[A-Z0-9]{8,14}")
# A generated log group name, `<Stack>-<LogicalId>-<12 letters and digits>`,
# where <Stack> may be a nested stack CloudFormation no longer lists.
_GENERATED_LOG_GROUP_REMAINDER = re.compile(
    r"(?:[A-Za-z0-9]+-[A-Z0-9]{8,14}-)?[A-Za-z0-9]+-[A-Za-z0-9]{12}"
)
# A generated function name, `<Stack>-<LogicalId>-<12 letters and digits>`,
# truncated by CloudFormation to 64 characters, which can cut a nested stack's
# name and logical id anywhere (`IDP1-DOCUMENTKB--S3VectorManagerFunction-...`).
_GENERATED_FUNCTION_REMAINDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*-[A-Za-z0-9]{12}")
# Functions the root, nested and Feature Platform templates name
# `<stack name>-<suffix>`, so that Lambda's default log group is
# `/aws/lambda/<stack name>-<suffix>`. Each is accepted with and without the
# `-img` the container-image releases added. An extension's own names, such as
# `<MainStackName>-<FeatureId>-runtime-manager`, are deliberately absent: they
# carry the main stack's name but belong to the extension's stack, which can
# outlive it. test_cleanup_orphaned_name_extraction.py derives the names from the
# templates and from scripts/upgrade_source_releases.json, which records the
# releases an upgrade starts from, and fails on one missing here.
LOG_GROUP_FUNCTION_SUFFIXES = frozenset(
    {
        "AgentProcessor",
        "AgentRequestHandler",
        "CalculateCapacity",
        "CalculateCapacityResolver",
        "CircuitBreakerManager",
        "ExtractBenchProDeployer",
        "FccDatasetDeployer",
        "FinetuningDeploymentHandler",
        "FinetuningJobCreator",
        "FinetuningJobStatusChecker",
        "FinetuningJobsResolver",
        "FinetuningListDocuments",
        "FinetuningMergeData",
        "FinetuningProcessDocument",
        "MultiDocBuildRun",
        "MultiDocPrepare",
        "OcrBenchmarkDeployer",
        "RvlCdipNmpDeployer",
        "VersionCheckResolver",
        "W2DatasetDeployer",
        "agentcore-mcp-handler",
        "blueprint-optimization",
        "fp-apply-feature-config-preset",
        "dmn-engine",
        "fp-register-feature",
        "fp-register-feature-hooks",
        "http-api-dispatcher",
        "mcp-credential-manager",
        "workflows-api",
    }
)
# State machines whose log group is `/aws/vendedlogs/states/<stack name>-<suffix>`.
LOG_GROUP_STATE_MACHINE_SUFFIXES = frozenset(
    {"FinetuningStateMachine", "data-mart-migration", "workflows"}
)
# Build projects of releases before 0.6.15 that logged to the group CodeBuild
# creates itself, `/aws/codebuild/<project name>`, outside the stack, so that it
# outlived it (the root template's UpgradeNeutraliser deletes it on upgrade, see
# LegacyBuildProjects): the root's UICodeBuildProject, `<stack>-webui-build`,
# and the pattern stack's DockerBuildProject, `<pattern stack>-docker-build`.
LOG_GROUP_BUILD_PROJECT_SUFFIXES = frozenset({"webui-build", "docker-build"})
# `<LogicalId>-<suffix>-` of a nested stack CloudFormation no longer lists, ahead
# of a fixed function, state machine or build project name the nested template
# gives it, such as `<root>-APIRESOLVERSTACK-<suffix>-AgentRequestHandler`.
_UNLISTED_NESTED_PREFIX = re.compile(r"[A-Za-z0-9]+-[A-Z0-9]{8,14}-")
# The second segment of `/<StackName>/<service>/<name>`.
# `codebuild` is the stack-owned group the build projects of 0.6.15 to 0.6.18 ran
# with.
_STACK_PATH_SERVICES = frozenset({"lambda", "apigateway", "ecs", "codebuild"})


#: The CloudWatch Logs resource policy log delivery adds each Step Functions
#: log group to (cleanup_logs_resource_policies).
LOGS_DELIVERY_POLICY = "AWSLogDeliveryWrite20150319"
# A log group ARN as a resource policy names it, with or without a
# `:*` or `:log-stream:<name>` tail. Log group names cannot contain a colon.
_LOG_GROUP_ARN = re.compile(
    r"arn:[^:]+:logs:(?P<region>[^:]*):(?P<account>[^:]*):log-group:"
    r"(?P<name>[^:]+)(?::.*)?"
)


#: The tables a nested stack retains when the stack is deleted, by the name part
#: CloudFormation gives them, and the nested stack's logical id in the root
#: template. Such a table is named
#: ``<root>-<nested logical id>-<random>-<logical id>-<random>``.
_NESTED_RETAINED_TABLES = {
    # feature-platform/main-stack-extensions/template.yaml (DeletionPolicy: Retain)
    "-InstalledFeaturesTable-": "FeaturePlatformStack",
    # nested/workflows/template.yaml (DeletionPolicy: RetainExceptOnCreate)
    "-WorkflowsTable-": "WORKFLOWSSTACK",
    "-CasesTable-": "WORKFLOWSSTACK",
    "-PoliciesTable-": "WORKFLOWSSTACK",
}


def _split_log_group_name(log_group_name: str) -> Optional[Tuple[str, str]]:
    """``(text that starts with a stack name, shape)`` for a log group name.

    The shapes are the ones the solution's templates produce (CLAUDE.md's "AWS
    Access for Live Troubleshooting" lists the Lambda ones): ``path`` for
    ``/<StackName>/lambda/<LogicalId>``, ``/apigateway/``, ``/ecs/`` and
    ``/codebuild/`` (only
    those, so a short deleted stack name such as ``dev`` does not claim
    ``/dev/api/access``) and for a pattern stack's
    ``/aws/vendedlogs/states/<StackName>/workflow``, ``function`` for Lambda's
    ``/aws/lambda/<function name>``, ``generated`` for CloudFormation's
    ``<StackName>-<LogicalId>-<suffix>``, ``states`` for the other Step
    Functions groups, ``codebuild`` for the groups CodeBuild created for the
    build projects of releases before 0.6.15, ``exact`` for the Glue crawler
    groups and ``waf`` for the WAF log group. Anything else, including every
    other ``/aws/...`` group and API Gateway's
    ``API-Gateway-Execution-Logs_<api id>/<stage>`` (which names no stack), is
    ``None``.
    """
    glue = "/aws-glue/crawlers-role/"
    if log_group_name.startswith(glue):
        role = log_group_name[len(glue) :]
        if "-DocumentSectionsCrawlerRole-" in role:
            return role.split("-DocumentSectionsCrawlerRole-")[0], "exact"
        return None
    if log_group_name.startswith("/aws/lambda/"):
        function = log_group_name[len("/aws/lambda/") :]
        # A `GENAIIDP-<stack>-...` name is handled by the caller, which tries the
        # whole name first, so that a stack named `GENAIIDP-...` keeps its own.
        return function, "function"
    states = "/aws/vendedlogs/states/"
    if log_group_name.startswith(states):
        machine = log_group_name[len(states) :]
        if "/" in machine:
            stack, rest = machine.split("/", 1)
            return (stack, "path") if rest == "workflow" else None
        return machine, "states"
    codebuild = "/aws/codebuild/"
    if log_group_name.startswith(codebuild):
        return log_group_name[len(codebuild) :], "codebuild"
    if log_group_name.startswith(("/aws/", "/aws-")):
        return None
    if log_group_name.startswith("/"):
        segments = log_group_name[1:].split("/")
        if len(segments) > 2 and segments[1] in _STACK_PATH_SERVICES:
            return segments[0], "path"
        return None
    if log_group_name.startswith("aws-waf-logs-"):
        return log_group_name[len("aws-waf-logs-") :], "waf"
    if "/" in log_group_name:
        return None
    return log_group_name, "generated"


def _fixed_name_fits(remainder: str, names: frozenset) -> bool:
    """Whether ``remainder`` is one of ``names``, directly or under an unlisted
    nested stack's ``<LogicalId>-<suffix>-``, with or without ``-img``."""
    candidates = [remainder]
    nested = _UNLISTED_NESTED_PREFIX.match(remainder)
    if nested and nested.end() < len(remainder):
        candidates.append(remainder[nested.end() :])
    return any(
        name in names or (name.endswith("-img") and name[: -len("-img")] in names)
        for name in candidates
    )


def _looks_like_unlisted_idp_group(log_group_name: str) -> bool:
    """Whether a group nobody could attribute still has an IDP deployment's look.

    Only for reporting: a nested pattern stack's ``/<root>-PATTERN...`` Lambda
    group or the Glue crawler group, the shapes the sweep listed before it
    attributed by the stack list. Nothing is deleted on the strength of it.
    """
    return ("/lambda/" in log_group_name and "-PATTERN" in log_group_name) or (
        log_group_name.startswith("/aws-glue/crawlers-role/")
        and "DocumentSectionsCrawlerRole" in log_group_name
    )


def _remainder_fits(shape: str, remainder: str) -> bool:
    """Whether ``remainder`` is what a stack's own log group puts after its name."""
    if shape == "exact":
        return remainder == ""
    if shape == "path":
        return remainder == "" or bool(_NESTED_STACK_REMAINDER.fullmatch(remainder))
    if shape == "function":
        return _fixed_name_fits(remainder, LOG_GROUP_FUNCTION_SUFFIXES) or bool(
            _GENERATED_FUNCTION_REMAINDER.fullmatch(remainder)
        )
    if shape == "states":
        return _fixed_name_fits(remainder, LOG_GROUP_STATE_MACHINE_SUFFIXES)
    if shape == "codebuild":
        return _fixed_name_fits(remainder, LOG_GROUP_BUILD_PROJECT_SUFFIXES)
    if shape == "waf":
        return remainder == "api"
    if shape == "generated":
        return bool(_GENERATED_LOG_GROUP_REMAINDER.fullmatch(remainder))
    return False


def is_idp_stack_summary(stack_summary: Dict[str, Any]) -> bool:
    """Whether a ``ListStacks`` summary describes a stack the solution deployed.

    The only test is the template's Description, which must *begin* with
    ``IDP_DESCRIPTION_MARKER``. The stack's name is deliberately not consulted:
    a name is chosen by whoever deploys a stack, so a rule such as "starts with
    ``IDP-``" also accepts another solution's stack, and everything this module
    does to a deleted IDP stack's leftovers would then be done to that stack's.
    A stack whose template had no Description, or another one, is not an IDP
    stack, whatever it is called.
    """
    description = stack_summary.get("TemplateDescription") or ""
    return description.lstrip().startswith(IDP_DESCRIPTION_MARKER)


class OrphanedResourceCleanup:
    """Safely clean up orphaned IDP resources from deleted stacks."""

    def __init__(self, region: str, profile: Optional[str] = None):
        """Initialize cleanup with AWS session.

        Args:
            region: Primary AWS region for stack discovery
            profile: AWS profile name (optional)
        """
        self.region = region
        self.session = (
            boto3.Session(profile_name=profile) if profile else boto3.Session()
        )

        # Initialize clients
        self.cloudfront = self.session.client("cloudfront")
        self.logs = self.session.client("logs", region_name=region)
        self.appsync = self.session.client("appsync", region_name=region)
        self.iam = self.session.client("iam")
        self.sts = self.session.client("sts")
        self.s3 = self.session.client("s3", region_name=region)
        self.dynamodb = self.session.client("dynamodb", region_name=region)

        self.account_id = self.sts.get_caller_identity()["Account"]

        # Stack caches populated by discover_idp_stacks()
        self._active_stacks: Dict[str, Dict] = {}  # stack_name -> {id, region, status}
        self._deleted_stacks: Dict[str, Dict] = {}  # stack_name -> {id, region, status}
        # Every deleted instance of an IDP stack, not only the last one listed per
        # name: a name deleted and redeployed several times has one id per
        # deployment, and each may have left network interfaces behind. Each is
        # {name, id, region, deleted}, including the deleted instances of a name a
        # live stack holds again: cleanup_lambda_enis attributes by stack id, and
        # every other sweep, which matches by name, still uses _deleted_stacks.
        self._deleted_stack_instances: List[Dict] = []
        # Live stacks that are not IDP stacks, by name. They are never cleaned
        # up; a name in here is only taken out of _deleted_stacks, so that a
        # deleted IDP stack whose name another solution's live stack holds has
        # nothing swept by name. get_stack_state answers UNKNOWN for them.
        self._live_other_stacks: Dict[str, Dict] = {}
        # Every stack ListStacks returned, of any solution, per Region and by
        # upper-cased name: {name, live, idp}. A name with a live instance is
        # recorded as live; "idp" is that live instance's verdict, or for a name
        # with only deleted instances, whether any of them was an IDP stack.
        # Log groups are attributed against it (extract_stack_name_from_log_group).
        # A Region whose listing failed, or that was not scanned, is absent, so
        # nothing in it is attributed; cleanup_log_groups reports that.
        self._stacks_by_region: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # The Regions discovery tried to list, whether or not the listing worked.
        self._regions_scanned: set = set()
        # Region -> the error that stopped its listing, for every scanned Region
        # whose ListStacks did not run to the last page. The stacks of the pages
        # read before the failure are kept, but a live stack on a page that was
        # never read is missing, so no DELETED verdict that depends on such a
        # Region is acted on (_discovery_gap).
        self._regions_incomplete: Dict[str, str] = {}
        # Whether the caller chose the Regions (--check-stack-regions, regions=
        # in the SDK). Without that, discovery scans every enabled Region, and a
        # global resource is deleted only when every one of them was listed in
        # full; with it, the Regions left out are the caller's choice and are
        # reported as not checked (_discovery_results).
        self._regions_limited = False
        # The Regions enabled for the account, from ec2:DescribeRegions, once
        # read; _enabled_regions_error holds why they could not be.
        self._enabled_regions_cache: Optional[List[str]] = None
        self._enabled_regions_error = ""
        # Discovery has run, not that it succeeded everywhere: see
        # _regions_incomplete for that.
        self._discovery_complete = False
        # stack_name -> (verdict, reason), ("", "") once confirmed gone; see
        # _still_present_elsewhere.
        self._presence_elsewhere: Dict[str, Tuple[str, str]] = {}
        self._cfn_clients: Dict[str, Any] = {}

        # Track "yes/no to all" decisions per resource type
        self._yes_to_all: Dict[str, bool] = {}  # resource_type -> True/False
        self._no_to_all: Dict[str, bool] = {}  # resource_type -> True/False

        # Max concurrent workers for bulk deletion
        # AWS service limits are typically 100+ RPS for most operations
        # 50 workers strikes balance between speed and not overwhelming the API
        self._max_workers = 50

    def _get_cfn_client(self, region: str):
        """Get CloudFormation client for a specific region, built once per Region.

        _still_present_elsewhere asks every enabled Region once per deleted stack
        name, so an uncached client would be rebuilt for each of those calls.
        It retries in adaptive mode, because cleanup_lambda_enis can read the
        resources and events of every deleted stack of a Region in a row.
        """
        if region not in self._cfn_clients:
            self._cfn_clients[region] = self.session.client(
                "cloudformation",
                region_name=region,
                config=Config(retries={"mode": "adaptive", "max_attempts": 10}),
            )
        return self._cfn_clients[region]

    def _enabled_regions(self) -> Optional[List[str]]:
        """The Regions enabled for the account, or ``None`` if they cannot be read.

        Without AllRegions, DescribeRegions lists only the Regions enabled for
        the account, which are the only ones a stack can exist in. Read once.
        """
        if self._enabled_regions_cache is None and not self._enabled_regions_error:
            try:
                ec2 = self.session.client("ec2", region_name=self.region)
                self._enabled_regions_cache = sorted(
                    r["RegionName"] for r in ec2.describe_regions()["Regions"]
                )
            except Exception as e:
                self._enabled_regions_error = str(e) or type(e).__name__
        return self._enabled_regions_cache

    def _regions_not_listed_in_full(self) -> Optional[List[str]]:
        """Enabled Regions whose stacks were not all listed, or ``None`` if the
        enabled Regions cannot be read."""
        enabled = self._enabled_regions()
        if enabled is None:
            return None
        listed = self._regions_scanned - set(self._regions_incomplete)
        return [region for region in enabled if region not in listed]

    def discover_idp_stacks(self, regions: Optional[List[str]] = None) -> Dict:
        """Discover all IDP stacks (active AND deleted) across regions.

        Identifies IDP stacks by their CloudFormation Description, which must
        begin with "AWS GenAI IDP Accelerator" (``is_idp_stack_summary``), never
        by their name. A live stack that is not an IDP stack is recorded too, in
        ``_live_other_stacks``, and a deleted IDP stack whose name it holds is
        left out of ``_deleted_stacks``, so the resources named after it are
        kept.

        Args:
            regions: List of regions to check. Defaults to every Region enabled
                for the account, or to ``IDP_REGIONS`` when those cannot be
                listed (and then no global resource is deleted). A list given
                here limits the scan, and the Regions it leaves out are reported
                as not checked.

        Returns:
            Dict with 'active_stacks' and 'deleted_stacks' mappings
        """
        if regions is None:
            regions = self._enabled_regions()
            if regions is None:
                console.print(
                    "  [red]Could not list the Regions enabled for the account "
                    f"({escape(self._enabled_regions_error)}); scanning "
                    f"{', '.join(IDP_REGIONS)} only, and no global resource will "
                    "be deleted.[/red]"
                )
                regions = IDP_REGIONS
        else:
            self._regions_limited = True
        self._regions_scanned.update(regions)

        console.print("[bold blue]Discovering IDP stacks across regions...[/bold blue]")

        for region in regions:
            console.print(f"  Checking {region}...")
            cfn = self._get_cfn_client(region)
            regional: Dict[str, Dict[str, Any]] = {}

            try:
                # List all stacks including deleted ones
                paginator = cfn.get_paginator("list_stacks")

                # Include all stacks - any non-DELETE_COMPLETE state means resources may exist
                # We don't filter by status here to ensure we catch ALL stacks including
                # those in transient states (DELETE_IN_PROGRESS, UPDATE_IN_PROGRESS, etc.)
                for page in paginator.paginate():
                    for stack_summary in page.get("StackSummaries", []):
                        stack_name = stack_summary.get("StackName", "")
                        stack_id = stack_summary.get("StackId", "")
                        stack_status = stack_summary.get("StackStatus", "")

                        is_idp_stack = is_idp_stack_summary(stack_summary)

                        is_live = stack_status != "DELETE_COMPLETE"
                        known = regional.get(stack_name.upper())
                        if known is None or (is_live and not known["live"]):
                            regional[stack_name.upper()] = {
                                "name": stack_name,
                                "live": is_live,
                                "idp": is_idp_stack,
                            }
                        elif not is_live and not known["live"] and is_idp_stack:
                            known["idp"] = True

                        if is_idp_stack:
                            stack_info = {
                                "id": stack_id,
                                "region": region,
                                "status": stack_status,
                            }

                            if stack_status == "DELETE_COMPLETE":
                                self._deleted_stack_instances.append(
                                    {
                                        "name": stack_name,
                                        "id": stack_id,
                                        "region": region,
                                        "deleted": stack_summary.get("DeletionTime"),
                                    }
                                )
                                # Only add to deleted if not already in active
                                # (CloudFormation can have same-named stacks with different IDs)
                                stack_name_upper = stack_name.upper()
                                already_active = any(
                                    name.upper() == stack_name_upper
                                    for name in self._active_stacks
                                )
                                if not already_active:
                                    self._deleted_stacks[stack_name] = stack_info
                            else:
                                # SAFETY: Any state that is NOT DELETE_COMPLETE means the stack
                                # (and its resources) may still exist. This includes:
                                # - Active states: CREATE_COMPLETE, UPDATE_COMPLETE, etc.
                                # - Failed states: DELETE_FAILED, CREATE_FAILED (resources may exist!)
                                # - Transient states: DELETE_IN_PROGRESS, UPDATE_IN_PROGRESS, etc.
                                # We protect ALL of these to prevent accidental resource deletion.
                                self._active_stacks[stack_name] = stack_info
                        elif stack_status != "DELETE_COMPLETE":
                            # A live stack that is not IDP's still protects its
                            # name: every name-matched sweep attributes a
                            # resource to a stack by name alone, so a deleted IDP
                            # stack whose name a live stack of another solution
                            # holds must not have "its" resources swept.
                            self._live_other_stacks[stack_name] = {
                                "id": stack_id,
                                "region": region,
                                "status": stack_status,
                            }

                # Recorded only once the whole listing has been read: a partial
                # one could lack the live stack that owns a log group.
                self._stacks_by_region[region] = regional
                self._regions_incomplete.pop(region, None)
            except Exception as e:
                logger.warning(f"Error checking region {region}: {e}")
                self._regions_incomplete[region] = str(e)
                console.print(
                    f"  [red]Could not list every stack in {region}: {escape(str(e))}. Nothing "
                    "whose ownership depends on that Region will be deleted.[/red]"
                )

        # CRITICAL SAFETY: Remove any stacks from deleted that have an active version
        # This handles the case where active stack is discovered AFTER deleted stack
        active_names_upper = {name.upper() for name in self._active_stacks} | {
            name.upper() for name in self._live_other_stacks
        }
        stacks_to_remove = [
            name for name in self._deleted_stacks if name.upper() in active_names_upper
        ]
        for name in stacks_to_remove:
            del self._deleted_stacks[name]
            console.print(
                f"  [yellow]Note: {name} has both active and deleted instances - protecting active stack[/yellow]"
            )

        self._discovery_complete = True

        console.print(
            f"  Found [green]{len(self._active_stacks)}[/green] active IDP stacks"
        )
        console.print(
            f"  Found [yellow]{len(self._deleted_stacks)}[/yellow] deleted IDP stacks"
        )
        console.print()

        return {
            "active_stacks": self._active_stacks,
            "deleted_stacks": self._deleted_stacks,
        }

    def get_stack_state(self, stack_name: str) -> Tuple[str, Optional[Dict]]:
        """Get stack state and info for a given stack name.

        Performs case-insensitive lookup since bucket names may use lowercase
        while CloudFormation stack names may use uppercase.

        Returns:
            Tuple of (state, stack_info) where state is:
            - 'ACTIVE': Stack exists and is operational
            - 'DELETED': Stack was deleted (IDP stack confirmed)
            - 'UNKNOWN': Stack not found in IDP stack discovery
        """
        if not self._discovery_complete:
            self.discover_idp_stacks()

        # Case-insensitive lookup
        stack_name_upper = stack_name.upper()

        for name, info in self._active_stacks.items():
            if name.upper() == stack_name_upper:
                return ("ACTIVE", info)

        for name, info in self._deleted_stacks.items():
            if name.upper() == stack_name_upper:
                return ("DELETED", info)

        return ("UNKNOWN", None)

    def _discovery_gap(self, stack_name: str, region: Optional[str] = None) -> str:
        """Why a DELETED verdict for ``stack_name`` must not be acted on, or ``""``.

        A Region whose ListStacks failed part-way keeps the stacks of the pages
        read before the failure, so a deleted stack can be recorded while the
        live stack of the same name, on a page never read, is not; the name then
        reads as DELETED. Every sweep that matches resources to stacks by name
        asks this before it deletes, disables or edits anything on the strength
        of a DELETED verdict. ``cleanup_lambda_enis``, which attributes by stack
        id, checks ``_regions_incomplete`` for its own Region instead.

        ``region`` is the Region of a regional resource (a log group, AppSync
        API, table or logs resource policy). Its verdict
        depends on that Region's listing, which must have been read in full,
        and on the listing of each Region the deleted stack was recorded in.
        A Region that was not scanned at all counts as not read.

        With ``region`` omitted the resource is global (a CloudFront
        distribution or response headers policy, an IAM policy, an S3 bucket
        from the account-wide listing), and any scanned Region whose listing
        failed refuses it. Unless the caller limited the Regions, so does every
        enabled Region that was not listed in full, and so does not being able
        to list the enabled Regions. ``_still_present_elsewhere`` asks every
        enabled Region for the stack by name, but it is not proof enough on its
        own: stacks are matched to resources case-insensitively (S3 bucket names
        are lower case), and a live stack whose name differs from the deleted
        one only in case does not answer to the deleted stack's name. Only a
        full listing, which discovery compares without regard to case, sees it.
        """
        if region is not None and region not in self._regions_scanned:
            return (
                f"{region} is not among the Regions checked for stacks: include it "
                "in --check-stack-regions (regions= in the SDK)"
            )
        if region is None:
            failed = set(self._regions_incomplete)
            if not failed and not self._regions_limited:
                missing = self._regions_not_listed_in_full()
                if missing is None:
                    return (
                        "the Regions enabled for the account could not be listed "
                        f"({self._enabled_regions_error}), so a live stack that "
                        "owns it may be in one that was not scanned (this needs "
                        "ec2:DescribeRegions; or name the Regions with "
                        "--check-stack-regions)"
                    )
                if missing:
                    return (
                        "the stacks in "
                        + ", ".join(missing)
                        + " were not scanned, so a live stack whose name differs "
                        "from it only in letter case may have been missed"
                    )
        else:
            wanted = stack_name.upper()
            recorded = {
                instance["region"]
                for instance in self._deleted_stack_instances
                if instance["name"].upper() == wanted
            } | {
                info["region"]
                for name, info in self._deleted_stacks.items()
                if name.upper() == wanted
            }
            failed = {region, *recorded} & set(self._regions_incomplete)
        if not failed:
            return ""
        return (
            "the stacks in "
            + ", ".join(sorted(failed))
            + " could not all be listed, so a live stack that owns it may have "
            "been missed (re-run once the listing succeeds; an access error needs "
            "cloudformation:ListStacks there)"
        )

    def _still_present_elsewhere(self, stack_name: str) -> Tuple[str, str]:
        """Whether a DELETED stack's *global* resource must still be left alone.

        Discovery covers only the Regions it was given (the CLI's
        ``--check-stack-regions``), while CloudFront distributions, response headers policies, IAM
        policies and the account's S3 bucket listing are global and carry only
        the stack *name* (a bucket's random suffix is stripped before matching). A stack deleted
        in a scanned Region and since recreated under the same name in an
        unscanned one therefore reads as DELETED, and its live resources were
        swept (#1533). So before a global resource is touched on the strength of
        a DELETED verdict, every Region enabled for the account is asked whether
        a stack of that name still exists there.

        Returns ``(verdict, reason)``. ``("", "")`` only when every enabled
        Region answers that no such stack exists. ``("present", reason)`` when
        one does: a deliberate skip. ``("unknown", reason)`` when any Region
        cannot be read: the resource is still left alone, but callers report it
        as an error, because a missing permission here would otherwise turn
        every global sweep into a silent no-op that reads as a clean account.
        """
        # Ask about the name discovery recorded, not the one parsed out of the
        # resource: S3 forces bucket names to lowercase, and get_stack_state
        # matches case-insensitively, so the parsed name may not be one
        # CloudFormation answers to.
        stack_name = next(
            (
                name
                for name in self._deleted_stacks
                if name.upper() == stack_name.upper()
            ),
            stack_name,
        )
        if stack_name in self._presence_elsewhere:
            return self._presence_elsewhere[stack_name]

        verdict, reason = "", ""
        regions = self._enabled_regions()
        if regions is None:
            regions = []
            verdict = "unknown"
            reason = (
                "could not list enabled Regions to confirm it is gone: "
                f"{self._enabled_regions_error}"
            )

        for region in regions:
            try:
                stacks = (
                    self._get_cfn_client(region)
                    .describe_stacks(StackName=stack_name)
                    .get("Stacks", [])
                )
            except Exception as e:
                if "does not exist" in str(e):
                    continue
                verdict = "unknown"
                reason = f"could not confirm it is gone in {region}: {e}"
                break
            if any(s.get("StackStatus") != "DELETE_COMPLETE" for s in stacks):
                verdict, reason = "present", f"still exists in {region}"
                break

        self._presence_elsewhere[stack_name] = (verdict, reason)
        return verdict, reason

    def extract_stack_name_from_comment(self, comment: str) -> str:
        """Extract stack name from CloudFront distribution comment."""
        if comment.startswith("Web app cloudfront distribution "):
            return comment.replace("Web app cloudfront distribution ", "")
        return ""

    def _longest_known_stack(
        self, text: str, *, proper: bool = False
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """The longest stack name of this Region that ``text`` starts with.

        Returns ``(entry of _stacks_by_region, rest of text after "<name>-")``,
        or ``(None, "")``. With ``proper`` the whole of ``text`` is not a
        candidate. Longest wins, so a live ``IDP-test``'s log group is never
        attributed to a deleted ``IDP``.
        """
        stacks = self._stacks_by_region.get(self.region, {})
        parts = text.split("-")
        for end in range(len(parts) - (1 if proper else 0), 0, -1):
            entry = stacks.get("-".join(parts[:end]).upper())
            if entry is not None:
                return entry, "-".join(parts[end:])
        return None, ""

    def _attribute_to_stack(self, entry: Dict[str, Any]) -> str:
        """The stack ``get_stack_state`` is asked about for a log group's owner.

        An IDP stack, root or nested, answers for itself. A stack that is not
        one answers through the IDP stack it is nested in, which is how the
        Feature Platform's nested stack (``<Root>-FeaturePlatformStack-<suffix>``,
        whose Description is not the solution's) is handled: once deleted, its
        log groups are its root's to sweep, and swept only if the root is
        DELETED. A live one is reported as its root's when the root is live too,
        and otherwise under its own name, which is never DELETED. Any other
        stack, such as another solution's or a standalone extension stack, owns
        its log groups and they are left alone (``""``).
        """
        if entry["idp"]:
            return entry["name"]
        parent, rest = self._longest_known_stack(entry["name"], proper=True)
        if parent is None or not _NESTED_STACK_REMAINDER.fullmatch(rest):
            return ""
        root = self._attribute_to_stack(parent)
        if not root or not entry["live"]:
            return root
        root_entry = self._stacks_by_region.get(self.region, {}).get(root.upper())
        return root if root_entry and root_entry["live"] else entry["name"]

    def extract_stack_name_from_log_group(self, log_group_name: str) -> str:
        """The stack a log group belongs to, or ``""`` when it names none of ours.

        The name is split by shape (``_split_log_group_name``) into text that
        starts with a stack name, and attributed to the longest stack name
        CloudFormation lists in this Region, live or deleted and of any solution,
        that the text starts with. The rest of the text must be what that stack's
        own log groups put after its name (``_remainder_fits``): a nested stack's
        ``<LogicalId>-<suffix>``, a generated ``<LogicalId>-<hash>``, or a fixed
        function or state machine name. So a live stack's log group cannot be
        attributed to a deleted stack whose name is a prefix of the live one's,
        and a log group whose owner is not listed (deleted more than 90 days ago,
        or never a stack) is not attributed to a shorter name that is.

        The answer is still only a name: the caller deletes nothing unless
        ``get_stack_state`` answers DELETED for it.
        """
        if not self._discovery_complete:
            self.discover_idp_stacks()
        split = _split_log_group_name(log_group_name)
        if split is None:
            return ""
        text, shape = split
        entry, rest = self._longest_known_stack(text)
        if entry is None and shape == "function" and text.startswith("GENAIIDP-"):
            # The solution prefixes some function names with GENAIIDP-; the
            # stripped name is consulted only when no listed stack's name
            # begins the whole one.
            entry, rest = self._longest_known_stack(text[len("GENAIIDP-") :])
        if entry is None or not _remainder_fits(shape, rest):
            return ""
        return self._attribute_to_stack(entry)

    def extract_stack_name_from_api_name(self, api_name: str) -> str:
        """Extract stack name from AppSync API name."""
        if api_name.endswith("-api"):
            if "-p1-api" in api_name:
                return api_name.replace("-p1-api", "")
            elif "-p2-api" in api_name:
                return api_name.replace("-p2-api", "")
            elif "-p3-api" in api_name:
                return api_name.replace("-p3-api", "")
            else:
                return api_name.replace("-api", "")
        return ""

    def extract_stack_name_from_policy_name(self, policy_name: str) -> str:
        """Extract stack name from policy name."""
        if policy_name.endswith("-security-headers-policy"):
            return policy_name.replace("-security-headers-policy", "")
        elif policy_name.endswith("-PermissionsBoundary"):
            return policy_name.replace("-PermissionsBoundary", "")
        elif "PATTERN" in policy_name:
            parts = policy_name.split("-")
            for i, part in enumerate(parts):
                if "PATTERN" in part:
                    return "-".join(parts[:i])
        return ""

    def extract_stack_name_from_bucket_name(self, bucket_name: str) -> str:
        """Extract stack name from S3 bucket name.

        IDP bucket names follow patterns like:
        - {stack-name}-inputbucket-{random}
        - {stack-name}-outputbucket-{random}
        - {stack-name}-workingbucket-{random}
        - {stack-name}-loggingbucket-{random}
        - {stack-name}-configurationbucket-{random}
        - {stack-name}-configbucket-{random}
        - {stack-name}-testsetbucket-{random}
        - {stack-name}-discoverybucket-{random}
        - {stack-name}-evaluationbaselinebucket-{random}
        - {stack-name}-reportingbucket-{random}
        - {stack-name}-mcpcontentbucket-{random}
        - {stack-name}-finetuningdatabucket-{random}
        - {stack-name}-webuibucket-{random}
        """
        bucket_suffixes = [
            "-inputbucket-",
            "-outputbucket-",
            "-workingbucket-",
            "-loggingbucket-",
            "-configurationbucket-",
            "-configbucket-",
            "-testsetbucket-",
            "-discoverybucket-",
            "-evaluationbaselinebucket-",
            "-reportingbucket-",
            "-mcpcontentbucket-",
            "-finetuningdatabucket-",
            "-webuibucket-",
        ]

        bucket_lower = bucket_name.lower()
        for suffix in bucket_suffixes:
            if suffix in bucket_lower:
                # Find the position of the suffix
                idx = bucket_lower.find(suffix)
                if idx > 0:
                    return bucket_name[:idx]
        return ""

    def extract_stack_name_from_table_name(self, table_name: str) -> str:
        """Extract stack name from DynamoDB table name.

        IDP table names follow patterns like:
        - {stack-name}-TrackingTable-{random}
        - {stack-name}-ConfigTable-{random}
        - {stack-name}-AgentTable-{random}
        - {stack-name}-MeteringTable-{random}
        - {stack-name}-{NestedLogicalId}-{random}-{Table}-{random}, a nested
          stack's retained table (:data:`_NESTED_RETAINED_TABLES`), attributed to
          the root stack
        """
        table_suffixes = [
            "-TrackingTable-",
            "-ConfigTable-",
            "-AgentTable-",
            "-MeteringTable-",
            *_NESTED_RETAINED_TABLES,
        ]

        for suffix in table_suffixes:
            if suffix in table_name:
                idx = table_name.find(suffix)
                if idx > 0:
                    head = table_name[:idx]
                    nested = _NESTED_RETAINED_TABLES.get(suffix)
                    if nested:
                        # Only the nested stack's shape: a table of such a stack
                        # deployed on its own, or of a Terraform deployment, is
                        # not a host stack's, and its name says nothing about one.
                        match = re.match(rf"^(.+)-{nested}-[A-Z0-9]+$", head)
                        return match.group(1) if match else ""
                    return head
        return ""

    def _confirm_deletion(
        self,
        resource_type: str,
        resource_id: str,
        stack_name: str,
        stack_info: Dict,
        auto_approve: bool,
        remaining_count: int = 0,
    ) -> bool:
        """Prompt user for confirmation before deleting a resource.

        Args:
            resource_type: Type of resource (e.g., "CloudFront distribution")
            resource_id: Resource identifier
            stack_name: Name of the associated stack
            stack_info: Stack information dict with id, region, status
            auto_approve: If True, skip confirmation and return True
            remaining_count: Number of remaining resources of this type after this one

        Returns:
            True if user confirms deletion, False otherwise
        """
        if auto_approve:
            return True

        # Check if user already said "yes to all" or "no to all" for this type
        if self._yes_to_all.get(resource_type):
            console.print(
                f"  [green]Auto-approving[/green] {resource_id} (yes to all {resource_type})"
            )
            return True
        if self._no_to_all.get(resource_type):
            console.print(
                f"  [yellow]Auto-skipping[/yellow] {resource_id} (no to all {resource_type})"
            )
            return False

        console.print()
        console.print(f"[bold yellow]Delete orphaned {resource_type}?[/bold yellow]")
        console.print(f"  Resource: [cyan]{resource_id}[/cyan] (exists in AWS)")
        console.print(f"  Originally from stack: {stack_name}")
        console.print(
            "  Stack status: [red]DELETE_COMPLETE[/red] (stack no longer exists)"
        )
        console.print(f"  Stack was in region: {stack_info['region']}")
        console.print()

        # Format the remaining count message
        if remaining_count > 0:
            remaining_msg = f"a=yes to all {remaining_count} remaining {resource_type}s, s=skip all {remaining_count} remaining"
        else:
            remaining_msg = f"a=yes to all {resource_type}s, s=skip all"
        console.print(f"  [dim]Options: y=yes, n=no, {remaining_msg}[/dim]")

        while True:
            response = (
                click.prompt(
                    "Delete? [y/n/a/s]",
                    type=str,
                    default="n",
                    show_default=False,
                )
                .lower()
                .strip()
            )

            if response in ("y", "yes"):
                return True
            elif response in ("n", "no"):
                return False
            elif response in ("a", "all", "yes to all"):
                self._yes_to_all[resource_type] = True
                if remaining_count > 0:
                    console.print(
                        f"  [green]Will auto-approve all {remaining_count} remaining {resource_type}s[/green]"
                    )
                else:
                    console.print(
                        f"  [green]Will auto-approve all remaining {resource_type}s[/green]"
                    )
                return True
            elif response in ("s", "skip", "skip all", "no to all"):
                self._no_to_all[resource_type] = True
                if remaining_count > 0:
                    console.print(
                        f"  [yellow]Will skip all {remaining_count} remaining {resource_type}s[/yellow]"
                    )
                else:
                    console.print(
                        f"  [yellow]Will skip all remaining {resource_type}s[/yellow]"
                    )
                return False
            else:
                console.print(
                    "  [red]Invalid option. Enter y, n, a (yes to all), or s (skip all)[/red]"
                )

    def _delete_resources_concurrently(
        self,
        resource_type: str,
        resources: List[Tuple],
        delete_fn,
        dry_run: bool = False,
        auto_approve: bool = False,
    ) -> Dict:
        """Generic concurrent deletion for any resource type.

        Args:
            resource_type: Type name for display (e.g., "S3 Bucket")
            resources: List of tuples (resource_id, stack_name, stack_info)
            delete_fn: Function that takes (resource_id, stack_name) and returns (success, message)
            dry_run: If True, only report what would be deleted
            auto_approve: If True, skip confirmation prompts

        Returns:
            Dict with 'deleted', 'skipped', 'errors' lists
        """
        results = {"deleted": [], "skipped": [], "errors": []}

        if not resources:
            return results

        total = len(resources)
        resources_to_delete_concurrently = []

        for idx, (resource_id, stack_name, stack_info) in enumerate(resources):
            remaining = total - idx - 1

            if dry_run:
                results["deleted"].append(
                    f"{resource_id} (stack: {stack_name}) [DRY RUN]"
                )
            elif self._yes_to_all.get(resource_type) or auto_approve:
                # Queue for concurrent deletion
                resources_to_delete_concurrently.append((resource_id, stack_name))
            elif self._confirm_deletion(
                resource_type,
                resource_id,
                stack_name,
                stack_info,
                auto_approve,
                remaining_count=remaining,
            ):
                if self._yes_to_all.get(resource_type):
                    # User just selected "yes to all" - queue this and remaining
                    resources_to_delete_concurrently.append((resource_id, stack_name))
                    for future_res in resources[idx + 1 :]:
                        resources_to_delete_concurrently.append(
                            (future_res[0], future_res[1])
                        )
                    break
                else:
                    # Single resource deletion
                    success, message = delete_fn(resource_id, stack_name)
                    if success:
                        results["deleted"].append(message)
                    else:
                        results["errors"].append(message)
            else:
                if self._no_to_all.get(resource_type):
                    # User selected "skip all" - skip remaining
                    for future_res in resources[idx:]:
                        results["skipped"].append(
                            f"{future_res[0]} (stack: {future_res[1]} - user declined)"
                        )
                    break
                results["skipped"].append(
                    f"{resource_id} (stack: {stack_name} - user declined)"
                )

        # Concurrent deletion if resources were queued
        if resources_to_delete_concurrently:
            count = len(resources_to_delete_concurrently)
            console.print(
                f"\n[bold blue]Deleting {count} {resource_type}s concurrently...[/bold blue]"
            )
            max_workers = min(self._max_workers, count)

            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(
                    f"Deleting {resource_type}s (0/{count})", total=count
                )

                completed = 0
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    futures = {
                        executor.submit(delete_fn, res_id, s_name): (res_id, s_name)
                        for res_id, s_name in resources_to_delete_concurrently
                    }

                    for future in as_completed(futures):
                        success, message = future.result()
                        completed += 1
                        progress.update(
                            task,
                            description=f"Deleting {resource_type}s ({completed}/{count})",
                        )

                        if success:
                            results["deleted"].append(message)
                        else:
                            results["errors"].append(message)

        return results

    def cleanup_cloudfront_distributions(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up CloudFront distributions from deleted IDP stacks."""
        results = {"deleted": [], "disabled": [], "skipped": [], "errors": []}

        try:
            response = self.cloudfront.list_distributions()
            items = response.get("DistributionList", {}).get("Items", [])

            for distribution in items:
                comment = distribution.get("Comment", "")
                if not comment.startswith("Web app cloudfront distribution "):
                    continue

                distribution_id = distribution["Id"]
                stack_name = self.extract_stack_name_from_comment(comment)

                if not stack_name:
                    continue

                state, stack_info = self.get_stack_state(stack_name)

                if state == "DELETED":
                    gap = self._discovery_gap(stack_name)
                    if gap:
                        results["errors"].append(
                            f"Not deleted {distribution_id} (stack: {stack_name}): {gap}"
                        )
                        continue
                    verdict, reason = self._still_present_elsewhere(stack_name)
                    if verdict == "present":
                        results["skipped"].append(
                            f"{distribution_id} (stack: {stack_name} - {reason})"
                        )
                        continue
                    if verdict == "unknown":
                        results["errors"].append(
                            f"Not deleted {distribution_id} (stack: {stack_name}): {reason}"
                        )
                        continue

                if state == "ACTIVE":
                    results["skipped"].append(
                        f"{distribution_id} (stack: {stack_name} - active)"
                    )
                elif state == "UNKNOWN":
                    results["skipped"].append(
                        f"{distribution_id} (stack: {stack_name} - not verified IDP)"
                    )
                elif state == "DELETED":
                    # Resource belongs to deleted IDP stack - safe to clean up
                    is_disabled = not distribution.get("Enabled", True)
                    is_deployed = distribution.get("Status") == "Deployed"

                    if is_disabled and is_deployed:
                        # Previously disabled, now delete
                        if dry_run:
                            results["deleted"].append(
                                f"{distribution_id} (stack: {stack_name}) [DRY RUN]"
                            )
                        elif self._confirm_deletion(
                            "CloudFront distribution",
                            distribution_id,
                            stack_name,
                            stack_info,
                            auto_approve,
                        ):
                            try:
                                config_response = self.cloudfront.get_distribution(
                                    Id=distribution_id
                                )
                                etag = config_response["ETag"]
                                self.cloudfront.delete_distribution(
                                    Id=distribution_id, IfMatch=etag
                                )
                                results["deleted"].append(
                                    f"{distribution_id} (stack: {stack_name})"
                                )
                            except Exception as e:
                                results["errors"].append(
                                    f"Failed to delete {distribution_id}: {e}"
                                )
                        else:
                            results["skipped"].append(
                                f"{distribution_id} (stack: {stack_name} - user declined)"
                            )
                    else:
                        # Enabled - disable first (CloudFront requirement)
                        if dry_run:
                            results["disabled"].append(
                                f"{distribution_id} (stack: {stack_name}) [DRY RUN]"
                            )
                        elif self._confirm_deletion(
                            "CloudFront distribution (disable)",
                            distribution_id,
                            stack_name,
                            stack_info,
                            auto_approve,
                        ):
                            try:
                                config_response = self.cloudfront.get_distribution(
                                    Id=distribution_id
                                )
                                etag = config_response["ETag"]
                                config = config_response["Distribution"][
                                    "DistributionConfig"
                                ]
                                config["Enabled"] = False
                                self.cloudfront.update_distribution(
                                    Id=distribution_id,
                                    DistributionConfig=config,
                                    IfMatch=etag,
                                )
                                results["disabled"].append(
                                    f"{distribution_id} (stack: {stack_name})"
                                )
                            except Exception as e:
                                results["errors"].append(
                                    f"Failed to disable {distribution_id}: {e}"
                                )
                        else:
                            results["skipped"].append(
                                f"{distribution_id} (stack: {stack_name} - user declined)"
                            )

        except Exception as e:
            results["errors"].append(f"Failed to list CloudFront distributions: {e}")

        return results

    def cleanup_log_groups(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up log groups from deleted IDP stacks.

        Every log group of the Region is attributed with
        ``extract_stack_name_from_log_group``, which covers each naming shape the
        root, nested and Feature Platform stacks use, and deleted only when
        ``get_stack_state`` answers DELETED for the stack it names.
        """
        results = {"deleted": [], "skipped": [], "errors": []}

        if not self._discovery_complete:
            self.discover_idp_stacks()
        if self.region not in self._stacks_by_region:
            # Without the Region's stack listing no log group can be attributed,
            # and an empty result would read as a Region with nothing to clean.
            if self.region in self._regions_scanned:
                reason = (
                    "its CloudFormation stacks could not be listed (see the "
                    "warning above; re-run once the listing succeeds)"
                )
            else:
                reason = (
                    "it is not among the Regions checked for stacks: include it "
                    "in --check-stack-regions (regions= in the SDK)"
                )
            results["errors"].append(
                f"No log group in {self.region} was examined: {reason}"
            )
            return results

        try:
            paginator = self.logs.get_paginator("describe_log_groups")
            for page in paginator.paginate():
                for log_group in page.get("logGroups", []):
                    log_group_name = log_group.get("logGroupName", "")

                    stack_name = self.extract_stack_name_from_log_group(log_group_name)
                    if not stack_name:
                        # A nested pattern stack's or Glue crawler's group whose
                        # stack CloudFormation no longer lists (about 90 days
                        # after its deletion) is reported, so that a group the
                        # sweep cannot attribute is not mistaken for none.
                        if _looks_like_unlisted_idp_group(log_group_name):
                            results["skipped"].append(
                                f"{log_group_name} (no stack CloudFormation "
                                "still lists - left alone)"
                            )
                        continue

                    state, stack_info = self.get_stack_state(stack_name)

                    if state == "ACTIVE":
                        results["skipped"].append(
                            f"{log_group_name} (stack: {stack_name} - active)"
                        )
                    elif state == "UNKNOWN":
                        results["skipped"].append(
                            f"{log_group_name} (stack: {stack_name} - not verified IDP)"
                        )
                    elif state == "DELETED" and (
                        gap := self._discovery_gap(stack_name, self.region)
                    ):
                        results["errors"].append(
                            f"Not deleted {log_group_name} (stack: {stack_name}): {gap}"
                        )
                    elif state == "DELETED":
                        if dry_run:
                            results["deleted"].append(
                                f"{log_group_name} (stack: {stack_name}) [DRY RUN]"
                            )
                        elif self._confirm_deletion(
                            "CloudWatch Log Group",
                            log_group_name,
                            stack_name,
                            stack_info,
                            auto_approve,
                        ):
                            try:
                                self.logs.delete_log_group(logGroupName=log_group_name)
                                results["deleted"].append(
                                    f"{log_group_name} (stack: {stack_name})"
                                )
                            except Exception as e:
                                results["errors"].append(
                                    f"Failed to delete {log_group_name}: {e}"
                                )
                        else:
                            results["skipped"].append(
                                f"{log_group_name} (stack: {stack_name} - user declined)"
                            )

        except Exception as e:
            results["errors"].append(f"Failed to list log groups: {e}")

        return results

    def cleanup_appsync_apis(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up AppSync APIs from deleted IDP stacks."""
        results = {"deleted": [], "skipped": [], "errors": []}

        try:
            response = self.appsync.list_graphql_apis()

            for api in response.get("graphqlApis", []):
                api_name = api.get("name", "")
                api_id = api.get("apiId")

                # Check for IDP API patterns
                is_idp_api = (
                    api_name.endswith("-api")
                    and api_name.startswith("IDP-")
                    and (
                        "-p1-api" in api_name
                        or "-p2-api" in api_name
                        or "-p3-api" in api_name
                        or api_name.endswith("-api")
                    )
                )

                if not is_idp_api or not api_id:
                    continue

                stack_name = self.extract_stack_name_from_api_name(api_name)
                if not stack_name:
                    continue

                state, stack_info = self.get_stack_state(stack_name)

                if state == "ACTIVE":
                    results["skipped"].append(
                        f"{api_name} (stack: {stack_name} - active)"
                    )
                elif state == "UNKNOWN":
                    results["skipped"].append(
                        f"{api_name} (stack: {stack_name} - not verified IDP)"
                    )
                elif state == "DELETED" and (
                    gap := self._discovery_gap(stack_name, self.region)
                ):
                    results["errors"].append(
                        f"Not deleted {api_name} ({api_id}) (stack: {stack_name}): {gap}"
                    )
                elif state == "DELETED":
                    if dry_run:
                        results["deleted"].append(
                            f"{api_name} ({api_id}) (stack: {stack_name}) [DRY RUN]"
                        )
                    elif self._confirm_deletion(
                        "AppSync API",
                        f"{api_name} ({api_id})",
                        stack_name,
                        stack_info,
                        auto_approve,
                    ):
                        try:
                            self.appsync.delete_graphql_api(apiId=api_id)
                            results["deleted"].append(
                                f"{api_name} ({api_id}) (stack: {stack_name})"
                            )

                            # Also clean up associated log group
                            log_group_name = f"/aws/appsync/apis/{api_id}"
                            try:
                                self.logs.delete_log_group(logGroupName=log_group_name)
                            except Exception:
                                pass
                        except Exception as e:
                            results["errors"].append(
                                f"Failed to delete AppSync API {api_name}: {e}"
                            )
                    else:
                        results["skipped"].append(
                            f"{api_name} (stack: {stack_name} - user declined)"
                        )

        except Exception as e:
            results["errors"].append(f"Failed to list AppSync APIs: {e}")

        return results

    def cleanup_cloudfront_policies(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up CloudFront Response Headers Policies from deleted IDP stacks.

        NOTE: Policies can only be deleted after their associated CloudFront
        distributions are fully deleted (not just disabled). Run this cleanup
        after distributions have been deleted, which may take 15-20 minutes
        after disabling.
        """
        results = {"deleted": [], "skipped": [], "errors": []}

        try:
            response = self.cloudfront.list_response_headers_policies()

            for policy in response.get("ResponseHeadersPolicyList", {}).get(
                "Items", []
            ):
                if policy["Type"] != "custom":
                    continue

                policy_config = policy["ResponseHeadersPolicy"][
                    "ResponseHeadersPolicyConfig"
                ]
                policy_name = policy_config["Name"]
                policy_id = policy["ResponseHeadersPolicy"]["Id"]

                # Check for IDP policy pattern
                if not policy_name.endswith(
                    "-security-headers-policy"
                ) or not policy_name.startswith("IDP-"):
                    continue

                stack_name = self.extract_stack_name_from_policy_name(policy_name)
                if not stack_name:
                    continue

                state, stack_info = self.get_stack_state(stack_name)

                if state == "DELETED":
                    gap = self._discovery_gap(stack_name)
                    if gap:
                        results["errors"].append(
                            f"Not deleted {policy_name} (stack: {stack_name}): {gap}"
                        )
                        continue
                    verdict, reason = self._still_present_elsewhere(stack_name)
                    if verdict == "present":
                        results["skipped"].append(
                            f"{policy_name} (stack: {stack_name} - {reason})"
                        )
                        continue
                    if verdict == "unknown":
                        results["errors"].append(
                            f"Not deleted {policy_name} (stack: {stack_name}): {reason}"
                        )
                        continue

                if state == "ACTIVE":
                    results["skipped"].append(
                        f"{policy_name} (stack: {stack_name} - active)"
                    )
                elif state == "UNKNOWN":
                    results["skipped"].append(
                        f"{policy_name} (stack: {stack_name} - not verified IDP)"
                    )
                elif state == "DELETED":
                    if dry_run:
                        results["deleted"].append(
                            f"{policy_name} (stack: {stack_name}) [DRY RUN]"
                        )
                    elif self._confirm_deletion(
                        "CloudFront Response Headers Policy",
                        policy_name,
                        stack_name,
                        stack_info,
                        auto_approve,
                    ):
                        try:
                            # Get the ETag first (required for delete)
                            policy_response = (
                                self.cloudfront.get_response_headers_policy(
                                    Id=policy_id
                                )
                            )
                            etag = policy_response.get("ETag")

                            # Delete with ETag
                            self.cloudfront.delete_response_headers_policy(
                                Id=policy_id, IfMatch=etag
                            )
                            results["deleted"].append(
                                f"{policy_name} (stack: {stack_name})"
                            )
                        except self.cloudfront.exceptions.ResponseHeadersPolicyInUse:
                            results["skipped"].append(
                                f"{policy_name} (stack: {stack_name} - still in use by distribution, re-run after distributions are deleted)"
                            )
                        except Exception as e:
                            results["errors"].append(
                                f"Failed to delete policy {policy_name}: {e}"
                            )
                    else:
                        results["skipped"].append(
                            f"{policy_name} (stack: {stack_name} - user declined)"
                        )

        except Exception as e:
            results["errors"].append(f"Failed to list CloudFront policies: {e}")

        return results

    def cleanup_iam_policies(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up IAM policies from deleted IDP stacks."""
        results = {"deleted": [], "skipped": [], "errors": []}

        try:
            paginator = self.iam.get_paginator("list_policies")
            for page in paginator.paginate(Scope="Local"):
                for policy in page.get("Policies", []):
                    policy_name = policy.get("PolicyName", "")
                    policy_arn = policy.get("Arn")

                    # Check for IDP policy patterns - must have IDP prefix
                    is_idp_policy = (
                        policy_name.startswith("IDP-")
                        and "PATTERN" in policy_name
                        and (
                            "STACK" in policy_name
                            or "LambdaECRAccessPolicy" in policy_name
                        )
                    ) or (
                        policy_name.startswith("IDP-")
                        and policy_name.endswith("-PermissionsBoundary")
                    )

                    if not is_idp_policy or not policy_arn:
                        continue

                    stack_name = self.extract_stack_name_from_policy_name(policy_name)
                    if not stack_name:
                        continue

                    state, stack_info = self.get_stack_state(stack_name)

                    if state == "DELETED":
                        gap = self._discovery_gap(stack_name)
                        if gap:
                            results["errors"].append(
                                f"Not deleted {policy_name} (stack: {stack_name}): {gap}"
                            )
                            continue
                        verdict, reason = self._still_present_elsewhere(stack_name)
                        if verdict == "present":
                            results["skipped"].append(
                                f"{policy_name} (stack: {stack_name} - {reason})"
                            )
                            continue
                        if verdict == "unknown":
                            results["errors"].append(
                                f"Not deleted {policy_name} (stack: {stack_name}): {reason}"
                            )
                            continue

                    if state == "ACTIVE":
                        results["skipped"].append(
                            f"{policy_name} (stack: {stack_name} - active)"
                        )
                    elif state == "UNKNOWN":
                        results["skipped"].append(
                            f"{policy_name} (stack: {stack_name} - not verified IDP)"
                        )
                    elif state == "DELETED":
                        if dry_run:
                            results["deleted"].append(
                                f"{policy_name} (stack: {stack_name}) [DRY RUN]"
                            )
                        elif self._confirm_deletion(
                            "IAM Policy",
                            policy_name,
                            stack_name,
                            stack_info,
                            auto_approve,
                        ):
                            try:
                                self.iam.delete_policy(PolicyArn=policy_arn)
                                results["deleted"].append(
                                    f"{policy_name} (stack: {stack_name})"
                                )
                            except Exception as e:
                                results["errors"].append(
                                    f"Failed to delete policy {policy_name}: {e}"
                                )
                        else:
                            results["skipped"].append(
                                f"{policy_name} (stack: {stack_name} - user declined)"
                            )

        except Exception as e:
            results["errors"].append(f"Failed to list IAM policies: {e}")

        return results

    def _logs_policy_entry_owner(self, arn: Any) -> str:
        """The stack a logs resource policy's ``Resource`` entry belongs to, or ``""``.

        Only a log group ARN of this Region and account, naming one log group
        (no wildcard), is attributed, and by the same rule as the log group
        sweep (``extract_stack_name_from_log_group``): the longest name of a
        stack CloudFormation lists in the Region, followed by what that stack's
        own log groups put after its name. Anything else is never removed.
        """
        if not isinstance(arn, str):
            return ""
        match = _LOG_GROUP_ARN.fullmatch(arn)
        if match is None:
            return ""
        if match["region"] != self.region or match["account"] != self.account_id:
            return ""
        name = match["name"]
        if "*" in name or "?" in name:
            return ""
        return self.extract_stack_name_from_log_group(name)

    def cleanup_logs_resource_policies(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Remove the entries of deleted IDP stacks from the log delivery policy.

        CloudWatch Logs adds each Step Functions log group a stack configures to
        the ``AWSLogDeliveryWrite20150319`` resource policy of the Region, and
        nothing takes it out when the stack is deleted. The policy holds at most
        5,120 characters, so once it is full log delivery cannot be configured
        for a new stack. Each ``Resource`` entry is attributed with
        ``_logs_policy_entry_owner`` and removed only when ``get_stack_state``
        answers DELETED and ``_discovery_gap`` finds nothing missing from the
        Region's listing. A statement left with no entry is removed, and a
        policy left with no statement is deleted.
        """
        results = {"updated": [], "deleted": [], "skipped": [], "errors": []}

        if not self._discovery_complete:
            self.discover_idp_stacks()
        if self.region not in self._stacks_by_region:
            if self.region in self._regions_scanned:
                reason = (
                    "its CloudFormation stacks could not be listed (see the "
                    "warning above; re-run once the listing succeeds)"
                )
            else:
                reason = (
                    "it is not among the Regions checked for stacks: include it "
                    "in --check-stack-regions (regions= in the SDK)"
                )
            results["errors"].append(
                f"No {LOGS_DELIVERY_POLICY} entry in {self.region} was examined: "
                f"{reason}"
            )
            return results

        try:
            response = self.logs.describe_resource_policies()

            for policy in response.get("resourcePolicies", []):
                policy_name = policy.get("policyName", "")
                if policy_name != LOGS_DELIVERY_POLICY:
                    continue
                try:
                    policy_doc = json.loads(policy.get("policyDocument", "{}"))
                    statements = policy_doc.get("Statement", [])
                    if isinstance(statements, dict):
                        statements = [statements]

                    new_statements = []
                    removed: List[str] = []
                    for stmt in statements:
                        resource = (
                            stmt.get("Resource") if isinstance(stmt, dict) else None
                        )
                        entries = (
                            [resource]
                            if isinstance(resource, str)
                            else resource
                            if isinstance(resource, list)
                            else None
                        )
                        if not entries:
                            new_statements.append(stmt)
                            continue
                        kept = []
                        for entry in entries:
                            stack_name = self._logs_policy_entry_owner(entry)
                            state = (
                                self.get_stack_state(stack_name)[0]
                                if stack_name
                                else "UNKNOWN"
                            )
                            if state != "DELETED":
                                kept.append(entry)
                                continue
                            gap = self._discovery_gap(stack_name, self.region)
                            if gap:
                                results["errors"].append(
                                    f"Not removed the {policy_name} entry for "
                                    f"{entry} (stack: {stack_name}): {gap}"
                                )
                                kept.append(entry)
                                continue
                            removed.append(f"{entry} (stack: {stack_name})")
                        if not kept:
                            continue
                        if len(kept) < len(entries):
                            stmt = {**stmt, "Resource": kept}
                        new_statements.append(stmt)

                    if not removed:
                        continue
                    count = len(removed)
                    if dry_run:
                        target = results["deleted" if not new_statements else "updated"]
                        target.append(
                            f"{policy_name} ({count} entries: {', '.join(removed)}) "
                            "[DRY RUN]"
                        )
                    elif auto_approve or click.confirm(
                        f"Remove {count} entries of deleted IDP stacks from "
                        f"{policy_name}: {', '.join(removed)}?",
                        default=False,
                    ):
                        if new_statements:
                            policy_doc["Statement"] = new_statements
                            self.logs.put_resource_policy(
                                policyName=policy_name,
                                policyDocument=json.dumps(policy_doc),
                            )
                            results["updated"].append(
                                f"{policy_name} ({count} entries removed: "
                                f"{', '.join(removed)})"
                            )
                        else:
                            self.logs.delete_resource_policy(policyName=policy_name)
                            results["deleted"].append(
                                f"{policy_name} (its {count} entries all belonged "
                                f"to deleted IDP stacks: {', '.join(removed)})"
                            )
                    else:
                        results["skipped"].append(
                            f"{policy_name} ({count} entries of deleted IDP stacks - "
                            "user declined)"
                        )

                except Exception as e:
                    results["errors"].append(f"Failed to update {policy_name}: {e}")

        except Exception as e:
            results["errors"].append(f"Failed to list resource policies: {e}")

        return results

    def cleanup_s3_buckets(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up S3 buckets from deleted IDP stacks."""
        results = {"deleted": [], "skipped": [], "errors": []}

        def delete_bucket(bucket_name: str, stack_name: str) -> Tuple[bool, str]:
            """Delete a single S3 bucket."""
            try:
                self._empty_s3_bucket(bucket_name)
                self.s3.delete_bucket(Bucket=bucket_name)
                return (True, f"{bucket_name} (stack: {stack_name})")
            except Exception as e:
                return (False, f"Failed to delete bucket {bucket_name}: {e}")

        try:
            response = self.s3.list_buckets()

            # Collect buckets eligible for deletion
            deletable_buckets = []
            for bucket in response.get("Buckets", []):
                bucket_name = bucket.get("Name", "")

                stack_name = self.extract_stack_name_from_bucket_name(bucket_name)
                if not stack_name:
                    continue

                state, stack_info = self.get_stack_state(stack_name)

                if state == "DELETED":
                    gap = self._discovery_gap(stack_name)
                    if gap:
                        results["errors"].append(
                            f"Not deleted {bucket_name} (stack: {stack_name}): {gap}"
                        )
                        continue
                    # list_buckets is account-wide, so this sweep sees the buckets
                    # of a same-named stack in every Region.
                    verdict, reason = self._still_present_elsewhere(stack_name)
                    if verdict == "present":
                        results["skipped"].append(
                            f"{bucket_name} (stack: {stack_name} - {reason})"
                        )
                        continue
                    if verdict == "unknown":
                        results["errors"].append(
                            f"Not deleted {bucket_name} (stack: {stack_name}): {reason}"
                        )
                        continue

                if state == "UNKNOWN":
                    continue
                elif state == "ACTIVE":
                    results["skipped"].append(
                        f"{bucket_name} (stack: {stack_name} - active)"
                    )
                elif state == "DELETED":
                    deletable_buckets.append((bucket_name, stack_name, stack_info))

            # Use generic concurrent deletion
            deletion_results = self._delete_resources_concurrently(
                "S3 Bucket",
                deletable_buckets,
                delete_bucket,
                dry_run,
                auto_approve,
            )
            results["deleted"].extend(deletion_results["deleted"])
            results["skipped"].extend(deletion_results["skipped"])
            results["errors"].extend(deletion_results["errors"])

        except Exception as e:
            results["errors"].append(f"Failed to list S3 buckets: {e}")

        return results

    def _empty_s3_bucket(self, bucket_name: str) -> None:
        """Empty an S3 bucket by deleting all objects and versions."""
        s3_resource = self.session.resource("s3")
        bucket = s3_resource.Bucket(bucket_name)

        # Delete all object versions (handles versioned buckets)
        try:
            bucket.object_versions.delete()
        except Exception:
            # If versioning not enabled, just delete objects
            try:
                bucket.objects.all().delete()
            except Exception as e:
                logger.warning(f"Error emptying bucket {bucket_name}: {e}")

    def cleanup_dynamodb_tables(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Clean up DynamoDB tables from deleted IDP stacks."""
        results = {"deleted": [], "skipped": [], "errors": []}

        def delete_table(table_name: str, stack_name: str) -> Tuple[bool, str]:
            """Delete a single DynamoDB table."""
            try:
                # Disable PITR before deletion if enabled
                try:
                    self.dynamodb.update_continuous_backups(
                        TableName=table_name,
                        PointInTimeRecoverySpecification={
                            "PointInTimeRecoveryEnabled": False
                        },
                    )
                except Exception:
                    pass  # PITR might not be enabled

                self.dynamodb.delete_table(TableName=table_name)
                return (True, f"{table_name} (stack: {stack_name})")
            except Exception as e:
                return (False, f"Failed to delete table {table_name}: {e}")

        try:
            paginator = self.dynamodb.get_paginator("list_tables")

            # Collect tables eligible for deletion
            deletable_tables = []
            for page in paginator.paginate():
                for table_name in page.get("TableNames", []):
                    stack_name = self.extract_stack_name_from_table_name(table_name)
                    if not stack_name:
                        continue

                    state, stack_info = self.get_stack_state(stack_name)

                    if state == "UNKNOWN":
                        continue
                    elif state == "ACTIVE":
                        results["skipped"].append(
                            f"{table_name} (stack: {stack_name} - active)"
                        )
                    elif state == "DELETED" and (
                        gap := self._discovery_gap(stack_name, self.region)
                    ):
                        results["errors"].append(
                            f"Not deleted {table_name} (stack: {stack_name}): {gap}"
                        )
                    elif state == "DELETED":
                        deletable_tables.append((table_name, stack_name, stack_info))

            # Use generic concurrent deletion
            deletion_results = self._delete_resources_concurrently(
                "DynamoDB Table",
                deletable_tables,
                delete_table,
                dry_run,
                auto_approve,
            )
            results["deleted"].extend(deletion_results["deleted"])
            results["skipped"].extend(deletion_results["skipped"])
            results["errors"].extend(deletion_results["errors"])

        except Exception as e:
            results["errors"].append(f"Failed to list DynamoDB tables: {e}")

        return results

    def cleanup_lambda_enis(
        self, dry_run: bool = False, auto_approve: bool = False
    ) -> Dict:
        """Delete the Lambda network interfaces deleted IDP stacks left behind.

        A stack whose functions were in a VPC (``DeployInVPC=true``) can leave
        Lambda's shared network interfaces behind when it is deleted without
        ``idp-cli delete --wait`` (from the console, or before that command
        removed them): Lambda releases an interface with the role of the function
        that created it, and that role went with the stack (#3071). The interface
        is then ``available`` and nothing removes it.

        The rule is the one ``idp-cli delete`` applies (``lambda_enis``): an
        interface is deleted only when its description names exactly a function
        one of the deleted stacks, or its nested stacks, held, read from
        CloudFormation by the stack's id (its resources, and its events for the
        functions an earlier update replaced), and only while it is
        ``available``. It is never detached and never selected by a name prefix,
        and an interface whose function still exists is left to Lambda. A Region
        is read only if it has an available Lambda interface whose function is
        gone, and stacks are read newest first until every such interface is
        attributed. One orphaned interface no deleted stack names (another
        solution's, or a stack CloudFormation no longer answers for) makes it read
        every deleted IDP stack of that Region.

        Results are ``deleted``, ``skipped`` (an attached interface named for a
        function of a stack that was read, or declined), ``errors`` (including a stack read that was
        throttled, which a re-run can complete) and ``warnings``: what could not be
        resolved (a stack whose functions could not be read, or an interface no
        deleted IDP stack CloudFormation still answers for names). Warnings do
        not make the command fail.
        """
        from idp_sdk._core import lambda_enis

        results: Dict[str, List[str]] = {
            "deleted": [],
            "skipped": [],
            "errors": [],
            "warnings": [],
        }
        if not self._discovery_complete:
            self.discover_idp_stacks()
        # Every deleted instance is read, including one whose name a live stack
        # holds again: that is the commonest way to be left with these
        # interfaces. Attribution is by the deleted stack's id, and the live
        # stack is protected by the two checks below: its interfaces are
        # attached, and a function it holds under a pinned name still exists.
        by_region: Dict[str, List[Dict]] = {}
        for instance in self._deleted_stack_instances:
            by_region.setdefault(instance["region"], []).append(instance)

        for region in sorted(by_region):
            try:
                ec2 = self.session.client("ec2", region_name=region)
                interfaces = lambda_enis.lambda_interfaces(ec2)
            except Exception as e:
                results["errors"].append(
                    f"Failed to list Lambda network interfaces in {region}: {e}"
                )
                continue
            candidates = [
                (function, eni)
                for function, eni in interfaces
                if eni.get("Status") == "available"
            ]
            attached = [
                (function, eni)
                for function, eni in interfaces
                if eni.get("Status") != "available"
            ]
            if not candidates:
                continue

            # Leave an interface whose function still exists to Lambda, which
            # releases it with that function's own role.
            lam = self.session.client(
                "lambda",
                region_name=region,
                config=Config(retries={"mode": "adaptive", "max_attempts": 10}),
            )
            gone: List[Tuple[str, Dict]] = []
            exists: Dict[str, str] = {}
            for function, eni in candidates:
                if function not in exists:
                    try:
                        lam.get_function(FunctionName=function)
                        exists[function] = "exists"
                    except Exception as e:
                        exists[function] = (
                            "gone"
                            if "ResourceNotFoundException" in str(e)
                            or "Function not found" in str(e)
                            else f"unknown: {e}"
                        )
                verdict = exists[function]
                if verdict == "gone":
                    gone.append((function, eni))
                elif verdict != "exists":
                    message = (
                        f"{eni.get('NetworkInterfaceId')} in {region} names "
                        f"{function}, which could not be checked ({verdict[9:]}), "
                        "so it was left"
                    )
                    if any(mark in verdict for mark in THROTTLING_MARKERS):
                        results["errors"].append(
                            f"{message}; re-run the command to remove it"
                        )
                    else:
                        results["warnings"].append(message)
            if not gone:
                continue
            # Attribution is by the deleted stack's id, so only this Region's
            # listing matters; a partial one is refused all the same, before the
            # stack reads, which are the calls most likely to be throttled.
            if region in self._regions_incomplete:
                results["errors"].append(
                    f"{len(gone)} available Lambda network interface(s) in {region} "
                    "whose function no longer exists were not examined: the stacks "
                    f"in {region} could not all be listed (re-run once the listing "
                    f"succeeds): {', '.join(sorted(e.get('NetworkInterfaceId') or '' for _, e in gone))}"
                )
                continue

            # Read the deleted stacks newest first, until every interface whose
            # function is gone is attributed to one of them.
            cfn = self._get_cfn_client(region)
            instances = sorted(
                by_region[region],
                key=lambda i: str(i.get("deleted") or ""),
                reverse=True,
            )
            wanted = {function for function, _ in gone} | {
                function for function, _ in attached
            }
            owner: Dict[str, Dict] = {}
            seen: set = set()
            for instance in instances:
                if not {f for f, _ in gone} - set(owner):
                    break
                functions, findings = lambda_enis.stack_functions(
                    cfn, instance["id"], seen=seen
                )
                for finding in findings:
                    # A throttled read is not something left unresolved: a re-run
                    # can attribute what it missed, so it fails the command.
                    if any(mark in finding for mark in THROTTLING_MARKERS):
                        results["errors"].append(
                            f"{instance['name']} ({region}): {finding}; re-run the "
                            "command to remove the interfaces it may have missed"
                        )
                    else:
                        results["warnings"].append(
                            f"{instance['name']} ({region}): {finding}"
                        )
                for function in functions:
                    if function in wanted and function not in owner:
                        owner[function] = instance

            deletable: List[Tuple] = []
            unattributed: List[str] = []
            for function, eni in gone:
                eni_id = eni.get("NetworkInterfaceId") or ""
                instance = owner.get(function)
                if instance is None:
                    unattributed.append(eni_id)
                    continue
                stack_info = {
                    "id": instance["id"],
                    "region": region,
                    "status": "DELETE_COMPLETE",
                }
                deletable.append((eni_id, instance["name"], stack_info))
            for function, eni in attached:
                instance = owner.get(function)
                if instance is not None:
                    results["skipped"].append(
                        f"{eni.get('NetworkInterfaceId')} (stack: {instance['name']} "
                        "- still attached: another deployment's functions on the "
                        "same subnets and security groups use it)"
                    )
            if unattributed:
                results["warnings"].append(
                    f"{len(unattributed)} available Lambda network interface(s) in "
                    f"{region} name a function that no longer exists and that no "
                    "deleted IDP stack CloudFormation still answers for held, so "
                    f"they were left: {', '.join(sorted(unattributed))}. See "
                    "'Network interfaces after a delete' in "
                    "docs/deployment-private-network.md"
                )

            def delete_eni(eni_id: str, stack_name: str, ec2=ec2) -> Tuple[bool, str]:
                try:
                    # EC2 refuses to delete an attached interface, so one that
                    # became attached since it was read is refused, not forced.
                    ec2.delete_network_interface(NetworkInterfaceId=eni_id)
                except Exception as e:
                    if "InvalidNetworkInterfaceID.NotFound" in str(e):
                        return (True, f"{eni_id} (stack: {stack_name}, already gone)")
                    return (False, f"Failed to delete network interface {eni_id}: {e}")
                return (True, f"{eni_id} (stack: {stack_name}, {region})")

            outcome = self._delete_resources_concurrently(
                "Lambda network interface",
                deletable,
                delete_eni,
                dry_run,
                auto_approve,
            )
            for key in ("deleted", "skipped", "errors"):
                results[key].extend(outcome[key])

        return results

    def _discovery_results(self) -> Dict[str, Dict[str, List[str]]]:
        """A ``stack_discovery`` result saying what discovery did not cover.

        Errors: each Region whose listing failed, and the enabled Regions when
        they could not be listed for a run that named none. Each sweep reports
        the resources it refused because of them, but a resource whose live
        stack was never read can also read as UNKNOWN and be skipped without a
        word, so the gap itself is an error too, whether or not any deleted
        stack was found: a partial scan cannot show there is nothing to clean.

        Warnings: the enabled Regions a caller-chosen Region list left out. A
        live stack there protects its global resources only through the
        exact-name check in ``_still_present_elsewhere``, so one whose name
        differs from a deleted stack's only in letter case does not.

        Empty when every scanned Region was listed in full and none was left out.
        """
        errors = [
            f"Not every CloudFormation stack in {region} could be listed "
            f"({error}), so nothing whose owner depends on that Region was "
            "deleted; re-run once the listing succeeds (an access error "
            "needs cloudformation:ListStacks in that Region)"
            for region, error in sorted(self._regions_incomplete.items())
        ]
        warnings: List[str] = []
        if not self._regions_limited and self._enabled_regions() is None:
            errors.append(
                "Could not list the Regions enabled for the account "
                f"({self._enabled_regions_error}), so only "
                f"{', '.join(sorted(self._regions_scanned))} were scanned for "
                "stacks and no global resource (CloudFront, IAM policy, S3 bucket) "
                "was deleted; grant ec2:DescribeRegions, or name the Regions with "
                "--check-stack-regions (regions= in the SDK)"
            )
        elif self._regions_limited:
            enabled = self._enabled_regions()
            if enabled is None:
                left_out = "any Region not named"
            else:
                unscanned = [r for r in enabled if r not in self._regions_scanned]
                left_out = ", ".join(unscanned)
            if left_out:
                warnings.append(
                    "Not checked: the stacks in "
                    f"{left_out} were not scanned, because the Regions were limited "
                    "with --check-stack-regions (regions= in the SDK). A global "
                    "resource (CloudFront, IAM policy, S3 bucket) is still kept "
                    "when a stack of exactly its deleted stack's name exists "
                    "there, but a live stack there whose name differs only in "
                    "letter case does not protect it. Leave the option out to "
                    "scan every enabled Region"
                )
        result: Dict[str, List[str]] = {}
        if errors:
            result["errors"] = errors
        if warnings:
            result["warnings"] = warnings
        return {"stack_discovery": result} if result else {}

    def run_cleanup(
        self,
        dry_run: bool = False,
        auto_approve: bool = False,
        regions: Optional[List[str]] = None,
    ) -> Dict:
        """Run comprehensive cleanup of all orphaned resources.

        Args:
            dry_run: If True, only report what would be cleaned up
            auto_approve: If True, skip confirmation prompts
            regions: List of regions to check for stacks (default: every
                Region enabled for the account; see ``discover_idp_stacks``)

        Returns:
            Dict with results for each resource type
        """
        console.print(
            "[bold blue]Starting IDP orphaned resource cleanup...[/bold blue]"
        )
        console.print(f"Account: {self.account_id}")
        console.print(f"Primary Region: {self.region}")
        if dry_run:
            console.print("[yellow]DRY RUN - No changes will be made[/yellow]")
        if auto_approve:
            console.print(
                "[yellow]AUTO-APPROVE - Confirmations will be skipped[/yellow]"
            )
        console.print()

        # Discover IDP stacks across specified regions
        self.discover_idp_stacks(regions=regions)

        if not self._deleted_stacks:
            if not self._deleted_stack_instances:
                discovery = self._discovery_results()
                if discovery.get("stack_discovery", {}).get("errors"):
                    console.print(
                        "[yellow]No deleted IDP stacks found in the stacks that "
                        "could be listed.[/yellow]"
                    )
                    # A partial scan cannot show there is nothing to clean: a
                    # deleted stack may be among the stacks never read. So the gap
                    # is an error (the CLI exits 1), not a warning.
                    return discovery
                if discovery:
                    # Only the caller's Region list left Regions out: nothing was
                    # found in the Regions checked, and the result says which
                    # were not.
                    console.print(
                        "[yellow]No deleted IDP stacks found in the Regions "
                        "checked.[/yellow]"
                    )
                    return discovery
                console.print(
                    "[green]No deleted IDP stacks found - nothing to clean up![/green]"
                )
                return {}
            # Every deleted stack's name is held by a live stack again. The
            # name-matched sweeps have nothing to do, but the network interface
            # sweep matches by the deleted stack's id, so it still runs.
            console.print(
                "[bold]Deleted IDP stacks whose name a live stack holds again:[/bold]"
            )
            for instance in self._deleted_stack_instances:
                console.print(f"  - {instance['name']} ({instance['region']})")
            console.print()
            return {
                **self._discovery_results(),
                "lambda_network_interfaces": self.cleanup_lambda_enis(
                    dry_run, auto_approve
                ),
            }

        console.print("[bold]Deleted IDP stacks found:[/bold]")
        for stack_name, info in self._deleted_stacks.items():
            console.print(f"  - {stack_name} ({info['region']})")
        console.print()

        results = {
            **self._discovery_results(),
            "cloudfront_distributions": self.cleanup_cloudfront_distributions(
                dry_run, auto_approve
            ),
            "log_groups": self.cleanup_log_groups(dry_run, auto_approve),
            "appsync_apis": self.cleanup_appsync_apis(dry_run, auto_approve),
            "cloudfront_policies": self.cleanup_cloudfront_policies(
                dry_run, auto_approve
            ),
            "iam_policies": self.cleanup_iam_policies(dry_run, auto_approve),
            "logs_resource_policies": self.cleanup_logs_resource_policies(
                dry_run, auto_approve
            ),
            "s3_buckets": self.cleanup_s3_buckets(dry_run, auto_approve),
            "dynamodb_tables": self.cleanup_dynamodb_tables(dry_run, auto_approve),
            "lambda_network_interfaces": self.cleanup_lambda_enis(
                dry_run, auto_approve
            ),
        }

        return results
