# Workflows (Preview) — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 1.3 |
| **Last Updated** | 2026-12-28 |
| **Applies to release** | v0.7.1 |
| **Feature** | Workflows preview (`EnableWorkflows=true`, default `false`): workflow definitions (`idp-workflow/1`) and rule sets (`idp-ruleset/1`), compile and activation, cases and their steps, the DMN engine, human tasks as review-queue items, calibration, S3 and SQS triggers, the Workflow API on the stack's REST API and on a SigV4-only IAM API, and workflow service roles registered by extensions or by an Admin |
| **Classification** | Internal |

> **Why this surface has its own prefix.** The workflows stack adds a second API
> (`WorkflowsIamApi`, SigV4 only) with its own principals — extension roles and
> customer systems holding a registered *service role* — and a runtime that
> creates Step Functions state machines from customer-authored definitions. Those
> state machines call a Bedrock model, send messages to customer queues, submit
> documents to the pipeline, read JSON records from the Input bucket and evaluate
> DMN decision models on an Apache KIE engine. Each of those is an entry point, a
> principal or a data path the rest of the corpus does not describe. The host
> controls the workflows stack reuses — the dispatcher's group floor (AUTH.T16),
> review queues (HITL.*) and document processing (PM.*) — are modelled in their
> own documents.

## 1. Feature Overview

- **Deployment.** `EnableWorkflows` (`template.yaml`, default `false`) creates the
  nested stack `nested/workflows/template.yaml` (`WORKFLOWSSTACK`). The DMN engine
  is in a nested stack of its own, `nested/dmn-engine/template.yaml`
  (`DMNENGINESTACK`), which exists whether or not workflows are on. Every workflow
  function, the DMN engine included, is an arm64 container image built when the
  release is published and copied into the stack's image repository at deployment;
  no stack builds anything. Through 0.6.18 the engine was built in the account by
  CodeBuild into an `EngineArtifactBucket`, which an upgrade to 0.7.0 empties so
  that the update can remove it. Because the engine's function and its `live` alias
  are replaced, the `<StackName>-DmnEngineFunctionArn` export changes value, and
  the upgrade is refused at its start while another stack imports it. The workflows
  stack adds
  `WorkflowsTable` (definitions, revisions, rule sets, calibration sets and runs,
  service-role registrations, trigger claims), `CasesTable` (case state, events,
  task tokens, waiters) and `PoliciesTable` (policy records and running totals),
  all encrypted with the stack's key and with point-in-time recovery. The library
  is `lib/idp_common_pkg/idp_common/workflows/`, and the Lambdas are under
  `nested/workflows/src/`.
- **Revisions.** `compileRevision` checks a draft and builds or updates its state
  machine without making it live; `activateRevision` (Admin only) makes a compiled
  revision live and wires its triggers. A draft edited after its compile loses the
  compile record. State machines are named `<StackName>-wf-<workflowId>-r<n>` (a
  calibration run of a draft, `-d<n>`), and only the Workflow API function may
  create, update or start them (`WorkflowsApiRuntimePolicy`).
- **Steps.** Every Lambda-backed state invokes one function
  (`WorkflowStepsFunction`). A `run_profile` step copies a source object from the
  stack's Input or Output bucket (or, for a calibration case, the Test Set bucket) to `InputBucket/workflows/…` under a
  named configuration profile, and the host processes it as an ordinary upload. A
  `wait_document` step waits for a separately uploaded document correlated to the
  case by a document attribute or an extracted fact. A `decision` step evaluates a
  DMN model on the engine. A `lookup` step reads policies, running totals or a JSON
  record under `InputBucket/workflow-records/`. A `human_task` step creates a
  review-queue item. An `agent` step calls the stack's one configured model
  (`WorkflowsAgentModelId`), and refers the case to a person instead while the
  active configuration profile is hook-only (`model_routing.require_lambda_hook`).
  An `action` step sends an SQS message.
