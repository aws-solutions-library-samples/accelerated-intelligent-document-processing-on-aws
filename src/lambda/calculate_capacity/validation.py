# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Environment variable and input validation for capacity planning Lambda.

This module provides validation functions to ensure all required configuration
is present and valid before processing capacity calculations.
"""

import json
import math
import os
from typing import Dict, Any, List, Optional


class ValidationError(Exception):
    """Raised when validation fails."""
    pass


# Upper bounds on what one request may ask the calculator to do. The work is linear
# in the number of document types and time slots, so these bound the cost of one
# estimate as well as rejecting values no real plan has. Each is well above what the
# Capacity Planning screen produces: it offers one document type per configured
# class, and fills at most one slot per type per hour.
MAX_DOCUMENT_CONFIGS = 200
MAX_TIME_SLOTS = 24 * MAX_DOCUMENT_CONFIGS
MAX_DOCUMENT_TYPE_LENGTH = 256
# JSON nesting of the parsed request. The deepest legitimate path is the request
# object, a list, and an entry object.
MAX_INPUT_DEPTH = 8
# The screen's longest history window is "All time", 8760 hours.
MAX_LATENCY_METRICS_HOURS = 8760
MAX_LATENCY_SECONDS = 3600
MAX_DOCS_PER_HOUR = 10_000_000
MAX_AVG_PAGES = 100_000
MAX_TOKENS_PER_DOCUMENT = 1_000_000_000
MAX_EVALUATION_COMPARISONS = 100_000
# The longest text a numeric field may be sent as. Form fields arrive as text, so a
# number may be a string, but the calculator multiplies these values, and a string
# multiplied by an integer is that string repeated: its length, not its value, would
# decide how much memory one estimate takes. Every value the limits above allow fits
# in far fewer characters.
MAX_NUMERIC_TEXT_LENGTH = 32

# documentConfigs[] numeric fields and the largest value each may take.
DOCUMENT_CONFIG_NUMERIC_LIMITS = {
    'avgPages': MAX_AVG_PAGES,
    'docsPerHour': MAX_DOCS_PER_HOUR,
    'ocrTokens': MAX_TOKENS_PER_DOCUMENT,
    'classificationTokens': MAX_TOKENS_PER_DOCUMENT,
    'extractionTokens': MAX_TOKENS_PER_DOCUMENT,
    'assessmentTokens': MAX_TOKENS_PER_DOCUMENT,
    'summarizationTokens': MAX_TOKENS_PER_DOCUMENT,
    'evaluationTokens': MAX_TOKENS_PER_DOCUMENT,
    'evaluationComparisons': MAX_EVALUATION_COMPARISONS,
}


def _finite_number(value: Any) -> Optional[float]:
    """``value`` as a finite float, or ``None`` when it is not a number.

    ``float()`` accepts ``"nan"``, ``"inf"`` and JSON's ``NaN``/``Infinity``, and
    every comparison against NaN is false, so a range check alone lets NaN through.
    Booleans are not numbers here.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and len(value) > MAX_NUMERIC_TEXT_LENGTH:
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _whole_number(value: Any) -> int:
    """``int(value)`` for a value no longer than ``MAX_NUMERIC_TEXT_LENGTH``.

    Raises ``ValueError`` for longer text, so a caller's existing ``int()`` error
    arm reports it; ``int()`` of a long digit string costs time quadratic in its
    length.
    """
    if isinstance(value, str) and len(value) > MAX_NUMERIC_TEXT_LENGTH:
        raise ValueError('numeric text is too long')
    return int(value)


def _depth_exceeds(value: Any, limit: int) -> bool:
    """True when ``value`` nests lists and objects more than ``limit`` deep.

    Iterative, so the check itself cannot hit the recursion limit.
    """
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        if depth > limit:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False


