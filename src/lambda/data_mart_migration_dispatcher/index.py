# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""DataMartMigrationDispatcherFunction: starts the data-mart migration state machine on stack create and update, and removes its SSM marker when the stack is deleted.

Under the custom-resource contract (``idp_common.cfn.custom_resource``), the SSM
marker is removed only in the contract's destroy rows (a stack delete, a failed
first create, a Terraform destroy). The marker is written by the state machine,
not by this resource's Create, so a rollback Delete has nothing of its own to
remove (``remove_created=None``), and a Delete when an update removed or renamed
the resource keeps it (``update_cleanup=KEEP``): removing it there would only
force a needless full rebuild of the rollup tables on the next trigger.
"""

import json
import logging
import os

import boto3
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
sfn_client = boto3.client("stepfunctions")
ssm_client = boto3.client("ssm")
STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]
MIGRATION_MARKER_NAME = os.environ["MIGRATION_MARKER_NAME"]


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        "CFN event: %s",
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",))),
    )
    return custom_resource.run(
        event,
        context,
        create=dispatch,
        destroy=remove_marker,
        remove_created=None,
        update_cleanup=custom_resource.DeleteAction.KEEP,
    )


def remove_marker(request):
    """The stack is going away: remove the marker so a same-name stack starts clean.

    Rollup TABLES are always recomputable from raw metering +
    document_sections_*; their Glue::Table resources own their own teardown. But
    the SSM migration marker (the parameter named by MIGRATION_MARKER_NAME) is not
    owned by a CFN resource in this template, so a stack recreated under the same
    StackName would inherit a state=completed marker and short-circuit the
    migration on the fresh empty rollup tables. Silent on ParameterNotFound, and
    never blocks the stack delete: the marker is soft state.
    """
    try:
        ssm_client.delete_parameter(Name=MIGRATION_MARKER_NAME)
        logger.info("Delete: removed SSM marker %s", MIGRATION_MARKER_NAME)
        return "removed the SSM marker"
    except ssm_client.exceptions.ParameterNotFound:
        logger.info("Delete: SSM marker %s already absent", MIGRATION_MARKER_NAME)
        return "the SSM marker was already absent"
    except Exception as marker_err:  # noqa: BLE001
        logger.warning(
            "Delete: failed to remove SSM marker %s: %s",
            MIGRATION_MARKER_NAME,
            marker_err,
        )
        return f"could not remove the SSM marker ({marker_err})"


def dispatch(request):
    """Create and Update: validate the window and start the state machine."""
    props = request.properties
    try:
        days = int(props.get("Days", 30))
    except (TypeError, ValueError):
        raise custom_resource.CustomResourceError(
            f"Days must be an integer; got {props.get('Days')!r}",
        )
    # Default aligns with the runbook and the CustomResource's
    # shipped ``ChunkHours: 1`` - a downstream template that
    # omits this property should get the safe 1-hour slice,
    # not a 24-hour slice the code was never sized against.
    try:
        chunk_hours = int(props.get("ChunkHours", 1))
    except (TypeError, ValueError):
        raise custom_resource.CustomResourceError(
            f"ChunkHours must be an integer; got {props.get('ChunkHours')!r}",
        )
    # Range-check both. Refusing at dispatch surfaces the error
    # in the stack event stream; without this it would return
    # CFN SUCCESS and then fail inside the state machine
    # (caught by DataMartMigrationStateMachineFailureAlarm),
    # which is a slower and less-obvious diagnosis path.
    # Bounds match ``_plan_migration_chunks``'s own guards.
    if not 1 <= days <= 90:
        raise custom_resource.CustomResourceError(
            f"Days must be in [1, 90]; got {days}",
        )
    if not 1 <= chunk_hours <= 168:
        raise custom_resource.CustomResourceError(
            f"ChunkHours must be in [1, 168]; got {chunk_hours}",
        )
    # MigrationVersion is what CFN diffs on to fire this handler.
    # Passing it into the state machine is what lets CheckMarker
    # distinguish a completed marker for a DIFFERENT MigrationVersion
    # (which needs full flow - e.g. next schema-widening release)
    # from a completed marker for THIS MigrationVersion (which
    # should short-circuit - e.g. re-firing the CustomResource
    # after a stack rollback that didn't change the version).
    migration_version = props.get("MigrationVersion", "")
    force_fresh = str(props.get("ForceFresh", "false")).lower() in (
        "true",
        "1",
        "yes",
    )

    # ForceFresh=true -> delete the SSM marker so the state
    # machine's CheckMarker sees ParameterNotFound and takes
    # the full-flow (purge + backfill) branch. Deliberately
    # visible: operator can force a clean re-migration by
    # bumping ForceFresh + MigrationVersion.
    if force_fresh:
        try:
            ssm_client.delete_parameter(Name=MIGRATION_MARKER_NAME)
            logger.info(
                "ForceFresh=true: deleted SSM marker %s",
                MIGRATION_MARKER_NAME,
            )
        except ssm_client.exceptions.ParameterNotFound:
            logger.info(
                "ForceFresh=true: SSM marker %s already absent",
                MIGRATION_MARKER_NAME,
            )

    # Start the state machine. It runs asynchronously - the
    # migration continues after the dispatcher exits and the
    # CustomResource returns SUCCESS to CFN.
    #
    # ``anchor`` is stamped ONCE here so every task in the
    # state machine (InitialPurge, PlanChunks,
    # BackfillDailyRange) shares the same reference time.
    # Without a shared anchor each Lambda task falls back
    # to its own ``datetime.now(UTC)``, which drifts across
    # the 10-30 s gaps between tasks and - in the pathological
    # case where execution crosses UTC midnight - produces a
    # purge window and a plan/daily window that disagree by
    # one day, leaving the oldest purged daily partition
    # never rebuilt. Stamping the anchor at dispatch time
    # eliminates the drift.
    import datetime as _dt

    anchor = _dt.datetime.now(_dt.timezone.utc).isoformat()
    response = sfn_client.start_execution(
        stateMachineArn=STATE_MACHINE_ARN,
        input=json.dumps(
            {
                "days": days,
                "chunk_hours": chunk_hours,
                "version": migration_version,
                "anchor": anchor,
            }
        ),
    )
    execution_arn = response["executionArn"]
    logger.info(
        "Started SFN execution: %s (days=%d, chunk_hours=%d, version=%s, force_fresh=%s)",
        execution_arn,
        days,
        chunk_hours,
        migration_version,
        force_fresh,
    )
    return custom_resource.Created(
        reason=f"State machine started (execution={execution_arn.rsplit(':', 1)[-1]}, days={days}, chunk_hours={chunk_hours}, version={migration_version}, force_fresh={force_fresh})",
        data={
            "ExecutionArn": execution_arn,
            "Days": str(days),
            "ChunkHours": str(chunk_hours),
            "MigrationVersion": migration_version,
            "ForceFresh": str(force_fresh),
        },
    )