- **The Workflow API, two routes, one function** (`WorkflowsApiFunction`,
  `<StackName>-workflows-api-img`). On the **Cognito route** a person calls a field of
  the host `POST /op/{field}` route; the dispatcher applies its default-deny group
  floor and forwards the raw validated ID token as `identity.idToken`, and the
  function verifies that token again itself (key set, issuer, web UI app client,
  `token_use`, expiry) without reading `identity.claims`. On the **IAM route** a
  service calls `POST /op/{field}` on `WorkflowsIamApi`, whose only method is
  `AWS_IAM` and whose resource policy admits only principals of the stack's
  account. The function accepts an IAM-route event only when
  `requestContext.apiId` equals the stack's own `WorkflowsIamApi` id
  (`WORKFLOWS_IAM_API_ID`), and admits only a role or assumed-role ARN that holds a
  registered **service role**: `designer`, `case-starter`, `verdict-confirmer` or
  `policy-librarian` (`idp_common/workflows/service_roles.py`). Activating,
  retiring, reversing, task operations and registration are person-only.
- **Service-role registrations.** An extension declares
  `workflowServicePrincipals` at install; `registerFeature` accepts only plain role
  ARNs in this account that are `AWS::IAM::Role` resources of the extension's own
  stack, within the service roles its catalog entry declares. An extension with no
  catalog declaration, such as one installed from source, is stored `pending` until
  an Admin calls `approveFeatureServiceRoles`. An Admin can also register a
  customer system's role directly (`putServicePrincipal`). Registrations are read
  with a cache of at most 60 seconds, and a read that fails admits nothing.
- **Triggers.** Objects created under `InputBucket/workflow-intake/` start cases of
  the live revision that claims the longest matching prefix (`WorkflowIntakeRule`);
  messages on account queues tagged `idp:workflow-source=true` start cases through
  an event source mapping created at activation. With workflows enabled the queue
  sender does not process objects under `workflow-intake/` or `workflow-records/`
  as documents.
- **Human tasks** appear as items in the review queues, stored in `HITLTable` under
  `CASE#` keys, and are answered through the Workflow API's task operations
  (`claimTask`, `answerTask`; Admin and Reviewer) by a signed-in person, with the
  answers checked by the host's questionnaire validator.
- **Calibration** runs a draft or approved revision against cases with expected
  verdicts, with policies and running totals served from a sandbox in
  `CasesTable`, record lookups, waits and human tasks answered from the case
  script, action messages captured rather than sent, and no metrics.
- **Metrics** are published in embedded metric format under `IDP/Workflows` with a
  fixed dimension set per metric, and no metric carries case data.

The preview's own open items, including the paths that have not yet been run
against a deployed stack, are listed in
[Workflows design](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/workflows-design.md).

## 2. Architecture

```mermaid
flowchart TD
    Person[Signed-in person] -->|"POST /op/{field} (ID token)"| Disp[Host dispatcher<br/>group floor, idToken forwarded]
    Svc[Extension role / customer system] -->|"SigV4"| IamApi[WorkflowsIamApi<br/>AWS_IAM, account-only policy]
    Disp --> Api[Workflow API function<br/>token verified / apiId + service role]
    IamApi --> Api
    Api -->|"definitions, cases, registrations"| WT[(WorkflowsTable<br/>CasesTable<br/>PoliciesTable)]
    Api -->|"create / update / start<br/>StackName-wf-*"| SFN[Workflow state machines]
    SFN --> Steps[Workflow steps function]
    Steps --> Dmn[DMN engine<br/>logs and X-Ray only]
    Steps -->|"put under workflows/"| In[(Input bucket)]
    Steps -->|"read records under workflow-records/"| In
    Steps -->|"CASE# items"| HITL[(HITLTable)]
    Steps -->|"one inference profile"| Bedrock[Bedrock]
    Steps -->|"queues tagged idp:workflow-target"| Q[Customer SQS queues]
    In -->|"workflow-intake/ objects"| Trig[Trigger function]
    SQ[Queues tagged idp:workflow-source] --> Trig
    Trig --> Api
    Out[(Output bucket)] -.->|"run manifest, review/status.json, cases/ results"| Sig[Document signal function]
    Sig -->|"SendTaskSuccess / Failure"| SFN
```

## 3. Threat Analysis

