Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Evaluation Service

The Evaluation Service component provides functionality to evaluate document extraction results by comparing extracted attributes against expected values.

## Backend Integration

The evaluation service uses **[Stickler](https://github.com/awslabs/stickler)** as its backend evaluation engine (installed from PyPI; pinned in the top-level `pyproject.toml` — see `stickler_version.STICKLER_VERSION` for the resolved version). Stickler is an AWS open-source library that provides sophisticated comparison algorithms and flexible configuration options.

### Package layout — single import boundary

All code that touches `stickler.*` lives under `idp_common/evaluation/stickler_backend/`:

- `mapper.py` — IDP → Stickler schema-extension translation (`SticklerConfigMapper`).
- `model_factory.py` — build a `StructuredModel` subclass from an IDP config (`get_stickler_model`), including the two upstream-tagged shims (`make_model_fields_nullable`, `clean_null_descriptions`).
- `comparators.py` — `LLMComparator` and `register_idp_comparators()` (public-API registration).
- `results.py` — Stickler `compare_with` dict → IDP `SectionEvaluationResult` (no re-scoring; encodes R3).
- `doc_split.py` — thin adapters over `stickler.doc_split` for `load_sections_for_doc_split` and `compute_graded_packet_metrics` (R14).

Outside that boundary:

- `baseline_migration.py` — pure helpers for migrating stored evaluation
  baselines to/from the multi-instance shape (GitHub #715). The operational S3
  walker is `scripts/migrate_multi_instance_baselines.py` (dry-run by default,
  idempotent, `--direction unwrap` to roll back).

## Multi-instance classes (#715) — baselines must match the prediction's shape

A class flagged `x-aws-idp-multi-instance` extracts
`{"instances": [ …record… ]}`. Evaluation compares against a stored baseline **of
the same shape**, so a wrapped prediction against a flat baseline scores every
field as missing-on-one-side: the class reads ~0 accuracy and nothing explains
why. This is the single biggest risk the feature introduces.

Three things handle it:

1. `stickler_backend/mapper.py` `build_all_stickler_configs` wraps each class
   before translating it. Built from the flat schema, the prediction's only key is
   `instances`, zero declared fields match, and the section **silently scores
   0.0**.
2. ⚠️ **Report granularity degrades, and the obvious fix is wrong.** For a wrapped
   class every row's `expected_key` is `instances[i].Field`, so
   `contract.py` `row_root_attribute` groups them all under the single attribute
   `instances`: the per-attribute report is one giant attribute rather than one per
   field. Stepping past the synthesized root here was tried and **reverted** — it
   made the helper return `CheckNumber`, which matches no attribute at all, because
   the attribute list is built from the class SCHEMA and a wrapped class has exactly
   one property. All 24 of Stickler's `field_comparisons` rows were then dropped
   from `field_comparison_details` (measured live), emptying the report's per-field
   drilldown and the UI's mismatch highlighting, which joins on `expected_key`.
   Section metrics stayed correct, so accuracy still read 1.000 with an empty
   drilldown — invisible in the numbers. Recovering per-field granularity means
   changing how the ATTRIBUTE LIST is constructed for a flagged class, not how rows
   are keyed.
3. `service.py` `_warn_on_multi_instance_shape_mismatch` logs a warning naming the
   migration command when the two shapes disagree, in **either** direction
   (rollback fails just as silently). Advisory only; it never changes a score.

## Confidence-curve keys (`curve_store.py`)

⚠️ **Key-shape change.** `flatten_confidences` / `flatten_values` used to key the
list index off list *length* (`prefix if len(node) == 1 else prefix[i]`), so any
single-element list lost its index: a one-row table keyed `Transactions.date`
while a two-row table keyed `Transactions[0].date`. They now key off *depth* — only
the outer `explainability_info` wrapper is un-indexed — so a list is always
`Field[i].Sub`.

Both are **public** and exported from `idp_common.evaluation`, because the join they
make possible — a confidence keyed identically to the value it scores — is needed
outside this module: by the HITL review function, and by the benchmark harness, which
joins these paths to a synthetic corpus's per-cell ground truth to measure calibration
(GitHub #935). Reach for these rather than writing a second walk; a private copy
drifts from the shape stored curves are keyed by.

**When your traversal cannot be one of those two functions, take the rule and not
the walk.** `field_child_path(prefix, key)` and `list_child_path(prefix, index)` are
the two path-segment rules the pair is built from, and they are exported for that
case. `test_set_resolver`'s two confidence walkers are the worked example: one needs
the `confidence_threshold` sitting beside each score, which `flatten_confidences`
skips, and the other needs an **empty list** to count as an absent field, which
`flatten_values` cannot report because an empty list has no scalar leaf. Both keep
their own traversal and import the two rules, so the keys stay interchangeable with a
stored curve's while the payload-specific parts stay where they belong. A second copy
of the *rule* is what went wrong before
([#1066](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1066)):
the resolver carried the length-keyed version, so a one-row table keyed
`Transactions.Date` there and `Transactions[0].Date` here.

Consequence to be honest about: a list whose length *varied* never joined and now
does. But a list that was **always** single-element joined fine before, and its
stored history is now orphaned — there is no migration and no read-side fallback,
so those curve points will not join with new ones.

Everything else — `service.py` (orchestration), `models.py` (dataclasses),
`stickler_mapper.py` / `llm_comparator.py` (thin re-export shims for
backward compatibility) — is backend-agnostic. A future Stickler upgrade is
a one-package review, not a cross-cutting hunt.

The cross-Lambda `results.json` contract (S3 key template, `compare_with`
flag set, result-version stamp) is formalized in `contract.py` — bump
`STICKLER_RESULT_VERSION` when the raw Stickler blob shape changes.

Every `AttributeEvaluationResult` in `results.json` carries two provenance
keys sourced from Stickler 1.0's `spec.explain()` (added at
`STICKLER_RESULT_VERSION=3.0`):

- `inference_source` — `"configured"` if the operator supplied
  `x-aws-idp-evaluation-method` for the leaf, `"auto-inferred"` if
  Stickler's inference picked the comparator (root-schema
  `x-aws-stickler-infer-unspecified: true`).
- `inference_why` — Stickler's decision trace as a list of short strings
  (`type:str → LevenshteinComparator@0.7`,
  `name-token:invoice_id → ExactComparator@1.0`, …), for a container this
  is the concatenation of every descendant leaf's trace.

The Test Studio "Compare Test Runs" resolver diffs these keys to render
the Comparator Changes panel; if you add a third source class in the
future, extend `stickler_backend/results.py::_label` at the same time so
the panel doesn't fall through to "auto-inferred".

The IDP evaluation service provides an abstraction layer through `SticklerConfigMapper` that:

- Translates IDP evaluation extensions (`x-aws-idp-evaluation-*`) to Stickler format
- Maintains backend-agnostic configuration in IDP
- Enables seamless integration with Stickler's advanced evaluation capabilities

### Confidence Calibration Metrics

Bulk evaluation surfaces the standard calibration metrics:

- **ECE (Expected Calibration Error)**: Measures how well confidence scores match actual accuracy (0.0 = perfect calibration)
- **Brier Score**: Mean squared error between confidence and outcome (lower is better; 0.0 = perfect, 0.25 = random)
- **AUROC**: How well confidence discriminates correct from incorrect predictions (1.0 = perfect discrimination)
- **Per-Field Metrics**: Field-level calibration analysis to identify poorly calibrated fields
- **Coverage Tracking**: Ratio of fields with confidence data to total fields

These are computed in the aggregation Lambda via Stickler's `BulkStructuredModelEvaluator` (see `patterns/unified/src/test_execution_aggregation_function/index.py`).

**The aggregation reads documents in document-key order.** `_load_comparison_results`
loads the documents' `results.json` in parallel but hands their comparisons to Stickler,
and sums their scores, sorted by document key, whatever order the tracking-table scan
and the loader threads produce. Stickler's error capture at a review budget breaks ties
between equal confidences by input order, so without a fixed order it moved by whole
errors between two aggregations of the same results (#2133). Ties are still broken by
position: within one field by document key, and in the `overall` figure by field first
(Stickler builds that list field by field, in first-seen order) and then by document key.
awslabs/stickler#601 tracks making the metric independent of order altogether.

`EvaluationService.evaluate_document` likewise evaluates a document's sections in
parallel but folds their results in section order, so the document's
`weighted_overall_score` and its `excluded_sections` list do not depend on which section
finished first. A transient failure in any section still cancels the sections not yet
started and leaves as `TransientError`.

**A confidence Stickler cannot score is treated as missing.** Stickler's
`ConfidencePair` accepts only a finite number in [0.0, 1.0] and raises on anything
else, and it does so inside `compare_with`, after the tolerant model build, so one such
value used to fail the evaluation of its whole section as `schema_configuration_error`
(#2295). `empty_values.usable_confidence` is that rule, applied before Stickler sees a
value: the rich-value conversion in `EvaluationService`, the empty-prediction record
below, and every reader in the aggregation Lambda (which skip such a value in results
written earlier). The field is still evaluated, without a confidence, and a warning
names it. The value is never clamped: a model answering on a percentage scale writes
`100`, and 1.0 in its place would hide that (#1395). The assessment step reports a
numeric out-of-range value as an `assessment_confidence_out_of_range` processing issue;
a non-numeric one is visible only in the evaluation log. The warning names at most
`MAX_UNUSABLE_NAMED` fields and counts the rest. The attribute's `confidence` in the
report still shows what assessment stored.

**Empty predictions are reported separately.** `_remove_none_values` drops every `None`
before the Stickler models are built, so Stickler's `prediction_confidences` has no entry
for a field the extractor returned as null, and the `overall` and `fields` figures above
are computed without those fields. A scorer that rates a missed field above correctly
found values is invisible there (#2033 measured AUROC 0.68 without empty values and 0.56
with them). `empty_values.py` closes that gap without changing those figures:

- `EvaluationService.evaluate_section` records the confidence of each empty prediction
  Stickler omitted under `empty_prediction_confidences` in the section's
  `stickler_comparison_result` (`STICKLER_RESULT_VERSION` 3.1).
- The aggregation Lambda's `_empty_value_confidence_metrics` writes
  `confidence_metrics.empty_values`: `count` and `wrong` (every empty prediction and how
  many had a ground-truth value), `with_confidence`, `overall` (AUROC / ECE / Brier over
  the empty predictions alone), `including_empty` (the same over every scored field with
  them added) and `sections_without_record` (sections written before 3.1, whose null
  predictions are counted but cannot be scored).
- "Empty" is `contract._is_empty_value`, the predicate that already decides the `tn` /
  `fn` verdict, exposed as `empty_values.is_empty_prediction`. A row with no string
  `actual_key` (a ground-truth list item with no predicted counterpart) is not an empty
  prediction, because no predicted field exists to carry a confidence.
- The module is standard-library only so that the benchmark harness can import the same
  predicate: `benchmarks/harness/analyze.py` already counts empty cells in its own
  calibration join and reports how many it included as `calibration_empty_observations`
  and `calibration_empty_wrong`.

### Confidence→accuracy curve and the review-effort estimator

`confidence_curve.py` and `curve_store.py` implement the engine behind Test
Studio's "how many documents must I review?" estimate. They answer it from a
measured `P(correct | confidence)` curve rather than a fixed heuristic.

**Import-safety note.** Both modules depend only on the standard library and
boto3 — deliberately, because the Lambdas that use them (the test-set resolver,
the HITL review function) run on the shared base layer, which excludes the
`[evaluation]` extra and its ~50MB of Stickler dependencies. For the same reason
`evaluation/__init__.py` resolves `EvaluationService`, `SticklerConfigMapper` and
`LLMComparator` **lazily** via a module-level `__getattr__`; importing them
eagerly made every module in the package un-importable without the extra.
Accessing a Stickler-backed name without it installed raises an error naming the
extra rather than an opaque `ModuleNotFoundError` at cold start.

**The curve** is a reliability table: per-confidence-bin counts of
`(observations, correct)`. Chosen over a fitted model (e.g. isotonic regression)
because it is explainable, ~230 bytes serialized, and additive — folding in new
observations is two counter increments per bin, which lets `CurveStore` use
DynamoDB `ADD` and stay correct when several reviewers finish at once. The bin
edges match Stickler's `ECEMetric`, so its output folds in without rebinning.

**Three observation sources**, in increasing fidelity:

| Source | Where it is recorded | Covers |
|---|---|---|
| Prior | `CurveStore.get_global_prior()` | Cross-set fallback for a cold start |
| Human review | `complete_section_review` → `record_curve_observations` | Low-confidence range (review is worst-first) |
| Scoring run | aggregation Lambda → `add_ece_bins` | The full range, including high confidence |

A field a reviewer *changed* is an incorrect observation; one they *left alone* is
correct. `observations_from_baseline_review` derives those pairs by diffing the
drafted label against the saved one — which is why the review Lambda must read
the previous baseline **before** overwriting it.

Curves are keyed by `(test set, configuration profile, confidence fingerprint)` since
confidence semantics shift across models and assessment settings (`curve_sk`:
`curve#<profile>@<fingerprint>`, #698). Every observation is also folded into the
profile's pooled key `curve#<profile>`, the set aggregate `curve#_aggregate` and the
global prior, and `get_curve(test_set_id, config_version, fingerprint)` reads them
in that order, reporting which one it served in `served_from` (`revision` |
`config` | `aggregate` | `none`). The fingerprint is computed by the test runner
from the configuration it captures (`ConfidenceFingerprint` on the run item), copied
onto draft labels by the harvest (`metadata.confidence_fingerprint`), and read from
those two records by the aggregation function, the review Lambda and the estimate —
all three at once, because keying only one site would split the scoring and review
observations across two keys.

**Safety.** `estimate_for_target` never returns a bare number. It reports an
`EstimateConfidence` state (`prior` / `partially-measured` / `measured` /
`unreliable`), a `CalibrationHealth` block, and a docs-to-review *range* that
widens when the curve is prior-driven. Two failure modes are detected explicitly
because either would let the estimator certify an inaccurate set:

- **Overconfident** (wrong *and* confident) — errors hide in the high-confidence
  zone worst-first review never visits. Detected from ECE plus a high-confidence
  accuracy gap; mitigated by `audit_sample_size`, a random sample of that zone.
- **Degenerate** (confidence barely varies) — no signal to rank by. **ECE does not
  catch this**: a single populated bin is trivially well-calibrated, so bin
  coverage is tracked as an independent signal.

Either sets `estimateConfidence="unreliable"` and `recommendReviewAll=True`.

**Cost does not grow with the set.** The worst-first ordering is held as
`(confidence, count)` runs, so a caller that extrapolates a bounded sample across a
large set passes the sample with `doc_counts` (one multiplicity per confidence)
instead of a list as long as the set; the test-set resolver does this. Review
depth is found by binary search over the runs, and `burndown` holds every depth
`0..N` while that is at most `MAX_BURNDOWN_POINTS` (500) points. Otherwise it holds
500 depths: 0, `N`, `docs_to_review` and every run boundary, with the rest spaced
evenly. Within a run every document carries the same expected error, so the residual
is a straight line between run boundaries, and straight lines through the plotted
points (the chart draws `type="linear"`) reproduce it exactly at every depth. With
more run boundaries than the cap holds, the even grid alone is used. Each plotted
point is exact for its depth, and every total (`docs_to_review`, `residual_error`,
`baseline_error`, effort, audit sample) is computed over the whole ordering, so the
work is proportional to the distinct confidences plus 500, independent of `N`.

**Quality tiers.** `quality_tier()` derives a `QualityTier` (`gold` / `silver` /
`bronze` / `unrated`) from the estimated accuracy *and* how it was obtained: 99%
computed from a cross-set prior says nothing about these labels, so only a curve
measured on this set can earn `gold`. An unreliable curve is `unrated` rather than
graded, since no accuracy claim is defensible when confidence cannot rank
correctness.

The tier is deliberately a derived value, not a settable field — it must be
earnable and losable rather than assertable. Note that the UI leads with the
estimated accuracy and treats the tier name as shorthand: "gold data" carries a
specific connotation for customers, and a badge alone reads as a certification.

The effort model is a flat heuristic (fields × per-field seconds + sections ×
per-section seconds), measured from the test set where possible. It does not model
field complexity or annotator speed; per-annotator timings from claim→complete
durations would be the next refinement.

## Features

- Compares document extraction results with expected (ground truth) results
- Supports multiple evaluation methods:
  - Exact match - Character-for-character comparison after normalizing whitespace and punctuation
  - Numeric exact match - Value-based comparison after normalizing numeric formats
  - Fuzzy string matching - Similarity-based matching with configurable thresholds
  - Hungarian algorithm - Optimal matching for lists of values
  - Semantic similarity - Meaning-based comparison using Bedrock Titan embeddings
  - LLM-based semantic evaluation - Advanced meaning comparison with explanation using Bedrock models
- Smart attribute discovery and evaluation:
  - Automatically discovers attributes in the extraction results not defined in the configuration
  - Handles attributes found only in expected data, only in actual data, or in both
  - Applies default comparison method (LLM) for unconfigured attributes with clear indication
- **Assessment Confidence Integration**:
  - Automatically extracts and displays confidence scores from assessment results
  - Shows confidence (extraction confidence)
  - Integrates with explainability_info from the assessment feature
  - Provides insights into data quality for both baseline and extraction results
- Calculates key metrics including:
  - Precision, Recall, and F1 score
  - Accuracy and Error rates
  - False alarm rate and False discovery rate
- Generates rich, visual evaluation reports with:
  - Color-coded status indicators
  - Performance ratings
  - Progress bar visualizations
  - Detailed attribute comparisons
  - Confidence score columns for quality analysis
- Supports both JSON and Markdown report formats
- Fully integrated with the Document model architecture
- **Document Split Classification Metrics**:
  - Evaluates document splitting and classification accuracy
  - Calculates page-level classification accuracy
  - Measures split accuracy (with and without page order consideration)
  - Provides detailed per-page and per-section analysis
  - Generates comprehensive markdown reports with visual indicators

## Usage

⚠️ **A class written in the pre-JSON-Schema style is accepted and then ignored
here.** `SticklerConfigMapper.build_all_stickler_configs` keys its per-class
configuration on `x-aws-idp-document-type`, so a class carrying a bare `name:`
and an `attributes:` list produces **no** Stickler configuration at all — one
`Document class missing x-aws-idp-document-type` log line, and then evaluation
falls back to inferring a schema from the expected data. Every
`evaluation_method` and `evaluation_threshold` written that way is silently
unused, and the run still reports scores, so there is nothing in the report to
read the omission off. Use the extension keys shown below.

```python
from idp_common.models import Document, Status
from idp_common import ocr, classification, extraction, evaluation

# Get configuration (with evaluation methods specified for all attribute types)
config = {
    "evaluation": {
        "llm_method": {
            "model": "anthropic.claude-3-sonnet-20240229-v1:0",
            "temperature": 0.0,
            "top_k": 5,
            "system_prompt": "You are an evaluator that helps determine if the predicted and expected values match...",
            "task_prompt": "I need to evaluate attribute extraction for a document of class: {DOCUMENT_CLASS}..."
        }
    },
    # Classes are JSON Schema documents with x-aws-idp-* extensions. The class
    # name comes from x-aws-idp-document-type, nested objects and list items
    # from $defs + $ref, and per-field evaluation settings from
    # x-aws-idp-evaluation-method / x-aws-idp-evaluation-threshold.
    "classes": [
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "Bank Statement",
            "type": "object",
            "x-aws-idp-document-type": "Bank Statement",
            "description": "Monthly bank account statement",
            "$defs": {
                # Nested object structure
                "Account Holder Address": {
                    "type": "object",
                    "description": "Complete address information for the account holder",
                    "properties": {
                        "Street Number": {
                            "type": "string",
                            "description": "House or building number",
                            "x-aws-idp-evaluation-method": "FUZZY",
                            "x-aws-idp-evaluation-threshold": "0.9"
                        },
                        "Street Name": {
                            "type": "string",
                            "description": "Name of the street",
                            "x-aws-idp-evaluation-method": "FUZZY",
                            "x-aws-idp-evaluation-threshold": "0.8"
                        },
                        "City": {
                            "type": "string",
                            "description": "City name",
                            "x-aws-idp-evaluation-method": "FUZZY",
                            "x-aws-idp-evaluation-threshold": "0.9"
                        },
                        "State": {
                            "type": "string",
                            "description": "State abbreviation",
                            "x-aws-idp-evaluation-method": "EXACT"
                        },
                        "ZIP Code": {
                            "type": "string",
                            "description": "Postal code",
                            "x-aws-idp-evaluation-method": "EXACT"
                        }
                    }
                },
                # Repeated item structure, referenced from a list property
                "Transaction": {
                    "type": "object",
                    "properties": {
                        "Date": {
                            "type": "string",
                            "description": "Transaction date",
                            "x-aws-idp-evaluation-method": "FUZZY",
                            "x-aws-idp-evaluation-threshold": "0.9"
                        },
                        "Description": {
                            "type": "string",
                            "description": "Transaction description or merchant name",
                            "x-aws-idp-evaluation-method": "SEMANTIC",
                            "x-aws-idp-evaluation-threshold": "0.7"
                        },
                        "Amount": {
                            "type": "number",
                            "description": "Transaction amount",
                            "x-aws-idp-evaluation-method": "NUMERIC_EXACT"
                        }
                    }
                }
            },
            "properties": {
                # Scalar fields
                "Account Number": {
                    "type": "string",
                    "description": "Primary account identifier",
                    "x-aws-idp-evaluation-method": "EXACT"
                },
                "Statement Period": {
                    "type": "string",
                    "description": "Statement period (e.g., January 2024)",
                    "x-aws-idp-evaluation-method": "FUZZY",
                    "x-aws-idp-evaluation-threshold": "0.8"
                },
                # Nested object
                "Account Holder Address": {
                    "description": "Complete address information for the account holder",
                    "$ref": "#/$defs/Account Holder Address"
                },
                # List of items with a consistent structure
                "Transactions": {
                    "type": "array",
                    "description": "List of all transactions in the statement period",
                    "x-aws-idp-list-item-description": "Individual transaction record",
                    "items": {"$ref": "#/$defs/Transaction"}
                }
            }
        }
    ]
}

# Create evaluation service
evaluation_service = evaluation.EvaluationService(config=config)

# Evaluate documents (stores results in S3 by default)
result_document = evaluation_service.evaluate_document(
    actual_document=processed_document,
    expected_document=expected_document
)

# Access evaluation report URI
evaluation_report_uri = result_document.evaluation_report_uri

# You can also access the evaluation result directly
evaluation_result = result_document.evaluation_result
overall_metrics = evaluation_result.overall_metrics
section_results = evaluation_result.section_results

# Or skip storage if needed (for quick memory-only evaluations)
memory_only_document = evaluation_service.evaluate_document(
    actual_document=processed_document,
    expected_document=expected_document,
    store_results=False
)
```

## Evaluation Methods

The service supports multiple evaluation methods that can be configured for each attribute:

A score that floating-point rounding leaves within 1e-10 below its threshold counts as a match, the same tolerance Stickler applies, so a value that scores, say, 0.7999999999 against a 0.8 threshold is a match.

- `EXACT`: Exact string match (after normalizing whitespace and punctuation)
- `NUMERIC_EXACT`: Exact match for numeric values (after normalizing currency symbols). On a `"type": "string"` field it also reads amounts in Arabic-Indic, Persian, Devanagari and full-width digits in their usual formats (`"١٬٢٥٠٫٠٠"` matches `"1,250.00"`); a `"type": "number"` field is converted with `float()` first, which reads bare digits such as `"١٢٥٠"` but not their separators
- `FUZZY`: Fuzzy string matching with configurable evaluation_threshold
- `DATE`: Format-insensitive date comparison (Stickler v0.5.0+ `DateComparator`). Parses both values into dates before comparing, so `01/05/2024`, `2024-01-05`, and `January 5, 2024` all match. Also handles date ranges (e.g. `2024-01-01 to 2024-01-31`). Optional per-field tuning via `x-aws-idp-evaluation-method-config` (e.g. `dayfirst`, `tolerance`, `range_mode`).
- `HUNGARIAN`: Optimal matching for lists of values using the Hungarian algorithm with configurable comparator types:
  - `EXACT`: Default comparator for exact string matching (after normalization)
  - `FUZZY`: Fuzzy string matching with configurable threshold
  - `NUMERIC`: Numeric comparison after normalizing currency symbols and formats
- `SEMANTIC`: Semantic similarity comparison using Bedrock embeddings (Stickler's `SemanticComparator` default model, `amazon.titan-embed-text-v2:0`; set `evaluation.semantic_method.model_id` for every SEMANTIC field, or `model_id` in a field's `x-aws-idp-evaluation-method-config`, to change it). Each distinct value is embedded once per document — see below.
- `LLM`: LLM-based evaluation using Bedrock models (Claude or Titan) for semantically comparable values with detailed explanations. **Not supported on fields inside a structured list — see below.**

#### `SEMANTIC` embeds each distinct value once per document

`evaluation.semantic_method` (`model_id`, `model_lambda_hook_arn`) is laid under
every `SEMANTIC` field's method config by `SticklerConfigMapper._lay_semantic_config`,
so a field's own `model_id` wins and an empty value lays nothing: with the block
unset each field keeps its own model, else Stickler's default. With `model_id:
LambdaHook` each request goes to `model_lambda_hook_arn` as a protocol version 2
`embed` request (`idp_common.bedrock.lambda_hook_protocol`), under the
`Evaluation` context, metered as `Evaluation/lambda_hook/<function>`; the cache
keys a hook's vectors by its ARN.

The mapper emits `IDPSemanticComparator` for `SEMANTIC`, registered by
`register_idp_comparators()` from `stickler_backend/comparators.py`. It is Stickler's
`SemanticComparator` — same similarity function, threshold handling and fallback to
string equality when an embedding fails — with the embedding function replaced:

- **Cached per document.** Stickler's comparator embeds both values on every
  `compare` call and keeps nothing, and Hungarian list matching calls an item
  field's comparator for every cell of the `N_gt × N_pred` matrix and again for the
  matched pairs, so a `SEMANTIC` field inside a list made `2 × (N² + 2N)` embedding
  calls. `EvaluationService.evaluate_document` opens `cache_evaluation_embeddings()`
  for each document, inside which each distinct (model, whitespace-normalised)
  value is embedded once. Sections run on a thread pool that shares the cache, and
  two threads missing on the same value at the same moment may both ask, so the
  bound is one call per distinct value plus at most one per concurrent miss.
  Outside that scope the comparator embeds both values on every call, as
  Stickler's does.
- **Failures.** A deterministic failure (no access to the model, a validation
  error, a vector that cannot be scored) is remembered for the document, and each
  later comparison of that value raises a new `EmbeddingUnavailable` and falls back
  to string equality. A transient failure is retried by the next comparison, but
  once `EMBEDDING_TRANSIENT_FAILURES_PER_EVALUATION` (3) requests in one document
  have failed after their retries, no further values are requested for that
  document and they fall back to string equality. Under sustained throttling the
  document therefore sleeps a bounded amount instead of running a retry ladder per
  matrix cell.
- **Its own Bedrock client.** Requests go through an `idp_common.bedrock`
  `BedrockClient` built for this comparator with `EMBEDDING_MAX_RETRIES` (2)
  retries and backoff capped at `EMBEDDING_MAX_BACKOFF_SECONDS` (4 s), rather than
  the shared client's seven retries of 2–128 s, because a SEMANTIC field asks
  once per comparison and a long ladder repeated per matrix cell would spend the
  invocation on backoff. Like every client in the process, it reads the deadline
  the evaluation Lambda publishes (see "When a judge call fails" below). Its
  Bedrock client comes from `get_bedrock_session`, so `BEDROCK_ASSUME_ROLE_ARN` is honoured. It
  publishes no CloudWatch metrics: the client's `BedrockThrottling` and
  `BedrockServiceUnavailable` feed `BedrockServiceOutageAlarm`, the circuit
  breaker that pauses document processing, and an embedding outage during
  evaluation must not trip it (Stickler's own embedding calls never published
  them). The document's metering, below, is recorded either way.
- **Metered.** Each request is recorded in the document's metering as
  `Evaluation/bedrock/<model>` with `requests`, `inputTokens` and `totalTokens`
  (from Bedrock's input-token-count header). `config_library/pricing.yaml` has no
  entry for the Titan embedding models, so these calls are counted but not priced.
- **Never `nan`.** An empty, all-zero or non-finite vector, and a similarity that is
  not a finite number, count as a failed embedding. Stickler's Hungarian matching
  does not terminate on a `nan` cost.

Which scores this changes depends on the embedding model:

- **Titan text models** (Stickler's default, `amazon.titan-embed-text-v2:0`, is
  one): the request body is the one Stickler sends, so scores are unchanged. The
  unit tests compare full results against Stickler's own comparator.
- **Cohere models** set through `model_id`: Stickler sent `{"text": ...}`, while
  `idp_common.bedrock` builds Cohere's own request format. A Cohere Embed v4 field
  can therefore now score by similarity where it previously fell back to string
  equality; this follows from the request bodies and has not been measured against
  Bedrock. Cohere Embed v3 behaves the same way: `BedrockClient.generate_embedding`
  reads its vector from `embeddings`, the key Cohere v3 and v4 both answer under.

The cost is linear rather than quadratic, not zero: a list of `N` rows still makes
up to `2N` sequential embedding calls per `SEMANTIC` field. Unlike `LLM`, `SEMANTIC`
is therefore not downgraded inside a list.

Evaluation results report the comparator under Stickler's name:
`comparator_type` reads `SemanticComparator` (`REPORTED_COMPARATOR_NAMES`), and the
report's method column says `Semantic`.

#### ⚠️ `LLM` is not usable inside a structured list

An `LLM` method on a field **inside a list's items** is downgraded to that field's
deterministic type default (string → Levenshtein, number → Numeric, boolean →
Exact), with a warning naming the field.

Structured lists are matched with the Hungarian algorithm, which builds a full
`N_ground_truth × N_predicted` similarity matrix and invokes each item field's
comparator **once per cell**, then scores the matched pairs — measured at
`N² + 2N` comparator calls. One Bedrock round trip per cell means a 54-row
invoice needs ~3,000 sequential calls (~45 minutes), so the 900 s evaluation
Lambda can never finish it at any retry count. This was observed wedging an
entire stack: every affected document burned 9 × 900 s attempts before failing,
and the leaked workflow-concurrency slots stopped the pipeline accepting new
documents.

A matching cost function wants a cheap, deterministic similarity anyway, so the
downgrade is also the right shape. To override on a small, bounded list:

```yaml
LineItems:
  type: array
  items:
    type: object
    properties:
      Description:
        type: string
        x-aws-idp-evaluation-method: LLM
        x-aws-idp-evaluation-allow-llm-in-list: true   # accepts the O(N²) cost
```

Note also that an evaluation method on the **array itself** has never had any
effect (lists score through their item fields, and row matching is Hungarian).
That is now logged as a warning rather than silently discarded.

#### Field context in the `LLM` prompt

The `LLM` prompt interpolates `{DOCUMENT_CLASS}`, `{ATTRIBUTE_NAME}` and
`{ATTRIBUTE_DESCRIPTION}`. Stickler's comparator protocol is
`compare(value1, value2)` and carries no field context, so `SticklerConfigMapper`
supplies each LLM-method field's class, name and description through the same
per-field `x-aws-stickler-comparator-config` channel the model config uses, and
`LLMComparator` forwards them.

> Before this was wired up, every judge call went out as
> `for a document of class: . For the attribute named "" described as "":` — the
> model was asked to decide whether two bare strings meant the same thing with no
> idea what field it was grading. Scores produced by the `LLM` method before this
> fix are context-free and not comparable with scores produced after it.

#### Which model and prompts judge an `LLM` field

Every `LLM`-method field is judged with the service's `evaluation.llm_method`
model, prompts and parameters. A field that also carries an
`x-aws-idp-evaluation-method-config` (for example a `temperature`) has those keys
laid on top of `evaluation.llm_method`, so it changes only what it names. When
`LLMComparator` is given no model, or an empty one, or no prompt, it uses the
`EvaluationLLMMethodConfig` field default, the same value
`system_defaults/base-evaluation.yaml` ships; it carries no model ID or prompt
text of its own.

With `model: LambdaHook`, `evaluation.llm_method.model_lambda_hook_arn` names the
Lambda function the judge call goes to instead of Bedrock (see
[Lambda Hook Inference](../../../../docs/lambda-hook-inference.md)). The ARN is
passed only when it is set, so a judge with no hook sends the request it always did.

#### In a profile that uses a LambdaHook, a denied model call is an error

Where every model call must go through a hook, direct Bedrock calls may be denied
by policy, and a denied call is a coverage gap rather than a comparison result.
`EvaluationService.evaluate_document` therefore opens
`surface_model_call_errors(profile_uses_lambda_hook(config))` for each document
(`config.lambda_hook_coverage`: true when any hookable setting or class-schema
model key is `LambdaHook`). Inside it, an LLM judge call or a SEMANTIC embedding
request refused as access denied (a `ClientError` whose code names
`AccessDenied`, or HTTP 403, anywhere in the exception chain) raises
`ModelCallFailed`, and the section is recorded as a failed evaluation with
`failure_type: model_call_failed` and the cause in its reason, instead of the
field scoring 0.0 or falling back to string equality. A remembered denial raises
it again for each later value. Every other failure keeps its old outcome inside
the switch too: a transient failure leaves as `TransientError` (judge) or counts
towards the per-document transient limit (SEMANTIC), and a validation error, a
hook that runs and returns an error, or a reply that cannot be used scores 0.0
or falls back. A denied Lambda `Invoke` of the hook itself counts as a denial, and
its reason says the hook function could not be invoked. Inside the
switch a SEMANTIC comparison makes no more embedding requests than outside it.
A SEMANTIC request on the hook route whose reply breaks protocol version 2
(`LambdaHookProtocolError`) or whose hook is not configured
(`LambdaHookConfigurationError`: no ARN, or not a `GENAIIDP-` function) is
converted to `ModelCallFailed` inside the switch as well
(`_as_hook_reply_failure`), since its string-equality fallback would read as a
valid score; a hook that runs and raises keeps the fallback.
With no hookable setting on `LambdaHook`, the switch is off and both comparators
behave exactly as described below.

`model`, `temperature`, `top_k`, `top_p`, `max_tokens`, `reasoning_effort` and
the two prompts reach `bedrock.invoke_model`, and the client applies its usual
per-model handling (where `max_tokens` is carried, which models reject sampling
parameters, which models take an effort and through which field). Only a model
with an effort control receives `reasoning_effort` (effort-capable Claude models,
Grok, GPT-6 Astra and GPT-5.x); Nova 2 Lite, the shipped model, does not.
Because a value is always supplied, `BEDROCK_MANTLE_REASONING_EFFORT` no longer
applies to evaluation on GPT-5.x. Every stored profile holds the field's default (`medium`),
because the full model dump is stored, so an evaluation on an effort-capable
model sends `medium` unless the profile sets another value. A setting that is
absent, `None` or, for the numeric ones and `reasoning_effort`, an empty string
takes the `EvaluationLLMMethodConfig` default. `max_tokens` is the exception: an
absent one takes the default (10000), while `None` or an empty string requests the
model's maximum output, as it does for classification and OCR. The two have to be
kept apart because the service hands the comparator the profile's `model_dump()`,
which turns an explicit `max_tokens: ""` into `None`. An **empty** `system_prompt` or
`task_prompt` is refused rather than sent, as summarization and
classification's combined page prompt refuse one (these prompts have always
shipped, so an empty one is a broken configuration rather than an old stored
profile): `LLMComparator` raises `ValueError`, which Stickler reports as a
configuration error for the field. Because that happens while the section's
Stickler model is built, `EvaluationService` records the **whole section** as
failed (`failure_type: schema_configuration_error`, score 0), its non-`LLM`
fields included. `compare_llm` called directly returns `(False, 0.0, <reason>)`
without calling Bedrock. For `compare_llm` itself only an absent or `None`
setting takes the default (for `max_tokens`, only an absent one); an empty string
is passed to the client, which treats an empty `top_p` or `reasoning_effort` as
unset.

Identical values (after case and whitespace normalization) short-circuit to a
match with **no** Bedrock call, and repeated `(expected, actual)` pairs are
memoized per comparator instance.

#### When a judge call fails

A judge call that fails **transiently** (a throttle that outlasted the Bedrock
client's retries, a bare HTTP 5xx, a read timeout or dropped connection, as
`idp_common.utils.transient_errors.is_transient_error` judges it) is raised as
`TransientError` by `compare_llm` and `LLMComparator`, and `evaluate_section` and
`evaluate_document` let it out instead of recording a failed section or a
document error. The evaluation Lambda raises it too, without recording a failed
evaluation, and `EvaluationStep` retries the document. Scoring such a field 0.0
would have lowered the document's accuracy for a judge that never answered. The
Lambda publishes its invocation deadline (`idp_common.lambda_deadline`, as the
extraction and assessment Lambdas do), so a judge call that starts late in the
invocation under sustained throttling has its backoff sleeps shortened and raises
before the function's timeout, instead of being killed and recorded as
`TIMED_OUT`. Any
other failure (a request Bedrock rejects, a reply that is not JSON, a prompt that
cannot be formatted) still scores the field 0.0, and `compare_llm` returns
`(False, 0.0, <reason>)` for it. Neither outcome is memoized, so the next
comparison of the same pair calls the judge again. A caller that runs the
service outside the state machine should catch `TransientError` and retry the
evaluation:

```python
from idp_common.utils.transient_errors import TransientError

try:
    document = service.evaluate_document(actual, expected)
except TransientError:
    ...  # retry later; the document was not scored
```

The S3 reads behind an evaluation follow the same rule. A transient failure
reading a section's extraction result (actual or baseline) in
`_prepare_stickler_data`, a baseline page or section in `Document.from_s3`, or a
section for the doc split metrics is raised as `TransientError`, and the
evaluation Lambda's two document loaders chain their `ValueError` to the cause so
a transient load is retried too. A missing object or a body that cannot be
parsed keeps its fallback: empty data (so the section's fields score as misses),
a skipped baseline page or section, a recorded doc split error, or the loader's
`ValueError`.

#### Metering of `LLM` comparisons

Every Bedrock call `compare_llm` makes is metered under the `Evaluation`
context, so its keys read `Evaluation/bedrock/<model>`. `evaluate_document` runs
the whole evaluation inside `collect_evaluation_metering()` and adds what was
collected to `actual_document.metering` when it returns or raises, because the
calls were billed either way. That metering is persisted only when the
evaluation Lambda writes the document: on success, and when it records a failed
evaluation. When the evaluation fails **transiently** the Lambda raises
`TransientError` without writing the document, and `EvaluationStep`'s retry
starts again from the document it was handed, so the failed attempt's calls are
added in memory and then lost; that gap is tracked in
[#2122](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2122). A call is recorded
before its answer is parsed, so an answer that cannot be parsed is still
counted. A pair that needs no call (both values null, equal after
case and whitespace folding, or already in the comparator's verdict cache)
adds nothing.

The collector lives in a `ContextVar`, because comparator instances are shared
across documents and Stickler's comparator protocol carries nothing per
document. A `ContextVar` does not reach a `ThreadPoolExecutor` worker by itself,
so `evaluate_document` submits each section through
`contextvars.copy_context().run`. A new fan-out that runs comparisons must do
the same, or its calls are billed and recorded nowhere. `compare_llm` called
outside any `collect_evaluation_metering()` block records nothing.

Capacity Planning reads these keys to measure judge requests per evaluated
document for its Evaluation demand line (`EVALUATION_METERING_PREFIX` in
`src/lambda/calculate_capacity/index.py`, checked against
`EVALUATION_METERING_CONTEXT` by the test beside it). Until any are recorded it
counts one request per `LLM`-compared field of the class schema
(`countLlmComparisons` in `src/ui/src/components/capacity-planning/demand-lines.ts`),
following the call pattern above: an `LLM` method on an object or a structured
list makes no call of its own, and a field inside a structured list is counted
only when it opts in with `x-aws-idp-evaluation-allow-llm-in-list`.

#### DATE method configuration

The `DATE` method accepts an optional `x-aws-idp-evaluation-method-config` object that is passed through to Stickler's `DateComparator`:

```yaml
InvoiceDate:
  type: string
  format: date
  description: Invoice issue date
  x-aws-idp-evaluation-method: DATE
  x-aws-idp-evaluation-method-config:
    dayfirst: false        # false = month-first (US); true = day-first (EU); omit to try both
    range_mode: graded     # graded (default) | strict | contains | reject
```

Notes:
- A `threshold` key in `x-aws-idp-evaluation-method-config` sets the field's match
  threshold for every method except `LLM` and `HUNGARIAN`, and must be a number
  from 0.0 to 1.0. `SticklerConfigMapper` converts a quoted number, as it does for
  `x-aws-idp-evaluation-threshold`; Stickler 1.1.0 fails the section on any other
  string. `x-aws-idp-evaluation-threshold` takes precedence when both are set,
  except on `NUMERIC_EXACT`, where the mapper turns it into the comparator's
  numeric tolerance, so the method-config `threshold` is the match threshold.
- `AttributeEvaluationResult.evaluation_threshold` reports the configured
  threshold the field was scored against: `x-aws-idp-evaluation-threshold` when
  set, otherwise a method-config `threshold` that Stickler adopted (read back
  from the built model by `results.adopted_comparator_threshold`, because no
  schema extension records it), otherwise the `NUMERIC_EXACT` tolerance, otherwise
  `None`. The two spellings therefore report the same value, and on
  `NUMERIC_EXACT` a method-config `threshold` beside a tolerance is the one
  reported. `LLM` does not adopt a method-config `threshold`, so it reports `None`.
- `DATE` is for calendar dates only. Time-only values (e.g. `19:02`) score `0.0` — keep those on `EXACT`.
- Fields that merely mention "date" in free text (e.g. a narrative statement) should stay on `LLM`/`SEMANTIC`, not `DATE`.

### Semantic vs LLM Evaluation

The service offers two approaches for semantic evaluation:

- **SEMANTIC Method**: Uses embedding-based comparison with Bedrock Titan embeddings
  - Faster and more cost-effective than LLM-based evaluation
  - Provides similarity scores without explanations
  - Great for high-volume comparisons where speed is important
  - Configurable threshold for matching sensitivity
  
- **LLM Method**: Uses Bedrock Claude or other LLM models
  - Provides detailed reasoning for why values match or don't match
  - Better at handling implicit/explicit information differences
  - More nuanced understanding of semantic equivalence
  - Ideal for cases where understanding the rationale is important
  - Used as the default method for attributes discovered in the data but not in the configuration

## Output

The evaluation produces:

1. **JSON Results**: Detailed evaluation results with metrics
2. **Markdown Report**: Human-readable report with tables and summaries

## Metrics

The evaluation calculates the following metrics. As of v0.6.7, counts come
directly from
Stickler's row-level `field_comparisons` — one count per drilldown row the
UI displays — with item-level rejected/missing/extra rows weighted by their
leaf count so a truncated 5-item list and a partially-wrong 5-item list
contribute the same leaf-normalized units.

- **Precision**: `TP / (TP + FP)` where `FP = FA + FD`
- **Recall**: `TP / (TP + FN)`
- **F1 Score**: `2·TP / (2·TP + FP + FN)`
- **Accuracy**: `(TP + TN) / (TP + FP + FN + TN)`
- **False Alarm Rate (FAR)**: `FA / (FA + TN)`
  - Rate of *hallucinated* fields (predicted values where none was expected)
    among true-negatives. Stickler splits `FP` into `fa` (false alarm) and
    `fd` (false discovery); FAR measures the hallucination side.
- **False Discovery Rate (FDR)**: `FD / (FD + TP)`
  - Rate of *wrong-value* fields among positive predictions. The other side
    of the `fa`/`fd` split — measures incorrect extractions.

The `fa`/`fd` distinction matters because they represent different failure
modes and warrant different remediations — FAR isolates hallucinations, FDR
isolates wrong extractions. These metrics are calculated at attribute
level (per field), section level (per document class), and document level.

**Historical data note:** runs recorded on v0.6.3–v0.6.6 predate this
counting semantics and may show inflated (leaves-inside-kept-items masked)
or deflated (item-level rows counted as one unit each) section metrics on
list-heavy configs. See [issue #625](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/625);
re-run those evaluations after upgrading for accurate comparison.

### Failure and exclusion flags in section metrics

A section's `metrics` dict can also carry non-numeric state that distinguishes
*not scored* from *scored zero*. Consumers of `results.json` should branch on
these before reading the numbers:

| Key | Meaning |
|-----|---------|
| `evaluation_skipped: True` | Nothing to score (class has no extractable fields, or is excluded from processing). `weighted_overall_score` is `None` and the section is dropped from the document weighted mean and confusion-matrix rollup. |
| `evaluation_failed: True` | Evaluation was attempted and failed. Metrics are zeroed and **do** count against document-level aggregates. |
| `failure_type: str` | Set alongside `evaluation_failed`; names the cause — `missing_schema_configuration`, `empty_nested_object`, `extraction_parsing_failed`, `baseline_data_validation_error`, `schema_configuration_error`, `unexpected_error`. |
| `skipped_field_count: int` | Some fields were dropped from scoring after per-field validation errors; the rest were scored normally. |

`DocumentEvaluationResult.to_markdown` keys the failure block's "How to fix"
guidance on `failure_type`, and renders none when it is absent (results written
before the field existed) rather than guessing — advice for the wrong cause is
worse than no advice. When adding a new failure branch, set `failure_type` and
add a matching case in `_failure_remediation`.

## Visual Reporting

The evaluation module produces richly formatted Markdown reports with:

1. **Summary Dashboard**:
   - Overall match rate with visual progress bar
   - Color-coded indicators for key metrics (🟢 Excellent, 🟡 Good, 🟠 Fair, 🔴 Poor)
   - Fraction of matched attributes (e.g., 8/10 attributes matched)

2. **Performance Tables**:
   - Metrics tables with value ratings
   - First-column status indicators (✅/❌) for immediate identification of matches
   - Detailed attribution of evaluation methods used for each field, including:
     - Method types (EXACT, FUZZY, HUNGARIAN, etc.)
     - Thresholds for fuzzy and semantic matching methods
     - Comparator types for the Hungarian method
     - Combined display for HUNGARIAN with FUZZY comparator showing both comparator type and threshold

3. **Method Explanations**:
   - Clear documentation of evaluation methods
   - Descriptions of scoring mechanisms
   - Guidance on interpreting results
   - Indications for attributes that were discovered in the data but not in the configuration

Examples of method display in reports:
- `EXACT` - Simple exact matching
- `FUZZY (threshold: 0.8)` - Fuzzy matching with threshold
- `HUNGARIAN (comparator: EXACT)` - Hungarian algorithm with exact matching
- `HUNGARIAN (comparator: FUZZY, threshold: 0.7)` - Hungarian with fuzzy matching and threshold
- `HUNGARIAN (comparator: NUMERIC)` - Hungarian with numeric comparison

The reports are designed to provide both at-a-glance performance assessment and detailed diagnostic information.

## Auto-Discovery of Attributes

The EvaluationService can automatically discover and evaluate attributes that exist in the data but are not defined in the configuration:

```python
# Sample extracted data may have more attributes than configured
actual_results = {
    "invoice_number": "INV-12345",          # In configuration
    "amount_due": 1250.00,                  # In configuration
    "issue_date": "2023-01-15",             # Not in configuration
    "due_date": "2023-02-15"                # Not in configuration
}

expected_results = {
    "invoice_number": "INV-12345",          # In configuration
    "amount_due": "$1,250.00",              # In configuration 
    "issue_date": "01/15/2023",             # Not in configuration
    "reference_number": "REF-98765"         # Not in configuration, missing in actual
}

# The service will:
# 1. Evaluate invoice_number and amount_due using methods in configuration
# 2. Discover issue_date (in both) and evaluate using LLM (default method)
# 3. Discover due_date (only in actual) and evaluate as not matched
# 4. Discover reference_number (only in expected) and evaluate as not matched
# 5. Add "[Default method - attribute not specified in the configuration]" to reason for discovered attributes
```

This capability is particularly useful for:
- Exploratory evaluation when the complete schema is not yet defined
- Handling variations in extraction outputs that may contain additional information
- Identifying potential new attributes to add to the configuration
- Ensuring all extracted data is evaluated, even without explicit configuration

## Assessment Confidence Integration

The evaluation service automatically integrates with the assessment feature to display confidence scores alongside evaluation results. When extraction results include `explainability_info` (generated by the assessment feature), the confidence scores are automatically extracted and displayed in both JSON and Markdown reports.

### Confidence Score Types

- **Confidence**: Confidence score for the extraction results being evaluated

### Enhanced Report Format

#### JSON Output with Confidence
```json
{
  "attributes": [
    {
      "name": "invoice_number",
      "expected": "INV-2024-001",
      "actual": "INV-2024-001",
      "matched": true,
      "score": 1.0,
      "confidence": 0.92,
      "evaluation_method": "EXACT"
    }
  ]
}
```

#### Markdown Table with Confidence
```
| Status | Attribute | Expected | Actual | Confidence | Score | Method | Reason |
| :----: | --------- | -------- | ------ | :---------------: | ----- | ------ | ------ |
| ✅ | invoice_number | INV-2024-001 | INV-2024-001 | 0.92 | 1.00 | EXACT | Exact match |
| ❌ | vendor_name | ABC Corp | XYZ Inc | 0.75 | 0.00 | EXACT | Values do not match |
```

### Quality Analysis Benefits

Confidence scores provide additional insights for evaluation analysis:

1. **Extraction Quality Assessment**: Low confidence highlights extraction results needing review
2. **Confidence-Accuracy Correlation**: Compare confidence levels with evaluation accuracy to identify patterns
3. **Quality Prioritization**: Focus improvement efforts on low-confidence, low-accuracy results

### Backward Compatibility

The confidence integration is fully backward compatible:
- Reports without assessment data show "N/A" for confidence columns
- Evaluation logic remains unchanged when confidence data is absent
- Existing evaluation workflows continue to work without modification

## Nested Structure Support

The evaluation service fully supports nested document structures including group attributes and list attributes. The service automatically processes these complex structures by flattening them into individual evaluable fields while preserving the configured evaluation methods.

### Attribute Types and Processing

#### Simple Attributes
Basic single-value extractions that are evaluated directly:

```python
# Configuration
{
    "name": "Account Number",
    "attributeType": "simple",
    "evaluation_method": "EXACT"
}

# Flattened attribute name: "Account Number"
# Evaluation: Direct comparison using EXACT method
```

#### Group Attributes  
Nested object structures where each sub-attribute is evaluated individually:

```python
# Configuration
{
    "name": "Account Holder Address",
    "attributeType": "group",
    "groupAttributes": [
        {
            "name": "Street Number",
            "evaluation_method": "FUZZY",
            "evaluation_threshold": 0.9
        },
        {
            "name": "City",
            "evaluation_method": "FUZZY", 
            "evaluation_threshold": 0.9
        }
    ]
}

# Flattened attribute names:
# - "Account Holder Address.Street Number" (FUZZY evaluation)
# - "Account Holder Address.City" (FUZZY evaluation)
```

#### List Attributes
Arrays of items where each item's attributes are evaluated individually:

```python
# Configuration
{
    "name": "Transactions",
    "attributeType": "list",
    "listItemTemplate": {
        "itemAttributes": [
            {
                "name": "Date",
                "evaluation_method": "FUZZY",
                "evaluation_threshold": 0.9
            },
            {
                "name": "Amount",
                "evaluation_method": "NUMERIC_EXACT"
            }
        ]
    }
}

# Flattened attribute names for each transaction:
# - "Transactions[0].Date" (FUZZY evaluation)
# - "Transactions[0].Amount" (NUMERIC_EXACT evaluation)
# - "Transactions[1].Date" (FUZZY evaluation)
# - "Transactions[1].Amount" (NUMERIC_EXACT evaluation)
# - And so on for each transaction...
```

#### Lists of scalar values

Stickler scores an array of scalars with one comparator, read off the array
field and applied to each element pair. It raises on a field-level key under
`items`, and that failure used to stop the whole class from being evaluated.
`SticklerConfigMapper._hoist_scalar_item_keys` therefore moves every
`x-aws-idp-evaluation-*` field key (method, method config, threshold, weight,
allow-LLM-in-list, clip-under-threshold, aggregate) from scalar `items` to the
array before translating it. That is the shape `config.migration` writes for a
legacy list with a single item attribute. When both places set a key, the
array's value wins and a differing item value is logged as a warning. The
items' `method-config` is dropped along with their method. The exception is an
array-level method that is invalid there, such as `HUNGARIAN` on scalars: it is
removed with an `ERROR` log and the items' method is used.

### Data Flattening Process

The evaluation service automatically flattens nested extraction results for comparison:

#### Input Data (Nested)
```json
{
  "Account Number": "1234567890",
  "Account Holder Address": {
    "Street Number": "123",
    "Street Name": "Main St",
    "City": "Seattle",
    "State": "WA"
  },
  "Transactions": [
    {
      "Date": "01/15/2024",
      "Description": "Coffee Shop",
      "Amount": "-4.50"
    },
    {
      "Date": "01/16/2024", 
      "Description": "ATM Withdrawal",
      "Amount": "-20.00"
    }
  ]
}
```

#### Flattened Data (For Evaluation)
```json
{
  "Account Number": "1234567890",
  "Account Holder Address.Street Number": "123",
  "Account Holder Address.Street Name": "Main St", 
  "Account Holder Address.City": "Seattle",
  "Account Holder Address.State": "WA",
  "Transactions[0].Date": "01/15/2024",
  "Transactions[0].Description": "Coffee Shop",
  "Transactions[0].Amount": "-4.50",
  "Transactions[1].Date": "01/16/2024",
  "Transactions[1].Description": "ATM Withdrawal", 
  "Transactions[1].Amount": "-20.00"
}
```

### Evaluation Results for Nested Structures

The evaluation service provides detailed results for all flattened attributes:

#### Sample Evaluation Output
```json
{
  "attributes": [
    {
      "name": "Account Number",
      "expected": "1234567890",
      "actual": "1234567890", 
      "matched": true,
      "score": 1.0,
      "confidence": 0.95,
      "evaluation_method": "EXACT"
    },
    {
      "name": "Account Holder Address.City",
      "expected": "Seattle",
      "actual": "Seattle",
      "matched": true,
      "score": 1.0,
      "confidence": 0.88,
      "evaluation_method": "FUZZY",
      "evaluation_threshold": 0.9
    },
    {
      "name": "Transactions[0].Amount",
      "expected": "-4.50",
      "actual": "-4.50",
      "matched": true,
      "score": 1.0,
      "confidence": 0.92,
      "evaluation_method": "NUMERIC_EXACT"
    },
    {
      "name": "Transactions[1].Description", 
      "expected": "ATM Withdrawal",
      "actual": "ATM Cash",
      "matched": true,
      "score": 0.85,
      "confidence": 0.87,
      "evaluation_method": "SEMANTIC",
      "evaluation_threshold": 0.7
    }
  ]
}
```

#### Markdown Report for Nested Structures
```markdown
| Status | Attribute | Expected | Actual | Confidence | Score | Method | Reason |
| :----: | --------- | -------- | ------ | :--------: | ----- | ------ | ------ |
| ✅ | Account Number | 1234567890 | 1234567890 | 0.95 | 1.00 | EXACT | Exact match |
| ✅ | Account Holder Address.Street Number | 123 | 123 | 0.95 | 1.00 | FUZZY (threshold: 0.9) | Exact match |
| ✅ | Account Holder Address.City | Seattle | Seattle | 0.88 | 1.00 | FUZZY (threshold: 0.9) | Exact match |
| ❌ | Account Holder Address.State | WA | Washington | 0.82 | 0.00 | EXACT | Values do not match exactly |
| ✅ | Transactions[0].Date | 01/15/2024 | 01/15/2024 | 0.94 | 1.00 | FUZZY (threshold: 0.9) | Exact match |
| ✅ | Transactions[0].Amount | -4.50 | -4.50 | 0.92 | 1.00 | NUMERIC_EXACT | Exact numeric match |
| ✅ | Transactions[1].Description | ATM Withdrawal | ATM Cash | 0.87 | 0.85 | SEMANTIC (threshold: 0.7) | Semantically similar |
```

### Benefits of Nested Structure Support

1. **Granular Analysis**: Individual evaluation of each nested field provides precise insights
2. **Flexible Configuration**: Different evaluation methods can be applied to different parts of nested structures
3. **Comprehensive Coverage**: All attributes in complex documents are evaluated, regardless of nesting level
4. **Pattern Recognition**: Identify consistent issues with specific nested attributes (e.g., address parsing problems)
5. **Scalable Processing**: Handles documents with varying numbers of list items efficiently
6. **Detailed Reporting**: Clear attribution of evaluation results to specific nested fields

### Use Cases for Nested Evaluation

- **Bank Statements**: Evaluate account details (group) and individual transactions (list)
- **Invoices**: Evaluate vendor information (group) and line items (list)
- **Medical Records**: Evaluate patient information (group) and procedures/medications (lists)
- **Legal Documents**: Evaluate parties (group) and clauses/terms (lists)
- **Financial Reports**: Evaluate company info (group) and financial line items (lists)

The nested structure support enables comprehensive evaluation of complex documents while maintaining the flexibility to apply appropriate evaluation methods to each type of data within the document.

## Document Split Classification Metrics

The evaluation service provides specialized metrics for evaluating document splitting and classification accuracy. This feature is particularly useful for assessing how well the system:
- Classifies individual pages
- Groups pages into document sections
- Maintains correct page order within sections

### Overview

`DocSplitClassificationMetrics` evaluates three types of accuracy:

1. **Page Level Accuracy**: Classification accuracy for individual pages
2. **Split Accuracy (Without Order)**: Correct page grouping regardless of order
3. **Split Accuracy (With Order)**: Correct page grouping with exact order

### Usage

Doc-split metrics are computed by `EvaluationService.evaluate_document` and
surfaced through `DocumentEvaluationResult.doc_split_metrics` (see
`models.DocSplitMetrics`); the markdown rendering is part of the
service-owned `DocumentEvaluationResult.to_markdown` output. If you need the
raw calculator (e.g. for a custom driver), it lives upstream at
`stickler.doc_split.doc_split_classification_metrics.DocSplitClassificationMetrics`
and accepts plain section dicts of the form
`{"section_id": ..., "document_class": {...}, "split_document": {"page_indices": [...]}}`.

### Metrics Explained

#### 1. Page Level Accuracy

Evaluates classification accuracy for **individual pages** by comparing the `document_class` assigned to each page index.

**Calculation:**
- For each page index in ground truth or predicted data
- Check if the predicted document_class matches the ground truth document_class
- Calculate: `correct_pages / total_pages`

**Use Case:** Determine if the classification model correctly identifies document types at the page level.

**Example:**
```python
page_level = {
    "accuracy": 0.95,
    "total_pages": 20,
    "correct_pages": 19,
    "page_details": [
        {
            "page_index": 0,
            "ground_truth_class": "Invoice",
            "predicted_class": "Invoice",
            "correct": True,
            "predicted_confidence": 0.91
        },
        {
            "page_index": 5,
            "ground_truth_class": "W2",
            "predicted_class": "Receipt",
            "correct": False,
            "predicted_confidence": 0.48
        }
    ]
}
```

`predicted_confidence` is the classifier's own confidence in the class it
predicted (`None` when the page was not scored — the default; see
[classification confidence](../classification/README.md#classification-confidence-confidence-classification_reason)).
Paired with `correct` on the same row it is the **calibration** measurement: if
confident-and-wrong pages score as high as confident-and-right ones, the
confidence carries no information and must not drive escalation. The benchmark
harness computes exactly that separation from these rows.

#### 2. Split Accuracy (Without Order)

Evaluates whether the system correctly groups pages into sections with the right document class, **regardless of page order**.

**Calculation:**
- For each ground truth section
- Find a predicted section with:
  - Same set of page indices (as a set, order doesn't matter)
  - Same document_class
- Calculate: `matched_sections / total_ground_truth_sections`

**Use Case:** Assess if the system correctly identifies which pages belong together, even if the order is different.

**Example:**
```python
split_no_order = {
    "accuracy": 0.90,
    "total_sections": 10,
    "correct_sections": 9,
    "section_details": [
        {
            "section_id": "section_1",
            "ground_truth_class": "Invoice",
            "ground_truth_pages": [0, 1, 2],
            "matched": True,
            "predicted_class": "Invoice",
            "predicted_pages": [2, 0, 1]  # Different order, but same pages
        }
    ]
}
```

#### 3. Split Accuracy (With Order)

Evaluates whether the system correctly groups pages into sections with the right document class, **including exact page order**.

**Calculation:**
- For each ground truth section
- Find a predicted section with:
  - Exact same page indices list (same order)
  - Same document_class
- Calculate: `matched_sections / total_ground_truth_sections`

**Use Case:** Assess if the system maintains the correct page sequence within document sections.

**Example:**
```python
split_with_order = {
    "accuracy": 0.85,
    "total_sections": 10,
    "correct_sections": 8,  # Lower than split_no_order due to order requirement
    "section_details": [
        {
            "section_id": "section_1",
            "ground_truth_class": "Invoice",
            "ground_truth_pages": [0, 1, 2],
            "matched": True,
            "order_matched": True,
            "predicted_class": "Invoice",
            "predicted_pages": [0, 1, 2]  # Exact match including order
        },
        {
            "section_id": "section_2",
            "ground_truth_class": "W2",
            "ground_truth_pages": [3, 4],
            "matched": False,
            "order_matched": False,
            "predicted_class": "W2",
            "predicted_pages": [4, 3]  # Wrong order
        }
    ]
}
```

### Visual Reporting

Doc-split visualization is emitted as part of `DocumentEvaluationResult.to_markdown`
(in `models.py`) — a single service-owned renderer that interleaves split
metrics with extraction metrics and excluded-section annotations. The
upstream calculator's `generate_markdown_report` is not called by IDP.

### Integration with Evaluation Service

Document split classification metrics are automatically calculated during document evaluation when both ground truth and predicted sections are available:

```python
# Automatic integration during evaluation
result_document = evaluation_service.evaluate_document(
    actual_document=processed_document,
    expected_document=expected_document
)

# Split classification results are included in evaluation output
if result_document.evaluation_result:
    split_metrics = result_document.evaluation_result.doc_split_metrics
    # Access page-level, split accuracy, and detailed analysis
```

### Use Cases

1. **Model Validation**: Assess classification model performance at page and document levels
2. **System Tuning**: Compare different splitting algorithms or thresholds
3. **Quality Assurance**: Identify systematic issues in document segmentation
4. **A/B Testing**: Compare performance of different classification approaches
5. **Continuous Monitoring**: Track classification accuracy over time

### Best Practices

1. **Prepare Ground Truth**: Ensure ground truth sections have accurate:
   - `document_class` assignments
   - `page_indices` lists
   - Consistent section identifiers

2. **Interpret Metrics Together**:
   - High page-level accuracy but low split accuracy → Correct classification but poor grouping
   - Low page-level accuracy → Review classification model
   - High split accuracy without order but low with order → Page sequencing issues

3. **Use Detailed Analysis**: Review `page_details` and `section_details` to identify specific problem areas

4. **Monitor Over Time**: Track metrics across multiple evaluation runs to detect regression

### Error Handling

The calculator gracefully handles missing or malformed data:
- Missing `extraction_result_uri`: Section skipped with warning
- Invalid page indices: Empty list with warning
- Missing document_class: Recorded as "Unknown"
- Errors logged in `metrics["errors"]` array

### Example: Complete Workflow

The standard workflow is via `EvaluationService.evaluate_document`, which
calculates doc-split metrics automatically and surfaces them on the returned
`DocumentEvaluationResult`. For direct use of the upstream calculator, see
[Usage](#usage) above.
