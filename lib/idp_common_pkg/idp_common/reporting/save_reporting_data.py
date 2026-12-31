# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Module for saving document data to reporting storage.
"""

import copy
import datetime
import hashlib
import io
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
from botocore.config import Config
from botocore.exceptions import ClientError

from idp_common.config.models import IDPConfig
from idp_common.metrics import emit_document_cost_metrics
from idp_common.models import Document
from idp_common.reporting.document_objects import delete_every_version
from idp_common.reporting.object_names import (
    OWNER_METADATA_KEY,
    alternate_section_table_name,
    encode_name_component,
    legacy_document_name,
    legacy_section_table_name,
    legacy_section_type_prefix,
    section_table_candidates,
    section_table_location_path,
    section_type_prefix,
    table_belongs_to_class,
)
from idp_common.reporting.pricing import (
    PricingMap,
    build_pricing_map,
    iter_metering_rows,
    unit_cost,
)
from idp_common.reporting.s3_retry import ReportingS3Retry
from idp_common.reporting.schema_columns import (
    find_class_schema,
    legacy_section_table_description,
    section_column_comments,
    section_table_description,
)
from idp_common.s3 import get_json_content
from idp_common.utils import parse_s3_uri

# Configure logging
logger = logging.getLogger(__name__)

#: The ``date`` partition range of every ``document_sections_*`` table. Athena
#: resolves ``NOW`` when it plans a query, so the range has no fixed end, as
#: for the metering and evaluation tables in ``template.yaml``. A table an
#: earlier release created with a fixed end is updated on its next write.
SECTION_PROJECTION_DATE_RANGE = "2024-01-01,NOW+1YEARS"

# S3 user metadata naming the document whose rows an object holds, as a
# SHA-256 hex digest of the document id (metadata values must be ASCII).
_OWNER_METADATA_KEY = OWNER_METADATA_KEY
# Returned by ``_stored_document_digest`` for a missing object, for one
# holding rows of more than one document, and for one that exists but cannot
# be read. None is a hex digest.
_ABSENT = "absent"
_MIXED = "mixed"
_UNREADABLE = "unreadable"
# Returned for a ``HeadObject`` answered 403, which is how S3 answers for a
# missing object when the caller may not list the bucket; an object that is
# there answers 200 to a caller that may read it. Treated as no object.
_FORBIDDEN = "forbidden"

# The reporting S3 client makes one attempt per call: ``ReportingS3Retry``
# (``s3_retry.py``) is the only retry ladder for the writer's object calls.
# ``total_max_attempts``, because botocore reads ``max_attempts`` as a retry
# count. The timeouts bound one attempt that makes no progress: botocore's
# default read timeout is 60 s, so without them one hung attempt begun inside the
# retry window would answer long after the workflow tracker stops waiting. With
# them, the last retry, begun at most ``MAX_RETRY_WINDOW_SECONDS`` (10 s) after
# the writer's creation, gives up by about 15 s if S3 stops answering, the
# tracker's longest wait (``REPORTING_MAX_READ_SECONDS``). A timeout is
# transient, so it is retried like a throttle while the budgets allow.
S3_CONNECT_TIMEOUT_SECONDS = 2
S3_READ_TIMEOUT_SECONDS = 3
_S3_CLIENT_CONFIG = Config(
    connect_timeout=S3_CONNECT_TIMEOUT_SECONDS,
    read_timeout=S3_READ_TIMEOUT_SECONDS,
    retries={"mode": "standard", "total_max_attempts": 1},
)

# The answers to a conditional ``PutObject`` (``IfNoneMatch="*"``) after which
# the object's owner is checked, as before conditional writes were used, before
# the object is written: 412 (an object is there), 409 (another write to the key
# is in flight), and 501 (an endpoint that does not take the condition).
_CHECK_BEFORE_WRITE_CODES = frozenset(
    {
        "PreconditionFailed",
        "412",
        "ConditionalRequestConflict",
        "409",
        "NotImplemented",
        "501",
    }
)


def _document_digest(document_id: str) -> str:
    return hashlib.sha256(document_id.encode("utf-8")).hexdigest()


def _refused_response(what: str, keys: List[str]) -> Dict[str, Any]:
    """The result of a writer whose object holds another document's rows."""
    return {
        "statusCode": 409,
        "body": f"{what.capitalize()} not saved: {', '.join(keys)} "
        f"already hold another document's rows",
    }


# The members of a Glue ``Column`` in a ``TableInput``. An existing column read
# back from ``GetTable`` is copied with these members only, so the update sends
# exactly what the ``Column`` shape defines.
_GLUE_COLUMN_KEYS = ("Name", "Type", "Comment", "Parameters")


def _tagged(result: Any, data_type: str) -> Any:
    """``result`` with the ``data_to_save`` entry it answers recorded in it."""
    if isinstance(result, dict):
        return {**result, "data_type": data_type}
    return result