### WF.T01: A Service Principal Is Admitted to the Workflow IAM API

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T01 |
| **Category** | STRIDE: Spoofing, Elevation of Privilege |
| **Description** | The IAM route admits services rather than people, and what a service may do is decided by a registration rather than by an IAM policy: a role that holds `designer`, `case-starter`, `verdict-confirmer` or `policy-librarian` may call that service role's operations. Registrations come from two sources — an extension's install and an Admin — and the function serving the route also serves the Cognito route, telling the two apart by the event it receives. |
| **Attack Vector** | An extension declares service principals it should not hold, or registers a role that is not its own. A principal in the account calls the IAM API with a role nobody registered. An event shaped like the IAM route's reaches the function from somewhere other than the stack's IAM API. |
| **Impact** | A service drafts workflows, starts cases, confirms verdicts or edits policy records without a person having granted it that role. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `nested/workflows/template.yaml` (`WorkflowsIamApi`, its resource policy and method), `nested/workflows/src/workflows_api/index.py`, `idp_common/workflows/api.py` (`principal_from_iam`, `build_operations`), `idp_common/workflows/service_roles.py`, `feature-platform/main-stack-extensions/lambdas/register_feature/index.py` |
| **Mitigations** | **Route.** The IAM API is a Regional endpoint under every `ApiGatewayVisibility` setting; its only method is `AWS_IAM`, its resource policy admits only principals of the stack's account, and the function's invoke permission names that API as its source. The function accepts an IAM-route event only when `requestContext.apiId` equals the stack's own IAM API id and refuses every such event when the id is not configured. **Principal.** Only a role or an assumed-role session is accepted, never an IAM user, and it needs a registered service role for the operation; operations marked person-only (activation, retirement, verdict reversal, tasks, registrations) are never open to a service. **Registration.** An extension may register only `AWS::IAM::Role` resources of its own stack in this account (on a host deployed with Terraform, for an extension installed as a Terraform module, which has no stack: roles whose name is the one the extension's own module generates for a role of its top-level template, under the extension's default deployment name; a host deployed with CloudFormation rejects such a registration), within the service roles its catalog entry declares; one with no catalog declaration stays `pending` until an Admin approves it. Admin registrations are Admin-only and refuse a role in another account. A registration change takes effect within 60 seconds, and a registration that cannot be read admits nothing. |
| **Residual risk / recommendation** | The function tells its two routes apart by the event it receives, so a principal allowed to invoke `<StackName>-workflows-api-img` directly holds what every registered service role may call; in the stack that grant belongs only to the host dispatcher's role and the IAM API. Keep `lambda:InvokeFunction` and `lambda:AddPermission` on stack functions to the stack's roles. A registered role is trusted for its service role's operations as a whole: a `case-starter` may start any approved workflow, and a `verdict-confirmer` reads any case other than a test case. Revoking a registration takes up to 60 seconds. Neither registration check binds the registration to the principal that invokes the register function: the stack check accepts a role that principal puts into a stack it names, and the Terraform name check a role it creates under the generated name, so keep `lambda:InvokeFunction` on `<host>-fp-register-feature` and `iam:CreateRole` on `<host>-feature-*` names to the identities that install extensions. |
| **Evidence** | `nested/workflows/src/workflows_api/tests/test_handler.py::test_an_iam_shaped_event_from_anywhere_but_the_stack_s_api_is_refused`; `nested/workflows/src/workflows_api/tests/test_handler.py::test_the_iam_route_admits_a_registered_role_for_its_operations_only`; `nested/workflows/src/workflows_api/tests/test_template.py::test_the_api_function_knows_its_iam_route_s_api_id`; `nested/workflows/src/workflows_api/tests/test_template.py::test_every_method_on_the_iam_route_requires_sigv4`; `nested/workflows/src/workflows_api/tests/test_template.py::test_the_iam_route_s_resource_policy_admits_only_this_account`; `nested/workflows/src/workflows_api/tests/test_template.py::test_the_iam_route_is_a_regional_endpoint`; `lib/idp_common_pkg/tests/unit/workflows/test_service_roles.py`; `feature-platform/main-stack-extensions/tests/test_register_feature.py`; `feature-platform/main-stack-extensions/tests/test_register_feature.py::test_a_role_that_is_not_the_terraform_deployment_s_is_rejected`; `feature-platform/main-stack-extensions/tests/test_register_feature.py::test_a_cloudformation_host_rejects_a_terraform_install_s_principals`; UNVERIFIED: the citations cover the route checks, the IAM API's method type, resource policy and Regional endpoint, the registration rules and the cache bound; nothing has been exercised against a deployed stack |

