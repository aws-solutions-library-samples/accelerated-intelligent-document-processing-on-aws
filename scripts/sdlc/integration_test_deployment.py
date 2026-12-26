#!/usr/bin/env python3
"""
Integration Test Deployment Script

Handles code packaging, S3 upload, and pipeline monitoring for integration tests.
"""

import json
import os
import pathlib
import shlex
import subprocess
import sys
import time

import boto3
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn


def run_command(cmd, check=True):
    """Run shell command and return result"""
    print(f"Running: {cmd}")
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)  # nosec B602 nosemgrep: python.lang.security.audit.subprocess-shell-true.subprocess-shell-true - hardcoded commands, no user input
    if check and result.returncode != 0:
        print(f"Error: {result.stderr}")
        sys.exit(1)
    return result


def get_env_var(name, default=None):
    """Get environment variable with optional default"""
    value = os.environ.get(name, default)
    if value is None:
        print(f"Error: Environment variable {name} is required")
        sys.exit(1)
    return value


def create_deployment_package():
    """Create deployment zip package"""
    print("Creating deployment package...")

    # Create dist directory
    os.makedirs("./dist", exist_ok=True)

    # Remove existing zip
    if os.path.exists("./dist/code.zip"):
        os.remove("./dist/code.zip")

    # Create zip with exclusions
    excludes = [
        "*.git/*",
        "*.git/**",
        "*__pycache__/*",
        ".gitlab-ci.yml",
        "*.delete/*",
        "*.sav/*",
        "*.venv/*",
        "*.vscode/*",
        "*cdk.out/*",
        "*dist/*",
        "*.DS_Store",
        "*.pyc",
        "*.pyo",
        "*.pyd",
        "*.so",
        "**/.env",
        "*.docker/*",
        "*.aws-sam/*",
        # Live credentials the monitor persists for after_script. This package
        # is uploaded to S3 and unpacked by CodeBuild, and a GitLab runner can
        # reuse a workspace between jobs, so a file left by a PREVIOUS run
        # would otherwise be shipped. after_script removes it too; this is the
        # belt to that braces.
        f"*{AFTER_SCRIPT_CREDS_FILE}",
    ]

    exclude_args = " ".join([f'-x "{pattern}"' for pattern in excludes])
    cmd = f"zip -r ./dist/code.zip ./ {exclude_args}"

    run_command(cmd)
    print("✅ Deployment package created")


#: The pipeline variable the weekly variant-probe schedule carries. The same name
#: codebuild_deployment.py reads on the build side, where the buildspec sets it
#: from the S3 object metadata upload_to_s3 writes.
VARIANT_PROBES_VARIABLE = "IDP_RUN_PROBES"


def variant_probes_requested(environ: dict | None = None) -> bool:
    """Whether this run is the weekly variant-probe run.

    The deployment-variant probes (ZAP DAST, WAF, API Gateway GLOBAL and
    PRIVATE hosting, Jobs API, tenant isolation) each stand up their own throwaway stack beside the
    primary one. Two conditions, both required:

    * ``IDP_RUN_PROBES=true`` as a pipeline variable, which the weekly schedule
      carries and the nightly schedule does not. Keying on the schedule alone
      would put the probes on the nightly, and a probe failure would then fail
      the nightly and be read as a product regression.
    * ``CI_PIPELINE_SOURCE == "schedule"``, so the variable set anywhere else (a
      project-level CI/CD variable, the "Run pipeline" form) cannot add the
      probe stacks to a deploy somebody clicked to check a merge request. An on-demand
      probe run is "Run" on the weekly schedule, which GitLab starts as a
      scheduled pipeline, or ``make stacktest-*``.

    The resource_group that serialises deploys does not make the probes cheap:
    the burst that made them flaky is the primary and the probe stacks deploying
    at once WITHIN one run. What bounds it is codebuild_deployment.py's launch
    stagger (IDP_PROBE_LAUNCH_STAGGER_SECS), concurrency cap
    (IDP_PROBE_MAX_CONCURRENCY) and one-shot retry, which is why the probes run
    weekly rather than on every nightly.
    """
    env = os.environ if environ is None else environ
    return (
        env.get("CI_PIPELINE_SOURCE", "") == "schedule"
        and str(env.get(VARIANT_PROBES_VARIABLE, "")).strip().lower() == "true"
    )


#: The pipeline variable the nightly primary schedule carries to make the RBAC
#: matrix's `createUser[Admin]` cell a real create. The same name
#: codebuild_deployment.py passes to scripts/test_api_rbac.py.
RBAC_REAL_CREATE_VARIABLE = "IDP_RBAC_REAL_CREATE"


def rbac_real_create_requested(environ: dict | None = None) -> bool:
    """Whether this run's RBAC matrix creates a real user through `createUser`.

    The stack's `createUser` sends the new user an invitation email through
    Cognito's default email configuration, whose daily quota for the CI account is
    about a dozen emails (measured from CloudTrail over two days); one real create
    per primary-suite run spends it on any busy day and then fails every run that
    creates a user. So the real create runs once a day, on the schedule that sets
    ``IDP_RBAC_REAL_CREATE=true`` (the nightly primary), and every other run calls
    `createUser` with an argument the resolver rejects before it writes anything,
    which still checks the dispatcher's authorization of the operation.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives: a project-level variable or the "Run pipeline" form cannot turn it on
    for a button press.
    """
    env = os.environ if environ is None else environ
    return (
        env.get("CI_PIPELINE_SOURCE", "") == "schedule"
        and str(env.get(RBAC_REAL_CREATE_VARIABLE, "")).strip().lower() == "true"
    )


#: The pipeline variable a weekly region schedule carries: the region the run
#: deploys and tests in. Unset, the run is in PRIMARY_CI_REGION.
REGION_RUN_VARIABLE = "IDP_TEST_REGION"
#: The region the nightly, the probe run and every button press use.
PRIMARY_CI_REGION = "us-east-1"
#: The regions other than PRIMARY_CI_REGION that hold the CI infrastructure a run
#: needs: the source bucket, the `genaiic-sdlc-codepipeline` stack and its test
#: VPC. A region is added here only once those exist in it; codebuild_deployment.py
#: holds the same set as CI_INFRA_REGIONS, and test_weekly_region_runs.py keeps the
#: two in step.
REGION_RUN_REGIONS = ("eu-central-1", "ca-central-1")


def region_run_requested(environ: dict | None = None) -> str | None:
    """The region a weekly region run deploys in, or None for every other run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives: a project-level variable or the "Run pipeline" form must not move a
    deploy somebody clicked to check a merge request into another region.

    Raises ValueError for a value outside REGION_RUN_REGIONS on a schedule. A
    region with no CI infrastructure has no source bucket and no pipeline, and
    running the suite in us-east-1 instead would report a result for a region
    that was never tested.
    """
    env = os.environ if environ is None else environ
    region = str(env.get(REGION_RUN_VARIABLE, "")).strip().lower()
    if not region or env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return None
    if region not in REGION_RUN_REGIONS:
        raise ValueError(
            f"{REGION_RUN_VARIABLE}={region!r} names no region with CI "
            f"infrastructure; expected one of {', '.join(REGION_RUN_REGIONS)}"
        )
    return region


def region_env_lines(environ: dict | None = None) -> list[str]:
    """Shell `export` lines that select the run's region, for the GitLab job.

    The job's script and after_script are separate shells, so both evaluate these
    rather than one inheriting the other's exports. AWS_REGION is set as well as
    AWS_DEFAULT_REGION because the CLI and boto3 prefer it, and a runner that
    exports it would otherwise keep every call in its own region.
    """
    env = os.environ if environ is None else environ
    requested = region_run_requested(env)
    region = requested or env.get("AWS_DEFAULT_REGION") or PRIMARY_CI_REGION
    return [
        f"export AWS_DEFAULT_REGION={shlex.quote(region)}",
        f"export AWS_REGION={shlex.quote(region)}",
    ]


