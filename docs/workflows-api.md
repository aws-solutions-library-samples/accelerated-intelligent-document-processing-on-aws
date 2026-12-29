---
title: "Workflow API"
description: "The Workflow API contract: every operation, its request and response, who may call it, and how it is reached"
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
| `POST {ApiEndpoint}/op/{operation}` | A signed-in person: the web UI, or a feature UI through `IdpFeatureHost.generateClient` | Cognito user pool ID token, in the `Authorization` header: validated by the host API's existing authorizer, and again by the Workflow API function | S2 |
| `POST {WorkflowsIamApiUrl}/op/{operation}` | A service: an extension's backend, a customer system | AWS Signature Version 4 (`execute-api`), on a separate REST API with `AWS_IAM` authorization | S2; registration S2c |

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
host's default-deny group check applies before the operation runs. The host dispatcher
then invokes the Workflow API function with the person's Cognito ID token, the one the
host API's authorizer validated, in `identity.idToken`. The function verifies that
token itself, against the host user pool's key set, its issuer, the web UI's app client
as audience, `token_use` of `id` and expiry, and takes the person's `sub`, email and
groups from the verified token alone; the `identity.claims` in the event are not read.
An invocation with no token, or with a token that fails any of those checks, is
refused with `Unauthorized`. In this release a
person's access is by group only: workflows and cases are not narrowed by the
configuration-version scope (`allowedConfigVersions`) that limits document operations,
and scoping by workflow is deferred. Only Admin and Author see test cases, and only when they ask for them.

On the IAM route the caller is the IAM principal that signed the request. API Gateway
reports it as `requestContext.identity.userArn`; for an assumed role this is the
`assumed-role` session ARN, which is matched by its role. The function takes an event of
that shape as the IAM route's only when its `requestContext.apiId` is the id of the
stack's own IAM-route REST API, which the stack passes to the function; any other event
of that shape, or every one when no id is configured, is refused with `Unauthorized`, as
an invocation with no identity is.

