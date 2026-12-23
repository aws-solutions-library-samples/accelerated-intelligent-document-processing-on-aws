# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Document-attribute index operations (#1851).

Thin wrappers over ``idp_common.attribute_lookup``, which holds every rule: value
normalisation, the lookup items, the indexed-keys setting and the backfill. These
calls use the caller's AWS credentials directly, like the rest of the SDK, so they
are not filtered by a Cognito user's configuration scope; the API operation
``lookupDocumentsByAttribute`` and the MCP tool are.
"""

from typing import Any, List, Optional, Sequence

from idp_sdk.exceptions import (
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPValidationError,
)
from idp_sdk.models.attributes import (
    AttributeIndexBackfillResult,
    AttributeLookupDocument,
    AttributeLookupResult,
)


class AttributeOperation:
    """Look documents up by attribute, and manage which keys are indexed."""

    def __init__(self, client):
        self._client = client

    # ----- tables ---------------------------------------------------------
    def _table(self, logical_id: str, stack_name: Optional[str]):
        import boto3

        from idp_sdk._core.stack_info import StackInfo

        name = self._client._require_stack(stack_name)
        physical = StackInfo(name, self._client._region)._get_table_name(logical_id)
        if not physical:
            raise IDPResourceNotFoundError(f"{logical_id} not found in stack '{name}'")
        return boto3.resource("dynamodb", region_name=self._client._region).Table(
            physical
        )

    def _store(self, stack_name: Optional[str]):
        from idp_common.attribute_lookup import IndexedKeysStore

        return IndexedKeysStore(self._table("ConfigurationTable", stack_name))

    # ----- the indexed keys -----------------------------------------------
    def indexed_keys(self, stack_name: Optional[str] = None) -> List[str]:
        """The attribute keys the stack indexes. Empty by default."""
        return self._store(stack_name).get()

    def set_indexed_keys(
        self, keys: Sequence[str], stack_name: Optional[str] = None
    ) -> List[str]:
        """Replace the indexed keys. Returns what was stored.

        Documents ingested from now on are indexed under the new keys. Run
        :meth:`backfill_index` for documents ingested before a key was added.
        """
        from idp_common.attribute_lookup import LookupValueError

        try:
            return self._store(stack_name).put(list(keys), updated_by="idp-sdk")
        except LookupValueError as e:
            raise IDPValidationError(str(e)) from e

    # ----- lookup -----------------------------------------------------------
    def lookup(
        self,
        key: str,
        value: Any,
        limit: int = 50,
        next_token: Optional[str] = None,
        stack_name: Optional[str] = None,
    ) -> AttributeLookupResult:
        """One page of the documents whose attribute ``key`` holds ``value``.

        ``value`` keeps its type: ``1``, ``"1"`` and ``True`` are different values.
        A list-valued attribute matches any one of its elements. Refused with
        :class:`IDPValidationError` when ``key`` is not indexed.
        """
        from idp_common import attribute_lookup as al

        try:
            page = al.lookup_documents(
                self._table("TrackingTable", stack_name),
                key,
                value,
                indexed_keys=self.indexed_keys(stack_name),
                limit=limit,
                exclusive_start_key=al.decode_unsealed_token(next_token),
            )
        except al.LookupValueError as e:
            raise IDPValidationError(str(e)) from e
        except IDPResourceNotFoundError:
            raise
        except Exception as e:
            raise IDPProcessingError(f"Attribute lookup failed: {e}") from e
        return AttributeLookupResult(
            documents=[
                AttributeLookupDocument(
                    document_id=row["ObjectKey"],
                    status=row.get("ObjectStatus"),
                    config_version=row.get("ConfigVersion"),
                    initial_event_time=row.get("InitialEventTime"),
                    completion_time=row.get("CompletionTime"),
                    attributes=row.get("DocumentAttributes") or {},
                )
                for row in page.documents
            ],
            next_token=al.encode_unsealed_token(page.last_key),
        )

    # ----- backfill -----------------------------------------------------------
    def backfill_index(
        self, dry_run: bool = False, stack_name: Optional[str] = None
    ) -> AttributeIndexBackfillResult:
        """Re-sync every document's lookup items with the current indexed keys.

        For documents ingested before a key was indexed, and to remove items for
        keys no longer indexed. Reads the whole tracking table with a paginated
        scan, so it costs read capacity in proportion to the table's size.
        """
        from idp_common.attribute_lookup import backfill_lookups

        keys = self.indexed_keys(stack_name)
        try:
            result = backfill_lookups(
                self._table("TrackingTable", stack_name), keys, dry_run=dry_run
            )
        except Exception as e:
            raise IDPProcessingError(f"Attribute index backfill failed: {e}") from e
        return AttributeIndexBackfillResult(
            indexed_keys=keys,
            documents=result.documents,
            written=result.written,
            deleted=result.deleted,
            skipped_values=result.skipped_values,
            dry_run=dry_run,
        )
