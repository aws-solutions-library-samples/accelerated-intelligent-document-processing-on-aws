# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Batch operations for IDP SDK."""

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

from idp_common.models import DOCUMENT_STATUS_VALUES
from idp_common.testrun_status import RUN_STATUS_TERMINAL
from idp_sdk._core.document_processor import _section_instances
from idp_sdk._core.naming import resolve_config_profile
from idp_sdk.exceptions import (
    IDPConfigurationError,
    IDPError,
    IDPProcessingError,
    IDPResourceNotFoundError,
)
from idp_sdk.models import (
    BatchDeletionResult,
    BatchDownloadResult,
    BatchInfo,
    BatchListResult,
    BatchProcessResult,
    BatchReprocessResult,
    BatchStatus,
    DocumentBucket,
    DocumentDeletionResult,
    DocumentsAbortedResult,
    DocumentStatus,
    ExecutionsStoppedResult,
    RerunStep,
    ReviewInfo,
    StopWorkflowsResult,
)

logger = logging.getLogger(__name__)

#: ``callable(event, details)`` that ``process_test_set`` tells what it is doing.
TestSetProgress = Callable[[str, Dict[str, Any]], None]

#: The events ``process_test_set`` reports, in the order they can occur, with the
#: keys of their ``details``. The resolver events are mutually exclusive: at most
#: one of ``resolver_lookup_failed``, ``resolver_not_found`` or ``resolver_started``,
#: and after ``resolver_started`` one of the four that follow it.
TEST_SET_PROGRESS_EVENTS = {
    "resolver_lookup_failed": ("error",),
    "resolver_not_found": (),
    "resolver_started": ("test_set",),
    "resolver_completed": (),
    "resolver_failed": ("error_type", "error_message"),
    "resolver_status": ("status_code",),
    "resolver_error": ("error",),
    "no_stored_labels": ("test_set", "test_set_version", "message"),
    "run_starting": ("test_set", "number_of_files"),
    "run_started": ("test_run_id",),
    "document_ids_failed": ("error",),
}


def _checked_test_set_version(test_set_version: Any) -> Optional[int]:
    """``test_set_version`` validated, or ``IDPConfigurationError`` before any call."""
    from idp_sdk._core.run_request import validate_test_set_version

    try:
        return validate_test_set_version(test_set_version)
    except ValueError as e:
        raise IDPConfigurationError(str(e)) from e


def _detect_test_sets(
    lambda_client: Any,
    cfn: Any,
    stack_name: str,
    test_set: Optional[str],
    report: Callable[..., None],
    ssm: Any = None,
) -> None:
    """Invoke the stack's TestSetResolverFunction so new test set folders register.

    The function's name is read from the host's Parameter Store contract first
    (``ssm``, revision 3), then from the stack.

    Optional, so nothing here raises: a resolver that cannot be looked up, is
    missing, answers an error or a status other than 200, or cannot be read is
    reported (``report(event, **details)``, see ``TEST_SET_PROGRESS_EVENTS``) and
    logged as a warning.
    """
    import json

    from idp_sdk._core.stack_info import api_resolver_function

    try:
        test_set_resolver_function = api_resolver_function(
            cfn, stack_name, "TestSetResolverFunction", ssm=ssm
        )
    except Exception as exc:
        logger.warning("TestSetResolverFunction lookup failed (non-fatal): %s", exc)
        report("resolver_lookup_failed", error=str(exc))
        test_set_resolver_function = None
    else:
        if not test_set_resolver_function:
            logger.warning(
                "TestSetResolverFunction not found for stack %s — skipping resolver step",
                stack_name,
            )
            report("resolver_not_found")

    if test_set_resolver_function:
        report("resolver_started", test_set=test_set)
        try:
            resolver_payload = {
                "info": {"fieldName": "getTestSets"},
                "arguments": {},
            }
            response = lambda_client.invoke(
                FunctionName=test_set_resolver_function,
                Payload=json.dumps(resolver_payload),
            )
            resolved = json.loads(response["Payload"].read())
            # AWS answers StatusCode 200 for a handler that raised; the error is
            # in the payload.
            if isinstance(resolved, dict) and "errorMessage" in resolved:
                error_type = resolved.get("errorType", "Unknown")
                logger.warning(
                    "TestSetResolverFunction failed (non-fatal): %s: %s",
                    error_type,
                    resolved["errorMessage"],
                )
                report(
                    "resolver_failed",
                    error_type=error_type,
                    error_message=resolved["errorMessage"],
                )
            elif response.get("StatusCode", 200) == 200:
                logger.debug(
                    "TestSetResolverFunction invoked successfully: %s",
                    test_set_resolver_function,
                )
                report("resolver_completed")
            else:
                logger.warning(
                    "TestSetResolverFunction invocation failed (non-fatal) "
                    "with status %s",
                    response["StatusCode"],
                )
                report("resolver_status", status_code=response["StatusCode"])
        except Exception as exc:
            logger.warning(
                "TestSetResolverFunction invocation failed (non-fatal): %s", exc
            )
            report("resolver_error", error=str(exc))


def _test_run_has_ended(batch_info: Dict) -> bool:
    """Whether a test run's status is terminal, by the one shared set of them.

    The sweeper and the queue sender decide it with the same set, so a status it
    does not hold reads as a run still in progress rather than as one that ended.
    """
    return (batch_info.get("test_run_status") or "").strip().upper() in (
        RUN_STATUS_TERMINAL
    )


def _documents_started_at(processor, document_ids: Sequence[str]) -> Optional[datetime]:
    """The earliest submission time of the batches the documents belong to.

    A document ``process`` submitted is ``<batch id>/<file>``, and the batch's
    metadata lists it. A document whose prefix names no batch, or a batch that
    does not list it, contributes nothing, and so does any failure to read the
    metadata: this only lets a document with no tracking record yet read as
    queued, and its absence is the behaviour that predates that.
    """
    times: List[datetime] = []
    seen: Dict[str, Optional[Dict]] = {}
    for document_id in document_ids:
        prefix, sep, _ = document_id.partition("/")
        if not sep or not prefix:
            continue
        if prefix not in seen:
            try:
                seen[prefix] = processor.get_batch_info(prefix)
            except Exception as e:  # noqa: BLE001 - best effort, see above
                logger.debug("No batch metadata for %s: %s", prefix, e)
                seen[prefix] = None
        info = seen[prefix]
        if not info or document_id not in (info.get("document_ids") or []):
            continue
        started = _batch_started_at(info)
        if started is not None:
            times.append(started)
    return min(times) if times else None


def _batch_started_at(batch_info: Dict) -> Optional[datetime]:
    """Return when a batch was submitted, from its stored metadata.

    `BatchProcessor._process_documents` writes `timestamp` as
    `datetime.now(timezone.utc).isoformat()`, so the happy path is one
    `fromisoformat` call. The progress monitor uses the result to decide whether
    a document with no tracking row yet is still in flight, so an unparseable or
    absent value must degrade to `None` -- meaning "assume it has settled",
    which is the behaviour that predates the grace window -- rather than raise
    and take a status query down with it.

    A test run (see ``BatchProcessor.get_test_run_batch_info``) that has not ended
    answers the time of the call. Its file copier lists the documents and then
    copies them one by one, which for a large set takes longer than the grace
    window measured from the run's creation, so a document not copied yet would
    otherwise read as failed. Once the run has ended, its creation time is used.

    Args:
        batch_info: Batch metadata as stored by the batch processor.

    Returns:
        The submission time, or None when the metadata does not carry a usable one.
    """
    if batch_info.get("test_run") and not _test_run_has_ended(batch_info):
        return datetime.now(timezone.utc)
    raw = batch_info.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        # `Z` is valid ISO 8601 but `fromisoformat` only accepts it from 3.11.
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        logger.debug("Batch metadata timestamp is not ISO 8601: %r", raw)
        return None


