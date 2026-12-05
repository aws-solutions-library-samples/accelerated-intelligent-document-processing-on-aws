---
title: "Workflows design"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Workflows design

Workflows let a business process run on the IDP Accelerator as a **case**. A case runs the
existing document processing steps under chosen profiles, evaluates DMN decisions over the
results, puts judgment calls in front of people, waits for missing documents, and ends
with a **verdict** that cites the rules and source pages it rests on. This page records the
design decisions for the open-source core: what was decided, why, and what is still
unverified. The operations are specified in [Workflow API](workflows-api.md).

Workflows are off by default. The `EnableWorkflows` stack parameter (`false` by default)
creates the `nested/workflows` stack, and nothing about the main stack changes while it is
`false`.

## Decisions

### Definition format: `idp-workflow/1`, aligned with the Open Workflow DSL

A workflow definition is an `idp-workflow/1` JSON document. Its field names follow the
Open Workflow Specification DSL (formerly CNCF Serverless Workflow) wherever the two
overlap: `input.schema`, `output.schema`, `export.as` into a shared context, and named
tasks. It is not itself a DSL document. The alternative was to write definitions as DSL
1.1 documents and compile a subset of the DSL.

We checked the DSL's `main` branch (schema `$id` `…/schemas/1.1.0/workflow.yaml`) on
2026-12-05. These facts decided it:

1. **JSONata is permitted, but a runtime that cannot evaluate jq is not conformant.** The
   DSL says "All runtimes **must** support the default runtime expression language, which
   is `jq`" and "Runtimes **may** optionally support other runtime expression languages",
   selected with `evaluate.language`, which is a free string. A document declaring
   `evaluate.language: jsonata` is therefore valid against the schema (assumption A-26
   holds for documents). However, these workflows compile to Step Functions, which
   evaluates JSONata natively and jq not at all. A runtime built that way breaks the
   MUST, so calling the format "Open Workflow DSL" would claim a conformance the runtime
   does not have.
2. **The DSL does not say how its runtime arguments bind in another language.** `$context`,
   `$input`, `$output` and the rest are defined for jq. Their meaning in JSONata would be
   ours to define in any case.
3. **There is no maintained Python SDK for DSL 1.x.** The Python SDK conforms to DSL 0.8,
   and its last PyPI release was in 2022. Validation would have to be built from the raw
   schema either way.
4. **The custom-function call form is ambiguous for our step kinds.** A catalog call is
   `{name}:{version}@{catalog}`, so `idp:run_profile` (a colon and no `@`) reads as a
   malformed catalog reference, and the DSL does not say what a runtime does with a call
   it cannot resolve.
5. **The conformance kit has no `listen`, `wait` or `fork` features**, which are the parts
   we most need, so a DSL subset would be untested exactly where it matters.

A DSL export (an `idp-workflow/1` revision written as a DSL 1.1 document with
`evaluate.language: jsonata` and a catalog of IDP functions) remains possible later,
because the data-flow fields already line up.

### Expressions: JSONata for flow, FEEL for decisions

* **JSONata** maps data and decides branches. Expressions are written `{% … %}`, the form
  Step Functions' JSONata states use, so they compile into the state machine with no Lambda
  between steps.
* **FEEL**, inside DMN models, makes every decision and does all arithmetic. FEEL numbers
  are decimals, so money is exact.

A definition contains no code: DMN models are checked before they are stored (see below),
JSONata runs only inside Step Functions, and FEEL runs only inside the DMN engine.

### Decision engine: Apache KIE Drools DMN in a Java 21 Lambda

The engine is `nested/workflows/src/dmn_engine`, a Maven project around Apache KIE Drools
DMN 10.2.0 (Apache-2.0). It evaluates every hit policy, full FEEL, literal expressions,
business knowledge models and decision requirement graphs. It runs in a Java 21 Lambda
with SnapStart. A static initializer compiles and evaluates a small model, so the snapshot
holds a warmed engine.

It is registered as `kie` in `idp_common.decision_tables.ENGINES`, beside `builtin`, and
implements the same `Engine` protocol. The client is
`idp_common/decision_tables/kie.py`. It is loaded only when a table names `kie`, so review
routing, which uses `builtin`, imports nothing new. Workflow decision steps call
`KieEngine.evaluate_model`, which evaluates whole models rather than one table.