### WF.T02: A Workflow Definition Directs Model Calls, Queue Messages and Document Processing

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T02 |
| **Category** | STRIDE: Tampering, Information Disclosure, Elevation of Privilege |
| **Description** | A workflow definition is code in effect: it decides which case values an agent step sends to a model, which approved queue an action step sends a message to and with what payload, which stored object a `run_profile` step submits for processing and under which configuration profile, and what the case's verdict is. Its state machine runs with the steps function's role, which reads the stack's Input, Output and Test Set buckets and writes the workflow tables, so what a revision can reach is bounded by that role and by the checks the steps apply, not by the person who wrote it. |
| **Attack Vector** | An Author, or a principal holding `designer`, writes a draft that sends case data to a queue, routes another document through the pipeline, or asks the model for more than the step's purpose. A draft is changed after it was reviewed and before it goes live. |
| **Impact** | Case or document data reaches a queue or a model call the deployment did not intend, or a case reaches a verdict by logic nobody approved. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `idp_common/workflows/` (`compiler.py`, `definitions.py`, `steps.py`, `actions.py`, `agent_steps.py`, `documents.py`, `runtime.py`), `WorkflowStepsFunctionRole`, `WorkflowStateMachineRole`, `WorkflowsApiRuntimePolicy` |
| **Mitigations** | **Review point.** Drafting, validation and compile are Admin, Author or `designer`; making a revision live is Admin-only and person-only, needs a successful compile of the draft as it stands, and an edit after compile drops that record, so what goes live is what was compiled. **Execution role.** A workflow state machine's role may invoke only the steps function; only the Workflow API function may create or update `<StackName>-wf-*` state machines, and it may pass only that role. **Model calls.** An agent step calls only `WorkflowsAgentModelId`, checked at compile and again at run time; only the step's declared inputs are sent, under a fixed system prompt that treats case values as data, the reply is validated against the step's schema, and the stack's guardrail is applied when one is configured. While the active profile is hook-only an agent step makes no model call and refers the case to a person; when that setting cannot be read and no earlier reading is known, the step is retried rather than run. The steps function reads the configuration table for that check with `dynamodb:GetItem` only. **Messages.** An action sends only to an SQS queue in the stack's account and Region that is among the revision's approved bindings and that carries the tag `idp:workflow-target=true`, which IAM also requires; test and calibration cases capture messages instead of sending them. **Documents.** A `run_profile` source must be in the stack's own Input or Output bucket — the Test Set bucket only for a calibration case — and must name an existing profile, and the submitted copy is processed by the host like any upload, under the host's controls. **Logging.** Handlers log operations, caller kinds and outcomes, not case values; the state machines log errors without execution data. |
| **Residual risk / recommendation** | Activation is the review point, and what it reviews is the definition: an Admin who activates a revision accepts what its steps send and to whom. Tag a queue `idp:workflow-target=true` only if any approved workflow may write to it. The model a definition may call is the stack's one configured profile, and the data it sends is whatever the step declares as its inputs. The hook-only refusal is a check in the step, not an IAM control: the steps function's role still holds `bedrock:InvokeModel` on that profile. With `DeployInVPC=true` every workflow function is attached to the subnets and security group the stack is given; with it `false`, the default, they run outside a VPC with Lambda's default egress. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/workflows/test_documents.py::test_only_a_calibration_case_reads_the_test_set_bucket`; `lib/idp_common_pkg/tests/unit/workflows/test_actions_and_agents.py::test_a_hook_only_profile_refers_the_case_before_bedrock`; `lib/idp_common_pkg/tests/unit/workflows/test_actions_and_agents.py::test_an_unconfirmed_policy_is_retried_before_the_case_refers`; `scripts/tests/test_workflow_steps_config_table_grant.py::test_the_workflow_steps_role_may_only_get_items_from_the_configuration_table`; `nested/workflows/src/workflow_steps/tests/test_handler.py::test_the_execution_role_invokes_only_the_step_function`; `nested/workflows/src/workflow_steps/tests/test_handler.py::test_the_api_may_manage_only_this_stacks_workflow_state_machines`; `nested/workflows/src/workflow_steps/tests/test_actions_agents.py::test_sends_reach_only_tagged_queues_in_this_account_and_region`; `nested/workflows/src/workflow_steps/tests/test_actions_agents.py::test_the_model_grant_is_the_one_profile_and_models_through_it`; `nested/workflows/src/document_signal/tests/test_handler.py::test_the_step_function_submits_only_under_the_workflow_prefix`; `lib/idp_common_pkg/tests/unit/workflows/test_actions_and_agents.py`; `lib/idp_common_pkg/tests/unit/workflows/test_runtime_api.py`; UNVERIFIED: the IAM tag and inference-profile conditions are asserted in the template but have not been observed against a deployed stack |