class SaveReportingData:
    """
    Class for saving document data to reporting storage.

    This class provides methods to save different types of document data
    to a reporting bucket in Parquet format for analytics.
    """

    def __init__(
        self,
        reporting_bucket: str,
        database_name: Optional[str] = None,
        config: Optional[IDPConfig] = None,
    ):
        """
        Initialize the SaveReportingData class.

        Args:
            reporting_bucket: S3 bucket name for reporting data
            database_name: Glue database name for creating tables (optional)
            config: Configuration dictionary containing pricing and other settings (optional)
        """
        self.reporting_bucket = reporting_bucket
        self.database_name = database_name
        self.config = config or IDPConfig()
        self.s3_client = boto3.client("s3", config=_S3_CLIENT_CONFIG)
        self.glue_client = boto3.client("glue") if database_name else None
        # One retry state per writer, so the total backoff is bounded per
        # invocation rather than per call.
        self._s3_retry = ReportingS3Retry()
        # Earlier-named objects the current data set's writer could not remove;
        # reported on that data set's result by ``save()``.
        self._earlier_objects_left: List[str] = []

        # Cache for pricing data to avoid repeated processing
        self._pricing_cache = None

    def _serialize_value(self, value: Any) -> Optional[str]:
        """
        Serialize complex values for Parquet storage as strings.

        Args:
            value: The value to serialize

        Returns:
            Serialized value as string, or None if input is None
        """
        if value is None:
            return None
        elif isinstance(value, str):
            return value
        elif isinstance(value, (int, float, bool)):
            # Convert numeric/boolean values to strings
            return str(value)
        elif isinstance(value, (list, dict)):
            # Convert complex types to JSON strings
            return json.dumps(value)
        else:
            # Convert other types to string
            return str(value)

    def _put_parquet(
        self,
        records: List[Dict],
        s3_key: str,
        schema: pa.Schema,
        metadata: Optional[Dict[str, str]] = None,
        *,
        if_absent: bool = False,
    ) -> bool:
        """
        Save a list of records as a Parquet file to S3 with explicit schema.

        A transient failure (``SlowDown`` and the like) is retried within the
        writer's bounds (``s3_retry.py``); one that outlasts them is raised.

        Args:
            records: List of dictionaries to save
            s3_key: S3 key path
            schema: PyArrow schema for the table
            metadata: S3 user metadata to store on the object (optional)
            if_absent: write only when no object is at ``s3_key`` (a conditional
                ``PutObject``). Returns False, writing nothing, when S3 answers
                that one is (or does not take the condition).

        Returns:
            False when ``if_absent`` did not write, else True.
        """
        if not records:
            logger.warning("No records to save")
            return True

        # Create PyArrow table from records with explicit schema
        table = pa.Table.from_pylist(records, schema=schema)

        # Create in-memory buffer
        buffer = io.BytesIO()

        # Write parquet data to buffer
        pq.write_table(table, buffer, compression="snappy")

        # Upload to S3
        buffer.seek(0)
        try:
            self._s3_retry.call(
                f"PutObject s3://{self.reporting_bucket}/{s3_key}",
                self.s3_client.put_object,
                Bucket=self.reporting_bucket,
                Key=s3_key,
                Body=buffer.getvalue(),
                ContentType="application/octet-stream",
                **({"Metadata": metadata} if metadata else {}),
                **({"IfNoneMatch": "*"} if if_absent else {}),
            )
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code", ""))
            if if_absent and code in _CHECK_BEFORE_WRITE_CODES:
                return False
            raise
        logger.info(
            f"Saved {len(records)} records as Parquet to s3://{self.reporting_bucket}/{s3_key}"
        )
        return True

    def _read_object(self, s3_key: str) -> bytes:
        """The body of the object at ``s3_key``, read in full."""
        return self.s3_client.get_object(Bucket=self.reporting_bucket, Key=s3_key)[
            "Body"
        ].read()

    def _stored_document_digest(self, s3_key: str) -> Optional[str]:
        """Which document's rows the object at ``s3_key`` holds.

        Returns ``_ABSENT`` when there is no object, the document id's
        :func:`_document_digest` when the rows belong to one document, and
        None when no document can be identified (a body that is not Parquet,
        or Parquet without a usable ``document_id`` column). An object this module wrote records the digest
        in its metadata; one written by an earlier release is read instead.
        Rows of more than one document return ``_MIXED``, and an object S3
        refuses to return (for example one encrypted with a key this function
        cannot use) returns ``_UNREADABLE``. A ``HeadObject`` answered 403 returns
        ``_FORBIDDEN``, and one that fails otherwise (other than with a 404)
        returns None; for both the write goes ahead (see below).
        """
        try:
            head = self._s3_retry.call(
                f"HeadObject s3://{self.reporting_bucket}/{s3_key}",
                self.s3_client.head_object,
                Bucket=self.reporting_bucket,
                Key=s3_key,
            )
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return _ABSENT
            if code in ("403", "AccessDenied", "Forbidden"):
                # S3 answers 403 rather than 404 for a missing object when the
                # caller may not list the bucket, as on a supplied bucket whose
                # policy withholds ListBucket. Refusing here would refuse every
                # write to such a bucket, so the write goes ahead, as before
                # this check existed; the injective names still keep documents
                # apart.
                logger.warning(
                    f"Could not check whether {s3_key} exists ({code}); writing it"
                )
                return _FORBIDDEN
            # Any other failure is not transient or has outlasted the writer's
            # retries (``s3_retry.py``). The names
            # are injective, so the write goes ahead rather than losing the
            # rows; the error is logged so the dashboard's error widget shows it.
            logger.error(f"Could not check {s3_key} before writing it: {error}")
            return None
        metadata = head.get("Metadata") if isinstance(head, dict) else None
        if isinstance(metadata, dict):
            stored = metadata.get(_OWNER_METADATA_KEY)
            if isinstance(stored, str) and stored:
                return stored
        try:
            body = self._s3_retry.call(
                f"GetObject s3://{self.reporting_bucket}/{s3_key}",
                self._read_object,
                s3_key=s3_key,
            )
        except ClientError as error:
            # The object exists but cannot be read, so whose rows it holds is
            # unknown: treat it as another document's rather than replace it.
            logger.error(f"Could not read {s3_key} to check its document: {error}")
            return _UNREADABLE
        try:
            ids = (
                pq.read_table(io.BytesIO(body), columns=["document_id"])
                .column("document_id")
                .to_pylist()
            )
        except Exception as error:
            # Not Parquet with a document_id column: no document's rows to keep.
            logger.debug(f"Could not read document ids from {s3_key}: {error}")
            return None
        distinct = {value for value in ids if isinstance(value, str) and value}
        if not distinct:
            return None
        if len(distinct) > 1:
            return _MIXED
        return _document_digest(distinct.pop())

    def _save_records_as_parquet(
        self,
        records: List[Dict],
        s3_key: str,
        schema: pa.Schema,
        *,
        document_id: Optional[str] = None,
        legacy_key: Optional[str] = None,
    ) -> bool:
        """Write one document's rows to ``s3_key``, never over another's.

        Without ``document_id`` the rows are written as they are.

        The names this module builds are injective over document ids, so the
        object at ``s3_key`` can belong to another document only when an
        earlier release wrote it under its older names. Such an object is left
        in place and this write is refused (returns False).

        ``legacy_key`` is the name an earlier release gave the same rows. When
        it differs from ``s3_key`` and holds this document's rows only, it is
        deleted, so a document processed again after an upgrade is not counted
        twice. An object there holding anything else is left alone.
        """
        if document_id is None:
            self._put_parquet(records, s3_key, schema)
            return True
        digest = _document_digest(document_id)
        metadata = {_OWNER_METADATA_KEY: digest}
        # Written only if nothing is there, which is the usual case, so the
        # owner check below costs a request only when an object is in place.
        if not self._put_parquet(records, s3_key, schema, metadata, if_absent=True):
            stored = self._stored_document_digest(s3_key)
            if stored not in (_ABSENT, _FORBIDDEN, None, digest):
                logger.error(
                    f"Not writing s3://{self.reporting_bucket}/{s3_key} for document "
                    f"{document_id}: the object there holds another document's rows"
                )
                return False
            self._put_parquet(records, s3_key, schema, metadata)
        if legacy_key and legacy_key != s3_key:
            try:
                earlier = self._stored_document_digest(legacy_key)
                if earlier in (None, _UNREADABLE):
                    # Whose rows the earlier object holds is unknown, so it is
                    # left in place; it may be this document's, so it is
                    # reported as left, like a removal that failed.
                    raise RuntimeError(
                        f"the owner of the earlier object could not be checked "
                        f"({'unreadable' if earlier == _UNREADABLE else 'unknown'})"
                    )
                if earlier == digest:
                    # Every version, so the moved rows are not left behind as a
                    # noncurrent version a later deletion of the document,
                    # which looks only at current names, cannot reach.
                    # Through the writer's retries too: its client makes one
                    # attempt per call, and an earlier object left behind
                    # counts the document twice.
                    self._s3_retry.call(
                        f"Delete s3://{self.reporting_bucket}/{legacy_key}",
                        delete_every_version,
                        s3_client=self.s3_client,
                        bucket=self.reporting_bucket,
                        keys=[legacy_key],
                    )
                    logger.info(
                        f"Removed s3://{self.reporting_bucket}/{legacy_key}, the "
                        f"earlier name of {s3_key}"
                    )
            except Exception as error:
                # The rows are saved under the new name; the earlier object
                # may still hold them, so the document can be counted twice.
                logger.error(
                    f"Could not check or remove the earlier object {legacy_key} "
                    f"for document {document_id}, which may count it twice: "
                    f"{error}"
                )
                self._earlier_objects_left.append(legacy_key)
        return True

    def _parse_s3_uri(self, uri: str) -> tuple:
        """
        Parse an S3 URI into bucket and key.

        Args:
            uri: S3 URI in the format s3://bucket/key

        Returns:
            Tuple of (bucket, key)
        """
        bucket, key = parse_s3_uri(uri)
        return bucket, key

    def _infer_pyarrow_type(self, value: Any) -> pa.DataType:
        """
        Infer PyArrow data type from a Python value.

        Args:
            value: The value to infer type from

        Returns:
            PyArrow data type
        """
        if value is None:
            return pa.string()  # Default to string for null values
        elif isinstance(value, bool):
            return pa.bool_()
        elif isinstance(value, int):
            return pa.int64()
        elif isinstance(value, float):
            return pa.float64()
        elif isinstance(value, str):
            return pa.string()
        elif isinstance(value, (list, dict)):
            return pa.string()  # Store complex types as JSON strings
        else:
            return pa.string()  # Default to string for unknown types

    def _convert_value_to_string(self, value: Any) -> Optional[str]:
        """
        Convert any value to string, handling special cases for robust type compatibility.

        Args:
            value: The value to convert

        Returns:
            String representation of the value, or None if input is None
        """
        if value is None:
            return None
        elif isinstance(value, bytes):
            # Handle binary data
            try:
                return value.decode("utf-8")
            except UnicodeDecodeError:
                # If can't decode, convert to hex string
                return value.hex()
        elif isinstance(value, (list, dict)):
            return json.dumps(value)
        elif isinstance(value, datetime.datetime):
            return value.isoformat()
        elif isinstance(value, (int, float, bool)):
            return str(value)
        else:
            return str(value)

    def _flatten_json_data(
        self, data: Dict[str, Any], prefix: str = ""
    ) -> Dict[str, Any]:
        """
        Flatten nested JSON data with dot notation and convert all values to strings
        for robust type compatibility.

        Args:
            data: The JSON data to flatten
            prefix: Prefix for nested keys

        Returns:
            Flattened dictionary with all values converted to strings
        """
        flattened = {}

        for key, value in data.items():
            new_key = f"{prefix}.{key}" if prefix else key

            if isinstance(value, dict) and value:
                # Recursively flatten nested dictionaries
                flattened.update(self._flatten_json_data(value, new_key))
            elif isinstance(value, list):
                # Convert lists to JSON strings
                flattened[new_key] = json.dumps(value) if value else None
            else:
                # Convert all values to strings for type consistency
                flattened[new_key] = self._convert_value_to_string(value)

        return flattened

    def _multi_instance_records(
        self, class_label: Optional[str], extraction_data: Dict[str, Any]
    ) -> Optional[List[Dict[str, Any]]]:
        """Instance records of a multi-instance section, or None (GitHub #715).

        A class flagged ``x-aws-idp-multi-instance`` produces
        ``inference_result = {"instances": [...]}``. Left alone, ``_flatten_json_data``
        ``json.dumps``'s that list into a SINGLE opaque
        ``inference_result.instances`` Athena column: N columns collapse to 1 and
        every existing dashboard query against the class's fields returns NULL.

        So a wrapped section fans out into one parquet row per instance, exactly
        as the existing top-level-list branch already does — same column names a
        single-record class produces, plus ``record_index``. Glue tables are
        crawler-discovered, so there is no static column list to update.

        Returns None (leave the section on the ordinary single-row path) when the
        class is not flagged, the class is unknown, or the wrapper is absent or
        empty. The config is the source of truth here, not the shape of the
        output: a Designate-mode class that happens to name its own array
        ``instances`` must keep its existing reporting shape.
        """
        if not class_label:
            return None

        from idp_common.schema.multi_instance import (
            is_multi_instance,
            unwrap_instances,
        )

        class_obj = find_class_schema(self.config.classes, class_label)
        if class_obj is None or not is_multi_instance(class_obj):
            return None

        records = unwrap_instances(extraction_data.get("inference_result"))
        return records or None

    def _create_dynamic_schema(self, records: List[Dict[str, Any]]) -> pa.Schema:
        """
        Create a PyArrow schema dynamically from a list of records.
        Uses conservative typing - all fields default to string unless whitelisted.
        This prevents Athena type compatibility issues.

        Args:
            records: List of dictionaries to analyze

        Returns:
            PyArrow schema with conservative string typing
        """
        # Define fields that should maintain specific types
        TIMESTAMP_FIELDS = {
            "timestamp",
            "evaluation_date",
        }

        if not records:
            # Return a minimal schema with just section_id
            return pa.schema([("section_id", pa.string())])

        # Collect all unique field names
        all_fields = set()
        for record in records:
            all_fields.update(record.keys())

        # Create schema with conservative typing. Schema stays naive
        # ``pa.timestamp("ms")`` because ``_convert_schema_to_glue_columns``
        # maps that exact type to Glue Hive ``timestamp``; a tz-aware
        # variant would fall through the mapping and become
        # ``string``, breaking Athena time-range queries on
        # dynamically-created document-sections tables. The sanitizer
        # below coerces tz-aware datetimes to naive UTC to keep pyarrow
        # happy while preserving the wall-clock semantics.
        schema_fields = []
        for field_name in sorted(all_fields):  # Sort for consistent ordering
            if field_name in TIMESTAMP_FIELDS:
                # Keep timestamps as timestamps for proper time-based queries
                pa_type = pa.timestamp("ms")
            else:
                # Default everything else to string to prevent type conflicts
                pa_type = pa.string()

            schema_fields.append((field_name, pa_type))

        return pa.schema(schema_fields)

    def _sanitize_records_for_schema(
        self, records: List[Dict[str, Any]], schema: pa.Schema
    ) -> List[Dict[str, Any]]:
        """
        Sanitize records to ensure they conform to the schema and handle type compatibility issues.

        Args:
            records: List of record dictionaries
            schema: PyArrow schema to conform to

        Returns:
            List of sanitized records
        """
        sanitized_records = []

        for record in records:
            sanitized_record = {}

            # Process each field in the schema
            for field in schema:
                field_name = field.name
                value = record.get(field_name)

                if value is None:
                    sanitized_record[field_name] = None
                elif field.type == pa.string():
                    # Convert all values to strings for string fields
                    sanitized_record[field_name] = self._convert_value_to_string(value)
                elif field.type == pa.timestamp("ms"):
                    # Handle timestamp fields.
                    # Round-13 review fix: pyarrow rejects tz-AWARE
                    # datetimes against a NAIVE column; ``datetime.now()``
                    # historically returned naive so this worked, but any
                    # caller (e.g. an updated save_rule_validation) now
                    # passing ``datetime.now(timezone.utc)`` would raise
                    # ``TypeError: Cannot use naive schema for a tz-aware
                    # datetime`` at pa.Table.from_pylist. Normalize to
                    # naive UTC before write so both shapes survive.
                    parsed: Optional[datetime.datetime] = None
                    if isinstance(value, datetime.datetime):
                        parsed = value
                    elif isinstance(value, str):
                        try:
                            parsed = datetime.datetime.fromisoformat(
                                value.replace("Z", "+00:00")
                            )
                        except (ValueError, TypeError):
                            parsed = None
                    if parsed is not None and parsed.tzinfo is not None:
                        parsed = parsed.astimezone(datetime.timezone.utc).replace(
                            tzinfo=None
                        )
                    sanitized_record[field_name] = parsed
                else:
                    # For any other types, convert to string as fallback
                    sanitized_record[field_name] = self._convert_value_to_string(value)

            # Add any fields from the record that aren't in the schema (shouldn't happen with dynamic schema)
            for field_name, value in record.items():
                if field_name not in sanitized_record:
                    sanitized_record[field_name] = self._convert_value_to_string(value)

            sanitized_records.append(sanitized_record)

        return sanitized_records

    def _convert_schema_to_glue_columns(
        self, schema: pa.Schema
    ) -> List[Dict[str, str]]:
        """
        Convert PyArrow schema to Glue table columns format.

        Args:
            schema: PyArrow schema

        Returns:
            List of column definitions for Glue
        """
        columns = []
        for field in schema:
            # Map PyArrow types to Glue/Hive types
            if field.type == pa.string():
                glue_type = "string"
            elif field.type == pa.bool_():
                glue_type = "boolean"
            elif field.type == pa.int64():
                glue_type = "bigint"
            elif field.type == pa.int32():
                glue_type = "int"
            elif field.type == pa.float64():
                glue_type = "double"
            elif field.type == pa.float32():
                glue_type = "float"
            elif field.type == pa.timestamp("ms") or field.type == pa.timestamp(
                "ms", tz="UTC"
            ):
                # Round-19 review fix (#357): also match the tz-aware
                # timestamp variant. Previously ONLY naive
                # ``pa.timestamp("ms")`` mapped to Glue "timestamp";
                # tz-aware fell through to "string" and Athena time-range
                # queries silently returned nothing for those columns.
                glue_type = "timestamp"
            else:
                # Default to string for unknown types
                glue_type = "string"

            columns.append({"Name": field.name, "Type": glue_type})

        return columns

    @staticmethod
    def _merge_glue_columns(
        existing_columns: List[Dict[str, Any]],
        new_columns: List[Dict[str, str]],
        comments: Optional[Dict[str, str]] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Merge a document's columns into a Glue table's existing columns.

        Glue stores column names lowercased, while the columns built from a
        document keep the casing of the extraction schema's field names, so
        names are compared lowercased on both sides. Comparing them as written
        made every field with an upper-case letter look new, which ran
        ``UpdateTable`` (and archived a table version) on every save.

        The result is the existing columns in their stored order, with any
        column the document adds appended. No existing column is removed or
        renamed: a column an earlier document contributed stays queryable
        when the current document lacks that field. A column whose type the
        document maps differently is updated to the document's type, which is
        the type this code writes to the parquet files; an existing column
        that carries no type is left as it is.

        ``comments`` fills the ``Comment`` of any column, existing or new, that
        has none, keyed by lowercased column name. A column that already has a
        comment keeps it. That is what stops two configuration versions whose
        descriptions differ from rewriting the comment, and archiving a table
        version, on alternate saves, and it keeps a comment written in the
        catalog by hand.

        Args:
            existing_columns: ``StorageDescriptor.Columns`` from ``GetTable``.
            new_columns: Columns derived from the current document's schema.
            comments: Column descriptions to fill in, by lowercased name.

        Returns:
            The merged column list and whether it differs from the existing one.
        """
        stored: List[Dict[str, Any]] = [
            {key: col[key] for key in _GLUE_COLUMN_KEYS if key in col}
            for col in existing_columns
        ]
        merged = [dict(col) for col in stored]
        position = {col["Name"].lower(): i for i, col in enumerate(merged)}
        for col in new_columns:
            key = col["Name"].lower()
            if key not in position:
                position[key] = len(merged)
                merged.append(dict(col))
                continue
            current = merged[position[key]]
            current_type = current.get("Type")
            if current_type and current_type.lower() != col["Type"].lower():
                current["Type"] = col["Type"]
        if comments:
            for col in merged:
                comment = comments.get(col["Name"].lower())
                if comment and not col.get("Comment"):
                    col["Comment"] = comment
        # Decided on the result, not on the steps: two of the document's own
        # names that differ only in case can rewrite a type and then restore
        # it, which leaves the table as it was.
        return merged, merged != stored

    @staticmethod
    def _merge_glue_table_parameters(
        existing_table: Dict[str, Any], parameters: Dict[str, str]
    ) -> Dict[str, str]:
        """Keep the table's existing ``Parameters`` under the code's own keys.

        ``UpdateTable`` replaces the table-level parameters with the ones it is
        sent, so sending only the keys this code manages would discard any a
        crawler or an operator recorded on the table. The code's keys still win.
        """
        existing = existing_table.get("Table", {}).get("Parameters") or {}
        return {**existing, **parameters}

    def _create_or_update_glue_table(
        self, section_type: str, schema: pa.Schema, new_section_created: bool = False
    ) -> bool:
        """
        Create or update a Glue table for a document section type.

        Args:
            section_type: The document section type (e.g., 'invoice', 'receipt')
            schema: PyArrow schema for the table
            new_section_created: Whether this is a new section type

        Returns:
            True if table was created or updated, False otherwise
        """
        if not self.glue_client or not self.database_name:
            logger.debug(
                "Glue client or database name not configured, skipping table creation"
            )
            return False

        # The prefix is injective over classes (ignoring case); the table name
        # is not, so it is chosen by which class's prefix the table points at.
        location_path = section_table_location_path(section_type)

        # Convert schema to Glue columns
        columns = self._convert_schema_to_glue_columns(schema)

        # What the configuration says the class and its attributes mean, so
        # catalog consumers see descriptions and not only column names.
        class_schema = find_class_schema(self.config.classes, section_type)
        comments = section_column_comments(class_schema)
        description = section_table_description(section_type, class_schema)

        # Table input for create/update
        table_input = {
            "Name": "",
            "Description": description,
            "StorageDescriptor": {
                "Columns": columns,
                "Location": f"s3://{self.reporting_bucket}/{location_path}/",
                "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
                "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
                "Compressed": True,
                "SerdeInfo": {
                    "SerializationLibrary": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
                },
            },
            "PartitionKeys": [{"Name": "date", "Type": "string"}],
            "TableType": "EXTERNAL_TABLE",
            "Parameters": {
                "classification": "parquet",
                "typeOfData": "file",
                "projection.enabled": "true",
                "projection.date.type": "date",
                "projection.date.format": "yyyy-MM-dd",
                # Open-ended, as the metering tables are: a fixed end date
                # hides every row dated after it.
                "projection.date.range": SECTION_PROJECTION_DATE_RANGE,
                "projection.date.interval": "1",
                "projection.date.interval.unit": "DAYS",
                "storage.location.template": f"s3://{self.reporting_bucket}/{location_path}/date=${{date}}/",
            },
        }

        for table_name in section_table_candidates(section_type):
            outcome = self._create_or_update_named_section_table(
                table_name,
                copy.deepcopy(table_input),
                comments,
                section_type,
            )
            if outcome is not None:
                return outcome
        logger.error(
            f"No section table for class {section_type!r}: both "
            f"{legacy_section_table_name(section_type)} and "
            f"{alternate_section_table_name(section_type)} point at other "
            f"classes' data, so neither is changed"
        )
        return False

    def _create_or_update_named_section_table(
        self,
        table_name: str,
        table_input: Dict[str, Any],
        comments: Dict[str, str],
        section_type: str,
    ) -> Optional[bool]:
        """Create or update ``table_name`` for one class's section data.

        Returns None when the table exists and points at another class's
        prefix: it is left as it is, and the caller tries the next name. A
        table is never pointed at a different prefix, so one class's writes
        cannot take another class's table over. Only the bucket may change,
        which keeps a table working after the reporting bucket is replaced.
        """
        table_input["Name"] = table_name
        columns = table_input["StorageDescriptor"]["Columns"]
        description = table_input["Description"]
        try:
            # Try to get the existing table
            existing_table = self.glue_client.get_table(
                DatabaseName=self.database_name, Name=table_name
            )
            stored_location = (
                existing_table.get("Table", {})
                .get("StorageDescriptor", {})
                .get("Location", "")
            )
            if not table_belongs_to_class(stored_location, section_type):
                logger.warning(
                    f"Glue table {table_name} holds another class's data "
                    f"({stored_location}); class {section_type!r} uses its own table"
                )
                return None

            # Check if schema has changed significantly
            existing_columns = (
                existing_table.get("Table", {})
                .get("StorageDescriptor", {})
                .get("Columns", [])
            )
            merged_columns, columns_changed = self._merge_glue_columns(
                existing_columns, columns, comments
            )
            table_input["StorageDescriptor"]["Columns"] = merged_columns
            table_input["Parameters"] = self._merge_glue_table_parameters(
                existing_table, table_input["Parameters"]
            )

            # The description is filled, never rewritten: only a table with no
            # description or the old generic one takes the class's. A rewrite
            # would alternate between configuration versions, as comments would.
            existing_description = existing_table.get("Table", {}).get(
                "Description", ""
            )
            # The legacy text named the classification as it arrived, and the
            # table name is lowercased, so one table can hold another casing.
            # Both sides compare ignoring case: a class with no description
            # produces legacy text in whichever casing the document arrived in,
            # and rewriting one casing with the other would churn table versions.
            description_changed = (
                existing_description == ""
                or existing_description.lower()
                == legacy_section_table_description(section_type).lower()
            ) and description.lower() != existing_description.lower()
            if not description_changed:
                table_input["Description"] = existing_description

            # Check if location has changed
            existing_location = (
                existing_table.get("Table", {})
                .get("StorageDescriptor", {})
                .get("Location", "")
            )
            new_location = table_input["StorageDescriptor"]["Location"]

            # Check if location has changed
            location_changed = existing_location != new_location

            # A partition-projection setting this code manages differs from the
            # stored one, such as the fixed date range earlier releases wrote.
            # Only those keys are compared, so a parameter a crawler records
            # cannot make every write update the table.
            stored_parameters = existing_table.get("Table", {}).get("Parameters") or {}
            projection_changed = any(
                stored_parameters.get(key) != value
                for key, value in table_input["Parameters"].items()
                if key.startswith("projection.")
            )
            if projection_changed:
                logger.info(f"Updating Glue table {table_name} partition projection")

            # If there are new columns or location has changed, update the table
            if (
                columns_changed
                or location_changed
                or description_changed
                or projection_changed
            ):
                if columns_changed:
                    logger.info(f"Updating Glue table {table_name} with new columns")
                if description_changed:
                    logger.info(f"Updating Glue table {table_name} description")
                if location_changed:
                    logger.info(
                        f"Updating Glue table {table_name} with new location: {existing_location} -> {new_location}"
                    )

                self.glue_client.update_table(
                    DatabaseName=self.database_name, TableInput=table_input
                )
                return True
            else:
                logger.debug(
                    f"Glue table {table_name} already exists with current schema and location"
                )
                return False

        except Exception as get_table_error:
            # Check if it's an EntityNotFoundException or similar (table doesn't exist)
            error_str = str(get_table_error)
            if (
                "EntityNotFoundException" in error_str
                or "not found" in error_str.lower()
            ):
                # Table doesn't exist, create it
                logger.info(
                    f"Creating new Glue table {table_name} for section type: {section_type}"
                )
                # Glue stores names lowercased, so collapse the document's own
                # names that differ only in case, as an update would.
                table_input["StorageDescriptor"]["Columns"] = self._merge_glue_columns(
                    [], columns, comments
                )[0]
                try:
                    self.glue_client.create_table(
                        DatabaseName=self.database_name, TableInput=table_input
                    )
                    logger.info(f"Successfully created Glue table {table_name}")
                    return True
                except Exception as create_error:
                    # Check if it's an AlreadyExistsException
                    if "AlreadyExistsException" in str(create_error):
                        logger.debug(
                            f"Glue table {table_name} already exists (race condition)"
                        )
                        return False
                    logger.error(
                        f"Error creating Glue table {table_name}: {str(create_error)}"
                    )
                    return False
            else:
                # Some other error occurred
                logger.error(
                    f"Error checking Glue table {table_name}: {str(get_table_error)}"
                )
                return False

    def save(
        self,
        document: Document,
        data_to_save: List[str],
        *,
        review: Any = None,
        execution_status: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Save document data based on the data_to_save list.

        Args:
            document: Document object containing data to save
            data_to_save: List of data types to save
            review: Optional ``idp_common.review_queues.models.ReviewReportingInfo``
                for a document routed to a review queue. Only then do section
                rows carry review columns and ``document_reviews`` get a row.
            execution_status: The terminal status of the workflow execution the
                metering belongs to (``SUCCEEDED``, ``FAILED``, ``TIMED_OUT``,
                ``ABORTED``), written to every metering row. See
                :meth:`save_metering_data`.

        Returns:
            List of results from each save operation. Each is the writer's
            ``{"statusCode": ..., "body": ...}`` with ``data_type`` added,
            naming the entry of ``data_to_save`` it answers, so a caller can
            report a writer that declined or failed.
        """
        results = []
        self._review = review

        def run(data_type: str, writer: Any, *args: Any, **kwargs: Any) -> None:
            # A writer that raises (an S3 failure that outlasted the retries, for
            # example) is answered as a 500 for its own data set, so the other
            # data sets are still saved and the caller can report this one.
            self._earlier_objects_left = []
            try:
                result = writer(*args, **kwargs)
            except Exception as error:
                logger.error(
                    f"Error saving {data_type} for document {document.id!r}: {error}",
                    exc_info=True,
                )
                result = {
                    "statusCode": 500,
                    "body": f"Error saving {data_type}: {error}",
                }
            if self._earlier_objects_left:
                # Saved, but an object under the name an earlier release used
                # still holds this document's rows: the caller counts it.
                if not result:
                    result = {"statusCode": 200, "body": f"Saved {data_type}"}
                result = {
                    **result,
                    "earlierObjectsLeft": list(self._earlier_objects_left),
                }
            if result:
                results.append(_tagged(result, data_type))

        # Process each data type based on data_to_save. Metering goes first: the
        # S3 retry window is shared by the whole invocation and measured from the
        # writer's creation, so the data set written first gets all of it, and
        # metering is the one whose result decides whether the workflow tracker
        # writes the run's usage marker. Data sets written later (sections on a
        # packet with many sections, for example) may get fewer retry attempts.
        if "metering" in data_to_save:
            logger.info("Processing metering data")
            run(
                "metering",
                self.save_metering_data,
                document,
                execution_status=execution_status,
            )

        if "evaluation_results" in data_to_save:
            logger.info("Processing evaluation results")
            run("evaluation_results", self.save_evaluation_results, document)

        if "sections" in data_to_save:
            logger.info("Processing document sections")
            run("sections", self.save_document_sections, document)

        if "rule_validation_results" in data_to_save:
            logger.info("Processing rule validation results")
            run("rule_validation_results", self.save_rule_validation_results, document)

        if "document_reviews" in data_to_save and review is not None:
            logger.info("Processing document review status")
            run("document_reviews", self.save_document_reviews, document, review)

        # Add more data types here as needed
        # if 'document_metadata' in data_to_save:
        #     logger.info("Processing document metadata")
        #     result = self.save_document_metadata(document)
        #     if result:
        #         results.append(_tagged(result, "document_metadata"))

        return results

    def save_document_reviews(
        self, document: Document, review: Any
    ) -> Optional[Dict[str, Any]]:
        """Write the document's ``document_reviews`` row (latest status wins).

        Key ``document_reviews/date=<d>/<escaped_doc_id>.parquet`` is
        deterministic, so the finalize run's row overwrites the phase-1 row.
        The name is injective over document ids (see ``object_names``).
        """
        document_id = document.id or document.input_key or "unknown"
        escaped_doc_id = encode_name_component(document_id)
        legacy_doc_name = legacy_document_name(document_id)
        moment = None
        if document.initial_event_time:
            try:
                moment = datetime.datetime.fromisoformat(
                    document.initial_event_time.replace("Z", "+00:00")
                )
                if moment.tzinfo is not None:
                    moment = moment.astimezone(datetime.timezone.utc).replace(
                        tzinfo=None
                    )
            except (ValueError, TypeError):
                moment = None
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        date_partition = (moment or now).strftime("%Y-%m-%d")

        def ts(value: Optional[str]):
            if not value:
                return None
            try:
                parsed = datetime.datetime.fromisoformat(
                    str(value).replace("Z", "+00:00")
                )
            except ValueError:
                return None
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            return parsed

        record = {
            "document_id": document_id,
            "cycle_id": review.cycle_id,
            "review_status": review.review_status,
            "disposition": review.disposition,
            "profile": review.profile,
            "queue": review.queue,
            "reviewer": review.reviewer,
            "reviewed_at": ts(review.reviewed_at),
            "enqueued_at": ts(review.enqueued_at),
            "reason_count": int(review.reason_count or 0),
            "top_reason_kind": review.top_reason_kind,
            "reject_reason": review.reject_reason,
            "escalated": bool(review.escalated),
            "machine_run_id": review.machine_run_id,
            "final_run_id": review.final_run_id,
            "timestamp": now,
            # The routing rule's reason as written (placeholders unfilled). Last,
            # so the column is an addition for a table that already has rows.
            "routing_reason": review.routing_reason,
        }
        schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("cycle_id", pa.string()),
                ("review_status", pa.string()),
                ("disposition", pa.string()),
                ("profile", pa.string()),
                ("queue", pa.string()),
                ("reviewer", pa.string()),
                ("reviewed_at", pa.timestamp("ms")),
                ("enqueued_at", pa.timestamp("ms")),
                ("reason_count", pa.int32()),
                ("top_reason_kind", pa.string()),
                ("reject_reason", pa.string()),
                ("escalated", pa.bool_()),
                ("machine_run_id", pa.string()),
                ("final_run_id", pa.string()),
                ("timestamp", pa.timestamp("ms")),
                ("routing_reason", pa.string()),
            ]
        )
        s3_key = f"document_reviews/date={date_partition}/{escaped_doc_id}.parquet"
        legacy_key = f"document_reviews/date={date_partition}/{legacy_doc_name}.parquet"
        if (
            self._save_records_as_parquet(
                [record], s3_key, schema, document_id=document_id, legacy_key=legacy_key
            )
            is False
        ):
            return _refused_response("document review row", [s3_key])
        return {
            "statusCode": 200,
            "body": f"Saved document review row to s3://{self.reporting_bucket}/{s3_key}",
        }

    def save_evaluation_results(self, document: Document) -> Optional[Dict[str, Any]]:
        """
        Save evaluation results for a document to the reporting bucket.

        Args:
            document: Document object containing evaluation results URI

        Returns:
            Dict with status and message, or None if no evaluation results
        """
        if not document.evaluation_results_uri:
            warning_msg = (
                f"No evaluation_results_uri available for document {document.id}"
            )
            logger.warning(warning_msg)
            return None

        try:
            # Load evaluation results from S3
            logger.info(
                f"Loading evaluation results from {document.evaluation_results_uri}"
            )
            eval_result = get_json_content(document.evaluation_results_uri)

            if not eval_result:
                warning_msg = f"Empty evaluation results for document {document.id}"
                logger.warning(warning_msg)
                return None

        except Exception as e:
            error_msg = f"Error loading evaluation results from {document.evaluation_results_uri}: {str(e)}"
            logger.error(error_msg)
            return {"statusCode": 500, "body": error_msg}

        # Define schemas specific to evaluation results (including doc split metrics)
        document_schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("input_key", pa.string()),
                ("evaluation_date", pa.timestamp("ms")),
                ("accuracy", pa.float64()),
                ("precision", pa.float64()),
                ("recall", pa.float64()),
                ("f1_score", pa.float64()),
                ("false_alarm_rate", pa.float64()),
                ("false_discovery_rate", pa.float64()),
                ("weighted_overall_score", pa.float64()),
                ("execution_time", pa.float64()),
                # Doc split classification metrics
                ("page_level_accuracy", pa.float64()),
                ("split_accuracy_without_order", pa.float64()),
                ("split_accuracy_with_order", pa.float64()),
                ("total_pages", pa.int32()),
                ("total_splits", pa.int32()),
                ("correctly_classified_pages", pa.int32()),
                ("correctly_split_without_order", pa.int32()),
                ("correctly_split_with_order", pa.int32()),
                ("config_version", pa.string()),
            ]
        )

        section_schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("section_id", pa.string()),
                ("section_type", pa.string()),
                ("accuracy", pa.float64()),
                ("precision", pa.float64()),
                ("recall", pa.float64()),
                ("f1_score", pa.float64()),
                ("false_alarm_rate", pa.float64()),
                ("false_discovery_rate", pa.float64()),
                ("weighted_overall_score", pa.float64()),
                ("evaluation_date", pa.timestamp("ms")),
                ("config_version", pa.string()),
            ]
        )

        attribute_schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("section_id", pa.string()),
                ("section_type", pa.string()),
                ("attribute_name", pa.string()),
                ("expected", pa.string()),
                ("actual", pa.string()),
                ("matched", pa.bool_()),
                ("score", pa.float64()),
                ("reason", pa.string()),
                ("evaluation_method", pa.string()),
                ("confidence", pa.string()),
                ("confidence_threshold", pa.string()),
                ("weight", pa.float64()),
                ("evaluation_date", pa.timestamp("ms")),
                ("config_version", pa.string()),
            ]
        )

        # Use document.initial_event_time if available, otherwise use current time
        if document.initial_event_time:
            try:
                # Try to parse the initial_event_time string into a datetime object
                doc_time = datetime.datetime.fromisoformat(
                    document.initial_event_time.replace("Z", "+00:00")
                )
                evaluation_date = doc_time
                date_partition = doc_time.strftime("%Y-%m-%d")
                logger.info(
                    f"Using document initial_event_time: {document.initial_event_time} for partitioning"
                )
            except (ValueError, TypeError) as e:
                logger.warning(
                    f"Could not parse document.initial_event_time: {document.initial_event_time}, using current time instead. Error: {str(e)}"
                )
                evaluation_date = datetime.datetime.now()
                date_partition = evaluation_date.strftime("%Y-%m-%d")
        else:
            logger.warning(
                "Document initial_event_time not available, using current time instead"
            )
            evaluation_date = datetime.datetime.now()
            date_partition = evaluation_date.strftime("%Y-%m-%d")

        # Encode the document ID injectively (see object_names)
        document_id = document.id or document.input_key or "unknown"
        escaped_doc_id = encode_name_component(document_id)

        # Create timestamp string for unique filenames (to avoid overwrites if same doc processed multiple times)
        timestamp_str = evaluation_date.strftime("%Y%m%d_%H%M%S_%f")[
            :-3
        ]  # Include milliseconds

        # 1. Document level metrics (including doc split metrics)
        # Extract doc split metrics if available
        doc_split_metrics = eval_result.get("doc_split_metrics", {})

        document_record = {
            "document_id": document_id,
            "input_key": document.input_key,
            "evaluation_date": evaluation_date,  # Use document's initial_event_time
            "accuracy": eval_result.get("overall_metrics", {}).get("accuracy", 0.0),
            "precision": eval_result.get("overall_metrics", {}).get("precision", 0.0),
            "recall": eval_result.get("overall_metrics", {}).get("recall", 0.0),
            "f1_score": eval_result.get("overall_metrics", {}).get("f1_score", 0.0),
            "false_alarm_rate": eval_result.get("overall_metrics", {}).get(
                "false_alarm_rate", 0.0
            ),
            "false_discovery_rate": eval_result.get("overall_metrics", {}).get(
                "false_discovery_rate", 0.0
            ),
            # Preserve None for documents whose sections were all no-ops
            # (no extractable schema). Athena / parquet float64 columns treat
            # this as NULL, so downstream queries can filter with IS NOT NULL
            # instead of accidentally averaging a 0.0 for excluded docs.
            "weighted_overall_score": eval_result.get("overall_metrics", {}).get(
                "weighted_overall_score"
            ),
            "execution_time": eval_result.get("execution_time", 0.0),
            # Doc split classification metrics (None if not available for backward compatibility)
            "page_level_accuracy": (
                doc_split_metrics.get("page_level_accuracy")
                if doc_split_metrics
                else None
            ),
            "split_accuracy_without_order": (
                doc_split_metrics.get("split_accuracy_without_order")
                if doc_split_metrics
                else None
            ),
            "split_accuracy_with_order": (
                doc_split_metrics.get("split_accuracy_with_order")
                if doc_split_metrics
                else None
            ),
            "total_pages": (
                doc_split_metrics.get("total_pages") if doc_split_metrics else None
            ),
            "total_splits": (
                doc_split_metrics.get("total_splits") if doc_split_metrics else None
            ),
            "correctly_classified_pages": (
                doc_split_metrics.get("correctly_classified_pages")
                if doc_split_metrics
                else None
            ),
            "correctly_split_without_order": (
                doc_split_metrics.get("correctly_split_without_order")
                if doc_split_metrics
                else None
            ),
            "correctly_split_with_order": (
                doc_split_metrics.get("correctly_split_with_order")
                if doc_split_metrics
                else None
            ),
            "config_version": document.config_version or "default",
        }

        # Save document metrics in Parquet format
        doc_key = f"evaluation_metrics/document_metrics/date={date_partition}/{escaped_doc_id}_{timestamp_str}_results.parquet"
        refused = []
        if (
            self._save_records_as_parquet(
                [document_record], doc_key, document_schema, document_id=document_id
            )
            is False
        ):
            refused.append(doc_key)

        # 2. Section level metrics
        section_records = []
        # 3. Attribute level records
        attribute_records = []

        # Log section results count
        section_results = eval_result.get("section_results", [])
        logger.info(f"Processing {len(section_results)} section results")

        for section_result in section_results:
            section_id = section_result.get("section_id")
            section_type = section_result.get("document_class", "")

            # Section record
            section_record = {
                "document_id": document_id,
                "section_id": section_id,
                "section_type": section_type,
                "accuracy": section_result.get("metrics", {}).get("accuracy", 0.0),
                "precision": section_result.get("metrics", {}).get("precision", 0.0),
                "recall": section_result.get("metrics", {}).get("recall", 0.0),
                "f1_score": section_result.get("metrics", {}).get("f1_score", 0.0),
                "false_alarm_rate": section_result.get("metrics", {}).get(
                    "false_alarm_rate", 0.0
                ),
                "false_discovery_rate": section_result.get("metrics", {}).get(
                    "false_discovery_rate", 0.0
                ),
                # Sections excluded from scoring (no extractable schema) carry
                # ``None`` — keep it as SQL NULL so per-section rollups don't
                # average in a fake 0.0.
                "weighted_overall_score": section_result.get("metrics", {}).get(
                    "weighted_overall_score"
                ),
                "evaluation_date": evaluation_date,  # Use document's initial_event_time
                "config_version": document.config_version or "default",
            }
            section_records.append(section_record)

            # Log section metrics
            logger.debug(
                f"Added section record for section_id={section_id}, section_type={section_type}"
            )

            # Attribute records
            attributes = section_result.get("attributes", [])
            logger.debug(f"Section {section_id} has {len(attributes)} attributes")

            for attr in attributes:
                # Handle weight field - default to 1.0 if None or missing
                weight_value = attr.get("weight")
                weight = weight_value if weight_value is not None else 1.0

                attribute_record = {
                    "document_id": document_id,
                    "section_id": section_id,
                    "section_type": section_type,
                    "attribute_name": self._serialize_value(attr.get("name", "")),
                    "expected": self._serialize_value(attr.get("expected", "")),
                    "actual": self._serialize_value(attr.get("actual", "")),
                    "matched": attr.get("matched", False),
                    "score": attr.get("score", 0.0),
                    "reason": self._serialize_value(attr.get("reason", "")),
                    "evaluation_method": self._serialize_value(
                        attr.get("evaluation_method", "")
                    ),
                    "confidence": self._serialize_value(attr.get("confidence")),
                    "confidence_threshold": self._serialize_value(
                        attr.get("confidence_threshold")
                    ),
                    "weight": weight,  # Explicitly handle None values
                    "evaluation_date": evaluation_date,  # Use document's initial_event_time
                    "config_version": document.config_version or "default",
                }
                attribute_records.append(attribute_record)
                logger.debug(
                    f"Added attribute record for attribute_name={attr.get('name', '')}"
                )

        # Log counts
        logger.info(
            f"Collected {len(section_records)} section records and {len(attribute_records)} attribute records"
        )

        # Save section metrics in Parquet format
        if section_records:
            section_key = f"evaluation_metrics/section_metrics/date={date_partition}/{escaped_doc_id}_{timestamp_str}_results.parquet"
            if (
                self._save_records_as_parquet(
                    section_records,
                    section_key,
                    section_schema,
                    document_id=document_id,
                )
                is False
            ):
                refused.append(section_key)
        else:
            logger.warning("No section records to save")

        # Save attribute metrics in Parquet format
        if attribute_records:
            attr_key = f"evaluation_metrics/attribute_metrics/date={date_partition}/{escaped_doc_id}_{timestamp_str}_results.parquet"
            if (
                self._save_records_as_parquet(
                    attribute_records,
                    attr_key,
                    attribute_schema,
                    document_id=document_id,
                )
                is False
            ):
                refused.append(attr_key)
        else:
            logger.warning("No attribute records to save")

        if refused:
            return _refused_response("evaluation results", refused)

        logger.info(
            f"Completed saving evaluation results to s3://{self.reporting_bucket}"
        )

        return {
            "statusCode": 200,
            "body": "Successfully saved evaluation results to reporting bucket",
        }

    def _get_pricing_from_config(self) -> PricingMap:
        """
        Get pricing information from the configuration dictionary.

        Builds the lookup with ``idp_common.reporting.pricing.build_pricing_map``
        from the configuration passed to the constructor, cached so it is built
        once.

        Returns:
            Dictionary mapping service/unit combinations to prices; a price
            that could not be read is ``None`` (unpriced).
        """
        if self._pricing_cache is not None:
            return self._pricing_cache
        self._pricing_cache = build_pricing_map(self.config.pricing)
        return self._pricing_cache

    def _get_unit_cost(
        self, service_api: str, unit: str, value: Any = 1
    ) -> Optional[float]:
        """
        Get the unit cost for a specific service API and unit using the
        configuration dictionary (same source as the UI).

        Delegates to ``idp_common.reporting.pricing.unit_cost``, which documents
        the resolution rules: exact pricing key with a longest-suffix walk, no
        substring fallback (#926), and ``None`` rather than $0.00 for a unit
        nothing declares non-chargeable (#1212).

        Args:
            service_api: The AWS service API (e.g., 'bedrock/model-id',
                'textract/operation')
            unit: The unit of measurement (e.g., 'inputTokens', 'pages')
            value: The metered count for this row, which decides the absent-unit
                case — a count of zero cannot cost anything at any rate.

        Returns:
            The unit cost in USD, ``0.0`` for a legitimately free unit, or
            ``None`` when the row is unpriced.
        """
        return unit_cost(self._get_pricing_from_config(), service_api, unit, value)

    def clear_pricing_cache(self):
        """
        Clear the cached pricing data to force reload from configuration on next access.
        Useful for testing or when configuration has been updated.
        """
        self._pricing_cache = None
        logger.info("Pricing cache cleared")

    def save_metering_data(
        self, document: Document, execution_status: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Save metering data for a document to the reporting bucket.

        One workflow execution writes one metering file. When the document carries
        its ``workflow_execution_arn`` the file name is derived from the execution
        rather than from the write time, so writing the same execution's usage
        again in the same hour replaces the file instead of adding a second copy
        (the workflow tracker also records that an execution's usage was written,
        so a redelivery in a later hour is not written at all). Every row carries
        ``execution_arn`` and ``execution_status``, so a failed attempt's usage is
        counted in totals and can be broken out with
        ``WHERE execution_status <> 'SUCCEEDED'``.

        Args:
            document: Document object containing metering data
            execution_status: Terminal status of the execution the usage belongs
                to, or None when the caller does not know it (the column is then
                NULL, as it is on rows written before the column existed).

        Returns:
            Dict with status and message, or None if no metering data
        """
        if not document.metering:
            warning_msg = f"No metering data to save for document {document.id}"
            logger.warning(warning_msg)
            return None

        # Define schema for metering data with new cost fields.
        # ``timestamp`` is the write time (= doc completion time, since this
        # runs at end of workflow). ``initial_event_time`` preserves the
        # queue time for consumers that need queue-time semantics. See
        # docs/reporting-sql-layer.md §2.3 for the partitioning
        # rationale.
        metering_schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("context", pa.string()),
                ("service_api", pa.string()),
                ("unit", pa.string()),
                ("value", pa.float64()),
                ("number_of_pages", pa.int32()),
                ("unit_cost", pa.float64()),
                ("estimated_cost", pa.float64()),
                # Explicit UTC tz — round-8 review fix. Values are
                # written from tz-aware datetimes (datetime.now(UTC),
                # fromisoformat with '+00:00'), so declaring the pyarrow
                # schema as tz="UTC" preserves the tz metadata in the
                # parquet file instead of silently stripping it. Athena
                # treats both forms as UTC on read, but readers outside
                # Athena (Pandas, DuckDB) now see the correct tz too.
                ("timestamp", pa.timestamp("ms", tz="UTC")),
                ("initial_event_time", pa.timestamp("ms", tz="UTC")),
                ("config_version", pa.string()),
                # ``document_class`` — the document's overall classification,
                # derived from ``document.sections`` using the 0/1/N rule:
                # 0 distinct section classes → 'unknown'; 1 → that class;
                # >1 → 'mixed'. Excluded sections (instruction/legal
                # boilerplate) are filtered out. Present on rows written
                # by post-widening writers; older parquet files return
                # NULL via Parquet schema evolution. The rollup Lambda
                # falls back to a ``document_sections_*`` JOIN when this
                # is NULL. See docs/reporting-sql-layer.md §10.
                ("document_class", pa.string()),
                # The workflow execution the row's usage was incurred in, and how
                # that execution ended. A failed, timed-out or aborted execution
                # writes its partial usage too, so totals are actual spend; these
                # two columns are what separate a failed attempt from the run
                # that later succeeded. NULL on rows written before they existed.
                ("execution_arn", pa.string()),
                ("execution_status", pa.string()),
            ]
        )

        # Partition by WRITE TIME (= completion time). Every metering row
        # lands in the current partition — no time-travel into past
        # partitions, so rollup rows are trivially append-only. The
        # ``initial_event_time`` column preserves queue-time semantics for
        # any consumer that needs them.
        timestamp = datetime.datetime.now(datetime.timezone.utc)
        date_partition = timestamp.strftime("%Y-%m-%d")
        hour_partition = timestamp.strftime("%H")

        # Parse initial_event_time for the column value (best-effort — falls
        # back to timestamp if parsing fails or the field is missing).
        # Round-9 review fix: the metering parquet schema now declares
        # ``tz="UTC"``, which requires timezone-AWARE datetimes. A naive
        # ISO string like ``"2026-08-27T12:34:56"`` (no Z, no offset)
        # parses to a naive datetime; the previous None-fallback didn't
        # catch it. Force UTC on any naive result so pyarrow doesn't
        # raise ArrowInvalid at write.
        initial_event_time: Optional[datetime.datetime] = None
        if document.initial_event_time:
            try:
                initial_event_time = datetime.datetime.fromisoformat(
                    document.initial_event_time.replace("Z", "+00:00")
                )
            except (ValueError, TypeError) as e:
                logger.warning(
                    f"Could not parse document.initial_event_time: "
                    f"{document.initial_event_time}. Error: {str(e)}"
                )
        if initial_event_time is None:
            # Log the fallback — downstream queue-latency computations
            # (initial_event_time → timestamp) would otherwise silently
            # read as 0 duration, indistinguishable from truly-instant
            # processing. Round-11 review fix.
            logger.warning(
                f"Document {document.id!r} has no initial_event_time; "
                f"falling back to completion timestamp {timestamp.isoformat()}. "
                f"Queue-latency metrics for this doc will read as 0."
            )
            initial_event_time = timestamp
        elif initial_event_time.tzinfo is None:
            # Naive datetime — assume UTC (matches the queue-time
            # convention used everywhere else in the pipeline).
            initial_event_time = initial_event_time.replace(
                tzinfo=datetime.timezone.utc
            )

        # Encode the document ID injectively (see object_names)
        document_id = document.id or document.input_key or "unknown"
        escaped_doc_id = encode_name_component(document_id)

        # Create timestamp string for unique filenames (to avoid overwrites if same doc processed multiple times)
        timestamp_str = timestamp.strftime("%Y%m%d_%H%M%S_%f")[
            :-3
        ]  # Include milliseconds

        # Derive the document's overall classification from its sections.
        # 0 distinct classes → 'unknown' (in-flight, FAILED, or classifier
        # didn't fire); 1 → that class; >1 → 'mixed' (packet document).
        # Excluded sections (instruction/legal boilerplate — Section.excluded)
        # are filtered out so a W2 with an instructions page doesn't read as
        # 'mixed'. Matches the read-side 0/1/N rule that the widget
        # previously computed at query time from ``document_sections_*``,
        # but with the ``excluded`` filter that the read-side lacked — see
        # docs/reporting-sql-layer.md §10 and the PR description.
        section_classes = {
            s.classification
            for s in (document.sections or [])
            if s.classification and not s.excluded
        }
        if not section_classes:
            document_class = "unknown"
        elif len(section_classes) == 1:
            document_class = next(iter(section_classes))
        else:
            document_class = "mixed"

        # Process metering data
        metering_records = []
        # service_api values with no pricing entry at all. Collected so the miss
        # is reported once per document as well as per row — a single grep-able
        # line naming every unpriced service, rather than a warning buried among
        # the per-unit ones.
        # Each member is "<service_api> [<unit>]": the miss is per (service, unit)
        # rather than per service, because either axis can be the one that has no
        # price — no entry for the service at all, or an entry that omits a unit
        # nothing declares as free (#1212). Naming only the service would report
        # the second case as though the whole model were unpriced.
        unpriced_rows = set()
        # Running total of the per-row ``estimated_cost`` values below, for the
        # ``DocumentEstimatedCost`` CloudWatch metric (GitHub issue #934 item 2).
        # Accumulated from the SAME figure written to the parquet row, so the
        # metric cannot drift from the Athena ledger; nothing is recomputed and no
        # pricing decision is taken here.
        #
        # Starts at None and only becomes a number once a priced row is seen, so
        # a document whose every row is unpriced emits NO cost datapoint rather
        # than a 0.00 — the same NULL-not-zero rule the metering columns follow,
        # and for the same reason: a zero there is indistinguishable from
        # something genuinely free and silently understates spend.
        # ``unpriced_row_count`` is counted separately from the ``unpriced_rows``
        # set because that set is keyed on (service, unit) and so de-duplicates;
        # the metric needs a row count.
        priced_cost_total: Optional[float] = None
        unpriced_row_count = 0

        for context, service_api, unit, float_value in iter_metering_rows(
            document.metering
        ):
            # Get the number of pages from the document
            num_pages = document.num_pages if document.num_pages is not None else 0

            # Calculate unit cost and estimated cost using pricing from
            # configuration. ``None`` means the pricing configuration has no
            # entry for this service at all, so both cost columns are written
            # as NULL instead of $0.00: a zero is indistinguishable from
            # something that is genuinely free, and it silently understates
            # spend. SUM() in Athena ignores NULLs the same way it would a
            # zero, so totals are unaffected, but the gap is now queryable
            # (``WHERE unit_cost IS NULL``). See _get_unit_cost.
            # ``float_value``, not the raw ``value``: the row records
            # float_value, so classifying on anything else would judge one
            # number and store another. It matters in both directions — a
            # count of "0" as a string is a measured zero once converted, and
            # an unconvertible count became 1.0 with a warning above, which
            # is a non-zero the strict branch should see rather than a string
            # the classifier reads as unreadable.
            unit_cost = self._get_unit_cost(service_api, unit, float_value)
            if unit_cost is None:
                unpriced_rows.add(f"{service_api} [{unit}]")
                estimated_cost = None
                unpriced_row_count += 1
            else:
                estimated_cost = float_value * unit_cost
                priced_cost_total = (
                    estimated_cost
                    if priced_cost_total is None
                    else priced_cost_total + estimated_cost
                )

            metering_record = {
                "document_id": document_id,
                "context": context,
                "service_api": service_api,
                "unit": unit,
                "value": float_value,
                "number_of_pages": num_pages,
                "unit_cost": unit_cost,
                "estimated_cost": estimated_cost,
                "timestamp": timestamp,
                "initial_event_time": initial_event_time,
                "config_version": document.config_version or "default",
                "document_class": document_class,
                "execution_arn": document.workflow_execution_arn or None,
                "execution_status": execution_status,
            }
            metering_records.append(metering_record)

        if unpriced_rows:
            logger.warning(
                f"UNPRICED for document {document_id}: {sorted(unpriced_rows)}. "
                f"Cost for these rows is NULL, so reported spend for this "
                f"document is INCOMPLETE. Add the missing pricing entry — or, "
                f"for a unit an entry omits, the missing unit rate — to "
                f"config_library/pricing.yaml; declare the unit non-chargeable "
                f"in idp_common.metering_units only with the AWS price-list "
                f"reading that shows it is."
            )

        # Emit the document's cost to CloudWatch so it can be alarmed on, which
        # the parquet ledger cannot be. Deliberately BEFORE the parquet write and
        # outside its success path: the spend happened whether or not the write
        # succeeds, and a cost figure suppressed by a reporting-bucket failure is
        # the one time you most want it. Fire-and-forget inside the helper, so a
        # CloudWatch outage cannot fail this document's reporting.
        emit_document_cost_metrics(
            estimated_cost=priced_cost_total,
            unpriced_row_count=unpriced_row_count,
        )

        # Save metering data in Parquet format. Path is date+hour partitioned
        # so the tier picker's <2h tail query can prune to the current hour
        # instead of scanning the whole day (see docs/reporting-sql-layer.md §2).
        if metering_records:
            # Keyed by execution when it is known, so the same execution's usage
            # written twice in one hour lands on one object, not two. Without an
            # execution, the write time keeps names unique as before.
            # The name an earlier release gave the same execution's object is
            # passed as ``legacy_key``, so a redelivery across an upgrade within
            # the hour replaces it rather than adding a second copy.
            hour_prefix = f"metering/date={date_partition}/hour={hour_partition}/"
            run_suffix = timestamp_str
            legacy_key = None
            if document.workflow_execution_arn:
                execution_name = document.workflow_execution_arn.rsplit(":", 1)[-1]
                run_suffix = "exec_" + encode_name_component(execution_name)
                legacy_key = (
                    f"{hour_prefix}{legacy_document_name(document_id)}_exec_"
                    f"{re.sub(r'[^A-Za-z0-9._-]', '_', execution_name)}_results.parquet"
                )
            metering_key = f"{hour_prefix}{escaped_doc_id}_{run_suffix}_results.parquet"
            if (
                self._save_records_as_parquet(
                    metering_records,
                    metering_key,
                    metering_schema,
                    document_id=document_id,
                    legacy_key=legacy_key,
                )
                is False
            ):
                return _refused_response("metering data", [metering_key])
            logger.info(f"Saved {len(metering_records)} metering records")
        else:
            logger.warning("No metering records to save")

        return {
            "statusCode": 200,
            "body": "Successfully saved metering data to reporting bucket",
        }

    def save_document_sections(self, document: Document) -> Optional[Dict[str, Any]]:
        """
        Save document sections data to the reporting bucket.

        This method processes each section in the document, loads the extraction
        results from S3, and saves them as Parquet files with dynamic schema
        inference and the specified partition structure.

        Args:
            document: Document object containing sections with extraction results

        Returns:
            Dict with status and message, or None if no sections to process
        """
        if not document.sections:
            warning_msg = f"No sections to save for document {document.id}"
            logger.warning(warning_msg)
            return None

        # Use document.initial_event_time if available, otherwise use current time.
        # Round-20 review fix (#1183): the fallback paths used naive
        # ``datetime.now()`` (system local time) so the section-parquet
        # date partition and timestamp column diverged from every other
        # reporting-table writer (which round-13 migrated to UTC).
        # Non-UTC hosts (unit tests, local reproducers) landed section
        # rows in the wrong date partition. Fix: use UTC everywhere and
        # strip tz to match the naive schema (section tables use naive
        # timestamp; Athena reads naive as UTC).
        if document.initial_event_time:
            try:
                # Try to parse the initial_event_time string into a datetime object
                doc_time = datetime.datetime.fromisoformat(
                    document.initial_event_time.replace("Z", "+00:00")
                )
                if doc_time.tzinfo is not None:
                    doc_time = doc_time.astimezone(datetime.timezone.utc).replace(
                        tzinfo=None
                    )
                timestamp = doc_time
                date_partition = doc_time.strftime("%Y-%m-%d")
                logger.info(
                    f"Using document initial_event_time: {document.initial_event_time} for partitioning"
                )
            except (ValueError, TypeError) as e:
                logger.warning(
                    f"Could not parse document.initial_event_time: {document.initial_event_time}, using current time instead. Error: {str(e)}"
                )
                current_time = datetime.datetime.now(datetime.timezone.utc).replace(
                    tzinfo=None
                )
                timestamp = current_time
                date_partition = current_time.strftime("%Y-%m-%d")
        else:
            logger.warning(
                "Document initial_event_time not available, using current time instead"
            )
            current_time = datetime.datetime.now(datetime.timezone.utc).replace(
                tzinfo=None
            )
            timestamp = current_time
            date_partition = current_time.strftime("%Y-%m-%d")

        # Encode the document ID injectively (see object_names)
        document_id = document.id or document.input_key or "unknown"
        escaped_doc_id = encode_name_component(document_id)
        legacy_doc_name = legacy_document_name(document_id)

        sections_processed = 0
        sections_with_errors = 0
        sections_refused = 0
        total_records_saved = 0
        section_types_processed = set()  # Track unique section types

        logger.info(
            f"Processing {len(document.sections)} sections for document {document_id}"
        )

        for section in document.sections:
            try:
                # Skip sections without extraction results
                if not section.extraction_result_uri:
                    logger.warning(
                        f"Section {section.section_id} has no extraction_result_uri, skipping"
                    )
                    continue

                # Skip sections whose class is marked as excluded from
                # processing. Their result.json is a small "skipped" stub and
                # has no extractable attributes to report on — including it
                # would pollute the section parquet schema.
                from idp_common.section_exclusion import is_section_excluded

                if is_section_excluded(section):
                    logger.info(
                        "Reporting skipped for excluded section %s "
                        "(class=%s, reason=%s)",
                        section.section_id,
                        section.classification,
                        section.exclusion_reason or "excluded",
                    )
                    continue

                logger.info(
                    f"Processing section {section.section_id} with classification '{section.classification}'"
                )

                # Load extraction results from S3
                try:
                    extraction_data = get_json_content(section.extraction_result_uri)
                    if not extraction_data:
                        logger.warning(
                            f"Empty extraction results for section {section.section_id}, skipping"
                        )
                        continue
                except Exception as e:
                    logger.error(
                        f"Error loading extraction results from {section.extraction_result_uri}: {str(e)}"
                    )
                    sections_with_errors += 1
                    continue

                # Prepare records for this section
                section_records = []

                # Handle different data structures
                if isinstance(extraction_data, dict):
                    # Multi-instance (#715): one row per instance, so the class's
                    # fields keep their own Athena columns instead of collapsing
                    # into a single opaque `inference_result.instances` blob.
                    instances = self._multi_instance_records(
                        section.classification, extraction_data
                    )
                    if instances is not None:
                        for i, instance in enumerate(instances):
                            per_instance = dict(extraction_data)
                            per_instance["inference_result"] = instance
                            flattened_item = self._flatten_json_data(per_instance)
                            flattened_item["section_id"] = section.section_id
                            flattened_item["document_id"] = document_id
                            flattened_item["section_classification"] = (
                                section.classification
                            )
                            flattened_item["section_confidence"] = section.confidence
                            flattened_item["timestamp"] = timestamp
                            flattened_item["record_index"] = i
                            flattened_item["config_version"] = (
                                document.config_version or "default"
                            )
                            section_records.append(flattened_item)
                    else:
                        # Flatten the JSON data
                        flattened_data = self._flatten_json_data(extraction_data)

                        # Add section metadata
                        flattened_data["section_id"] = section.section_id
                        flattened_data["document_id"] = document_id
                        flattened_data["section_classification"] = (
                            section.classification
                        )
                        flattened_data["section_confidence"] = section.confidence
                        flattened_data["timestamp"] = timestamp
                        flattened_data["config_version"] = (
                            document.config_version or "default"
                        )

                        section_records.append(flattened_data)

                elif isinstance(extraction_data, list):
                    # Handle list of records
                    for i, item in enumerate(extraction_data):
                        if isinstance(item, dict):
                            flattened_item = self._flatten_json_data(item)
                        else:
                            flattened_item = {"value": str(item)}

                        # Add section metadata and record index
                        flattened_item["section_id"] = section.section_id
                        flattened_item["document_id"] = document_id
                        flattened_item["section_classification"] = (
                            section.classification
                        )
                        flattened_item["section_confidence"] = section.confidence
                        flattened_item["record_index"] = i
                        flattened_item["config_version"] = (
                            document.config_version or "default"
                        )

                        section_records.append(flattened_item)
                else:
                    # Handle primitive types
                    record = {
                        "section_id": section.section_id,
                        "document_id": document_id,
                        "section_classification": section.classification,
                        "section_confidence": section.confidence,
                        "value": str(extraction_data),
                        "config_version": document.config_version or "default",
                    }
                    section_records.append(record)

                # Review columns only for documents routed to a review queue,
                # so rows of every other document are unchanged (add-only).
                review = getattr(self, "_review", None)
                if review is not None:
                    for record in section_records:
                        record["review_status"] = review.review_status
                        record["reviewed_by"] = review.reviewer
                        record["reviewed_at"] = review.reviewed_at
                        record["review_queue"] = review.queue

                if not section_records:
                    logger.warning(
                        f"No records to save for section {section.section_id}"
                    )
                    continue

                # Create dynamic schema for this section's data
                schema = self._create_dynamic_schema(section_records)

                # Sanitize all records to ensure robust type compatibility
                section_records = self._sanitize_records_for_schema(
                    section_records, schema
                )

                # Create S3 key with separate tables for each section type
                # document_sections/{section_type}/date={date}/{escaped_doc_id}_section_{section_id}.parquet
                section_type = (
                    section.classification if section.classification else "unknown"
                )
                # Every part of the name is injective (see ``object_names``),
                # so no other document's or class's rows share this object.
                s3_key = (
                    f"document_sections/"
                    f"{section_type_prefix(section_type)}/"
                    f"date={date_partition}/"
                    f"{escaped_doc_id}_section_"
                    f"{encode_name_component(str(section.section_id))}.parquet"
                )
                legacy_key = (
                    f"document_sections/"
                    f"{legacy_section_type_prefix(section_type)}/"
                    f"date={date_partition}/"
                    f"{legacy_doc_name}_section_{section.section_id}.parquet"
                )

                # Save the section data as Parquet
                if (
                    self._save_records_as_parquet(
                        section_records,
                        s3_key,
                        schema,
                        document_id=document_id,
                        legacy_key=legacy_key,
                    )
                    is False
                ):
                    sections_with_errors += 1
                    sections_refused += 1
                    continue

                sections_processed += 1
                total_records_saved += len(section_records)

                logger.info(
                    f"Saved {len(section_records)} records for section {section.section_id} "
                    f"to s3://{self.reporting_bucket}/{s3_key}"
                )

                # Track this section type and create/update Glue table if needed
                if section_type not in section_types_processed:
                    section_types_processed.add(section_type)
                    # Try to create or update the Glue table for this section type
                    table_created = self._create_or_update_glue_table(
                        section_type, schema
                    )
                    if table_created:
                        logger.info(
                            f"Created/updated Glue table for section type: {section_type}"
                        )

            except Exception as e:
                logger.error(f"Error processing section {section.section_id}: {str(e)}")
                sections_with_errors += 1
                continue

        # Log summary
        logger.info(
            f"Document sections processing complete for {document_id}: "
            f"{sections_processed} sections processed successfully, "
            f"{sections_with_errors} sections had errors, "
            f"{total_records_saved} total records saved"
        )

        # A refused section is counted in sections_with_errors as well; the
        # others failed for another reason, and are named beside the refusals
        # so a call with both reports both.
        sections_failed = sections_with_errors - sections_refused
        errors_note = (
            f"; {sections_failed} not saved because of errors"
            if sections_failed
            else ""
        )
        if sections_refused:
            return {
                "statusCode": 409,
                "body": f"Saved {sections_processed} document sections; "
                f"{sections_refused} not saved because their objects hold "
                f"another document's rows{errors_note}",
            }

        # A section that could not be read or written is a data set not saved,
        # so the reporting Lambda reports it; the sections saved stay saved.
        if sections_with_errors:
            return {
                "statusCode": 500,
                "body": f"Saved {sections_processed} document sections; "
                f"{sections_with_errors} not saved because of errors",
            }

        if sections_processed == 0:
            return {
                "statusCode": 200,
                "body": f"No sections with extraction results found for document {document_id}",
            }

        return {
            "statusCode": 200,
            "body": f"Successfully saved {sections_processed} document sections "
            f"with {total_records_saved} total records to reporting bucket",
        }

    def _create_or_update_rule_validation_glue_table(
        self, table_name: str, schema: pa.Schema
    ) -> bool:
        """
        Create or update a Glue table for rule validation data.

        Args:
            table_name: Table name (e.g., 'rule_validation_summary')
            schema: PyArrow schema for the table

        Returns:
            True if table was created or updated, False otherwise
        """
        if not self.glue_client or not self.database_name:
            logger.warning(
                f"Glue client or database name not configured, skipping table creation for {table_name}"
            )
            return False

        columns = self._convert_schema_to_glue_columns(schema)

        table_input = {
            "Name": table_name,
            "Description": f"Rule validation data: {table_name}",
            "StorageDescriptor": {
                "Columns": columns,
                "Location": f"s3://{self.reporting_bucket}/{table_name}/",
                "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
                "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
                "Compressed": True,
                "SerdeInfo": {
                    "SerializationLibrary": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
                },
            },
            "PartitionKeys": [{"Name": "date", "Type": "string"}],
            "TableType": "EXTERNAL_TABLE",
            "Parameters": {
                "projection.enabled": "true",
                "projection.date.type": "date",
                "projection.date.format": "yyyy-MM-dd",
                "projection.date.range": "2020-01-01,NOW",
                "projection.date.interval": "1",
                "projection.date.interval.unit": "DAYS",
                "storage.location.template": f"s3://{self.reporting_bucket}/{table_name}/date=${{date}}/",
            },
        }

        try:
            existing_table_response = self.glue_client.get_table(
                DatabaseName=self.database_name, Name=table_name
            )
            existing_columns = existing_table_response["Table"]["StorageDescriptor"][
                "Columns"
            ]
            merged_columns, columns_changed = self._merge_glue_columns(
                existing_columns, columns
            )

            if columns_changed:
                table_input["StorageDescriptor"]["Columns"] = merged_columns
                table_input["Parameters"] = self._merge_glue_table_parameters(
                    existing_table_response, table_input["Parameters"]
                )
                self.glue_client.update_table(
                    DatabaseName=self.database_name, TableInput=table_input
                )
                logger.info(f"Updated Glue table {table_name}")
                return True
            return False

        except Exception as e:
            if "EntityNotFoundException" in str(e):
                table_input["StorageDescriptor"]["Columns"] = self._merge_glue_columns(
                    [], columns
                )[0]
                try:
                    self.glue_client.create_table(
                        DatabaseName=self.database_name, TableInput=table_input
                    )
                    logger.info(f"Created Glue table {table_name}")
                    return True
                except Exception as create_error:
                    if "AlreadyExistsException" not in str(create_error):
                        logger.error(
                            f"Error creating table {table_name}: {str(create_error)}"
                        )
                    return False
            else:
                logger.error(
                    f"Unexpected error checking/updating table {table_name}: {str(e)}"
                )
            return False

    def save_rule_validation_results(
        self, document: Document
    ) -> Optional[Dict[str, Any]]:
        """
        Save rule validation results for a document to the reporting bucket.

        Args:
            document: Document object containing rule validation result URI

        Returns:
            Dict with status and message, or None if no rule validation results
        """
        if (
            not hasattr(document, "rule_validation_result")
            or not document.rule_validation_result
        ):
            logger.warning(
                f"No rule_validation_result available for document {document.id}"
            )
            return None

        # Get the JSON summary file (not the markdown file)
        if hasattr(document.rule_validation_result, "summary") and hasattr(
            document.rule_validation_result.summary, "consolidated_summary_uri"
        ):
            # Replace .md with .json to get the JSON summary
            json_uri = document.rule_validation_result.summary.consolidated_summary_uri.replace(
                ".md", ".json"
            )
        elif document.rule_validation_result.output_uri:
            # Fallback to output_uri, replace .md with .json if needed
            json_uri = document.rule_validation_result.output_uri.replace(
                ".md", ".json"
            )
        else:
            logger.warning(
                f"No output_uri in rule_validation_result for document {document.id}"
            )
            return None

        try:
            logger.info(f"Loading rule validation results from {json_uri}")
            rule_validation_data = get_json_content(json_uri)

            if not rule_validation_data:
                logger.warning(
                    f"Empty rule validation results for document {document.id}"
                )
                return None

        except Exception as e:
            error_msg = (
                f"Error loading rule validation results from {json_uri}: {str(e)}"
            )
            logger.error(error_msg)
            return {"statusCode": 500, "body": error_msg}

        # Define schemas. Schema stays naive to keep the Glue column
        # mapping stable (naive pa.timestamp("ms") → Hive "timestamp"; the
        # tz-aware variant maps to a different type Athena would see as
        # ``timestamp with time zone`` and existing Glue tables were
        # created without tz). Round-13 review fix strips tz on write below.
        document_summary_schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("input_key", pa.string()),
                ("validation_date", pa.timestamp("ms")),
                ("overall_status", pa.string()),
                ("total_policy_types", pa.int32()),
                ("total_rules", pa.int32()),
                ("pass_count", pa.int32()),
                ("fail_count", pa.int32()),
                ("information_not_found_count", pa.int32()),
            ]
        )

        rule_details_schema = pa.schema(
            [
                ("document_id", pa.string()),
                ("policy_type", pa.string()),
                ("rule", pa.string()),
                ("recommendation", pa.string()),
                ("reasoning", pa.string()),
                ("supporting_pages", pa.string()),
                ("validation_date", pa.timestamp("ms")),
                # Added last, so a query written against the earlier columns reads
                # the same positions. Null for a summary written before rule ids
                # and normalised verdicts existed.
                ("rule_id", pa.string()),
                ("verdict", pa.string()),
            ]
        )

        # Get timestamp. Round-13 review fix: compute UTC deliberately
        # (datetime.now(timezone.utc)) so the wall-clock is unambiguous —
        # datetime.now() previously returned the container's local time,
        # which on non-Lambda hosts (unit tests, local reproducers) drifts
        # from UTC. Then STRIP tz to match the naive parquet schema —
        # changing the schema to tz-aware would flip Glue's column type
        # to ``timestamp with time zone`` and break already-existing
        # rule_validation Glue tables. UTC-then-strip keeps semantics
        # correct and Athena reads the naive timestamp back as UTC.
        if document.initial_event_time:
            try:
                doc_time = datetime.datetime.fromisoformat(
                    document.initial_event_time.replace("Z", "+00:00")
                )
                if doc_time.tzinfo is not None:
                    doc_time = doc_time.astimezone(datetime.timezone.utc).replace(
                        tzinfo=None
                    )
                validation_date = doc_time
                date_partition = doc_time.strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                validation_date = datetime.datetime.now(datetime.timezone.utc).replace(
                    tzinfo=None
                )
                date_partition = validation_date.strftime("%Y-%m-%d")
        else:
            validation_date = datetime.datetime.now(datetime.timezone.utc).replace(
                tzinfo=None
            )
            date_partition = validation_date.strftime("%Y-%m-%d")

        # Round-12 review fix: dict.get() only returns the default when the
        # KEY is absent; if the JSON payload has ``"document_id": null``,
        # dict.get returns None even with a fallback. And document.id itself
        # can be None. Coalesce explicitly so the name encoding below doesn't
        # TypeError on None and abort rule-validation saving for the doc.
        document_id = (
            rule_validation_data.get("document_id") or document.id or "unknown"
        )
        escaped_doc_id = encode_name_component(document_id)
        legacy_doc_name = legacy_document_name(document_id)

        # Prepare document summary
        overall_stats = rule_validation_data.get("overall_statistics", {})
        recommendation_counts = overall_stats.get("recommendation_counts", {})
        # The normalised counts when the summary has them: they count "pass" and
        # "Pass" alike. A summary written before verdicts existed has only the
        # label counts, which are exact-match.
        verdict_counts = overall_stats.get("verdict_counts")
        if isinstance(verdict_counts, dict):
            pass_count = verdict_counts.get("pass", 0)
            fail_count = verdict_counts.get("fail", 0)
            not_found_count = verdict_counts.get("not_found", 0)
        else:
            pass_count = recommendation_counts.get("Pass", 0)
            fail_count = recommendation_counts.get("Fail", 0)
            not_found_count = recommendation_counts.get("Information Not Found", 0)

        document_record = {
            "document_id": document_id,
            "input_key": document.input_key,
            "validation_date": validation_date,
            "overall_status": rule_validation_data.get("overall_status", "UNKNOWN"),
            "total_policy_types": rule_validation_data.get("total_policy_types", 0),
            "total_rules": overall_stats.get("total_rules", 0),
            "pass_count": pass_count,
            "fail_count": fail_count,
            "information_not_found_count": not_found_count,
        }

        # Save document summary
        doc_summary_key = f"rule_validation_summary/date={date_partition}/{escaped_doc_id}_summary.parquet"
        refused = []
        if (
            self._save_records_as_parquet(
                [document_record],
                doc_summary_key,
                document_summary_schema,
                document_id=document_id,
                legacy_key=f"rule_validation_summary/date={date_partition}/{legacy_doc_name}_summary.parquet",
            )
            is False
        ):
            refused.append(doc_summary_key)
        else:
            logger.info(
                f"Saved document summary to s3://{self.reporting_bucket}/{doc_summary_key}"
            )
            self._create_or_update_rule_validation_glue_table(
                "rule_validation_summary", document_summary_schema
            )

        # Prepare rule details
        rule_records = []
        rule_details = rule_validation_data.get("rule_details", {})

        for policy_type, rule_stats in rule_details.items():
            rules_list = rule_stats.get("rules", [])
            for rule_detail in rules_list:
                rule_records.append(
                    {
                        "document_id": document_id,
                        "policy_type": policy_type,
                        "rule": rule_detail.get("rule", "Unknown"),
                        "recommendation": rule_detail.get("recommendation", "Unknown"),
                        "reasoning": rule_detail.get("reasoning", ""),
                        "supporting_pages": json.dumps(
                            rule_detail.get("supporting_pages", [])
                        ),
                        "validation_date": validation_date,
                        "rule_id": rule_detail.get("rule_id"),
                        "verdict": rule_detail.get("verdict"),
                    }
                )

        if rule_records:
            rule_details_key = f"rule_validation_details/date={date_partition}/{escaped_doc_id}_details.parquet"
            if (
                self._save_records_as_parquet(
                    rule_records,
                    rule_details_key,
                    rule_details_schema,
                    document_id=document_id,
                    legacy_key=f"rule_validation_details/date={date_partition}/{legacy_doc_name}_details.parquet",
                )
                is False
            ):
                refused.append(rule_details_key)
            else:
                logger.info(
                    f"Saved {len(rule_records)} rule details to s3://{self.reporting_bucket}/{rule_details_key}"
                )
                self._create_or_update_rule_validation_glue_table(
                    "rule_validation_details", rule_details_schema
                )

        if refused:
            return _refused_response("rule validation results", refused)

        return {
            "statusCode": 200,
            "body": f"Successfully saved rule validation results: 1 summary + {len(rule_records)} rule details",
        }
