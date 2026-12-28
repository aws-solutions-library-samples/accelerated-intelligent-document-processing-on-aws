# Knowledge Base — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.8 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Feature** | Document Knowledge Base Query (Bedrock Knowledge Base, RAG) |
| **Classification** | Internal |

## 1. Feature Overview

The Document Knowledge Base Query feature lets signed-in users ask natural-language questions about the deployment's **processed documents**. When `DocumentKnowledgeBase` is `BEDROCK_KNOWLEDGE_BASE (Create)` (the default), the `DOCUMENTKB` nested stack (`nested/bedrockkb/template.yaml`) creates an Amazon Bedrock Knowledge Base whose S3 data source is the stack's **Output bucket**, with no inclusion prefix. An EventBridge Scheduler schedule starts an ingestion job every 30 minutes, which chunks (fixed size, up to 8,192 tokens), embeds (`KnowledgeBaseEmbeddingModel`) and indexes the bucket's content in the vector store chosen by `KnowledgeBaseVectorStore`: S3 Vectors (the default) or an OpenSearch Serverless collection.

Queries arrive through the `queryKnowledgeBase` operation. Its resolver (`nested/api-resolvers/src/lambda/query_knowledgebase_resolver/index.py`) calls Bedrock `RetrieveAndGenerate` with the model in `KnowledgeBaseModelId`, applies the configured Bedrock guardrail, and returns the answer with HTML-escaped citation snippets that the web UI renders through `SafeMarkdown`. The processing pipeline and the chat agents do not query the knowledge base. `RetrieveAndGenerate` calls its model inside Bedrock, so the query cannot be routed to a LambdaHook: while the active configuration profile is hook-only (`model_routing.require_lambda_hook`), the resolver answers with a refusal and calls nothing.

The stack's functions are container images, and with `DeployInVPC=true` every one of them, including the deploy-time custom-resource handlers, is attached to the VPC; they then need the `bedrock-agent` endpoint and, for the default S3 Vectors store, the optional `s3vectors` endpoint, and with OpenSearch Serverless the index function needs `EgressSubnetIds`, because the collection's network policy admits only public access. Their log groups are encrypted with the deployment's key. The custom-resource handlers act on a Delete only when the stack itself is being deleted or a create is rolling back, and a Create adopts an existing knowledge base, vector bucket and index or OpenSearch index of the stack's name instead of creating a second, so an update that replaces or renames one of these resources keeps the index and its content.

Key components:
- **S3 data source**: the Output bucket, so every processed document's results and page text
- **Bedrock Knowledge Base**: manages chunking, embedding, retrieval and answer generation
- **Vector store**: S3 Vectors bucket and index (`S3VectorBucketAndIndex`, customer-managed key) or an OpenSearch Serverless `VECTORSEARCH` collection
- **Query resolver**: `query_knowledgebase_resolver`, reached through the API dispatcher

## 2. Architecture

```mermaid
flowchart TD
    Upload[Admin / Author upload, or any writer to the Input bucket] --> Pipeline[Processing Pipeline]
    Pipeline -->|Results and page text| S3Out[S3 Output Bucket]
    Sched[EventBridge Scheduler - every 30 min] -->|startIngestionJob| BedrockKB[Bedrock Knowledge Base]
    BedrockKB -->|Read| S3Out
    BedrockKB -->|Chunk & Embed| BedrockKB
    BedrockKB -->|Store Vectors| VS[S3 Vectors or OpenSearch Serverless]

    User[Signed-in user in any group] -->|queryKnowledgeBase| Dispatcher[API dispatcher - ANY_GROUP]
    Dispatcher --> Resolver[query_knowledgebase_resolver]
    Resolver -->|RetrieveAndGenerate + guardrail| BedrockKB
    BedrockKB -->|Vector Search| VS
    Resolver -->|Answer + escaped citations| User
```

## 3. Threat Analysis

### KB.T01: Knowledge Base Poisoning

