---
title: "AWS Well-Architected Framework Review"
description: "What the solution implements per pillar, plus a checklist template you fill in for your own deployment"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# AWS Well-Architected Framework Review

This document is a working template for reviewing **your** deployment of the GenAI
Intelligent Document Processing (GenAIIDP) Accelerator against the six pillars of the
[AWS Well-Architected Framework](https://docs.aws.amazon.com/wellarchitected/latest/framework/welcome.html).

It is organized in two halves per pillar. The first half describes what the solution
implements today, naming the template, resource, parameter or script that implements it
so you can go and look at it in your own stack. The second half is a checklist of
questions that the solution deliberately leaves for you to answer, with empty columns
for your comment, the owner you assign, and the date you reviewed it.

The checklist ships empty on purpose. The answers are properties of your account, your
data classification, your recovery objectives and your budget — they are not properties
of the accelerator, and we cannot fill them in for you.

## How to use this document

Copy this page into your own review record — a wiki page, a spreadsheet, or the notes
field of a [Well-Architected Tool](https://docs.aws.amazon.com/wellarchitected/latest/userguide/intro.html)
workload — before you fill anything in. Do not edit it in place in a checkout of this
repository, because a later upgrade will overwrite it.

Then work pillar by pillar:

1. Read the "What the solution implements" section and confirm each statement against
   your deployed stack. Parameter defaults can be overridden at deploy time, so a
   statement that is true of a default deployment may not be true of yours.
2. Answer every row of the pillar's checklist. Record the answer even when it is "we
   accept this risk" — an explicit accepted risk with an owner and a date is a review
   outcome; a blank row is not.
3. Assign an owner and a date to each row. The date is when the item was last reviewed,
   not when it is due, so that a future reviewer can tell how stale an answer is.
4. Re-run the checklist when you upgrade the accelerator, change processing
   configuration in a way that alters cost or model choice, or change the account's
   guardrails.

The rows are intentionally specific to this solution. Generic Well-Architected questions
are better taken from the framework itself; what this document adds is the set of
decisions that *this* accelerator exposes as a choice and that a default deployment
therefore leaves unmade.

## What the solution provides, and what remains yours

The clearest way to read this document is to know the split up front.

**Provided by the accelerator, active on a default deployment.** Infrastructure as code
for the whole stack; the CloudWatch alarms listed under
[Operational Excellence](#1-operational-excellence), most of them active on a default
deployment; two CloudWatch dashboards; AWS
X-Ray tracing on the document-processing Lambda functions and both state machines, which
`EnableXRayTracing` turns off in one place if you do not want it; Step Functions retry and catch
blocks with dead-letter queues behind every SQS consumer; a customer-managed KMS key
encrypting the DynamoDB tables, S3 buckets, SNS topics and log groups; 38 TLS-only
resource policies on buckets and queues; S3 versioning and DynamoDB point-in-time recovery;
Cognito authentication with a REST API authorizer; concurrency admission control; and
per-invocation token and cost metering written to a queryable ledger.

**Provided but off by default, so you must choose.** The IAM permissions boundary
(`PermissionsBoundaryArn`); the WAFv2 IP allow-list (`WAFAllowedIPv4Ranges`); the Bedrock
service-outage circuit breaker (`CircuitBreakerEnabled`); Bedrock Guardrails
(`BedrockGuardrailId`); VPC deployment (`DeployInVPC`) and private API visibility
(`ApiGatewayVisibility`).

**Yours entirely, in your account.** These have no resource in any template and no
parameter to set, so a default deployment does not do them at all:

| Responsibility | Why it is yours |
|---|---|
| Confirming the alerts SNS subscription, and adding any further subscribers | Every alarm except `BedrockServiceOutageAlarm` publishes to `AlertsTopic`, and the stack now subscribes the `AdminEmail` address to it — but an SNS email subscription is created in `PendingConfirmation` and delivers nothing at all until the recipient clicks the link in the confirmation email, so confirming it is yours. Read the topic's subscription list in the console or with `aws sns list-subscriptions-by-topic` rather than assuming, because a `PendingConfirmation` subscription looks like coverage and is not. The `--headless` variant has no `AdminEmail` parameter, so it creates no subscription at all and the whole topic is yours to wire up. Any additional operator address, chat webhook or existing operational topic is yours to attach either way |
| Setting an AWS Budget and spend or token-volume alarms | There is no `AWS::Budgets` resource in any template and none of the alarms is a cost alarm. The metering ledger measures spend after the fact; it does not cap it |
| Enabling MFA on the Cognito user pool | The pool sets a password policy but no `MfaConfiguration`, so MFA is at the Cognito default of off |
| Choosing and configuring WAF rules beyond IP allow-listing | The optional WebACL contains a single IP-allow rule; AWS Managed Rules, rate-based rules and bot control are not configured |
| Choosing log group retention and reviewing what is logged | `LogRetentionDays` sets a default, but custom-resource Lambdas keep CloudWatch's auto-created groups with indefinite retention |
| Enabling CloudTrail and deciding where its trail is stored | No template creates a trail. CloudWatch Logs record application behavior, not the AWS API activity an audit needs |
| Reviewing the optional CloudFormation deployment service role before delegating it | `iam-roles/cloudformation-management/` is a convenience for non-administrative deployers and grants broad IAM permissions; it is not part of the runtime data plane |
| Data classification, residency, and retention obligations for the documents you process | Only you know what the documents contain |
| Defining and testing recovery objectives | See [Disaster Recovery](#disaster-recovery) |

## 1. Operational Excellence

### What the solution implements

The entire solution is defined as code in AWS SAM and CloudFormation: a parent
`template.yaml` plus nested stacks for the processing pipeline
(`patterns/unified/template.yaml`), the UI API (`nested/api-resolvers/template.yaml`),
the optional knowledge base (`nested/bedrockkb/`), and multi-document discovery
(`nested/multi-doc-discovery/`). Deployment is reproducible from source through
`publish.py` or the `idp-cli deploy` command.

Monitoring is concrete rather than aspirational. 35 `AWS::CloudWatch::Alarm`
resources are declared in `template.yaml`, and all alerting for the whole solution runs
through them — the nested stacks declare none. 34 of the thirty-five alarms publish to the
`AlertsTopic` SNS topic; the remaining one, `BedrockServiceOutageAlarm`, publishes to
`CircuitBreakerTopic`.
Nine are conditional, so a default deployment has twenty-six:
`BedrockServiceOutageAlarm` exists only when you enable the circuit breaker, the seven
malware-scanning alarms only when `MalwareScanning` is not `DISABLED`, and
`TenantIsolationLookupFailedAlarm` only when `TenantIsolationMode` is `Strict`. The other
twenty-six are unconditional. The table groups them by what they detect:

| Alarm | What it detects |
|---|---|
| `WorkflowErrorsAlarm`, `WorkflowTimeoutsAlarm`, `SlowExecutionsAlarm` | Step Functions `ExecutionsFailed` above `ErrorThreshold` (default 1), any `ExecutionsTimedOut`, and `ExecutionTime` above `ExecutionTimeThresholdMs` (default 300000) |
| `DocumentQueueDLQAlarm`, `WorkflowTrackerDLQAlarm`, `QueueSenderDLQAlarm`, `DataMartRollupDLQAlarm` | Any visible message on a dead-letter queue |
| `DocumentQueueStalledAlarm` | A metric-math expression that fires only when the oldest message exceeds `QueueStalledAgeThresholdSeconds` (default 1800) *and* zero messages left the queue over six consecutive five-minute periods — a queue that is not draining, as distinct from one that is merely deep |
| `QueueProcessorErrorsAlarm`, `ConcurrencyCounterDriftAlarm`, `ConcurrencyCounterUnderflowAlarm`, `ConcurrencyDecrementFailedAlarm`, `ConcurrencyCounterNegativeAlarm`, `StaleOutputPurgeFailedAlarm` | Lambda errors on the queue processor; a concurrency counter that has drifted from the true running-execution count across three periods; the counter being asked to release a slot it did not hold, which means either the same terminal execution or the same queued message was processed twice; a hand-back whose counter write *raised* rather than being refused, which both callers log and continue past by design and which therefore leaks a slot with nothing else moving; the counter actually going negative, which raises the effective concurrency ceiling by that much and costs money silently; and a failed stale-output purge, after which a document can carry text from a previous document of the same name |
| `AssessmentConfidenceUnavailableAlarm` | `ConfidenceUnavailableThreshold` (default ten) or more document sections degraded to "no confidence scores" in fifteen minutes. This is the first of several alarms here that watch a *successful* outcome — the row below and the agent-transcript row are the others — and the reason it has to exist: a deterministic confidence-model failure keeps the extraction and degrades the section rather than failing the document, so a systemic confidence failure produces no failed executions and nothing else on this list moves. It alarms on volume rather than on the first occurrence because one degraded section is an expected, self-limiting outcome |
| `PrefixMappingLookupFailedAlarm`, `PrefixMappingUnresolvableAlarm`, `PrefixMappingRejectedAlarm`, `AttributeMappingLookupFailedAlarm` | A config prefix mapping — which assigns a Configuration Profile to everything arriving under an S3 prefix — either could not be read, names a Configuration Profile that does not exist, or is persistently refusing documents. The first watches a successful outcome, like the row above: the documents succeed, so nothing else on this list moves, while no mapping was applied to them (each carries a warning processing issue saying so). The second fires on the first document refused because its mapping's profile is missing. Resolution deliberately fails open rather than halting ingest for the whole deployment, which is precisely why the metric needs an alarm. ⚠️ A mapping's *pinned revision* going missing is **not** among the conditions detected: the ingest-time existence check is on the profile only, and such a document fails downstream when the configuration is loaded instead. The third alarm is the feature working unless it is sustained, so it alarms on volume rather than on the first occurrence. `AttributeMappingLookupFailedAlarm` is the first alarm's counterpart for [attribute mappings](configuration-profiles.md): the attribute mappings could not be read for a document that has attributes, and it was routed as if none existed |
| `AttributeIndexSettingsLookupFailedAlarm`, `AttributeLookupSyncFailedAlarm` | A document was processed without its [attribute lookup](document-attributes.md#looking-documents-up-by-attribute) entries: the stack's indexed attribute keys could not be read, or the document's lookup items could not be written. Both watch a successful outcome, like the rows above — the document is processed, and it is simply missing from attribute lookups until a reprocess from the beginning or a backfill re-syncs it — so each fires on the first occurrence |
| `AgentTranscriptMessageDroppedAlarm`, `AgentTranscriptDrainIncompleteAlarm` | Ten or more agent conversation messages, in fifteen minutes, either dropped from the stored transcript or left behind by the bounded drain at an agent's close. Like the row above, both watch an outcome the agent itself reports as success — the user gets their answer and the workflow completes; what is at risk is an entry in the transcript the analytics UI replays. They are two alarms because they license different conclusions: a dropped message is gone (contention beyond what the bounded retry absorbs, or reads that keep failing), whereas an unfinished drain leaves a write that was never cancelled and often commits when the execution environment is next thawed |
| the seven `<stack>-malware-*` alarms | Amazon GuardDuty found malware; a run of documents could not be scanned; a verdict was undeliverable; verdicts arrived and were not applied; a refused `/Jobs` file could not be recorded as terminal, which leaves its batch reporting `IN_PROGRESS` with that metric as the only signal; or — the one the others are blind to — documents are held with **no** verdict applied at all, meaning ingest has stopped. All conditional on `MalwareScanning`, so absent from a default deployment. The detection and job-finalize alarms fire on a single event, because one infected upload is an incident rather than a rate and one unrecorded refusal is one permanently stalled batch; the rest have thresholds or long windows, because a password-protected file and a re-uploaded filename are ordinary occurrences and only a sustained pattern is a signal. See [malware-scanning.md](./malware-scanning.md) |
| `TestRunSweepUnclassifiedStatusAlarm` | A Test Studio document carries an `EvaluationStatus` that the run-status derivation in `idp_common.testrun_status` does not classify. An unclassified value counts as still-evaluating, so every run holding such a document is held short of a terminal status indefinitely — the failure that reached users twice in one release cycle, each time found by a report rather than by the stack. `Sum` of `TestRunsUnrecognisedEvalStatus` over an hour, above zero. `TreatMissingData: notBreaching`, the opposite choice from `DataMartRollupAbsenceAlarm` below: there the absence of data points *is* the outage, whereas the sweep publishes a sample every five minutes and a stack with no test runs legitimately reports zero |
| `DataMartMigrationStateMachineFailureAlarm`, `DataMartRollupAbsenceAlarm` | A data-mart migration state-machine execution ended in `FAILED`/`TIMED_OUT`/`ABORTED` — the migration did not complete cleanly and the SSM marker will not have advanced to `state=completed`, so scheduled rollups defer until an operator investigates; and, separately, four consecutive one-hour windows with zero rollup Lambda invocations — the class of failure where a redeploy dropped the EventBridge schedule from the stack, which the DLQ alarm cannot see because that fires on failures, not absences |

Two `AWS::CloudWatch::Dashboard` resources are created: one in `template.yaml` covering
ingestion, queue depth, the concurrency counter and workflow outcomes, and one in
`patterns/unified/template.yaml` covering the per-service processing steps. See
[Monitoring](./monitoring.md).

Distributed tracing is instrumented, not merely recommended: 27 Lambda functions
across the two main templates — 10 in `template.yaml` and 17 in
`patterns/unified/template.yaml` — plus both state machines trace, and seven of the eight
optional `feature-platform/` extension templates set `Tracing: Active` in their `Globals`
section (`seller-entitlement-service` is the exception). In the two main templates the
mode is `!If [EnableXRayTracingCondition, Active, PassThrough]` rather than a literal, so
the single `EnableXRayTracing` parameter — default `true` — turns the whole stack's
tracing on or off; `scripts/tests/test_xray_tracing.py` fails a function that hardcodes it
instead. The extension templates are deployed independently, with their own parameters,
so that switch does not reach them. Note the boundary: the REST API stage does not enable
X-Ray, so an API-initiated call is traced from the Lambda inward rather than from the edge.

Logging verbosity is a single deploy-time parameter. `LogLevel` defaults to `WARN` and
applies across the Lambda functions and the API stage. Every function in the main stack
and its nested stacks takes its `LOG_LEVEL` from it, and none of their code fixes a level
of its own; `scripts/tests/test_lambda_log_level.py` asserts both, per function.
`scripts/tests/test_log_level_default.py` pins that default so it cannot silently regress
to `INFO`, because at `INFO` the accelerator can write presigned URLs, document contents
and PII into CloudWatch Logs. That gate accounts for every template in the tree declaring a `LogLevel` parameter,
discovered rather than listed: each one is either enforced at `WARN` or named in an
exemption with a recorded reason, so a new template cannot appear outside both.

Two exceptions to know about if you install extensions. The five catalog features
(`pii-anonymizer`, `idp-data-generator`, `confbench-testset`, and the two samples) pin
`LogLevel: INFO` in their own `feature.yaml`, which the console install flow passes
explicitly — so an installed extension logs at `INFO` regardless of what the host stack
is set to, and you should lower it on the extension's own stack for production. And
`idp-feature-cli deploy` passes the parameter only when `--log-level` is given, so pass
it there rather than relying on the manifest.

**Raise it deliberately, and lower it again.** Above `WARN`, handlers across the
solution log their invocation events. Known-sensitive keys are redacted before an event
is written — tokens, credentials and identity claims, by a single shared denylist
(`idp_common.utils.log_sanitizer`) that every handler either imports or carries a
byte-identical copy of — but a denylist cannot anticipate what a caller puts in a
free-text field, so an event can still carry document content or caller-supplied text.
That is exactly what makes `INFO` and `DEBUG` useful for diagnosis, and what makes them
unsuitable as a steady state.

So treat raising the level as scoped and temporary: raise it for a specific
investigation, gather what you need, and set it back to `WARN`. Note that the data written
while it was raised persists for the log group's whole retention period, so lowering the
level does not undo it. `LogRetentionDays` and the CMK-encrypted log groups described
above bound that exposure; the level is what creates it.

Be aware of what that safe default costs you in observability. The REST API stage's
structured JSON access log — which carries the authorizer status, WAF response code and
integration latency, and is the only thing that diagnoses a request rejected before it
reaches a resolver — is gated on `LogLevel` being `INFO` or `DEBUG`, so on a default
deployment it is **off**, as are the gateway's ERROR-level execution logs and the
per-stage progress lines. See
[Monitoring](./monitoring.md#loglevel--what-warn-turns-off). `LogRetentionDays` defaults
to 30 days.

Automated testing exists at several tiers and is described in full in
[Testing](./testing.md). Tests that call real AWS services carry the `@pytest.mark.integration` marker and
run with `make test-integration-all`. They call models and OCR directly and deploy
nothing, and they run nightly in their own GitLab job rather than on pull requests
([Testing](./testing.md#the-integration-marked-tier-runs-nightly-on-gitlab-and-on-no-merge-request)).
The suite that deploys a whole stack and processes documents through it is a
separate one, the [integration smoke suite](./testing.md#5-integration-smoke-suite-ci-only). Repeatable accuracy,
latency, token and cost measurement across a matrix of document sizes and configurations
is in `benchmarks/`, with sample documents in `samples/`.

### Review checklist

| Review item | Your comment | Owner | Date |
|---|---|---|---|
| Is an operator address subscribed to `AlertsTopic`, and has the subscription been confirmed? Who receives it out of hours? | | | |
| Have you tuned `ErrorThreshold`, `ExecutionTimeThresholdMs` and `QueueStalledAgeThresholdSeconds` to your document mix, or are you running the defaults? | | | |
| Is `LogLevel` still `WARN` or `ERROR` in this deployment? If it was raised to `INFO` or `DEBUG` for troubleshooting, was it lowered again? | | | |
| Does `LogRetentionDays` meet your retention obligation, and have you set retention on the custom-resource log groups that keep CloudWatch's indefinite default? | | | |
| Do you accept that the REST API stage is not X-Ray traced, or do you need to add stage tracing? Is `EnableXRayTracing` set the way you want it? It defaults to `true` and controls the Lambda functions as well as the state machines, so it is also the X-Ray cost lever. | | | |
| At the default `LogLevel=WARN` the API access log is off. Do you accept that, or do you need request-level API telemetry enough to raise the level and accept the PII exposure that comes with it? | | | |
| Who owns the runbook for a stalled queue, and has `DocumentQueueStalledAlarm` been exercised at least once? | | | |
| How do you validate a configuration change before it reaches production — the integration suite, the `benchmarks/` harness against your own corpus, or a separate stack? | | | |
| Do you deploy through a pipeline, and does an upgrade go to a non-production stack first? | | | |

## 2. Security

### What the solution implements

**Data protection at rest.** A single customer-managed KMS key,
`CustomerManagedEncryptionKey`, with `EnableKeyRotation: true`, encrypts the DynamoDB
tables, the S3 buckets via SSE-KMS, the SNS topics and the CloudWatch log groups. It is
referenced from the parent template and passed into the nested stacks, so there is one
key to audit and one key policy to review. A new stack can use a key of your own
instead: set `CustomerManagedKmsKeyArn` when the stack is created, and the stack
creates no key and uses the supplied one in the same places (see
[Customer Managed KMS Key](./customer-managed-kms-key.md)). The key the stack creates
carries `DeletionPolicy: Retain`, so deleting the stack keeps it, and the retained
buckets it encrypts stay readable until you schedule it for deletion.

**Untrusted input at the ingest boundary.** Every document comes from outside the
solution, and two different controls cover two different parts of that. Bedrock
Guardrails (`BedrockGuardrailId`) inspect the text sent to and returned by a
model, which is where prompt injection lives. They do not read the uploaded file,
so a weaponized PDF or Office document — payload in the file structure, not the
extracted text — is invisible to them. The optional `MalwareScanning` parameter
covers that second part by gating ingest on an Amazon GuardDuty Malware
Protection verdict, before any execution starts; it is `DISABLED` by default, and
its detection is signature, YARA and ML based with no behavioural analysis. See
[malware-scanning.md](./malware-scanning.md).

**Data protection in transit.** 38 resource policies deny requests where
`aws:SecureTransport` is false, and there is no exception: in `template.yaml`, all
thirteen S3 bucket policies and all seventeen SQS queue policies carry the deny, plus one
further queue policy in `patterns/unified/template.yaml`, the two bulk-review queue
policies in `nested/api-resolvers/template.yaml`, two in the optional
`feature-platform/idp-data-generator/` extension and the two bucket policies of the
optional `feature-platform/pii-anonymizer/` extension. Those are *declared* policies; three of
the seventeen are conditional, so the number a given stack actually has is lower — a
default deployment without the optional extensions has 30, gaining the malware
verdict DLQ's policy when `MalwareScanning` is enabled, the workflows engine bucket's
when `EnableWorkflows` is, and the job-tracker and post-processing DLQ policies with
their own features. All thirteen buckets also set
`PublicAccessBlockConfiguration`, and thirteen send server access logs to the logging
bucket.

**Who can get an account.** One parameter decides this, and it is easy to miss.
`AllowedSignUpEmailDomain` defaults to the empty string, which leaves the pool's
`AdminCreateUserConfig.AllowAdminCreateUserOnly` at `true`: self-registration through the
web UI is closed and an administrator has to create every user. Setting the parameter to a
domain — or a comma-separated list of them — flips that flag to `false` and turns on public
self-registration for anyone holding an address at those domains. The six
`AWS::Cognito::UserPoolGroup` resources (five roles and the `PiiRevealer` permission) are not assigned automatically, so a user who
registers that way starts in no group at all; read that together with the authorization
paragraph below, because a user in zero groups still reaches every operation declared
`groups: ANY`. Leave the default unless you intend open sign-up, and if you do set it, make
sure the domain is one you control.

**Authentication and authorization.** The web UI signs in against a Cognito user pool
whose password policy requires a minimum length of 8 with lowercase, uppercase, numeric
and symbol characters. The UI calls an API Gateway REST API — `HttpApi` in
`nested/api-resolvers/template.yaml`. All application traffic goes through one route,
`POST /op/{field}` (`HttpApiMethod`), which is guarded by a `COGNITO_USER_POOLS`
authorizer (`HttpApiAuthorizer`) validating the same JWT the browser holds and is then
dispatched to per-operation resolver Lambdas. That is not the only method on the API,
though. `HttpApiOptionsMethod` is an ordinary unauthenticated CORS preflight, and in
API Gateway hosting mode two further `AuthorizationType: NONE` methods —
`WebUIRootMethod` (`GET /`) and `WebUIProxyMethod` (`GET /{proxy+}`), both conditional on
`ServeWebUI` — serve the React bundle over the same stage, deliberately and with no
JWT, because the browser has no token until the app has loaded. The root answers only a
302 to `index.html` on the same stage, and the proxy serves `index.html`, the hashed
assets and `runtime-config.json` from the Web UI bucket. Those routes serve static files
only; see
[API Gateway Hosting](./apigateway-hosting.md).

Authorization on the `/op` route is not uniform, and the difference matters when you
classify your data. `scripts/api_rbac_expectations.yaml` is the declared source of truth
for it and `make api-test-static` fails if the code and that file drift apart. It covers
249 operations. 239 of them require Cognito group membership and 2
(`updateDiscoveryJobStatus`, `updateAgentJobStatus`) are reachable only by IAM
principals, rejecting every Cognito caller. 28 of those accept any assigned group
rather than a named subset — they are declared `ANY_GROUP`, which the build resolves into
the full list of role groups `template.yaml` creates, so what they refuse is a caller an
administrator has not placed in any group. That set is every document read
(`getDocument`, `listDocuments`, `listDocumentsByDateRange`, `getDocumentCount`,
`listDocumentVersions`, `getDocumentVersion`, `compareDocumentVersions`,
`listDocumentHistory`, `getStepFunctionExecution`, `getFileContents`, `getFilePresignedUrl`,
`getFilePresignedUrls`, `queryKnowledgeBase`) except `listDocumentsDateHour` and
`listDocumentsDateShard`, which are for Admin, Author and Annotator because their raw
index rows include Test Studio run documents, the chat transcript read
`getChatMessages`, the processing-breaker badge `getCircuitBreakerStatus` (whose
`lastError` carries the pausing administrator's email address after a manual pause), and
three mutations (`deleteAgentJob`, `deleteChatSession`, `sendChatDocumentMessage`), and
the eight Inbox operations (`listInboxMessages`, `getInboxUnreadCount`,
`getInboxPreferences`, `markInboxMessages`, `markAllInboxMessagesRead`,
`deleteInboxMessages`, `clearReadInboxMessages`, `updateInboxPreferences`), each scoped
to the caller's own messages. The document reads include the ones that return no extracted
value themselves, because an object key, a section's `s3://` URI, a state machine execution
ARN and a model-written description of a page's contents are each a step of one chain that
ends in extracted data, and that chain was measured composing end to end for a caller in no
group.

The remaining 8 are declared `groups: ANY`, which that file defines as any authenticated
Cognito user — including one in no group, which self-service sign-up produces when you set
`AllowedSignUpEmailDomain`. Two of those 8 narrowed further, by record ownership —
`getMyProfile` returns only the caller's own row, resolved from their token claims with no
argument, and `listChatSessions` can only address the caller's own DynamoDB partition. The
other 6 are not, so a valid session is the whole check: `getLatestPublishedVersion` (the
published release number, which is public), the two fine-tuning job reads and the three
feature-platform reads (`listInstalledFeatures`, `listCatalogFeatures`,
`checkFeatureEntitlement`) — so they disclose a public version number, what models this
deployment has trained and what optional features it has installed or is entitled to,
rather than anything derived from a document.

Two caveats on what the group floor does and does not buy you. It is a check on *who may
ask*, not on *which document they may read*: a Viewer may read any document a Viewer can
see, so if your documents need to be private to their submitter or to a tenant, group
membership is the wrong axis and no setting of these declarations fixes it. And the
per-document control that does exist is the configuration-profile axis, not ownership —
the object-read operations resolve the document that owns the requested key and match its
`ConfigVersion` against the caller's `allowedConfigVersions`, which refuses a scoped
caller a document outside their profiles and, because scoping is opt-in per user, refuses
an unscoped caller nothing. Decide against your own data classification whether "any
onboarded user may read any document in their profiles" is the posture you need.

**The declarations above now govern the bytes as well as the API.**
`CognitoIdentityPoolSetRole` attaches a single `authenticated` role and declares no role
mappings, so group membership plays no part in which role a signed-in user assumes —
which is why that role, `CognitoAuthorizedRole`, is held identically by every signed-in
user, group or no group. It grants **nothing** on the Input and Output buckets, **no**
`s3:GetObject`, `s3:GetObjectVersion` or `s3:ListBucket` on any bucket at all, and **no**
KMS action; its two inline policies are the pair `lambda:InvokeFunctionUrl` and
`lambda:InvokeFunction` on the chat-streaming function, and `ssm:GetParameter` on
the UI's settings parameter, and `scripts/tests/test_browser_s3_grants.py` fails
if an S3 statement returns to it. A
caller refused `getFileContents` therefore cannot read the object another way: the web UI
asks `getFileContents`, `getFilePresignedUrl` or `getFilePresignedUrls` for every document
byte it displays, including the file viewer, the page thumbnails, the page-image viewer
and the document export, and all three run the bucket allow-list in `_validate_bucket()`,
the per-user key scope and the per-document profile check in
`nested/api-resolvers/src/lambda/get_file_contents_resolver/index.py` before any S3 call.
The buckets the per-user scope axes partition — Configuration and Test Set — are likewise
absent from that role, so `allowedConfigVersions` and `allowedTestSets` cannot be read
around. Note that the grant did not disappear so much as move: the resolver's own role
holds the broad read, which makes that one function the component whose compromise yields
every document. See [RBAC](./rbac.md), and
[Identity Pool group scoping](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/planning/identity-pool-group-scoping-plan.md)
for the options that were weighed and which was taken.

The API Gateway REST transport replaced AWS AppSync entirely — there are no
`AWS::AppSync` resources in any template — see
[AppSync to REST migration](./migration-appsync-to-rest.md).

**Web application firewall.** The optional `ApiWafWebACL` is a REGIONAL WAFv2 WebACL
associated with the REST API stage. It is created only when `WAFAllowedIPv4Ranges` is
changed from its `0.0.0.0/0` default; its default action is `Block` and its single rule
allows the IPv4 ranges you supply. It is an IP allow-list, not a managed rule set: no AWS
Managed Rules, rate-based rules or bot control are configured. In CloudFront hosting mode
the distribution has no WebACL of its own. See
[API Gateway Hosting](./apigateway-hosting.md).

**IAM governance.** `PermissionsBoundaryArn` is an optional parameter (default empty)
threaded into every IAM role in the parent template, `patterns/unified/`,
`nested/api-resolvers/`, `nested/bedrockkb/`, `nested/multi-doc-discovery/` and the
feature-platform templates, so an organization whose SCPs mandate a boundary on all roles
can supply one at deploy time. `scripts/tests/test_iam_privilege_escalation.py` guards the
runtime role surface against privilege-escalation regressions.

Resource scoping is a separate question from boundaries, and it is the weaker of the two
here. Counting across the 17 templates that make up the solution, its optional
extensions and the example IAM roles, 169 IAM policy statements are written against `Resource: "*"` — 58 in
`template.yaml`, 40 in `patterns/unified/template.yaml`, 6 in
`nested/multi-doc-discovery/template.yaml`, and the remainder in the other nested stacks,
`iam-roles/` and `feature-platform/`. A large share of them are unavoidable, because the
API being called accepts no resource ARN: `cloudwatch:PutMetricData` alone accounts for 44
of them, and the X-Ray read actions, `textract:DetectDocumentText`,
`textract:AnalyzeDocument`, `states:SendTaskSuccess` and `lambda:CreateEventSourceMapping` (which the workflows stack conditions on the function it maps to) are account-scoped in the same way. The rest have not been
audited statement by statement, so treat the number as a surface to review rather than as a
count of findings. A permissions boundary is the practical lever for narrowing whatever you
find without editing every policy, which is why the two belong in the same review.

**Content safety.** Bedrock Guardrails are supported but bring-your-own and off by
default: supply the id and version of a guardrail you created via `BedrockGuardrailId`
and `BedrockGuardrailVersion` (`BedrockGuardrailId` defaults to empty, which is what keeps
Guardrails off; `BedrockGuardrailVersion` defaults to `DRAFT`) and every Bedrock and
Knowledge Base call routes through it, including
[Automated Reasoning Checks](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning-checks.html)
if your guardrail enables them.

**Network isolation.** Setting `DeployInVPC=true` places every Lambda function
in a VPC you supply, which is a prerequisite for `ApiGatewayVisibility=PRIVATE`. A
reference interface-endpoint stack is provided in `scripts/vpc-endpoints.yaml`. See
[Private Network Deployment](./deployment-private-network.md).

**Security in the build.** Two independent gates run in both CIs. `make srt-scan` runs
on every GitHub pull request (`.github/workflows/security-checks.yml`) and every GitLab
push and merge request (`fast_checks`). `make dep-audit` runs nightly on `develop` and
on a pull request, merge request or push that touches a dependency file, the
allowlist or the audit itself (`.github/workflows/dep-audit.yml`, and `fast_checks` on
GitLab), so a newly published advisory is reported within a day without turning
unrelated changes red. `make srt-scan` runs the Sample Security Review Tool for code and
infrastructure findings and fails on high-priority findings. `make dep-audit` matches
every pinned Python and Node dependency against the OSV database and fails on HIGH or
above — SRT's SBOM stage inventories dependencies but does no vulnerability matching, so
the two are not redundant. Triaged, unreachable advisories are recorded with a
justification in `scripts/security/dep_audit_allowlist.json`.

### Review checklist

| Review item | Your comment | Owner | Date |
|---|---|---|---|
| Who is allowed to create an account? Is `AllowedSignUpEmailDomain` still empty, keeping sign-up administrator-only, and if you have set it, do you control every domain listed? A self-registered user is in no group, so the API refuses them every document-content operation — and `CognitoAuthorizedRole` reaches **no** bucket, so there is no direct read left for them either, whatever object key they arrive with | | | |
| Is MFA enabled on the Cognito user pool? The pool sets no `MfaConfiguration`, so a default deployment has it off | | | |
| Do you accept that the 6 `groups: ANY` operations carrying no ownership or scope check are reachable by any authenticated user, including one in no group? They are a public version number, the two fine-tuning job reads and the three feature-platform reads — nothing derived from a document. Separately: every document read now goes through a resolver, so the question to answer is not who can reach S3 directly but **which documents an onboarded user may read**. A caller holding any group whose `allowedConfigVersions` is unset reads any document's bytes through `getFileContents` / `getFilePresignedUrl` / `getFilePresignedUrls`; one with a scope set is refused a document outside their profiles. Document ownership is not modelled, so that is the whole of the per-document boundary. Does it meet your data classification? | | | |
| Have you restricted `WAFAllowedIPv4Ranges`, and if the API is reachable from the internet, have you added AWS Managed Rules and a rate-based rule beyond the IP allow-list? | | | |
| Have you supplied a `PermissionsBoundaryArn`, and does your organization require one? | | | |
| Is the 123-statement `Resource: "*"` surface acceptable under your service control policies, and have you reviewed the statements that are not forced by an account-scoped API? | | | |
| Have you created a Bedrock Guardrail and set `BedrockGuardrailId` / `BedrockGuardrailVersion`, or accepted running without content policy enforcement? | | | |
| Are uploaded files scanned for malware before the pipeline reads them? `MalwareScanning` defaults to `DISABLED`, so by default any file in the input bucket is fetched by OCR, rendered to images and sent to Bedrock. Note that Bedrock Guardrails do **not** cover this — they inspect model text, not the file. If you enable it, have you decided what happens to a document GuardDuty cannot scan (`AllowUnscannableDocuments`, default fail-closed), and do you accept that the detection is signature/heuristic-based with no behavioural analysis? See [malware-scanning.md](./malware-scanning.md) | | | |
| Have you reviewed the `CustomerManagedEncryptionKey` key policy, and do you need a key you manage outside the stack instead? | | | |
| Is CloudTrail enabled in this account and region, and where does the trail go? No template creates one | | | |
| Is the deployment path a delegated CloudFormation service role from `iam-roles/cloudformation-management/`? If so, who has reviewed its permissions and who can assume it? | | | |
| Does your document data classification require `DeployInVPC=true` and `ApiGatewayVisibility=PRIVATE`, or VPC endpoints for Bedrock, Textract and S3? | | | |
| In CloudFront hosting mode, have you attached a custom domain with an ACM certificate, enforced TLS 1.2 or greater, set security response headers, and considered a GLOBAL-scope WebACL in us-east-1? | | | |
| Have you reviewed what appears in the log groups at your chosen `LogLevel`, given that the documents processed may contain PII? | | | |
| Do you need [Amazon Macie](https://docs.aws.amazon.com/macie/latest/user/what-is-macie.html) on the input and output buckets to discover and classify sensitive data? Macie is decoupled and needs no change to the accelerator | | | |
| Who reviews the SRT and dependency-audit findings on your fork, and is each check a required status check on your default branch? | | | |

## 3. Reliability

### What the solution implements

**Retry posture.** The state machine definition in
`patterns/unified/statemachine/workflow.asl.json` contains 24 `Retry` blocks and 10
`Catch` blocks. Retries target the transient Lambda error classes
(`Lambda.ServiceException`, `Lambda.TooManyRequestsException`, `Lambda.SdkClientException`,
`Lambda.AWSLambdaException`, `Lambda.Unknown`) plus `States.Timeout`, with `MaxAttempts`
as low as 1 where a timeout is deterministic rather than transient and up to 8 for a
transient service error, initial intervals of 2 to 10 seconds and `BackoffRate`
between 2 and 2.5. Independently of Step Functions, the Bedrock client in
`lib/idp_common_pkg/idp_common/bedrock/client.py` applies its own ladder —
`DEFAULT_MAX_RETRIES = 7`, an initial backoff of 2 seconds and a cap of 300 seconds — for
throttling and service errors. The two ladders compose, so a single document can absorb
many model invocations before it fails; that is what makes the cost review item in the
Cost Optimization pillar a real question rather than a formality.

**Dead-letter queues.** Almost every SQS consumer has a DLQ — the exception is
`TestResultCacheUpdateQueue`, which carries no `RedrivePolicy` — and the queues that do
have one set a `maxReceiveCount` chosen for the work they hold. Exactly four queues declare
a redrive policy:

| Queue | `VisibilityTimeout` | `maxReceiveCount` | Retry window before a message is parked |
|---|---|---|---|
| `DiscoveryQueue` | 900s | 1000 | roughly 250 hours |
| `DocumentQueue` | 60s | 500 | roughly 8 hours |
| `TestFileCopyQueue` | 900s | 3 | roughly 45 minutes |
| `TestSetFileCopyQueue` | 900s | 3 | roughly 45 minutes |

The retry window is the product of the two columns and is an upper bound: it is how long a
message can keep being redelivered, not how long processing actually takes. Note what is
*not* in that table. The workflow tracker has no SQS redrive policy at all —
`WorkflowTrackerDLQ` is the Lambda `DeadLetterQueue` target of the `WorkflowTracker`
function, so it receives an asynchronous invocation that Lambda has already retried twice,
which is a different and far shorter mechanism than five hundred queue redeliveries. The
other queues named `...DLQ` work the same way: `QueueSenderDLQ`, `JobTrackerDLQ` and
`PostProcessingDecompressorDLQ`, plus `BDACompletionFunctionDLQ` in
`patterns/unified/template.yaml`, are Lambda dead-letter targets, and `DataMartRollupDLQ`
is an asynchronous-invocation `OnFailure` destination capped at
`MaximumRetryAttempts: 2`. So when you plan a redrive procedure, check which of the two
mechanisms parked the message: only the four queues above are governed by
`maxReceiveCount`. Four of the alarms watch DLQs for any visible message.

**Circuit breaker.** An opt-in circuit breaker for Bedrock outages is available via
`CircuitBreakerEnabled` (default `"false"`). When enabled, `BedrockServiceOutageAlarm`
notifies `CircuitBreakerTopic`, which invokes `CircuitBreakerManagerFunction` to pause
admission of new workflows; an EventBridge rule runs the manager every five minutes so
recovery timeouts always converge rather than requiring a manual reset. While the breaker
holds messages without deleting them, `DocumentQueueStalledAlarm` also fires and then
clears on its own — expected behavior, not a second fault. See
[Circuit Breaker](./circuit-breaker.md).

**Decoupling and fault isolation.** SQS queues buffer ingestion from processing, so a
downstream failure or a Bedrock throttle backs up in a queue rather than dropping work.
The nested-stack split keeps a pipeline change from touching the ingestion, tracking and
UI resources. It is also what buys room to grow: `template.yaml` declares 401 top-level
resources against CloudFormation's hard limit of 500 per stack, so if you plan to extend
the solution through the `feature-platform/` mechanism, that remaining budget is the number
to watch, and a new extension is better added as its own nested stack than as more
resources in the parent.

**Durable state.** All thirteen S3 buckets have versioning enabled. Fourteen of the sixteen
DynamoDB tables a default deployment creates have point-in-time recovery enabled. Those
sixteen are fourteen in `template.yaml`, one in `patterns/unified/template.yaml` and one in
`nested/api-resolvers/template.yaml`. Both exceptions are deliberate and both hold
ephemeral state: `ConcurrencyTable` holds a single admission counter that is reconciled
from the true running-execution count rather than restored, and
`ChatDocumentSessionsTable` holds the document-chat ownership records written before
`ChatSessionOwnersTable` existed, under a short TTL, and is no longer written. Counting the
optional stacks, the `feature-platform/` extensions and the workflows stack
(`EnableWorkflows`), raises the total to twenty-nine tables. Twelve of the thirteen optional
tables have point-in-time recovery enabled; the exception is the PII Anonymization
extension's token vault, which maps tokens back to the values they replaced and has none so
that an expired value cannot be restored from a backup.

### Review checklist

| Review item | Your comment | Owner | Date |
|---|---|---|---|
| Have you defined an explicit RTO and RPO for document processing, and does one of the strategies below meet them? | | | |
| Have you enabled `CircuitBreakerEnabled`, or accepted that a Bedrock outage will drive the retry ladders to exhaustion? | | | |
| Who monitors the dead-letter queues, and what is the procedure for redriving a parked document? | | | |
| Have you tested restoring a document from S3 version history and a table from point-in-time recovery, rather than assuming both work? | | | |
| Do you accept no point-in-time recovery on `ConcurrencyTable` and `ChatDocumentSessionsTable`, given that both hold ephemeral state that is reconciled or re-created rather than restored? | | | |
| Are the composed retry ladders — up to 8 Step Functions attempts over up to 7 Bedrock client retries — acceptable for your latency budget and your spend ceiling? | | | |
| Have you confirmed your chosen Bedrock models, Textract, and any Bedrock Data Automation projects are available in every region you intend to fail over to? | | | |
| Have you rehearsed the recovery procedure end to end, and when? | | | |

### Disaster Recovery

The capabilities above form the foundation of a DR strategy but do not by themselves
constitute one, because nothing in the stack replicates data across regions.

- **Durable, versioned storage**: all S3 buckets have versioning enabled, so objects
  survive accidental overwrite or deletion and prior versions can be recovered.
- **Point-in-Time Recovery**: fourteen of the sixteen DynamoDB tables a default deployment
  creates can be restored to any second within the retention window. The two without it are
  `ConcurrencyTable`, whose admission counter is reconciled from the true
  running-execution count rather than restored, and `ChatDocumentSessionsTable`, whose
  per-session chat-ownership records sit under a short TTL. Neither holds document data, so
  neither is on the recovery path for the documents you process.
- **Infrastructure as Code**: the whole stack can be re-provisioned in another account or
  region from source.
- **Stateless compute**: Lambda and Step Functions hold no durable state, so recovery is
  restoring S3 and DynamoDB plus redeploying the templates.
- **Lifecycle rules**: twelve of thirteen buckets carry lifecycle rules, most keyed to
  `DataRetentionInDays` (default 365), with the MCP temp bucket at 7 days and the logging
  bucket at 180. Objects deleted by a lifecycle rule are gone from the DR picture too, so
  align retention with your RPO.

**Choosing a strategy.** The right approach depends on the RTO and RPO you recorded in
the checklist above:

- **Backup and restore** (lowest cost, higher RTO): rely on S3 versioning and DynamoDB
  PITR within a region. For cross-region protection, enable
  [S3 Cross-Region Replication](https://docs.aws.amazon.com/AmazonS3/latest/userguide/replication.html)
  on the document and configuration buckets and use
  [DynamoDB backups](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Backup-and-Restore.html)
  (optionally via [AWS Backup](https://docs.aws.amazon.com/aws-backup/latest/devguide/whatisbackup.html))
  copied to a DR region, then redeploy the stack there when needed.
- **Pilot light or warm standby** (lower RTO, higher cost): pre-deploy the stack in a
  second region and replicate continuously with S3 CRR and
  [DynamoDB global tables](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GlobalTables.html).
  Fail over by redirecting ingestion to the standby region's input bucket.
- **Multi-region active/active**: independent stacks behind a routing layer. Lowest
  RTO/RPO, most operational and cost complexity, and it requires that your models and any
  Bedrock Data Automation projects exist in every target region — see
  [EU Region Model Support](./eu-region-model-support.md) for how region-specific model
  availability actually behaves.

## 4. Performance Efficiency

### What the solution implements

**Admission control.** Throughput is bounded deliberately rather than left to Lambda's
account concurrency. `MaxConcurrentWorkflows` (default 100, `MinValue: 1`, no maximum)
caps concurrent Step Functions executions. The queue processor in
`src/lambda/queue_processor/index.py` increments a counter row in `ConcurrencyTable` under
a DynamoDB `ConditionExpression` of `active_count < :max`, so the cap is enforced
atomically rather than by an approximate read. Because a counter that leaks would pin the
system at zero admission permanently, the processor also reconciles the counter against
the true running-execution count and `ConcurrencyCounterDriftAlarm` fires when a suspected
leak persists across three periods. See [Capacity Planning](./capacity-planning.md).

**Asynchronous, buffered processing.** SQS decouples ingestion from processing so that a
burst of uploads becomes queue depth rather than throttling, and Step Functions map states
parallelize per-page and per-section work within a document.

**Model-aware sizing.** Shard and batch sizes for classification, extraction and
confidence scoring are derived from the selected model's context and output limits in
`config_library/model_config_limits.yaml` rather than being fixed, so changing the model
changes the work partitioning without a separate tuning pass.

**Measurement.** The two dashboards and the latency alarms above give the operational
view. For deliberate comparison of configurations, the `benchmarks/` harness measures
completeness, accuracy, confidence calibration, latency, token use and cost across a
document-size and configuration matrix, which is the mechanism for answering "is this
change faster or cheaper" with numbers instead of impressions.

### Review checklist

| Review item | Your comment | Owner | Date |
|---|---|---|---|
| Is `MaxConcurrentWorkflows` sized to your Bedrock and Textract quotas rather than left at 100? An admission cap above your model quota converts a queue into throttling | | | |
| Have you requested Bedrock and Textract quota increases for your expected peak, and do you know the current limits? | | | |
| What is your target end-to-end latency per document, and have you measured it on your own documents rather than the bundled samples? | | | |
| Have you chosen models per document class deliberately, or is every class using the default? | | | |
| For documents with large tables, have you evaluated agentic extraction with table parsing against your accuracy and latency targets? | | | |
| Do you have a baseline `benchmarks/` run against your own corpus to compare future upgrades to? | | | |
| Is your deployment region chosen for model availability and latency to your users, and have you confirmed the models you want exist there? | | | |
| Does queue depth ever reach the point where `DocumentQueueStalledAlarm` fires from capacity shortfall rather than a wedge, and if so is the answer more concurrency or a higher threshold? | | | |

## 5. Cost Optimization

### What the solution implements

**Pay-per-use.** All compute is serverless — Lambda, Step Functions, Textract and Bedrock
on-demand — so an idle deployment costs storage and log retention rather than capacity.

**Per-invocation metering.** Every model and OCR call records a metering row with token
counts, and the reporting path computes an `estimated_cost` per row from
`config_library/pricing.yaml` — cache-aware, so prompt-cache reads and writes are priced
separately from fresh input tokens — and writes it to Parquet for Athena. That makes cost
queryable per document, per document class and per processing step rather than only as a
monthly bill line. See [Cost Calculator](./cost-calculator.md) and
[Reporting Database](./reporting-database.md). Prices in `pricing.yaml` are estimates and
editable, including from the UI, so a private pricing agreement can be reflected.

**Cost attribution.** Bedrock
[Application Inference Profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-create.html)
can tag model invocations for attribution in Cost Explorer; see
[Cost Attribution](./cost-calculator.md#cost-attribution-with-bedrock-application-inference-profiles).

**Storage lifecycle.** Twelve of thirteen buckets carry lifecycle rules, most keyed to
`DataRetentionInDays` (default 365), and `LogRetentionDays` (default 30) bounds log
storage.

**Be clear about the limit of all this.** The instrumentation is a ledger, not a control.
It tells you what a document cost after it was processed. There is no `AWS::Budgets`
resource in any template, no Cost Explorer anomaly monitor, and none of the alarms
is a spend or token-volume alarm. The only ex-ante levers are `MaxConcurrentWorkflows`,
which limits rate rather than spend, and the circuit breaker, which trips on Bedrock
availability rather than on cost. Combined with the composed retry ladders described under
Reliability, a misconfigured document class can generate substantially more spend than
expected before anyone notices, which is why the first two checklist rows below are the
most important in this document.

### Review checklist

| Review item | Your comment | Owner | Date |
|---|---|---|---|
| Have you set an AWS Budget with alerts for this stack's account or cost allocation tag? Nothing in the templates creates one | | | |
| Have you created a CloudWatch alarm on token volume or on the metered cost metric, so that runaway spend is detected in hours rather than at month end? | | | |
| Have you enabled Cost Anomaly Detection for Bedrock and Textract in this account? | | | |
| Have you validated `config_library/pricing.yaml` against your actual rates, including any private pricing agreement? Otherwise every reported cost is off by a constant factor | | | |
| Do you know the cost per document for each of your document classes, and does it match your business case? | | | |
| Have you evaluated cheaper models for the classes where accuracy allows it, rather than using one model everywhere? | | | |
| Is prompt caching effective for your prompts, and have you checked rather than assumed? A prefix below the model's caching minimum is never cached | | | |
| Does `DataRetentionInDays` (default 365) match what you actually need to keep, and have you considered a storage-class transition for older output? | | | |
| Have you applied cost allocation tags so that this workload is separable in Cost Explorer? | | | |

## 6. Sustainability

### What the solution implements

Serverless compute consumes resources only while documents are being processed, so
utilization tracks demand without idle capacity. The concurrency cap and queue buffering
mean work is smoothed rather than run against over-provisioned headroom. Lifecycle rules
on twelve of thirteen buckets and the `LogRetentionDays` default keep stored data from
growing without bound.

Every Lambda function runs on arm64 (AWS Graviton): each is an arm64 container image
built when the release is published, except the image bootstrap's own inline function,
which is arm64 too. The `LambdaArchitecture` parameter is deprecated and ignored, so
there is no x86_64 option to choose.

Region choice is the largest single lever available to you, and it is constrained: the
region must offer the Bedrock models, Textract features and Bedrock Data Automation
projects your configuration uses.

We do not ship a carbon metric. The
[Customer Carbon Footprint Tool](https://docs.aws.amazon.com/help-panel/awsaccountbilling/latest/console/hp-ccft.html)
reports at the account level, so attributing emissions to this workload specifically
requires that you separate it by account or cost allocation tag.

### Review checklist

| Review item | Your comment | Owner | Date |
|---|---|---|---|
| Is your region choice compatible with a lower-carbon region, given the Bedrock and Textract features your configuration requires? | | | |
| Have you archived or expired processed documents you no longer need, rather than relying on the 365-day default? | | | |
| Are you re-processing documents unnecessarily — for example re-running OCR when only the extraction prompt changed? | | | |
| Have you right-sized image preprocessing resolution, which drives both token count and compute? | | | |
| Can you attribute this workload's footprint in the Customer Carbon Footprint Tool, or does it need its own account or tag to be separable? | | | |

## Processing-mode considerations

Since v0.5.0 the solution deploys as a single unified stack containing both processing
modes. The `use_aws_blueprints` configuration flag, set in the UI, selects the path at runtime;
there is no deployment-time pattern selector. See the
[Architecture Overview](./architecture.md) and
[Upgrading to the Unified Pattern](./migration-v04-to-v05.md).

**Blueprint mode (`use_aws_blueprints: true`)** delegates OCR, classification and extraction
to a managed blueprint service — Amazon Bedrock Data Automation or Amazon Textract Insights,
chosen by `blueprint_service` — which reduces the operational surface you own but moves
your throughput ceiling to that service's quotas and your cost model to its per-page
pricing rather than per-token pricing. Review both quotas before committing.

**Pipeline mode (`use_aws_blueprints: false`, the default)** separates OCR on Amazon Textract from
classification and extraction on Amazon Bedrock. You own more configuration — model per
step, prompts, shard sizes, whether agentic extraction is enabled — and correspondingly
more of the cost and accuracy outcome.

> **Note**: the separate Pattern-3 configuration (Textract, a SageMaker UDOP endpoint, and
> Bedrock) was removed in v0.5.0. Custom classification models such as UDOP can be
> integrated through [Lambda Inference Hooks](./lambda-hook-inference.md).

## Recording the outcome

A completed review is a set of filled rows with owners and dates, plus a short list of
the items you decided not to act on and why. The rows that most often turn out to matter
in practice are the ones where a default deployment does nothing at all: nobody
subscribed to the alerts topic, no budget, and MFA off on the user pool. Those three are
worth confirming before the first production document is processed, not at the next
review.

Re-run the checklist on each upgrade of the accelerator. Parameter defaults and the
resources described in this document can change between releases, so an answer recorded
against an earlier version may no longer describe your stack — which is what the date
column is for.