#: The pipeline variable that selects how the run deploys the accelerator. The
#: same name codebuild_deployment.py reads (iac_mode); the value reaches the build
#: in ci_run_options.json as ``iac``, because CodeBuild sees the zip and not the
#: GitLab job's environment.
IAC_VARIABLE = "IDP_IAC"
IAC_CLOUDFORMATION = "cloudformation"
IAC_TERRAFORM = "terraform"
IAC_MODES = (IAC_CLOUDFORMATION, IAC_TERRAFORM)


def iac_requested(environ: dict | None = None) -> str:
    """How this run deploys: ``cloudformation`` (the default) or ``terraform``.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives: a project-level variable or the "Run pipeline" form must not turn a
    deploy somebody clicked to check a merge request into a Terraform one. The
    Terraform run is a schedule of its own carrying ``IDP_IAC=terraform``.

    Raises ValueError on a schedule for a value outside IAC_MODES, and for a
    Terraform schedule that also asks for the variant probes or a region run:
    both of those deploy through CloudFormation only, and running the Terraform
    suite in their place would report a result for a run that never happened.
    """
    env = os.environ if environ is None else environ
    value = str(env.get(IAC_VARIABLE, "")).strip().lower()
    if not value or env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return IAC_CLOUDFORMATION
    if value not in IAC_MODES:
        raise ValueError(
            f"{IAC_VARIABLE}={value!r} is not a deployment mode; expected one of "
            f"{', '.join(IAC_MODES)}"
        )
    if value == IAC_TERRAFORM:
        if variant_probes_requested(env):
            raise ValueError(
                f"{IAC_VARIABLE}=terraform cannot be combined with "
                f"{VARIANT_PROBES_VARIABLE}=true: the deployment-variant probes "
                "deploy through CloudFormation only. Put them on their own schedule."
            )
        if region_run_requested(env):
            raise ValueError(
                f"{IAC_VARIABLE}=terraform cannot be combined with "
                f"{REGION_RUN_VARIABLE}: the Terraform run deploys in "
                f"{PRIMARY_CI_REGION} only."
            )
    return value


#: The weekly Terraform VPC schedule: a Terraform run (``IDP_IAC=terraform``) whose
#: primary stack is deployed into the pipeline's persistent test VPC
#: (``DeployInVPC=true`` and the test VPC's subnet, security group and execute-api
#: endpoint ids). The same name codebuild_deployment.py reads in terraform_vpc_mode.
#: Reaches the build in ci_run_options.json as ``terraform_vpc``.
TERRAFORM_VPC_VARIABLE = "IDP_TERRAFORM_VPC"


def terraform_vpc_requested(environ: dict | None = None) -> bool:
    """Whether this run is the weekly Terraform VPC run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives. Raises ValueError when the schedule does not also carry
    ``IDP_IAC=terraform``: the VPC settings are applied by the Terraform deploy
    path only, so a CloudFormation run carrying the variable would report a VPC
    result for a deployment that was not in a VPC. Raises too beside
    ``IDP_TERRAFORM_PARITY=true``, whose CloudFormation twin is not in the VPC.
    """
    env = os.environ if environ is None else environ
    if env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return False
    if str(env.get(TERRAFORM_VPC_VARIABLE, "")).strip().lower() != "true":
        return False
    if iac_requested(env) != IAC_TERRAFORM:
        raise ValueError(
            f"{TERRAFORM_VPC_VARIABLE}=true needs {IAC_VARIABLE}=terraform on the "
            "same schedule: the VPC settings are applied by the Terraform deploy only."
        )
    if str(env.get(TERRAFORM_PARITY_VARIABLE, "")).strip().lower() == "true":
        raise ValueError(
            f"{TERRAFORM_VPC_VARIABLE}=true cannot be combined with "
            f"{TERRAFORM_PARITY_VARIABLE}=true: the parity check's CloudFormation "
            "twin is deployed outside the VPC, so every VPC setting would read as a "
            "difference. Give each its own schedule."
        )
    return True


#: The weekly Terraform-migration schedule: the build runs
#: scripts/sdlc/terraform_migration_test.py instead of the primary suite (the same
#: name codebuild_deployment.py reads in terraform_migration_mode). Reaches the
#: build in ci_run_options.json as ``terraform_migration``.
TERRAFORM_MIGRATION_VARIABLE = "IDP_RUN_TERRAFORM_MIGRATION"

#: The weekly CloudFormation-upgrade schedule: the build runs
#: scripts/sdlc/cfn_upgrade_test.py instead of the primary suite, upgrading a stack
#: of the newest published release, with one of its extensions installed, to the
#: templates this build publishes (the same name codebuild_deployment.py reads in
#: cfn_upgrade_mode). Reaches the build in ci_run_options.json as ``cfn_upgrade``.
#: Declared here, ahead of the Terraform selectors, because each of them refuses it.
CFN_UPGRADE_VARIABLE = "IDP_RUN_CFN_UPGRADE"


def _cfn_upgrade_asked(env: dict) -> bool:
    return str(env.get(CFN_UPGRADE_VARIABLE, "")).strip().lower() == "true"


def terraform_migration_requested(environ: dict | None = None) -> bool:
    """Whether this run is the weekly Terraform-migration run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives. Raises ValueError when the same schedule also asks for the variant
    probes, a region run or a Terraform run: the migration run replaces the primary
    suite, so any of those would report a result for a run that never happened.
    """
    env = os.environ if environ is None else environ
    if env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return False
    if str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() != "true":
        return False
    for clash, asked in (
        (f"{VARIANT_PROBES_VARIABLE}=true", variant_probes_requested(env)),
        (REGION_RUN_VARIABLE, bool(region_run_requested(env))),
        (
            f"{IAC_VARIABLE}=terraform",
            str(env.get(IAC_VARIABLE, "")).strip().lower() == IAC_TERRAFORM,
        ),
        (f"{CFN_UPGRADE_VARIABLE}=true", _cfn_upgrade_asked(env)),
    ):
        if asked:
            raise ValueError(
                f"{TERRAFORM_MIGRATION_VARIABLE}=true cannot be combined with "
                f"{clash}: the migration run replaces the primary suite. Give each "
                "its own schedule."
            )
    return True


#: The weekly Terraform-upgrade schedule: the build runs
#: scripts/sdlc/terraform_upgrade_test.py instead of the primary suite, upgrading a
#: deployment of the newest published release's module to the module this build
#: publishes (the same name codebuild_deployment.py reads in
#: terraform_upgrade_mode). Reaches the build in ci_run_options.json as
#: ``terraform_upgrade``.
TERRAFORM_UPGRADE_VARIABLE = "IDP_RUN_TERRAFORM_UPGRADE"


