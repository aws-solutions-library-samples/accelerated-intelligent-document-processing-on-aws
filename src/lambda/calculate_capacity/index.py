# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Updated: 2024-10-17 16:31 - OCR quota fix

import json
import logging
import os
import time
import boto3

# `Attr` is imported by name rather than reached as
# `boto3.dynamodb.conditions.Attr`. That attribute path exists only because
# creating a `dynamodb` *resource* imports the subpackage as a side effect, so the
# metering scan's filter expression was relying on a neighbouring line having run
# first, and would raise `AttributeError` if that resource were replaced by a
# cached client. Kept in this first import block deliberately: the imports further
# down sit below module-level statements and are pinned at four `E402` findings in
# `scripts/lint_debt.json`, so adding a fifth there would fail
# `make check-lint-debt`.
from boto3.dynamodb.conditions import Attr
from datetime import datetime, timedelta
from log_sanitizer import sanitize_event_for_logging
from validation import (
    ValidationError,
    get_validated_env_vars,
    normalize_capacity_input,
    sanitize_json_input,
    validate_capacity_input,
)

# Every message goes through the logger so the stack's LogLevel parameter, passed
# as LOG_LEVEL, decides what reaches CloudWatch.
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Cache for processing times to avoid repeated DynamoDB queries. Keyed by the
# pattern AND the resolved history window, because the analysis is a function of
# both: a container serves every caller, so an entry keyed by pattern alone handed
# one request's window to the next caller. Each entry carries its own expiry.
_processing_times_cache = {}
CACHE_DURATION_SECONDS = 300  # 5 minutes
from decimal import Decimal
from typing import Any, Dict

import boto3
from botocore.exceptions import BotoCoreError, ClientError

# Latency spread past which the plan advises queuing or load balancing, as a
# multiple of the typical processing time. Deliberately a fixed constant rather
# than one of the `RECOMMENDATION_*` environment variables, for two reasons.
#
# It gates advice, not arithmetic: crossing it appends one sentence to the
# recommendation list and moves no quota figure, so a reader who disagrees with
# the threshold loses a suggestion rather than getting a wrong number. Every
# `RECOMMENDATION_*` variable in this module is by contrast *required* and
# raises when unset (see the page-threshold read below), because each of those
# does feed a reported figure. Making this one configurable in that style would
# add a required variable that has to be wired in `template.yaml` before any
# deployed stack could generate recommendations at all; giving it a default
# instead would make it the only soft one of the group.
#
# The value is a judgement, not a measurement. `calculate_latency_distribution`
# derives the factor as `complexity * (1 + max(0, utilization - 1) * 0.5)`, so
# with ordinary complexity it reaches 3.0 only once demand is several times
# capacity — by which point the tail, not the mean, is what an operator feels,
# and queuing is the response that helps. Below it the spread is generally
# covered by the 10% buffer already applied to every quota figure.
HIGH_LATENCY_VARIANCE_FACTOR = 3.0

# Prose for the `dataSource` a plan was built from, used in the headline
# recommendation. Every value this module can put into that field has an entry,
# and the set is closed by a test rather than by inspection: the derivation in
# `test_capacity_arithmetic.py` walks this file for the three shapes that assign
# it — a `data_source` assignment, a `"dataSource"` entry in a dict literal, and
# the default of a `.get("dataSource", ...)` — and fails if the two sets differ
# in either direction. That makes a newly added source a red gate rather than a
# row that quietly reads "unknown", and it also refuses a key kept here with
# nothing able to produce it, which is the state the sole recognised value was
# in: the mapping knew only `"environment_config"`, which nothing assigns, so
# every reachable plan — including one built entirely from measured document
# timestamps — described its own provenance as unknown.
#
# A value from outside this module still has to render, because the caller
# supplies the distribution dict and the recommendations are advisory; the
# fallback below names the unrecognised value instead of flattening it to
# "unknown", so it can be traced back to whatever produced it.
DATA_SOURCE_DESCRIPTIONS = {
    "document_timestamps": "measured document timestamps",
    "real_lambda_durations": "measured Lambda durations",
    "no_demand": "no configured processing demand",
    "unknown": "a source the measurement step did not report",
}


