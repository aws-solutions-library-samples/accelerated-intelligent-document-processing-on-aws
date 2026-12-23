# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Record the contract's response in the shape these suites were written against.

The suites below predate ``idp_common.cfn.custom_resource`` and read what the handler
sent as a ``cfnresponse.send(event, context, status, data, physicalResourceId=...,
reason=...)`` call on a ``MagicMock``. :func:`capture` routes the contract's one
response to that mock in the same shape, and gives the contract a stack status,
``DELETE_IN_PROGRESS`` by default, because a Delete in these suites is a stack
delete.
"""

from __future__ import annotations

from typing import Any, Optional

from idp_common.cfn import custom_resource as cr


def capture(
    monkeypatch: Any, send: Any, status: Optional[str] = "DELETE_IN_PROGRESS"
) -> Any:
    def _send(event: Any, response: cr.Response, context: Any = None) -> None:
        send(
            event,
            context,
            response.status,
            response.data,
            physicalResourceId=response.physical_id,
            reason=response.reason,
        )

    monkeypatch.setattr(cr, "send", _send)
    monkeypatch.setattr(cr, "stack_status", lambda _event: status)
    return send