def terraform_upgrade_requested(environ: dict | None = None) -> bool:
    """Whether this run is the weekly Terraform-upgrade run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives. Raises ValueError beside any other selector of what a scheduled run
    does (the probes, a region run, a Terraform run, the migration run): the
    upgrade run replaces the primary suite, so any of those would report a result
    for a run that never happened.
    """
    env = os.environ if environ is None else environ
    if env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return False
    if str(env.get(TERRAFORM_UPGRADE_VARIABLE, "")).strip().lower() != "true":
        return False
    for clash, asked in (
        (f"{VARIANT_PROBES_VARIABLE}=true", variant_probes_requested(env)),
        (REGION_RUN_VARIABLE, bool(region_run_requested(env))),
        (
            f"{IAC_VARIABLE}=terraform",
            str(env.get(IAC_VARIABLE, "")).strip().lower() == IAC_TERRAFORM,
        ),
        (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true",
            str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() == "true",
        ),
        (f"{CFN_UPGRADE_VARIABLE}=true", _cfn_upgrade_asked(env)),
    ):
        if asked:
            raise ValueError(
                f"{TERRAFORM_UPGRADE_VARIABLE}=true cannot be combined with "
                f"{clash}: the upgrade run replaces the primary suite. Give each "
                "its own schedule."
            )
    return True


#: The weekly Terraform no-CloudFormation schedule: the build runs
#: scripts/sdlc/terraform_no_cloudformation_test.py instead of the primary suite,
#: deploying the module this build publishes with every ``cloudformation:`` action
#: denied (the same name codebuild_deployment.py reads in
#: terraform_no_cloudformation_mode). Reaches the build in ci_run_options.json as
#: ``terraform_no_cloudformation``.
TERRAFORM_NO_CLOUDFORMATION_VARIABLE = "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION"


def terraform_no_cloudformation_requested(environ: dict | None = None) -> bool:
    """Whether this run is the weekly Terraform no-CloudFormation run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives. Raises ValueError beside any other selector of what a scheduled run
    does (the probes, a region run, a Terraform run, the migration run, the
    upgrade run): this run replaces the primary suite, so any of those would
    report a result for a run that never happened.
    """
    env = os.environ if environ is None else environ
    if env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return False
    if str(env.get(TERRAFORM_NO_CLOUDFORMATION_VARIABLE, "")).strip().lower() != "true":
        return False
    for clash, asked in (
        (f"{VARIANT_PROBES_VARIABLE}=true", variant_probes_requested(env)),
        (REGION_RUN_VARIABLE, bool(region_run_requested(env))),
        (
            f"{IAC_VARIABLE}=terraform",
            str(env.get(IAC_VARIABLE, "")).strip().lower() == IAC_TERRAFORM,
        ),
        (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true",
            str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() == "true",
        ),
        (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true",
            str(env.get(TERRAFORM_UPGRADE_VARIABLE, "")).strip().lower() == "true",
        ),
        (f"{CFN_UPGRADE_VARIABLE}=true", _cfn_upgrade_asked(env)),
    ):
        if asked:
            raise ValueError(
                f"{TERRAFORM_NO_CLOUDFORMATION_VARIABLE}=true cannot be combined "
                f"with {clash}: the no-CloudFormation run replaces the primary "
                "suite. Give each its own schedule."
            )
    return True


def cfn_upgrade_requested(environ: dict | None = None) -> bool:
    """Whether this run is the weekly CloudFormation-upgrade run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives. Raises ValueError beside any other selector of what a scheduled run
    does (the probes, a region run, a Terraform run and the three weekly Terraform
    runs): this run replaces the primary suite, so any of those would report a
    result for a run that never happened.
    """
    env = os.environ if environ is None else environ
    if env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return False
    if not _cfn_upgrade_asked(env):
        return False
    for clash, asked in (
        (f"{VARIANT_PROBES_VARIABLE}=true", variant_probes_requested(env)),
        (REGION_RUN_VARIABLE, bool(region_run_requested(env))),
        (
            f"{IAC_VARIABLE}=terraform",
            str(env.get(IAC_VARIABLE, "")).strip().lower() == IAC_TERRAFORM,
        ),
        (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true",
            str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() == "true",
        ),
        (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true",
            str(env.get(TERRAFORM_UPGRADE_VARIABLE, "")).strip().lower() == "true",
        ),
        (
            f"{TERRAFORM_NO_CLOUDFORMATION_VARIABLE}=true",
            str(env.get(TERRAFORM_NO_CLOUDFORMATION_VARIABLE, "")).strip().lower()
            == "true",
        ),
    ):
        if asked:
            raise ValueError(
                f"{CFN_UPGRADE_VARIABLE}=true cannot be combined with {clash}: the "
                "CloudFormation-upgrade run replaces the primary suite. Give each "
                "its own schedule."
            )
    return True


#: A Terraform schedule that also deploys a CloudFormation twin of the same
#: commit and compares the two with terraform/tools/parity.py (the same name
#: codebuild_deployment.py reads in terraform_parity_mode). Reaches the build in
#: ci_run_options.json as ``terraform_parity``.
TERRAFORM_PARITY_VARIABLE = "IDP_TERRAFORM_PARITY"


def terraform_parity_requested(environ: dict | None = None) -> bool:
    """Whether this run adds the parity check to a Terraform run.

    Honoured on a scheduled pipeline only, for the reason variant_probes_requested
    gives. Raises ValueError when the schedule is not a Terraform run
    (iac_requested): the check compares a Terraform deployment with its
    CloudFormation twin, and without the Terraform deployment the run would
    report a comparison that never happened.
    """
    env = os.environ if environ is None else environ
    if env.get("CI_PIPELINE_SOURCE", "") != "schedule":
        return False
    if str(env.get(TERRAFORM_PARITY_VARIABLE, "")).strip().lower() != "true":
        return False
    if iac_requested(env) != IAC_TERRAFORM:
        raise ValueError(
            f"{TERRAFORM_PARITY_VARIABLE}=true needs {IAC_VARIABLE}=terraform on "
            "the same schedule: the parity check compares the Terraform deployment "
            "with a CloudFormation twin."
        )
    return True


def upload_to_s3(bucket_name):
    """Upload code package to S3 and return version ID"""
    print(f"Uploading to S3 bucket: {bucket_name}")

    s3_client = boto3.client("s3")

    try:
        # Get GitLab user email to pass to CodeBuild
        gitlab_user_email = os.environ.get("GITLAB_USER_EMAIL", "")
        
        # Add metadata to pass email to CodeBuild
        metadata = {}
        if gitlab_user_email:
            metadata["gitlab-user-email"] = gitlab_user_email
            print(f"Adding GitLab user email to metadata: {gitlab_user_email}")

        # The deployment-variant probes run only on the weekly variant-probe
        # schedule; see variant_probes_requested for the rule and the reasons.
        # S3 object metadata is the channel the buildspec reads them from, the
        # same one the admin email above reaches the build on.
        if variant_probes_requested():
            metadata["idp-run-probes"] = "true"
            print(
                "Weekly variant-probe run — enabling the deployment-variant probes"
            )
        elif os.environ.get(VARIANT_PROBES_VARIABLE, "").strip().lower() == "true":
            source = os.environ.get("CI_PIPELINE_SOURCE") or "non-CI"
            print(
                f"⚠️ {VARIANT_PROBES_VARIABLE} is set, but this is a {source} "
                "pipeline: the deployment-variant probes run only on a scheduled "
                "one. Press Run on the weekly schedule, or use make stacktest-*."
            )

        response = s3_client.put_object(
            Bucket=bucket_name,
            Key="deploy/code.zip",
            Body=open("./dist/code.zip", "rb"),
            Metadata=metadata,
        )
        version_id = response.get("VersionId", "unknown")
        print(f"✅ Uploaded with version ID: {version_id}")
        return version_id
    except Exception as e:
        print(f"❌ Upload failed: {e}")
        sys.exit(1)