### WF.T03: Workflows and Cases Are Not Narrowed by Configuration-Profile or Tenant Scope

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T03 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | In this release workflows, cases, policies and workflow tasks are authorized by group (and, on the IAM route, by service role) only. No workflow operation applies `allowedConfigVersions` or a tenant boundary, and a case holds the facts of every document its steps resolved, whichever profile processed them. Every Admin, Author and Reviewer sees every workflow task, because workflow queues have no membership of their own. |
| **Attack Vector** | A Viewer or Author whose configuration scope is limited reads a case, and the facts it carries, from documents processed under a profile outside that scope. A user in one tenant of a shared stack reads another tenant's cases. |
| **Impact** | Extracted values and verdicts cross the configuration-profile or tenant partition that the rest of the stack holds. |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | `idp_common/workflows/api.py`, `idp_common/workflows/tasks.py`, `scripts/api_rbac_expectations.yaml` (operations with `conditional: workflows`) |
| **Mitigations** | Workflows are off by default. Every workflow operation sits behind the dispatcher's default-deny group floor and the function's own per-operation group check, and the group lists are declared in `scripts/api_rbac_expectations.yaml` and checked by `make api-test-static`. Case and definition reads are Admin, Author and Viewer; a `case-starter` reads only the cases it started; test cases are visible only to Admins and Authors who ask for them, and to no service role. Workflow review items carry no configuration profile, so a person whose `allowedConfigVersions` is set does not see them in the review queues. |
| **Residual risk / recommendation** | The [Workflow API](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/workflows-api.md) documents the group-only scope, and [Multi-Tenant Isolation](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/multi-tenancy.md) states that `Strict` does not partition workflows or cases. Do not enable workflows on a stack whose users are partitioned by configuration profile or by tenant (TEN.T01) unless every user who holds a workflow group may see every case. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/workflows/test_cases_and_api.py::test_a_verdict_confirmer_does_not_see_test_cases`; `lib/idp_common_pkg/tests/unit/workflows/test_cases_and_api.py::test_the_operation_layer_admits_exactly_its_groups_and_roles`; `make api-test-static`; UNVERIFIED: the group lists are covered; no test asserts the absence of scope narrowing, which is a design property, and the Cognito route has not been run against a deployed stack |

### WF.T04: A DMN Model Carries Code or Exhausts the Engine

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T04 |
| **Category** | STRIDE: Elevation of Privilege, Denial of Service |
| **Description** | Rule sets carry DMN XML that the Apache KIE engine compiles and evaluates. The engine exists on every stack except a headless one, also with workflows off, because a review routing table that names `engine: kie` is evaluated on it too: the client writes a DMN model from the table and sends it with the document values its rules read. DMN can name Java functions, PMML models and FEEL `external` functions, import other models, and declare a DTD, and a large or deeply nested model costs the engine time and memory. |
| **Attack Vector** | An Author, or a `designer` service, stores a DMN model that names code, references an external entity, or is built to exhaust the parser or the evaluator, and evaluates it with `evaluateDecision` or a case. An Admin, the only role that can change a routing table, saves one on `kie` that is slow to evaluate, or many documents routed on `kie` arrive at once and take the engine's concurrency. |
| **Impact** | Code chosen by the model's author runs in the engine's process, or decisions stop for every workflow and every routing table on `kie` while the engine is busy. A document whose routing table cannot be evaluated at the Review Routing step goes to the Default review queue, or continues if it has already been reviewed. A document whose table at a hook point cannot be evaluated fails. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `idp_common/workflows/dmn_guard.py`, `idp_common/workflows/decision.py`, `idp_common/decision_tables/kie.py`, `nested/workflows/src/dmn_engine/` (`ModelGuard.java`, `DmnEvaluator.java`, `Handler.java`), `DmnEngineFunction` |
| **Mitigations** | Every model of a rule set is checked twice before anything loads it: in Python before it is stored or evaluated (`dmn_guard`, parsing with `defusedxml` and DTDs, entities and external references forbidden), and in the engine before KIE sees it (`ModelGuard`, with DOCTYPE disallowed, external entities and XInclude off and external DTD and schema access emptied). Both refuse a model over 512 KiB, a DTD, anything that is not DMN 1.3–1.5, an expression language other than FEEL, a function definition or encapsulated logic that is not FEEL, the FEEL keyword `external` in any case outside strings and comments, unreadable FEEL and an import that is not another DMN model of the same revision. A routing table is not DMN an author wrote: its cells are read by the S-FEEL parser when the profile is saved, within the table limits of HITL.T06, the client writes the model from what the parser read, and the engine's `ModelGuard` checks it like any other. A call that fails for a moment is retried before the document's routing is given up. The engine's role grants only its own logs and X-Ray, it reads no files and calls no service, only the Workflow API and steps functions, the Review Routing step's function and the `testRoutingTable` resolver may invoke it (through its `live` alias), and error and throttle alarms watch it. The engine is a container image built when the release is published, by Maven in a pinned container, and Maven runs the engine's tests in that build, so a release whose engine tests fail is not published; nothing is built in the account. The engine's JUnit suite also runs in both CI systems (`make dmn-engine-test`, the `dmn_engine_checks` job), and every Jackson library the engine uses resolves to one version through the Jackson BOM. |
| **Residual risk / recommendation** | With `DeployInVPC=false`, the default, the engine runs outside a VPC with Lambda's default egress, so the guards are what stand between a model and the network. With `DeployInVPC=true` it is attached to the stack's private subnets and Lambda security group, and its reach is whatever those allow; the engine itself calls no service, so a VPC without a NAT route and with no endpoints for it is the tighter placement. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/workflows/test_dmn_guard.py`; `lib/idp_common_pkg/tests/unit/workflows/test_runtime_api.py::test_the_engine_compiles_only_models_the_guard_accepts`; `lib/idp_common_pkg/tests/unit/decision_tables/test_kie_tables.py`; `scripts/tests/test_dmn_engine_stack.py`; `make dmn-engine-test`; UNVERIFIED: the engine's evaluation limits are not matched to a test, and the engine's placement in a VPC has not been exercised against a deployed stack |