| Attribute | Value |
|-----------|-------|
| **Threat ID** | KB.T01 |
| **Category** | STRIDE: Tampering |
| **Description** | The knowledge base indexes everything in the Output bucket. Any document that gets processed contributes its extracted content to the index at the next ingestion, so a misleading document, or one carrying prompt-injection text, contaminates the answers every user receives |
| **Attack Vector** | Upload a document containing misleading information or injection payloads (as an Admin or Author, or as any principal with `s3:PutObject` on the Input bucket), let it be processed, and wait for the next scheduled ingestion |
| **Impact** | Incorrect or manipulated knowledge-base answers and citations for every user who queries it; document processing itself is not affected, because the pipeline does not query the knowledge base |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | S3 Output Bucket, `S3DataSource` and `S3DataSourceScheduler` (`nested/bedrockkb/template.yaml`), Bedrock Knowledge Base, vector store |
| **Mitigations** | Only Admin and Author can upload documents through the API, which checks the caller's profile scope. The configured Bedrock guardrail is applied to the answer (`guardrailConfiguration` in `get_kb_response`). Every answer carries citations naming the source documents, so a poisoned answer is attributable. Deleting or reprocessing a document changes the bucket, and the next ingestion reflects it |
| **Residual risk / recommendation** | There is no review step between processing and ingestion and no version history of the index; a direct writer to the Input bucket is bounded only by the IAM policy on that writer. The knowledge base can be turned off with `DocumentKnowledgeBase=DISABLED`. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### KB.T02: RAG Context Injection

| Attribute | Value |
|-----------|-------|
| **Threat ID** | KB.T02 |
| **Category** | STRIDE: Tampering, Elevation of Privilege |
| **Description** | Retrieved chunks are inserted into the answer model's prompt by `RetrieveAndGenerate`. If indexed content carries prompt-injection text, it can steer the answer, and the answer and snippets are rendered in the user's browser |
| **Attack Vector** | Get a document holding injection instructions or markup processed, so that it is retrieved for other users' questions |
| **Impact** | Manipulated answers for questions where the poisoned chunk is retrieved; markup in a snippet or answer reaching the page |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | Bedrock Knowledge Base, `query_knowledgebase_resolver`, `DocumentsQueryLayout.tsx` |
| **Mitigations** | The configured Bedrock guardrail (`BedrockGuardrailId`) is applied through `generationConfiguration.guardrailConfiguration` on `RetrieveAndGenerate`. `markdown_response` HTML-escapes each snippet and document title and URL-encodes each document id before building the citation markup. The web UI renders the result through `SafeMarkdown`, which loads images only from the app's own origins and drops embedded styles. The answer model has no tools, so an injected instruction cannot call anything |
| **Residual risk / recommendation** | The prompt that frames retrieved content is Bedrock's default `RetrieveAndGenerate` template; this solution adds no instruction isolating retrieved text, and the guardrail applies only when `BedrockGuardrailId` is set. |
| **Evidence** | `src/ui/src/components/common/__tests__/SafeMarkdown.test.tsx`; UNVERIFIED: the citation covers how the answer is rendered; the guardrail on `RetrieveAndGenerate` and the resolver's snippet escaping are not covered |

### KB.T03: Vector Store Data Exposure

