# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Lambda function for saving document evaluation data to the reporting bucket in Parquet format.
"""

import json
import logging
import os
import time
import traceback
from typing import Dict, Any, List, Optional

from idp_common.config import get_config
from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.lambda_deadline import lambda_deadline_scope, set_lambda_deadline_epoch
from idp_common.models import Document
from idp_common.metrics import put_metric
from idp_common.reporting import SaveReportingData
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

# Configure logging
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def _document_config(
    config_table_name: str,
    config_version: Optional[str],
    config_revision: Optional[int],
):
    """The configuration a document's report is built from.

    The revision the document was pinned to when it has one, so the report's
    classes and the rest of the pipeline come from one configuration (#1619);
    a pinned read also never attempts the head's configuration write-back, which
    this role cannot make. With no pin, the profile head, as before.

    A pinned read that fails falls back to the head with a WARNING, rather than
    leaving the report without its configuration: the head is what every report
    was built from before this read was pinned. A head read that fails as well
    raises, into the handling every head-read failure has always had.
    """
    if config_revision is None:
        return get_config(
            table_name=config_table_name, as_model=True, version=config_version
        )
    try:
        return get_config(
            table_name=config_table_name,
            as_model=True,
            version=config_version,
            revision=config_revision,
        )
    except Exception as e:
        logger.warning(
            f"Could not read revision r{config_revision} of configuration profile "
            f"'{config_version}': {e}. Building the report from the profile head.",
            exc_info=True,
        )
        return get_config(
            table_name=config_table_name, as_model=True, version=config_version
        )


# The metric counting data sets a writer declined or failed to save, one
# datapoint per data set, in the stack's own namespace (METRIC_NAMESPACE).
NOT_SAVED_METRIC = "ReportingDataNotSaved"


def _not_saved(results: List[Any]) -> List[Dict[str, Any]]:
    """The writer results that report a data set as not saved."""
    failed = []
    for result in results:
        if not isinstance(result, dict):
            continue
        status = result.get("statusCode")
        if isinstance(status, int) and 200 <= status < 300:
            continue
        failed.append(result)
    return failed


def _report_not_saved(document_id: str, failed: List[Dict[str, Any]]) -> None:
    """Log and count each data set a writer declined or failed to save.

    The handler still answers 200 for the call. Its callers send several data
    sets at once, and the workflow tracker records an execution's metering as
    reported only on a 200, so a non-200 for one writer would leave metering
    that was written unrecorded and let a redelivery count it twice. The
    failure is surfaced here instead: an ERROR line per data set, and a
    ``ReportingDataNotSaved`` datapoint per data set.
    """
    for result in failed:
        data_type = str(result.get("data_type") or "unknown")
        logger.error(
            f"Reporting data set {data_type!r} was not saved for document "
            f"{document_id!r}: status {result.get('statusCode')}, "
            f"{result.get('body')}"
        )
        put_metric(
            NOT_SAVED_METRIC,
            1,
            dimensions=[{"Name": "DataSet", "Value": data_type}],
        )


def _report_earlier_objects_left(document_id: str, results: List[Any]) -> None:
    """Log and count each data set saved with an earlier-named object left.

    The data set's rows were written under the current name, but the object an
    earlier release named for the same document could not be removed, so the
    document can be counted twice in the reporting database until it is. That is
    counted in ``ReportingDataNotSaved`` for the data set, with an ERROR line.
    The data set is not named in ``notSaved``: its rows are saved, so the
    workflow tracker still records the run's usage as reported.
    """
    for result in results:
        if not isinstance(result, dict):
            continue
        left = result.get("earlierObjectsLeft")
        # A data set that also failed is reported once, as not saved.
        if not left or _not_saved([result]):
            continue
        data_type = str(result.get("data_type") or "unknown")
        logger.error(
            f"Reporting data set {data_type!r} was saved for document "
            f"{document_id!r}, but its earlier object(s) {left} could not be "
            "removed, so the document may be counted twice until they are"
        )
        put_metric(
            NOT_SAVED_METRIC,
            1,
            dimensions=[{"Name": "DataSet", "Value": data_type}],
        )


def handler(event, context):
    """
    Lambda handler for saving document evaluation data to the reporting bucket.

    The invocation's deadline is published for the whole call, so the writer's
    S3 retries (``idp_common.reporting.s3_retry``) shorten their backoff and stop
    before the function is killed.

    Args:
        event: Lambda event containing document data, reporting bucket name, and data_to_save
        context: Lambda context

    Returns:
        Dict with status and message
    """
    with lambda_deadline_scope():
        try:
            remaining_seconds = context.get_remaining_time_in_millis() / 1000.0
            deadline_epoch = time.time() + remaining_seconds
        except Exception:  # noqa: BLE001 - context may be absent in local/test runs
            deadline_epoch = None
        set_lambda_deadline_epoch(deadline_epoch)
        return _handle(event)


def _handle(event):
    """Save the event's data sets; see :func:`handler`."""
    logger.info(
        "Starting save_reporting_data process with event: "
        f"{json.dumps(sanitize_event_for_logging(event), indent=2)}"
    )

    try:
        # Extract parameters from the event
        document_dict = event.get("document")
        reporting_bucket = event.get("reporting_bucket")
        data_to_save = event.get("data_to_save", [])

        if not document_dict:
            error_msg = "No document data provided in the event"
            logger.error(error_msg)
            return {"statusCode": 400, "body": error_msg}

        if not reporting_bucket:
            error_msg = "No reporting bucket specified in the event"
            logger.error(error_msg)
            return {"statusCode": 400, "body": error_msg}

        if not data_to_save:
            warning_msg = "No data_to_save specified in the event, nothing to do"
            logger.warning(warning_msg)
            return {"statusCode": 200, "body": warning_msg}

        # Convert document dict to Document object
        document = Document.from_dict(document_dict)

        # Get the database name from event or environment variable
        # The database name is typically in the format: {stackname}-reporting-db
        database_name = event.get("database_name")
        if not database_name:
            # Try to get from environment variable if not in event
            stack_name = os.environ.get("STACK_NAME", "").lower()
            if stack_name:
                database_name = f"{stack_name}-reporting-db"
                logger.info(f"Using database name from stack name: {database_name}")
            else:
                logger.warning(
                    "No STACK_NAME environment variable found, Glue tables will not be created"
                )
        else:
            logger.info(f"Using database_name from event: {database_name}")

        # Get the configuration table name from environment variable and load config with pricing
        config_table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
        config = None
        if config_table_name:
            try:
                logger.info(f"Loading configuration from table: {config_table_name}")
                
                # Extract config_version from document if available
                config_version = document_dict.get('config_version') if document_dict else None
                if config_version:
                    logger.info(f"Using document config_version: {config_version}")
                
                config = _document_config(
                    config_table_name, config_version, document.config_revision
                )

                # Also load pricing separately and attach it to the config
                config_manager = ConfigurationManager(table_name=config_table_name)
                pricing_config = config_manager.get_merged_pricing()
                if pricing_config and hasattr(pricing_config, "pricing"):
                    config.pricing = pricing_config.pricing
                    logger.info(f"Loaded {len(pricing_config.pricing)} pricing entries")
                else:
                    logger.warning("No pricing configuration found")

                logger.info("Configuration and pricing loaded successfully")
            except Exception as e:
                logger.warning(
                    f"Failed to load configuration from {config_table_name}: {str(e)}"
                )
                config = None
        else:
            logger.warning("No configuration table name provided")

        # Use the SaveReportingData class to save the data
        # Pass database_name to enable automatic Glue table creation
        # Pass config dictionary to enable dynamic pricing from configuration
        reporter = SaveReportingData(reporting_bucket, database_name, config)
        # Review-queue reporting info (routed documents only; validated).
        review = None
        if event.get("review"):
            from idp_common.review_queues.models import ReviewReportingInfo

            review = ReviewReportingInfo.model_validate(event["review"])
        results = reporter.save(
            document,
            data_to_save,
            review=review,
            execution_status=event.get("execution_status"),
        )

        # If no data was processed, return a warning
        if not results:
            return {
                "statusCode": 200,
                "body": "No data was processed - check data_to_save parameter",
            }

        _report_earlier_objects_left(
            document.id or document.input_key or "unknown", results
        )
        failed = _not_saved(results)
        if failed:
            _report_not_saved(document.id or document.input_key or "unknown", failed)
            not_saved = [str(r.get("data_type") or "unknown") for r in failed]
            # Still 200: see _report_not_saved for why a writer's failure is
            # not passed on as the call's status.
            return {
                "statusCode": 200,
                "body": (
                    "Saved data to reporting bucket, except: " + ", ".join(not_saved)
                ),
                "notSaved": not_saved,
            }

        # Return success if all operations completed
        return {
            "statusCode": 200,
            "body": "Successfully saved data to reporting bucket",
        }

    except Exception as e:
        error_msg = f"Error saving data to reporting bucket: {str(e)}"
        logger.error(error_msg)
        # Log the full stack trace for better debugging
        logger.error(f"Stack trace: {traceback.format_exc()}")
        # Nothing the call asked for is known to be saved: count every data set.
        requested = event.get("data_to_save") if isinstance(event, dict) else None
        if not isinstance(requested, list) or not requested:
            requested = ["unknown"]
        document_dict = event.get("document") if isinstance(event, dict) else None
        document_id = "unknown"
        if isinstance(document_dict, dict):
            document_id = str(
                document_dict.get("id") or document_dict.get("input_key") or "unknown"
            )
        try:
            _report_not_saved(
                document_id,
                [
                    {"statusCode": 500, "body": error_msg, "data_type": data_type}
                    for data_type in requested
                ],
            )
        except Exception as report_error:  # noqa: BLE001 - never mask the 500
            logger.error(f"Could not count the data sets not saved: {report_error}")

        return {"statusCode": 500, "body": error_msg}