**Build path.** Neither CI image (`python:3.13-bookworm`) nor the publishing environment
has a JDK, and the publisher must not need one. So the workflows stack builds the engine
jar in its own CodeBuild project during deployment, as the unified pattern builds its
container images. The publisher uploads the source as a content-addressed zip. A custom
resource starts the build only when no jar exists for that content hash, then returns the
jar's S3 key, and the function's `Code` names that key. The function is packaged as a zip
rather than an image because SnapStart does not support container images. Locally, `make
-C nested/workflows dmn-engine` runs Maven and the engine's JUnit suite in a
`maven:3-amazoncorretto-21` container, so a developer needs Docker but no JDK.

**Numbers.** On the wire between Python and the engine, amounts are JSON numbers written
as plain decimal text. Python reads and writes them as `Decimal` (`dumps_exact` and
`loads_exact`, which refuse a `float`), and Java reads them as `BigDecimal`. FEEL numbers
carry no scale: KIE returns 486.00 as `486` and 3780 as `3.78E+3`. The engine writes them
in plain notation (`3780`), and presenting an amount at two decimal places is the job of
whoever displays it.

**Dates.** A top-level input whose `typeRef` is `date`, `time` or `date and time` is
converted from ISO-8601 text. A date nested inside a structure stays text, and the model
converts it with FEEL's `date()`.

### Refusing code in DMN models

DMN lets a model name code. The engine refuses a model containing any of the following:

* a function definition or business knowledge model whose `kind` is not FEEL;
* a FEEL `external` function;
* an `import` of anything other than another DMN model in the same revision;
* a DTD.

It also refuses a model larger than 512 KB. The same rules exist twice:
`idp_common.workflows.dmn_guard` applies them before a model is stored, and `ModelGuard`
in the engine applies them before KIE loads anything. Both are tested against the same
malicious fixtures (`src/test/resources/malicious/`).

### Decision steps never pass on a missing value

A `decision` step names the decisions it `required`. Each of them must succeed with a
non-null result, otherwise:

* **Information not found.** When the null traces back, through the engine's trace, to an
  input that was missing or null, the step ends in `info_not_found`. The outcome names
  each missing input and the decision that needed it.
* **Refer.** Anything else refers, with the reason: a FEEL error, a decision that was not
  evaluated, an engine refusal, or a model that does not compile.

Both outcomes come from `idp_common.workflows.decision.interpret`.

A missing value is detected at the top level of the DMN context. A definition's `inputs`
expression therefore maps each fact a decision needs to its own input data element (for
example `'Date of service': $context.facts.bill.date_of_service`), rather than passing a
whole structure, so that a missing field is a missing input.

When an input is absent, KIE does not evaluate the decisions that depend on it and marks
them `SKIPPED`. It does not compute them as null. The trace still records each one with
the inputs it would have read, and that record is what `interpret` walks.

The `decision_evaluated` event records each decision with the inputs it read, its result
and the table rows it matched. A later reprocess of a document therefore cannot change
what a case was decided on.

### Data in the engine's tests is the data the Python side is tested against

`nested/workflows/src/dmn_engine/src/test/resources/golden/` holds requests and the
engine's real responses to them. The Java test `GoldenResponsesTest` fails if the engine's
answer to a recorded request drifts. The Python tests (`tests/unit/workflows/`) read the
same files as the engine's answers, so the semantics are tested against what the engine
actually returns, without a JDK in the Python suite. Regenerate them with
`make -C nested/workflows golden` and review the diff.

## Assumptions and open items

| Id | Item | Status |
|---|---|---|
| A-26 | A document with `evaluate.language: jsonata` is valid DSL | Verified for documents; a runtime that cannot evaluate jq is not conformant, which is why the format is our own |
| A-29 | KIE cold start with SnapStart and warm latency are acceptable | Unmeasured. Measured in M1 on the deployed engine |
| — | The engine Lambda has no network access | Not yet. It runs outside a VPC, so it has the Lambda default egress. Its role grants only its own logs, and it reads no files and calls no service. A VPC without NAT is planned with the deployment hardening |
| — | `jsonata` expressions are checked for syntax at validation time | Not yet. They are checked for their `{% … %}` delimiters only. Syntax errors surface when Step Functions validates the state machine at approval |