⚠️ That check is not authentication. Lambda does not tell a function who invoked it, and
API Gateway's event carries no signature, so the IAM route trusts the event it is given.
The API id is not a secret: it is the host name in `WorkflowsIamApiUrl` and the
`WorkflowsIamApiId` export. So a principal that may invoke the Workflow API function
directly (`lambda:InvokeFunction` on `<StackName>-workflows-api-img`, which the host
dispatcher's role holds in order to serve the Cognito route) can send the IAM route's
event in the name of any registered service role's ARN. Treat a grant of direct invoke
on that function as a grant of everything the registered service roles may call. The
Cognito route does not have this property, because the function verifies the ID token
itself.

A principal is admitted to an operation only when its role is registered with a
**service role**:

| Service role | Granted operations | Typical principal |
|---|---|---|
| `designer` | `putWorkflowDraft`, `putRuleSetDraft`, `validateDraft`, `compileRevision`, `evaluateDecision`, the workflow, rule-set and policy reads, the calibration operations | The Policy Workflow Designer extension's backend role |
| `policy-librarian` | `putPolicy`, `getPolicy`, `listPolicies`, `getAccumulators` | An extension's policy library |
| `case-starter` | `startCase`, and `getCase` and `getCaseState` for the cases it started | A customer system that submits claims |
| `verdict-confirmer` | `confirmCaseVerdict`, `getCase` | The customer's claim system of record |

No service role grants `activateRevision`, `approveRevision`, `retireRevision`,
`reverseCaseVerdict`, the task operations, `approveFeatureServiceRoles` or the Admin
principal operations below: only a signed-in person can activate, reverse, answer or
register.
A service cannot start a test case either.

A role is registered with service roles in one of two ways, and the IAM route admits the
union of both. Neither is an IAM policy, a role name pattern or a tag, because anyone who
can create or tag a role could then grant themselves a service role.

**An extension registers the roles of its own stack (S2c).** Its manifest lists the service
roles it may use as `workflowServiceRoles`, and `idp-cli publish` copies that list into
the extension's catalog entry. At install, the extension's `registerFeature` call passes
`workflowServicePrincipals`, a map from IAM role ARN to the service roles that role needs:

```json
"workflowServicePrincipals": {
  "arn:aws:iam::111122223333:role/designer-backend": ["designer", "policy-librarian"]
}
```

The host validates the whole map, and any failure rejects the whole registration with a
message naming the reason. Nothing is dropped:

* each key is a plain IAM role ARN, `arn:<partition>:iam::<account>:role/<path/>name`, in
  the host's own account. A wildcard, an assumed-role session ARN or a user ARN is refused;
* each value is a non-empty list of distinct service roles from the table above;
* each role is an `AWS::IAM::Role` resource of the registering stack, checked with
  `cloudformation:ListStackResources` on the `stackId` the registration names. A role in a
  nested stack of the extension's stack is not found, so declare the calling roles in the
  extension's top-level template. An extension installed as a Terraform module has no
  stack: on a host deployed with Terraform each role must instead have the name the
  extension's own module generates for a role of its top-level template, under the
  default name of the extension's install, and a host deployed with CloudFormation
  rejects such a registration
  (see [Terraform hosts](feature-platform-developer-guide.md#terraform-hosts---terraform));
* the service roles requested are within the extension's catalog entry's
  `workflowServiceRoles`.

The registration is stored on the extension's `InstalledFeatures` row as
`workflowServicePrincipals` (the map), `workflowServiceRolesStatus` and, once approved,
`workflowServiceRolesApprovedBy` and `workflowServiceRolesApprovedAt`. Its status is:

| `workflowServiceRolesStatus` | When | Effect |
|---|---|---|
| `approved` | The catalog entry lists `workflowServiceRoles` and the request is within it. The approver is recorded as `{"kind": "catalog", "id": "<featureId>"}` | The roles hold their service roles |
| `pending` | There is no catalog entry for the extension, or the entry has no `workflowServiceRoles`: an extension installed from source | None, until an Admin calls `approveFeatureServiceRoles` |

A re-registration whose map is identical to, or narrower than, the stored one keeps its
status and approval. One that adds a role ARN or a service role goes back to `pending`,
unless the catalog entry declares the addition. `unregisterFeature` deletes the extension's
row, and its registration with it.

**An Admin registers a principal directly (S2c)**, for a caller that is not an extension,
such as a customer system, with `putServicePrincipal`. The registration is an item in the
workflows table keyed by the role, and takes effect when it is written.

| Operation | Request `input` | Response |
|---|---|---|
| `approveFeatureServiceRoles` | `{"featureId"}` | `{"featureId", "status": "approved", "approvedBy", "approvedAt", "principals": [...]}`. `Conflict` when the feature has no pending registration |
| `putServicePrincipal` | `{"roleArn", "roles": [...]}`. `roleArn` is a plain role ARN in the stack's account | The stored principal: `{"kind": "principal", "roleArn", "roleKey", "roles", "status": "approved", "registeredBy", "registeredAt"}`. It replaces an earlier registration of the same role |
| `deleteServicePrincipal` | `{"roleArn"}` | `{"roleArn", "roleKey", "deleted": true \| false}` |
| `listServicePrincipals` | `{}` | `{"items": [...]}`: one entry per role of each extension registration (`"kind": "feature"`, with `featureId` and its `status`), then the Admin-registered principals (`"kind": "principal"`) |

All four are Admin-only and only a signed-in person can call them: no service role admits
them. A role is matched by its account and name (`roleKey`, `<partition>:<account>:<name>`),
which is how an assumed-role session ARN is matched to its role.

**Changes reach the IAM route within 60 seconds.** The Workflow API function reads the
registrations at most 60 seconds before it uses them, per execution environment, so an
approval, a deletion or an uninstall admits or refuses a role within that bound. A
registration that cannot be read admits nothing: any read error gives the caller no
service roles, and the failure is not cached. With the feature platform off
(`EnableFeaturePlatform=false`) only Admin-registered principals hold service roles.

To call the IAM route, a principal needs both of the following:

* `execute-api:Invoke` on `arn:${Partition}:execute-api:${Region}:${Account}:${WorkflowsIamApiId}/*/POST/op/*`,
  granted by its own identity policy. The API's resource policy admits only principals of
  the stack's own account;
* a registered service role for the operation.

An IAM policy alone is not enough. A principal that is allowed by IAM but has no
registered service role is refused with `Unauthorized`.

The IAM route is a Regional API Gateway endpoint in every configuration, including
`ApiGatewayVisibility=PRIVATE`. That parameter makes the web UI's REST API private and
does not apply to the IAM route. The route admits only SigV4-signed requests from
principals of the stack's own account, and the function then admits only principals
registered with a service role. A deployment that needs the IAM route reachable only from
a VPC restricts its callers with IAM, for example with an `aws:SourceVpce` condition on
the `execute-api:Invoke` statement in each calling role's identity policy.

### Exports

The workflows nested stack publishes these values as host exports, in the namespace the
feature platform's exports use: they are named `${MainStackName}-<Name>`. They exist
exactly when workflows are enabled, whether or not the feature platform is, because the
workflows stack produces them itself. (The feature platform's stack cannot: the workflows
stack deploys after the host API stack, which reads the feature platform stack's outputs,
so the platform stack depending on the workflows stack would be a cycle.)

| Export | Value | Status |
|---|---|---|
| `WorkflowsApiUrl` | Base URL of the host REST API, for the Cognito route: `POST {url}/op/{operation}` | M2b |
| `WorkflowsIamApiUrl` | Base URL of the IAM route | S2c |
| `WorkflowsIamApiId` | REST API id, for the `execute-api:Invoke` grant | S2c |
| `WorkflowsTableName`, `CasesTableName`, `PoliciesTableName` | The definition, case and policy tables, for read-only use | S2c |
| `DmnEngineFunctionArn` | The KIE DMN engine's `live` alias | S2c |

The main stack also reports the engine as its `DmnEngineFunctionArn` output, which is not
an export.

## Common shapes

These shapes are defined in [Workflows design](workflows-design.md). In summary:

* A **definition** is an `idp-workflow/1` document. Its JSON Schema is
  `lib/idp_common_pkg/idp_common/workflows/schemas/idp-workflow-1.schema.json`.
* A **rule set** is an `idp-ruleset/1` document. Its schema is `idp-ruleset-1.schema.json`
  beside the first. Its `terms` are its parameters (see
  [Parameters](workflows-design.md#parameters)).
* A **revision** is `{"workflowId" | "ruleSetId", "revision": <n>, "status":
  "draft" | "approved" | "retired", "source": "manual" | "designer" | "import", "author",
  "approver", "approvedAt", "parentRevision", "stateMachineArn", "approvedBindings",
  "compiled", "activated", "definition" | "ruleSet"}`. `approvedBindings` is `{}` except
  on an approved workflow revision that binds action targets, and `compiled` and
  `activated` are null until the revision is compiled and activated (see
  [`compileRevision`](#compilerevision) and [`activateRevision`](#activaterevision)).
* A **case** is `{"caseId", "workflow": {"id", "revision"}, "ruleSet": {"id",
  "revision"}, "status": "running" | "waiting" | "closed" | "failed", "identifiers": {…},
  "startedAt", "closedAt", "verdict"}`. Once the case is closed, `verdict` is its
  summary, `{"verdict", "label", "amount", "missing"}`. `missing` lists what the case
  still needs as `[{"item", "required_by"}]`, and is empty when nothing is.
* **Amounts** are decimal strings (`"486.00"`) in every request and response. They are
  never JSON numbers, so no client can turn one into a binary float.

## Operations

| Operation | Purpose | Cognito groups | Service roles | Status |
|---|---|---|---|---|
| `listWorkflows` | Workflows with their live revision and draft | Admin, Author, Viewer | `designer` | S2 |
| `getWorkflow` | One workflow's metadata and revision list | Admin, Author, Viewer | `designer` | S2 |
| `getWorkflowRevision` | One revision of a workflow or rule set | Admin, Author, Viewer | `designer` | S2 |
| `listRuleSets` | Rule sets with their policy form, live revision and draft | Admin, Author, Viewer | `designer` | S2c |
| `getRuleSet` | One rule set's metadata, policy form and revision list | Admin, Author, Viewer | `designer` | S2c |
| `putWorkflowDraft` | Create or replace the draft of a workflow | Admin, Author | `designer` | S2 |
| `putRuleSetDraft` | Create or replace the draft of a rule set | Admin, Author | `designer` | S2 |
| `validateDraft` | Validate a draft without storing it | Admin, Author | `designer` | S2 |
| `compileRevision` | Check that a draft can run, compile its rules and build its state machine; record the result | Admin, Author | `designer` | S3 |
| `activateRevision` | Make a compiled draft the live revision, with its triggers and bindings | Admin | none | S3 |
| `approveRevision` | Deprecated: `compileRevision` when needed, then `activateRevision` | Admin | none | S3 |
| `retireRevision` | Stop new cases on a revision | Admin | none | S3 |
| `startCase` | Start a case, and its execution when the revision is approved | Admin, Author | `case-starter` | S2; executes from S3 |
| `getCase` | A case's summary | Admin, Author, Viewer | `case-starter`, `verdict-confirmer` | S2 |
| `getCaseState` | A case's state at an event, by replay | Admin, Author, Viewer | `case-starter` | S2 |
| `listCases` | Cases of one workflow, or of every workflow, newest first | Admin, Author, Viewer | none | S2; every workflow S2c |
| `searchCases` | Cases by identifier | Admin, Author, Viewer | none | S2 |
| `confirmCaseVerdict` | Record that the system of record accepted a case's verdict; changes no total | Admin | `verdict-confirmer` | S2 |
| `reverseCaseVerdict` | Take a case's accumulator deltas off the running totals, with a reason | Admin | none | S2 |
| `evaluateDecision` | Evaluate DMN models against a context (the editor's live evaluator) | Admin, Author | `designer` | S2 |
| `getPolicy`, `listPolicies`, `getAccumulators` | Policy records and running totals (the accelerator provider) | Admin, Author, Viewer | `designer`, `policy-librarian` | S2b |
| `putPolicy` | Store a policy record a person confirmed | Admin, Author | `policy-librarian` | S2b |
| `listTasks`, `getTask` | Task items kept in the case table, which no step writes | Admin, Author, Reviewer | none | M2a |
| `claimTask`, `releaseTask`, `answerTask` | Work a task kept in the case table | Admin, Reviewer | none | M2a |
| `listCalibrationCases`, `putCalibrationCase`, `updateCalibrationCase`, `deleteCalibrationCase` | A workflow's or rule set's calibration set | Admin, Author | `designer` | M3 |
| `listCalibrationSetVersions`, `diffCalibrationSet` | A calibration set's kept versions, and what changed between two | Admin, Author | `designer` | M3 |
| `startCalibrationRun`, `getCalibrationRun`, `listCalibrationRuns` | Run a revision against its calibration set, and read the results | Admin, Author | `designer` | M3 |
| `approveFeatureServiceRoles` | Approve an extension's pending service-role registration | Admin | none | S2c |
| `putServicePrincipal`, `deleteServicePrincipal` | Register or remove a principal that is not an extension | Admin | none | S2c |
| `listServicePrincipals` | Every service-role registration, with its status | Admin | none | S2c |
| `importBpmn`, `exportBpmn`, `exportDmn` | Not API operations: the UI converts files and stores JSON through the operations above | — | — | Planned (M5) |

### `startCase`

`startCase` starts a case on request, on either route. A case also starts without a
call when a definition declares a trigger: an object uploaded under an `s3` trigger's
prefix in the InputBucket (every such prefix is under `workflow-intake/`), or a message
on the SQS queue an `sqs` trigger names. A trigger starts its case through the same
code as `startCase`, as the system actor `trigger:<workflowId>/<triggerId>`, so the
input schema, the `identifiers` the definition reads from inputs, the idempotency rule
and the execution are the same; see
[Triggers](workflows-design.md#triggers) for the syntax and the wiring. A document
uploaded anywhere else in the InputBucket is processed as an ordinary document and
starts no case. A calibration run starts its own sandboxed cases.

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
  can be started only with the `test` flag, and such a case is recorded but does not
  execute; to execute a draft, run its calibration set (see [Calibration](#calibration)).
* `inputs` is validated against the definition's `input.schema`.
* `identifiers` are indexed for correlation and `searchCases`. Their values never appear
  in logs or metrics.
* `idempotencyKey` is optional. A repeated key returns the existing case instead of
  starting a second one.

Response:

```json
{"caseId": "c-01JF…", "workflow": {"id": "pet-reimbursement", "revision": 3},
 "ruleSet": null, "status": "running",
 "executionArn": "arn:<partition>:states:…:execution:<stack>-wf-pet-reimbursement-r3:c-01JF…",
 "created": true}
```

On an approved revision, `startCase` starts an execution of the revision's state machine,
named after the case id, and returns its ARN. If the execution cannot start, the case is
recorded with an `error` event and returned with `status: "failed"`; no case is left
`running` with nothing running it. A test case on a draft revision is recorded and does
not execute. A test case on an approved revision executes like any other case, including
its accumulator writes.

The case's rule set is bound when the lookup that binds it runs (a policy, or a record
that names a rule set → its rule set, the pinned revision or the rule set's live
revision), and `getCase` shows it from then on.
The case pins its workflow revision and its rule set revision for its whole life.

A case's `status` is `running` while its execution runs, `closed` once it has a verdict
(every path of a state machine ends in one, including the built-in `refer` and
`info_not_found` verdicts), and `failed` when its execution could not start, or failed,
timed out or was aborted without reaching a verdict. It is `waiting` while a
`run_profile` step waits for its document, and `waitingOn` then names the step:
`{"kind": "document", "stepId", "since", "expiresAt"}`, where `expiresAt` is the step's
deadline in epoch seconds. It returns to `running` when no step of the case waits any
more. A run_profile step records `document_submitted` when it sends the document and
`document_result` (`{"key", "status", "class", "facts", "sections"}`) when the document
has been processed; the step's result,
`{"status", "class", "facts", "sections", "documentKey"}`, is described in
[Running a profile on a document](workflows-design.md#running-a-profile-on-a-document).
A case is likewise `waiting` while a `wait_document` step waits for a correlated
document, with `waitingOn` `{"kind": "document", "stepId", "since", "expiresAt",
"waitingFor", "documentClass", "profile", "title"}`, where `waitingFor` names the
identifier the step correlates by (`claim_number`), and `documentClass`, `profile` and
`title` are the step's own (empty when the definition sets none), for a UI to say what
is awaited and which configuration profile to upload it under; the step records `wait_started`, then `wait_resolved` (`{"method":
"identifier" | "extracted", "documentKey", "correlateBy"}`) and `document_result` when a
document carrying that identifier has been processed (under the step's profile, when
it names one), and its result has the run_profile shape. See
[Waiting for a correlated document](workflows-design.md#waiting-for-a-correlated-document).
A case is likewise `waiting` while a human task of it waits for an answer, with
`waitingOn` `{"kind": "human_task", "stepId", "since", "expiresAt"}`, and `running`
again once the task is answered or expires.

### `getCase`

Request `{"input": {"caseId": "c-01JF…"}}`. The response is a case with its `verdict` once
the case has closed, plus `pendingSteps` (`[{"stepId", "kind", "since", "expiresAt",
"dueAt", "taskId", "reviewItem": {"key", "queue"}}]`) while it is waiting. A pending step
is a human task step, and `reviewItem` names the review item it waits on: its key,
`CASE#<caseId>#<stepId>`, is the item's `objectKey` in the review queues.

The case has no top-level `inputs`: the inputs a case started with are the output of its
first event, `case_started`, whatever started it (`startCase` or a trigger). That event's
`actor` says which: a person or service for `startCase`, and
`{"kind": "system", "id": "trigger:<workflowId>/<triggerId>"}` for a trigger.

A policy `lookup` step records `lookup_result` (`{service, found, ruleSet,
parameters}`). `parameters` holds each parameter that applied, as `{<name>: {value,
source, field?, usedDefault?}}`: `field` is the record field a lookup read, and
`usedDefault` is `true` when the record had none (see
[Parameters](workflows-design.md#parameters)). Computed parameters are not in it; the
`decision_evaluated` event records what each decision read and worked out. A `record`
lookup records `lookup_result` as `{service, found, key}`, with `versionId`, the version
of the object it read, when it found one. A record that names a rule set adds `ruleSet`
and `parameters`, as a policy lookup does.

An `action` step records `action_sent` (`{target, kind, messageId, idempotencyKey,
captured, payloadSha256, payloadBytes}`, and `payload` when it is at most 64 KB; a test
case's message is `captured` and has no `messageId`). An `agent` step records
`agent_output` (`{model, inputTokens, outputTokens, output, readsUsed, attempts,
metering}`), or an `error` event with the code `AgentOutputInvalid` when its answer did
not match its schema after a retry. A `decision_evaluated` event whose inputs may have
read an agent step's output carries `agentValuesRead`, the ids of those agent steps.

A decision with `forEach` records one `decision_evaluated` per item, with `item`, the
item's position from 0, and then one for the step, whose `outputs` is the list of the
items' outputs. `getCaseState` folds only the step's event into `decisions.<stepId>`
(see [Decisions over a list](workflows-design.md#decisions-over-a-list)).

Each event carries a one-line `summary` for the case timeline. The summary of the
`case_started` event names the claim and the policy when the case has the identifiers
`claim_number` and `policy_number`: "Claim CLM-2026-0001 received for policy HPM-1001",
"Claim CLM-2026-0001 received" with only the claim, or "Case for policy HPM-1001 started"
with only the policy. Otherwise it is "<workflow name> case started". A summary is shown
only to a caller who may read the case, as its identifiers are, and like them it is never
logged.

### `listCases`

Request `{"input": {"workflowId": "pet-reimbursement", "status": "waiting", "limit": 50,
"nextToken": "…"}}`. Every field is optional. With `workflowId` the response lists that
workflow's cases; without it, the cases of every workflow. Either way they come newest
first, `limit` (1 to 100, default 50) at a time, with a `nextToken` to pass back for the
next page. A `nextToken` is accepted only from the caller and operation it was issued to.
Test cases (`test: true`, which includes every calibration case) are left out unless the
request sets `"includeTest": true` and the caller is in Admin or Author; nobody else is
ever shown one, by any operation, whatever other groups they hold. `identifier` and
`value` together search by identifier instead of paging, narrowed to `workflowId` when it
is given. `searchCases` takes `includeTest` the same way. Test cases are left out after a page is read, so a page can hold fewer than `limit` cases while a `nextToken` says more follow.

The list across workflows reads one index partition that every case is written to. That
suits the volumes of this preview, and it is a known limit: the partition caps the rate at
which cases can be started across the whole stack. Cases started before that index
existed are listed only by their workflow.

### `listRuleSets`, `getRuleSet`

`listRuleSets` takes `{"input": {}}` and returns `{"items": [{"id", "kind": "ruleSet",
"name", "description", "policyForm", "liveRevision", "draftRevision", "updatedAt"}]}`.
`policyForm` is the policy form the rule set's latest draft names. `getRuleSet` takes
`{"input": {"ruleSetId"}}` and returns the same fields plus `revisions` (`[{"revision",
"status", "source", "updatedAt"}]`). A revision's body is read with `getWorkflowRevision`
and `ruleSetId`.

### `getAccumulators`

Request:

```json
{"input": {"policyNumber": "HPM-1001", "on": "2026-03-01",
           "names": ["deductible_used", "limit_used"]}}
```

All three fields are required. `on` is a date, `YYYY-MM-DD`, and selects the policy year
that contains it. `names` lists up to 50 accumulators.

Response:

```json
{"periodStart": "2026-01-15", "values": {"deductible_used": "100.00", "limit_used": "0"}}
```

Each value is the running total of an amount **used** in that policy year, as a decimal
string; a total never written is `"0"`. What remains is not stored. It is the plan amount
(a parameter of the rule set, as the policy lookup resolves it) minus the used total,
and the case runtime computes it when a step needs it.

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

### `confirmCaseVerdict`

A case's accumulator deltas are final when its accumulate step applies them, so there is
nothing provisional to confirm. `confirmCaseVerdict` records that the system of record
accepted the verdict, as a `verdict_confirmed` event, and changes no total.

Request `{"input": {"caseId": "c-01JF…"}}`. Response:

```json
{"caseId": "c-01JF…", "status": "confirmed", "alreadyConfirmed": false, "seq": 42}
```

It is idempotent: the event is recorded once per case, and a later call answers
`alreadyConfirmed: true` with `seq: null`. The case's verdict summary (in `getCase` and
the listings) then carries `status: "confirmed"`.

An Admin or the `verdict-confirmer` service role may call it; Author, Viewer and every
other service role may not. It answers `Conflict` (409) for a case that is still
`running` or `waiting`, a case with no verdict (one that failed before reaching one), a
calibration case (its totals are sandboxed and expire with it), and a case whose verdict
was reversed.

### `reverseCaseVerdict`

Takes every accumulator entry of a case off the running totals (each accumulate step it
ran, and each visit of a step it reached more than once) and records a
`verdict_reversed` event with the reason and the caller.

Request `{"input": {"caseId": "c-01JF…", "reason": "claim withdrawn"}}`. `reason` is
required, at most 1,000 characters. Response:

```json
{"caseId": "c-01JF…", "status": "reversed", "alreadyReversed": false, "seq": 43,
 "totals": [{"policyNumber": "HPM-1001", "periodStart": "2026-01-15",
             "reversed": {"deductible_used": "100", "limit_used": "486"}}]}
```

`totals` names each total this call changed and the amount it took off. Other cases'
writes to the same totals stay. The case's verdict summary then carries
`status: "reversed"`.

It is idempotent. A case already reversed is left alone and the call answers
`alreadyReversed: true`, `totals: []`, `seq: null`. A call interrupted after the totals
were changed and before the event was recorded is completed by the next call, which finds
nothing left to take off and records the event. The event is written in one transaction
with a marker on the case, so two concurrent calls record it once.

Only an Admin may call it, and no service role: reversing changes the totals other cases
of the same policy read. It answers `Conflict` (409) for a case that is still `running`
or `waiting`, a case with no verdict, and a calibration case. A test case that is not a
calibration case **can** be reversed, because it ran against the policies table and its
deltas are real. A confirmed verdict can be reversed; a reversed one cannot be confirmed.
If the policy a case wrote to has since been removed, it answers `Conflict` and changes
nothing.

### `evaluateDecision`

```json
{"input": {"models": {"claim-assessment": "<definitions …>"},
           "modelName": "claim-assessment",
           "decisions": ["Payable amount"],
           "context": {"Billed amount": "640.00", "Deductible remaining": "100.00",
                       "Reimbursement rate": "90", "Limit remaining": "15000.00"}}}
```

`modelName` is the key in `models` of the model to evaluate. It may be left out when
`models` holds one model, and is required when it holds more, so that a model another
one imports is never evaluated in its place. The engine is sent the namespace and name
on that model's `<definitions>` element rather than the key, as a decision step's is. A
`modelName` that is not a key of `models` answers `BadRequest`, and a model with no
definitions name, or two models with the same namespace and definitions name, answer
`errorType: "ModelRefused"` with `NO_MODEL_NAME` or `DUPLICATE_MODEL_NAME` named in the
message (for example `DMN model 'cover': NO_MODEL_NAME: …`).

Every decimal string in the context (`"640.00"`, at any depth) becomes a FEEL number,
whatever the input's type, so text that looks like a number (a ZIP code) arrives as a
number. A decision step's `inputs` are converted the same way.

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

### Drafts (S3)

`putWorkflowDraft` takes
`{"input": {"definition": { idp-workflow/1 }, "source": "designer", "report": {…}}}`, and
`putRuleSetDraft` takes `{"input": {"ruleSet": { idp-ruleset/1 }, "report": {…}}}`.
`report` is free-form: the designer attaches its validation report and clause map there.
Each operation validates, stores a new draft revision and returns
`{"workflowId" | "ruleSetId", "revision", "status": "draft", "problems": [], "issues": []}`.
A draft with problems is still stored; it does not compile until it has none. `issues`
is described under [`validateDraft`](#validatedraft). It is computed when the draft is
stored and returned in this response only: a revision read
(`getWorkflowRevision`) carries `problems` and not `issues`, so an editor that opens a
stored draft calls `validateDraft` with its document to get them.

### `validateDraft`

`validateDraft` takes the same input as the draft operations (`{"definition": {…}}` or
`{"ruleSet": {…}}`) and stores nothing. It returns:

```json
{"problems": ["step 'route' cases[covered].then names 'nowhere', which is not a step in the same sequence"],
 "issues": [{"path": "/steps/2/cases/0/then", "code": "ref.unknown_step",
             "message": "step 'route' cases[covered].then names 'nowhere', which is not a step in the same sequence",
             "stepId": "route"}],
 "decisionModels": {"claim-assessment": {"decisions": [
   {"name": "Payable amount", "typeRef": "number",
    "inputs": [{"name": "Billed amount", "typeRef": "number"},
               {"name": "Deductible remaining", "typeRef": "number"},
               {"name": "Reimbursement rate", "typeRef": "number"},
               {"name": "Limit remaining", "typeRef": "number"}]}]}}}
```

`problems` is the list of messages it has always been. `issues` holds one entry per
problem, in the same order, and each `message` is the text of the corresponding problem,
so `issues[i].message == problems[i]` always holds. An issue has these members:

* `path` is an RFC 6901 JSON Pointer into the document as it was posted, such as
  `/steps/0/model`, `/steps/3/branches/1/steps/0/next` for a step inside a fork branch,
  or `/dmn/claim-assessment`. Object keys are escaped (`~` as `~0`, `/` as `~1`), so a
  schema file named `out/v1.json` is `/schemas/out~1v1.json`. A problem message names a
  schema failure by pydantic's location, which includes the step's type after the step's
  index (`steps/0/decision/model`); that type is not a member of the document, so the
  pointer leaves it out. When the document spells a member by its field name rather
  than its alias (`on_error` for `onError`; both are accepted), the pointer uses the
  spelling the document used.
* For a member that is required and absent (`schema.required`, a missing step `type`
  under `schema.discriminator`, `requires.missing_term`, and a `term.missing_*` code
  whose member is absent), the pointer names where the member belongs: its parent
  resolves and its last token does not. `""` is the whole
  document. It is the pointer of a document that is not a JSON object, and of
  `requires.missing_decision`, because no single model is where a missing decision
  belongs.
* `code` is one of the codes below. Codes are stable; the wording of `message` is not.
* `stepId` is present when the problem belongs to a step: the innermost step the pointer
  passes through, or for a semantic check the step the message names.

Where a problem involves more than one place, the pointer names one of them:

* For `id.duplicate`, it names the second step that uses the id. The other steps that
  use it are found by `stepId`.
* For `fork.key_conflict`, it names the writer in the later branch.
* For `agent.duplicate_read`, it names the second occurrence of the first duplicated
  path.
* For `agent.output_property_name`, it names the first refused property.
* For `task.sla_after_timeout`, it names the task type's `sla_seconds`, because the
  step's `timeoutSeconds` may be absent and defaulted. `stepId` names the step.

| Code | Meaning |
|---|---|
| `schema.required` | A required member is absent |
| `schema.extra` | A member the format does not have |
| `schema.type` | A value of the wrong JSON type |
| `schema.enum` | A value outside the allowed literals |
| `schema.discriminator` | A step's `type` or a binding's `kind` is absent or unknown; the pointer names the `type` or `kind` member |
| `schema.pattern` | A string, or an object key, that does not match its pattern. For a key, the pointer names the member whose key it is |
| `schema.length` | A string, list or object that is too short or too long |
| `schema.range` | A number outside its bounds |
| `schema.value` | A value a field's own rule refuses: a term's typed value, a schema reference with both or neither of `schema` and `ref`, a questionnaire |
| `schema.invalid` | Any other schema failure |
| `ref.unknown_step` | Names a step that is not in the same sequence, or for `refer`, not a top-level step |
| `ref.unknown_schema` | Names a schema file that is not in `schemas` |
| `ref.unknown_model` | Names a model that is neither one of the definition's nor `ruleset:<name>` |
| `ref.unknown_task_type` | Names a task type that is not in `taskTypes` |
| `ref.unknown_binding` | Names a target that is not in `bindings` |
| `ref.unknown_term` | Names a term that is not in `terms` |
| `id.duplicate` | A step id used more than once in the definition, branches included |
| `flow.no_end` | The last top-level step is not a verdict or a switch and names no `next` |
| `fork.duplicate_branch` | Two branches of one fork have the same name |
| `fork.verdict_in_branch` | A verdict inside a fork branch |
| `fork.dynamic_export` | An export inside a fork whose keys are not literal |
| `fork.writes_decisions` | A fork branch exports `decisions` |
| `fork.key_conflict` | Two branches of one fork write the same context key |
| `value.identifier` | `correlateBy` is not an identifier name |
| `value.queue` | A step's `queue` is not a review queue id |
| `expr.delimiters` | A member that takes an expression holds a value that is not written `{% … %}`, such as a bare `486.00` |
| `expr.states` | An expression reads `$states` |
| `expr.output` | An expression reads `$output` where there is none |
| `expr.item` | An expression reads `$item` outside the `inputs` of a decision with `forEach` |
| `export.reserved_key` | An export writes a context key the runtime owns |
| `task.no_questions` | A task type's questionnaire has no questions |
| `task.sla_after_timeout` | A task type is due after its step's timeout |
| `json_schema.invalid` | A JSON Schema that is not a valid 2020-12 schema |
| `agent.duplicate_read` | An agent step reads a path twice |
| `agent.unknown_placeholder` | A prompt places a path the step does not read |
| `agent.output_not_object` | An agent step's output schema is not an object schema |
| `agent.output_property_name` | An output property name Bedrock tool use refuses |
| `lookup.prefix_outside_root` | A record lookup's `prefix` is absent or not a folder under `workflow-records/` |
| `lookup.prefix_invalid` | A record lookup's `prefix` is not a usable key prefix: it must end with `/` and be in canonical form |
| `lookup.unused_prefix` | A `prefix` on a lookup that is not a record lookup |
| `term.name` | A term name that is not a lowercase word (letters, digits and `_`, starting with a letter, at most 64 characters); the pointer names the term |
| `term.missing_value` | A `document` or `owner` term with no `value` |
| `term.missing_cite` | A `document` term with no `cite`, or a `cite` whose `section` is empty |
| `term.missing_note` | An `owner` term with no `note` |
| `term.missing_lookup` | A `lookup` term with no `lookup` |
| `term.lookup_service` | A `lookup` term whose `service` is not `policy` or `record` |
| `term.lookup_field` | A `lookup` term whose `field` is not a dotted path |
| `term.computed_value` | A `computed` term with a `value` |
| `term.missing_expression` | A `computed` term with no `expression` |
| `term.missing_decision` | A `computed` term that no model has a decision of the same name for; the pointer names the term |
| `term.unused_member` | A `lookup` on a term that is not a lookup, or an `expression` on one that is not computed |
| `term.override_source` | `declarationsOverride` names a computed term, or a lookup of a field other than `declarations.<name>` |
| `accumulator.term_not_money` | An accumulator's term is not a money term |
| `accumulator.term_computed` | An accumulator's term is computed, so it has no plan amount at the policy lookup |
| `requires.missing_term` | A term the workflow template requires is absent |
| `requires.term_type` | A term the workflow template requires has another type |
| `requires.missing_decision` | A decision the workflow template requires is in no model |
| `dmn.<finding>` | A DMN guard finding, at `/models/<name>` in a definition or `/dmn/<name>` in a rule set: `dmn.EMPTY_MODEL`, `dmn.MODEL_TOO_LARGE`, `dmn.DTD_REFUSED`, `dmn.NOT_XML`, `dmn.NOT_DMN`, `dmn.NO_MODEL_NAME`, `dmn.DUPLICATE_MODEL_NAME`, `dmn.NON_FEEL_LANGUAGE`, `dmn.NON_FEEL_FUNCTION`, `dmn.UNREADABLE_FEEL`, `dmn.EXTERNAL_FUNCTION`, `dmn.FOREIGN_IMPORT` |

The `requires.*` codes come from checking a rule set against a workflow's
`requires`. `validateDraft` does not perform that check, because it validates one
document on its own.

The semantic checks run only on a document that passes the schema. A document with
schema issues therefore reports those issues and none of the others.

`decisionModels` describes each DMN model of the document (`models` in a definition,
`dmn` in a rule set) by reading its XML without evaluating it. It is returned even when
the document has issues, so an editor can bind a decision step while the draft is still
incomplete. For each decision it gives:

* `typeRef`: the decision variable's type, or its decision table's output type when the
  table has one output. It is `""` when neither is declared.
* `outputs`: the table's outputs, given only when there are several.
* `inputs`: the input data the decision needs, directly or through the decisions it
  requires, in first-use order. These are the names a decision step's `inputs` object
  is keyed by. An input that belongs to an imported model of the same document carries
  `model`, the name of that model.

A model that is over the size bound or cannot be read is described with no decisions,
and its issue says why. For a decision step that names `ruleset:<name>`, call
`validateDraft` with the rule set's document, read with `getWorkflowRevision`, to get
its `decisionModels`.

### `compileRevision`

Request `{"input": {"workflowId" | "ruleSetId", "revision": <n>}}`, from an Admin, an
Author or the `designer` service role. It checks that a draft can run and builds what it
runs on, and records the result on the revision. It changes nothing else: no trigger,
binding or live revision. It can be called again at any time on a draft, and a second
call with nothing changed gives the same result. It returns the revision, with:

```json
"compiled": {"status": "ok" | "error",
             "errors": [{"code": "requires.unmet", "message": "rule set hpm revision 2 does not meet …"}],
             "warnings": [],
             "at": "2026-12-08T20:00:00.000Z", "by": {"kind": "user", "id": "…"}}
```

and, for a workflow that compiled, `stateMachineArn`: the compile creates the revision's
state machine `<StackName>-wf-<workflowId>-r<n>`, or updates it to the draft's current
text. Saving the draft again (`putWorkflowDraft`, `putRuleSetDraft`) removes `compiled`,
so a compile always describes the text it checked.

Each error and warning has `code` and `message`; a problem with a place in the document
adds `path` (a JSON Pointer, as in [`validateDraft`](#validatedraft)) and one of a step
adds `stepId`. An error stops the compile: no state machine is built, and the revision
cannot be activated. A warning does not stop it. The errors are:

| Code | Meaning |
|---|---|
| A validation code | The revision's validation issues, as `validateDraft` reports them: a definition that does not match the format, a step that names no step, a last step that does not end the case (`flow.no_end`), and the others in the table above |
| `engine.<code>` | The decision engine refused the DMN models (`dmn` of a rule set, `models` of a workflow). `<code>` is the engine's: `COMPILE_FAILED` when a model does not compile (an unknown variable, a type it cannot resolve), `MODEL_REFUSED` when a model names code. The message gives the engine's reason |
| `requires.unmet` | A rule set does not meet a workflow's `requires`, for a pairing the workflow's calibration cases record through their fixture policy's `ruleSet.id`: a workflow revision is checked against the live revision of each rule set its cases name, and a rule set revision against the live revision of each workflow whose cases name it. The message names the workflow and rule set revisions and each required term the rule set lacks or has as another type (with both types), and each required decision no model of it defines, never a term's value |
| `step.unshipped` | A step this release does not run: `collect_set`, an `action` whose target is an `https` binding, a `cases` lookup, or a `human_task` or `agent` step inside a fork branch. `run_profile`, `human_task`, `wait_document` and `agent` steps run, and so do decisions with `forEach` and `action` steps to SQS targets |
| `binding.outside_stack` | A binding names an SQS queue in another partition, Region or account than the stack's |
| `agent.model` | An `agent` step names a `model` other than the stack's `WorkflowsAgentModelId`, the one inference profile the step function's role may invoke |
| `flow.unreachable` | No step leads to the step. Step Functions refuses a state no transition reaches |
| `machine.compile` | The state machine's name would be longer than Step Functions' 80 characters |
| `machine.refused` | Step Functions refused the state machine |

The one warning is `requires.unchecked`: a workflow declares `requires`, and no
calibration case pairs it with a live rule set, so nothing was checked against it.

It answers `Conflict` when the revision is not a draft, or when the draft was saved again
while it compiled; `UnknownOperation` on a stack without the workflow runtime (a
workflow) or the decision engine (a revision with DMN models).

### `activateRevision`

Request `{"input": {"workflowId" | "ruleSetId", "revision": <n>}}`. Only a signed-in
person in the Admin group can call it. It makes a compiled draft the live revision, as
activating a [configuration profile](configuration-profiles.md) makes that profile the
one new documents are processed with. It needs a compile of the draft with
`status: "ok"` and nothing else: no calibration run, whatever the revision's `source` and
whatever its runs found. A run is information for the person activating (see
[Calibration](#calibration)). The previously live revision stays approved, because
running cases pin it.

It returns the revision, now `approved` and live, with `approver`, `approvedAt`, for a
workflow `stateMachineArn` and `approvedBindings`, and what it was activated with:

```json
"activated": {"at": "2026-12-08T20:05:00.000Z", "by": {"kind": "user", "id": "…"},
              "checks": {"compiled": { "…": "the revision's compiled record" },
                         "tests": {"status": "failed", "runId": "cr-01JF…", "setVersion": 7,
                                   "startedAt": "2026-12-08T20:02:00.000Z",
                                   "counts": {"total": 9, "passed": 7, "failed": 2, "error": 0}}}}
```

`tests` is the latest calibration run of the revision that finished, ran the whole set
at its current version, and started after the revision last changed. Without
one it is `{"status": "not run", "setVersion": <the set's version>}`.

For a workflow revision that declares `triggers`, activation also wires them, and the
previous revision's wiring is replaced in the same step: it records the revision's
claims on its `s3` prefixes and `sqs` queues in the same conditional write that makes
the revision live, creates an event source mapping from each newly named queue to the
workflows stack's trigger function before that write, and deletes the mappings of
queues the previous live revision read and this one does not after it. If any of that
fails, the mappings it created are deleted again and the previous revision stays live
and wired. A mapping that cannot be deleted afterwards is named in the response's
`triggerMappingsLeft` and logged; it starts nothing, because the trigger function
refuses a message from a queue no live revision claims. See
[Triggers](workflows-design.md#triggers).

`approvedBindings` is the allowlist of the revision's action targets,
`{"<targetId>": {"kind": "sqs", "arn": "arn:aws:sqs:…"}}`, one entry per key of the
definition's `bindings`. It is written in the same conditional write that makes the
revision live and never changes afterwards, and an `action` step sends only to a target
whose binding matches its entry (see
[Action steps](workflows-design.md#action-steps)).

It answers `Conflict` when:

* the revision is not a draft, is not compiled, or its compile has errors (the message
  gives the first of them);
* a rule set revision does not meet the `requires` of a live workflow whose calibration
  cases name the rule set. The compile checked this too, and activation checks it again,
  because a workflow may have gone live since;
* an `s3` trigger's prefix is claimed by another workflow's live revision (the same
  prefix; a prefix nested inside another workflow's is allowed, and the longer one
  wins), or an `sqs` trigger's queue is read by another workflow's live revision;
* an `sqs` trigger's queue cannot be read by the stack (it does not exist in the
  stack's account and Region, or does not carry the tag `idp:workflow-source` =
  `true`), has no redrive policy, or has a visibility timeout shorter than the trigger
  function's 60 seconds, or Lambda refuses the event source mapping, or the stack has no
  trigger function;
* another activation or an edit of the draft won the race. Activation is one conditional
  write, so two activations cannot both succeed.

### `approveRevision` (deprecated)

`approveRevision` takes the same request and has the same roles as `activateRevision`.
It is a deprecated alias of the two: it runs `compileRevision` when the draft has no
compile result, then `activateRevision`, and
answers as `activateRevision` does. A draft keeps its compile result until it is saved
again, so approving a draft whose compile has errors answers `Conflict` without compiling
it again; `compileRevision` compiles it again, for example after a rule set it is paired
with has changed.

### `retireRevision`

Request `{"input": {"workflowId" | "ruleSetId", "revision": <n>}}`, Admin only. It marks
an approved revision `retired` and returns it. If the revision was live, the workflow or
rule set has no live revision afterwards, and a workflow's triggers are unwired: its
claims are removed in the same write, then its event source mappings are deleted (one
that cannot be is named in `triggerMappingsLeft`, as for activation). `startCase` refuses a
retired revision; cases already running on it continue. A revision that is not approved
answers `Conflict`.

### Human tasks

A `human_task` step puts a review item in the host's review queues and waits, and a
person works the item in Review Studio (see [Human tasks](workflows-design.md#human-tasks)
for task types, the queue and its questions, and the answer flow). The step's `$output`
is `{"answers", "answeredBy": {"kind": "user", "id", "email"}, "answeredAt",
"questionnaireVersion", "drafts"}`, with `"outcome": "rejected"` added when the person
rejected the item, and the answers are `$context.answers.<stepId>`. `answeredBy.id` is
the person's email address. The case records `task_created`, `task_answered` and
`task_expired` events.

The operations below work task items kept in the case table. No step writes one: a
human task step creates a review item, as above. Only signed-in people call these operations: no
service role admits them. A task is:

```json
{"taskId": "tk-…", "caseId": "c-01JF…", "stepId": "adjuster-review",
 "workflow": {"id": "pet-reimbursement", "revision": 3},
 "taskType": "adjuster-line-item", "title": "Adjuster decides the unmapped line item",
 "queue": "adjusters", "status": "open",
 "createdAt": "2026-12-05T10:00:00.000Z", "dueAt": "2026-12-07T10:00:00.000Z",
 "expiresAt": "2026-12-19T10:00:00.000Z", "overdue": false,
 "claimedBy": null, "claimedAt": null, "test": false,
 "content": [{"type": "reason", "data": {"text": "A line item is not mapped…"}},
             {"type": "line_items", "data": {"items": [{"description": "Extraction",
               "amount": "640.00", "status": "unmapped"}]}}],
 "questionnaire": {"id": "pet-reimbursement.adjuster-line-item", "version": 3,
                   "questions": [{"key": "approve_line_item", "type": "yes_no", "…": "…"}]}}
```

`status` is `open`, `claimed`, `answered` or `expired`. `claimedBy` is the holder's email
address. An answered task adds `answeredAt` and `result`; an expired one `expiredAt` and
`expiryReason`. `dueAt` is null when the task type has no `sla_seconds`, and `overdue` is
true for a live task past it. The task token is never part of a response.

| Operation | Request `input` | Response |
|---|---|---|
| `listTasks` | `{"status"?, "queue"?, "mine"?, "limit"?, "nextToken"?}` | `{"items": [task, …], "nextToken"}`. Without `status`, the open and claimed tasks; newest first within each status. `mine: true` keeps the tasks the caller holds. `limit` is 1 to 100, default 50 |
| `getTask` | `{"taskId"}` | The task |
| `claimTask` | `{"taskId"}` | The task, `claimed` by the caller. Claiming a task you hold returns it unchanged. `Conflict` when someone else holds it (an Admin takes it over instead), or when it is answered or expired |
| `releaseTask` | `{"taskId"}` | The task, `open`. Only the holder or an Admin releases it (`Unauthorized` otherwise); `Conflict` when it is not claimed |
| `answerTask` | `{"taskId", "answers", "drafts"?, "channel"?}` | The task, `answered`, with its `result` |

**Answering.** `answers` is an object keyed by question key, checked against the task's
questionnaire version by the review queues' own rules: every required visible question
answered, each value of its question's type, choice keys that exist, numbers in range,
text within its length, hidden questions `null`, and no unknown keys. A refusal is
`BadRequest` naming the questions, never the values. `drafts` maps the `name` of a
`draft` content part whose `editable` is true to its edited text (at most 20,000
characters). `channel` is `web_ui` or `api` (the default) and is self-reported.

The caller must hold the task's claim, except an Admin, who may answer an open task
without claiming it; to answer a task someone else holds, an Admin claims it first. A
caller with no email claim is refused with `Unauthorized` (`PERSON_REQUIRED`). A task
that has expired, or whose execution no longer waits for it, answers `Conflict`.

The result is the review queues' result shape, with the task id as its `cycle_id`:

```json
{"queue": "adjusters", "cycle_id": "tk-…",
 "content": [{"type": "reason", "data": {"text": "…"}}],
 "questionnaire": {"id": "pet-reimbursement.adjuster-line-item", "version": 3},
 "outcome": "complete",
 "submitted_by": {"user": "adjuster@example.com", "kind": "person", "via": "web_ui"},
 "submitted_at": "2026-12-05T11:20:00.000Z",
 "answers": {"approve_line_item": true, "next_action": null, "notes": "Covered"},
 "labels": {}}
```

An answered task resumes its step with the `$output` above, with the Cognito sub as
`answeredBy.id`.

**Where this differs from what the insurance claims extension expects.** That
extension's API notes sketch the same operations. Four differences are deliberate:

* a content part is `{"type", "data"}`, with the part's fields under `data`, rather than
  the fields beside `type`. A definition's `context` may still write them beside `type`;
  the task stores them under `data`;
* the questionnaire is in the host review queues' format: snake_case `show_when` with
  `operator` and `values` (a list), rather than `showWhen` with `op` and `value`;
* a queue is a review queue id, lowercase (`adjusters`, not `Adjusters`);
* `claimTask` and `answerTask` return the task, and `answerTask` also takes `channel`;
  `listTasks` also takes `limit` and `nextToken`, and returns `nextToken`.

### Calibration

A workflow or a rule set has one **calibration set**: up to 50 named cases, each with the
outcome it should reach. A run checks a draft or approved revision against them, and
its results are information for the person who activates it:
[`activateRevision`](#activaterevision) needs no run. Every operation names the set's owner as `workflowId` or `ruleSetId`
(`ruleSetId` wins when both are given), which must exist. The design, including how each
step behaves in a calibration case and what a run does not isolate, is in
[Calibration](workflows-design.md#calibration).

**A case.** `name` (1 to 128 characters, no `#`) and `expected` are required.

```json
{"name": "dental illness is covered",
 "description": "A 640.00 dental claim after the waiting period",
 "inputs": {"policy_number": "HPM-1001", "claim_packet": "s3://<TestSetBucket>/claims/b.pdf"},
 "documents": {"read-invoice": {"class": "Invoice", "facts": {"total_amount": "640.00"}},
               "vet-notes": {"class": "VetNotes", "facts": {"condition": "dental"}}},
 "answers": {"adjuster-review": {"answers": {"approve_line_item": true},
                                 "drafts": {"letter": "Dear clinic, …"}}},
 "agentOutputs": {"draft": {"text": "Dear clinic, …"}},
 "policy": {"policyNumber": "HPM-1001", "insured": {"id": "pet-1"}, "…": "…"},
 "accumulatorsBefore": {"deductible": "0", "limit": "1000.00"},
 "expected": {"verdict": "approve", "amount": "486.00",
              "ruleHits": [{"decision": "Coverage", "rule": "coverage-dental-illness"}]}}
```

| Field | Set kind | Meaning |
|---|---|---|
| `inputs` | workflow | The workflow input, checked against the definition's `input.schema` when the run starts the case |
| `documents` | workflow | By step id. A `run_profile` step processes an `s3://` URI given here (a string, or `{uri}`) in place of the document its definition names; the URI must be in the stack's TestSetBucket, InputBucket or OutputBucket. `{class, facts, sections?, key?}` answers a `run_profile` or `wait_document` step at once with that result, and nothing is processed; `sections` is a list of `{class, pages, facts}`, empty when not given. A `wait_document` step needs one |
| `answers` | workflow | By human task step id: `{answers, drafts?}`, or the answers themselves. Checked against the task's questionnaire. A human task needs one |
| `agentOutputs` | workflow | By agent step id: the output, checked against the step's output schema. Without one, the model is called |
| `records` | workflow | By record lookup step id: the record the step answers with, a JSON object. Without one, the lookup finds no record. The InputBucket is never read |
| `policy` | both | Workflow: the fixture policy record policy lookups read, in `putPolicy`'s shape; without one, a policy lookup finds no policy. Rule set: any object, such as `{declarations}`, that lookup parameters read their field from before falling back to their default |
| `accumulatorsBefore` | workflow | The used totals, by accumulator name, the case starts from; a total not named starts at `"0"` |
| `facts` | rule set | The rule set model's input data, by name; amounts as decimal text. The run fills `Parameters` with the revision's parameters the facts do not give (see [A rule set run](workflows-design.md#a-rule-set-run)) |
| `model` | rule set | The rule set model to evaluate; needed when the rule set has more than one |
| `outputs` | rule set | `{verdict?, amount?}`: the decisions the verdict and the amount are read from, `Outcome` and `Payable amount` by default |
| `expected` | both | `{verdict, amount?, missing?, ruleHits?}`. `amount` is decimal text or null (no amount expected); `missing` names the missing items; `ruleHits` lists `{decision, rule}` rows the case's decisions must match. `rules`, a list of rule ids or `<decision>/<rule>`, is accepted beside `ruleHits`. A field not given is not compared |

A field the set's kind does not read (`facts` in a workflow set, `inputs` in a rule set
set) is stored and returned as given.

| Operation | Request `input` | Response |
|---|---|---|
| `listCalibrationCases` | `{"workflowId" \| "ruleSetId"}` | `{"items": [case, …], "setVersion"}`, by name. Each case adds `updatedBy`, `updatedAt` and, once its expected outcome was edited, `editedBy` and `editedAt` |
| `putCalibrationCase` | `{"workflowId" \| "ruleSetId", "case"}` | The stored case, with `setVersion`. It replaces a case of the same name; a put that changes nothing leaves the version as it was. `BadRequest` names what is wrong with the case, and a set already holding 50 cases refuses a new one |
| `updateCalibrationCase` | `{"workflowId" \| "ruleSetId", "name", "expected"}` | The case, with only `expected` replaced, `editedBy` and `editedAt` set, and `setVersion`. `ResourceNotFound` for a case the set does not have |
| `deleteCalibrationCase` | `{"workflowId" \| "ruleSetId", "name"}` | `{"name", "deleted": true \| false, "setVersion"}` |
| `startCalibrationRun` | `{"workflowId" \| "ruleSetId", "revision", "cases"?}` | The run. `cases` is optional: a list of names runs only those cases (the run is `partial`), and a list of case objects stores each in the set first, keeping an `expected` a person edited with `updateCalibrationCase`, then runs them |
| `getCalibrationRun` | `{"runId"}` | The run |
| `listCalibrationRuns` | `{"workflowId" \| "ruleSetId", "revision"?, "limit"?}` | `{"items": [run, …]}`, newest first; `limit` is 1 to 50, default 20 |
| `listCalibrationSetVersions` | `{"workflowId" \| "ruleSetId", "limit"?}` | `{"items": [version, …]}`, newest first; `limit` is 1 to 50, default 20. A version is `{"setVersion", "at", "by", "cases": [{"name", "hash", "expected"}, …]}`, its cases by name |
| `diffCalibrationSet` | `{"workflowId" \| "ruleSetId", "from", "to"}` | `{"added": [name, …], "removed": [name, …], "changed": [{"name", "expected"?: {"from", "to"}}, …]}`, by name. A case changed when its `hash` differs, and `expected` is given when its expected outcome is among what changed. `ResourceNotFound` says which versions the set has when it does not have `from` or `to` |

Every change to a case (a put that changes it, an edit, a delete) increments the set's
`version` and keeps that version: per case its name, a hash of its content and its
expected outcome, with when (`at`) and by whom (`by`) the change was made. `hash` is a
SHA-256 of the case as stored, with its keys sorted, so a case changed and then changed
back has the hash it had. A run records the version it read, so its results say which
cases passed on which version of the set. Two changes to one set at the same time do
not both land:
the later answers `Conflict`, and the caller sends it again.

**A run.**

```json
{"runId": "cr-01JF…", "kind": "workflow", "id": "pet-reimbursement",
 "workflowId": "pet-reimbursement", "revision": 4, "setVersion": 7,
 "status": "failed", "partial": false,
 "startedAt": "2026-12-05T10:00:00.000Z", "finishedAt": "2026-12-05T10:03:12.000Z",
 "startedBy": {"kind": "user", "id": "…"},
 "counts": {"total": 2, "passed": 1, "failed": 1, "error": 0, "running": 0},
 "cases": [
   {"name": "dental illness is covered", "caseId": "c-01JF…", "status": "passed",
    "passed": true, "mismatches": [],
    "expected": {"verdict": "approve", "amount": "486.00"},
    "actual": {"verdict": "approve", "amount": "486", "missing": [],
               "ruleHits": [{"decision": "Coverage", "rule": "coverage-dental-illness"}]}},
   {"name": "wellness is declined", "caseId": "c-01JG…", "status": "failed",
    "passed": false, "mismatches": ["verdict: expected decline, got approve"],
    "expected": {"verdict": "decline"}, "actual": {"verdict": "approve", "…": "…"}}]}
```

`status` is `running` until every case has a result, then `passed` when every case
passed and `failed` otherwise. A case is `running`, `passed`, `failed` (it reached a
verdict that differs from `expected`, or its script was missing an answer a step
needed; `mismatches` says how) or `error` (it could not start, its execution failed,
timed out or was aborted, or the decision engine refused a model it evaluated, which
`mismatches` names with the engine's code). Amounts are compared as decimals, so
`"486.00"` and `"486"` are equal. A rule set run adds `ruleSetId` and `ruleSet`
(`"<id>@<revision>"`), has no
`caseId`s, records the parameters it filled in each case's `actual.parametersFilled`
(`{<name>: {value, source, field?, usedDefault?}}`), and is complete in the
`startCalibrationRun` response; a workflow run is
`running` in that response and completes as its cases reach their verdicts.

`startCalibrationRun` answers `Conflict` for a revision that is retired or has problems,
a workflow revision that uses a step this release does not run, and a draft whose state
machine name would exceed 80 characters; `BadRequest` for a set with no cases and for
`cases` naming a case the set does not have; and `UnknownOperation` on a stack without
the workflow runtime (a workflow run) or the decision engine (a rule set run). A
calibration run's cases are test cases: only an Admin or Author asking for them sees them, and they expire seven
days after the run started.

**Where this differs from what the insurance claims extension expects.** Its API notes
sketch these operations; the differences are:

* the per-case results are `cases`, not `results`. Each carries `passed` beside
  `status`, and the run carries `workflowId` (or `ruleSetId` and `ruleSet`);
* a case's `documents` is an object keyed by step id rather than a list of
  `{class, key}`, because a list does not say which step a document is for, and its
  `policy` is a fixture policy record rather than a policy id;
* `expected.ruleHits` is `{decision, rule}`; `rules` is accepted as well;
* `updateCalibrationCase` also takes `ruleSetId`, and returns `setVersion`;
* `startCalibrationRun` with `ruleSetId` is a rule set run, and `workflowId` and
  `workflowRevision` beside it are ignored. A rule set case's `facts` are the model's
  input data by name, so cases written as a document's extracted fields (`{"bill": …}`)
  report the missing inputs: running a rule set through a workflow's mapping from
  extracted fields to inputs is a workflow run of a revision whose fixture policy names
  that rule set revision.

## Metrics

The workflows runtime publishes CloudWatch metrics in the embedded metric format: the
step function, the Workflow API function, the document signal function and the trigger
function each print one JSON line per value to stdout, and CloudWatch Logs turns it into
a metric from the function's own log group (`/<StackName>/lambda/WorkflowStepsFunction`,
`/<StackName>/lambda/WorkflowsApiFunction`,
`/<StackName>/lambda/DocumentSignalFunction` and
`/<StackName>/lambda/WorkflowTriggerFunction`). No function holds
`cloudwatch:PutMetricData`.

**Namespace and dimensions.** The namespace is `IDP/Workflows`. Each metric has exactly
one dimension set, listed in the table below, and every set starts with `StackName`, the
main stack's name. The only other dimensions are definition-level names: `WorkflowId`
(the workflow's `id`), `Verdict` (a verdict step's `verdict`, or the built-in `refer` and
`info_not_found`), `TaskType` (a `taskTypes` key), `StepKind` (a step's `type`, or
`execution` for the execution as a whole) and `ErrorCode` (an error name such as
`States.TaskFailed`, `DocumentFailed` or `Lambda.Unknown`, never a message; anything not
shaped like an error name is reported as `Unknown`). No dimension and no property ever
carries a case id, a claim or policy number, a task id, a document key or a fact value:
the emitter refuses any dimension a metric does not declare, and any value that is not
shaped like a definition-level name, and drops that metric with a log line that names
neither. The emitter never fails the work it counts; a value it cannot write is logged
and dropped.

**Calibration runs emit nothing.** A calibration case is sandboxed from the metrics as
it is from live policies and review queues, so a run never counts as production. A test
case (`startCase` with `test: true`) on an approved revision executes like any other case
and is counted like one; a test case on a draft revision does not execute and is not
counted.

| Metric | Dimensions (after `StackName`) | Unit | Emitted |
|---|---|---|---|
| `CasesStarted` | `WorkflowId` | Count | By `startCase` or a trigger, when a new case on an approved revision is about to start its execution. A repeated `idempotencyKey`, or a redelivered upload or message, is not counted again |
| `CasesClosed` | `WorkflowId`, `Verdict` | Count | When a verdict step, or the built-in `refer` or `info_not_found`, closes the case. A case that ends `failed` is not closed; it is counted by `StepErrors` with `StepKind` `execution` |
| `StraightThrough` | `WorkflowId` | Count | With `CasesClosed`, when the case's history has no `task_created` event: no human task took part. A case closed by a refer verdict with no task is straight through by this definition |
| `TasksCreated` | `WorkflowId`, `TaskType` | Count | When a `human_task` step puts its review item in its queue. A retried invoke that takes over the live item is not counted again |
| `TaskWaitSeconds` | `WorkflowId`, `TaskType` | Seconds | Once the task's answer resumed the execution: from its `task_created` event to its `answeredAt`. `SampleCount` is the number of tasks answered |
| `TasksExpired` | `WorkflowId`, `TaskType` | Count | When a task expires: its step's `timeoutSeconds` passed, its step failed, its execution failed, timed out or was aborted, or its answer found the execution no longer waiting for it |
| `DefaultRefer` | `WorkflowId` | Count | When a step reaches a refer its definition does not name: its result is `refer` and it names no `onRefer` or `onError`, it fails and names no `onError`, or its time passes and it names no `onTimeout`. Inside a fork the step's refer ends its branch, so the fork's own `onError` decides. The refer is then the definition's `refer` step or the built-in refer |
| `ReviewerOverride` | `WorkflowId`, `TaskType` | Count | When an answered task's type declares `override` and its `when` condition is true (see below) |
| `StepErrors` | `WorkflowId`, `StepKind`, `ErrorCode` | Count | For each `error` event the runtime records, except a timeout: a step that failed (the state machine's `Catch`), a document or wait the runtime refused (`DocumentRefused`, `WaitRefused`), an execution that could not start, and an execution that failed, timed out or was aborted (`StepKind` `execution`, `ErrorCode` `ExecutionFailed`, `ExecutionTimedOut` or `ExecutionAborted`) |
| `StepTimeouts` | `WorkflowId`, `StepKind` | Count | When a step's time passes: a `human_task` with no answer, or a `run_profile` or `wait_document` step whose document did not arrive or was not processed in time (`States.Timeout`, `DocumentTimedOut`) |
| `DocumentWaitSeconds` | `WorkflowId` | Seconds | When the host's result for a document a `run_profile` step submitted is recorded: from the submission to the result, whether the document completed or failed. A document that timed out or was never tracked has no result and is not counted, and a `wait_document` step, which submits nothing, is not counted |
| `CaseCostUsd` | `WorkflowId` | None (USD) | Once per case, when it closes or its execution ends `failed`: what the runtime's own model calls for the case cost (see below) |
| `WorkflowCorrelationAmbiguous` | none | Count | When a document matched waiting steps of more than one case and was attached to none |
| `TriggerRefused` | `WorkflowId` | Count | When a trigger's upload or message did not start a case: its inputs, message body or JSON file failed the input schema or are not a JSON object, a JSON file names a document with a path, or its revision can no longer start one |
| `TriggerUnmatched` | none | Count | When an object under `workflow-intake/`, or a message from a mapped queue, is claimed by no live revision's trigger, so it starts nothing |

**Straight-through rate.** `StraightThrough` and `CasesClosed` are counted at the same
moment, so the share of closed cases no person took part in, per workflow, is the metric
math expression below, with `m1` the `Sum` of `StraightThrough` for the stack and
workflow and the same period in the `SEARCH`:

```text
100 * m1 / SUM(SEARCH('{IDP/Workflows,StackName,Verdict,WorkflowId} MetricName="CasesClosed" StackName="<stack>" WorkflowId="<workflowId>"', 'Sum', 300))
```

`CasesClosed` carries `Verdict`, so the `SEARCH` gathers one series per verdict and `SUM`
adds them. Leave `WorkflowId` out of both for the rate across the stack's workflows.

**Reviewer overrides.** A task type may declare when a person's answer counts as
overriding what the workflow routed:

```json
"taskTypes": {
  "adjuster-line-item": {
    "title": "Adjuster decides the unmapped line item",
    "questionnaire": {"questions": [{"key": "approve_line_item", "type": "yes_no", "…": "…"}]},
    "override": {"when": "{% $output.answers.approve_line_item != $context.decisions.assess.Covered %}"}
  }
}
```

`when` is a JSONata expression, like every expression of a definition, and like them it is
evaluated in Step Functions, never in a Lambda function: the state machine evaluates it
once the task is answered, after the answer is merged into the context. `$context` is that
context (so `$context.answers.<stepId>` is the answer, and the outcome that routed the case
to the task is wherever the definition put it, such as `$context.decisions.<stepId>`),
`$input` the case's inputs, and `$output` the task's result, `{answers, answeredBy,
answeredAt, questionnaireVersion, drafts}`. When the result is exactly `true` the step
function counts one `ReviewerOverride`; any other value counts nothing. A condition that
fails to evaluate never fails the answer or the case: the state machine catches the error,
the step function logs that the task type's condition could not be evaluated (naming the
error, not the values), and the case continues to the task's route. Reading `$states` is a
validation problem, as it is everywhere in a definition.

**What `CaseCostUsd` covers.** It is the Bedrock cost of the model calls the workflows
runtime makes itself: every `agent` step's calls, including those of an agent step whose
answer never matched its schema, from the usage recorded on the case's `agent_output` and
`error` events. The DMN decision engine makes no model call, so decision steps add
nothing. The usage is priced with the stack's merged pricing (the **Pricing** page, which
is `config_library/pricing.yaml` with the stack's overrides) by the same rules the host
uses for its own cost reports, and the value is decimal USD. A case that made no model call
reports `0`. A model with no price leaves its calls out and is logged; a case none of whose
calls could be priced, or whose pricing could not be read, reports nothing rather than
`0`. Not included: the Lambda, Step Functions, DynamoDB and S3 cost of running the case,
the DMN engine's compute, and anything the host pipeline spends on the case's documents.

**The host's cost of a case's documents.** The host already meters and prices every
document it processes, by document key, and the workflows runtime does not repeat it.
`getCase` returns `documents`, one entry per document the case submitted or was matched
to (`{"stepId", "key", "class", "label", "status"}`); `key` is the document's key in the
host, `workflows/<caseId>/<stepId>/<name>` for a `run_profile` step and the uploaded key
for a `wait_document` step. With that key a consumer can read either of the host's two
records of the document's cost:

* the reporting database's `metering` table, one row per processing run with its
  `estimated_cost`, failed runs included: `SELECT SUM(estimated_cost) FROM metering
  WHERE document_id = '<key>'` (see
  [Reporting database](reporting-database.md#metering-table));
* the document's tracking record, through the host API's `getDocument` with
  `{"ObjectKey": "<key>"}`, whose `Metering` holds the usage of every run so far, as the
  web UI's **Estimated Cost** shows it. It is usage, not dollars, and is priced with the
  same pricing.

Both follow the host's access rules for documents, not the case's. The host's
`DocumentEstimatedCost` metric has no dimensions, so it cannot be attributed to a
document or a case (see [Cost calculator](cost-calculator.md)).

## Errors

| `errorType` | HTTP | Meaning |
|---|---|---|
| `Unauthorized` | 403 | The caller's groups or service roles do not admit the operation |
| `BadRequest` | 400 | `input` does not match the operation's shape, or the definition fails validation |
| `ResourceNotFound` | 404 | The workflow, revision or case does not exist, or is outside the caller's scope |
| `Conflict` | 409 | A concurrent change, such as activating a revision that is no longer the draft |
| `ModelRefused` | 400 | A DMN model names code; the findings say where |
| `UnknownOperation` | 404 | The operation is declared in the contract but its slice is not deployed on this stack; returned only to a caller whose groups or service roles admit it |
| `Unavailable` | 503 | IAM route only: a listing (`listCases`, `listTasks`) reads an index that is still being built after a deploy added it; the message names the index. Retry in a few minutes. On the Cognito route the same condition is a 500 with `errorType: "InternalError"` and that message, because the host dispatcher passes a reported server error's message through |
| `NotFound` | 404 | Cognito route only: workflows are not enabled on this stack (`EnableWorkflows=false`) |

A caller whose groups do not admit an operation gets `Unauthorized` whether or not the
operation is deployed, so the error type cannot be used to learn which operations a
stack has.
