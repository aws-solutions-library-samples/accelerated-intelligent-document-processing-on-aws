# PII Anonymization & Preprocessing Hook — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 1.3 |
| **Last Updated** | 2026-12-13 |
| **Applies to release** | v0.6.17 |
| **Feature** | `preprocessing` pipeline hook + bundled PII Anonymization extension |
| **Classification** | Internal |

> **New document.** The `preprocessing` hook point (v0.6.2) and the PII
> Anonymization extension had **no threat coverage**. This feature is unusual in
> that it is *itself* a security control — so its threats are largely about the
> control failing silently, or its own byproducts (the redaction mapping)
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
de-identified content. Two modes:

- *redact copy and stop* — the original is deleted; only the redacted copy remains
- *redact copy and continue* — original + redacted proceed as separate documents,
  partitioned by `allowedConfigVersions` RBAC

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
| **Mitigations** | Storage is **opt-in**, not default. The table is **feature-owned** (in the feature's own stack, not a host table), with `SSESpecification` encryption and PITR. Access is **RBAC-gated to users whose `allowedConfigVersions` include the *original* document's config version** — the hook deliberately records the original's config version so the report can make that decision. Critically, the scope lookup **fails closed on both halves of the decision**: each lookup key is read from its own claim and nothing else — the immutable Cognito `sub` for the `SUB#<sub>` pointer item, the `email` claim for the `EmailIndex` GSI — so neither is ever substituted for the other and a claims set carrying neither denies instead of resolving to an identifier that matches no `UsersTable` row (an empty page means "unrestricted", so a substituted identifier would have made an unresolvable caller an unrestricted one); and `_caller_allowed_versions` raises `ScopeLookupError` on a missing `UsersTable`, a caller with neither key, a `sub` that no pointer records when there is no email to fall back to, or any DynamoDB error on either key space, with both the mapping and report routes denying rather than treating a transient failure as "unrestricted". Resolving the `sub` first is what keeps the gate applied to a caller whose address has diverged from their row, which on this route would otherwise hand out a re-identification key. All three `/report*` routes answer the same 403 for that condition, so a failed lookup cannot be mistaken for a truthful empty report on what is an audit view. This is the same contract the host now enforces through `idp_common.config_scope` (AUTH.T07); the rule is restated here rather than imported because this extension ships as its own stack with no `idp_common` layer, and `scripts/tests/test_scope_lookup_fail_closed.py` covers this file for key provenance and failure handling — it has no rule about the *matcher*, so the glob-matching restatement beside it is behaviourally identical today with nothing mechanical holding it there. Both single-record routes resolve the caller's **scope before the record**, so a caller whose scope cannot be evaluated receives the same 403 body whatever `documentId` they name; the ordering is the control, and reversing it would restore a one-bit-per-probe oracle over the audit table's contents. **Residual:** the `sub` join applies only to a host `UsersTable` row that records a `sub` — a row the host's back-fill has not reached still resolves on email alone (see AUTH.T07 residual 1) — and none of this has been exercised against a live deployment. The mapping is reachable **only** through that gated route: it is stored in DynamoDB rather than S3 specifically so that the host's object-read path — `getFileContents`, `getFilePresignedUrl` and `getFilePresignedUrls` — **cannot** be used to bypass the gate. ⚠️ **Three server-side controls stand in front of an Output-bucket key, and not one of them is the decision this threat needs.** The `ANY_GROUP` floor is satisfied by every group, so it bounds who may ask and nothing else. The bucket allow-list bounds which bucket, not which object in it. And `document_scope` matches the **owning document's** `ConfigVersion` against the caller's `allowedConfigVersions`, which differs from the decision here in two ways: it is a deliberate no-op for a caller whose scope is unset, which is a host `UsersTable` row's default state because scoping is opt-in per user; and where it does apply it authorizes against the profile of the document that owns the key, whereas re-identification has to be authorized against the **original** document's config version — the value this hook records for precisely that reason, and the one an artifact of the redacted copy need not carry. A presigned URL is additionally a bearer capability for the life of its signature, while the report route re-evaluates the caller's scope on every request. Keeping the oracle out of any host-proxyable location is therefore still what makes this safe (UI.T06). The Redaction Report default view is metadata-only with no PII. |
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

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Fail-closed hook error handling** | `onError: fail` is terminal — no fall-through to the un-redacted original | PII.T03 |
| **Pre-inference redaction** | Hook runs first, before routing/OCR; downstream stages see only de-identified content | PII.T01 (partial) |
| **Re-entrancy guard** | `(REDACTED)` marker + guard prevents redaction loops | PII.T02 |
| **Opt-in mapping storage** | Mapping stored only when explicitly enabled | PII.T04 |
| **Feature-owned encrypted storage** | `RedactionMappingTable` with SSE + PITR, in the feature's own stack | PII.T04 |
| **Fail-closed scope check** | `_caller_allowed_versions` raises rather than defaulting to unrestricted | PII.T04 |
| **DynamoDB-not-S3 storage choice** | Deliberately avoids the `getFileContents` presigned-read bypass (UI.T06) | PII.T04 |
| **Config Pairing wizard** | Automated companion-version cloning instead of manual setup | PII.T05 |
| **Visible `PREPROCESSING` status** | Distinct, abortable status makes a stuck/failed hook observable | PII.T03 |
| **Metadata-only default report** | Redaction Report shows no PII unless the gated mapping view is used | PII.T04 |
| **Hook tag gating** | Dispatcher invokes only same-account, same-Region Lambdas tagged `idp:feature-id` or named `GENAIIDP-*` | FEAT.T03 |

## 5. Open Items

| Item | Threat | Status |
|------|--------|--------|
| Detection call sees un-redacted PII | PII.T01 | **Accepted, documented** — verify detection model against approved-vendor list |
| Re-entrancy guard trusts the `submission-source` value intake records | PII.T02 | **Accepted** — a principal with direct Input-bucket write is trusted as the hook |
| `onError: fail` not enforced for redaction hooks | PII.T03 | **Open** — recommend validating at config-import for this feature |
| No live test for out-of-scope mapping denial | PII.T04 | **Open** — add to feature tests |
| `allowedConfigVersions` partitioning undercut by UI.T06 | PII.T05 | **Partially addressed** — the object-read path now applies `allowedConfigVersions` to the Configuration-bucket key *and* to the document owning an Input/Output-bucket key, and the browser's Identity Pool role grants no S3, so the partitioning is no longer readable around for a **scoped** caller; an unscoped one is unaffected, which is UI.T06's residual |
| Feature flagged **experimental** | All | Expected to harden before GA |