def validate_required_env_vars() -> Dict[str, Any]:
    """
    Validate all required environment variables at Lambda startup.

    Returns:
        Dict containing parsed and validated environment variables

    Raises:
        ValidationError: If any required environment variable is missing or invalid
    """
    errors = []
    validated = {}

    # Required DynamoDB tables
    tracking_table = os.environ.get('TRACKING_TABLE')
    if not tracking_table:
        errors.append('TRACKING_TABLE environment variable is required')
    else:
        validated['tracking_table'] = tracking_table

    metering_table = os.environ.get('METERING_TABLE_NAME')
    if not metering_table:
        errors.append('METERING_TABLE_NAME environment variable is required')
    else:
        validated['metering_table'] = metering_table

    # Required Lambda memory configuration
    lambda_memory_gb = os.environ.get('LAMBDA_MEMORY_GB')
    if not lambda_memory_gb:
        errors.append('LAMBDA_MEMORY_GB environment variable is required')
    else:
        try:
            validated['lambda_memory_gb'] = float(lambda_memory_gb)
            if validated['lambda_memory_gb'] <= 0:
                errors.append('LAMBDA_MEMORY_GB must be a positive number')
        except ValueError:
            errors.append(f'LAMBDA_MEMORY_GB must be a valid number, got: {lambda_memory_gb}')

    # Required recommendation thresholds
    threshold_vars = {
        'RECOMMENDATION_HIGH_COMPLEXITY_THRESHOLD': float,
        'RECOMMENDATION_MEDIUM_COMPLEXITY_THRESHOLD': float,
        'RECOMMENDATION_HIGH_LOAD_THRESHOLD': float,
        'RECOMMENDATION_MEDIUM_LOAD_THRESHOLD': float,
        'RECOMMENDATION_HIGH_LATENCY_THRESHOLD': int,
        'RECOMMENDATION_LARGE_DOC_THRESHOLD': int,
        'RECOMMENDATION_HIGH_PAGE_THRESHOLD': int,
    }

    for var_name, var_type in threshold_vars.items():
        value = os.environ.get(var_name)
        if not value:
            errors.append(f'{var_name} environment variable is required')
        else:
            try:
                validated[var_name.lower()] = var_type(value)
            except ValueError:
                errors.append(f'{var_name} must be a valid {var_type.__name__}, got: {value}')

    # Required document complexity thresholds
    complexity_vars = {
        'MEDIUM_COMPLEXITY_THRESHOLD': int,
        'HIGH_COMPLEXITY_THRESHOLD': int,
        'PAGE_COMPLEXITY_FACTOR': float,
        'HIGH_COMPLEXITY_MULTIPLIER': float,
        'MEDIUM_COMPLEXITY_MULTIPLIER': float,
    }

    for var_name, var_type in complexity_vars.items():
        value = os.environ.get(var_name)
        if not value:
            errors.append(f'{var_name} environment variable is required')
        else:
            try:
                validated[var_name.lower()] = var_type(value)
            except ValueError:
                errors.append(f'{var_name} must be a valid {var_type.__name__}, got: {value}')

    # Required token calculation
    min_tokens = os.environ.get('MIN_TOKENS_PER_REQUEST')
    if not min_tokens:
        errors.append('MIN_TOKENS_PER_REQUEST environment variable is required')
    else:
        try:
            validated['min_tokens_per_request'] = int(min_tokens)
            if validated['min_tokens_per_request'] <= 0:
                errors.append('MIN_TOKENS_PER_REQUEST must be a positive integer')
        except ValueError:
            errors.append(f'MIN_TOKENS_PER_REQUEST must be a valid integer, got: {min_tokens}')

    # Required Bedrock model quota codes (JSON)
    tpm_codes = os.environ.get('BEDROCK_MODEL_QUOTA_CODES')
    if not tpm_codes:
        errors.append('BEDROCK_MODEL_QUOTA_CODES environment variable is required')
    else:
        try:
            validated['bedrock_model_quota_codes'] = json.loads(tpm_codes)
            if not isinstance(validated['bedrock_model_quota_codes'], dict):
                errors.append('BEDROCK_MODEL_QUOTA_CODES must be a JSON object')
            elif not validated['bedrock_model_quota_codes']:
                errors.append('BEDROCK_MODEL_QUOTA_CODES cannot be empty')
        except json.JSONDecodeError as e:
            errors.append(f'BEDROCK_MODEL_QUOTA_CODES must be valid JSON: {e}')

    # Required Bedrock model RPM quota codes (JSON)
    rpm_codes = os.environ.get('BEDROCK_MODEL_RPM_QUOTA_CODES')
    if not rpm_codes:
        errors.append('BEDROCK_MODEL_RPM_QUOTA_CODES environment variable is required')
    else:
        try:
            validated['bedrock_model_rpm_quota_codes'] = json.loads(rpm_codes)
            if not isinstance(validated['bedrock_model_rpm_quota_codes'], dict):
                errors.append('BEDROCK_MODEL_RPM_QUOTA_CODES must be a JSON object')
            elif not validated['bedrock_model_rpm_quota_codes']:
                errors.append('BEDROCK_MODEL_RPM_QUOTA_CODES cannot be empty')
        except json.JSONDecodeError as e:
            errors.append(f'BEDROCK_MODEL_RPM_QUOTA_CODES must be valid JSON: {e}')

    if errors:
        error_msg = 'Environment variable validation failed:\n' + '\n'.join(f'  - {e}' for e in errors)
        raise ValidationError(error_msg)

    return validated


