# PII Anonymization & Preprocessing Hook — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 1.8 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Feature** | `preprocessing` pipeline hook + bundled PII Anonymization extension |
| **Classification** | Internal |

> **A control that is itself the feature.** The `preprocessing` hook point and the
> PII Anonymization extension are unusual in that the feature is *itself* a
> security control — so its threats are largely about the control failing
> silently, or its own byproducts (the redaction mapping, the token vault)
> becoming a new disclosure surface.

## 1. Feature Overview

**The `preprocessing` hook** is a generic extension point that runs **first** in
the workflow — before BDA/pipeline routing — so it fires in both processing
modes and even when OCR is disabled, operating on the source document itself.
A hook may return `halt: true` to end the execution. `onError: fail` is
**terminal**: a failed hook stops the execution rather than falling through to
processing the un-preprocessed original. While it runs, document status shows
`PREPROCESSING`.

**PII Anonymization** is the reference consumer: it detects and redacts PII from
source documents **before** classification/extraction models see them, so the
pipeline (and its prompts, logs, and stored results) operates only on
de-identified content. Three modes:

- *redact copy and stop* — the original is deleted; only the redacted copy remains
- *redact copy and continue* — original + redacted proceed as separate documents,
  partitioned by `allowedConfigVersions` RBAC
- *tokenize and restore* — after Textract OCR, `PiiTokenizerFunction` replaces
  each detected value in the OCR artifacts with a token held in the extension's
  `TokenVaultTable`, the models see only tokens, and the extracted result is
  restored into the extension's restricted bucket; a reviewer holding the
  `PiiRevealer` capability group can reveal real values in review (PII.T06,
  PII.T07). Besides the per-line Textract text, the tokenizer can also run its
  detectors over the parsed page text and the confidence text, and match
  misread handwritten names (`detect_on_parsed_text`,
  `detect_on_confidence_text`, `match_misread_names`, all off by default; #2636,
  #2652)

**Deployment (v0.7.0).** The extension's functions are container images built at
publish and copied into the extension stack by its own image bootstrap. Its
`HostValueSource` parameter decides where it reads the host's values (the user
pool, buckets, configuration and users tables, and the deployment's key):
CloudFormation exports (`exports`, the default) or the Parameter Store values a
0.7.0 host publishes under `/idp/<MainStackName>/` (`ssm`), resolved when the
extension stack is deployed or updated. On a host that publishes the contract,
`idp-cli deploy --wait` and `idp-cli upgrade reapply-extensions` re-apply an
extension still on `exports` with `ssm` (`reapply-extensions --keep-exports`
leaves it on `exports`).

A **Config Pairing** wizard builds a matched pair from an existing base profile: an
initiating profile carrying the preprocessing hook, and a companion profile with the
base's settings and preprocessing switched off, so the redacted copy does not run a
hook inherited from `default`. Redaction applies only to documents processed under
the initiating profile. A
**Redaction Report** tab shows a metadata-only audit; the original→synthetic PII
mapping is **opt-in**, stored in a feature-owned encrypted DynamoDB table, and
RBAC-gated. Flagged **experimental**.

## 2. Architecture

```mermaid
flowchart TD
    SFN[Step Functions] --> Disp[Pipeline Hooks Dispatcher]
    Disp -->|"tag idp:feature-id"| Hook[PiiAnonymizerHookFunction]
    Hook -->|read original| S3In[(S3 Input Bucket)]
    Hook -->|"detect PII (raw document!)"| Bedrock[Amazon Bedrock]
    Hook -->|"write REDACTED copy + config-version tag"| S3In
    Hook -->|"opt-in: original -> synthetic map"| MapT[(RedactionMappingTable<br/>SSE, PITR, feature-owned)]
    Hook -->|metadata-only audit| AuditT[(Redaction audit table)]
    Hook -->|halt true or false| Disp

    Report[Redaction Report tab] -->|"GET /report/docId/mapping"| FeatAPI[Feature API]
    FeatAPI -->|"scope check vs UsersTable<br/>FAIL CLOSED"| Users[(Host UsersTable)]
    FeatAPI --> MapT
```

## 3. Threat Analysis

### PII.T01: Un-Redacted Document Content Reaches the Detection Model

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T01 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | The redaction step uses a **Bedrock model to detect** the PII it will remove. The document must therefore be sent to Bedrock **un-redacted** for that single detection call. An operator who deploys this feature believing "no PII ever reaches a model" is mistaken: PII does transit that one call. |
| **Attack Vector** | Not an attack so much as a **misunderstood control boundary** — an operator or auditor assumes an end-to-end guarantee the feature does not provide. It becomes a real exposure if the detection model is configured to a vendor/region that the deployment's data-residency policy excludes (see PM.T08). |
| **Impact** | PII is disclosed to the detection model endpoint. Where the configured model is an OpenAI GPT-5.x variant on `bedrock-mantle`, that is a **different model family** from the Anthropic/Nova default — a distinction that matters for vendor-approval and residency compliance. |
| **Likelihood** | High (it is the designed behavior on every document) |
| **Severity** | Medium (exposure is to an AWS-managed AI service inside TB4, not to a third party outside the account) |
| **Affected Components** | `PiiAnonymizerHookFunction`, Amazon Bedrock / `bedrock-mantle` |
| **Mitigations** | This limitation is **explicitly documented** in the feature docs and CHANGELOG rather than glossed over ("the redaction step itself uses a Bedrock model to *detect* the PII, so PII does transit that single detection call"). Exposure is to Bedrock within the customer's own AWS account boundary under TLS and IAM, with no training use. Crucially, the reduction is real for the **rest** of the pipeline: classification, extraction, assessment, and summarization — including their prompts, logs, and *stored results* — operate only on de-identified content, so the number of places PII is persisted drops substantially. |
| **Status** | **Accepted, documented residual exposure.** The redacted copy carries the original's document attributes unredacted, so attribute keys a companion profile lists in `classification.prompt_attributes` or `extraction.prompt_attributes` reach the models with their values. Recommend deployments with strict vendor constraints pin the detection model explicitly and verify it against their approved-model list. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### PII.T02: Redaction Loop / Re-Entrancy via Input-Bucket Writeback

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T02 |
| **Category** | STRIDE: Denial of Service |
| **Description** | The hook writes the redacted copy **back into the Input bucket**, beside the original. Since input-bucket writes are exactly what triggers processing (EventBridge → Queue Sender → Step Functions), a naive implementation would re-process the redacted copy, redact it again, write another copy, and loop indefinitely. |
| **Attack Vector** | Occurs spontaneously without a guard; an attacker could also attempt to defeat the guard by crafting filenames that mimic or evade the marker. |
| **Impact** | Unbounded recursive processing — Bedrock cost amplification, queue saturation, and Lambda concurrency exhaustion starving legitimate documents. |
| **Likelihood** | Low (guard present) |
| **Severity** | Medium |
| **Affected Components** | `PiiAnonymizerHookFunction`, S3 Input Bucket, EventBridge, Queue Sender |
| **Mitigations** | The redacted copy is written under the companion profile, whose preprocessing the wizard switches off, so the hook does not run on the copy; the copy also carries `submission-source: pii-anonymizer`, which exempts it from prefix and attribute mappings, so no mapping moves it onto the initiating profile. The hook's **re-entrancy guard** recognises a copy it wrote by that `submission-source` metadata, which a browser upload cannot set; for a copy written before the hook stamped it, the fallback needs both the companion profile and the `(REDACTED)` marker in the name, so a name alone never exempts a document from redaction (extension 0.2.16). The host's concurrency counter (DynamoDB) and SQS bound total in-flight executions even if a loop began, and CloudWatch alarms surface abnormal execution rates. Trailing-slash pseudo-objects are skipped by the Queue Sender. |
| **Residual risk** | The guard relies on intake recording the hook's `submission-source` value; a principal with direct write to the Input bucket that sets that metadata is trusted as the hook. The host's concurrency counter and SQS still bound in-flight executions if a loop began. |
| **Evidence** | `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_a_copy_carrying_the_hooks_submission_source_is_skipped`; `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_a_marker_in_the_name_does_not_exempt_an_upload`; `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_an_unmarked_document_under_the_companion_profile_is_redacted`; UNVERIFIED: the citations cover the re-entrancy guard; the concurrency bound and alarms are not matched to a test |

### PII.T03: Redaction Bypass — Un-Redacted Document Processed on Hook Failure

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T03 |
| **Category** | STRIDE: Information Disclosure, Tampering |
| **Description** | If the preprocessing hook errors, times out, or is silently skipped, the pipeline could proceed to process the **original, un-redacted** document — defeating the entire control while appearing to succeed. This is the classic fail-open failure mode for an inline security control. |
| **Attack Vector** | An attacker submits a document crafted to crash or time out the hook (e.g. a pathological PDF, or one large enough to exceed the hook's Lambda budget), causing the pipeline to fall through to processing the raw original. |
| **Impact** | PII flows into classification/extraction prompts, logs, and stored results — precisely the outcome the feature exists to prevent — while the run reports success. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | Pipeline hooks dispatcher, `PiiAnonymizerHookFunction`, workflow state machine |
| **Mitigations** | **The design is fail-closed**: `onError: fail` is **terminal** — a failed hook stops the execution rather than falling through to processing the un-preprocessed original. This is the correct posture and is the key control for this threat. The hook is provisioned with a deliberately heavy timeout/memory allocation because vision/LLM detection over a multi-page document is expensive, reducing spurious timeouts. `PREPROCESSING` is a distinct, visible document status (abortable like other in-flight statuses), so a stuck document is observable rather than silent. In *redact copy and stop* mode the host deletes the original, every S3 version and its tracking record after the hook halts the run. |
| **Residual risk** | Fail-closed behavior depends on the hook being configured with `onError: fail`; an operator who sets a permissive `onError` re-opens this. Recommend documenting `onError: fail` as **mandatory** for redaction use cases (as opposed to optional enrichment hooks) and, ideally, validating it at config-import time when the registered hook is the PII feature. In *redact copy and stop* mode a document in a format the hook cannot redact, or one it cannot process for want of its bucket configuration, stops the run rather than being processed unredacted; in *continue* mode it passes through with a warning. Redaction applies only to documents that resolve to the initiating profile ([Which documents are redacted](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/extensions/pii-anonymizer.md#which-documents-are-redacted)): an upload naming another profile, a prefix or attribute mapping, a Test Studio run, or a reprocess under another profile processes the document without the hook. A reprocess that names no profile keeps each document on the profile it was last processed under, so activating the initiating profile or moving a mapping does not move earlier documents onto it; a reprocess that names the initiating profile in stop mode runs the hook and deletes the original. |
| **Evidence** | `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_unsupported_format_stops_the_run_in_stop_mode`; `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_unknown_mode_with_an_unsupported_format_stops_the_run`; `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_unsupported_format_passes_through_with_a_warning_in_continue_mode`; `feature-platform/pii-anonymizer/hook/tests/test_handler.py::test_missing_bucket_environment_stops_the_run_in_stop_mode`; UNVERIFIED: the citations cover the stop-mode refusals; the terminal `onError: fail` state and the original's deletion are not matched to a test here |

### PII.T04: Redaction Mapping Table as a Re-Identification Oracle

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T04 |
| **Category** | STRIDE: Information Disclosure, Elevation of Privilege |
| **Description** | When the opt-in mapping is enabled, the `RedactionMappingTable` stores the **original → synthetic** PII correspondence. This table is a **re-identification oracle**: anyone who can read it can reverse the de-identification for every document processed, making it strictly more sensitive than any single document. It is the highest-value data store the feature creates. |
| **Attack Vector** | A user without access to the original document's configuration version attempts to read the mapping via the feature API; or an attacker reaches the table directly through a compromised role, a DynamoDB export/backup, or the host's `getFileContents` presigned-read gadget (UI.T06). |
| **Impact** | Complete reversal of PII redaction across all processed documents — the worst-case confidentiality outcome for this feature. |
| **Likelihood** | Low |
| **Severity** | **High** |
| **Affected Components** | `RedactionMappingTable`, feature API `GET /report/{docId}/mapping`, host `UsersTable` |
| **Mitigations** | Storage is **opt-in**, not default. The table is **feature-owned** (in the feature's own stack, not a host table), with `SSESpecification` encryption and PITR. Access is **RBAC-gated to users whose `allowedConfigVersions` include the *original* document's config version** — the hook deliberately records the original's config version so the report can make that decision. Critically, the scope lookup **fails closed on both halves of the decision**: each lookup key is read from its own claim and nothing else — the immutable Cognito `sub` for the `SUB#<sub>` pointer item, the `email` claim for the `EmailIndex` GSI — so neither is ever substituted for the other and a claims set carrying neither denies instead of resolving to an identifier that matches no `UsersTable` row (an empty page means "unrestricted", so a substituted identifier would have made an unresolvable caller an unrestricted one); and `_caller_allowed_versions` raises `ScopeLookupError` on a missing `UsersTable`, a caller with neither key, a `sub` that no pointer records when there is no email to fall back to, or any DynamoDB error on either key space, with both the mapping and report routes denying rather than treating a transient failure as "unrestricted". Resolving the `sub` first is what keeps the gate applied to a caller whose address has diverged from their row, which on this route would otherwise hand out a re-identification key. All three `/report*` routes answer the same 403 for that condition, so a failed lookup cannot be mistaken for a truthful empty report on what is an audit view. This is the same contract the host now enforces through `idp_common.config_scope` (AUTH.T07); the row is found by the host's own `idp_common.config_scope.find_scope_row`, which the feature API's image installs, and the claim, normaliser and matcher rules are restated here, and `scripts/tests/test_scope_lookup_fail_closed.py` covers this file for key provenance and failure handling — it has no rule about the *matcher*, so the glob-matching restatement beside it is behaviourally identical today with nothing mechanical holding it there. Both single-record routes resolve the caller's **scope before the record**, so a caller whose scope cannot be evaluated receives the same 403 body whatever `documentId` they name; the ordering is the control, and reversing it would restore a one-bit-per-probe oracle over the audit table's contents. **Residual:** the `sub` join applies only to a host `UsersTable` row that records a `sub` — a row the host's back-fill has not reached still resolves on email alone (see AUTH.T07 residual 1) — and none of this has been exercised against a live deployment. The feature API sits behind its own HTTP API JWT authorizer and reads the group claim with the host's parser, `idp_common.cognito_groups.groups_from_claim`, so a malformed claim reads as no groups there as on the host; `scripts/tests/test_cognito_groups_vendored.py` asserts every claim read in shipped code goes through that parser. Which `UsersTable` the check reads, and which key protects the tables, is a host value resolved when the extension stack is deployed or updated; under `HostValueSource=ssm` it comes from the host's `/idp/<MainStackName>/` parameters, so a principal that can write those parameters decides it at the next update (the host-value surface is modelled in `feature-platform.md`). The mapping is reachable **only** through that gated route: it is stored in DynamoDB rather than S3 specifically so that the host's object-read path — `getFileContents`, `getFilePresignedUrl` and `getFilePresignedUrls` — **cannot** be used to bypass the gate. ⚠️ **Three server-side controls stand in front of an Output-bucket key, and not one of them is the decision this threat needs.** The `ANY_GROUP` floor is satisfied by every group, so it bounds who may ask and nothing else. The bucket allow-list bounds which bucket, not which object in it. And `document_scope` matches the **owning document's** `ConfigVersion` against the caller's `allowedConfigVersions`, which differs from the decision here in two ways: it is a deliberate no-op for a caller whose scope is unset, which is a host `UsersTable` row's default state because scoping is opt-in per user; and where it does apply it authorizes against the profile of the document that owns the key, whereas re-identification has to be authorized against the **original** document's config version — the value this hook records for precisely that reason, and the one an artifact of the redacted copy need not carry. A presigned URL is additionally a bearer capability for the life of its signature, while the report route re-evaluates the caller's scope on every request. Keeping the oracle out of any host-proxyable location is therefore still what makes this safe (UI.T06). The Redaction Report default view is metadata-only with no PII. |
| **Status** | **Mitigated.** This is the best-designed authorization path reviewed in this update; the fail-closed scope check and the deliberate S3-avoidance are both worth preserving as the reference pattern. Recommend a live test asserting an out-of-scope caller is denied the mapping route. |
| **Evidence** | `scripts/tests/test_scope_lookup_fail_closed.py`; UNVERIFIED: the citations have not been matched to each listed mitigation |

### PII.T05: Companion Config-Version Pairing Misconfiguration

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T05 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | In *redact copy and continue* mode, the original and the redacted copy coexist as separate documents, separated **only** by `allowedConfigVersions` RBAC on their respective config versions. If the pairing is misconfigured — the redacted copy tagged to the wrong version, or a user granted both versions — a user intended to see only de-identified content can read the original. |
| **Attack Vector** | An Admin misconfigures the Config Pairing wizard, or grants a user access to both paired versions; the user reads the original document's results. |
| **Impact** | PII disclosure to users the deployment intended to restrict to de-identified content. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | Config Pairing wizard, host config APIs, `allowedConfigVersions` |
| **Mitigations** | The **Config Pairing wizard** builds the matched pair from the chosen base profile, with preprocessing off on the companion, through host config APIs rather than requiring manual construction, and rewrites both profiles when run again on the same base, which removes the most likely source of hand-configuration error. The redacted copy is tagged to re-process under the **companion** version automatically. `allowedConfigVersions` enforcement is server-side and regression-gated (AUTH.T07). Choosing *redact copy and stop* eliminates this threat entirely — the original is deleted. |
| **Residual risk** | Correctness depends on the operator's group/scope assignments, which the feature cannot validate. Recommend *redact copy and stop* as the default for deployments whose goal is that PII never be readable, reserving *continue* for cases needing the original retained. For a caller whose `allowedConfigVersions` is set, the object-read operations apply the same scope to the document owning an Input- or Output-bucket key, so the partition holds for scoped users; a caller with no scope set can read both profiles' documents, which is UI.T06's residual. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### PII.T06: Token Vault as a Re-Identification Oracle (tokenize-and-restore mode)

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T06 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | In tokenize-and-restore mode the `TokenVaultTable` maps every token to the values it replaced, and the restricted bucket holds the original page images and the restored extraction results. Together they re-identify every tokenized document. |
| **Attack Vector** | A principal reads the vault or the restricted bucket directly, through a compromised role or a backup; or a host operation that proxies object reads is pointed at the restored results. |
| **Impact** | Reversal of tokenization for every document within the retention period. |
| **Likelihood** | Low |
| **Severity** | **High** |
| **Affected Components** | `TokenVaultTable`, `RestrictedBucket`, `PiiTokenizerFunction` |
| **Mitigations** | Both stores are **feature-owned** and outside the host's buckets, so the host's object-read operations (UI.T06) cannot reach them; only the tokenizer's role is granted them. Both are encrypted with the main stack's customer-managed key; the bucket denies non-TLS access, blocks public access and logs server access to a separate bucket. Both expire after `TokenizeRetentionDays`, one parameter for all of them, and the vault has **no point-in-time recovery** so an expired value cannot be restored from a backup. Error messages name tokens, never values. |
| **Status** | **Partially Mitigated.** |
| **Residual risk** | Reviewers reveal real values through `revealProtectedValues` and `protectReviewEdits`, which require a review role **and** the `PiiRevealer` capability group (kept out of `ANY_GROUP`, so it admits nothing alone), the document in the caller's profile scope, and a profile naming the provider; the provider records each call without values. The original page images it signs are bearer URLs for 300 seconds. A principal with the tokenizer role's permissions can read everything here. |
| **Evidence** | `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_postprocessing_writes_the_restored_result_to_the_restricted_bucket`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_a_residual_value_fails_closed`; `feature-platform/pii-anonymizer/tokenizer/tests/test_template.py::test_the_restricted_stores_are_encrypted_expiring_and_tls_only`; `nested/api-resolvers/src/lambda/value_protection_resolver/test_index.py::test_reveal_needs_a_review_role_and_the_revealer_group`; `scripts/sdlc/tests/test_api_rbac_groupless_and_annotator.py::test_no_operation_admits_a_capability_group_on_its_own`; `feature-platform/pii-anonymizer/tokenizer/tests/test_review.py::test_reveal_restores_values_and_signs_the_original_images` |

### PII.T07: Original Content Survives Tokenization (tokenize-and-restore mode)

| Attribute | Value |
|-----------|-------|
| **Threat ID** | PII.T07 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | A value can reach a model or a reviewer despite tokenization: a detection method misses it; it survives in one of the four OCR artifacts or in the page image; the original artifact survives as a noncurrent version in the versioned Output bucket; the configuration sends content to a model before OCR; or the tokenizer fails and the pipeline continues, or stops and leaves the OCR artifacts it had not yet rewritten in the Output bucket. |
| **Attack Vector** | A document crafted to make detection miss values or to crash or time out the tokenizer; or a profile misconfigured to use Blueprint mode or a model-based OCR backend. |
| **Impact** | PII reaches classification, extraction, assessment, summarization or rule-validation prompts, and the stored results. |
| **Likelihood** | Medium (for detection misses); Low (for the others) |
| **Severity** | High |
| **Affected Components** | `PiiTokenizerFunction`, pipeline hooks dispatcher, workflow state machine |
| **Mitigations** | One detection pass drives a consistent rewrite of all four OCR artifacts, and a value detected on any page is replaced on every page. After rewriting, every artifact is scanned for every detected value and the document **fails** if one survives. Models receive a placeholder page image (`text_only`, the default) or the tokenized page image (`masked`), in which each tokenized value is whited out with its token drawn in its place and Textract signatures and layout figures are blacked out; reviewers see the tokenized page image in both modes. Prior versions of every rewritten object are deleted. A page holding a tokenized word Textract gave no bounding box cannot be fully covered: in `masked` mode the document is refused, because models would read the uncovered word, and in `text_only` mode no review image is written for that page, so reviewers see the placeholder and the hook's result lists the page under `reviewImagesSkipped`. Detection reads more of the page when the profile asks: the opt-in parsed-text and confidence-text passes and misread-name matching (#2636), address lines joined only when the run reads as one address so two adjacent addresses keep separate tokens (#2652), and handwriting markers blanked before those passes so a value found across one is tokenized everywhere. A one-character detection is never tokenized. Amazon Comprehend detections that cannot be the value their type names are dropped rather than tokenized, so that numbers the extraction model needs keep their values (extension 0.3.9 and 0.3.10): an `ADDRESS` with no letter in it that is not a whole US ZIP or ZIP+4, and a `PHONE` with fewer than seven digits or shaped as an amount or part of one; a letters-only `ADDRESS` with no street, unit, PO box or state context is tokenized as a `NAME`, and a city, state and ZIP line reported apart from its street as city, state and ZIP tokens. The residual scan reads every text field of the artifacts, including the text column of `textConfidence.json`, but not its confidence scores. When the tokenizer fails at `postOcr`, or reaches 90 seconds before its Lambda timeout, it deletes the document's page artifacts in the Output bucket, with the versions this run wrote, before failing the document, so no untokenized artifact of the run is left for a reviewer or a later step to read; versions an earlier run pinned are kept, and reprocessing runs OCR and the tokenizer again. The Config Pairing wizard writes the detection model (`llm_model_id`) when the LLM method is chosen, and refuses to save that method without one; the tokenizer refuses a profile that names none. `make stacktest-pii-tokenize`, and the weekly `piitok` variant probe, push a generated page of synthetic values through a temporary tokenize profile on a deployed stack against real Textract and Comprehend, and fail if a value survives in any text artifact, a field holds no token or the wrong address component, or a value is restored into the wrong field (#2684). The `preprocessing` check refuses Blueprint mode, a non-Textract OCR backend and a profile whose `ocr.postHook` does not run the tokenizer with `onError: fail`. All three hook entries declare `onError: fail`, and a dispatcher timeout, crash or unreadable configuration at a point with such a hook fails the document instead of continuing. Custom patterns are validated and time-limited, and a timeout fails the document. |
| **Status** | **Partially Mitigated.** |
| **Residual risk** | **A value no selected method detects is not tokenized**, and anything the tokenized page image does not cover (an undetected value, content OCR did not read such as missed handwriting or a stamp) is visible: to the model in `masked` mode, and in both modes to reviewers without permission to see real values; both are documented. The residual scan only covers values that *were* detected, and a one-character value is left as it is. The dropped Comprehend detections are a deliberate trade: a letterless number Comprehend calls an address, or a short or amount-shaped number it calls a phone number, reaches the models untokenized, and an identifier of those shapes needs a custom pattern. The failure cleanup removes only the run's own versions of page artifacts; a failure of the cleanup itself is logged and the document still fails. The extra detection passes are off by default, so a value only they would find is untokenized on a profile that does not turn them on. The live check covers the parsed-text and confidence-text passes but not misread-name matching, because its generated page has no handwriting, and it runs by hand or weekly, not on a merge request; this review did not run it. |
| **Evidence** | `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_text_only_mode_skips_the_review_image_of_a_page_it_cannot_cover`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_a_one_letter_detection_is_never_tokenized`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_two_unrelated_addresses_on_adjacent_lines_are_not_joined`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_a_name_the_line_text_hides_is_found_on_the_parsed_text`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_an_address_the_markdown_joins_is_minted_as_its_components`; `scripts/tests/test_pii_tokenize_live_check.py::test_a_value_left_in_an_artifact_fails_and_names_where`; `make stacktest-pii-tokenize`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_tokenize_page_refuses_a_value_left_in_a_field_it_does_not_rewrite`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_case_variants_across_pages_share_one_token`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_no_prior_version_of_a_rewritten_artifact_survives`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_text_only_mode_shows_reviewers_the_tokenized_page`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_masked_mode_draws_the_token_over_the_tokenized_words`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_a_profile_this_mode_cannot_protect_is_refused`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_a_tokenizer_failure_leaves_no_page_artifact_in_the_output_bucket`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_the_tokenizer_stops_before_the_lambda_timeout_and_cleans_up`; `feature-platform/pii-anonymizer/tokenizer/tests/test_service.py::test_a_cleanup_failure_does_not_hide_the_tokenizer_failure`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_only_a_letterless_address_that_is_not_a_whole_zip_is_dropped`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_a_comprehend_phone_that_cannot_be_one_is_dropped`; `feature-platform/pii-anonymizer/tokenizer/tests/test_engine.py::test_the_text_column_of_the_confidence_table_is_still_checked`; `feature-platform/pii-anonymizer/ui-deployer/tests/test_tokenize_config.py::test_the_llm_method_without_a_model_is_refused_before_saving` |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Fail-closed hook error handling** | `onError: fail` is terminal — no fall-through to the un-redacted original | PII.T03 |
| **Pre-inference redaction** | Hook runs first, before routing/OCR; downstream stages see only de-identified content | PII.T01 (partial) |
| **Re-entrancy guard** | The hook's `submission-source` metadata on the copy (a name marker alone never exempts a document) plus the companion profile's preprocessing switched off prevent redaction loops | PII.T02 |
| **Opt-in mapping storage** | Mapping stored only when explicitly enabled | PII.T04 |
| **Feature-owned encrypted storage** | `RedactionMappingTable` with SSE + PITR, in the feature's own stack | PII.T04 |
| **Fail-closed scope check** | `_caller_allowed_versions` raises rather than defaulting to unrestricted | PII.T04 |
| **DynamoDB-not-S3 storage choice** | Deliberately avoids the `getFileContents` presigned-read bypass (UI.T06) | PII.T04 |
| **Config Pairing wizard** | Automated companion-version cloning instead of manual setup | PII.T05 |
| **Visible `PREPROCESSING` status** | Distinct, abortable status makes a stuck/failed hook observable | PII.T03 |
| **Metadata-only default report** | Redaction Report shows no PII unless the gated mapping view is used | PII.T04 |
| **Four-artifact rewrite with residual scan** | One detection pass rewrites every OCR artifact; a surviving detected value fails the document | PII.T07 |
| **Prior-version purge** | Rewritten Output-bucket objects lose their earlier versions | PII.T07 |
| **Failure cleanup** | A tokenizer failure, or a run reaching 90 seconds before its timeout, deletes the run's page artifacts from the Output bucket before the document fails | PII.T07 |
| **Tokenize-mode configuration check** | `preprocessing` refuses Blueprint mode, a non-Textract OCR backend, a tokenizer hook without `onError: fail`, and a hook or a routing table at `post_ocr` that would read the text or run the document again before the tokenizer. A save refuses such a table too | PII.T07 |
| **Fail-closed dispatch faults** | A dispatcher timeout or unreadable configuration at a point with an `onError: fail` hook fails the document | PII.T03, PII.T07 |
| **Feature-owned restricted stores** | Vault and restricted bucket outside host buckets, CMK-encrypted, expiring together, no PITR on the vault | PII.T06 |
| **Live tokenize check** | `make stacktest-pii-tokenize` and the weekly `piitok` probe: synthetic values through real Textract and Comprehend; fails on a surviving value, a missing or mistyped token, or a mis-restored field | PII.T07 |
| **Log storage** | Every function's log group is retention-bounded and its role denied `logs:CreateLogGroup` on it (#2736); the tokenizer's, the image bootstrap's and the upgrade neutraliser's groups use the deployment's key, as does the feature API's access log group (`/<stack>/apigateway/FeatureApi`, one line per request, never a body), while the hook's, the feature API function's and the UI deployer's use CloudWatch Logs' default encryption (pinned per group in `scripts/tests/test_log_group_encryption.py`) | PII.T01, PII.T06 |
| **Hook tag gating** | Dispatcher invokes only same-account, same-Region Lambdas tagged `idp:feature-id` or named `GENAIIDP-*` | FEAT.T03 |

## 5. Open Items

| Item | Threat | Status |
|------|--------|--------|
| Detection call sees un-redacted PII | PII.T01 | **Accepted, documented** — verify detection model against approved-vendor list |
| Re-entrancy guard trusts the `submission-source` value intake records | PII.T02 | **Accepted** — a principal with direct Input-bucket write is trusted as the hook |
| `onError: fail` not enforced for redaction hooks | PII.T03 | **Open** — recommend validating at config-import for this feature. Tokenize mode checks its own entries at `preprocessing`, but that check is advisory unless the `preprocessing` entry already declares `onError: fail`: a refusal from an entry set to `continue` is logged and the document proceeds |
| Detection misses are not tokenized | PII.T07 | **Accepted, documented** — add custom patterns for identifier formats the other methods miss |
| Original page image URLs are bearer capabilities | PII.T06 | **Accepted** — 300-second lifetime, issued only after the reveal checks |
| No live test for out-of-scope mapping denial | PII.T04 | **Open** — add to feature tests; the tokenize live check (#2684) covers tokenization, not this route |
| The hook's and the feature API's log groups use CloudWatch Logs' default encryption, not the deployment's key | PII.T01, PII.T04 | **Open** — recommendation: pass the host key, as the tokenizer's group already does |
| `allowedConfigVersions` partitioning undercut by UI.T06 | PII.T05 | **Partially addressed** — the object-read path now applies `allowedConfigVersions` to the Configuration-bucket key *and* to the document owning an Input/Output-bucket key, and the browser's Identity Pool role grants no S3, so the partitioning is no longer readable around for a **scoped** caller; an unscoped one is unaffected, which is UI.T06's residual |
| Feature flagged **experimental** | All | Expected to harden before GA |