def find_pipeline_execution_by_version(pipeline_name, version_id, max_wait=300):
    """Find pipeline execution that corresponds to specific S3 version ID"""
    console = Console()
    console.print(f"[cyan]Finding pipeline execution for version:[/cyan] {version_id}")
    
    codepipeline = boto3.client("codepipeline")
    start_time = time.time()
    
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        
        task = progress.add_task("[yellow]Searching for pipeline execution...", total=None)
        
        while time.time() - start_time < max_wait:
            try:
                response = codepipeline.list_pipeline_executions(
                    pipelineName=pipeline_name, maxResults=10
                )
                
                for execution in response["pipelineExecutionSummaries"]:
                    execution_id = execution["pipelineExecutionId"]
                    
                    # Get execution details to check source version
                    details = codepipeline.get_pipeline_execution(
                        pipelineName=pipeline_name,
                        pipelineExecutionId=execution_id
                    )
                    
                    # Check if this execution matches our version ID
                    for artifact in details["pipelineExecution"].get("artifactRevisions", []):
                        if artifact.get("revisionId") == version_id:
                            progress.update(task, description="[green]✅ Found matching execution!")
                            console.print(f"[green]✅ Found matching execution:[/green] {execution_id}")
                            return execution_id
                
                elapsed = int(time.time() - start_time)
                progress.update(task, description=f"[yellow]Waiting for pipeline trigger ({elapsed}s)...")
                        
            except Exception as e:
                progress.update(task, description=f"[red]Error: {str(e)[:50]}...")
                console.print(f"[red]Error finding execution: {e}[/red]")
                
            time.sleep(10)
        
        progress.update(task, description="[red]❌ No matching execution found")
        console.print(f"[red]❌ Could not find pipeline execution for version {version_id}[/red]")
    return None


# CodeBuild streams every codebuild_deployment.py print to this log group.
CODEBUILD_LOG_GROUP = "/aws/codebuild/app-sdlc"

# Substrings that mark a meaningful step boundary or result. Surfacing only
# these keeps the monitor readable (the raw log is tens of thousands of lines
# of boto3/idp_sdk chatter) while still showing what the pipeline is doing.
MILESTONE_MARKERS = (
    "Step ",
    "Running tests",
    "Deploying stack",
    "Deployment completed",
    "Publishing templates",
    "Template published",
    "API Gateway Web UI hosting",
    "All tests passed",
    "Test suite failed",
    "✅",
    "❌",
    "🎉",
    "💥",
    "🧹",
    "📦",
)


def resolve_codebuild_log_stream(pipeline_name, execution_id):
    """Find the CodeBuild log stream backing this pipeline execution.

    Mirrors the after_script: the BuildAction's externalExecutionId is
    '<project>:<streamName>'. Returns the stream name, or None if the build
    hasn't started/registered yet (caller retries on later polls).
    """
    try:
        cp = boto3.client("codepipeline")
        actions = cp.list_action_executions(
            pipelineName=pipeline_name,
            filter={"pipelineExecutionId": execution_id},
        ).get("actionExecutionDetails", [])
        for a in actions:
            if a.get("actionName") != "BuildAction":
                continue
            ext = (
                a.get("output", {})
                .get("executionResult", {})
                .get("externalExecutionId", "")
            )
            if ":" in ext:
                return ext.split(":", 1)[1]
    except Exception:
        # Non-fatal: status polling continues without the log stream.
        pass
    return None


def fetch_summary_verdict(log_stream):
    """Read the build's S3 summary and return a pass/fail verdict, if available.

    The build uploads its summary to a deterministic S3 key derived from the
    CodeBuild stream id. The primary suite writes a progressive/interim summary
    there as steps complete (well before the whole suite finishes), so this
    verdict is usually available before the monitor's handoff deadline.

    Returns:
      True  — summary present and shows OVERALL: PASS.
      False — summary present and shows OVERALL: FAIL.
      None  — no summary yet / unreadable / no OVERALL line (undecided).

    This lets the handoff path fail the GitLab job on a real failure instead of
    always exiting neutral — the gap that let a failed run show as a green job.

    Limitation: at handoff the summary is usually the INTERIM one (primary suite
    done, probes may still be running). So a PASS here means "nothing has failed
    YET" — a probe that fails after handoff still only surfaces via SNS/S3, since
    the 1h role-chained creds can't watch the run to completion. This reliably
    catches primary-suite / early-deploy failures (the common case), not late
    probe failures.
    """
    if not log_stream:
        return None
    account = os.environ.get("IDP_ACCOUNT_ID", "020432867916")
    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    bucket = f"genaiic-sdlc-sourcecode-{account}-{region}"
    key = f"deploy/summaries/{log_stream}.txt"
    try:
        body = (
            boto3.client("s3")
            .get_object(Bucket=bucket, Key=key)["Body"]
            .read()
            .decode("utf-8", "replace")
        )
    except Exception:
        return None  # not uploaded yet / no access — undecided
    if "OVERALL: FAIL" in body:
        return False
    if "OVERALL: PASS" in body:
        return True
    return None


def stream_new_milestones(logs_client, log_stream, next_token, console, max_pages=20):
    """Print new milestone log lines since next_token; return updated token.

    Returns (token, saw_activity): saw_activity is True when ANY new events
    arrived (even non-milestone), so the caller can show a real "last activity"
    heartbeat and distinguish a working build from a genuinely stalled one.

    Drains up to max_pages of get_log_events per call: a single page caps at
    ~1MB/10k events, and a busy build easily produces more between 30s polls,
    so paging fully keeps the milestone stream from falling behind. The cap
    bounds a single poll's work (a fresh monitor attaching to a long build).
    """
    saw_activity = False
    try:
        for _ in range(max_pages):
            kwargs = {
                "logGroupName": CODEBUILD_LOG_GROUP,
                "logStreamName": log_stream,
                "startFromHead": True,
            }
            if next_token:
                kwargs["nextToken"] = next_token
            resp = logs_client.get_log_events(**kwargs)
            events = resp.get("events", [])
            if events:
                saw_activity = True
            for e in events:
                msg = e["message"].rstrip()
                if any(marker in msg for marker in MILESTONE_MARKERS):
                    # Trim to keep one line per milestone; the log prefix (bare
                    # timestamps) adds no value here.
                    console.print(f"  [dim]│[/dim] {msg[:160]}")
            new_token = resp.get("nextForwardToken", next_token)
            # get_log_events returns the SAME nextForwardToken at the stream
            # head — that's the "no more pages" signal; stop draining.
            if new_token == next_token:
                next_token = new_token
                break
            next_token = new_token
    except Exception:
        # Log group/stream may not exist yet, or a transient error — the
        # status poller remains the source of truth for completion.
        pass
    return next_token, saw_activity