def sanitize_json_input(input_str: str, max_size_bytes: int = 1_000_000) -> Dict[str, Any]:
    """
    Safely parse and validate JSON input with size limits.

    Args:
        input_str: JSON string to parse
        max_size_bytes: Maximum allowed size in bytes (default 1MB)

    Returns:
        Parsed JSON object

    Raises:
        ValidationError: If input is invalid or exceeds size limit
    """
    if not isinstance(input_str, str):
        raise ValidationError(f'Input must be a string, got {type(input_str).__name__}')

    # Check size limit
    if len(input_str.encode('utf-8')) > max_size_bytes:
        raise ValidationError(f'Input exceeds maximum size of {max_size_bytes} bytes')

    # Parse JSON with error handling. A deeply nested document exhausts the parser's
    # recursion limit before any check below could run.
    try:
        data = json.loads(input_str)
    except json.JSONDecodeError as e:
        raise ValidationError(f'Invalid JSON format: {e}')
    except RecursionError:
        raise ValidationError(f'Input nests deeper than {MAX_INPUT_DEPTH} levels')

    if not isinstance(data, dict):
        raise ValidationError(f'Input must be a JSON object, got {type(data).__name__}')

    return data


def validate_capacity_input(input_data: Dict[str, Any]) -> None:
    """
    Validate capacity calculation input parameters.

    Args:
        input_data: Parsed input data dictionary

    Raises:
        ValidationError: If input parameters are invalid
    """
    errors = []

    if _depth_exceeds(input_data, MAX_INPUT_DEPTH):
        raise ValidationError(
            f'Input validation failed:\n  - input nests deeper than {MAX_INPUT_DEPTH} levels'
        )

    # Validate pattern
    pattern = input_data.get('pattern')
    if not pattern:
        errors.append('pattern is required')
    elif pattern not in ('pattern-2', 'unified'):
        errors.append(f'Only pattern-2 and unified patterns are supported, got: {pattern}')

    # Validate maxAllowedLatency. The two spellings are alternatives, and which one
    # supplied the value is decided on whether it is present rather than on whether
    # it is truthy: `0` is a value an operator can type, and reading it as absent
    # reported a field they did fill in as missing and put the "must be positive"
    # check below out of reach of the one value that can reach it. An empty string
    # counts as not supplied, as it does for the numeric document fields further
    # down, so clearing the field still reads as a missing value rather than as a
    # malformed number.
    max_latency = None
    for latency_key in ('maxAllowedLatency', 'max_allowed_latency'):
        candidate = input_data.get(latency_key)
        if candidate is not None and candidate != '':
            max_latency = candidate
            break
    if max_latency is None:
        errors.append('maxAllowedLatency or max_allowed_latency is required')
    else:
        max_latency_float = _finite_number(max_latency)
        if max_latency_float is None:
            errors.append(f'maxAllowedLatency must be a number, got: {str(max_latency)[:50]}')
        else:
            if max_latency_float <= 0:
                errors.append('maxAllowedLatency must be positive')
            if max_latency_float > MAX_LATENCY_SECONDS:
                errors.append('maxAllowedLatency cannot exceed 3600 seconds (1 hour)')

    # Validate latencyMetricsHours if present: the history window, in whole hours.
    metrics_hours = input_data.get('latencyMetricsHours')
    if metrics_hours is not None and metrics_hours != '':
        hours = _finite_number(metrics_hours)
        if hours is None or hours != int(hours):
            errors.append('latencyMetricsHours must be a whole number of hours')
        elif not 1 <= hours <= MAX_LATENCY_METRICS_HOURS:
            errors.append(
                f'latencyMetricsHours must be between 1 and {MAX_LATENCY_METRICS_HOURS}'
            )

    # Validate documentConfigs
    doc_configs = input_data.get('documentConfigs', [])
    if not doc_configs:
        errors.append('documentConfigs is required and cannot be empty')
    elif not isinstance(doc_configs, list):
        errors.append(f'documentConfigs must be a list, got {type(doc_configs).__name__}')
    elif len(doc_configs) > MAX_DOCUMENT_CONFIGS:
        errors.append(f'documentConfigs cannot have more than {MAX_DOCUMENT_CONFIGS} entries')
    else:
        for idx, config in enumerate(doc_configs):
            if not isinstance(config, dict):
                errors.append(f'documentConfigs[{idx}] must be an object')
                continue

            # Validate required fields. A string, because the type is the key time
            # slots are matched on.
            doc_type = config.get('type')
            if not doc_type:
                errors.append(f'documentConfigs[{idx}].type is required')
            elif not isinstance(doc_type, str) or len(doc_type) > MAX_DOCUMENT_TYPE_LENGTH:
                errors.append(
                    f'documentConfigs[{idx}].type must be a string of at most '
                    f'{MAX_DOCUMENT_TYPE_LENGTH} characters'
                )

            # Validate numeric fields
            for field, maximum in DOCUMENT_CONFIG_NUMERIC_LIMITS.items():
                if field in config and config[field] != '' and config[field] is not None:
                    value = _finite_number(config[field])
                    if value is None:
                        errors.append(f'documentConfigs[{idx}].{field} must be a number')
                    elif value < 0:
                        errors.append(f'documentConfigs[{idx}].{field} cannot be negative')
                    elif value > maximum:
                        errors.append(
                            f'documentConfigs[{idx}].{field} cannot exceed {maximum}'
                        )

    # Validate escalationRate if present: a share of documents, so 0 to 1.
    escalation_rate = input_data.get('escalationRate')
    if escalation_rate is not None and escalation_rate != '':
        rate = _finite_number(escalation_rate)
        if rate is None:
            errors.append(f'escalationRate must be a number, got: {str(escalation_rate)[:50]}')
        elif not 0 <= rate <= 1:
            errors.append('escalationRate must be between 0 and 1')

    # Validate timeSlots if present
    time_slots = input_data.get('timeSlots', [])
    if isinstance(time_slots, str):
        try:
            time_slots = json.loads(time_slots)
        except json.JSONDecodeError:
            errors.append('timeSlots must be valid JSON if provided as string')
            time_slots = []
        except RecursionError:
            errors.append(f'timeSlots nests deeper than {MAX_INPUT_DEPTH} levels')
            time_slots = []

    if isinstance(time_slots, list) and len(time_slots) > MAX_TIME_SLOTS:
        errors.append(f'timeSlots cannot have more than {MAX_TIME_SLOTS} entries')
    elif isinstance(time_slots, list) and _depth_exceeds(time_slots, MAX_INPUT_DEPTH):
        errors.append(f'timeSlots nests deeper than {MAX_INPUT_DEPTH} levels')
    elif time_slots and isinstance(time_slots, list):
        for idx, slot in enumerate(time_slots):
            if not isinstance(slot, dict):
                errors.append(f'timeSlots[{idx}] must be an object')
                continue

            # Validate hour
            if 'hour' in slot:
                try:
                    hour = _whole_number(slot['hour'])
                    if hour < 0 or hour > 23:
                        errors.append(f'timeSlots[{idx}].hour must be between 0 and 23')
                except (ValueError, TypeError, OverflowError):
                    errors.append(f'timeSlots[{idx}].hour must be an integer')

            # The document type is looked up among documentConfigs by value.
            if 'documentType' in slot and not isinstance(slot['documentType'], str):
                errors.append(f'timeSlots[{idx}].documentType must be a string')

            # Validate docsPerHour
            if 'docsPerHour' in slot:
                try:
                    docs = _whole_number(slot['docsPerHour'])
                    if docs < 0:
                        errors.append(f'timeSlots[{idx}].docsPerHour cannot be negative')
                    elif docs > MAX_DOCS_PER_HOUR:
                        errors.append(
                            f'timeSlots[{idx}].docsPerHour cannot exceed {MAX_DOCS_PER_HOUR}'
                        )
                except (ValueError, TypeError, OverflowError):
                    errors.append(f'timeSlots[{idx}].docsPerHour must be an integer')

    # Validate userConfig if present
    user_config = input_data.get('userConfig')
    if user_config and isinstance(user_config, str):
        if user_config.strip() and user_config.strip() != '{}':
            try:
                parsed_user_config = json.loads(user_config)
            except json.JSONDecodeError as e:
                errors.append(f'userConfig must be valid JSON: {e}')
            except RecursionError:
                errors.append(f'userConfig nests deeper than {MAX_INPUT_DEPTH} levels')
            else:
                if _depth_exceeds(parsed_user_config, MAX_INPUT_DEPTH):
                    errors.append(f'userConfig nests deeper than {MAX_INPUT_DEPTH} levels')

    if errors:
        error_msg = 'Input validation failed:\n' + '\n'.join(f'  - {e}' for e in errors)
        raise ValidationError(error_msg)


