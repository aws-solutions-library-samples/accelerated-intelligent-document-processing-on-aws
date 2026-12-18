# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""StartIngestionJobFunction: StartWebIngestionJob and StartS3IngestionJob.

Each resource starts an ingestion job for its knowledge base and data source. Under
the custom-resource contract (``idp_common.cfn.custom_resource``):

* Create is adopt-or-create: when a job is already running for the data source
  (``ConflictException``), that job is adopted rather than failing the Create; the job
  this Create starts is recorded in the physical id's companion record.
* Delete stops every running job on a stack delete, because the data source cannot
  be deleted while one runs. On a rollback it stops only the job this resource's own
  Create started. A Delete when an update renamed the resource stops nothing (the
  old Delete stopping the job a successor had just started was the audit's finding);
  one when an update removed it, or replaced it with another data source, stops the
  running jobs as a stack delete does, so the data source can be deleted
  (``update_cleanup`` is the contract's default, destroy unless renamed).
"""

import json
import logging
import os
import time

import boto3

from idp_common.cfn import custom_resource

log_level = os.environ.get('LOG_LEVEL', 'INFO')
logger = logging.getLogger()
logger.setLevel(getattr(logging, log_level))

CLIENT = boto3.client('bedrock-agent')

# Bedrock ingestion job statuses that are non-terminal (job is running or
# transitioning). DeleteDataSource fails with ConflictException while any
# job is in one of these states, so on stack delete we proactively stop
# them and wait for terminal status before returning.
NON_TERMINAL_STATUSES = ("STARTING", "IN_PROGRESS", "STOPPING")
TERMINAL_STATUSES = ("COMPLETE", "FAILED", "STOPPED")

# Polling configuration for the Delete path. The Lambda's overall timeout
# is set in the template (15 min); leave headroom for the response + cold
# start by capping at 12 min here.
POLL_INTERVAL_SECONDS = 10
MAX_WAIT_SECONDS = 12 * 60


def start_ingestion_job(knowledgeBaseId, dataSourceId):
    """``(job id or None, whether a running job was adopted)``. Never raises: a job
    that cannot be started is retried by hand from the Bedrock console."""
    try:
        response = CLIENT.start_ingestion_job(knowledgeBaseId=knowledgeBaseId,
                                              dataSourceId=dataSourceId, description="Autostart by CloudFormation")
        logger.info(f"start_ingestion_job response: {response}")
        return (response.get('ingestionJob') or {}).get('ingestionJobId'), False
    except CLIENT.exceptions.ConflictException as e:
        logger.info(f"An ingestion job is already running; adopted: {e}")
        return None, True
    except Exception as e:
        logger.warning(
            f"WARN: start_ingestion_job failed.. Retry manually from bedrock console: {e}")
        return None, False


def stop_ingestion_job_by_id(knowledgeBaseId, dataSourceId, job_id):
    """Stop the one job ``job_id`` if it is still running. Never raises."""
    try:
        CLIENT.stop_ingestion_job(
            knowledgeBaseId=knowledgeBaseId,
            dataSourceId=dataSourceId,
            ingestionJobId=job_id,
        )
        logger.info(f"Stopped ingestion job {job_id}")
    except Exception as e:
        logger.info(f"Job {job_id} not stopped (already finished or gone): {e}")


def _list_running_jobs(knowledgeBaseId, dataSourceId):
    jobs = []
    for status in NON_TERMINAL_STATUSES:
        paginator = CLIENT.get_paginator('list_ingestion_jobs')
        for page in paginator.paginate(
            knowledgeBaseId=knowledgeBaseId,
            dataSourceId=dataSourceId,
            filters=[{"attribute": "STATUS", "operator": "EQ", "values": [status]}],
        ):
            jobs.extend(page.get('ingestionJobSummaries', []))
    return jobs


def stop_running_ingestion_jobs(knowledgeBaseId, dataSourceId):
    """Stop all non-terminal ingestion jobs and wait for terminal status.

    Never raises — Delete must always succeed so the stack can finish
    tearing down. Failures are logged as warnings.
    """
    try:
        running = _list_running_jobs(knowledgeBaseId, dataSourceId)
    except Exception as e:
        logger.warning(f"list_ingestion_jobs failed for kb={knowledgeBaseId} ds={dataSourceId}: {e}")
        return

    if not running:
        logger.info(f"No running ingestion jobs for kb={knowledgeBaseId} ds={dataSourceId}")
        return

    job_ids = [j['ingestionJobId'] for j in running]
    logger.info(f"Stopping {len(job_ids)} running ingestion job(s): {job_ids}")
    for job_id in job_ids:
        try:
            CLIENT.stop_ingestion_job(
                knowledgeBaseId=knowledgeBaseId,
                dataSourceId=dataSourceId,
                ingestionJobId=job_id,
            )
        except CLIENT.exceptions.ResourceNotFoundException:
            logger.info(f"Job {job_id} already gone")
        except CLIENT.exceptions.ConflictException as e:
            logger.info(f"Job {job_id} already stopping/stopped: {e}")
        except Exception as e:
            logger.warning(f"stop_ingestion_job failed for {job_id}: {e}")

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    pending = set(job_ids)
    while pending and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
        for job_id in list(pending):
            try:
                resp = CLIENT.get_ingestion_job(
                    knowledgeBaseId=knowledgeBaseId,
                    dataSourceId=dataSourceId,
                    ingestionJobId=job_id,
                )
                status = resp['ingestionJob']['status']
                if status in TERMINAL_STATUSES:
                    logger.info(f"Job {job_id} reached terminal status: {status}")
                    pending.discard(job_id)
            except CLIENT.exceptions.ResourceNotFoundException:
                pending.discard(job_id)
            except Exception as e:
                logger.warning(f"get_ingestion_job failed for {job_id}: {e}")
                pending.discard(job_id)

    if pending:
        logger.warning(
            f"Timed out waiting for ingestion jobs to stop: {sorted(pending)} — "
            f"DeleteDataSource may fail with ConflictException; the stack delete "
            f"will need to be retried."
        )


def _ids(request):
    """``(knowledge base id, data source id)`` from the properties, else the physical id."""
    properties = request.properties
    knowledgeBaseId = properties.get('knowledgeBaseId')
    dataSourceId = properties.get('dataSourceId')
    if not (knowledgeBaseId and dataSourceId) and '/' in request.physical_id:
        knowledgeBaseId, dataSourceId = request.physical_id.split('/', 1)
    return knowledgeBaseId, dataSourceId


def start_job(request):
    args = {k: v for k, v in request.properties.items() if k != 'ServiceToken'}
    logger.info(f"Start datasource args: {json.dumps(args)}")
    knowledgeBaseId = request.properties['knowledgeBaseId']
    dataSourceId = request.properties['dataSourceId']
    job_id, adopted = start_ingestion_job(knowledgeBaseId, dataSourceId)
    return custom_resource.Created(
        physical_id=f"{knowledgeBaseId}/{dataSourceId}",
        adopted=adopted,
        companion={'job': job_id} if job_id else {},
        reason="Success",
    )


def start_job_again(request):
    created = start_job(request)
    if created.physical_id == request.physical_id:
        return custom_resource.Updated(reason="Success")
    # A new knowledge base or data source: a replacement.
    return custom_resource.Updated(physical_id=created.physical_id, reason="Success")


def stop_running_jobs(request):
    knowledgeBaseId, dataSourceId = _ids(request)
    if not (knowledgeBaseId and dataSourceId):
        return "no kb/ds ids available, nothing to stop"
    stop_running_ingestion_jobs(knowledgeBaseId, dataSourceId)
    return f"stopped the running jobs of {knowledgeBaseId}/{dataSourceId}"


def stop_created_job(request):
    job_id = request.companion.get('job')
    knowledgeBaseId, dataSourceId = _ids(request)
    if not (job_id and knowledgeBaseId and dataSourceId):
        return "this resource started no job; nothing to stop"
    stop_ingestion_job_by_id(knowledgeBaseId, dataSourceId, job_id)
    return f"stopped job {job_id}"


def lambda_handler(event, context):
    logger.info(f"Event: {json.dumps(event)}")
    return custom_resource.run(
        event,
        context,
        create=start_job,
        update=start_job_again,
        destroy=stop_running_jobs,
        remove_created=stop_created_job,
    )