# The GitLab runner's AWS credentials are vended by assuming idp-sdlc-GitLab
# FROM the already-assumed gitlab-runners-prod role. That is STS role chaining,
# which AWS hard-caps EACH session at 1 hour regardless of the role's
# MaxSessionDuration (confirmed empirically: STS rejects DurationSeconds>3600
# for a chained assume). The CodeBuild pipeline itself is NOT capped (its own
# service role, ~64-68 min observed, completes fine) — only the monitor's creds
# expire ~60 min in.
#
# To watch a long run to completion, the monitor REFRESHES its credentials
# before they expire: it re-assumes idp-sdlc-GitLab again (a fresh 1h session —
# role chaining allows repeated re-assumes, each capped at 1h) and rebuilds its
# boto3 clients. So MONITOR_HANDOFF_SECONDS can now exceed the 1h cap. It is set
# below the GitLab job timeout (4h30m) with headroom for before/after_script.
# If refresh ever fails (e.g. the self-assume permission is missing), the
# monitor still hands off gracefully to the S3 summary + SNS email.
MONITOR_HANDOFF_SECONDS = 6600  # 110 min
# The weekly variant-probe run joins the probes after the primary suite, so its
# final summary lands later: up to PROBE_JOIN_DEADLINE_SECONDS (150 min) after
# CodeBuild's main() starts, plus the source stage and provisioning before it.
# Handing off at 110 min would read the INTERIM summary and leave a probe failure
# to the email alone, so that run watches longer. Both stay below the GitLab job
# timeout (4h30m) with the same before/after_script headroom as the nightly.
PROBE_RUN_MONITOR_HANDOFF_SECONDS = 10500  # 175 min
PROBE_RUN_MONITOR_MAX_WAIT_SECONDS = 11700  # 195 min
# The weekly Terraform-migration run fills the CodeBuild project's 240-minute
# timeout (TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES in codebuild_deployment.py), so
# its monitor watches past that, plus the source stage and provisioning in front of
# it. Both stay below the GitLab job timeout (4h30m) with before/after_script
# headroom.
MIGRATION_RUN_MONITOR_HANDOFF_SECONDS = 15000  # 250 min
MIGRATION_RUN_MONITOR_MAX_WAIT_SECONDS = 15600  # 260 min
# The weekly Terraform-upgrade run is budgeted against the same 240-minute build
# timeout (TERRAFORM_UPGRADE_MIN_TIMEOUT_MINUTES in codebuild_deployment.py), so
# its monitor watches as long as the migration run's.
UPGRADE_RUN_MONITOR_HANDOFF_SECONDS = MIGRATION_RUN_MONITOR_HANDOFF_SECONDS
UPGRADE_RUN_MONITOR_MAX_WAIT_SECONDS = MIGRATION_RUN_MONITOR_MAX_WAIT_SECONDS
# The weekly Terraform no-CloudFormation run is shorter than either
# (TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES in codebuild_deployment.py),
# but the build that runs it has the same 240-minute timeout, and a run that is
# slow is the one worth watching to the end, so its monitor watches as long.
NO_CLOUDFORMATION_RUN_MONITOR_HANDOFF_SECONDS = MIGRATION_RUN_MONITOR_HANDOFF_SECONDS
NO_CLOUDFORMATION_RUN_MONITOR_MAX_WAIT_SECONDS = (
    MIGRATION_RUN_MONITOR_MAX_WAIT_SECONDS
)
# The weekly CloudFormation-upgrade run is budgeted against the same 240-minute
# build timeout (CFN_UPGRADE_MIN_TIMEOUT_MINUTES in codebuild_deployment.py), so its
# monitor watches as long as the migration run's.
CFN_UPGRADE_RUN_MONITOR_HANDOFF_SECONDS = MIGRATION_RUN_MONITOR_HANDOFF_SECONDS
CFN_UPGRADE_RUN_MONITOR_MAX_WAIT_SECONDS = MIGRATION_RUN_MONITOR_MAX_WAIT_SECONDS
# Re-assume this far before the ~1h chained-session expiry.
CREDENTIAL_REFRESH_SECONDS = 3000  # 50 min
GITLAB_ROLE_NAME = "idp-sdlc-GitLab"

# ⚠️ after_script's shell `aws` calls do NOT share this process's refreshed
# credentials. The runner's credential vendor mints the job's credentials BEFORE
# the job starts ("AWS Credential Vendor -- Success -- Assumed role
# .../idp-sdlc-GitLab"), and a chained assume is hard-capped at 1h, so a run
# that outlives the hour leaves after_script holding a dead session. Every
# `aws` call there discarded stderr, which made that failure indistinguishable
# from the eventual-consistency race the CodeBuild-id retry loop exists for:
# the 2026-10-11 nightly (job 30872567, 62.6 min wall clock, pipeline terminal
# at 59m) burned all 12 attempts against an expired token and posted "no logs
# were fetched" to Slack, while the three preceding nights (58.4-58.5 min)
# resolved on the first attempt. The job was 3 minutes slower, nothing else.
#
# after_script also cannot fix this itself: re-assuming the role needs valid
# credentials to call STS with, and by then it has none. So the MONITOR, which
# does hold a live session, writes each freshly-minted one here and
# after_script sources it. Written on every successful refresh INCLUDING one at
# startup, so the file is never older than CREDENTIAL_REFRESH_SECONDS and
# always has >=10 min of life left when after_script runs.
#
# ⚠️ NEVER add this path to the job's `artifacts:` — it holds live credentials,
# and this repository's pipelines are readable by everyone in the group.
AFTER_SCRIPT_CREDS_FILE = "aws_after_script_creds.env"

# Written when the monitor exits on the HANDOFF path, where the job exits 0
# without the pipeline having reached a terminal state. The job is green and
# the suite's result is unknown, and those must not look the same in Slack.
MONITOR_HANDOFF_MARKER = "monitor_handoff.txt"

#: Written at the root of the deployment zip and read by codebuild_deployment.py,
#: which has no other way to tell the nightly schedule from a button press. A
#: correctness guard, not a security control: an MR-button run executes the MR's
#: own harness, which can write or ignore this file however it likes.
CI_RUN_OPTIONS_FILE = "ci_run_options.json"


LOAD_PROBE_VARIABLE = "IDP_RUN_LOAD_PROBE"


def load_probe_request(environ: dict | None = None) -> dict:
    """The load-probe schedule's request for CodeBuild, or {} on any other run.

    Only the weekly load-probe schedule sets IDP_RUN_LOAD_PROBE=true (on the
    schedule, never as a project variable). The build then updates the long-lived
    load-probe stack to this run's template and probes it instead of running the
    primary suite (codebuild_deployment.run_load_probe). The stack, region, decider
    ARN and extra driver options come from the schedule's IDP_LOAD_PROBE_* variables.
    """
    env = os.environ if environ is None else environ
    if str(env.get(LOAD_PROBE_VARIABLE, "")).strip().lower() != "true":
        return {}
    return {
        "requested": True,
        "stack": str(env.get("IDP_LOAD_PROBE_STACK", "")).strip(),
        "region": str(env.get("IDP_LOAD_PROBE_REGION", "")).strip(),
        "decider_arn": str(env.get("IDP_LOAD_PROBE_DECIDER_ARN", "")).strip(),
        "args": str(env.get("IDP_LOAD_PROBE_ARGS", "")).strip(),
    }