def _as_number(value: Any) -> Any:
    """A validated numeric field as an ``int`` when whole, else a ``float``.

    Absent (``None`` or ``''``) reads as ``0``, which is the calculator's default
    for a field that is not supplied.
    """
    if value is None or value == '':
        return 0
    number = float(value)
    return int(number) if number.is_integer() else number


def normalize_capacity_input(input_data: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of validated input with every numeric field held as a number.

    Call after :func:`validate_capacity_input` has accepted ``input_data``. The
    validator accepts a number sent as text, because form fields arrive as text;
    this converts it, so the calculator never multiplies a string, and parses a
    ``timeSlots`` string into its list.
    """
    normalized = dict(input_data)

    configs = []
    for config in input_data.get('documentConfigs') or []:
        config = dict(config)
        for field in DOCUMENT_CONFIG_NUMERIC_LIMITS:
            if field in config:
                config[field] = _as_number(config[field])
        configs.append(config)
    normalized['documentConfigs'] = configs

    time_slots = input_data.get('timeSlots', [])
    if isinstance(time_slots, str):
        time_slots = json.loads(time_slots) if time_slots.strip() else []
    slots = []
    for slot in time_slots or []:
        slot = dict(slot)
        for field in ('hour', 'docsPerHour'):
            if field in slot:
                slot[field] = _whole_number(slot[field])
        slots.append(slot)
    if 'timeSlots' in input_data:
        normalized['timeSlots'] = slots

    metrics_hours = input_data.get('latencyMetricsHours')
    if metrics_hours is not None and metrics_hours != '':
        normalized['latencyMetricsHours'] = int(float(metrics_hours))

    return normalized


# Global variable to store validated environment variables (loaded once at cold start)
_validated_env_vars: Optional[Dict[str, Any]] = None


def get_validated_env_vars() -> Dict[str, Any]:
    """
    Get validated environment variables (cached after first call).

    Returns:
        Dictionary of validated environment variables
    """
    global _validated_env_vars
    if _validated_env_vars is None:
        _validated_env_vars = validate_required_env_vars()
    return _validated_env_vars
