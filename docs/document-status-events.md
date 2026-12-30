---
title: "Document Status Events"
description: "The EventBridge event published after a document's final status is written"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Document Status Events

After the workflow tracker writes a document's final status to the tracking table,
it publishes one **IDP Document Status Change** event to the account's `default`
EventBridge event bus. Subscribe to this event when an integration has to act on a
finished document, for example to send a result downstream or call the solution's
API about it.

The event shape described here is a supported contract: fields are added to it
without notice, but no field is removed, renamed or given another meaning without
a new `schema_version` and a CHANGELOG entry.

## Why this event and not the Step Functions one

Each document's workflow ends with a Step Functions "Execution Status Change"
event. The workflow tracker consumes that same event to write the document's final
status (`ObjectStatus`) and its sections to the tracking table, so any other
listener on it runs at the same time as the tracker. A listener that reads the
tracking record, or calls the API that reads it, can find the document still in
progress, because the tracker has not written it yet.

The IDP Document Status Change event is published only after that write has
succeeded, so a consumer that reacts to it reads the final record. It also carries
the execution's error and cause, so a consumer does not need to call
`DescribeExecution` to learn why a document failed.

## The event

| Field | Value |
|---|---|
| `source` | `idp.workflow-tracker` |
| `detail-type` | `IDP Document Status Change` |
| `resources` | The Step Functions execution ARN, when the tracker has one |

The `detail` object always holds every key below; a value that does not apply is
`null`.

| Key | Type | Meaning |
|---|---|---|
| `schema_version` | string | `"1"`. Raised only for a change a consumer must handle. |
| `document_id` | string | The document's object key in the input bucket, which is its ID in the tracking table and the API. |
| `status` | string | The status the tracker wrote: `COMPLETED`, `FAILED`, `ABORTED`, `REJECTED` (after a review rejection) or `HITL_IN_PROGRESS` (the document is held for review; a second event follows when the review is finalized). |
| `execution_arn` | string or null | The Step Functions execution that ended. |
| `workflow_status` | string | The execution's status: `SUCCEEDED`, `FAILED`, `TIMED_OUT` or `ABORTED`. |
| `error` | string or null | The execution's error name, for an execution that did not succeed. |
| `cause` | string or null | The execution's cause, cut to its first 8,192 characters. |
| `stack_name` | string | The stack that processed the document, which tells its events apart from another stack's on the same bus. |

```json
{
  "source": "idp.workflow-tracker",
  "detail-type": "IDP Document Status Change",
  "resources": ["arn:aws:states:us-east-1:123456789012:execution:..."],
  "detail": {
    "schema_version": "1",
    "document_id": "invoices/acme-0042.pdf",
    "status": "COMPLETED",
    "execution_arn": "arn:aws:states:us-east-1:123456789012:execution:...",
    "workflow_status": "SUCCEEDED",
    "error": null,
    "cause": null,
    "stack_name": "IDP"
  }
}
```

An event is published only after the tracker's status write succeeds, and after it has saved the document's reporting data, so no write
means no event. Four cases follow from that. A tracking write that fails publishes
nothing (the tracker's invocation fails and is retried). A document that a
preprocessing hook replaced with a redacted copy (`REDACTED_SUPERSEDED`) is deleted
rather than written, and the redacted copy publishes its own event when it
finishes. A redelivered terminal event for a review that has since moved on writes
nothing, so it publishes nothing. A run that a routing rule ended to
[run the document again](./review-routing.md#running-a-document-again-under-another-profile)
leaves it `QUEUED`, which is not a final status, so that run publishes nothing and
the run that follows publishes its own event. When that run isn't queued after all,
the tracker publishes the status the document ended in, `FAILED` or `ABORTED`, with
`workflow_status` `SUCCEEDED`, because the execution itself succeeded.

Every rule on the account's default bus can match these events, so treat them as
readable by any principal in the account that can create a rule. The `cause` of a
failed execution can quote internal failure detail, such as an exception message.

## Subscribing

An EventBridge rule on the default bus with this pattern matches one stack's
documents:

```json
{
  "source": ["idp.workflow-tracker"],
  "detail-type": ["IDP Document Status Change"],
  "detail": { "stack_name": ["IDP"] }
}
```

Add `"status": ["COMPLETED"]` to the `detail` block to receive only completed
documents.

## Delivery

The event is published at most once per tracker run, and the tracker does not fail
when it cannot publish it, because retrying the whole tracker would repeat writes
that are not all safe to repeat. A failed `PutEvents` call, or one that reports
the entry as failed, is attempted up to three times in all (two retries), and never with less than
twelve seconds of the tracker's invocation left. When no attempt succeeds, including when
the reserve stops it before the first, the tracker logs an error naming the document and adds 1 to the
`DocumentStatusEventPublishFailed` metric in the stack's metric namespace (the
stack name). The tracking record is written either way, so a consumer that must
not miss a document should reconcile against the tracking record or the API, and
an alarm on that metric shows when a completion was not announced.

EventBridge itself delivers an event to a rule's target at least once, so a
consumer should treat a repeated event for the same `execution_arn` and `status`
as the same news.

In a VPC deployment with no egress route, the tracker reaches EventBridge through
the `events` interface endpoint (`CreateEventsEndpoint`, on by default); without
it, every publish fails and is counted in the metric.

## Permissions

The workflow tracker's role is allowed `events:PutEvents` on the `default` bus
only, for events whose source is `idp.workflow-tracker`. The Terraform module
generated from the template carries the same grant.