| Attribute | Value |
|-----------|-------|
| **Threat ID** | KB.T03 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | The vector store holds embeddings and the text chunks of every processed document. Misconfigured access policies, or credentials with access to the store, could expose that content outside the query resolver |
| **Attack Vector** | Overly permissive vector-store access policies, or compromised credentials with S3 Vectors or OpenSearch Serverless data access |
| **Impact** | Exposure of processed document content stored as embeddings and chunks |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `S3VectorBucketAndIndex` and the S3 vector manager role, or `OSSCollection` with `OSSEncryptionPolicy`, `OSSNetworkPolicy` and `OSSDataAccessPolicy`, with the index custom resource's `OpenSearchLambdaExecutionRole`; `KnowledgeBaseServiceRole` |
| **Mitigations** | With S3 Vectors (the default), the vector bucket and the knowledge base use the stack's customer-managed key, the vector manager's grants name exactly the bucket and index it creates in this account and Region, and it can pass only the knowledge base's own service role, only to Bedrock (`S3VectorManagerPassRolePolicy`). With OpenSearch Serverless, the data access policy grants collection and index permissions to `KnowledgeBaseServiceRole` and to the index custom resource's `OpenSearchLambdaExecutionRole` alone, both named in the template, so every data-plane request needs one of those roles' IAM-signed credentials; no function edits the policy at run time, and the index function's role holds no OpenSearch Serverless control-plane grant (only `aoss:APIAccessAll`, on this stack's collection alone, as the service role's is), so it cannot add a policy of its own or reach another deployment's collection. Under `TenantIsolationMode=Strict` or an external `TenantGrantSource`, knowledge-base queries are Admin-only (`_refuse_non_admin_when_unscoped_is_denied`), because retrieval cannot be confined to one tenant (TEN.T01) |
| **Residual risk / recommendation** | The OpenSearch Serverless collection's network policy sets `AllowFromPublic: true` for the collection and its dashboard, and its encryption policy uses an AWS-owned key rather than the stack key, so the data access policy and IAM are the only boundary; with `DeployInVPC=true` the collection is still reached on its public endpoint, through `EgressSubnetIds`. The service role's own S3 read reaches the whole Output bucket. Two IAM roles, the ingestion-job function's role and the data-source scheduler's role, are retained so that an update that removes the knowledge base does not need `iam:DeleteRole`; `idp-cli delete --wait` deletes them once the stack is gone, choosing them from the deleted stack's own resources, and `idp-cli delete --terraform` destroys them, while a console delete or a principal refused `iam:DeleteRole` still leaves them. Their grants name the deleted knowledge base and nothing trusts the scheduler role once its schedules are gone; [The Knowledge Base roles](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/idp-cli.md#the-knowledge-base-roles) gives the steps to remove a pair that was left. A Create that adopts an existing knowledge base or index of the stack's name treats it as the stack's own, so a stack delete then deletes it. |
| **Evidence** | `nested/bedrockkb/src/s3_vectors_manager/tests/test_iam_scope.py::test_grants_stay_inside_this_account_and_region`; `scripts/tests/test_iam_privilege_escalation.py::test_pass_role_is_scoped`; `lib/idp_common_pkg/tests/unit/test_strict_isolation_surfaces.py::test_the_knowledge_base_is_admin_only_in_strict`; `nested/bedrockkb/src/s3_vectors_manager/tests/test_contract.py::test_the_knowledge_base_create_adopts_one_of_the_same_name`; `nested/bedrockkb/src/opensearch_index_custom_resource/tests/test_oss_handler.py::test_create_adopts_an_existing_index`; `nested/bedrockkb/src/opensearch_index_custom_resource/tests/test_access_policy_template.py::test_the_policy_names_the_index_functions_role`; `nested/bedrockkb/src/opensearch_index_custom_resource/tests/test_access_policy_template.py::test_the_index_functions_role_holds_only_data_plane_access`; `nested/bedrockkb/src/opensearch_index_custom_resource/tests/test_access_policy_template.py::test_the_index_functions_data_plane_grant_names_this_stacks_collection`; UNVERIFIED: the citations cover the S3 Vectors grants, the PassRole scope, the tenant-isolation check, the adopt-on-create behaviour and the data access policy's principals and the index role's grants; the OpenSearch Serverless network and encryption policies and key choice and the VPC placement are read from the templates and not covered by a test cited here. The retained roles' removal is covered by `scripts/tests/test_deleted_with_deployment.py` and `lib/idp_sdk/tests/unit/test_retained_role_cleanup.py` |

### KB.T04: Excessive RAG Retrieval

