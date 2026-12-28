---
title: "Sample: Health Insurance Review"
description: "The use-case extension sample"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Sample: Health Insurance Review

> **This is a sample, not the Claims Processing product.** It exists to show how
> a *use-case* extension is built on the Feature Platform. A full,
> production-grade claims solution is planned as a separate AWS Marketplace
> offering — this demo is intentionally minimal and is not it.

**Sample: Health Insurance Review** is the bundled *use-case* sample feature for
the [Feature Platform](../feature-platform.md) — the counterpart to the simpler
*feature add-on* sample,
[Sample: Document Status](sample-document-status.md). Where Document Status is a minimal
contract reference, this sample demonstrates a complete industry vertical —
health insurance claims — exercising the parts of the platform Document Status
does not: a **config preset** applied at install, a **pipeline hook**,
**host API calls from a feature UI**, and a multi-route feature API. It
builds directly on the
accelerator's [rule validation](../rule-validation.md) capability.

## What it does

Adds a **Claims Review** page with two tabs:

1. **Claims Dashboard** — lists every document that has run through rule
   validation, with a deterministic claim status, the Pass / Fail / Information
   Not Found counts, and a drill-down showing each rule's recommendation,
   supporting pages, and reasoning (plus the full markdown summary).
2. **Rules Discovery** — upload a payer policy document and the host's Rules
   Discovery pipeline extracts the validation rules into a configuration
   profile, which the tab then renders as a browsable rule set. The tab is shown
   to Admins and Authors only, the roles the host's discovery operations admit.

## Claim status

The claim status is derived **deterministically** (no LLM) by the feature's
`postRuleValidation` hook from the consolidated rule-validation summary:

| Condition                                            | Status                        |
| ---------------------------------------------------- | ----------------------------- |
| Every rule recommendation is **Pass**                | **Clean claim**               |
| Any rule recommendation is **Fail**                  | **Review required**           |
| No failures, but rules are **Information Not Found**  | **Insufficient documentation** |

## How it works

It exercises the full host contract:

- **Config preset (with the hook baked in)** — the feature bundles a
  prior-authorization rule-validation configuration
  (`config-preset/claims-config.yaml`). At install, the feature's ui-deployer
  injects its `postRuleValidation` hook into the preset's
  `rule_validation.postHook` (using the hook Lambda's resolved ARN), then calls
  the host's `applyFeatureConfigPreset` mutation, which writes the preset as a
  **non-active** configuration profile
  (`sample-health-insurance-review` — one profile, a revision per release). An admin reviews and activates
  it from the **Configuration** page — installing the feature never silently
  changes the active configuration. Because the hook lives **inside** the preset
  profile, activating that profile brings the rules and the hook together
  atomically.
- **Pipeline hook** — after rule validation completes for a document, the host's
  pipeline-hooks dispatcher (which reads hooks from the configuration profile the document is processed
  under — the active one unless another was chosen at upload)
  invokes the feature's hook Lambda, which derives the claim status and records
  it in the feature's own DynamoDB table, with whether a reviewer had completed a
  review (`reviewed`) and what started the run (`runKind`). A document held in a
  review queue reaches the hook twice, before the review and after it, and the
  later status replaces the earlier one; a document whose review is rejected keeps
  the status recorded before the review. The hook is shipped as part of the
  config preset above rather than via a separate `registerFeatureHooks` call —
  that keeps it attached to the very profile the admin activates, instead of
  being orphaned in whatever profile happened to be active at install time.
- **Feature API** — an HTTP API + Lambda (Cognito-authenticated) over that table
  with routes for the claim list (filterable by status/time window), a single
  claim's detail (merged with the consolidated summary from the output bucket),
  and the markdown summary.
- **Host operations from the feature UI** — the Rules Discovery tab calls the
  host's own `uploadDiscoveryDocument`, `listDiscoveryJobs`, and
  `getConfigVersion` operations directly, through the signed-in REST client the
  host exposes to features (`window.IdpFeatureHost.generateClient`). (Rules
  Discovery requires the **Admin** or **Author** role, so the tab is offered only
  to a user whose ID token carries one of those groups; a Reviewer, Annotator or
  Viewer sees the Claims Dashboard alone. The host API enforces both operations
  either way.)

## Installing

Claims Review is bundled with the accelerator and listed in the catalog, but —
as a reference sample — it sets `showInNav: false`, so it has no nav entry of
its own until installed. Open **Extensions → Browse catalog** in the nav,
select **Sample: Health Insurance Review**, and install it from its feature
page with one click. Once installed it gets its own entry in the
**Extensions** nav.

After installing:

1. Open **Configuration**, find the `sample-health-insurance-review` profile, and
   **activate** it.
2. Upload a prior authorization packet of your own to the input bucket; the
   repository ships no sample document for this feature. The policy classes of
   the bundled preset apply to a document whose file name matches their
   `x-aws-idp-document-name-regex`: a name that contains `prior_auth`,
   `pa_packet`, `medicare` or `medicaid`, for example `prior_auth_packet.pdf`.
   The policy rules are National Correct Coding Initiative (NCCI) rules about
   surgical procedures, such as global periods, bundling and separate
   procedures. **Information Not Found** is the recommendation for a policy
   rule the packet holds no information for.
3. When processing finishes, the claim appears in the **Claims Dashboard** with
   its status and per-rule breakdown.
4. In the **Rules Discovery** tab, upload a payer policy document of your own
   (a PDF), watch the job run, and browse the discovered rules.

## Source & authoring

The full source lives in
[`feature-platform/sample-health-insurance-review/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/tree/main/feature-platform/sample-health-insurance-review).
For the host contracts it builds on — pipeline hooks and config presets — see
the [Feature Platform Developer Guide](../feature-platform-developer-guide.md).
