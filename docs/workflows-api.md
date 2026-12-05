---
title: "Workflow API"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Workflow API

The Workflow API is how people, the web UI, extensions and customer systems define
workflows, start cases and read them. This page is the contract. It lists every operation,
its request and response, who may call it, and the two routes it is reached by. Each
operation is marked with the milestone in which it is implemented. An operation marked
**planned** is specified here so that callers can be built against it, but it is not
deployed yet, and calling it returns `UnknownOperation`.

Workflows are off unless the stack is deployed with `EnableWorkflows=true`. With the
parameter at its default (`false`) none of the resources on this page exist.

The design, and the reasons for it, are in [Workflows design](workflows-design.md).

## Routes

Every operation is the same request on two routes. They differ only in how the caller is
authenticated and which caller roles are admitted.

| Route | Caller | Authentication | Status |
|---|---|---|---|
| `POST {ApiEndpoint}/op/{operation}` | A signed-in person: the web UI, or a feature UI through `IdpFeatureHost.generateClient` | Cognito user pool JWT (the host API's existing authorizer) | S2 |
| `POST {WorkflowsIamApiUrl}/op/{operation}` | A service: an extension's backend, a customer system | AWS Signature Version 4 (`execute-api`), on a separate REST API with `AWS_IAM` authorization | S2; admits no caller until service-role registration ships |

The request body is the host API's existing shape on both routes:

```json
{"arguments": {"input": { … }}}
```

`input` is a JSON object. The Cognito route also accepts it as a JSON-encoded string,
which is how GraphQL-style clients send an `AWSJSON` variable. A successful response is
HTTP 200 with the operation's result object as the body. A failure uses the host API's
error body: an HTTP status, and `{"errors": [{"errorType": "…", "message": "…"}]}`.

### Who the caller is

On the Cognito route the caller is the signed-in person and their Cognito groups. The
host's default-deny group check applies before the operation runs. In this release a
person's access is by group only: workflows and cases are not narrowed by the
configuration-version scope (`allowedConfigVersions`) that limits document operations,
and scoping by workflow is deferred. A Viewer does not see test cases.

On the IAM route the caller is the IAM principal that signed the request. API Gateway
reports it as `requestContext.identity.userArn`; for an assumed role this is the
`assumed-role` session ARN, which is matched by its role. A principal is admitted to an
operation only when its role is registered with a **service role**:

| Service role | Granted operations | Typical principal |
|---|---|---|
| `designer` | `putWorkflowDraft`, `putRuleSetDraft`, `validateDraft`, `evaluateDecision`, the workflow and policy reads, the calibration operations | The Policy Workflow Designer extension's backend role |
| `policy-librarian` | `putPolicy`, `getPolicy`, `listPolicies`, `getAccumulators` | An extension's policy library |
| `case-starter` | `startCase`, and `getCase` and `getCaseState` for the cases it started | A customer system that submits claims |
| `verdict-confirmer` | `confirmCaseVerdict`, `reverseCaseVerdict`, `getCase` | The customer's claim system of record |

No service role grants `approveRevision`, `retireRevision`, the task operations or
`approveFeatureServiceRoles`: only a signed-in person can approve, answer or register.
A service cannot start a test case either.

A role is registered with service roles in one of two ways. Neither is an IAM policy, a
role name pattern or a tag, because anyone who can create or tag a role could then grant
themselves a service role:

* **An extension declares them.** Its manifest lists `workflowServiceRoles`, and its
  `registerFeature` call passes `workflowServicePrincipals`, a map from role ARN to the
  service roles that role needs. The host accepts a role only when it is a resource of
  the registering stack, and only roles the extension declared. The registration takes
  effect when an Admin approves it with `approveFeatureServiceRoles`; an install from the
  catalog is checked against the catalog entry. `unregisterFeature` removes it.
* **An Admin registers a principal directly**, for a caller that is not an extension,
  such as a customer system.

Registration ships in a later slice. Until then no role has a service role, and the IAM
route refuses every caller.

To call the IAM route, a principal needs both of the following:

* `execute-api:Invoke` on `arn:${Partition}:execute-api:${Region}:${Account}:${WorkflowsIamApiId}/*/POST/op/*`,
  granted by its own identity policy. The API's resource policy admits only principals of
  the stack's own account;
* a registered service role for the operation.

An IAM policy alone is not enough. A principal that is allowed by IAM but has no
registered service role is refused with `Unauthorized`.

### Exports

The workflows stack publishes these values through the feature platform's host exports
(`feature-platform/main-stack-extensions`). They are named `${MainStackName}-<Name>` and
exist only when workflows are enabled:

| Export | Value | Status |
|---|---|---|
| `WorkflowsIamApiUrl` | Base URL of the IAM route | Planned (S2c) |
| `WorkflowsIamApiId` | REST API id, for the `execute-api:Invoke` grant | Planned (S2c) |
| `WorkflowsTableName`, `CasesTableName` | The definition and case tables, for read-only use | Planned (S2c) |
| `DmnEngineFunctionArn` | The KIE DMN engine Lambda | Planned (S2c) |

Until the exports exist, the same values are outputs of the workflows nested stack and,
for the engine, of the main stack (`DmnEngineFunctionArn`).

## Common shapes

These shapes are defined in [Workflows design](workflows-design.md). In summary:

* A **definition** is an `idp-workflow/1` document. Its JSON Schema is
  `lib/idp_common_pkg/idp_common/workflows/schemas/idp-workflow-1.schema.json`.
* A **rule set** is an `idp-ruleset/1` document. Its schema is `idp-ruleset-1.schema.json`
  beside the first.
* A **revision** is `{"workflowId" | "ruleSetId", "revision": <n>, "status":
  "draft" | "approved" | "retired", "source": "manual" | "designer" | "import", "author",
  "approver", "approvedAt", "parentRevision", "stateMachineArn", "definition" |
  "ruleSet"}`.
* A **case** is `{"caseId", "workflow": {"id", "revision"}, "ruleSet": {"id",
  "revision"}, "status": "running" | "waiting" | "closed" | "failed", "identifiers": {…},
  "startedAt", "closedAt", "verdict"}`.
* **Amounts** are decimal strings (`"486.00"`) in every request and response. They are
  never JSON numbers, so no client can turn one into a binary float.

## Operations

| Operation | Purpose | Cognito groups | Service roles | Status |
|---|---|---|---|---|
| `listWorkflows` | Workflows with their live revision and draft | Admin, Author, Viewer | `designer` | S2 |
| `getWorkflow` | One workflow's metadata and revision list | Admin, Author, Viewer | `designer` | S2 |
| `getWorkflowRevision` | One revision of a workflow or rule set | Admin, Author, Viewer | `designer` | S2 |
| `putWorkflowDraft` | Create or replace the draft of a workflow | Admin, Author | `designer` | S2 |
| `putRuleSetDraft` | Create or replace the draft of a rule set | Admin, Author | `designer` | S2 |
| `validateDraft` | Validate a draft without storing it | Admin, Author | `designer` | S2 |
| `approveRevision` | Approve a draft: compile, create its state machine, make it live | Admin, workflow owner | none | Planned (S3) |
| `retireRevision` | Stop new cases on a revision | Admin | none | Planned (S3) |
| `startCase` | Start a case | Admin, Author | `case-starter` | S2 |
| `getCase` | A case's summary | Admin, Author, Viewer | `case-starter`, `verdict-confirmer` | S2 |
| `getCaseState` | A case's state at an event, by replay | Admin, Author, Viewer | `case-starter` | S2 |
| `listCases` | Cases of a workflow, newest first | Admin, Author, Viewer | none | S2 |
| `searchCases` | Cases by identifier | Admin, Author, Viewer | none | S2 |
| `confirmCaseVerdict` | Confirm a provisional verdict's accumulator deltas | Admin | `verdict-confirmer` | Planned (S2) |
| `reverseCaseVerdict` | Reverse them | Admin | `verdict-confirmer` | Planned (S2) |
| `evaluateDecision` | Evaluate DMN models against a context (the editor's live evaluator) | Admin, Author | `designer` | S2 |
| `getPolicy`, `listPolicies`, `getAccumulators` | Policy records and running totals (the accelerator provider) | Admin, Author, Viewer | `designer`, `policy-librarian` | Planned (S2b) |
| `putPolicy` | Store a policy record a person confirmed | Admin, Author | `policy-librarian` | Planned (S2b) |
| `listTasks`, `getTask` | Case-level review tasks | Admin, Author, Reviewer | none | Planned (M2) |
| `claimTask`, `releaseTask`, `answerTask` | Work a task | Admin, Reviewer | none | Planned (M2) |
| `startCalibrationRun`, `getCalibrationRun`, `listCalibrationRuns`, `listCalibrationCases` | Calibration sets and runs against a revision | Admin, Author | `designer` | Planned (M3) |
| `approveFeatureServiceRoles` | Approve an extension's service-role registration | Admin | none | Planned (S2c) |
| `importBpmn`, `exportBpmn`, `exportDmn` | Not API operations: the UI converts files and stores JSON through the operations above | — | — | Planned (M5) |

### `startCase`

```json
{"input": {
  "workflowId": "pet-reimbursement",
  "revision": 3,
  "inputs": {"policy_number": "HPM-1001", "claim_packet": "s3://…/claim.pdf"},
  "identifiers": {"claim_number": "CLM-2026-0001", "policy_number": "HPM-1001"},
  "idempotencyKey": "customer-system:CLM-2026-0001"
}}
```

* `revision` is optional and defaults to the live (approved) revision. A draft revision
  can be started only with the `test` flag, which calibration uses.
* `inputs` is validated against the definition's `input.schema`.
* `identifiers` are indexed for correlation and `searchCases`. Their values never appear
  in logs or metrics.
* `idempotencyKey` is optional. A repeated key returns the existing case instead of
  starting a second one.

Response:

```json
{"caseId": "c-01JF…", "workflow": {"id": "pet-reimbursement", "revision": 3},
 "ruleSet": {"id": "hpm-complete", "revision": 2}, "status": "running",
 "created": true}
```

The rule set is resolved at start, from the policy the inputs name (policy → policy form →
rule set). The case pins both revisions for its whole life.

### `getCase`

Request `{"input": {"caseId": "c-01JF…"}}`. The response is a case with its `verdict` once
the case has closed, plus `pendingSteps` (`[{"stepId", "kind", "since", "expiresAt"}]`)
while it is waiting.

### `getCaseState`

Request `{"input": {"caseId": "c-01JF…", "atSeq": 31}}`. `atSeq` is optional and defaults
to the latest event. The response is the case context folded from events 1 to `atSeq`:

```json
{"caseId": "c-01JF…", "atSeq": 31,
 "context": {"inputs": {…}, "policy": {…}, "facts": {…}, "decisions": {…},
             "answers": {…}, "accumulators": {…}, "documents": [ … ]},
 "events": [{"seq": 31, "type": "decision_evaluated", "stepId": "assess", "at": "…",
             "actor": "system", "inputsUsed": {…}, "output": {…}}]}
```

`events` holds the events up to `atSeq`, in sequence order. Replay reads only the case
store, never Step Functions execution history, so it works for the whole retention period.

### `confirmCaseVerdict`, `reverseCaseVerdict`

Request `{"input": {"caseId": "c-01JF…", "reason": "paid in claim system"}}`.
`confirmCaseVerdict` makes the verdict's accumulator deltas final. `reverseCaseVerdict`
removes them. Both are idempotent per case. The response is the updated case.

### `evaluateDecision`

```json
{"input": {"models": {"claim-assessment": "<definitions …>"},
           "decisions": ["Payable amount"],
           "context": {"Billed amount": "640.00", "Deductible remaining": "100.00",
                       "Reimbursement rate": "90", "Limit remaining": "15000.00"}}}
```

Context values that are decimal strings are converted to FEEL numbers when the input is
typed `number`.

Response:

```json
{"decisions": [{"name": "Payable amount", "status": "SUCCEEDED", "result": "486"}],
 "trace": [{"kind": "decision", "name": "After deductible",
            "inputs": {"Billed amount": "640", "Deductible applied": "100"}, "result": "540"},
           {"kind": "decision_table", "node": "Coverage", "matchedRules": ["coverage-dental-illness"]}],
 "messages": []}
```

A model that names code (a Java or PMML function, a FEEL external function, a foreign
import or a DTD) is refused with `errorType: "ModelRefused"` and the findings.

### Drafts and approval (S3)

`putWorkflowDraft` takes
`{"input": {"definition": { idp-workflow/1 }, "source": "designer", "report": {…}}}`, and
`putRuleSetDraft` takes `{"input": {"ruleSet": { idp-ruleset/1 }, "report": {…}}}`.
`report` is free-form: the designer attaches its validation report and clause map there.
Each operation validates, stores a new draft revision and returns
`{"workflowId" | "ruleSetId", "revision", "status": "draft", "problems": []}`. A draft with
problems is still stored; it cannot be approved until it has none.

`validateDraft` takes the same input and returns `{"problems": ["…"]}` without storing
anything.

`approveRevision` takes `{"input": {"workflowId" | "ruleSetId", "revision": <n>}}`. It runs
the apply described in the design: compile, create the state machine, then the
configuration the revision declares. It returns the approved revision. Only a signed-in
person can call it.

## Errors

| `errorType` | HTTP | Meaning |
|---|---|---|
| `Unauthorized` | 403 | The caller's groups or service roles do not admit the operation |
| `BadRequest` | 400 | `input` does not match the operation's shape, or the definition fails validation |
| `ResourceNotFound` | 404 | The workflow, revision or case does not exist, or is outside the caller's scope |
| `Conflict` | 409 | A concurrent change, such as approving a revision that is no longer the draft |
| `ModelRefused` | 400 | A DMN model names code; the findings say where |
| `UnknownOperation` | 404 | The operation is declared in the contract but its slice is not deployed on this stack; returned only to a caller whose groups or service roles admit it |
| `NotFound` | 404 | Cognito route only: workflows are not enabled on this stack (`EnableWorkflows=false`) |

A caller whose groups do not admit an operation gets `Unauthorized` whether or not the
operation is deployed, so the error type cannot be used to learn which operations a
stack has.