| Attribute | Value |
|-----------|-------|
| **Threat ID** | KB.T04 |
| **Category** | STRIDE: Information Disclosure, Denial of Service |
| **Description** | A query retrieves from every processed document in the deployment: retrieval itself is not narrowed by configuration-profile scope (`allowedConfigVersions`), and the resolver has no group check of its own. The resolver applies the caller's scope to what the answer **cites**, after Bedrock has generated it, so content the model drew on without citing it is not checked; repeated queries also bill Bedrock inference |
| **Attack Vector** | A signed-in user in any group, including a profile-scoped user, asks questions designed to retrieve content from documents they cannot otherwise see, or submits many queries |
| **Impact** | Exposure of processed document content across profile scopes, in synthesised and cited form; increased Bedrock and vector-store costs |
| **Likelihood** | Medium |
| **Severity** | Medium |
| **Affected Components** | `query_knowledgebase_resolver`, Bedrock Knowledge Base, vector store |
| **Mitigations** | The API dispatcher admits `queryKnowledgeBase` only for a caller in some group (`ANY_GROUP` in `scripts/api_rbac_expectations.yaml`). Under `TenantIsolationMode=Strict` or an external `TenantGrantSource` the resolver refuses every non-Admin caller. `RetrieveAndGenerate` returns the service's default number of retrieved results per query. The resolver logs the query's length rather than its text, and truncates the response in its logs (`sanitize_event_for_logging`). A knowledge base session continues only for the user who started it: the resolver records each session it starts against the caller's Cognito `sub` in `ChatSessionOwnersTable` and refuses a `sessionId` recorded for another user (`_session_to_continue`). The resolver reads a non-Admin caller's scope from the UsersTable before Bedrock is called, and a scope that cannot be evaluated refuses the query. For a caller with `allowedConfigVersions`, an answer that cites a document outside that scope, a document with no profile recorded, or an object no tracked document owns (the owner is the longest ancestor of the cited key that has a tracking row) is withheld and those references removed; for a caller without Test Studio (a Viewer or a Reviewer), an answer that cites a document a Test Studio run submitted is withheld the same way. A citation that cannot be checked withholds the answer (fail-closed), and the session behind a withheld answer is not continued. While the active profile is hook-only the resolver refuses the query without calling Bedrock, and when that setting cannot be read and no earlier reading is known it answers 503 so the caller retries. The REST API is bounded by the account's API Gateway limits (the template sets no stage-level throttling) and, when enabled, the WAF |
| **Residual risk / recommendation** | Profile scope does not bound retrieval, only the answers shown: both the scope rule and the Test Studio rule read what an answer cites, so a passage the model used without citing it is not seen, and a deployment that relies on `allowedConfigVersions` to separate users should disable the knowledge base or use tenant isolation. The resolver has no group check of its own (`GAP-02`). An unscoped caller who is not under tenant isolation is shown answers drawn from every document. The resolver sets no relevance threshold or result count of its own. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_testrun.py::test_an_answer_citing_a_run_document_is_withheld`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_testrun.py::test_a_tracking_read_error_withholds_the_answer`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_testrun.py::test_a_withheld_answer_does_not_leave_its_session_continuable`; `lib/idp_common_pkg/tests/unit/test_strict_isolation_surfaces.py::test_the_knowledge_base_is_admin_only_in_strict`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_scope.py::test_a_scoped_caller_is_not_shown_an_answer_citing_another_profile`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_scope.py::test_a_scope_that_cannot_be_evaluated_refuses_before_querying`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_session.py::test_another_callers_session_id_is_refused_before_bedrock`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_session.py::test_a_session_id_nobody_recorded_starts_a_new_session`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_session.py::test_the_question_is_not_logged_at_info`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_hook_only.py::test_a_hook_only_profile_answers_the_refusal_without_calling_bedrock`; `lib/idp_common_pkg/tests/unit/lambdas/test_query_knowledgebase_resolver_hook_only.py::test_an_unconfirmed_policy_leaves_under_its_own_name_without_calling_bedrock`; `make api-test-static`; UNVERIFIED: the citations cover the scope and Test Studio rules on cited documents, the tenant-isolation refusal, the declared group floor, session ownership and the query-length logging; profile-scoped retrieval does not exist and is not covered, and result limits and throttling are not covered |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Upload RBAC** | Only Admin and Author upload documents through the API, within their profile scope | KB.T01 |
| **Bedrock Guardrails** | `guardrailConfiguration` on `RetrieveAndGenerate` when `BedrockGuardrailId` is set | KB.T01, KB.T02 |
| **Output escaping** | Snippets and titles HTML-escaped in `markdown_response`; rendered through `SafeMarkdown` | KB.T02 |
| **Citations** | Every answer names its source documents | KB.T01 |
| **Encryption** | Customer-managed key on S3 Vectors and the knowledge base; AWS-owned key on OpenSearch Serverless | KB.T03 |
| **Access policies** | Exact-resource S3 Vectors grants; OpenSearch data access limited to the knowledge base service role and the index custom resource's role, both named in the template, with the index role holding no control-plane grant; PassRole limited to that role | KB.T03 |
| **Query gating** | `ANY_GROUP` at the dispatcher; Admin-only under tenant isolation | KB.T03, KB.T04 |
| **Cited-document rules** | An answer citing a document outside a scoped caller's profiles, an untracked object, or a Test Studio run document for a role without Test Studio is withheld, failing closed | KB.T04 |
| **Session ownership** | Each knowledge base session recorded against the user who started it in `ChatSessionOwnersTable`; another user's `sessionId` refused | KB.T04 |
| **Hook-only refusal** | No `RetrieveAndGenerate` call while the active profile is hook-only; 503 when the setting cannot be read | KB.T04 |
| **Lifecycle** | Custom-resource Deletes act only on a stack delete or a failed create; each ingestion schedule depends on its ingestion resource, so a delete removes the schedule before the running jobs are stopped; a Create adopts the existing knowledge base and index; two IAM roles retained after a stack delete, with removal steps documented | KB.T03 |