def write_ci_run_options(
    path: str = CI_RUN_OPTIONS_FILE, environ: dict | None = None
) -> dict:
    """Record which GitLab pipeline source and ref started this run, for CodeBuild.

    codebuild_deployment.py updates the long-lived UX review stack in place only on
    the nightly schedule of develop, and CodeBuild sees only the zip, not the GitLab
    job's environment, so the two facts travel inside it. ``variant_probes`` says
    whether this is the weekly variant-probe run (variant_probes_requested), which
    leaves the review stack alone: that stack moves once a night, on the nightly
    run. ``iac`` says how the build deploys (iac_requested); a Terraform run
    leaves the review stack alone too. ``load_probe`` is the load-probe
    schedule's request (load_probe_request), which replaces the primary suite.
    This is a correctness guard, not a security control: an MR-button run
    executes the MR's own codebuild_deployment.py, which reads or ignores this file
    however its author wrote it. What it does prevent is the ordinary mistake, a
    button press moving the shared review stack onto an unmerged template.

    Written with pathlib rather than through run_command, so the zip stays
    create_deployment_package's first command. Best effort: a write that fails
    leaves no file, because main() removes any previous one first, and the reader
    takes no file to mean no update. Returns the options whether or not they were
    written.
    """
    env = os.environ if environ is None else environ
    options = {
        "version": 1,
        "pipeline_source": env.get("CI_PIPELINE_SOURCE", ""),
        "ref": env.get("CI_COMMIT_REF_NAME", ""),
        "pipeline_id": env.get("CI_PIPELINE_ID", ""),
        "variant_probes": variant_probes_requested(env),
        "region_run": region_run_requested(env) or "",
        "iac": iac_requested(env),
        "terraform_migration": terraform_migration_requested(env),
        "terraform_parity": terraform_parity_requested(env),
        "terraform_upgrade": terraform_upgrade_requested(env),
        "terraform_no_cloudformation": terraform_no_cloudformation_requested(env),
        "cfn_upgrade": cfn_upgrade_requested(env),
        "terraform_vpc": terraform_vpc_requested(env),
        "load_probe": load_probe_request(env),
        "rbac_real_create": rbac_real_create_requested(env),
    }
    try:
        pathlib.Path(path).write_text(
            json.dumps(options, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as e:
        print(f"⚠️ Could not write {path}, so the review stack is left as it is: {e}")
    return options


class _CredentialRefresher:
    """Keep the monitor's AWS creds alive past the 1h role-chaining cap.

    The GitLab job's creds are a chained assume of idp-sdlc-GitLab, hard-capped
    at 1h. Re-assuming the SAME role (chaining again) mints a fresh 1h session,
    so calling refresh() every <1h keeps the monitor alive for the whole run.

    build_clients() returns freshly-credentialed (codepipeline, logs) clients.
    On the first call it uses the ambient job creds; subsequent refreshes use
    the newly-vended session. If the re-assume fails (missing self-assume
    permission, expired base creds), it returns None so the caller falls back to
    the graceful S3/SNS handoff rather than crashing.

    Each successful refresh is also persisted to AFTER_SCRIPT_CREDS_FILE, which
    is the only way after_script's shell `aws` calls can outlive the job's own
    1h credentials — see the comment on that constant.
    """

    def __init__(self, region):
        self._region = region
        self._session_kwargs = {}  # empty = ambient creds
        self._role_arn = self._resolve_role_arn()

    def _resolve_role_arn(self):
        # The job identity is an assumed-role ARN:
        #   arn:aws:sts::<acct>:assumed-role/idp-sdlc-GitLab/<session>
        # Convert to the role ARN we re-assume:
        #   arn:aws:iam::<acct>:role/idp-sdlc-GitLab
        try:
            acct = boto3.client("sts").get_caller_identity()["Account"]
            return f"arn:aws:iam::{acct}:role/{GITLAB_ROLE_NAME}"
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ Could not resolve GitLab role ARN for refresh: {e}")
            return None

    def refresh(self):
        """Re-assume the role for a fresh 1h session. Returns True on success."""
        if not self._role_arn:
            return False
        try:
            # Use whatever creds we currently hold (ambient or last-refreshed).
            sts = boto3.client("sts", **self._session_kwargs)
            creds = sts.assume_role(
                RoleArn=self._role_arn,
                RoleSessionName="idp-monitor-refresh",
                # 1h is the max for a chained assume; request it explicitly.
                DurationSeconds=3600,
            )["Credentials"]
            self._session_kwargs = {
                "aws_access_key_id": creds["AccessKeyId"],
                "aws_secret_access_key": creds["SecretAccessKey"],
                "aws_session_token": creds["SessionToken"],
            }
            self._persist_for_after_script(creds)
            return True
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ Credential refresh failed ({e}); will hand off at deadline")
            return False

    @staticmethod
    def _persist_for_after_script(creds):
        """Write the fresh session where after_script's `aws` calls can source it.

        Best effort: a write failure costs the log/summary artifacts on a long
        run, which is strictly better than failing a deploy that worked.
        """
        try:
            path = pathlib.Path(AFTER_SCRIPT_CREDS_FILE)
            path.write_text(
                f"export AWS_ACCESS_KEY_ID={creds['AccessKeyId']}\n"
                f"export AWS_SECRET_ACCESS_KEY={creds['SecretAccessKey']}\n"
                f"export AWS_SESSION_TOKEN={creds['SessionToken']}\n"
            )
            # The runner workspace is shared with after_script and nothing else
            # needs to read a live credential out of it.
            path.chmod(0o600)
            return True
        except OSError as e:
            print(f"⚠️ Could not persist credentials for after_script: {e}")
            return False

    def build_clients(self):
        """Return (codepipeline, logs) clients on the current credentials."""
        cp = boto3.client("codepipeline", region_name=self._region, **self._session_kwargs)
        logs = boto3.client("logs", region_name=self._region, **self._session_kwargs)
        return cp, logs


def monitor_pipeline_execution(
    pipeline_name, execution_id, max_wait=8100, handoff_after=MONITOR_HANDOFF_SECONDS
):
    """Monitor a pipeline execution with live progress; hand off if it outlives creds.

    Returns:
      True  — pipeline reached a terminal Succeeded state.
      False — pipeline reached a terminal failure state, or polling failed hard.
      None  — still running when handoff_after elapsed: a graceful HANDOFF, not
              a failure. The caller exits neutrally and the run's real result
              surfaces via the S3 summary + SNS.

    max_wait (default 135 min) is a hard backstop below the GitLab job's ceiling;
    handoff_after (default 110 min) is the normal exit for a still-running
    pipeline. A probe run passes larger budgets for both.
    The monitor refreshes its 1h-capped creds every ~50 min (see
    _CredentialRefresher), so it can watch past the single-credential lifetime.
    """
    console = Console()
    console.print(f"[cyan]Monitoring pipeline execution:[/cyan] {execution_id}")

    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    refresher = _CredentialRefresher(region)
    # Mint a session up front, not only at the 50-min mark. The job's OWN
    # credentials are already part-used when this process starts (the vendor
    # mints them pre-job, and before_script installs the AWS CLI first), so a
    # run that finishes just over the hour would otherwise leave after_script
    # with nothing to source. On failure we keep the ambient creds and behave
    # exactly as before.
    if refresher.refresh():
        console.print(
            "[dim]🔑 Minted a session for after_script's log capture.[/dim]"
        )
    codepipeline, logs_client = refresher.build_clients()
    # Re-assume before the 1h chained-session cap; recompute clients on refresh.
    next_refresh_at = CREDENTIAL_REFRESH_SECONDS
    poll_interval = 30
    # A persistent get_pipeline_execution failure (throttling, expired creds,
    # wrong id) must NOT masquerade as a 2h hang: the old handler logged each
    # error and kept polling to the deadline. Bail after this many consecutive
    # errors so the real problem is visible in minutes, not hours.
    max_consecutive_errors = 10
    consecutive_errors = 0

    # Live milestone stream from the CodeBuild log so the monitor shows what
    # the tests are actually doing (which step, pass/fail) instead of an opaque
    # spinner. Resolving the stream may lag the execution start, so retry until
    # it appears. Track "last activity" to expose a real stall heartbeat.
    log_stream = None
    log_token = None
    wait_time_at_last_activity = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:

        task = progress.add_task("[yellow]Pipeline executing...", total=None)

        wait_time = 0
        while wait_time < max_wait:
            # Refresh creds before the ~1h chained-session cap so the monitor
            # can watch a long run to completion. On success, rebuild the
            # clients on the new session; on failure, keep the old clients and
            # let the graceful handoff take over when they expire.
            if wait_time >= next_refresh_at:
                if refresher.refresh():
                    codepipeline, logs_client = refresher.build_clients()
                    console.print(
                        f"[dim]🔑 Refreshed monitor credentials at "
                        f"{wait_time // 60}m (fresh 1h session).[/dim]"
                    )
                # Schedule the next refresh regardless; a failed refresh will
                # just retry at the next interval until the handoff/deadline.
                next_refresh_at += CREDENTIAL_REFRESH_SECONDS

            try:
                response = codepipeline.get_pipeline_execution(
                    pipelineName=pipeline_name,
                    pipelineExecutionId=execution_id
                )

                consecutive_errors = 0
                status = response["pipelineExecution"]["status"]
                elapsed_mins = wait_time // 60

                # Surface new CodeBuild milestone lines (best effort). Resolve
                # the log stream lazily once the BuildAction has started.
                if log_stream is None:
                    log_stream = resolve_codebuild_log_stream(
                        pipeline_name, execution_id
                    )
                if log_stream is not None:
                    log_token, saw_activity = stream_new_milestones(
                        logs_client, log_stream, log_token, console
                    )
                    if saw_activity:
                        wait_time_at_last_activity = wait_time

                # Terminal states: return IMMEDIATELY and log explicitly so a
                # detection miss can never be confused with a timeout.
                if status == "Succeeded":
                    progress.update(task, description="[green]✅ Pipeline completed successfully!")
                    console.print(
                        f"[green]✅ Pipeline reached terminal state 'Succeeded' "
                        f"after {elapsed_mins}m — monitor exiting.[/green]"
                    )
                    return True
                elif status in ["Failed", "Cancelled", "Superseded", "Stopped"]:
                    progress.update(task, description=f"[red]❌ Pipeline failed: {status}")
                    console.print(
                        f"[red]❌ Pipeline reached terminal state '{status}' "
                        f"after {elapsed_mins}m — monitor exiting.[/red]"
                    )
                    return False
                elif status == "InProgress":
                    # Graceful handoff: the pipeline is healthy but will outlive
                    # our 1h role-chained credentials. Stop before they expire
                    # (which would otherwise spew ExpiredToken errors and burn
                    # the job slot) and point at the authoritative result.
                    if wait_time >= handoff_after:
                        progress.update(
                            task, description="[cyan]↪ Handing off (still running)"
                        )
                        # Before handing off neutral, check the S3 summary: the
                        # primary suite uploads its result (INTERIM) as soon as
                        # it finishes, well within this window. If it already
                        # shows OVERALL: FAIL, FAIL the job now rather than
                        # exiting green — the gap that let a failed run pass.
                        verdict = fetch_summary_verdict(log_stream)
                        if verdict is False:
                            console.print(
                                f"[red]✗ Pipeline still running after "
                                f"{elapsed_mins}m, but the deploy summary already "
                                f"reports OVERALL: FAIL — failing the job.[/red]"
                            )
                            console.print(f"[red]  Execution: {execution_id}[/red]")
                            return False
                        console.print(
                            f"[cyan]↪ Pipeline still running after {elapsed_mins}m "
                            f"(monitor deadline reached). Handing off; the run "
                            f"continues and its result lands in S3 + SNS email.[/cyan]"
                        )
                        console.print(
                            f"[cyan]  Execution: {execution_id}[/cyan]"
                        )
                        if verdict is True:
                            console.print(
                                "[cyan]  Primary suite passed so far; probes may "
                                "still be running. Final result in S3 + SNS.[/cyan]"
                            )
                        else:
                            console.print(
                                "[cyan]  No summary yet — result will be published "
                                "to the S3 deploy summary + SNS on finish.[/cyan]"
                            )
                        return None
                    # Heartbeat: show minutes since the last log activity so a
                    # genuine stall (build hung) is visually distinct from a
                    # healthy long-running step.
                    idle_mins = (wait_time - wait_time_at_last_activity) // 60
                    idle_note = (
                        f", no log activity for {idle_mins}m" if idle_mins >= 3 else ""
                    )
                    stream_note = "" if log_stream else ", awaiting build logs"
                    progress.update(
                        task,
                        description=(
                            f"[yellow]⏳ Pipeline running "
                            f"({elapsed_mins}m elapsed{idle_note}{stream_note})..."
                        ),
                    )

            except Exception as e:
                consecutive_errors += 1
                # Expired creds are NOT a pipeline failure: if the refresh path
                # ever fails (e.g. missing sts:TagSession on the self-assume) the
                # monitor's 1h role-chained session expires while a HEALTHY run is
                # still going, and boto3 raises ExpiredTokenException every poll.
                # Treat that like the handoff: consult the authoritative S3
                # verdict, and only fail on a real OVERALL: FAIL. Otherwise exit
                # neutral so a SUCCESSFUL deploy is never painted red by our own
                # credential lifetime. (This is what turned a fully-passing run
                # into a red job before the trust-policy TagSession fix.)
                if "ExpiredToken" in type(e).__name__ or "ExpiredToken" in str(e):
                    console.print(
                        "[cyan]↪ Monitor credentials expired while the pipeline "
                        "is still running — cannot refresh. Handing off to the S3 "
                        "summary + SNS instead of failing a healthy run.[/cyan]"
                    )
                    verdict = fetch_summary_verdict(log_stream)
                    if verdict is False:
                        console.print(
                            "[red]✗ Deploy summary already reports OVERALL: FAIL "
                            "— failing the job.[/red]"
                        )
                        console.print(f"[red]  Execution: {execution_id}[/red]")
                        return False
                    console.print(
                        f"[cyan]  Execution: {execution_id} — final result in "
                        f"S3 + SNS email.[/cyan]"
                    )
                    return None
                progress.update(task, description=f"[red]Error: {str(e)[:50]}...")
                console.print(
                    f"[red]Error checking pipeline status "
                    f"({consecutive_errors}/{max_consecutive_errors}): {e}[/red]"
                )
                if consecutive_errors >= max_consecutive_errors:
                    console.print(
                        f"[red]❌ Aborting: {max_consecutive_errors} consecutive "
                        f"errors querying pipeline status (not a timeout).[/red]"
                    )
                    return False

            time.sleep(poll_interval)
            wait_time += poll_interval

        progress.update(task, description=f"[red]❌ Timeout after {max_wait//60} minutes")
        console.print(f"[red]❌ Pipeline monitoring timed out after {max_wait} seconds[/red]")
        return False


def monitor_pipeline(
    pipeline_name, version_id, max_wait=8100, handoff_after=MONITOR_HANDOFF_SECONDS
):
    """Monitor pipeline using version-based tracking"""
    # First find the execution that matches our version
    execution_id = find_pipeline_execution_by_version(pipeline_name, version_id)
    
    if not execution_id:
        return False
    
    # Write execution ID to file for GitLab CI to use
    with open("pipeline_execution_id.txt", "w") as f:
        f.write(execution_id)
    print(f"Pipeline execution ID written to file: {execution_id}")
        
    # Then monitor that specific execution
    return monitor_pipeline_execution(
        pipeline_name, execution_id, max_wait, handoff_after=handoff_after
    )


def main():
    """Main execution function.

    This run's state files are cleared before anything else. A GitLab runner can
    reuse a workspace between jobs, and each of these is read later: a stale
    pipeline_execution_id.txt makes after_script fetch and publish the PREVIOUS
    run's CodeBuild logs as if they were this one's, a stale handoff marker
    makes Slack report a verified pass as UNVERIFIED, and a stale run-options
    file would ship a previous run's pipeline source if this run's could not be
    written. Each produces a confident wrong answer, which is worse than a
    missing one.
    """
    print("Starting integration test deployment...")

    for stale in (
        MONITOR_HANDOFF_MARKER,
        "pipeline_execution_id.txt",
        CI_RUN_OPTIONS_FILE,
        # The compact Slack body; nightly_notification re-sends it on a failed post.
        "slack_summary.txt",
    ):
        pathlib.Path(stale).unlink(missing_ok=True)

    # Get configuration from environment
    account_id = get_env_var("IDP_ACCOUNT_ID", "020432867916")
    region = get_env_var("AWS_DEFAULT_REGION", "us-east-1")
    bucket_name = f"genaiic-sdlc-sourcecode-{account_id}-{region}"
    pipeline_name = get_env_var("IDP_PIPELINE_NAME", "genaiic-sdlc-deploy-pipeline")

    print(f"Account ID: {account_id}")
    print(f"Region: {region}")
    region_run = region_run_requested()
    if region_run:
        print(f"🌍 Weekly region run — deploying and testing in {region_run}")
        if region != region_run:
            # The job evaluates region_env_lines before calling this; a mismatch
            # means it did not, and the run would test the wrong region.
            print(
                f"❌ AWS_DEFAULT_REGION is {region} but {REGION_RUN_VARIABLE} asks "
                f"for {region_run}; the job must evaluate --region-env first"
            )
            sys.exit(1)
    elif os.environ.get(REGION_RUN_VARIABLE, "").strip():
        source = os.environ.get("CI_PIPELINE_SOURCE") or "non-CI"
        print(
            f"⚠️ {REGION_RUN_VARIABLE} is set, but this is a {source} pipeline: "
            f"region runs happen only on a scheduled one, so this run stays in "
            f"{region}."
        )
    try:
        iac = iac_requested()
        migration = terraform_migration_requested()
        parity = terraform_parity_requested()
        upgrade = terraform_upgrade_requested()
        no_cloudformation = terraform_no_cloudformation_requested()
        cfn_upgrade = cfn_upgrade_requested()
        vpc = terraform_vpc_requested()
    except ValueError as e:
        print(f"❌ {e}")
        sys.exit(1)
    if migration:
        print(
            "🔀 Weekly Terraform-migration run — migrating a genai-idp-terraform "
            "deployment onto the built-in module instead of the primary suite"
        )
    if upgrade:
        print(
            "⏫ Weekly Terraform-upgrade run — upgrading a deployment of the newest "
            "published release's module to this build's instead of the primary suite"
        )
    if no_cloudformation:
        print(
            "🚫 Weekly Terraform no-CloudFormation run — deploying this build's "
            "module with every cloudformation: action denied instead of the "
            "primary suite"
        )
    if cfn_upgrade:
        print(
            "⏫ Weekly CloudFormation-upgrade run — upgrading a stack of the newest "
            "published release, with an extension installed, to this build's "
            "templates instead of the primary suite"
        )
    if iac == IAC_TERRAFORM and vpc:
        print(
            "🧱 Weekly Terraform VPC run — deploying the accelerator with Terraform "
            "into the persistent test VPC"
        )
    elif iac == IAC_TERRAFORM:
        print("🧱 Nightly Terraform run — deploying the accelerator with Terraform")
    if iac == IAC_TERRAFORM:
        if parity:
            print(
                "🪞 With the parity check — a CloudFormation twin of the same commit "
                "is deployed beside it and compared with terraform/tools/parity.py"
            )
    elif os.environ.get(IAC_VARIABLE, "").strip():
        source = os.environ.get("CI_PIPELINE_SOURCE") or "non-CI"
        print(
            f"⚠️ {IAC_VARIABLE} is set, but this is a {source} pipeline: the "
            "Terraform run happens only on a scheduled one, so this run deploys "
            "with CloudFormation."
        )
    print(f"Bucket: {bucket_name}")
    print(f"Pipeline: {pipeline_name}")

    # Execute deployment steps
    write_ci_run_options()
    if (
        iac == IAC_TERRAFORM or migration or upgrade or no_cloudformation
    ) and not pathlib.Path(
        CI_RUN_OPTIONS_FILE
    ).is_file():
        # The file is the only way the choice reaches CodeBuild, which reads no
        # file as CloudFormation. Running on would deploy and report the
        # CloudFormation suite under a Terraform schedule.
        print(
            f"❌ {CI_RUN_OPTIONS_FILE} could not be written, and on a Terraform "
            "schedule it is what tells the build to deploy with Terraform"
        )
        sys.exit(1)
    if cfn_upgrade and not pathlib.Path(CI_RUN_OPTIONS_FILE).is_file():
        # Likewise: without the file the build runs the primary suite and reports
        # it under the CloudFormation-upgrade schedule.
        print(
            f"❌ {CI_RUN_OPTIONS_FILE} could not be written, and on the "
            "CloudFormation-upgrade schedule it is what tells the build to run the "
            "upgrade instead of the primary suite"
        )
        sys.exit(1)
    create_deployment_package()
    version_id = upload_to_s3(bucket_name)

    if migration:
        # Two deployments, two one-hour DynamoDB waits and both teardowns: the
        # longest run, filling the build's whole timeout.
        result = monitor_pipeline(
            pipeline_name,
            version_id,
            max_wait=MIGRATION_RUN_MONITOR_MAX_WAIT_SECONDS,
            handoff_after=MIGRATION_RUN_MONITOR_HANDOFF_SECONDS,
        )
    elif upgrade:
        result = monitor_pipeline(
            pipeline_name,
            version_id,
            max_wait=UPGRADE_RUN_MONITOR_MAX_WAIT_SECONDS,
            handoff_after=UPGRADE_RUN_MONITOR_HANDOFF_SECONDS,
        )
    elif no_cloudformation:
        result = monitor_pipeline(
            pipeline_name,
            version_id,
            max_wait=NO_CLOUDFORMATION_RUN_MONITOR_MAX_WAIT_SECONDS,
            handoff_after=NO_CLOUDFORMATION_RUN_MONITOR_HANDOFF_SECONDS,
        )
    elif cfn_upgrade:
        result = monitor_pipeline(
            pipeline_name,
            version_id,
            max_wait=CFN_UPGRADE_RUN_MONITOR_MAX_WAIT_SECONDS,
            handoff_after=CFN_UPGRADE_RUN_MONITOR_HANDOFF_SECONDS,
        )
    elif variant_probes_requested():
        result = monitor_pipeline(
            pipeline_name,
            version_id,
            max_wait=PROBE_RUN_MONITOR_MAX_WAIT_SECONDS,
            handoff_after=PROBE_RUN_MONITOR_HANDOFF_SECONDS,
        )
    else:
        result = monitor_pipeline(pipeline_name, version_id)

    if result is True:
        print("🎉 Integration test deployment completed successfully!")
        sys.exit(0)
    elif result is None:
        # Handoff: pipeline still running when the credential window closed.
        # Not a failure — the real result lands in the S3 summary + SNS. Exit 0
        # so a healthy long run doesn't show as a red job; monitoring it to
        # completion is impossible on 1h role-chained creds.
        #
        # Leave a marker so the Slack post can say UNVERIFIED instead of
        # PASSED: exit 0 here means "nobody watched the end", and a reader
        # cannot tell that apart from a 12/12 green run otherwise.
        try:
            pathlib.Path(MONITOR_HANDOFF_MARKER).write_text(
                "The monitor exited before the pipeline reached a terminal "
                "state, so this job's green status does NOT mean the suite "
                "passed. The authoritative result is the S3 deploy summary "
                "and the SNS email.\n"
            )
        except OSError as e:  # noqa: BLE001
            print(f"⚠️ Could not write the handoff marker: {e}")
        print(
            "↪ Integration test pipeline still running at handoff; "
            "monitor exited cleanly. See the S3 deploy summary / SNS for the "
            "final result."
        )
        sys.exit(0)
    else:
        print("💥 Integration test deployment failed!")
        sys.exit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--region-env"]:
        try:
            print("\n".join(region_env_lines()))
        except ValueError as e:
            print(f"❌ {e}", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
    main()