### WF.T05: Untrusted Document Content and Model Output Decide a Case's Verdict

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T05 |
| **Category** | STRIDE: Tampering |
| **Description** | A case's verdict is computed from the facts extracted from its documents, from the values an agent step's model returns, from policy records and running totals, and from a person's answer to a human task. The documents are written by the party the case is about, so the values a decision reads are values that party influences, through the content itself and through prompt injection into the extraction or agent call (PM.T01). |
| **Attack Vector** | A submitter crafts a document whose extracted values satisfy a decision's approval conditions, or whose text steers an agent step's reply. A human task is answered by someone other than the reviewer the workflow intends. |
| **Impact** | A case reaches an approving verdict, an amount, or a running-total update it should not, and downstream systems act on it. |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | `idp_common/workflows/` (`steps.py`, `decision.py`, `agent_steps.py`, `tasks.py`, `policies.py`, `cases.py`), `DocumentSignalFunction`, `HITLTable` |
| **Mitigations** | **Decisions.** DMN decisions evaluate with exact decimal arithmetic and record a trace of every decision, so a verdict can be explained after the fact; decisions that read agent outputs are marked `agentValuesRead`. **Agent output.** An agent step's reply is constrained to one `respond` tool whose input is validated against the step's schema; a reply that fails is retried once and the case is then referred to a person rather than decided. **Human tasks.** A task is answered through `answerTask` by a signed-in person with an email address in the Admin or Reviewer group, after a claim unless an Admin, and the answer is checked by the host's questionnaire validator. A task resumes only from the result whose key names the case, step and cycle and whose correlation id is the waiting task's id. **Verdicts.** Confirming a verdict (Admin or `verdict-confirmer`) changes no totals; reversing one is Admin-only and removes the case's entries from the running totals; neither applies to a running or a calibration case. **Calibration** checks a revision against cases with expected verdicts and amounts before it is activated. |
| **Residual risk / recommendation** | The decision is only as trustworthy as the values it reads, and those are extracted from the submitter's document by a model: treat a workflow that approves without a human task as automating that trust, and put a human task before any verdict whose consequence matters. The `agentValuesRead` marking is static and per top-level key, and does not cover switch conditions or verdict amounts. Calibration is information at activation, not a precondition. Write access to the stack's buckets is part of this control, as it is for the host pipeline (WF.T06). |
| **Evidence** | `lib/idp_common_pkg/tests/unit/workflows/test_decision.py`; `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py`; `lib/idp_common_pkg/tests/unit/workflows/test_verdict_reversal.py`; `lib/idp_common_pkg/tests/unit/workflows/test_actions_and_agents.py`; `nested/workflows/src/document_signal/tests/test_handler.py`; UNVERIFIED: the citations cover decisions, task answers, verdict reversal and the agent reply's validation; prompt injection into an agent step is not tested, and the human-task resume path has not been run against a deployed stack |