def convert_decimal_to_float(obj):
    """Convert DynamoDB Decimal types to Python float/int for JSON serialization and math operations."""
    if isinstance(obj, Decimal):
        # Convert to int if it's a whole number, otherwise float
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    elif isinstance(obj, dict):
        return {k: convert_decimal_to_float(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [convert_decimal_to_float(item) for item in obj]
    return obj


# Error codes that mean "slow down" rather than "this request is wrong".
# Service Quotas itself answers `TooManyRequestsException`.
THROTTLING_ERROR_CODES = frozenset(
    {"Throttling", "ThrottlingException", "TooManyRequestsException", "RequestLimitExceeded"}
)


def caller_safe_detail(error):
    """What of an exception may be shown on the plan the caller reads.

    A ``ValueError`` here is a message written for the operator (a missing setting,
    no processed documents, a document type with no page data), so its text is kept.
    For an AWS error only the error code is kept: the message of a refusal names
    this function's assumed role and the account. Anything else is a fault in this
    code, reported by its class name. The full text is logged by the caller.
    """
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code") or "ClientError"
        return f"an AWS call returned {code}"
    return f"an unexpected {type(error).__name__}"


def retry_with_backoff(func, max_retries=3, base_delay=1):
    """Retry function with exponential backoff for API rate limiting."""
    for attempt in range(max_retries):
        try:
            return func()
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', '')
            if error_code in THROTTLING_ERROR_CODES:
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt)
                    logger.info(f"⏳ Rate limited, retrying in {delay}s (attempt {attempt + 1}/{max_retries})")
                    time.sleep(delay)
                    continue
            raise e
        except Exception as e:
            if attempt < max_retries - 1:
                delay = base_delay * (2 ** attempt)
                logger.info(f"⏳ API error, retrying in {delay}s (attempt {attempt + 1}/{max_retries}): {e}")
                time.sleep(delay)
                continue
            raise e
    return None


def get_real_latency_metrics(pattern, latency_metrics_hours=None):
    """Get processing times from recent processed documents' metering data.

    Uses the actual metering data structure from DynamoDB with Metering attribute.
    Estimates processing time from gb_seconds (Lambda GB-seconds = memory_gb * time_seconds).

    Args:
        latency_metrics_hours: How far back to look, in hours. Passed down from the
            UI's time-range selector for the current request. ``None`` means the
            request did not choose one, and the deployed default in
            ``LATENCY_METRICS_HOURS`` applies. It arrives as an argument rather
            than through the environment because a Lambda container is reused: a
            request that wrote its choice into ``os.environ`` set the default for
            every later invocation served by that container, so one user's
            six-hour view silently became everybody's until the container aged
            out.
    """
    # The window is resolved before the cache is consulted, so an omitted window
    # and an explicit one equal to the default share an entry, and no two windows
    # ever do. The per-request value from the UI's time range selector wins;
    # otherwise the deployed default, otherwise 24 hours.
    if latency_metrics_hours is None:
        latency_metrics_hours = int(os.environ.get("LATENCY_METRICS_HOURS", "24"))
    else:
        latency_metrics_hours = int(latency_metrics_hours)
    cache_key = (pattern, latency_metrics_hours)

    # Check cache first
    current_time = time.time()
    cached = _processing_times_cache.get(cache_key)
    if cached is not None and current_time < cached["expires"]:
        logger.info(f"✅ Using cached processing times for {pattern} ({latency_metrics_hours}h)")
        return cached["result"]
    
    # Get real processing times from recent documents
    try:
        dynamodb = boto3.resource('dynamodb')
        table_name = os.environ.get('TRACKING_TABLE')
        if not table_name:
            raise ValueError("TRACKING_TABLE environment variable not set - cannot calculate capacity without processed documents")
            
        table = dynamodb.Table(table_name)
        
        # Query recent documents with pagination support
        # Use attribute_exists with correct attribute name (Metering, not meteringData)
        # Time filter: only use recent documents for latency metrics, over the
        # window resolved above.
        min_recent_docs = int(os.environ.get("LATENCY_METRICS_MIN_DOCS", "5"))
        cutoff_time = datetime.utcnow() - timedelta(hours=latency_metrics_hours)
        cutoff_iso = cutoff_time.strftime('%Y-%m-%dT%H:%M:%S')
        logger.info(f"🔍 Scanning DynamoDB table: {table_name} for documents with Metering data (last {latency_metrics_hours}h, cutoff: {cutoff_iso})")

        # Pagination parameters
        MAX_ITEMS_TO_PROCESS = 200  # Process up to 200 documents
        PAGE_SIZE = 100  # Items per page

        items = []
        last_evaluated_key = None
        pages_scanned = 0
        max_pages = (MAX_ITEMS_TO_PROCESS // PAGE_SIZE) + 1

        # Scan with pagination
        while len(items) < MAX_ITEMS_TO_PROCESS and pages_scanned < max_pages:
            scan_kwargs = {
                'FilterExpression': 'attribute_exists(Metering)',
                'Limit': PAGE_SIZE
            }

            if last_evaluated_key:
                scan_kwargs['ExclusiveStartKey'] = last_evaluated_key

            response = table.scan(**scan_kwargs)

            page_items = response.get('Items', [])
            items.extend(page_items)
            pages_scanned += 1

            logger.info(f"📄 Page {pages_scanned}: Found {len(page_items)} items (total: {len(items)})")

            # Check if there are more pages
            last_evaluated_key = response.get('LastEvaluatedKey')
            if not last_evaluated_key:
                logger.info(f"✅ Scanned all available items: {len(items)} total")
                break

        logger.info(f"🔍 Found {len(items)} documents with Metering attribute (from {pages_scanned} pages)")

        if not items:
            # Try alternative attribute name with pagination
            logger.warning("⚠️ No items with 'Metering' attribute, trying 'meteringData'...")
            items = []
            last_evaluated_key = None
            pages_scanned = 0

            while len(items) < MAX_ITEMS_TO_PROCESS and pages_scanned < max_pages:
                scan_kwargs = {
                    'FilterExpression': 'attribute_exists(meteringData)',
                    'Limit': PAGE_SIZE
                }

                if last_evaluated_key:
                    scan_kwargs['ExclusiveStartKey'] = last_evaluated_key

                response = table.scan(**scan_kwargs)

                page_items = response.get('Items', [])
                items.extend(page_items)
                pages_scanned += 1

                logger.info(f"📄 Page {pages_scanned}: Found {len(page_items)} items (total: {len(items)})")

                last_evaluated_key = response.get('LastEvaluatedKey')
                if not last_evaluated_key:
                    break

            logger.info(f"🔍 Found {len(items)} documents with meteringData attribute (from {pages_scanned} pages)")
        
        if not items:
            raise ValueError("No processed documents found with metering data. Please process some documents first to enable capacity planning.")
        
        # Apply time filter: only use documents completed within the configured time window
        # This prevents old outliers from skewing latency percentiles
        all_items_count = len(items)
        recent_items = []
        for item in items:
            ct = item.get('CompletionTime') or item.get('LastEventTime') or item.get('InitialEventTime')
            if ct:
                ct_str = str(ct)
                # Simple string comparison works for ISO timestamps (YYYY-MM-DD...)
                if ct_str >= cutoff_iso:
                    recent_items.append(item)
        
        if len(recent_items) >= min_recent_docs:
            logger.info(f"📊 Time filter: Using {len(recent_items)} recent documents (last {latency_metrics_hours}h) out of {all_items_count} total")
            items = recent_items
        else:
            logger.warning(f"⚠️ Time filter: Only {len(recent_items)} recent documents found (min {min_recent_docs} required). Using all {all_items_count} documents.")
        
        # Extract processing times from metering data
        # Structure: "OCR/lambda/duration": {"gb_seconds": 61.6}
        # Estimate actual seconds by dividing gb_seconds by ~1 (assume ~1GB Lambda memory)
        processing_times = {"ocr": [], "classification": [], "extraction": [], "assessment": [], "summarization": []}
        total_document_times = []  # Track total end-to-end processing time per document
        actual_queue_delays = []  # Track REAL queue delays from actual documents
        
        # LAMBDA_MEMORY_GB is required - no default
        lambda_memory_gb_env = os.environ.get("LAMBDA_MEMORY_GB")
        if not lambda_memory_gb_env:
            raise ValueError("LAMBDA_MEMORY_GB environment variable not set. Set to Lambda memory size (e.g., '1.0' for 1GB) for accurate processing time calculation from gb_seconds.")
        lambda_memory_gb = float(lambda_memory_gb_env)
        
        logger.info(f"📊 Analyzing metering data from {len(items)} documents (LAMBDA_MEMORY_GB={lambda_memory_gb})")
        
        # Debug: Show available keys from first document
        if items:
            first_item = items[0]
            logger.debug(f"🔍 DEBUG - First document keys: {list(first_item.keys())}")
            logger.debug(f"🔍 DEBUG - QueuedTime: {first_item.get('QueuedTime')}")
            logger.debug(f"🔍 DEBUG - WorkflowStartTime: {first_item.get('WorkflowStartTime')}")
            logger.debug(f"🔍 DEBUG - InitialEventTime: {first_item.get('InitialEventTime')}")
            logger.debug(f"🔍 DEBUG - CompletionTime: {first_item.get('CompletionTime')}")
        
        for item in items:
            # Try both attribute names
            metering_data = item.get('Metering', item.get('meteringData', {}))
            
            # Parse JSON string if needed
            if isinstance(metering_data, str):
                try:
                    metering_data = json.loads(metering_data)
                except json.JSONDecodeError:
                    logger.warning(f"⚠️ Failed to parse metering data as JSON")
                    continue
            
            # Convert Decimal types
            metering_data = convert_decimal_to_float(metering_data)
            
            # First, try to get total document processing time from workflow timestamps
            initial_time = item.get('InitialEventTime')
            completion_time = item.get('CompletionTime') or item.get('LastEventTime')
            
            # Handle different timestamp formats
            def parse_timestamp(ts):
                if ts is None:
                    return None
                if isinstance(ts, (int, float)):
                    return datetime.fromtimestamp(ts)
                ts_str = str(ts)
                # Try formats with timezone offset (+00:00)
                for fmt in [
                    '%Y-%m-%dT%H:%M:%S.%f%z',  # ISO format with microseconds and timezone
                    '%Y-%m-%dT%H:%M:%S%z',      # ISO format with timezone
                    '%Y-%m-%dT%H:%M:%S.%fZ',    # UTC with Z suffix
                    '%Y-%m-%dT%H:%M:%SZ',       # UTC with Z suffix (no microseconds)
                    '%Y-%m-%d %H:%M:%S'         # Simple datetime
                ]:
                    try:
                        return datetime.strptime(ts_str, fmt)
                    except ValueError:
                        continue
                # Handle +00:00 timezone by stripping it if fromisoformat available
                try:
                    # Python 3.7+ has fromisoformat
                    return datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
                except (ValueError, AttributeError):
                    pass
                return None
            
            # Extract timestamps - UI shows Duration = CompletionTime - InitialEventTime
            # But we need to separate: Queue Delay vs Base Processing Time
            queued_time = item.get('queued_time') or item.get('QueuedTime')
            workflow_start_time = item.get('start_time') or item.get('WorkflowStartTime')
            completion_time_val = item.get('completion_time') or item.get('CompletionTime') or item.get('LastEventTime')
            
            # Calculate Queue Delay = WorkflowStartTime - QueuedTime (time waiting in SQS)
            if queued_time and workflow_start_time:
                try:
                    queue_start = parse_timestamp(queued_time)
                    workflow_start = parse_timestamp(workflow_start_time)
                    
                    if queue_start and workflow_start:
                        queue_delay_seconds = (workflow_start - queue_start).total_seconds()
                        if 0 <= queue_delay_seconds < 86400:  # Sanity: 0 to 24 hours
                            actual_queue_delays.append(queue_delay_seconds)
                            logger.info(f"📊 Document {item.get('ObjectKey', 'unknown')}: Queue Delay = {queue_delay_seconds:.1f}s (WorkflowStartTime - QueuedTime)")
                except Exception as e:
                    logger.warning(f"⚠️ Could not parse queue timestamps: {e}")
            
            # Calculate Base Processing Time = CompletionTime - WorkflowStartTime (actual processing, not queue wait)
            if workflow_start_time and completion_time_val:
                try:
                    workflow_start = parse_timestamp(workflow_start_time)
                    end = parse_timestamp(completion_time_val)
                    
                    if workflow_start and end:
                        base_processing_seconds = (end - workflow_start).total_seconds()
                        if 0 < base_processing_seconds < 3600:  # Sanity check: between 0 and 1 hour
                            total_document_times.append(base_processing_seconds)
                            logger.info(f"📊 Document {item.get('ObjectKey', 'unknown')}: Base Processing = {base_processing_seconds:.1f}s (CompletionTime - WorkflowStartTime)")
                except Exception as e:
                    logger.warning(f"⚠️ Could not parse processing timestamps: {e}")
            elif initial_time and completion_time:
                # Fallback: use total end-to-end time if WorkflowStartTime is not available
                # This matches what UI shows as "Duration"
                try:
                    start = parse_timestamp(initial_time)
                    end = parse_timestamp(completion_time)
                    
                    if start and end:
                        total_seconds = (end - start).total_seconds()
                        if 0 < total_seconds < 3600:
                            total_document_times.append(total_seconds)
                            logger.info(f"📊 Document {item.get('ObjectKey', 'unknown')}: Total Duration = {total_seconds:.1f}s (CompletionTime - InitialEventTime, includes queue)")
                except Exception as e:
                    logger.warning(f"⚠️ Could not parse timestamps: {e}")
            
            # Extract timing data from /lambda/duration keys (gb_seconds) - for per-step breakdown
            for key, data in metering_data.items():
                if isinstance(data, dict):
                    # Check for gb_seconds in /lambda/duration keys
                    if '/lambda/duration' in key and 'gb_seconds' in data:
                        gb_seconds = data['gb_seconds']
                        # Convert gb_seconds to actual seconds (gb_seconds / memory_gb)
                        processing_time_seconds = gb_seconds / lambda_memory_gb
                        
                        if key.startswith('OCR/'):
                            processing_times["ocr"].append(processing_time_seconds)
                            logger.info(f"📊 OCR processing time: {processing_time_seconds:.1f}s (from {gb_seconds} gb_seconds)")
                        elif key.startswith('Classification/'):
                            processing_times["classification"].append(processing_time_seconds)
                            logger.info(f"📊 Classification processing time: {processing_time_seconds:.1f}s (from {gb_seconds} gb_seconds)")
                        elif key.startswith('Extraction/'):
                            processing_times["extraction"].append(processing_time_seconds)
                            logger.info(f"📊 Extraction processing time: {processing_time_seconds:.1f}s (from {gb_seconds} gb_seconds)")
                        elif key.startswith('Assessment/'):
                            processing_times["assessment"].append(processing_time_seconds)
                            logger.info(f"📊 Assessment processing time: {processing_time_seconds:.1f}s (from {gb_seconds} gb_seconds)")
                        elif key.startswith('GranularAssessment/'):
                            # GranularAssessment is tracked separately if granular assessment is enabled
                            # It will be included in assessment totals only if granular is not disabled
                            # Note: granular_assessment_enabled flag is passed from UI when available
                            processing_times["assessment"].append(processing_time_seconds)
                            logger.info(f"📊 GranularAssessment processing time: {processing_time_seconds:.1f}s (from {gb_seconds} gb_seconds)")
                        elif key.startswith('Summarization/'):
                            processing_times["summarization"].append(processing_time_seconds)
                            logger.info(f"📊 Summarization processing time: {processing_time_seconds:.1f}s (from {gb_seconds} gb_seconds)")
        
        # Calculate median processing times from real data
        base_times = {}
        for step, times in processing_times.items():
            if times:
                # Use median for more stable estimates
                times.sort()
                median_idx = len(times) // 2
                base_times[step] = times[median_idx]
                logger.info(f"📊 {step} median processing time: {base_times[step]:.1f}s from {len(times)} samples")
            else:
                base_times[step] = 0
        
        # Validate we have meaningful processing times
        total_time = sum(base_times.values())
        data_source = "real_lambda_durations"  # Track data source

        # NO ESTIMATION FALLBACK - require real timing data. The check is below,
        # after the timestamp-derived total has been computed, because either
        # source is sufficient on its own: a document carrying usable
        # WorkflowStartTime/CompletionTime timestamps and no per-step gb_seconds
        # is a complete answer for the total, and testing the per-step sum here
        # would refuse it while advising the operator to supply the timestamps it
        # already has.

        # Use total document times if available (most accurate), otherwise use sum of step times
        processing_time_percentiles = {}
        if total_document_times:
            total_document_times.sort()
            n = len(total_document_times)
            median_idx = n // 2
            total_time = total_document_times[median_idx]
            data_source = "document_timestamps"
            
            # Calculate processing time percentiles for latency distribution
            processing_time_percentiles = {
                "p50": total_document_times[n // 2],
                "p75": total_document_times[int(n * 0.75)] if n > 3 else total_document_times[-1],
                "p90": total_document_times[int(n * 0.90)] if n > 9 else total_document_times[-1],
                "p95": total_document_times[int(n * 0.95)] if n > 19 else total_document_times[-1],
                "p99": total_document_times[int(n * 0.99)] if n > 99 else total_document_times[-1],
                "count": n,
            }
            logger.info(f"✅ Using document processing times from timestamps: P50={total_time:.1f}s, P99={processing_time_percentiles['p99']:.1f}s (from {n} documents)")
        else:
            # Final validation: neither source produced a time, so there is
            # nothing to plan from. Both alternatives are named because either one
            # would have been accepted.
            total_time = sum(base_times.values())
            if total_time == 0:
                raise ValueError(
                    "No processing time data found in documents. "
                    "Documents must have either /lambda/duration gb_seconds data in Metering, "
                    "or WorkflowStartTime/CompletionTime timestamps. "
                    "Process documents through the full workflow to generate timing data."
                )
            logger.info(f"✅ Total estimated processing time per document (sum of steps): {total_time:.1f}s")
        
        # If we have total_document_times, scale base_times proportionally
        if total_document_times and sum(base_times.values()) > 0:
            step_total = sum(base_times.values())
            scale_factor = total_time / step_total if step_total > 0 else 1.0
            if scale_factor != 1.0:
                logger.info(f"📊 Scaling step times by {scale_factor:.2f}x to match total document time")
                base_times = {k: v * scale_factor for k, v in base_times.items()}
        
        # Calculate actual queue delay statistics from real data
        actual_queue_delay_stats = {}
        if actual_queue_delays:
            actual_queue_delays.sort()
            n = len(actual_queue_delays)
            actual_queue_delay_stats = {
                "p50": actual_queue_delays[n // 2],
                "p75": actual_queue_delays[int(n * 0.75)] if n > 3 else actual_queue_delays[-1],
                "p90": actual_queue_delays[int(n * 0.90)] if n > 9 else actual_queue_delays[-1],
                "p95": actual_queue_delays[int(n * 0.95)] if n > 19 else actual_queue_delays[-1],
                "p99": actual_queue_delays[int(n * 0.99)] if n > 99 else actual_queue_delays[-1],
                "count": n,
            }
            logger.info(f"✅ Calculated REAL queue delays from {n} documents: P50={actual_queue_delay_stats['p50']:.1f}s, P99={actual_queue_delay_stats['p99']:.1f}s")
        else:
            logger.warning("⚠️ No queue delay data found - documents may not have QueuedTime/WorkflowStartTime timestamps")
        
        result = {
            "base_times": base_times,
            "total_processing_time": total_time,  # Store the accurate total time
            "processing_time_percentiles": processing_time_percentiles,  # Processing time P50-P99 from actual documents
            "actual_queue_delays": actual_queue_delay_stats,  # REAL queue delays from documents
            "variance_factor": 1.2,
            "data_source": data_source,
        }
        
        # Cache the result under this pattern and window only. Expired entries are
        # dropped first, so the number held is bounded by the windows requested
        # within one cache lifetime.
        for key in [
            k for k, v in _processing_times_cache.items() if v["expires"] <= current_time
        ]:
            del _processing_times_cache[key]
        _processing_times_cache[cache_key] = {
            "expires": current_time + CACHE_DURATION_SECONDS,
            "result": result,
        }
        
        logger.info(f"✅ Using real processing times from {len(items)} recent documents")
        return result
            
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise ValueError(
            "Cannot calculate capacity planning without processed documents: "
            f"{caller_safe_detail(e)}"
        ) from e


def generate_adaptive_recommendations(
    latency_distribution,
    quota_requirements,
    total_docs_per_hour,
    pattern,
    document_configs,
):
    """Generate adaptive recommendations based on enhanced analysis.

    Every `RECOMMENDATION_*` threshold is required and raises `ValueError` when
    unset; none of them defaults. The two pattern-specific volume thresholds and
    `HIGH_LATENCY_VARIANCE_FACTOR` are fixed values in the code instead — see that
    constant for why.
    """
    recommendations = []

    try:
        # Basic processing info with data source
        data_source = latency_distribution.get("dataSource", "unknown")
        source_text = DATA_SOURCE_DESCRIPTIONS.get(
            data_source, f"unrecognised source '{data_source}'"
        )
        recommendations.append(
            f"Processing {int(total_docs_per_hour)} documents/hour in pipeline mode (based on {source_text})"
        )

        # Complexity analysis - requires environment configuration
        complexity_factor = float(
            latency_distribution.get("complexityFactor", "1.0").rstrip("x")
        )
        high_complexity_threshold_env = os.environ.get("RECOMMENDATION_HIGH_COMPLEXITY_THRESHOLD")
        medium_complexity_threshold_env = os.environ.get("RECOMMENDATION_MEDIUM_COMPLEXITY_THRESHOLD")
        if not high_complexity_threshold_env or not medium_complexity_threshold_env:
            raise ValueError("RECOMMENDATION_HIGH_COMPLEXITY_THRESHOLD and RECOMMENDATION_MEDIUM_COMPLEXITY_THRESHOLD environment variables are required.")
        high_complexity_threshold = float(high_complexity_threshold_env)
        medium_complexity_threshold = float(medium_complexity_threshold_env)

        if complexity_factor > high_complexity_threshold:
            recommendations.append(
                "⚠️ High document complexity detected - consider document preprocessing or splitting"
            )
        elif complexity_factor > medium_complexity_threshold:
            recommendations.append(
                "📊 Medium document complexity - monitor processing times and consider optimization"
            )

        # Load analysis - requires environment configuration
        load_factor = float(latency_distribution.get("loadFactor", "1.0").rstrip("x"))
        high_load_threshold_env = os.environ.get("RECOMMENDATION_HIGH_LOAD_THRESHOLD")
        medium_load_threshold_env = os.environ.get("RECOMMENDATION_MEDIUM_LOAD_THRESHOLD")
        if not high_load_threshold_env or not medium_load_threshold_env:
            raise ValueError("RECOMMENDATION_HIGH_LOAD_THRESHOLD and RECOMMENDATION_MEDIUM_LOAD_THRESHOLD environment variables are required.")
        high_load_threshold = float(high_load_threshold_env)
        medium_load_threshold = float(medium_load_threshold_env)

        if load_factor > high_load_threshold:
            recommendations.append(
                "🚨 High system load - increase quotas, add processing capacity, or distribute load across time"
            )
        elif load_factor > medium_load_threshold:
            recommendations.append(
                "⚠️ Moderate system load - monitor for bottlenecks and plan capacity increases"
            )

        # Latency analysis - requires environment configuration
        p99_seconds = float(latency_distribution.get("p99", "0s").rstrip("s"))
        high_latency_threshold_env = os.environ.get("RECOMMENDATION_HIGH_LATENCY_THRESHOLD")
        if not high_latency_threshold_env:
            raise ValueError("RECOMMENDATION_HIGH_LATENCY_THRESHOLD environment variable is required.")
        high_latency_threshold = int(high_latency_threshold_env)

        if p99_seconds > high_latency_threshold:
            recommendations.append(
                f"🐌 High P99 latency ({p99_seconds:.0f}s) - optimize document preprocessing or increase infrastructure capacity"
            )

        # Infrastructure-based recommendations
        if latency_distribution.get("exceedsLimit"):
            recommendations.append(
                "⏰ P99 processing time exceeds SLA - consider increasing timeouts or reducing document complexity"
            )

        # Quota analysis with specific actions
        quota_warnings = [
            req for req in quota_requirements if req.get("status") == "warning"
        ]
        if quota_warnings:
            model_names = [req.get("modelId", "Unknown") for req in quota_warnings[:3]]
            recommendations.append(
                f"📈 {len(quota_warnings)} quota increases needed for: {', '.join(model_names)}"
            )

        # Bottleneck analysis with specific guidance
        bottlenecks = latency_distribution.get("bottlenecks", [])
        if bottlenecks:
            recommendations.append(
                f"🔍 Performance bottlenecks: {', '.join(bottlenecks)} - consider scaling these services"
            )

        # Document-specific recommendations - requires environment configuration
        if document_configs:
            large_doc_threshold_env = os.environ.get("RECOMMENDATION_LARGE_DOC_THRESHOLD")
            if not large_doc_threshold_env:
                raise ValueError("RECOMMENDATION_LARGE_DOC_THRESHOLD environment variable is required.")
            large_doc_threshold = int(large_doc_threshold_env)
            high_token_docs = [
                doc
                for doc in document_configs
                if (doc.get("ocrTokens", 0) + doc.get("extractionTokens", 0))
                > large_doc_threshold
            ]
            if high_token_docs:
                recommendations.append(
                    f"📄 {len(high_token_docs)} document types exceed {large_doc_threshold} tokens - consider splitting for better performance"
                )

            # Page-based recommendations - requires environment configuration
            high_page_threshold_env = os.environ.get("RECOMMENDATION_HIGH_PAGE_THRESHOLD")
            if not high_page_threshold_env:
                raise ValueError("RECOMMENDATION_HIGH_PAGE_THRESHOLD environment variable is required.")
            high_page_threshold = int(high_page_threshold_env)
            high_page_docs = [
                doc
                for doc in document_configs
                if doc.get("avgPages", 0) > high_page_threshold
            ]
            if high_page_docs:
                recommendations.append(
                    f"📑 {len(high_page_docs)} document types have >{high_page_threshold} pages - consider parallel processing"
                )

        # Pattern-specific recommendations
        if pattern == "pattern-1" and total_docs_per_hour > 100:
            recommendations.append(
                "🔄 High volume BDA processing - ensure adequate BDA quota and consider batch optimization"
            )
        elif pattern == "pattern-3" and total_docs_per_hour > 50:
            recommendations.append(
                "🤖 High volume SageMaker classification - consider auto-scaling endpoint configuration"
            )

        # Infrastructure optimization recommendations
        variance_factor = float(
            latency_distribution.get("varianceFactor", "1.0").rstrip("x")
        )
        if variance_factor > HIGH_LATENCY_VARIANCE_FACTOR:
            recommendations.append(
                "📈 High latency variance detected - consider implementing request queuing or load balancing"
            )
    except Exception as e:
        logger.warning(f"⚠️ Error generating recommendations: {e}")
        recommendations.append(f"ℹ️ Recommendations could not be fully generated: {str(e)[:100]}")

    return recommendations if recommendations else ["ℹ️ No specific recommendations at this time"]


def generate_rpm_quota_codes(model_ids):
    """Generate RPM quota codes dynamically based on model patterns from environment configuration."""
    rpm_quotas = {}
    
    # Get RPM quota code mappings from environment
    rpm_mapping_env = os.environ.get("BEDROCK_MODEL_RPM_QUOTA_CODES")
    if not rpm_mapping_env:
        raise ValueError("BEDROCK_MODEL_RPM_QUOTA_CODES environment variable not set")
    
    try:
        rpm_mapping = json.loads(rpm_mapping_env)
    except json.JSONDecodeError:
        raise ValueError("BEDROCK_MODEL_RPM_QUOTA_CODES must be valid JSON")
    
    for model_id in model_ids:
        # First try exact match
        if model_id in rpm_mapping:
            rpm_quotas[model_id] = rpm_mapping[model_id]
            continue
            
        # Clean model ID by removing the version suffix only. The region prefix
        # ("us.", "eu.", "global.") is what selects the inference profile, and
        # Service Quotas holds a separate limit per profile, so discarding it
        # would let a "global." model take a "us." quota code.
        clean_model_id = model_id.lower().split(':')[0]  # Remove version suffix like ":1m"

        # Try to match against cleaned mapping keys
        matched = False
        for model_type, quota_code in rpm_mapping.items():
            # Clean the mapping key the same way for comparison
            clean_mapping_key = model_type.lower().split(':')[0]

            # Match if the cleaned keys are equal or one contains the other
            if clean_model_id == clean_mapping_key or clean_model_id in clean_mapping_key or clean_mapping_key in clean_model_id:
                rpm_quotas[model_id] = quota_code
                matched = True
                break
        
        # If no match found, raise error instead of using default
        if not matched:
            raise ValueError(f"No RPM quota code mapping found for model {model_id}. Please add mapping to BEDROCK_MODEL_RPM_QUOTA_CODES environment variable.")
    
    return rpm_quotas


# Every recommendation describing a quota that could not be read starts with this,
# and the Capacity Planning page selects on it to show those lines in a warning
# banner (`QUOTA_NOT_READ_PREFIX` in
# `src/ui/src/components/capacity-planning/quota-warnings.ts`). The two copies
# must stay identical; `test_the_ui_selects_quota_warnings_by_the_same_prefix`
# asserts that they do.
QUOTA_NOT_READ_PREFIX = "⚠️ Quota not read:"


def _narrow_quota_codes_to_plan(tpm_model_quotas, model_ids):
    """The entries of the TPM code map for the models a plan calls.

    Resolution follows `_lookup_quota`: an exact key first, then for a `:1m` id
    its base id and the `:0` variant of that, because those share one quota.

    A plan model with no entry is left out here and refused later, by
    `build_simple_quota_requirements`, with a message naming the model and the
    variable to edit. When nothing in the plan resolves — no model configuration,
    or a plan naming only unmapped models — the whole map is returned instead, so
    the throughput estimate still has quotas to reduce and that later refusal is
    still the one reported.
    """
    if not model_ids:
        return dict(tpm_model_quotas)
    selected = {}
    for model_id in model_ids:
        candidates = [model_id]
        if model_id.endswith(":1m"):
            candidates += [model_id[:-3], model_id[:-3] + ":0"]
        for key in candidates:
            if key in tpm_model_quotas:
                selected[key] = tpm_model_quotas[key]
                break
    return selected or dict(tpm_model_quotas)


def _read_quota(quotas_client, quota_code):
    """One quota's value, or the reason it could not be read.

    A failure is returned rather than raised so that one unreadable code costs
    one model, not the whole calculation. Only errors *from the API* are caught: a
    code that does not exist in this region (`NoSuchResourceException`), an
    access denial, or a connection that would not complete. Throttling that
    outlasts `retry_with_backoff` still raises: it is transient, and reporting it
    as an unreadable quota would present an incomplete analysis as a complete one
    and point at a configuration that is not wrong. A response of an unexpected
    shape also raises, because that is a defect here rather than a fact about the
    account.
    """
    if not quota_code:
        return None, "no Service Quotas code is published for this model"
    try:
        response = retry_with_backoff(
            lambda: quotas_client.get_service_quota(
                ServiceCode="bedrock", QuotaCode=quota_code
            )
        )
    except ClientError as e:
        error = e.response.get("Error", {})
        if error.get("Code") in THROTTLING_ERROR_CODES:
            raise
        # The code only: this reason is shown on the plan, and the message of a
        # refusal names this function's role. The message goes to the log.
        logger.warning(f"⚠️ Quota {quota_code} could not be read: {e}")
        return None, error.get("Code", "ClientError")
    except BotoCoreError as e:
        logger.warning(f"⚠️ Quota {quota_code} could not be read: {e}")
        return None, type(e).__name__
    if not response:
        return None, "no response from Service Quotas"
    return int(response["Quota"]["Value"]), None


def get_simple_quotas(model_ids=None):
    """Get AWS service quotas from live API for both TPM and RPM.

    ``model_ids`` narrows the lookup to the models a plan calls (see
    `plan_model_ids`); without it every model in the code map is read.

    No quota value is ever defaulted: a model whose TPM or RPM quota cannot be
    read is left out of **both** mappings and recorded in ``unreadable_models``,
    keyed by model id, with a message naming the quota type, the model and the
    code. The caller reports those messages and skips that model's steps. Only
    when no model's quota can be read at all does this raise, because there is
    then nothing to calculate against.
    """
    # Per-model mappings only. There is deliberately no account-wide scalar
    # alongside them: see the closing comment of this function.
    quotas = {"bedrock_models": {}, "bedrock_models_rpm": {}, "unreadable_models": {}}

    quotas_client = boto3.client("service-quotas")
    region = boto3.Session().region_name
    logger.info(f"🔍 Retrieving quotas from Service Quotas API in region: {region}")

    # Get TPM quota codes - REQUIRED
    tpm_quota_codes_env = os.environ.get("BEDROCK_MODEL_QUOTA_CODES")
    if not tpm_quota_codes_env:
        raise ValueError("BEDROCK_MODEL_QUOTA_CODES environment variable not set. Configure model quota mappings in the Lambda environment.")

    try:
        tpm_model_quotas = json.loads(tpm_quota_codes_env)
    except json.JSONDecodeError as e:
        raise ValueError(f"BEDROCK_MODEL_QUOTA_CODES must be valid JSON: {e}")

    if not tpm_model_quotas:
        raise ValueError("BEDROCK_MODEL_QUOTA_CODES is empty. Add model quota code mappings.")

    # Only the plan's models are looked up. The map lists every model the stack
    # can be configured with, so reading all of it made the calculation depend on
    # quotas for models this plan never calls (#2024).
    tpm_model_quotas = _narrow_quota_codes_to_plan(tpm_model_quotas, model_ids)
    logger.info(f"🔍 Looking up quotas for {sorted(tpm_model_quotas)}")

    # Generate RPM quota codes - REQUIRED
    rpm_model_quotas = generate_rpm_quota_codes(tpm_model_quotas.keys())

    # Test API access
    try:
        test_response = quotas_client.list_service_quotas(
            ServiceCode="bedrock", MaxResults=100
        )
        available_quotas = test_response.get("Quotas", [])
        logger.info(f"✅ Service Quotas API accessible, found {len(available_quotas)} bedrock quotas")
    except Exception as e:
        logger.error(f"❌ Service Quotas API not accessible: {e}")
        raise ValueError(f"Cannot access Service Quotas API: {caller_safe_detail(e)}. Check IAM permissions for servicequotas:GetServiceQuota.") from e

    retrieved_count = 0

    def mark_unreadable(kind, model_id, quota_code, reason):
        message = (
            f"{QUOTA_NOT_READ_PREFIX} {kind} quota for model {model_id} "
            f"(quota code {quota_code or 'none'}) could not be read ({reason})."
        )
        # The remediation goes to the log, not to the page: the page's banner
        # already says what was left out, and the variable names mean something
        # only to whoever maintains the deployment.
        logger.warning(
            f"{message} Steps using this model are left out of the quota analysis; "
            "if the code is wrong, correct it in BEDROCK_MODEL_QUOTA_CODES or "
            "BEDROCK_MODEL_RPM_QUOTA_CODES."
        )
        quotas["unreadable_models"].setdefault(model_id, message)
        quotas["bedrock_models"].pop(model_id, None)

    for kind, code_map, target in (
        ("TPM", tpm_model_quotas, "bedrock_models"),
        ("RPM", rpm_model_quotas, "bedrock_models_rpm"),
    ):
        for model_id, quota_code in code_map.items():
            if model_id in quotas["unreadable_models"]:
                continue
            logger.info(f"🔍 Requesting {kind} quota for {model_id} with code {quota_code}...")
            quota_value, reason = _read_quota(quotas_client, quota_code)
            if reason:
                mark_unreadable(kind, model_id, quota_code, reason)
                continue
            quotas[target][model_id] = quota_value
            logger.info(f"✅ Retrieved {model_id} {kind} quota: {quota_value}")
            retrieved_count += 1

            # Small delay to prevent rate limiting
            time.sleep(0.1)

    logger.info(f"📊 Retrieved {retrieved_count} quotas from AWS Service Quotas API")

    # No account-wide scalar is derived from these, and adding one back is the
    # defect to avoid. A single number cannot say *which* model is the
    # constraint, which is the only actionable thing about a set of per-model
    # limits; and the collapse that used to stand here took the **maximum**, so
    # every throughput figure the report published described the account's most
    # generously provisioned model whatever models the plan's steps actually
    # called. Both consumers take the per-model mappings instead:
    # `calculate_latency_distribution` reduces them to the binding minimum at the
    # point of use and names the model holding it, and
    # `build_simple_quota_requirements` looks up each step's own model via
    # `_lookup_quota`.
    if not quotas["bedrock_models"]:
        detail = " ".join(quotas["unreadable_models"].values())
        raise ValueError(f"No Bedrock model quotas were retrieved. Check BEDROCK_MODEL_QUOTA_CODES and BEDROCK_MODEL_RPM_QUOTA_CODES configuration. {detail}".rstrip())

    return quotas


def calculate_document_complexity_factor(document_configs):
    """Calculate complexity factor based on document characteristics.
    
    Uses default thresholds if environment variables are not set.
    """
    if not document_configs:
        return 1.0

    try:
        # Document complexity thresholds from environment - all required
        medium_complexity_threshold_env = os.environ.get("MEDIUM_COMPLEXITY_THRESHOLD")
        high_complexity_threshold_env = os.environ.get("HIGH_COMPLEXITY_THRESHOLD")
        page_complexity_factor_env = os.environ.get("PAGE_COMPLEXITY_FACTOR")
        high_complexity_multiplier_env = os.environ.get("HIGH_COMPLEXITY_MULTIPLIER")
        medium_complexity_multiplier_env = os.environ.get("MEDIUM_COMPLEXITY_MULTIPLIER")
        
        if not all([medium_complexity_threshold_env, high_complexity_threshold_env, page_complexity_factor_env, high_complexity_multiplier_env, medium_complexity_multiplier_env]):
            raise ValueError("All complexity threshold environment variables are required: MEDIUM_COMPLEXITY_THRESHOLD, HIGH_COMPLEXITY_THRESHOLD, PAGE_COMPLEXITY_FACTOR, HIGH_COMPLEXITY_MULTIPLIER, MEDIUM_COMPLEXITY_MULTIPLIER")
        
        medium_complexity_threshold = int(medium_complexity_threshold_env)
        high_complexity_threshold = int(high_complexity_threshold_env)
        page_complexity_factor = float(page_complexity_factor_env)
        high_complexity_multiplier = float(high_complexity_multiplier_env)
        medium_complexity_multiplier = float(medium_complexity_multiplier_env)

        total_complexity = 0
        total_docs = 0

        for doc_config in document_configs:
            docs_count = doc_config.get("docsPerHour", 0)
            if docs_count == 0:
                continue

            # Base complexity factors
            pages = doc_config.get("avgPages", 0)
            if pages == 0:
                raise ValueError(f"No page data for document type. Populate tokens from processed documents or enter avgPages manually.")
            page_factor = 1.0 + (pages - 1) * page_complexity_factor

            # Token density indicates document complexity
            total_tokens = (
                doc_config.get("ocrTokens", 0)
                + doc_config.get("classificationTokens", 0)
                + doc_config.get("extractionTokens", 0)
            )
            tokens_per_page = total_tokens / pages if pages > 0 else 0

            # Complexity based on token density
            if tokens_per_page > high_complexity_threshold:
                complexity_factor = high_complexity_multiplier
            elif tokens_per_page > medium_complexity_threshold:
                complexity_factor = medium_complexity_multiplier
            else:
                complexity_factor = 1.0

            doc_complexity = page_factor * complexity_factor
            total_complexity += doc_complexity * docs_count
            total_docs += docs_count

        if total_docs == 0:
            return 1.0

        return total_complexity / total_docs
    except Exception as e:
        logger.error(f"❌ Error calculating complexity factor: {e}")
        raise ValueError(
            f"Error calculating complexity factor: {caller_safe_detail(e)}"
        ) from e


# Which `model_config` key supplies each Bedrock inference step's model, and which
# steps each pattern runs through Bedrock. `build_simple_quota_requirements` builds
# its per-step demands from the same two facts, and
# `test_the_plan_model_set_agrees_with_the_step_level_quota_builder` derives its set
# from that function's own output for all three patterns, so a step added there
# without being added here is a red gate rather than a silent divergence.
STEP_MODEL_CONFIG_KEYS = {
    "Classification": "classification_model",
    "Extraction": "extraction_model",
    "Assessment": "assessment_model",
    "Summarization": "summarization_model",
    "OCR": "ocr_model",
    # The two demand lines below are charged to the model that serves them, not
    # to a processing step's model. The UI sets `evaluation_model` only while
    # evaluation is enabled and `escalation_model` only while validation failures
    # escalate, so an absent key is how "this line does not apply" arrives.
    "Evaluation": "evaluation_model",
    "Escalation": "escalation_model",
}
PATTERN_BEDROCK_STEPS = {
    "pattern-1": ("Summarization",),
    "pattern-2": (
        "Classification",
        "Extraction",
        "Assessment",
        "Summarization",
        "OCR",
        "Evaluation",
        "Escalation",
    ),
    "pattern-3": ("Extraction", "Assessment", "Summarization", "OCR"),
}


# Metering contexts of the validation-escalation re-extraction call. The current
# spelling is `ESCALATION_METERING_CONTEXT` in `idp_common.extraction.service`;
# Simple-mode rows from earlier releases carry `Extraction-Escalation`. Both
# contain "extraction", so without this the Extraction step's substring match
# counted every escalation request as an extraction request on the extraction
# model, which is the wrong model whenever an escalation model is configured.
ESCALATION_METERING_PREFIXES = ("extractionescalation/", "extraction-escalation/")
EVALUATION_METERING_PREFIX = "evaluation/"

# Share of documents assumed to escalate when metering cannot supply the rate.
# Measured, not guessed: with `fail_action: warn` (validation on, nothing
# re-run) the benchmark suite's `core` corpus left at least one section failing
# full-schema validation on 12.8%-14.9% of documents across the v0.6.8-v0.6.14
# runs of 46-47 documents, and on 13.5% of the 141-document v0.6.11 run, which
# is the share `fail_action: escalate` would re-extract. Rounded up to 15%,
# because a planner that undershoots reports a quota as sufficient when it is
# not. A request's `escalationRate` overrides it.
DEFAULT_ESCALATION_RATE = 0.15

# Documents with extraction metering a sample needs before the measured
# escalation rate replaces the default. At the default rate the standard error
# of a 20-document estimate is sqrt(0.15 * 0.85 / 20) = 0.08, about half the
# rate itself; fewer documents and the measurement is mostly noise.
MIN_ESCALATION_SAMPLE_DOCUMENTS = 20

# Bedrock requests one escalated document is assumed to make when the rate is
# the default. Simple mode re-extracts in one call; agentic mode runs an agent
# loop that can take several, which only a measured rate captures.
DEFAULT_REQUESTS_PER_ESCALATION = 1

# Tokens one evaluation LLM comparison is assumed to spend when a document type
# carries no measured evaluation tokens. The shipped judge prompt is 955
# characters (system plus task template), about 240 tokens at the four
# characters per token `idp_common.extraction.sharding.estimate_tokens` uses;
# the class, attribute, both values and the short JSON verdict add roughly
# another 100-150. Rounded up to 400.
DEFAULT_EVALUATION_TOKENS_PER_COMPARISON = 400


def _metering_key_belongs_to(step_name, key_lower):
    """Whether a lower-cased `{context}/bedrock/{model}` key is this step's.

    Assessment is matched separately by its caller, because its regular and
    granular entries are counted under a configuration flag.
    """
    is_escalation = key_lower.startswith(ESCALATION_METERING_PREFIXES)
    if step_name == "Escalation":
        return is_escalation
    if step_name == "Evaluation":
        return key_lower.startswith(EVALUATION_METERING_PREFIX)
    if is_escalation:
        return False
    return step_name.lower() in key_lower


def _metered_tokens(value):
    """Total tokens of one metering entry, as the UI's populate step reads it."""
    total = value.get("totalTokens")
    if total:
        return float(total)
    return float(value.get("inputTokens", 0) or 0) + float(
        value.get("outputTokens", 0) or 0
    )


def plan_model_ids(pattern, model_config):
    """The Bedrock models a plan's steps actually call, in step order.

    An empty result is a legitimate answer, not an error: a pattern-1 plan with no
    summarization model configured calls Bedrock from no step, and OCR is blank
    whenever Textract is doing the reading rather than a Bedrock model.
    """
    if not model_config:
        return []
    steps = PATTERN_BEDROCK_STEPS.get(pattern, PATTERN_BEDROCK_STEPS["pattern-3"])
    model_ids = []
    for step in steps:
        model_id = model_config.get(STEP_MODEL_CONFIG_KEYS[step])
        # OCR is stripped before the emptiness test because a whitespace-only
        # value there means Textract, matching the step-level quota builder.
        if step == "OCR":
            model_id = model_id.strip() if model_id else model_id
        # Duplicates are left in: two steps sharing a model is ordinary, the
        # caller keys a dict on these so the reduction dedupes anyway, and a
        # dedupe here would be a line no input could distinguish.
        if model_id:
            model_ids.append(model_id)
    return model_ids


def calculate_latency_distribution(
    docs_per_hour,
    pages_per_hour,
    tokens_per_hour,
    pattern,
    max_allowed_latency,
    quotas,
    document_configs=None,
    latency_metrics_hours=None,
    model_config=None,
):
    """
    Calculate latency distribution using simplified approach.
    Quota capacity determines processing speed - insufficient quota causes throttling and delays.

    ``latency_metrics_hours`` is the request's own history window, forwarded to
    ``get_real_latency_metrics``; see that function for why it is an argument.
    """

    # max_allowed_latency is in seconds (from frontend), convert to minutes for internal calculations
    max_allowed_minutes = max_allowed_latency / 60

    # Get processing capacity from quotas - REQUIRED, no defaults.
    #
    # Reduced from the per-model TPM mapping here, at the point of use, rather
    # than upstream, and reduced over **the models this plan's steps call** rather
    # than over every model the stack can be configured with. Both halves of that
    # matter and they fail differently.
    #
    # Taking the *binding* model — the minimum — is what makes the figure a limit:
    # a document is throttled at the narrowest quota any of its steps touches, so
    # the maximum this replaced overstated throughput by the ratio between the
    # widest and narrowest quota in the mapping.
    #
    # Reducing over the plan's models rather than the whole mapping is what makes
    # it a limit on *this* plan. `BEDROCK_MODEL_QUOTA_CODES` lists every model the
    # stack supports, so a minimum over all of them would be bound by whichever
    # model the account is least provisioned for whether or not the pipeline ever
    # calls it — a mirror image of the old error, understating instead of
    # overstating, and naming a model an operator has no reason to request an
    # increase for. Resolution goes through `_lookup_quota` so the `:1m` context
    # suffix falls back to its base model, as it does in the step-level builder.
    #
    # Two skips, each narrower than a refusal. A model whose quota is **zero** is
    # left out rather than allowed to bind, which keeps this function's refusal
    # behaviour exactly what it was — a zero never won the maximum this replaced,
    # so an all-zero mapping was and remains the only one refused. A model the
    # mapping does not hold at all is also skipped, because
    # `build_simple_quota_requirements` raises on precisely that case a few steps
    # later, naming the model and the variable to fix; refusing here as well would
    # only replace that message with a less specific one. Either way the
    # per-step table is where a single model's shortfall is reported.
    #
    # With no model configuration to narrow by — an older caller, or a plan that
    # calls Bedrock from no step at all — the reduction falls back to the whole
    # mapping it was given, which is pessimistic rather than wrong and is the only
    # answer available without knowing the steps.
    #
    # On the handler's path that mapping is already narrowed:
    # `get_simple_quotas` reads only the plan's models (#2024), and reads the
    # whole code map only when no plan model has an entry in it. So the fallback
    # below widens the reduction only in that last case; when the plan's models
    # were read and all came back zero, it finds nothing new and the refusal
    # after it is what the caller sees.
    all_tpm_by_model = quotas.get("bedrock_models") or {}
    planned_model_ids = plan_model_ids(pattern, model_config)
    planned_tpm_by_model = {
        model_id: _lookup_quota(all_tpm_by_model, model_id)
        for model_id in planned_model_ids
    }
    bedrock_quota_tpm_by_model = {
        model_id: quota
        for model_id, quota in (planned_tpm_by_model or all_tpm_by_model).items()
        if quota
    }
    if not bedrock_quota_tpm_by_model and planned_tpm_by_model:
        logger.warning(
            f"⚠️ No usable TPM quota for the planned models {planned_model_ids} - "
            "falling back to every model quota that was read for the throughput estimate"
        )
        bedrock_quota_tpm_by_model = {
            model_id: quota for model_id, quota in all_tpm_by_model.items() if quota
        }
    binding_tpm_model, bedrock_quota_tpm = min(
        bedrock_quota_tpm_by_model.items(),
        key=lambda entry: entry[1],
        default=(None, None),
    )
    if not bedrock_quota_tpm:
        raise ValueError("Bedrock TPM quota not available. Ensure BEDROCK_MODEL_QUOTA_CODES environment variable is configured and Service Quotas API is accessible.")

    # Reduced over every RPM entry it was given. On the handler's path that is the
    # plan's own models, because `get_simple_quotas` builds the RPM lookup from
    # the narrowed TPM key set; so a model the plan never calls no longer binds
    # the request limit. For a plan whose only models are Claude Sonnet 5 or 5.5,
    # whose RPM entries carry their TPM code (AWS publishes no RPM quota for
    # them), the request limit is therefore that placeholder and effectively
    # unbounded, and the token limit — which is exact — decides the figure.
    # `test_a_sonnet_5_only_plan_is_bound_by_its_token_limit_not_another_models_rpm`
    # pins that.
    bedrock_quota_rpm = quotas.get("bedrock_models_rpm", {})
    if not bedrock_quota_rpm:
        raise ValueError("Bedrock RPM quotas not available. Ensure BEDROCK_MODEL_RPM_QUOTA_CODES environment variable is configured and Service Quotas API is accessible.")
    
    # Calculate effective processing capacity with realistic token estimation
    total_tokens = sum(tokens_per_hour.values()) if isinstance(tokens_per_hour, dict) else tokens_per_hour
    min_tokens_per_request_env = os.environ.get("MIN_TOKENS_PER_REQUEST")
    if not min_tokens_per_request_env:
        raise ValueError("MIN_TOKENS_PER_REQUEST environment variable is required for accurate capacity calculation.")
    min_tokens_per_request = int(min_tokens_per_request_env)
    
    # Calculate actual average tokens per request
    actual_avg_tokens = total_tokens / max(docs_per_hour, 1) if docs_per_hour > 0 else 0
    
    # Use actual tokens if reasonable, otherwise use minimum for safety
    if actual_avg_tokens >= min_tokens_per_request:
        avg_tokens_per_request = actual_avg_tokens
        logger.info(f"🔍 Using actual token average: {actual_avg_tokens:.0f} tokens/request")
    else:
        avg_tokens_per_request = min_tokens_per_request
        logger.warning(f"⚠️ Using minimum token safety: {min_tokens_per_request} tokens/request (actual: {actual_avg_tokens:.0f})")
        
    # Add warning if using minimum significantly differs from actual
    if actual_avg_tokens > 0 and actual_avg_tokens < min_tokens_per_request * 0.5:
        logger.warning(f"⚠️ WARNING: Document tokens ({actual_avg_tokens:.0f}) much lower than minimum ({min_tokens_per_request}). Consider reviewing document configuration.")
    
    # Capacity limited by either tokens or requests with realistic calculations
    token_limited_capacity = bedrock_quota_tpm / avg_tokens_per_request  # docs/min
    request_limited_capacity = min(bedrock_quota_rpm.values()) if bedrock_quota_rpm else 0
    
    effective_capacity = min(token_limited_capacity, request_limited_capacity)
    
    logger.info(f"🔍 Capacity Analysis:")
    logger.info(f"  - Token-limited capacity: {token_limited_capacity:.1f} docs/min ({bedrock_quota_tpm} TPM for {binding_tpm_model} ÷ {avg_tokens_per_request:.0f} tokens)")
    logger.info(f"  - Request-limited capacity: {request_limited_capacity:.1f} docs/min")
    logger.info(f"  - Effective capacity: {effective_capacity:.1f} docs/min")
    
    # Convert hourly demand to per-minute with validation
    docs_per_minute = docs_per_hour / 60
    
    if docs_per_minute <= 0:
        logger.warning("⚠️ WARNING: No document processing demand configured")
        return {
            "p50": "0s", "p75": "0s", "p90": "0s", "p95": "0s", "p99": "0s",
            "maxAllowed": f"{max_allowed_minutes * 60:.1f}s",
            "baseLatency": "0s", "queueLatency": "0s", "totalLatency": "0s",
            "loadFactor": "0x", "complexityFactor": "1.0x", "varianceFactor": "1.0x",
            "pattern": pattern, "exceedsLimit": False, "dataSource": "no_demand",
            "processingRate": f"{effective_capacity:.0f} docs/min",
            "demandRate": "0 docs/min", "quotaUtilization": "0%",
            "warningMessage": "No processing demand configured"
        }
    
    # Capacity analysis - NO ESTIMATES, only real measured values
    # When demand > capacity, we show the overload ratio but DO NOT estimate queue delay
    # (Queue delay depends on how long overload lasts - we cannot predict this)
    
    utilization = docs_per_minute / effective_capacity if effective_capacity > 0 else 0.0
    is_overloaded = docs_per_minute > effective_capacity
    
    if is_overloaded:
        # Calculate overload rate (how fast queue grows) - this IS measurable
        queue_buildup_rate = docs_per_minute - effective_capacity  # docs/min added to queue
        
        logger.info(f"📊 Capacity Analysis (OVERLOAD DETECTED):")
        logger.info(f"  - Demand: {docs_per_minute:.1f} docs/min")
        logger.info(f"  - Capacity: {effective_capacity:.1f} docs/min")
        logger.info(f"  - Utilization: {utilization:.1%} (EXCEEDS 100%)")
        logger.info(f"  - Queue growth rate: {queue_buildup_rate:.1f} docs/min accumulating")
        logger.warning(f"  ⚠️ Demand exceeds capacity - documents WILL queue")
        
        bottleneck_services = [f"Bedrock Quota ({utilization:.1%} utilization - OVERLOADED)"]
        
        # Queue delay is NOT estimated - we report 0 and flag overload separately
        # User should reduce demand or increase quota
        queue_latency_minutes = 0.0  # We don't estimate - overload flag tells the story
    else:
        # Demand <= capacity: system can keep up, no queueing
        queue_latency_minutes = 0.0
        queue_buildup_rate = 0.0
        bottleneck_services = []
        
        logger.info(f"📊 Capacity Analysis (Within Capacity):")
        logger.info(f"  - Demand: {docs_per_minute:.1f} docs/min")
        logger.info(f"  - Capacity: {effective_capacity:.1f} docs/min")
        logger.info(f"  - Utilization: {utilization:.1%}")
        logger.info(f"  ✅ System can keep up - no queueing expected")

    # Get ACTUAL processing time and queue delays from real documents
    try:
        latency_data = get_real_latency_metrics(pattern, latency_metrics_hours)
        base_times = latency_data["base_times"]
        
        # Use total_processing_time if available (from timestamps), otherwise sum of steps
        if "total_processing_time" in latency_data:
            actual_processing_seconds = latency_data["total_processing_time"]
        else:
            actual_processing_seconds = float(sum(base_times.values()))
        
        actual_processing_minutes = actual_processing_seconds / 60
        
        # Get REAL queue delays and processing time percentiles from processed documents
        actual_queue_delays = latency_data.get("actual_queue_delays", {})
        processing_percentiles = latency_data.get("processing_time_percentiles", {})
        data_source = latency_data.get("data_source", "unknown")
        
        logger.info(f"📊 Actual processing time from documents: {actual_processing_seconds:.1f}s ({actual_processing_minutes:.2f}min)")
        if actual_queue_delays:
            logger.info(f"📊 Real queue delays from documents: P50={actual_queue_delays.get('p50', 0):.1f}s, P99={actual_queue_delays.get('p99', 0):.1f}s")
        if processing_percentiles:
            logger.info(f"📊 Processing time percentiles: P50={processing_percentiles.get('p50', 0):.1f}s, P99={processing_percentiles.get('p99', 0):.1f}s")
    except Exception as e:
        logger.error(f"❌ Unable to get processing time metrics: {e}")
        raise ValueError(
            f"Unable to get processing time metrics: {caller_safe_detail(e)}"
        ) from e

    # Get processing time percentiles from actual documents (for latency distribution variation)
    if processing_percentiles and processing_percentiles.get("count", 0) > 0:
        # Use actual measured processing time percentiles - 100% real data!
        proc_p50 = processing_percentiles.get("p50", actual_processing_seconds)
        proc_p75 = processing_percentiles.get("p75", actual_processing_seconds)
        proc_p90 = processing_percentiles.get("p90", actual_processing_seconds)
        proc_p95 = processing_percentiles.get("p95", actual_processing_seconds)
        proc_p99 = processing_percentiles.get("p99", actual_processing_seconds)
        data_source = "document_timestamps"
        logger.info(f"✅ Using REAL processing time percentiles from {processing_percentiles.get('count', 0)} documents")
    else:
        # Use median for all percentiles (no variation data available)
        proc_p50 = actual_processing_seconds
        proc_p75 = actual_processing_seconds
        proc_p90 = actual_processing_seconds
        proc_p95 = actual_processing_seconds
        proc_p99 = actual_processing_seconds
        logger.warning(f"⚠️ No processing time percentiles - using median {actual_processing_seconds:.1f}s for all")

    # Base processing time is ALWAYS the actual measured P50 time
    base_latency_seconds = proc_p50

    # Use REAL queue delays from actual documents if available
    if actual_queue_delays and actual_queue_delays.get("count", 0) > 0:
        # Use actual measured percentiles - 100% real data!
        queue_p50 = actual_queue_delays.get("p50", 0)
        queue_p75 = actual_queue_delays.get("p75", 0)
        queue_p90 = actual_queue_delays.get("p90", 0)
        queue_p95 = actual_queue_delays.get("p95", 0)
        queue_p99 = actual_queue_delays.get("p99", 0)
        
        # Total latency = base processing + actual queue delay (use P50 for "typical")
        queue_latency_seconds = queue_p50
        
        logger.info(f"✅ Using REAL queue delays from {actual_queue_delays.get('count', 0)} documents")
    else:
        # No queue data available - report 0 but warn user
        queue_p50 = 0
        queue_p75 = 0
        queue_p90 = 0
        queue_p95 = 0
        queue_p99 = 0
        queue_latency_seconds = 0
        
        logger.warning(f"⚠️ No queue delay data available - documents may not have QueuedTime/WorkflowStartTime timestamps")

    total_latency_seconds = base_latency_seconds + queue_latency_seconds
    total_latency_minutes = total_latency_seconds / 60
    
    # Calculate complexity factor
    complexity_factor = calculate_document_complexity_factor(document_configs or [])
    
    # Create percentile distribution from REAL DATA
    # Total latency = processing time percentile + queue delay percentile
    p50_seconds = proc_p50 + queue_p50
    p75_seconds = proc_p75 + queue_p75
    p90_seconds = proc_p90 + queue_p90
    p95_seconds = proc_p95 + queue_p95
    p99_seconds = proc_p99 + queue_p99

    # Check if latency exceeds limits.
    #
    # Judged on the tail, not the median. An SLA is a promise about the documents
    # that go slowly, and the median is insensitive to them by construction: a
    # plan whose typical document lands inside the limit while one in a hundred
    # takes ten times as long is not meeting it, and comparing the P50 reports
    # that plan as compliant. P99 is also what the flag is already described as
    # everywhere it is consumed — the warning banner in the UI reads "Your P99
    # latency exceeds the configured SLA target", and the percentile chart marks
    # each row against the SLA line independently.
    #
    # The median is still carried in the message, because the gap between the two
    # is what tells an operator whether to chase a slow tail or a slow pipeline.
    p99_latency_minutes = p99_seconds / 60
    exceeds_limit = p99_latency_minutes > max_allowed_minutes
    warning_message = None

    if exceeds_limit:
        warning_message = f"P99 processing time ({p99_latency_minutes:.1f}min) exceeds SLA ({max_allowed_minutes:.1f}min); the median is {total_latency_minutes:.1f}min"

    # Calculate factors for display
    load_factor = utilization
    variance_factor = complexity_factor * (1.0 + max(0, utilization - 1.0) * 0.5)

    # Calculate actual processing time in seconds (before SLA adjustment)
    actual_processing_seconds = actual_processing_minutes * 60

    result = {
        "p50": f"{p50_seconds:.1f}s",
        "p75": f"{p75_seconds:.1f}s", 
        "p90": f"{p90_seconds:.1f}s",
        "p95": f"{p95_seconds:.1f}s",
        "p99": f"{p99_seconds:.1f}s",
        # Separate processing time percentiles (for stacked bar UI)
        "procP50": f"{proc_p50:.1f}s",
        "procP75": f"{proc_p75:.1f}s",
        "procP90": f"{proc_p90:.1f}s",
        "procP95": f"{proc_p95:.1f}s",
        "procP99": f"{proc_p99:.1f}s",
        # Separate queue delay percentiles (for stacked bar UI)
        "queueP50": f"{queue_p50:.1f}s",
        "queueP75": f"{queue_p75:.1f}s",
        "queueP90": f"{queue_p90:.1f}s",
        "queueP95": f"{queue_p95:.1f}s",
        "queueP99": f"{queue_p99:.1f}s",
        "maxAllowed": f"{max_allowed_minutes * 60:.1f}s",
        "baseLatency": f"{base_latency_seconds:.1f}s",
        "actualProcessingTime": f"{actual_processing_seconds:.1f}s",
        "queueLatency": f"{queue_latency_seconds:.2f}s",
        "totalLatency": f"{total_latency_seconds:.1f}s",
        "loadFactor": f"{load_factor:.2f}x",
        "complexityFactor": f"{complexity_factor:.2f}x", 
        "varianceFactor": f"{variance_factor:.2f}x",
        "pattern": pattern,
        "exceedsLimit": exceeds_limit,
        "dataSource": data_source,
        "processingRate": f"{effective_capacity:.0f} docs/min",
        "demandRate": f"{docs_per_minute:.1f} docs/min",
        "quotaUtilization": f"{utilization:.1%}",
        "quotaOverloaded": is_overloaded,
    }

    if warning_message:
        result["warningMessage"] = warning_message

    if bottleneck_services:
        result["bottlenecks"] = bottleneck_services

    return result


def _lookup_quota(quotas_dict, model_id):
    """Look up quota for a model ID, handling :1m suffix fallback.
    
    The ':1m' suffix is a local convention indicating 1M context window support.
    It's not a real model variant - it shares the same AWS Service Quotas as the base model.
    When looking up quotas, we try exact match first, then fall back to the base model ID.
    """
    # Try exact match first
    quota = quotas_dict.get(model_id)
    if quota is not None:
        return quota
    
    # If model ID ends with :1m, try base model ID and :0 variant
    if model_id.endswith(":1m"):
        base_id = model_id[:-3]  # Strip ":1m"
        quota = quotas_dict.get(base_id)
        if quota is not None:
            logger.info(f"🔍 Quota lookup: mapped {model_id} → {base_id}")
            return quota
        quota = quotas_dict.get(base_id + ":0")
        if quota is not None:
            logger.info(f"🔍 Quota lookup: mapped {model_id} → {base_id}:0")
            return quota
    
    return None


def _plan_escalation_line(
    *,
    model_id,
    peak_extraction_tpm,
    escalation_rate,
    population,
    escalated_documents,
    escalation_requests_total,
    escalation_tokens_total,
    population_extraction_tokens,
    demand_notes,
):
    """Peak escalation TPM and requests per document, and the note saying why.

    Escalation re-extracts a document that failed validation, so its token
    demand is expressed as a share of extraction's: measured, it is the
    escalation tokens the sample spent over the extraction tokens of the same
    documents; by default, each escalated document is assumed to spend its
    extraction tokens again, so the share is the escalation rate itself.

    The measured rate is used only when the sample holds at least
    `MIN_ESCALATION_SAMPLE_DOCUMENTS` documents with extraction metering **and**
    at least one escalation. A sample with none is not read as a measured zero:
    a history recorded under `fail_action: warn` has no escalations however
    often validation failed, and planning nothing for it is the under-provisioned
    direction.
    """
    measured = (
        population >= MIN_ESCALATION_SAMPLE_DOCUMENTS
        and escalation_requests_total > 0
        and population_extraction_tokens > 0
    )
    if measured:
        token_share = escalation_tokens_total / population_extraction_tokens
        requests_per_doc = escalation_requests_total / population
        demand_notes.append(
            f"Escalation demand on {model_id} uses the rate measured from metering: "
            f"{escalated_documents} of {population} sampled documents escalated "
            f"({escalated_documents / population:.1%}), making "
            f"{requests_per_doc:.2f} escalation requests per document and spending "
            f"{token_share:.1%} of the extraction tokens again."
        )
    else:
        rate = DEFAULT_ESCALATION_RATE if escalation_rate is None else escalation_rate
        source = (
            "the default"
            if escalation_rate is None
            else "the requested"
        )
        if population < MIN_ESCALATION_SAMPLE_DOCUMENTS:
            reason = (
                f"only {population} sampled documents carry extraction metering and "
                f"a measured rate needs at least {MIN_ESCALATION_SAMPLE_DOCUMENTS}"
            )
        else:
            reason = (
                f"none of the {population} sampled documents escalated, which is also "
                f"what a history processed before `fail_action: escalate` looks like"
            )
        token_share = rate
        requests_per_doc = rate * DEFAULT_REQUESTS_PER_ESCALATION
        demand_notes.append(
            f"Escalation demand on {model_id} uses {source} rate of {rate:.1%} of "
            f"documents, because {reason}. Each escalated document is assumed to "
            f"spend its extraction tokens again in "
            f"{DEFAULT_REQUESTS_PER_ESCALATION} request."
        )
    return token_share * peak_extraction_tpm, requests_per_doc


def build_simple_quota_requirements(
    pages_per_hour,
    tokens_per_hour,
    docs_per_hour,
    quotas,
    max_allowed_latency,
    pattern,
    model_config,
    hourly_breakdown,
    latency_distribution=None,
    document_configs=None,
    granular_assessment_enabled=True,
    escalation_rate=None,
    demand_notes=None,
):
    """Build quota requirements analysis using peak hour demand per inference type.
    
    Args:
        granular_assessment_enabled: When False, GranularAssessment requests are excluded from Assessment RPM calculation.
        escalation_rate: Share of documents (0-1) assumed to escalate when the
            metering sample cannot supply a measured rate; None means
            `DEFAULT_ESCALATION_RATE`.
        demand_notes: Optional list this function appends one sentence to for
            each of the Evaluation and Escalation lines it plans, saying which
            basis (measured or derived/default) the line's figures rest on.
    """
    if demand_notes is None:
        demand_notes = []
    requirements = []

    logger.info(f"Starting quota requirements build for {pattern}")
    logger.info(f"Model config: {model_config}")
    logger.info(f"🔍 Granular assessment enabled (in quota builder): {granular_assessment_enabled}")

    # Calculate peak hour demand for each inference type (no artificial factors)
    peak_ocr_tpm = 0
    peak_classification_tpm = 0
    peak_extraction_tpm = 0
    peak_assessment_tpm = 0
    peak_summarization_tpm = 0
    peak_evaluation_tpm = 0
    # LLM comparisons the evaluation configuration implies, per hour. A request
    # count rather than tokens, so it is not scaled to a per-minute figure here.
    peak_evaluation_comparisons_per_hour = 0

    # Add 10% buffer to base demand for safety margin
    BUFFER_FACTOR = 1.1  # 10% buffer
    
    # Every per-step token key is indexed, OCR included. The sole producer of this
    # breakdown is the handler below, whose initialiser writes all five for every
    # hour of the day, so an absent key means the caller assembled a shape this
    # function cannot plan from. Defaulting one of them to zero silently plans no
    # quota at all for that stage, and the failure mode of an under-provisioned
    # quota is production throttling that points nowhere near here; a KeyError
    # names the missing key at the point it is needed.
    for hour_data in hourly_breakdown:
        ocr_tpm = hour_data["ocrTokensPerHour"] / 60 * BUFFER_FACTOR
        classification_tpm = hour_data["classificationTokensPerHour"] / 60 * BUFFER_FACTOR
        extraction_tpm = hour_data["extractionTokensPerHour"] / 60 * BUFFER_FACTOR
        assessment_tpm = hour_data["assessmentTokensPerHour"] / 60 * BUFFER_FACTOR
        summarization_tpm = hour_data["summarizationTokensPerHour"] / 60 * BUFFER_FACTOR
        evaluation_tpm = hour_data["evaluationTokensPerHour"] / 60 * BUFFER_FACTOR

        peak_ocr_tpm = max(peak_ocr_tpm, ocr_tpm)
        peak_classification_tpm = max(peak_classification_tpm, classification_tpm)
        peak_extraction_tpm = max(peak_extraction_tpm, extraction_tpm)
        peak_assessment_tpm = max(peak_assessment_tpm, assessment_tpm)
        peak_summarization_tpm = max(peak_summarization_tpm, summarization_tpm)
        peak_evaluation_tpm = max(peak_evaluation_tpm, evaluation_tpm)
        peak_evaluation_comparisons_per_hour = max(
            peak_evaluation_comparisons_per_hour,
            hour_data["evaluationComparisonsPerHour"],
        )

    logger.info(
        f"🔍 Peak demands (10% buffer applied) - OCR: {peak_ocr_tpm:.0f}, Classification: {peak_classification_tpm:.0f}, Extraction: {peak_extraction_tpm:.0f}, Assessment: {peak_assessment_tpm:.0f}, Summarization: {peak_summarization_tpm:.0f}"
    )
    
    # Map inference types to their peak demands and models
    inference_demands = {}
    if pattern == "pattern-1":
        # Use only configured models - no defaults
        if model_config.get("summarization_model"):
            inference_demands["Summarization"] = (
                peak_summarization_tpm,
                model_config.get("summarization_model"),
            )
    elif pattern == "pattern-2":
        # Use only configured models - no defaults
        if model_config.get("classification_model"):
            inference_demands["Classification"] = (
                peak_classification_tpm,
                model_config.get("classification_model"),
            )
        if model_config.get("extraction_model"):
            inference_demands["Extraction"] = (peak_extraction_tpm, model_config.get("extraction_model"))
        if model_config.get("assessment_model"):
            inference_demands["Assessment"] = (peak_assessment_tpm, model_config.get("assessment_model"))
        if model_config.get("summarization_model"):
            inference_demands["Summarization"] = (
                peak_summarization_tpm,
                model_config.get("summarization_model"),
            )
        # OCR model only included if configured (null means Textract, not Bedrock)
        ocr_model = model_config.get("ocr_model")
        if ocr_model and ocr_model.strip():
            inference_demands["OCR"] = (peak_ocr_tpm, ocr_model.strip())
        # Evaluation's LLM judge and validation escalation are separate demand
        # lines, each on the model that serves it. Escalation's token figure is a
        # share of extraction's and is only known once the metering sample has
        # been read, so it is filled in below.
        if model_config.get("evaluation_model"):
            inference_demands["Evaluation"] = (
                peak_evaluation_tpm,
                model_config.get("evaluation_model"),
            )
        if model_config.get("escalation_model"):
            inference_demands["Escalation"] = (None, model_config.get("escalation_model"))
    else:  # pattern-3
        # Use only configured models - no defaults
        if model_config.get("extraction_model"):
            inference_demands["Extraction"] = (peak_extraction_tpm, model_config.get("extraction_model"))
        if model_config.get("assessment_model"):
            inference_demands["Assessment"] = (peak_assessment_tpm, model_config.get("assessment_model"))
        if model_config.get("summarization_model"):
            inference_demands["Summarization"] = (
                peak_summarization_tpm,
                model_config.get("summarization_model"),
            )
        # OCR model only included if configured (null means Textract, not Bedrock)
        ocr_model = model_config.get("ocr_model")
        if ocr_model and ocr_model.strip():
            inference_demands["OCR"] = (peak_ocr_tpm, ocr_model.strip())

    # Build requirements for each inference type
    logger.info(f"Processing inference demands: {inference_demands}")

    for step_name, (peak_tpm, model_id) in inference_demands.items():
        logger.info(f"🔍 Processing {step_name}: peak_tpm={peak_tpm}, model_id='{model_id}'")

        # Validate model configuration
        if not model_id:
            logger.warning(f"⚠️ Skipping {step_name} - no model configured")
            continue

        # A model whose quota Service Quotas would not return is skipped rather
        # than refused: `get_simple_quotas` has already recorded why, and the
        # handler reports that message beside the rest of the analysis.
        if _lookup_quota(quotas.get("unreadable_models") or {}, model_id) is not None:
            logger.warning(f"⚠️ Skipping {step_name} - the quota for {model_id} could not be read")
            continue

        # Get TPM model quota - REQUIRED, no defaults
        # Uses _lookup_quota to handle :1m suffix fallback (shares quota with base model)
        model_quota_tpm = _lookup_quota(quotas.get("bedrock_models", {}), model_id)
        if model_quota_tpm is None:
            raise ValueError(f"TPM quota not available for model {model_id} ({step_name}). Add model to BEDROCK_MODEL_QUOTA_CODES environment variable.")

        # Get RPM model quota - REQUIRED, no defaults
        # Uses _lookup_quota to handle :1m suffix fallback (shares quota with base model)
        model_quota_rpm = _lookup_quota(quotas.get("bedrock_models_rpm", {}), model_id)
        if model_quota_rpm is None:
            raise ValueError(f"RPM quota not available for model {model_id} ({step_name}). Add model to BEDROCK_MODEL_RPM_QUOTA_CODES environment variable.")

        logger.info(f"🔍 Retrieved quotas for {model_id} ({step_name}): {model_quota_tpm} TPM, {model_quota_rpm} RPM")

        # Try to get actual metering data from DynamoDB table, with fallback to estimation
        dynamodb = boto3.resource('dynamodb')
        metering_table_name = os.environ.get('METERING_TABLE_NAME')
        
        requests_per_doc = 0  # Average requests per document for this step
        # One measured page count per sampled metering record, averaged after the
        # scan. Accumulated rather than folded in as it goes: the running form this
        # replaced was `(running + next) / 2`, which halves the weight of
        # everything already seen at every step, so page counts of 1, 10 and 100
        # reported 52.8 instead of their mean of 37.
        #
        # "Record" rather than "document" because the scan filters the whole table
        # on `Metering` existing, and a document's run snapshots carry that
        # attribute alongside its live item, so a document processed several times
        # contributes a sample each time. That sampling is what the request-rate
        # average above does too and is not changed here.
        measured_page_counts = []
        actual_pages_per_doc = None
        metering_data_available = False
        # True once a recorded Bedrock request for this step has been left out
        # because the configuration excludes the key it was recorded under. That
        # is a different condition from "no request data was ever recorded", and
        # the operator acts on it differently, so the two are not merged below.
        requests_excluded_by_config = False
        # Cleared when the step's request rate has no measurement behind it and
        # none can be inferred, so the RPM row is withheld while the TPM row —
        # which needs no metering — is still reported.
        rpm_measurable = True
        # Escalation only: documents carrying extraction metering (the population
        # an escalation rate is a share of), the documents among them that
        # escalated, and both steps' tokens over that population.
        escalation_population = 0
        escalated_documents = 0
        escalation_requests_total = 0
        escalation_tokens_total = 0.0
        population_extraction_tokens = 0.0

        if metering_table_name:
            try:
                table = dynamodb.Table(metering_table_name)

                # Query recent metering data with pagination support
                MAX_METERING_ITEMS = 100  # Sample up to 100 documents for RPM calculation
                PAGE_SIZE = 50

                items = []
                last_evaluated_key = None
                pages_scanned = 0
                max_pages = (MAX_METERING_ITEMS // PAGE_SIZE) + 1

                while len(items) < MAX_METERING_ITEMS and pages_scanned < max_pages:
                    scan_kwargs = {
                        'FilterExpression': Attr('Metering').exists(),
                        'Limit': PAGE_SIZE
                    }

                    if last_evaluated_key:
                        scan_kwargs['ExclusiveStartKey'] = last_evaluated_key

                    response = table.scan(**scan_kwargs)

                    page_items = response.get('Items', [])
                    items.extend(page_items)
                    pages_scanned += 1

                    last_evaluated_key = response.get('LastEvaluatedKey')
                    if not last_evaluated_key:
                        break

                logger.info(f"🔍 Found {len(items)} metering records (from {pages_scanned} pages)")
                
                # Debug: Show all metering keys from first record
                if items:
                    first_metering = items[0].get('Metering', {})
                    if isinstance(first_metering, str):
                        import json as json_module
                        first_metering = json_module.loads(first_metering)
                    first_metering = convert_decimal_to_float(first_metering)
                    logger.info(f"🔍 Metering keys: {list(first_metering.keys())}")
                
                # Calculate AVERAGE requests per document from metering data
                total_requests = 0
                doc_count = 0
                
                for item in items:
                    metering_data = item.get('Metering', {})
                    if isinstance(metering_data, str):
                        import json as json_module
                        metering_data = json_module.loads(metering_data)
                    # Convert Decimal types to float/int for math operations
                    metering_data = convert_decimal_to_float(metering_data)
                    
                    # This document's page count, as the tracking table stores it.
                    # `PageCount` is the attribute both of its writers set, on the
                    # line next to the `Metering` payload this scan filters on;
                    # `number_of_pages` — read here previously — is a column of the
                    # Athena reporting table and is never an attribute here, so the
                    # measured figure was silently unavailable on every stack and
                    # the report always fell back to the configured page values.
                    # Both writers omit the attribute for a zero page count rather
                    # than storing a zero, but the positive test is made here too:
                    # a document contributing no pages is not a measurement of a
                    # document's length, and resting that on what two files
                    # elsewhere happen to do makes it their property rather than
                    # this function's.
                    if 'PageCount' in item:
                        # float() because convert_decimal_to_float() is recursive and
                        # so is inferred as returning a scalar/dict/list union, which
                        # sum() below cannot accept. A page count is always scalar.
                        pages = float(convert_decimal_to_float(item['PageCount']))
                        if pages > 0:
                            measured_page_counts.append(pages)
                    
                    # Requests this document contributes to this step. A step can
                    # issue several Bedrock calls under distinct metering keys —
                    # agentic extraction records one entry per model or tool
                    # invocation, and Assessment records regular and granular
                    # entries separately — so every matching key is accumulated and
                    # the document counts once towards the average however many it
                    # carried. One accumulator serves both branches below: which of
                    # them runs is fixed by step_name for the whole scan, and
                    # counting per-key in one and per-document in the other is the
                    # defect this replaced.
                    requests_for_doc = 0
                    found_data_for_doc = False

                    for key, value in metering_data.items():
                        # Look for bedrock entries that match the processing step
                        if isinstance(value, dict) and 'bedrock' in key.lower():
                            key_lower = key.lower()
                            
                            # Special handling for Assessment
                            if step_name == "Assessment":
                                is_assessment = key_lower.startswith('assessment/')
                                is_granular = key_lower.startswith('granularassessment/')
                                
                                if is_granular:
                                    # GranularAssessment entry found
                                    if granular_assessment_enabled:
                                        # Count granular requests when enabled
                                        requests = value.get('requests', 0)
                                        if requests > 0:
                                            requests_for_doc += requests
                                            found_data_for_doc = True
                                            logger.info(f"🔍 Document {item.get('ObjectKey', 'unknown')}: GranularAssessment = {requests} requests (granular enabled)")
                                    else:
                                        # Skip GranularAssessment when disabled
                                        if value.get('requests', 0) > 0:
                                            requests_excluded_by_config = True
                                        logger.info(f"🔍 Skipping GranularAssessment (disabled): {key}")
                                elif is_assessment:
                                    # Regular Assessment entry - always use actual requests
                                    requests = value.get('requests', 0)
                                    if requests > 0:
                                        requests_for_doc += requests
                                        found_data_for_doc = True
                                        logger.info(f"🔍 Document {item.get('ObjectKey', 'unknown')}: Assessment = {requests} requests (from {key})")
                                # Continue iterating to find all assessment-related entries
                                continue
                            else:
                                # Substring matching on the step name, except that
                                # escalation and evaluation keys belong to their own
                                # lines (see `_metering_key_belongs_to`).
                                if not _metering_key_belongs_to(step_name, key_lower):
                                    continue
                                
                                # Use actual requests from metering data, continuing
                                # through the remaining keys rather than stopping at
                                # the first match.
                                requests = value.get('requests', 0)
                                if requests > 0:
                                    requests_for_doc += requests
                                    found_data_for_doc = True
                                    logger.info(f"🔍 Document {item.get('ObjectKey', 'unknown')}: {step_name} = {requests} requests (from {key})")

                    if found_data_for_doc:
                        total_requests += requests_for_doc
                        doc_count += 1
                        metering_data_available = True

                    if step_name == "Escalation":
                        bedrock_entries = [
                            (key.lower(), value)
                            for key, value in metering_data.items()
                            if isinstance(value, dict) and "bedrock" in key.lower()
                        ]
                        extraction_entries = [
                            value
                            for key_lower, value in bedrock_entries
                            if _metering_key_belongs_to("Extraction", key_lower)
                            and value.get("requests", 0) > 0
                        ]
                        if extraction_entries:
                            escalation_population += 1
                            population_extraction_tokens += sum(
                                _metered_tokens(value) for value in extraction_entries
                            )
                            if found_data_for_doc:
                                escalated_documents += 1
                                escalation_requests_total += requests_for_doc
                                escalation_tokens_total += sum(
                                    _metered_tokens(value)
                                    for key_lower, value in bedrock_entries
                                    if _metering_key_belongs_to("Escalation", key_lower)
                                )
                
                # Calculate average requests per document
                if doc_count > 0:
                    requests_per_doc = total_requests / doc_count
                    logger.info(f"✅ {step_name}: Average {requests_per_doc:.1f} requests/doc from {doc_count} documents")

                # Mean pages per document over the sampled records, which is the
                # figure an operator checks against their own corpus.
                if measured_page_counts:
                    actual_pages_per_doc = sum(measured_page_counts) / len(
                        measured_page_counts
                    )
                        
            except Exception as e:
                logger.warning(f"⚠️ Could not read metering data for {step_name}: {e}")
        else:
            logger.warning("⚠️ METERING_TABLE_NAME not configured - using estimation")

        if step_name == "Escalation":
            peak_tpm, requests_per_doc = _plan_escalation_line(
                model_id=model_id,
                peak_extraction_tpm=peak_extraction_tpm,
                escalation_rate=escalation_rate,
                population=escalation_population,
                escalated_documents=escalated_documents,
                escalation_requests_total=escalation_requests_total,
                escalation_tokens_total=escalation_tokens_total,
                population_extraction_tokens=population_extraction_tokens,
                demand_notes=demand_notes,
            )
            # The rate is either measured or the stated default, so a request
            # figure always exists; zero only when extraction has no demand.
            metering_data_available = True
        elif step_name == "Evaluation":
            if doc_count > 0:
                demand_notes.append(
                    f"Evaluation demand on {model_id}: {requests_per_doc:.1f} judge "
                    f"requests per document, measured from the metering of {doc_count} "
                    f"evaluated documents. The plan assumes every scheduled document "
                    f"is evaluated."
                )
            elif peak_evaluation_comparisons_per_hour > 0 or peak_tpm > 0:
                demand_notes.append(
                    f"Evaluation demand on {model_id} is derived from the evaluation "
                    f"configuration (one judge request per LLM-compared field per "
                    f"document), because no evaluation metering has been recorded "
                    f"yet. LLM-compared fields inside a list cost one request per "
                    f"pair of rows, so a document with long lists needs more. The "
                    f"plan assumes every scheduled document is evaluated."
                )
        
        # Calculate actual requests per hour based on scheduled docs/hour and avg requests/doc
        actual_requests_per_hour = 0
        if requests_per_doc > 0:
            # Take the busiest hour's docs/hour and multiply by avg requests per doc.
            # RPM is a per-minute limit, so it has to be scaled from one hour, as the
            # peak_*_tpm figures above are: summing all 24 would report a whole day's
            # volume as a per-minute rate, 24x over for a load spread evenly across
            # the day. This maximum is over docsPerHour where TPM's is over that
            # step's tokensPerHour, so the two can land on different hours; that is
            # the conservative answer, since each quota must cover its own worst hour.
            peak_scheduled_docs_per_hour = max(
                (h.get("docsPerHour", 0) for h in hourly_breakdown), default=0
            )
            actual_requests_per_hour = requests_per_doc * peak_scheduled_docs_per_hour
            logger.info(f"🔍 {step_name} RPM calc: {requests_per_doc:.1f} req/doc × {peak_scheduled_docs_per_hour} docs/hour (peak hour) = {actual_requests_per_hour:.1f} requests/hour")
        elif step_name == "Evaluation" and peak_evaluation_comparisons_per_hour > 0:
            # No evaluation metering yet: one judge request per LLM comparison the
            # configuration implies, at the hour that implies the most.
            actual_requests_per_hour = peak_evaluation_comparisons_per_hour
            metering_data_available = True
        
        # If no metering data available and no demand, skip this step quietly
        if (not metering_data_available or actual_requests_per_hour == 0) and peak_tpm == 0:
            logger.info(f"ℹ️ Skipping {step_name} - no demand and no metering data")
            continue
        
        # If there IS demand but no metering data, require metering data
        if not metering_data_available or actual_requests_per_hour == 0:
            # For OCR specifically, if tokens are 0, it means OCR is not being used
            if step_name == "OCR" and peak_tpm == 0:
                logger.info(f"ℹ️ Skipping OCR - no OCR tokens configured (OCR not in use)")
                continue

            # Every recorded request for this step was excluded by the
            # configuration rather than never measured: on a history recorded
            # entirely under GranularAssessment keys, turning granular assessment
            # off leaves Assessment with demand and nothing countable. That is a
            # configuration change, not a gap in the documents, so it costs the
            # step its request rate instead of failing the report other steps are
            # still measurable from. No request figure is invented for it. The
            # message names GranularAssessment because the flag can only be set in
            # the Assessment branch above; a second setter would have to
            # generalise it.
            #
            # Only the RPM row is lost. The TPM row is computed from the
            # operator's own token schedule and the Service Quotas value and
            # reads no metering at all, so withholding it would hide an answer
            # that is fully available — and hide it behind advice to process more
            # documents, which cannot change it. The step keeps its token
            # planning and loses only the figure that genuinely has no
            # measurement behind it.
            if requests_excluded_by_config and not metering_data_available:
                logger.info(
                    f"ℹ️ No RPM row for {step_name} - every recorded Bedrock request for it "
                    f"is under a GranularAssessment key, which is excluded while granular "
                    f"assessment is disabled. Process documents with the current "
                    f"configuration, or re-enable granular assessment, to plan this step's "
                    f"request rate. Its TPM row is unaffected."
                )
                rpm_measurable = False
            else:
                raise ValueError(
                    f"No request count data found for {step_name}. "
                    f"Documents must have metering data with '{step_name.lower()}/bedrock' entries. "
                    f"Process documents through the full workflow to generate metering data."
                )
        
        peak_rpm = (actual_requests_per_hour / 60) * BUFFER_FACTOR
        
        logger.info(f"🔍 RPM calculation: {actual_requests_per_hour} req/hour / 60 * {BUFFER_FACTOR:.2f}x buffer = {peak_rpm:.1f} RPM")
        
        # Log actual page count if found
        if actual_pages_per_doc is not None:
            logger.info(f"📄 Actual pages per document from metering: {actual_pages_per_doc:.1f} (mean of {len(measured_page_counts)} metering records)")
        else:
            logger.info("ℹ️ Using configured page values (no metering data)")

        # A step belongs in the report if it has quota demand of either kind:
        # configured tokens, or Bedrock requests actually recorded against it.
        # The threshold is zero on both terms, and the symmetry is the point —
        # a floor above zero on one of them made the two halves of the rule
        # disagree about what "running" means.
        #
        # Zero rather than some small positive rate because of what an absent
        # row means. The report is the operator's list of quotas to check, and a
        # step with no row is indistinguishable from a step that is switched
        # off. A floor of one request a minute therefore rendered "runs, and
        # needs almost no headroom" identically to "not in the pipeline" — and
        # only for the step whose rate was low, so the report was quietest
        # exactly where it was least expected to be. A small figure describes
        # itself; silence does not, and `requiredQuota` carries the magnitude
        # either way.
        #
        # The skips above have in fact already decided this, and with the
        # threshold at zero this is a floor rather than a filter: it cannot fire.
        # Note that it is *not* true that `peak_rpm > 0` here — the withheld-RPM
        # fall-through above reaches this line with `actual_requests_per_hour`
        # at zero, and so with `peak_rpm` at 0.0. What holds is the disjunction,
        # by two different routes:
        #
        #   * on the ordinary path the second skip's condition was false, so
        #     `actual_requests_per_hour > 0` and therefore `peak_rpm > 0`;
        #   * on the withheld-RPM path `peak_rpm` is 0.0, but the *first* skip
        #     has already continued for any step with `peak_tpm == 0` — its
        #     condition is the second's plus that conjunct — so `peak_tpm > 0`.
        #
        # Either way one term is positive. Replacing the `else` below with an
        # unconditional `raise` leaves every test in this directory passing, so
        # there is deliberately no test for that branch: no input reaches it, and
        # a test asserting its message would be pinning nothing. It is kept so
        # that a step carrying no demand of either kind cannot acquire a row of
        # zeroes if those skips change, and its message names both terms because
        # naming only the token figure described a step dropped for its request
        # rate as having "no demand".
        should_include = peak_tpm > 0 or peak_rpm > 0

        if should_include:
            logger.info(
                f"✅ Including {step_name} with {peak_tpm} TPM ({peak_rpm:.1f} RPM), quotas: {model_quota_tpm} TPM, {model_quota_rpm} RPM"
            )

            # TPM requirement
            tpm_quota_display = f"{model_quota_tpm:,}"
            tpm_status = "success" if peak_tpm <= model_quota_tpm else "warning"
            if peak_tpm == 0:
                tpm_status_text = "✅ No Demand"
            else:
                tpm_status_text = (
                    "✅ Sufficient" if peak_tpm <= model_quota_tpm else "⚠️ Increase Needed"
                )
            # Reported past 100%, because the size of a shortfall is the whole
            # decision the operator is making. Capped, a plan needing five times
            # its quota and one needing 1.01 times were the same number, so the
            # headline could not tell a near miss from a request that has to be
            # escalated. `status` and `requiredQuota` already say a shortfall
            # exists and how large it is; capping this made the one field
            # expressing it as a ratio the only one that hid it.
            #
            # Nothing downstream constrains it to 100, and in fact nothing
            # downstream reads it: `sanitize_quota_requirements` in
            # `src/lambda/calculate_capacity_resolver/index.py` rebuilds every row
            # from the five fields the GraphQL type declares, so this one does not
            # cross the API boundary at all. That, rather than the UI's TypeScript
            # interface, is the durable reason — an interface is one line away
            # from declaring the field, whereas the resolver actively strips it.
            #
            # So this is an internal figure today. It is still worth being a true
            # ratio: the percentages the UI displays are recomputed in the browser
            # from `requiredQuota` and `currentQuota` and have never been capped,
            # so a capped value here disagreed with what the operator was shown
            # for the same quantity, and would have carried that disagreement
            # into whatever surfaces this field next. There is no bar or
            # fixed-width gauge anywhere that a value above 100 could overflow.
            tpm_utilization_percent = (
                (peak_tpm / model_quota_tpm) * 100
                if peak_tpm > 0 and model_quota_tpm > 0
                else 0
            )

            # Extract readable model name from model ID
            model_display_name = model_id.split('.')[-1].split(':')[0]  # e.g., "claude-3-haiku-20240307-v1"
            
            tpm_requirement = {
                "service": f"{step_name} ({model_display_name}) - TPM",
                "category": "Bedrock Models TPM",
                "currentQuota": tpm_quota_display,
                "requiredQuota": f"{round(peak_tpm):,}",
                "status": tpm_status,
                "statusText": tpm_status_text,
                "utilizationPercent": tpm_utilization_percent,
                "usedFor": step_name,
                "modelId": model_id,
                "quotaType": "TPM",
            }
            requirements.append(tpm_requirement)

            # RPM requirement. Withheld, rather than reported as zero, when the
            # request rate has no measurement behind it: a "0 RPM" row would read
            # as a measured absence of requests rather than as an absence of
            # measurement, and the TPM row above is the half of this step that is
            # genuinely known. The `peak_rpm` of 0.0 that the log above prints for
            # this step is the arithmetic on an unmeasured zero, which is why it
            # is not published as a row.
            if rpm_measurable:
                rpm_quota_display = f"{model_quota_rpm:,}"
                rpm_status = "success" if peak_rpm <= model_quota_rpm else "warning"
                if peak_rpm == 0:
                    rpm_status_text = "✅ No Demand"
                else:
                    rpm_status_text = (
                        "✅ Sufficient" if peak_rpm <= model_quota_rpm else "⚠️ Increase Needed"
                    )
                # Uncapped for the same reason as the TPM figure above. Written
                # out twice because the two rows are built separately, so a cap
                # removed from one says nothing about the other.
                rpm_utilization_percent = (
                    (peak_rpm / model_quota_rpm) * 100
                    if peak_rpm > 0 and model_quota_rpm > 0
                    else 0
                )

                rpm_requirement = {
                    "service": f"{step_name} ({model_display_name}) - RPM",
                    "category": "Bedrock Models RPM",
                    "currentQuota": rpm_quota_display,
                    "requiredQuota": f"{round(peak_rpm):,}",
                    "status": rpm_status,
                    "statusText": rpm_status_text,
                    "utilizationPercent": rpm_utilization_percent,
                    "usedFor": step_name,
                    "modelId": model_id,
                    "quotaType": "RPM",
                }
                requirements.append(rpm_requirement)
        else:
            logger.info(
                f"❌ Skipping {step_name} - no demand of either kind "
                f"(peak_tpm={peak_tpm}, peak_rpm={peak_rpm:.3f})"
            )

    logger.info(f"Built {len(requirements)} quota requirements")
    return requirements


def lambda_handler(event: Dict[str, Any], context) -> Dict[str, Any]:
    """Simplified capacity calculation function with proper JSON handling."""

    try:
        # Validate environment variables on cold start (cached globally)
        try:
            env_vars = get_validated_env_vars()
            logger.info("✅ Environment variables validated successfully")
        except ValidationError as e:
            logger.error(f"❌ Environment validation failed: {e}")
            return {
                "success": False,
                "errorMessage": f"Configuration error: {str(e)}",
                "metrics": [{"label": "Status", "value": "Configuration Error"}],
                "quotaRequirements": [],
                "latencyDistribution": {
                    "p50": "0s", "p75": "0s", "p90": "0s", "p95": "0s", "p99": "0s",
                    "baseLatency": "0s", "queueLatency": "0s", "totalLatency": "0s",
                    "exceedsLimit": False, "maxAllowed": "0s",
                },
                "calculationDetails": {"quotasUsed": {"bedrock_models": {}}},
                "recommendations": [f"❌ Configuration error: {str(e)[:200]}"],
            }

        # The 1000-character cap bounds log volume; it does not redact anything,
        # so the sanitizer still has to run first. This function is reachable from
        # the resolver below, which forwards the caller's AppSync event in full.
        logger.info(
            "Received event: "
            f"{json.dumps(sanitize_event_for_logging(event), default=str)[:1000]}"
        )

        # Handle different event formats (direct call vs GraphQL resolver)
        if "body" in event:
            # Called from HTTP API Gateway
            body_data = event["body"]
            if isinstance(body_data, str):
                # Validate and parse JSON with size limits
                try:
                    input_data = sanitize_json_input(body_data, max_size_bytes=1_000_000)
                except ValidationError as e:
                    logger.error(f"❌ Input validation error: {e}")
                    return {
                        "statusCode": 400,
                        "body": json.dumps(
                            {
                                "success": False,
                                "errorMessage": f"Invalid input: {str(e)}",
                            }
                        ),
                    }
            else:
                input_data = body_data
        elif "arguments" in event:
            # Called from AppSync GraphQL resolver - input is a JSON string
            raw_input = event.get("arguments", {}).get("input", "{}")
            logger.info(f"🔍 GraphQL resolver input (type={type(raw_input).__name__}): {str(raw_input)[:500]}")

            if isinstance(raw_input, str):
                try:
                    input_data = sanitize_json_input(raw_input, max_size_bytes=1_000_000)
                except ValidationError as e:
                    logger.error(f"❌ Input validation error from GraphQL: {e}")
                    return {
                        "success": False,
                        "errorMessage": f"Invalid input: {str(e)}",
                    }
            elif isinstance(raw_input, dict):
                input_data = raw_input
            else:
                return {
                    "success": False,
                    "errorMessage": f"Unexpected input type: {type(raw_input).__name__}",
                }
        else:
            # Direct invocation with input at root level
            input_data = event

        # Validate capacity calculation input parameters
        try:
            validate_capacity_input(input_data)
            # From here on every numeric field is a number: a value sent as text
            # would otherwise be repeated, not multiplied, by the arithmetic below.
            input_data = normalize_capacity_input(input_data)
            logger.info("✅ Input parameters validated successfully")
        except ValidationError as e:
            logger.error(f"❌ Input parameter validation failed: {e}")
            error_result = {
                "success": False,
                "errorMessage": f"Invalid input parameters: {str(e)}",
                "metrics": [{"label": "Status", "value": "Validation Error"}],
                "quotaRequirements": [],
                "latencyDistribution": {
                    "p50": "0s", "p75": "0s", "p90": "0s", "p95": "0s", "p99": "0s",
                    "baseLatency": "0s", "queueLatency": "0s", "totalLatency": "0s",
                    "exceedsLimit": False, "maxAllowed": "0s",
                },
                "calculationDetails": {"quotasUsed": {"bedrock_models": {}}},
                "recommendations": [f"❌ {str(e)[:200]}"],
            }
            if "body" in event:
                return {"statusCode": 400, "body": json.dumps(error_result)}
            else:
                return error_result

        # Parse input for capacity calculation
        document_configs = input_data.get("documentConfigs", [])
        pattern = input_data.get("pattern", "pattern-2")

        logger.debug(f"🔍 DEBUG: input_data keys: {list(input_data.keys())}")
        logger.debug(
            f"🔍 DEBUG: maxAllowedLatency value: {input_data.get('maxAllowedLatency')}"
        )

        # Normalize pattern format and validate supported patterns
        if pattern.startswith("PATTERN-"):
            pattern = pattern.lower()

        # The unified pattern's pipeline mode is what the `pattern-2` sizing path models
        if pattern == "unified":
            logger.info(f"ℹ️ Unified pattern detected, treating as pattern-2 for capacity planning")
            pattern = "pattern-2"

        if pattern != "pattern-2":
            logger.error(f"❌ Unsupported pattern: {pattern}")
            error_result = {
                "success": False,
                "errorMessage": f"Capacity planning supports pipeline mode (Textract + Bedrock) only; Blueprint mode is not supported. Received pattern: {pattern}",
                "metrics": [
                    {"label": "Status", "value": "Unsupported Pattern"},
                    {"label": "Pattern", "value": pattern},
                ],
                "quotaRequirements": [],
                "latencyDistribution": {
                    "p50": "0s", "p75": "0s", "p90": "0s", "p95": "0s", "p99": "0s",
                    "baseLatency": "0s", "queueLatency": "0s", "totalLatency": "0s",
                    "exceedsLimit": False, "maxAllowed": "0s",
                },
                "calculationDetails": {"quotasUsed": {"bedrock_models": {}}},
                "recommendations": [f"❌ Capacity planning supports pipeline mode only. Received pattern: {pattern}"],
            }
            if "body" in event:
                return {"statusCode": 400, "body": json.dumps(error_result)}
            else:
                return error_result

        max_allowed_latency = input_data.get("maxAllowedLatency") or input_data.get(
            "max_allowed_latency"
        )
        if max_allowed_latency:
            max_allowed_latency = float(max_allowed_latency)
        else:
            raise ValueError("maxAllowedLatency or max_allowed_latency is required")

        if not document_configs:
            error_result = {
                "success": False,
                "errorMessage": "No document configurations provided",
                "metrics": [
                    {"label": "Status", "value": "Missing Configuration"},
                    {"label": "Details", "value": "Add document types first"},
                ],
                "quotaRequirements": [],
                "latencyDistribution": {
                    "p50": "0s", "p75": "0s", "p90": "0s", "p95": "0s", "p99": "0s",
                    "baseLatency": "0s", "queueLatency": "0s", "totalLatency": "0s",
                    "exceedsLimit": False, "maxAllowed": "0s",
                },
                "calculationDetails": {"quotasUsed": {"bedrock_models": {}}},
                "recommendations": ["❌ No document configurations provided. Add document types in the Document Processing section."],
            }
            if "body" in event:
                return {"statusCode": 400, "body": json.dumps(error_result)}
            else:
                return error_result

        # Parse user config with proper error handling
        user_config_str = input_data.get("userConfig", "{}")
        user_config = {}
        if isinstance(user_config_str, str):
            if user_config_str.strip() and user_config_str.strip() != "{}":
                try:
                    user_config = json.loads(user_config_str)
                except json.JSONDecodeError as e:
                    logger.warning(f"⚠️ Error parsing user config: {e}, using empty config")
                    user_config = {}
        elif isinstance(user_config_str, dict):
            user_config = user_config_str

        # Get granular assessment enabled flag - defaults to True if not specified
        granular_assessment_enabled = input_data.get("granularAssessmentEnabled", True)
        logger.info(f"🔍 Granular assessment enabled: {granular_assessment_enabled}")

        # Get model configuration
        model_config = {
            "classification_model": user_config.get("classification_model", ""),
            "extraction_model": user_config.get("extraction_model", ""),
            "assessment_model": user_config.get("assessment_model", ""),
            "summarization_model": user_config.get("summarization_model", ""),
            "ocr_model": user_config.get("ocr_model", ""),
            # Set by the caller only while the feature is on: evaluation enabled,
            # and validation failures escalating (`fail_action: escalate`).
            "evaluation_model": user_config.get("evaluation_model", ""),
            "escalation_model": user_config.get("escalation_model", ""),
        }

        # Share of documents assumed to escalate when metering cannot measure it.
        # Range-checked by `validate_capacity_input`.
        escalation_rate = input_data.get("escalationRate")
        if escalation_rate is not None and escalation_rate != "":
            escalation_rate = float(escalation_rate)
        else:
            escalation_rate = None

        logger.info(f"Model config for quota builder: {model_config}")

        # Get quotas with Applied account-level values
        # Only for the models this plan's steps call (#2024).
        quotas = get_simple_quotas(plan_model_ids(pattern, model_config))

        # Process time slots with proper JSON handling
        time_slots = []
        if "timeSlots" in input_data:
            time_slots_json = input_data["timeSlots"]
            if isinstance(time_slots_json, str):
                try:
                    time_slots = json.loads(time_slots_json)
                except json.JSONDecodeError as e:
                    logger.warning(f"⚠️ Error parsing time slots: {e}")
                    time_slots = []
            else:
                time_slots = time_slots_json

        # Initialize all 24 hours with zero values
        hourly_breakdown = {}
        for hour in range(24):
            hourly_breakdown[hour] = {
                "hour": hour,
                "docsPerHour": 0,
                "pagesPerHour": 0,
                "tokensPerHour": 0,
                "ocrTokensPerHour": 0,  # Add OCR tokens tracking
                "classificationTokensPerHour": 0,
                "extractionTokensPerHour": 0,
                "assessmentTokensPerHour": 0,
                "summarizationTokensPerHour": 0,
                "evaluationTokensPerHour": 0,
                "evaluationComparisonsPerHour": 0,
                "documentType": "No processing scheduled",
            }

        # Each slot names its document type, so the configs are indexed once rather
        # than scanned per slot, which made the work the product of the two lists.
        # The first config of a type wins, as the scan's did.
        configs_by_type = {}
        for dc in document_configs:
            configs_by_type.setdefault(dc.get("type"), dc)

        # Process each time slot
        for slot in time_slots:
            hour = int(slot.get("hour", 0))
            doc_type = slot.get("documentType", "Unknown")
            docs_per_hour = int(slot.get("docsPerHour", 0))

            if docs_per_hour > 0:
                # Find document config for this type
                doc_config = configs_by_type.get(doc_type, {})
                avg_pages = doc_config.get("avgPages", 0)
                if avg_pages == 0:
                    raise ValueError(f"No page data for document type '{doc_type}'. Populate tokens from processed documents or enter avgPages manually.")
                ocr_tokens = doc_config.get("ocrTokens", 0)  # Add OCR tokens
                classification_tokens = doc_config.get("classificationTokens", 0)
                extraction_tokens = doc_config.get("extractionTokens", 0)
                summarization_tokens = doc_config.get("summarizationTokens", 0)
                assessment_tokens = doc_config.get("assessmentTokens", 0)
                # Judge requests one document of this type makes: the LLM-compared
                # fields of its class schema, counted by the caller. Tokens are the
                # measured figure when the type has one, else that count at the
                # per-comparison estimate.
                evaluation_comparisons = float(
                    doc_config.get("evaluationComparisons", 0) or 0
                )
                evaluation_tokens = float(doc_config.get("evaluationTokens", 0) or 0)
                if evaluation_tokens <= 0:
                    evaluation_tokens = (
                        evaluation_comparisons * DEFAULT_EVALUATION_TOKENS_PER_COMPARISON
                    )

                logger.info(
                    f"🔍 Hour {hour}, DocType: {doc_type}, DocsPerHour: {docs_per_hour}, OCR tokens: {ocr_tokens}"
                )

                # Update hourly breakdown
                hourly_breakdown[hour]["docsPerHour"] += docs_per_hour
                hourly_breakdown[hour]["pagesPerHour"] += docs_per_hour * avg_pages
                hourly_breakdown[hour]["ocrTokensPerHour"] += (
                    ocr_tokens * docs_per_hour
                )  # Add OCR tokens
                hourly_breakdown[hour]["classificationTokensPerHour"] += (
                    classification_tokens * docs_per_hour
                )
                hourly_breakdown[hour]["extractionTokensPerHour"] += (
                    extraction_tokens * docs_per_hour
                )
                hourly_breakdown[hour]["assessmentTokensPerHour"] += (
                    assessment_tokens * docs_per_hour
                )
                hourly_breakdown[hour]["summarizationTokensPerHour"] += (
                    summarization_tokens * docs_per_hour
                )
                hourly_breakdown[hour]["evaluationTokensPerHour"] += (
                    evaluation_tokens * docs_per_hour
                )
                hourly_breakdown[hour]["evaluationComparisonsPerHour"] += (
                    evaluation_comparisons * docs_per_hour
                )

                # Pattern-1 (BDA) only uses summarization tokens
                if pattern == "pattern-1":
                    total_tokens_for_slot = summarization_tokens * docs_per_hour
                else:
                    total_tokens_for_slot = (
                        ocr_tokens
                        + classification_tokens
                        + extraction_tokens
                        + assessment_tokens
                        + summarization_tokens
                    ) * docs_per_hour
                hourly_breakdown[hour]["tokensPerHour"] += total_tokens_for_slot
                hourly_breakdown[hour]["documentType"] = doc_type

        # Convert to list for all 24 hours
        hourly_breakdown_list = []
        for hour in range(24):
            hourly_breakdown_list.append(hourly_breakdown[hour])

        # Calculate totals
        total_docs_per_hour = 0
        total_pages_per_hour = 0
        total_tokens_per_hour = 0

        for doc_config in document_configs:
            docs_per_hour_config = doc_config.get("docsPerHour", 0)
            avg_pages = doc_config.get("avgPages", 0)
            if avg_pages == 0 and docs_per_hour_config > 0:
                raise ValueError(f"No page data for document type '{doc_config.get('type', 'Unknown')}'. Populate tokens from processed documents or enter avgPages manually.")

            ocr_tokens_per_doc = doc_config.get("ocrTokens", 0)
            classification_tokens_per_doc = doc_config.get("classificationTokens", 0)
            extraction_tokens_per_doc = doc_config.get("extractionTokens", 0)
            summarization_tokens_per_doc = doc_config.get("summarizationTokens", 0)
            assessment_tokens_per_doc = doc_config.get("assessmentTokens", 0)

            # Pattern-1 (BDA) only uses summarization tokens
            if pattern == "pattern-1":
                doc_total_tokens = summarization_tokens_per_doc
            else:
                doc_total_tokens = (
                    ocr_tokens_per_doc
                    + classification_tokens_per_doc
                    + extraction_tokens_per_doc
                    + assessment_tokens_per_doc
                    + summarization_tokens_per_doc
                )

            total_docs_per_hour += docs_per_hour_config
            total_pages_per_hour += docs_per_hour_config * avg_pages
            total_tokens_per_hour += doc_total_tokens * docs_per_hour_config

        # Per-request latency history window from the UI time range selector.
        # Held as a local and passed down rather than written into os.environ: the
        # container outlives the request, so an environment write made this
        # request's choice the default for every later invocation the same
        # container served.
        latency_metrics_hours_input = input_data.get("latencyMetricsHours")
        latency_metrics_hours = None
        if latency_metrics_hours_input:
            latency_metrics_hours = int(latency_metrics_hours_input)
            # No cache reset: entries are keyed by window, so this request's
            # choice neither clears nor replaces what other callers are served.
            logger.info(f"🔍 Using latency metrics time range from UI: {latency_metrics_hours_input}h")

        # Calculate latency distribution based on processing pattern and load
        latency_distribution = calculate_latency_distribution(
            total_docs_per_hour,
            total_pages_per_hour,
            total_tokens_per_hour,
            pattern,
            max_allowed_latency,
            quotas,
            document_configs,
            latency_metrics_hours,
            model_config,
        )

        # Build quota requirements using Applied account-level quota values
        # Pass granular_assessment_enabled directly (not via latency_distribution)
        demand_notes = []
        quota_requirements = build_simple_quota_requirements(
            total_pages_per_hour,
            total_tokens_per_hour,
            total_docs_per_hour,
            quotas,
            max_allowed_latency,
            pattern,
            model_config,
            hourly_breakdown_list,
            latency_distribution,  # Pass latency distribution for concurrency calculation
            document_configs,  # Pass document configs for request count data
            granular_assessment_enabled,  # Pass granular assessment flag directly
            escalation_rate=escalation_rate,
            demand_notes=demand_notes,
        )

        logger.info(f"Returning {len(quota_requirements)} quota requirements")

        # Build result - only include fields that exist in GraphQL CapacityResult schema
        result = {
            "success": True,
            "metrics": [
                {"label": "Total Docs", "value": f"{int(total_docs_per_hour):,}"},
                {"label": "Total Pages", "value": f"{int(total_pages_per_hour):,}"},
                {
                    "label": "Total Tokens",
                    "value": f"{total_tokens_per_hour / 1000000:.2f}M",
                },
            ],
            "quotaRequirements": quota_requirements,
            "latencyDistribution": latency_distribution,
            "calculationDetails": {
                "quotasUsed": {
                    "bedrock_models": quotas.get("bedrock_models", {})
                }
            },
            # A quota that could not be read is reported first, so the page's
            # warning banner says which model's steps the analysis left out.
            # Only for models the plan calls: when `get_simple_quotas` read the
            # whole code map (no plan model had an entry), its unreadable entries
            # include models this plan never uses, and the banner would name them.
            "recommendations": [
                message
                for model_id, message in (quotas.get("unreadable_models") or {}).items()
                if any(
                    _lookup_quota({model_id: message}, planned) is not None
                    for planned in plan_model_ids(pattern, model_config)
                )
            ]
            # Which basis the Evaluation and Escalation lines rest on — for
            # escalation, the measured or the default rate, and its value.
            + demand_notes
            + generate_adaptive_recommendations(
                latency_distribution,
                quota_requirements,
                total_docs_per_hour,
                pattern,
                document_configs,
            ),
            "errorMessage": None,
        }

        # Return in format expected by GraphQL resolver if called from resolver
        if "body" in event:
            return {"statusCode": 200, "body": json.dumps(result)}
        else:
            return result

    except Exception as e:
        request_id = getattr(context, "aws_request_id", None) or "unknown"
        logger.error(f"❌ Error in lambda_handler (request {request_id}): {type(e).__name__}: {e}")
        import traceback

        traceback.print_exc()
        # Not the exception text, which for an AWS error names this function's role
        # and for a fault in this code is interpreter detail: see caller_safe_detail.
        detail = f"{caller_safe_detail(e)}. Request ID: {request_id}"

        # Return complete error response with all expected GraphQL fields
        # to prevent AppSync from returning null
        # Note: Must match GraphQL CapacityResult schema exactly
        error_result = {
            "success": False,
            "errorMessage": f"Capacity calculation failed: {detail}",
            "metrics": [
                {"label": "Status", "value": "Error"},
                {"label": "Details", "value": detail[:100]},  # Truncate long errors
            ],
            "quotaRequirements": [],
            "latencyDistribution": {
                "p50": "0s",
                "p75": "0s",
                "p90": "0s",
                "p95": "0s",
                "p99": "0s",
                "baseLatency": "0s",
                "queueLatency": "0s",
                "totalLatency": "0s",
                "exceedsLimit": False,
                "maxAllowed": "0s",
            },
            "calculationDetails": {
                "quotasUsed": {
                    "bedrock_models": {}
                }
            },
            "recommendations": [f"❌ Error: {detail}"],
        }

        if "body" in event:
            return {"statusCode": 500, "body": json.dumps(error_result)}
        else:
            return error_result
