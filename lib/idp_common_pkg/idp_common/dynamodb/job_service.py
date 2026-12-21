# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""DynamoDB service for batch job operations."""

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from idp_common.dynamodb.client import DynamoDBClient
from idp_common.job_completion import TERMINAL_FILE_STATUSES
from idp_common.models import Status

logger = logging.getLogger(__name__)


class JobDynamoDBService:
    """Service for managing batch job records in DynamoDB."""

    def __init__(
        self,
        dynamodb_client: Optional[DynamoDBClient] = None,
        table_name: Optional[str] = None,
    ):
        self.client = dynamodb_client or DynamoDBClient(table_name=table_name)

    def create_job_record(
        self,
        job_id: str,
        expires_after: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
        created_by: Optional[str] = None,
        configuration_version: Optional[str] = None,
    ) -> str:
        """
        Create a job metadata record.

        Args:
            job_id: Job identifier (e.g., api-requests/{uuid})
            files: Map of filenames to status
            expires_after: Optional TTL timestamp
            metadata: Optional metadata dict
            created_by: Optional principal identifier (Cognito client_id / sub
                of the caller that created the job). Used by the API's GET
                handler to scope reads to the creating principal.
            configuration_version: Optional config version to use for processing.
                When set, the batch pre-processor propagates this as S3 metadata
                on each extracted file so the pipeline uses this version.

        Returns:
            The job_id
        """
        timestamp = datetime.now(timezone.utc).isoformat()
        item = {
            "PK": f"job#{job_id}",
            "SK": "metadata",
            "Files": {},
            "CreatedAt": timestamp,
            "UpdatedAt": timestamp,
        }

        if expires_after:
            item["ExpiresAfter"] = expires_after

        if metadata:
            item["Metadata"] = json.dumps(metadata)

        if created_by:
            item["CreatedBy"] = created_by

        if configuration_version:
            item["ConfigurationVersion"] = configuration_version

        self.client.put_item(item)
        logger.info(f"Created job record: {job_id}")

        return job_id

    def get_job_record(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Get a job record by job_id. Files map values are converted to Status enum."""
        key = {"PK": f"job#{job_id}", "SK": "metadata"}
        item = self.client.get_item(key)
        if item and "Files" in item:
            item["Files"] = {k: Status(v) for k, v in item["Files"].items()}
        return item

    def update_job_files(self, job_id: str, files: Dict[str, Status]) -> None:
        """Update the Files map on a job record."""
        timestamp = datetime.now(timezone.utc).isoformat()
        files_str = {k: v.value for k, v in files.items()}
        self.client.update_item(
            key={"PK": f"job#{job_id}", "SK": "metadata"},
            update_expression="SET Files = :files, UpdatedAt = :ts",
            expression_attribute_names={},
            expression_attribute_values={":files": files_str, ":ts": timestamp},
        )
        logger.info(f"Updated job files: {job_id}")

    def update_file_status(
        self,
        job_id: str,
        filename: str,
        status: Status,
        *,
        unless_final: bool = False,
    ) -> Optional[Dict[str, str]]:
        """
        Update a single file's status in the job record.

        Args:
            unless_final: Leave a file whose status is already final
                (``job_completion.TERMINAL_FILE_STATUSES``) as it is. For a
                status that is not final, written by a caller that can race the
                one finishing the file: a QUEUED from the run a routing rule
                replaced must not overwrite the FAILED the workflow tracker
                wrote when the run that follows could not be queued.

        Returns:
            The updated Files map (the stored one when ``unless_final`` left the
            file as it was), or None if job not found
        """
        timestamp = datetime.now(timezone.utc).isoformat()
        request: Dict[str, Any] = {
            "Key": {"PK": f"job#{job_id}", "SK": "metadata"},
            "UpdateExpression": "SET Files.#filename = :status, UpdatedAt = :ts",
            "ExpressionAttributeNames": {"#filename": filename},
            "ExpressionAttributeValues": {":status": status.value, ":ts": timestamp},
            "ReturnValues": "ALL_NEW",
        }
        if unless_final:
            finals = sorted(TERMINAL_FILE_STATUSES)
            request["ConditionExpression"] = (
                "attribute_not_exists(Files.#filename) OR NOT Files.#filename IN ("
                + ", ".join(f":final{i}" for i in range(len(finals)))
                + ")"
            )
            request["ExpressionAttributeValues"].update(
                {f":final{i}": value for i, value in enumerate(finals)}
            )
        try:
            response = self.client.table.update_item(**request)
        except Exception as error:
            code = getattr(error, "response", {}).get("Error", {}).get("Code")
            if not unless_final or code != "ConditionalCheckFailedException":
                raise
            logger.info(
                "Job %s file %s is final already; not setting %s",
                job_id,
                filename,
                status.value,
            )
            stored = self.client.table.get_item(
                Key={"PK": f"job#{job_id}", "SK": "metadata"},
                ConsistentRead=True,
            ).get("Item")
            return stored.get("Files") if stored else None
        item = response.get("Attributes")
        return item.get("Files") if item else None

    def mark_results_ready(self, job_id: str, ready: bool = True) -> None:
        """
        Mark the job's results.zip as ready (or not) for download.

        The API's GetJob handler uses this flag to avoid returning
        SUCCEEDED/PARTIALLY_SUCCEEDED before the results zip is uploaded,
        which would otherwise race the client into a 404 on download.
        """
        timestamp = datetime.now(timezone.utc).isoformat()
        self.client.update_item(
            key={"PK": f"job#{job_id}", "SK": "metadata"},
            update_expression="SET ResultsReady = :ready, UpdatedAt = :ts",
            expression_attribute_names={},
            expression_attribute_values={":ready": ready, ":ts": timestamp},
        )
        logger.info(f"Marked job {job_id} ResultsReady={ready}")