#: The status a one-document lookup reports for each progress bucket, in the
#: order the buckets are read. Keyed by `DocumentBucket` and asserted to cover
#: every member by `test_batch_operations_extended.py`, so a bucket added to the
#: enum cannot fall through to UNKNOWN, which is what a hand-typed chain over the
#: older four names would do to `awaiting_review` (#2022). That bucket reports
#: `HITL_IN_PROGRESS`, the one status it holds, rather than a label no
#: `DocumentState` defines; before it existed a held document read RUNNING.
_SINGLE_DOCUMENT_STATUS_BY_BUCKET = (
    (DocumentBucket.COMPLETED, "COMPLETED"),
    (DocumentBucket.AWAITING_REVIEW, "HITL_IN_PROGRESS"),
    (DocumentBucket.RUNNING, "RUNNING"),
    (DocumentBucket.QUEUED, "QUEUED"),
    (DocumentBucket.FAILED, "FAILED"),
)


def _single_document_status(status_data: Dict[str, Any]) -> str:
    """The coarse status of the one document a `get_batch_status([id])` covered."""
    for bucket, status in _SINGLE_DOCUMENT_STATUS_BY_BUCKET:
        if status_data.get(bucket.value):
            return status
    return "UNKNOWN"


class BatchOperation:
    """Batch document processing operations."""

    def __init__(self, client):
        self._client = client

    def process(
        self,
        source: Optional[str] = None,
        manifest: Optional[str] = None,
        directory: Optional[str] = None,
        s3_uri: Optional[str] = None,
        test_set: Optional[str] = None,
        stack_name: Optional[str] = None,
        batch_id: Optional[str] = None,
        batch_prefix: str = "sdk-batch",
        file_pattern: str = "*.pdf",
        recursive: bool = True,
        number_of_files: Optional[int] = None,
        config_path: Optional[str] = None,
        config_version: Optional[str] = None,
        config_revision: Optional[int] = None,
        context: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        attributes: Optional[Dict[str, Any]] = None,
        test_set_version: Optional[int] = None,
        **kwargs,
    ) -> BatchProcessResult:
        """Process multiple documents through the IDP pipeline.

        Args:
            source: Source path (auto-detects type: directory, manifest, or S3 URI)
            manifest: Path to manifest CSV file
            directory: Local directory containing documents
            s3_uri: S3 URI (s3://bucket/prefix/)
            test_set: Test set identifier
            stack_name: Optional stack name override
            batch_id: Optional custom batch ID
            batch_prefix: Prefix for batch output
            file_pattern: File pattern for directory/S3 scanning
            recursive: Recursively scan directories
            number_of_files: Limit number of files to process
            config_path: Path to custom configuration file
            config_version: Configuration Profile to use for processing
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            config_revision: Optional revision of that profile. Omit to process
                under the profile's current configuration.
            context: Context for test set processing
            test_set_version: Published version of the test set to score the
                run against. Omit to score the set's current labels, including
                corrections still in progress. Only with ``test_set``; the stack
                refuses a version the set has not published. A published version
                with no stored labels is scored against the current labels while
                the run records the version, and a warning is logged.
            attributes: Caller-supplied document attributes stored with every
                document and returned with its results (see
                ``docs/document-attributes.md``). A manifest row's own
                ``attributes`` override these per key. Invalid attributes are
                refused before anything is uploaded. Not accepted with
                ``test_set``.
            **kwargs: Additional parameters

        Returns:
            BatchProcessResult with batch processing information
        """
        config_version = resolve_config_profile(config_profile, config_version)
        if test_set_version is not None:
            if not test_set:
                raise IDPConfigurationError(
                    "test_set_version applies only to a test set run"
                )
            test_set_version = _checked_test_set_version(test_set_version)
        if attributes:
            from idp_sdk._core.document_attributes import validate

            if test_set:
                raise IDPConfigurationError(
                    "attributes cannot be attached to a test set run"
                )
            try:
                attributes = validate(attributes)
            except ValueError as e:
                raise IDPConfigurationError(str(e)) from e
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)

        if source:
            import os

            if source.startswith("s3://"):
                s3_uri = source
            elif os.path.isdir(source):
                directory = source
            elif os.path.isfile(source):
                manifest = source
            else:
                raise IDPConfigurationError(
                    f"Source '{source}' not found or unrecognized format"
                )

        sources = [manifest, directory, s3_uri, test_set]
        if sum(1 for s in sources if s) != 1:
            raise IDPConfigurationError(
                "Specify exactly one source: manifest, directory, s3_uri, or test_set"
            )

        try:
            # BatchProcessor.__init__ signature: (stack_name, config_path=None, region=None)
            # config_version is NOT a constructor arg — pass it to the processing methods instead
            processor = BatchProcessor(
                stack_name=name,
                config_path=config_path,
                region=self._client._region,
            )

            if test_set:
                result = self._process_test_set(
                    processor,
                    test_set,
                    context,
                    number_of_files,
                    config_version,
                    config_revision,
                    test_set_version=test_set_version,
                    stack_name=name,
                )
            elif manifest:
                # Pass config_version to process_batch if the method supports it
                import inspect

                manifest_sig = inspect.signature(processor.process_batch)
                manifest_kwargs = dict(
                    manifest_path=manifest,
                    output_prefix=batch_prefix,
                    batch_id=batch_id,
                    number_of_files=number_of_files,
                )
                if "config_version" in manifest_sig.parameters and config_version:
                    manifest_kwargs["config_version"] = config_version
                if (
                    "config_revision" in manifest_sig.parameters
                    and config_revision is not None
                ):
                    manifest_kwargs["config_revision"] = config_revision
                if attributes:
                    manifest_kwargs["attributes"] = attributes
                result = processor.process_batch(**manifest_kwargs)
            elif directory:
                import inspect

                dir_sig = inspect.signature(processor.process_batch_from_directory)
                dir_kwargs = dict(
                    dir_path=directory,
                    file_pattern=file_pattern,
                    recursive=recursive,
                    output_prefix=batch_prefix,
                    batch_id=batch_id,
                    number_of_files=number_of_files,
                )
                if "config_version" in dir_sig.parameters and config_version:
                    dir_kwargs["config_version"] = config_version
                if (
                    "config_revision" in dir_sig.parameters
                    and config_revision is not None
                ):
                    dir_kwargs["config_revision"] = config_revision
                if attributes:
                    dir_kwargs["attributes"] = attributes
                result = processor.process_batch_from_directory(**dir_kwargs)
            else:
                import inspect

                s3_kwargs = dict(
                    s3_uri=s3_uri,
                    file_pattern=file_pattern,
                    recursive=recursive,
                    output_prefix=batch_prefix,
                    batch_id=batch_id,
                )
                sig = inspect.signature(processor.process_batch_from_s3_uri)
                if "config_version" in sig.parameters and config_version:
                    s3_kwargs["config_version"] = config_version
                if "config_revision" in sig.parameters and config_revision is not None:
                    s3_kwargs["config_revision"] = config_revision
                if "number_of_files" in sig.parameters and number_of_files:
                    s3_kwargs["number_of_files"] = number_of_files
                if attributes:
                    s3_kwargs["attributes"] = attributes
                result = processor.process_batch_from_s3_uri(**s3_kwargs)

            return BatchProcessResult(
                batch_id=result["batch_id"],
                document_ids=result["document_ids"],
                queued=result.get("queued", 0),
                uploaded=result.get("uploaded", 0),
                failed=result.get("failed", 0),
                baselines_uploaded=result.get("baselines_uploaded", 0),
                source=result.get("source", ""),
                output_prefix=result.get("output_prefix", batch_prefix),
                timestamp=datetime.fromisoformat(
                    result.get("timestamp", datetime.now(timezone.utc).isoformat())
                ),
            )
        except Exception as e:
            raise IDPProcessingError(f"Batch processing failed: {e}") from e

    def run(
        self,
        source: Optional[str] = None,
        manifest: Optional[str] = None,
        directory: Optional[str] = None,
        s3_uri: Optional[str] = None,
        test_set: Optional[str] = None,
        stack_name: Optional[str] = None,
        batch_id: Optional[str] = None,
        batch_prefix: str = "sdk-batch",
        file_pattern: str = "*.pdf",
        recursive: bool = True,
        number_of_files: Optional[int] = None,
        config_path: Optional[str] = None,
        config_version: Optional[str] = None,
        config_revision: Optional[int] = None,
        context: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        **kwargs,
    ) -> BatchProcessResult:
        """Deprecated: Use process() instead."""
        config_version = resolve_config_profile(config_profile, config_version)
        import warnings

        warnings.warn(
            "run() is deprecated, use process() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.process(
            source=source,
            manifest=manifest,
            directory=directory,
            s3_uri=s3_uri,
            test_set=test_set,
            stack_name=stack_name,
            batch_id=batch_id,
            batch_prefix=batch_prefix,
            file_pattern=file_pattern,
            recursive=recursive,
            number_of_files=number_of_files,
            config_path=config_path,
            config_version=config_version,
            config_revision=config_revision,
            context=context,
            **kwargs,
        )

    def process_test_set(
        self,
        test_set: str,
        *,
        context: Optional[str] = None,
        number_of_files: Optional[int] = None,
        config_version: Optional[str] = None,
        config_revision: Optional[int] = None,
        config_profile: Optional[str] = None,
        stack_name: Optional[str] = None,
        progress: Optional[TestSetProgress] = None,
        test_set_version: Optional[int] = None,
    ) -> BatchProcessResult:
        """Start a test run of a stored test set and return it as a batch.

        The same run ``process(test_set=...)`` starts. The stack's test-set resolver
        is invoked first, so a test set folder uploaded since the last listing is
        registered; it is optional, and a missing or failing resolver is reported
        rather than raised. The stack's test runner then starts the run, and the
        returned ``batch_id`` is the test run id, which ``get_status`` and the other
        batch reads accept.

        Args:
            test_set: The test set's id (its folder in the test set bucket)
            context: A description stored with the run
            number_of_files: Process only this many of the test set's files
            config_version: Configuration profile to run under
            config_revision: Revision of that profile to pin
            config_profile: Alias of ``config_version``
            stack_name: Optional stack name override
            test_set_version: Published version of the test set to score the run
                against. Omit to score the set's current labels. A version with
                no stored labels is scored against the current labels while the
                run records it, and is reported as the ``no_stored_labels`` event
                and a logged warning before the run starts
            progress: Optional ``callable(event, details)`` told what the call is
                doing, for a caller that reports it (``idp-cli`` prints it). The
                events are listed in ``TEST_SET_PROGRESS_EVENTS``.

        Returns:
            BatchProcessResult whose ``batch_id`` is the test run id

        Raises:
            IDPResourceNotFoundError: the stack has no test runner or no test set
                bucket
            IDPProcessingError: the test runner refused or failed to start the run
            IDPStackError: the stack is not in a state to run it
        """
        config_version = resolve_config_profile(config_profile, config_version)
        test_set_version = _checked_test_set_version(test_set_version)
        name = self._client._require_stack(stack_name)
        try:
            resources = self._client._get_stack_resources(stack_name)
            result = self._process_test_set(
                None,
                test_set,
                context,
                number_of_files,
                config_version,
                config_revision,
                test_set_version=test_set_version,
                progress=progress,
                resources=resources,
                stack_name=name,
            )
        except IDPError:
            raise
        except Exception as e:
            raise IDPProcessingError(str(e)) from e
        return BatchProcessResult(
            batch_id=result["batch_id"],
            document_ids=result["document_ids"],
            queued=result["queued"],
            uploaded=result["uploaded"],
            failed=result["failed"],
            source=result["source"],
            output_prefix=result["output_prefix"],
            timestamp=datetime.fromisoformat(result["timestamp"]),
        )

    def detect_test_sets(
        self,
        test_set: Optional[str] = None,
        *,
        stack_name: Optional[str] = None,
        progress: Optional[TestSetProgress] = None,
    ) -> None:
        """Have the stack register test set folders uploaded since its last listing.

        Invokes the stack's test-set resolver, the step ``process_test_set`` runs
        first. It is optional: a resolver that is missing or fails is reported
        through ``progress`` and logged as a warning, and nothing is raised.

        Args:
            test_set: The test set this is for, named in the ``resolver_started``
                event; the resolver registers every new folder
            stack_name: Optional stack name override
            progress: Optional ``callable(event, details)``; the resolver events of
                ``TEST_SET_PROGRESS_EVENTS``
        """
        import boto3

        from idp_sdk._core.stack_info import ADAPTIVE_RETRIES

        def report(event: str, **details: Any) -> None:
            if progress is not None:
                progress(event, details)

        region = self._client._region
        _detect_test_sets(
            boto3.client("lambda", region_name=region, config=ADAPTIVE_RETRIES),
            boto3.client("cloudformation", region_name=region, config=ADAPTIVE_RETRIES),
            self._client._require_stack(stack_name),
            test_set,
            report,
            ssm=boto3.client("ssm", region_name=region, config=ADAPTIVE_RETRIES),
        )

    def _process_test_set(
        self,
        processor,
        test_set: str,
        context: Optional[str],
        number_of_files: Optional[int],
        config_version: Optional[str] = None,
        config_revision: Optional[int] = None,
        *,
        test_set_version: Optional[int] = None,
        progress: Optional[TestSetProgress] = None,
        resources: Optional[Dict[str, Any]] = None,
        stack_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Start a test run (internal helper; see ``process_test_set``).

        - Step 1: Invoke TestSetResolverFunction (non-fatal if missing or failing)
        - Step 2: Invoke TestRunnerFunction with configVersion (and configRevision
          and testSetVersion, when the caller pinned them) in payload
        - Step 3: List the test set's input files as the run's document ids

        ``resources`` are the stack's resources; without them ``processor.resources``
        is read.
        """
        import json

        import boto3

        from idp_sdk._core.stack_info import ADAPTIVE_RETRIES, api_resolver_function

        def report(event: str, **details: Any) -> None:
            if progress is not None:
                progress(event, details)

        region = self._client._region
        lambda_client = boto3.client(
            "lambda", region_name=region, config=ADAPTIVE_RETRIES
        )
        cfn = boto3.client(
            "cloudformation", region_name=region, config=ADAPTIVE_RETRIES
        )
        # The functions are read from the host's Parameter Store contract first.
        ssm = boto3.client("ssm", region_name=region, config=ADAPTIVE_RETRIES)

        stack_name = self._client._require_stack(stack_name)

        # Both functions are read from the stack's own resources, never by scanning
        # every function in the account (#2894).
        # Step 1: the resolver, which is optional (see _detect_test_sets).
        _detect_test_sets(lambda_client, cfn, stack_name, test_set, report, ssm=ssm)

        # Locate TestRunnerFunction (required)
        test_runner_function = api_resolver_function(
            cfn, stack_name, "TestRunnerFunction", ssm=ssm
        )

        if not test_runner_function:
            raise IDPResourceNotFoundError(
                f"TestRunnerFunction not found for stack {stack_name}"
            )

        # Step 2: the TestRunnerFunction payload (see run_request). An optional
        # field is left out rather than sent as null, which the runner would read
        # as a value, and a limit of 0 is sent as given.
        # Pinning must reach the run, or the caller believes they scored r7 (or test
        # set version 3) while the run actually used whatever the profile or the
        # labels currently hold — a silently wrong answer that then goes into a
        # comparison.
        from idp_sdk._core.run_request import (
            build_test_run_input,
            no_stored_labels_warning,
            version_has_stored_labels,
        )

        payload = {
            "arguments": {
                "input": build_test_run_input(
                    test_set,
                    context=context,
                    number_of_files=number_of_files,
                    config_version=config_version,
                    config_revision=config_revision,
                    test_set_version=test_set_version,
                )
            }
        }
        # The bucket the run's files are listed from, checked before the run starts:
        # failing after it would leave a run going whose id the caller never gets.
        if resources is None:
            resources = processor.resources
        test_set_bucket = resources.get("TestSetBucket")
        if not test_set_bucket:
            raise IDPResourceNotFoundError("TestSetBucket not found in stack resources")

        if test_set_version is not None:
            # A version with no stored labels is scored against the current ones
            # while the run records the version, so say so before it starts, as the
            # web UI does on its run form. Advisory: a failed lookup says nothing.
            try:
                resolver_function = api_resolver_function(
                    cfn, stack_name, "TestSetResolverFunction"
                )
            except Exception:  # noqa: BLE001 - advisory read; the run decides
                logger.debug(
                    "TestSetResolverFunction lookup failed for the stored-labels probe",
                    exc_info=True,
                )
                resolver_function = None
            if (
                version_has_stored_labels(
                    lambda_client, resolver_function, test_set, test_set_version
                )
                is False
            ):
                message = no_stored_labels_warning(test_set, test_set_version)
                logger.warning(message)
                report(
                    "no_stored_labels",
                    test_set=test_set,
                    test_set_version=test_set_version,
                    message=message,
                )

        report("run_starting", test_set=test_set, number_of_files=number_of_files)
        response = lambda_client.invoke(
            FunctionName=test_runner_function, Payload=json.dumps(payload)
        )
        result = json.loads(response["Payload"].read())

        # Check for Lambda function errors (AWS returns StatusCode=200 for invocation success,
        # but function errors are indicated by errorMessage in the payload)
        if "errorMessage" in result:
            error_type = result.get("errorType", "Unknown")
            error_msg = result["errorMessage"]
            raise IDPProcessingError(
                f"Test runner execution failed ({error_type}): {error_msg}"
            )
        if response.get("StatusCode", 200) != 200:
            raise IDPProcessingError(
                f"Test runner invocation failed with status {response['StatusCode']}"
            )

        batch_id = result["testRunId"]
        report("run_started", test_run_id=batch_id)

        # Step 3: the run's document ids, `<test run id>/<file>`. Paginated: a single
        # listing stops at 1000 keys, and these ids are what a monitor waits for. The
        # run has started by now, so a listing that fails is reported and the run is
        # still returned; its documents can be read from the run's record.
        s3_client = boto3.client("s3", region_name=region)
        document_ids: List[str] = []
        try:
            paginator = s3_client.get_paginator("list_objects_v2")
            for page in paginator.paginate(
                Bucket=test_set_bucket, Prefix=f"{test_set}/input/"
            ):
                for obj in page.get("Contents", []):
                    key = obj["Key"]
                    if not key.endswith("/"):
                        filename = key.split("/")[-1]
                        document_ids.append(f"{batch_id}/{filename}")
        except Exception as exc:
            logger.warning("Could not get document IDs from test set: %s", exc)
            report("document_ids_failed", error=str(exc))
            document_ids = []

        queued = result.get("filesCount", len(document_ids))
        # With a file limit the runner queues only that many of the listed files.
        if number_of_files is not None and len(document_ids) > queued:
            document_ids = document_ids[:queued]

        return {
            "batch_id": batch_id,
            "document_ids": document_ids,
            "queued": queued,
            "uploaded": 0,
            "failed": 0,
            "source": f"test-set:{test_set}",
            "output_prefix": test_set,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def reprocess(
        self,
        step: Union[str, RerunStep] = RerunStep.BEGINNING,
        document_ids: Optional[List[str]] = None,
        batch_id: Optional[str] = None,
        *,
        skip: Sequence[Union[str, RerunStep]] = (),
        version: Optional[str] = None,
        revision: Optional[int] = None,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchReprocessResult:
        """Process existing documents again, starting at a step.

        The stack's reprocess resolver does the work for each document: it
        checks that the document can start at the step, clears the outputs the
        run will produce again and queues it. A document that cannot be
        processed again does not stop the others: it is reported in
        ``results`` (and ``failed_documents``) with the reason.

        Args:
            step: The step to start at: a ``RerunStep`` or its value
                (``beginning``, ``ocr``, ``classification``, ``extraction``,
                ``assessment``, ``policy_rule_validation``, ``summarization``,
                ``evaluation``, or ``resume`` for the first step with no output)
            document_ids: List of document IDs to reprocess
            batch_id: Batch ID (will reprocess all documents in batch)
            skip: Optional steps to leave out of the run (``assessment``,
                ``policy_rule_validation``, ``summarization``, ``evaluation``)
            version: Configuration profile to process the documents under
            revision: Revision of that profile
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            BatchReprocessResult with the counts and one result per document

        Raises:
            IDPConfigurationError: neither ``document_ids`` nor ``batch_id``
            IDPValidationError: ``step`` or ``skip`` names no such step
            IDPResourceNotFoundError: the batch does not exist, or the stack
                has no reprocess resolver output
            ReprocessRefusedError: the server refused the request as a whole
            IDPProcessingError: the request failed
        """
        from idp_sdk._core import reprocess as server

        name = self._client._require_stack(stack_name)
        start = server.step_value(step)
        skipped = server.skip_values(skip)

        if not document_ids and not batch_id:
            raise IDPConfigurationError("Must specify either document_ids or batch_id")

        if batch_id and not document_ids:
            document_ids = self.get_document_ids(batch_id, stack_name=name)

        try:
            results = server.reprocess(
                name,
                self._client._region,
                list(document_ids or []),
                start,
                skipped,
                version=version,
                revision=revision,
            )
        except IDPError:
            raise
        except Exception as e:
            raise IDPProcessingError(f"Reprocess failed: {e}") from e

        not_queued = [result for result in results if not result.queued]
        return BatchReprocessResult(
            documents_queued=len(results) - len(not_queued),
            documents_failed=len(not_queued),
            failed_documents=[
                {
                    "object_key": result.document_id,
                    "error": result.message or result.reason or result.status,
                    "status": result.status,
                    "reason": result.reason or "",
                }
                for result in not_queued
            ],
            step=RerunStep(start),
            results=results,
        )

    def rerun(
        self,
        step: Union[str, RerunStep] = RerunStep.BEGINNING,
        document_ids: Optional[List[str]] = None,
        batch_id: Optional[str] = None,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchReprocessResult:
        """Deprecated: Use reprocess() instead."""
        import warnings

        warnings.warn(
            "rerun() is deprecated, use reprocess() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.reprocess(
            step=step,
            document_ids=document_ids,
            batch_id=batch_id,
            stack_name=stack_name,
            **kwargs,
        )

    def get_document_ids(
        self,
        batch_id: str,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> List[str]:
        """Get all document IDs belonging to a batch.

        Useful for pre-fetching a document count before a confirmation prompt
        without triggering the full reprocess pipeline.

        Args:
            batch_id: Batch identifier
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            List of document object keys (S3 keys) in the batch

        Raises:
            IDPResourceNotFoundError: If the batch does not exist
            IDPProcessingError: On unexpected errors
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)

        try:
            processor = BatchProcessor(stack_name=name, region=self._client._region)
            batch_info = processor.get_batch_info(batch_id)

            if not batch_info:
                raise IDPResourceNotFoundError(f"Batch not found: {batch_id}")

            return batch_info.get("document_ids", [])
        except IDPResourceNotFoundError:
            raise
        except Exception as e:
            raise IDPProcessingError(
                f"Failed to get document IDs for batch {batch_id}: {e}"
            ) from e

    def get_status(
        self,
        batch_id: str,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchStatus:
        """Get status of a batch.

        Args:
            batch_id: Batch identifier
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            BatchStatus with batch processing information
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)
        processor = BatchProcessor(stack_name=name, region=self._client._region)

        batch_info = processor.get_batch_info(batch_id)
        if not batch_info:
            raise IDPResourceNotFoundError(f"Batch not found: {batch_id}")

        document_ids = batch_info["document_ids"]
        batch_started_at = _batch_started_at(batch_info)

        # A test run that ended before its file copier listed any file would
        # otherwise be watched forever, with no document to settle.
        if (
            batch_info.get("test_run")
            and not document_ids
            and _test_run_has_ended(batch_info)
        ):
            error = batch_info.get("test_run_error")
            raise IDPProcessingError(
                f"Test run {batch_id} ended with status "
                f"{batch_info.get('test_run_status')} before any document was "
                "queued" + (f": {error}" if error else "")
            )

        return self._status_of(
            name, processor, batch_id, document_ids, batch_started_at
        )

    def get_documents_status(
        self,
        document_ids: Sequence[str],
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchStatus:
        """Status of the named documents, in the shape :meth:`get_status` returns.

        For a caller that holds document ids rather than a batch id, such as
        ``idp-cli status --document-id``. A document id is its key in the input
        bucket (``<batch id>/<file>`` for a document ``process`` submitted), and it
        is never read as a batch id: :meth:`get_status` does that, and reports
        ``Batch not found`` for a document id.

        When a document belongs to a batch ``process`` submitted, the batch's
        submission time is read too, so a document whose tracking record has not
        been written yet reads as queued, as it does in :meth:`get_status`, rather
        than as failed. That read is best effort: without it the document's status
        is reported as found.

        Args:
            document_ids: Document identifiers (S3 keys in the input bucket)
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            BatchStatus whose ``batch_id`` is the single document id, or the ids
            joined with commas, and whose documents are the named ones

        Raises:
            IDPConfigurationError: No document id was given.
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        ids = [str(d) for d in document_ids if str(d)]
        if not ids:
            raise IDPConfigurationError("No document id was given")
        name = self._client._require_stack(stack_name)
        processor = BatchProcessor(stack_name=name, region=self._client._region)
        return self._status_of(
            name,
            processor,
            ",".join(ids),
            ids,
            _documents_started_at(processor, ids),
        )

    def _status_of(
        self,
        name: str,
        processor,
        label: str,
        document_ids: Sequence[str],
        batch_started_at: Optional[datetime],
    ) -> BatchStatus:
        """The BatchStatus of ``document_ids``, labelled ``label``."""
        from idp_sdk._core.progress_monitor import ProgressMonitor

        monitor = ProgressMonitor(
            stack_name=name, resources=processor.resources, region=self._client._region
        )
        # The submission time is what lets the monitor tell a document whose
        # QueueSender row has not landed yet from one that will never have a row.
        # Without it every poll in the first seconds after an upload reports the
        # batch complete-and-failed; see NOT_FOUND_GRACE_SECONDS.
        status_data = monitor.get_batch_status(
            list(document_ids), batch_started_at=batch_started_at
        )
        stats = monitor.calculate_statistics(status_data)

        documents = []
        # Every bucket the monitor fills, derived from the enum so a bucket added
        # there cannot be dropped here: `awaiting_review` was the one a hand-typed
        # list would have lost, taking its documents out of `documents` while the
        # counts still included them.
        for category in [bucket.value for bucket in DocumentBucket]:
            for doc in status_data.get(category, []):
                start_time = doc.get("start_time") or None
                end_time = doc.get("end_time") or None
                if start_time == "":
                    start_time = None
                if end_time == "":
                    end_time = None
                documents.append(
                    DocumentStatus(
                        document_id=doc.get("document_id", ""),
                        status=doc.get("status", "UNKNOWN"),
                        start_time=start_time,
                        end_time=end_time,
                        duration_seconds=doc.get("duration"),
                        num_pages=doc.get("num_pages"),
                        num_sections=doc.get("num_sections"),
                        error=doc.get("error"),
                        review=ReviewInfo.from_lookup(doc.get("review")),
                        review_status=(doc.get("review") or {}).get("status"),
                        # The bucket the monitor chose, carried on the document
                        # rather than left implicit in the aggregate counts. For
                        # a NOT_FOUND document inside the grace window it is the
                        # only record that the monitor read it as queued: its
                        # `status` still says NOT_FOUND, which any consumer
                        # re-deriving a bucket reads as a failure, so the counts
                        # here and the counts a consumer computes would disagree
                        # about the same document.
                        bucket=DocumentBucket(category),
                    )
                )

        return BatchStatus(
            batch_id=label,
            documents=documents,
            total=stats.get("total", len(documents)),
            completed=stats.get("completed", 0),
            failed=stats.get("failed", 0),
            in_progress=stats.get("running", 0),
            queued=stats.get("queued", 0),
            awaiting_review=stats.get("awaiting_review", 0),
            success_rate=stats.get("success_rate", 0.0) / 100.0,
            all_complete=stats.get("all_complete", False),
        )

    def list(
        self,
        limit: int = 10,
        next_token: Optional[str] = None,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchListResult:
        """List recent batch processing jobs.

        Args:
            limit: Maximum number of batches to return
            next_token: Pagination token from previous request
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            BatchListResult with batches and optional next_token
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)
        processor = BatchProcessor(stack_name=name, region=self._client._region)
        result = processor.list_batches(limit=limit, next_token=next_token)

        batches = [
            BatchInfo(
                batch_id=b["batch_id"],
                document_ids=b["document_ids"],
                queued=b.get("queued", 0),
                failed=b.get("failed", 0),
                timestamp=b.get("timestamp", ""),
            )
            for b in result["batches"]
        ]

        return BatchListResult(
            batches=batches,
            count=result["count"],
            next_token=result.get("next_token"),
        )

    def download_results(
        self,
        batch_id: str,
        output_dir: str,
        file_types: Optional[List[str]] = None,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchDownloadResult:
        """Download processing results from OutputBucket.

        Args:
            batch_id: Batch identifier
            output_dir: Local directory to save results
            file_types: List of file types to download
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            BatchDownloadResult with download statistics
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)
        processor = BatchProcessor(stack_name=name, region=self._client._region)

        types_list = file_types or ["all"]
        if "all" in types_list:
            # "review" brings <document>/review/status.json (review queues).
            types_list = ["pages", "sections", "summary", "evaluation", "review"]

        result = processor.download_batch_results(
            batch_id=batch_id, output_dir=output_dir, file_types=types_list
        )

        return BatchDownloadResult(
            files_downloaded=result.get("files_downloaded", 0),
            documents_downloaded=result.get("documents_downloaded", 0),
            output_dir=result.get("output_dir", output_dir),
        )

    def list_versions(
        self,
        document_id: str,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """List processing-run versions for a document, newest first.

        Args:
            document_id: The document's S3 object key (its tracking id)
            stack_name: Optional stack name override

        Returns:
            List of run records (dicts with RunId, CompletionTime,
            ConfigVersion, FileCount, ManifestUri, ...).

        Raises:
            IDPResourceNotFoundError: If the stack's tracking table cannot be
                resolved
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)
        processor = BatchProcessor(stack_name=name, region=self._client._region)
        return processor.list_document_versions(document_id)

    def download_version(
        self,
        document_id: str,
        run_id: str,
        output_dir: str,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchDownloadResult:
        """Download the exact output bytes of a specific document version.

        Uses the run's manifest to fetch each output object by its pinned S3
        VersionId, so the download reflects that run even if later runs have
        overwritten the objects.

        Args:
            document_id: The document's S3 object key
            run_id: Run identifier (from list_versions)
            output_dir: Local directory to save results
            stack_name: Optional stack name override

        Returns:
            BatchDownloadResult with download statistics

        Raises:
            ValueError: The run has no manifest, which S3 reports as NoSuchKey, or
                as AccessDenied to a caller that may read the bucket's objects but
                not list them. Any other S3 error is raised as it is.
        """
        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)
        processor = BatchProcessor(stack_name=name, region=self._client._region)
        result = processor.download_version_results(
            document_id=document_id, run_id=run_id, output_dir=output_dir
        )
        return BatchDownloadResult(
            files_downloaded=result.get("files_downloaded", 0),
            documents_downloaded=1,
            output_dir=result.get("output_dir", output_dir),
        )

    def download_sources(
        self,
        batch_id: str,
        output_dir: str,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> BatchDownloadResult:
        """Download original source files from InputBucket for all documents in a batch.

        Args:
            batch_id: Batch identifier
            output_dir: Local directory to save source files
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            BatchDownloadResult with download statistics
        """
        import os

        import boto3

        from idp_sdk._core.batch_processor import BatchProcessor

        name = self._client._require_stack(stack_name)
        resources = self._client._get_stack_resources(name)
        input_bucket = resources["InputBucket"]

        processor = BatchProcessor(stack_name=name, region=self._client._region)
        batch_info = processor.get_batch_info(batch_id)
        if not batch_info:
            raise IDPResourceNotFoundError(f"Batch not found: {batch_id}")

        document_ids = batch_info["document_ids"]
        s3_client = boto3.client("s3", region_name=self._client._region)

        os.makedirs(output_dir, exist_ok=True)
        files_downloaded = 0

        try:
            for doc_id in document_ids:
                local_path = os.path.join(output_dir, doc_id)
                local_dir = os.path.dirname(local_path)
                os.makedirs(local_dir, exist_ok=True)

                s3_client.download_file(
                    Bucket=input_bucket, Key=doc_id, Filename=local_path
                )
                files_downloaded += 1

            return BatchDownloadResult(
                files_downloaded=files_downloaded,
                documents_downloaded=files_downloaded,
                output_dir=output_dir,
            )
        except Exception as e:
            raise IDPProcessingError(f"Failed to download sources: {e}") from e

    def delete_documents(
        self,
        batch_id: Optional[str] = None,
        pattern: Optional[str] = None,
        status_filter: Optional[str] = None,
        stack_name: Optional[str] = None,
        dry_run: bool = False,
        continue_on_error: bool = True,
        **kwargs,
    ) -> BatchDeletionResult:
        """Permanently delete documents and their associated data.

        Specify either ``batch_id`` or ``pattern`` to select documents.

        Args:
            batch_id: Batch identifier. Selects documents **under** that batch —
                the id is matched as a leading path segment, so ``batch-1`` selects
                ``batch-1/a.pdf`` and not ``batch-10/b.pdf``. For substring or
                wildcard selection pass ``pattern`` instead, where the breadth is
                visible in what you wrote.
            pattern: Wildcard pattern to match document keys (e.g. ``"batch-123/*.pdf"``)
            status_filter: Only delete documents whose current status is exactly
                this value. Must be one of
                ``idp_common.models.DOCUMENT_STATUS_VALUES`` (e.g. ``'FAILED'``,
                ``'COMPLETED'``, ``'QUEUED'``); a document still being processed
                carries the name of its current step, such as ``'OCR'`` or
                ``'EXTRACTING'``. Any other value raises
                :class:`IDPConfigurationError`, because it could only ever select
                nothing.
            stack_name: Optional stack name override
            dry_run: If True, only simulate deletion without actually deleting
            continue_on_error: If True, continue deleting other documents if one fails
            **kwargs: Additional parameters

        Returns:
            BatchDeletionResult with deletion statistics
        """
        import boto3

        from idp_common.delete_documents import (
            delete_documents,
            get_documents_by_batch,
            get_documents_by_pattern,
        )

        if not batch_id and not pattern:
            raise IDPConfigurationError("Must specify either batch_id or pattern")
        if batch_id and pattern:
            raise IDPConfigurationError("Cannot specify both batch_id and pattern")
        if status_filter and status_filter not in DOCUMENT_STATUS_VALUES:
            # No tracking record carries any other value, so the scan would match
            # nothing and the call would report zero deletions as a success.
            raise IDPConfigurationError(
                f"Unknown status_filter {status_filter!r}: a document's status is "
                f"one of {', '.join(DOCUMENT_STATUS_VALUES)}. A document still being "
                "processed carries the name of its current step (e.g. OCR, "
                "EXTRACTING), not PROCESSING"
            )

        name = self._client._require_stack(stack_name)
        resources = self._client._get_stack_resources(name)

        input_bucket = resources.get("InputBucket")
        output_bucket = resources.get("OutputBucket")
        documents_table_name = resources.get("DocumentsTable")

        if not input_bucket or not output_bucket or not documents_table_name:
            raise IDPResourceNotFoundError(
                "Required resources not found: InputBucket, OutputBucket, or DocumentsTable"
            )

        dynamodb = boto3.resource("dynamodb", region_name=self._client._region)
        tracking_table = dynamodb.Table(documents_table_name)
        s3_client = boto3.client("s3", region_name=self._client._region)
        from idp_sdk.operations.document import _review_store, _section_vector_index

        review_store = _review_store(resources, self._client._region)

        try:
            if pattern:
                document_ids = get_documents_by_pattern(
                    tracking_table=tracking_table,
                    pattern=pattern,
                    status_filter=status_filter,
                )
            else:
                document_ids = get_documents_by_batch(
                    tracking_table=tracking_table,
                    batch_id=batch_id,
                    status_filter=status_filter,
                )

            if not document_ids:
                return BatchDeletionResult(
                    success=True,
                    deleted_count=0,
                    failed_count=0,
                    total_count=0,
                    dry_run=dry_run,
                    results=[],
                )

            result = delete_documents(
                object_keys=document_ids,
                tracking_table=tracking_table,
                s3_client=s3_client,
                input_bucket=input_bucket,
                output_bucket=output_bucket,
                dry_run=dry_run,
                continue_on_error=continue_on_error,
                review_store=review_store,
                section_vector_index_arn=_section_vector_index(
                    resources, name, self._client._region
                ),
            )

            single_results = [
                DocumentDeletionResult(
                    success=r.get("success", False),
                    object_key=r.get("object_key", ""),
                    deleted=r.get("deleted", {}),
                    errors=r.get("errors", []),
                )
                for r in result.get("results", [])
            ]

            return BatchDeletionResult(
                success=result.get("success", False),
                deleted_count=result.get("deleted_count", 0),
                failed_count=result.get("failed_count", 0),
                total_count=result.get("total_count", 0),
                dry_run=result.get("dry_run", dry_run),
                results=single_results,
            )
        except Exception as e:
            raise IDPProcessingError(f"Batch deletion failed: {e}") from e

    def get_results(
        self,
        batch_id: str,
        section_id: int = 1,
        limit: int = 10,
        next_token: Optional[str] = None,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Get extracted metadata and fields for all documents in a batch.

        Args:
            batch_id: Batch identifier
            section_id: Section number within documents (default: 1)
            limit: Maximum documents to return per page (default: 10)
            next_token: Pagination token from previous request
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            Dictionary with batch metadata and paginated documents
        """
        import base64

        from idp_sdk._core.batch_processor import BatchProcessor
        from idp_sdk._core.progress_monitor import ProgressMonitor

        name = self._client._require_stack(stack_name)
        batch_processor = BatchProcessor(stack_name=name, region=self._client._region)
        monitor = ProgressMonitor(
            stack_name=name,
            resources=batch_processor.resources,
            region=self._client._region,
        )

        batch_info = batch_processor.get_batch_info(batch_id)
        if not batch_info:
            raise IDPResourceNotFoundError(f"Batch not found: {batch_id}")

        document_ids = batch_info.get("document_ids", [])
        total_in_batch = len(document_ids)

        # Parse pagination token
        offset = 0
        if next_token:
            try:
                decoded = base64.b64decode(next_token).decode("utf-8")
                offset = int(decoded)
            except Exception:
                offset = 0

        # Get paginated document slice
        page_docs = document_ids[offset : offset + limit]
        has_more = offset + limit < total_in_batch

        # Retrieve metadata for each document
        import boto3

        s3_client = boto3.client("s3", region_name=self._client._region)
        output_bucket = batch_processor.resources.get("OutputBucket")

        documents = [
            self._get_document_metadata(
                monitor=monitor,
                s3_client=s3_client,
                output_bucket=output_bucket,
                doc_id=doc_id,
                section_id=section_id,
            )
            for doc_id in page_docs
        ]

        result = {
            "batch_id": batch_id,
            "section_id": section_id,
            "count": len(documents),
            "total_in_batch": total_in_batch,
            "documents": documents,
        }

        # Add pagination token if more results exist
        if has_more:
            next_offset = offset + limit
            result["next_token"] = base64.b64encode(
                str(next_offset).encode("utf-8")
            ).decode("utf-8")

        return result

    def get_document_results(
        self,
        document_id: str,
        section_id: int = 1,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Get extracted metadata and fields for a single document by its id.

        Unlike :meth:`get_results`, no batch id is needed: the document id (the
        S3 object key of the source document) is also the prefix of its results
        in the output bucket, so the document is addressed directly. An
        ``s3://`` URI pointing at the document's output prefix (e.g. the
        ``idp_raw_ref`` emitted to post-processing hook consumers) is also
        accepted — its key part is used as the document id.

        Args:
            document_id: Document identifier (S3 object key of the source
                document), or an ``s3://`` URI whose key is the document id
            section_id: Section number within the document (default: 1)
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            Dictionary with the document's metadata: document_id,
            document_class, fields, confidence, page_count, status
        """
        import boto3

        from idp_sdk._core.batch_processor import BatchProcessor
        from idp_sdk._core.progress_monitor import ProgressMonitor

        name = self._client._require_stack(stack_name)
        batch_processor = BatchProcessor(stack_name=name, region=self._client._region)
        monitor = ProgressMonitor(
            stack_name=name,
            resources=batch_processor.resources,
            region=self._client._region,
        )
        s3_client = boto3.client("s3", region_name=self._client._region)
        output_bucket = batch_processor.resources.get("OutputBucket")

        doc_id = self._document_id_from_ref(document_id=document_id)
        return self._get_document_metadata(
            monitor=monitor,
            s3_client=s3_client,
            output_bucket=output_bucket,
            doc_id=doc_id,
            section_id=section_id,
        )

    @staticmethod
    def _document_id_from_ref(document_id: str) -> str:
        """Normalize a document reference to a bare document id.

        Accepts either a bare document id (S3 object key) or an ``s3://``
        URI pointing at the document's output prefix. The URI is parsed with a
        plain string split — never ``urllib.parse.urlparse``, which treats
        ``#`` in keys (e.g. ``Report_#2.pdf``) as a fragment delimiter and
        silently truncates them.

        Args:
            document_id: Bare document id or ``s3://bucket/<document_id>[/]``

        Returns:
            The bare document id, without any trailing slash.
        """
        if document_id.startswith("s3://"):
            parts = document_id[len("s3://") :].split("/", 1)
            if len(parts) < 2 or not parts[1]:
                raise ValueError(
                    f"Invalid document reference: {document_id}. "
                    "Expected s3://bucket/<document_id>"
                )
            document_id = parts[1]
        return document_id.rstrip("/")

    def _get_document_metadata(
        self,
        monitor: Any,
        s3_client: Any,
        output_bucket: Optional[str],
        doc_id: str,
        section_id: int,
    ) -> Dict[str, Any]:
        """Retrieve status and extracted metadata for one document.

        Reads ``<doc_id>/sections/<section_id>/result.json`` from the output
        bucket when the document has completed processing. Shared by
        :meth:`get_results` (per batch document) and
        :meth:`get_document_results` (single document).

        Args:
            monitor: ProgressMonitor for the stack (document status lookup)
            s3_client: boto3 S3 client
            output_bucket: Name of the stack's output bucket
            doc_id: Document identifier (S3 object key)
            section_id: Section number within the document

        Returns:
            Dictionary with document_id, document_class, fields, confidence,
            page_count, and status (ERROR status if retrieval failed).
        """
        import json

        try:
            # Get status
            status_data = monitor.get_batch_status([doc_id])
            status = _single_document_status(status_data)
            # A rejected document (review queues) sits in the failed bucket but
            # has results; report it as REJECTED, never collapsed to FAILED.
            entries = [
                d
                for bucket in status_data.values()
                if isinstance(bucket, list)
                for d in bucket
            ]
            if any(
                d.get("status") == "REJECTED" for d in entries if isinstance(d, dict)
            ):
                status = "REJECTED"
            review = next(
                (
                    d.get("review")
                    for d in entries
                    if isinstance(d, dict) and d.get("review")
                ),
                None,
            )
            # Caller-supplied attributes snapshotted at intake (#1851).
            attributes = next(
                (
                    d.get("attributes")
                    for d in entries
                    if isinstance(d, dict) and d.get("attributes")
                ),
                None,
            )

            # Try to get results.json from S3
            document_class = None
            fields = None
            confidence = None
            page_count = None

            if status in ("COMPLETED", "REJECTED"):
                try:
                    s3_key = f"{doc_id}/sections/{section_id}/result.json"
                    response = s3_client.get_object(Bucket=output_bucket, Key=s3_key)
                    result_data = json.loads(response["Body"].read())

                    document_class = result_data.get("document_class", {}).get("type")
                    inference = result_data.get("inference_result", {})
                    fields = {
                        k: v
                        for k, v in inference.items()
                        if k not in ["metadata", "explainability_info"]
                    }

                    # Extract confidence from explainability_info - nested structure
                    explainability = result_data.get("explainability_info", [])
                    if explainability:
                        confidence = {}

                        def confidence_of(val):
                            """Mirror one explainability node's shape.

                            Lists are mirrored as lists so a list attribute's
                            per-row confidence survives instead of being dropped
                            — including a multi-instance class (#715), whose
                            entire result sits under one `instances` list and
                            which would otherwise report NO confidence at all.
                            """
                            if isinstance(val, dict):
                                if "confidence" in val:
                                    return val["confidence"]
                                return {k: confidence_of(v) for k, v in val.items()}
                            if isinstance(val, list):
                                return [confidence_of(v) for v in val]
                            return None

                        def extract_confidences(obj, target_dict):
                            for key, val in obj.items():
                                if isinstance(val, (dict, list)):
                                    target_dict[key] = confidence_of(val)

                        for item in explainability:
                            extract_confidences(item, confidence)

                    page_count = len(
                        result_data.get("split_document", {}).get("page_indices", [])
                    )
                except Exception as e:
                    logger.warning(f"Could not read results.json for {doc_id}: {e}")

            result = {
                "document_id": doc_id,
                "document_class": document_class,
                "fields": fields,
                # Multi-instance classes (#715) return one entry per document
                # found in the section; None for a single-record class. Additive
                # — `fields` still carries the raw shape.
                "instances": _section_instances(fields),
                "confidence": confidence,
                "page_count": page_count,
                "status": status,
                # in_review / complete / rejected (review queues); None if never routed.
                "review_status": (review or {}).get("status"),
            }
            # Only when the document carries any, so a result for a document
            # uploaded without attributes has exactly the keys it always had.
            if attributes:
                result["attributes"] = attributes
            return result
        except Exception as e:
            logger.warning(f"Error retrieving metadata for {doc_id}: {e}")
            return {
                "document_id": doc_id,
                "document_class": None,
                "fields": None,
                "instances": None,
                "confidence": None,
                "page_count": None,
                "status": "ERROR",
            }

    def get_confidence(
        self,
        batch_id: str,
        section_id: int = 1,
        limit: int = 10,
        next_token: Optional[str] = None,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Get confidence scores and quality metrics for all documents in a batch.

        Args:
            batch_id: Batch identifier
            section_id: Section number (default: 1)
            limit: Maximum documents to return (default: 10)
            next_token: Pagination token from previous request
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            Dictionary with batch confidence data and paginated documents
        """
        import base64

        from idp_sdk._core.assessment_analyzer import AssessmentAnalyzer
        from idp_sdk._core.batch_processor import BatchProcessor
        from idp_sdk._core.progress_monitor import ProgressMonitor

        name = self._client._require_stack(stack_name)
        batch_processor = BatchProcessor(stack_name=name, region=self._client._region)
        analyzer = AssessmentAnalyzer(stack_name=name, region=self._client._region)
        monitor = ProgressMonitor(
            stack_name=name,
            resources=batch_processor.resources,
            region=self._client._region,
        )

        batch_info = batch_processor.get_batch_info(batch_id)
        if not batch_info:
            raise IDPResourceNotFoundError(f"Batch not found: {batch_id}")

        document_ids = batch_info.get("document_ids", [])
        total_in_batch = len(document_ids)

        # Parse pagination token
        offset = 0
        if next_token:
            try:
                decoded = base64.b64decode(next_token).decode("utf-8")
                offset = int(decoded)
            except Exception:
                offset = 0

        # Get paginated document slice
        page_docs = document_ids[offset : offset + limit]
        has_more = offset + limit < total_in_batch

        # Retrieve confidence scores for each document. The submission time is
        # passed for the same reason `get_status` passes it: without it a document
        # whose tracking row has not landed yet reads FAILED instead of QUEUED.
        started_at = _batch_started_at(batch_info)
        documents = []

        for doc_id in page_docs:
            try:
                # The status comes from the tracking record whether or not the
                # assessment file exists, so a document with no confidence yet
                # reports where it actually is (QUEUED, RUNNING, FAILED, ...).
                # It used to report PROCESSING, which is not a status any
                # document carries.
                status = _single_document_status(
                    monitor.get_batch_status([doc_id], batch_started_at=started_at)
                )
                try:
                    confidence_data = analyzer.get_confidence(doc_id, section_id)
                except FileNotFoundError:
                    confidence_data = {}

                attributes = confidence_data.get("attributes", {})
                documents.append(
                    {
                        "document_id": doc_id,
                        "attributes": attributes,
                        "status": status,
                    }
                )
            except Exception as e:
                logger.warning(f"Error retrieving confidence for {doc_id}: {e}")
                documents.append(
                    {
                        "document_id": doc_id,
                        "attributes": {},
                        "status": "ERROR",
                    }
                )

        result = {
            "batch_id": batch_id,
            "section_id": section_id,
            "count": len(documents),
            "total_in_batch": total_in_batch,
            "documents": documents,
        }

        # Add pagination token if more results exist
        if has_more:
            next_offset = offset + limit
            result["next_token"] = base64.b64encode(
                str(next_offset).encode("utf-8")
            ).decode("utf-8")

        return result

    def stop_workflows(
        self,
        stack_name: Optional[str] = None,
        skip_purge: bool = False,
        skip_stop: bool = False,
        **kwargs,
    ) -> StopWorkflowsResult:
        """Stop all running workflows for a stack.

        Args:
            stack_name: Optional stack name override
            skip_purge: Skip purging the queue
            skip_stop: Skip stopping executions
            **kwargs: Additional parameters

        Returns:
            StopWorkflowsResult with stop statistics
        """
        from idp_sdk._core.stop_workflows import WorkflowStopper

        name = self._client._require_stack(stack_name)
        stopper = WorkflowStopper(stack_name=name, region=self._client._region)
        results = stopper.stop_all(skip_purge=skip_purge, skip_stop=skip_stop)

        # Enhancement 6: Map raw stopper dict into typed nested Pydantic models
        exec_raw = results.get("executions_stopped") or {}
        abort_raw = results.get("documents_aborted") or {}

        return StopWorkflowsResult(
            executions_stopped=ExecutionsStoppedResult(
                total_stopped=exec_raw.get("total_stopped", 0),
                total_failed=exec_raw.get("total_failed", 0),
                remaining=exec_raw.get("remaining", 0),
                error=exec_raw.get("error"),
            )
            if exec_raw
            else None,
            documents_aborted=DocumentsAbortedResult(
                documents_aborted=abort_raw.get("documents_aborted", 0),
                documents_failed=abort_raw.get("documents_failed", 0),
                documents_moved_on=abort_raw.get("documents_moved_on", 0),
                error=abort_raw.get("error"),
            )
            if abort_raw
            else None,
            queue_purged=not skip_purge,
        )
