# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Base class for IDP MCP tools, and the configuration-scope lookups they share."""

import os
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterable, Optional

#: Message for a request naming a batch none of whose documents the caller may see,
#: identical to the one for a batch that does not exist, so a refusal does not say
#: whether the batch exists.
BATCH_NOT_FOUND = "Batch not found: {batch_id}"


#: Returned by every tool called without a verified caller. The handler never does
#: that, so this is the answer for any future path that forgets to pass one, rather
#: than reading the absence as an unscoped caller.
NO_CALLER = {
    "success": False,
    "error": "Unauthorized: the caller of this request could not be verified.",
}


#: The Lambda context of the invocation a tool runs in, set by the handler, so the
#: request id an error reply names is the one this invocation's log lines carry.
REQUEST_CONTEXT: ContextVar[Any] = ContextVar("mcp_request_context", default=None)


def unexpected_error_text(exc: BaseException, *, operation: str) -> str:
    """The reply text for an exception a tool did not expect.

    The text of an AWS SDK exception names the role, the account and the resource
    a call was refused on, and none of that is written for the MCP client, whose
    model reads the reply. The detail and traceback are logged under the request
    id, and the reply carries the generic message with that id.
    """
    from idp_common.api_adapter import caller_safe_error_message

    return caller_safe_error_message(
        exc, operation=operation, context=REQUEST_CONTEXT.get()
    )


def tool_error_text(
    exc: BaseException,
    *,
    operation: str,
    caller_facing: Iterable[str] = (),
) -> str:
    """The reply text for an exception a tool caught, chosen by what it is.

    A ``ValueError`` is a refusal of the caller's input and keeps its message, as
    :func:`idp_common.api_adapter.caller_error_text` decides. An exception whose
    message is exactly one of ``caller_facing`` keeps it too: those are messages
    composed from the caller's own arguments, such as :data:`BATCH_NOT_FOUND` for
    the batch id they named, so the message is compared whole rather than by the
    exception's class, which the SDK also raises with stack resource names. Any
    other exception is unexpected and gets :func:`unexpected_error_text`.
    """
    from idp_common.api_adapter import caller_error_text

    message = str(exc)
    if message in set(caller_facing):
        return message
    return caller_error_text(exc, operation=operation, context=REQUEST_CONTEXT.get())


class IDPTool(ABC):
    """Base class for IDP MCP tools.

    ``execute`` receives the verified caller (``idp_common.mcp_access.Caller``) as
    ``caller`` alongside the tool's own arguments. The handler refuses a call with
    no verified caller before any tool runs.
    """

    @abstractmethod
    def execute(self, caller: Any = None, **kwargs) -> Dict[str, Any]:
        """Execute tool logic"""
        pass


def tracking_table_resource() -> Any:
    """The stack's tracking table, for the document checks the tools share."""
    import boto3

    return boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION")).Table(
        os.environ["TRACKING_TABLE_NAME"]
    )


class TrackingRows:
    """Each document's tracking row, read once for one request and shared by the
    checks that need it.

    The configuration-scope check reads a row's profile and the Test Studio rule
    reads its run markers, so a tool applying both would otherwise read each row
    twice. One projected read per key serves both: :meth:`config_version_of` gives
    the profile in ``document_scope``'s three-way form, and :meth:`row` the row
    itself (``None`` when there is none) for ``hides_test_run_document``'s
    ``item``. Nothing is read until a check asks, so a caller neither check applies
    to causes no read. ``table`` is the table, for the run-record lookups the Test
    Studio rule makes for a row that names a run.
    """

    def __init__(self, tracking_table: Optional[Any] = None):
        self.table = (
            tracking_table if tracking_table is not None else tracking_table_resource()
        )
        self._rows: Dict[str, Any] = {}

    def row(self, key: str) -> Any:
        from idp_common import testrun_documents
        from idp_common.document_scope import (
            CONFIG_VERSION_ATTRIBUTES,
            DOCUMENT_PK_PREFIX,
            DOCUMENT_SK,
        )

        if key not in self._rows:
            attributes = (
                *CONFIG_VERSION_ATTRIBUTES,
                *testrun_documents.MARKER_ATTRIBUTES,
            )
            names = {f"#a{i}": name for i, name in enumerate(attributes)}
            self._rows[key] = self.table.get_item(
                Key={"PK": f"{DOCUMENT_PK_PREFIX}{key}", "SK": DOCUMENT_SK},
                ProjectionExpression="PK, " + ", ".join(names),
                ExpressionAttributeNames=names,
            ).get("Item")
        return self._rows[key]

    def config_version_of(self, key: str) -> Any:
        from idp_common.document_scope import config_version_of_item

        return config_version_of_item(self.row(key))


def tracking_rows(tracking_table: Optional[Any] = None) -> TrackingRows:
    """A :class:`TrackingRows` for one request."""
    return TrackingRows(tracking_table)


def config_version_lookup(
    tracking_table: Optional[Any] = None,
) -> Callable[[str], Any]:
    """``key -> profile`` from the tracking table, in ``document_scope``'s
    three-way form (a name, ``None`` for no profile, ``ABSENT`` for no row).

    Memoized for one request: a batch can name a document more than once."""
    from idp_common.document_scope import tracked_config_version

    if tracking_table is None:
        tracking_table = tracking_table_resource()
    memo: Dict[str, Any] = {}

    def lookup(key: str) -> Any:
        if key not in memo:
            memo[key] = tracked_config_version(tracking_table, key)
        return memo[key]

    return lookup


def document_id_from_ref(document_id: str) -> str:
    """A document reference (object key, or ``s3://bucket/<key>[/]``) as its key.

    The same rule the SDK applies before it reads a document, so the key checked
    against the caller's scope is the key whose results are returned. A plain split,
    never ``urlparse``, which reads ``#`` in a key as a fragment.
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