### WF.T06: Intake Objects, Source Queues and Records Start Cases and Feed Them Data

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T06 |
| **Category** | STRIDE: Spoofing, Tampering |
| **Description** | Cases can be started by anyone who can write an object under `InputBucket/workflow-intake/` or send a message to a queue tagged `idp:workflow-source=true`, and a trigger starts the case as the system actor rather than as that writer. A `lookup` step reads a JSON record from `InputBucket/workflow-records/` and uses it as data, and a `wait_document` step accepts the first in-window document that carries the case's identifier. Records and intake objects are not processed as documents, so they are not held for a malware verdict. |
| **Attack Vector** | A principal with write access to the Input bucket's workflow prefixes, or to a source queue, starts cases or replaces a record a lookup reads. A document carrying another case's identifier is uploaded so that a waiting case accepts it. |
| **Impact** | Cases started with inputs nobody vetted, decisions that read a substituted record, or a case that completes with the wrong supporting document. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `idp_common/workflows/triggers.py`, `idp_common/workflows/correlation.py`, `idp_common/workflows/steps.py` (record lookups), `WorkflowTriggerFunction`, `WorkflowIntakeRule`, `src/lambda/queue_sender/index.py` |
| **Mitigations** | **Intake.** The trigger function reads only `InputBucket/workflow-intake/*`; a case starts only for a live revision that claims the object's prefix, its inputs are checked against the definition's input schema, and the document inputs a JSON intake body names are confined to files beside it. **Queues.** The trigger function reads only queues tagged `idp:workflow-source=true`, and an event source mapping may be created only for that function; approval refuses a queue with no redrive policy or too short a visibility timeout. **Records.** A record is read only from a folder under `workflow-records/`, by an id that is a single key segment, and up to 240 KiB. **Correlation.** A waiter matches by document attribute and optionally by an extracted fact, within the step's window and profile when the step names one. The queue sender skips both workflow prefixes, so neither is processed as a document. |
| **Residual risk / recommendation** | Write access to the Input bucket's `workflow-intake/` and `workflow-records/` prefixes, and to every source queue, decides what starts a case and what a lookup reads: grant it only to the systems that own that data, and treat a record as asserted by whoever wrote it. Who may send to a source queue is set by that queue's policy, outside this stack. A `wait_document` step that names no profile accepts a matching document processed under any profile. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/workflows/test_triggers.py`; `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py`; `nested/workflows/src/workflow_triggers/tests/test_handler.py::test_the_trigger_function_reads_only_tagged_queues_and_the_intake_root`; `nested/workflows/src/workflow_triggers/tests/test_handler.py::test_the_api_maps_queues_to_the_trigger_function_only`; `src/lambda/queue_sender/test_index.py`; UNVERIFIED: the queue sender's file holds the workflow-prefix tests among others; the record-lookup bounds are not matched to a test, and triggers have not been run against a deployed stack |

### WF.T07: Case Data and Workflow Resources Outlive Their Use

| Attribute | Value |
|-----------|-------|
| **Threat ID** | WF.T07 |
| **Category** | STRIDE: Information Disclosure, Repudiation |
| **Description** | A production case has no expiry: its events — inputs, extracted facts, agent outputs and action payloads — stay in `CasesTable`, and `DataRetentionInDays` applies only to the case's review items. The workflow tables are retained when the stack is deleted, and the state machines and event source mappings the Workflow API creates are not CloudFormation resources, so deleting the stack does not delete them. |
| **Attack Vector** | Case data is read long after the documents it came from were deleted under the stack's retention. A state machine or event source mapping left behind by a deleted stack keeps a queue mapped or is updated by a later stack of the same name. |
| **Impact** | Personal data held longer than the deployment's retention says; workflow resources acting after the stack that governed them is gone. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `nested/workflows/template.yaml` (table deletion policies), `idp_common/workflows/runtime.py`, `idp_common/workflows/cases.py`, `idp_common/workflows/triggers.py` |
| **Mitigations** | The tables are encrypted with the stack's key and have point-in-time recovery, and their retention on deletion is deliberate, so that case history and verdicts survive a stack replacement. Calibration cases expire after seven days. The state machines log errors only, without execution data, to a log group encrypted with the stack's key. Handlers do not log case values, and metrics carry no case data. Each case records who started it and every verdict confirmation or reversal records its actor. |
| **Residual risk / recommendation** | Delete cases a deployment no longer needs, and before deleting the stack remove the `<StackName>-wf-*` state machines and the workflow event source mappings, as [Workflows design](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/workflows-design.md) describes. Production case expiry is not configurable in this release. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/workflows/test_metrics.py`; `nested/workflows/src/workflows_api/tests/test_handler.py::test_a_case_summary_names_the_claim_and_is_never_logged`; UNVERIFIED: retention, deletion behaviour and the calibration expiry are not matched to a test |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Off by default** | `EnableWorkflows=false` deploys no workflow resource | WF.T01–WF.T07 |
| **Two-route admission** | Dispatcher group floor plus the function's own ID-token check; IAM API with `AWS_IAM`, account-only resource policy, own-API-id check and registered service roles | WF.T01, WF.T03 |
| **Bounded registrations** | Extension roles of its own stack within its catalog declaration, `pending` until Admin approval otherwise; Admin-only direct registration; 60-second cache that fails closed | WF.T01 |
| **Compile then activate** | Admin-only activation of the exact compiled draft | WF.T02 |
| **Execution role bounds** | State machines invoke only the steps function; steps put only under `workflows/`, send only to tagged queues, call one inference profile, write `CASE#` review items, and only `GetItem` the configuration table | WF.T02 |
| **Hook-only refusal of agent steps** | An agent step under a hook-only active profile calls no model and refers the case; an unreadable setting is retried | WF.T02 |
| **DMN guards** | `dmn_guard` and `ModelGuard`; engine role with no service grants | WF.T04 |
| **Engine built and tested at publish and in CI** | Engine image built by Maven at publish with its tests; `make dmn-engine-test` in both CI systems; one Jackson version through the BOM | WF.T04 |
| **Validated agent replies and task answers** | Schema-checked `respond` tool; questionnaire validator; claim before answer | WF.T05 |
| **Verdict controls** | Confirm changes no totals; Admin-only reversal; calibration before activation | WF.T05 |
| **Trigger and record bounds** | Intake prefix read only, tagged source queues, record folder and size limits, workflow prefixes not processed as documents | WF.T06 |
| **Encrypted, retained, unlogged data** | Stack key, point-in-time recovery, error-only state-machine logs, case-free metrics | WF.T07 |

## 5. Open Items

| Item | Threat | Status |
|------|--------|--------|
| Direct invoke on the Workflow API function amounts to every registered service role | WF.T01 | **Accepted** — by design; held only by the stack's own roles |
| With `DeployInVPC=false` (the default) workflow functions run outside a VPC and the DMN engine has default egress | WF.T02, WF.T04 | **Open** — every workflow function is attached with `DeployInVPC=true`; a VPC without NAT for the engine is the recommended placement |
| Workflows, cases and tasks are scoped by group only | WF.T03 | **Accepted** — preview scope, documented |
| Production cases have no expiry | WF.T07 | **Open** — recommendation |
| End-to-end paths have not been run against a deployed stack | WF.T01–WF.T07 | **Open** — see the design's open items |
