---
title: "Test Studio"
description: "Interactive testing with curated datasets"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Test Studio

The Test Studio provides a comprehensive interface for managing test sets, running tests, and analyzing results directly from the web UI. To use it to tune a configuration on your own documents, follow [Measure, Tune, Re-measure](measure-tune-remeasure.md).

## What to expect

Each point below is stated in full in the section it links to.

- **A field's accuracy is only as firm as its number of observations.** At a
  measured 90%, the 95% margin is about ±13.7 points on 20 observations and ±3.4 on
  300, and a field that no document in the set contains reads 100% because every
  observation of it is a correct absence. Read the **Observations** and **95%
  margin** columns before acting on a field's accuracy
  ([Why the margin matters](#why-the-margin-matters)).
- **No interval covers errors in the ground truth.** Label quality is upstream of
  every number a run reports, which is why draft labels carry provenance and the
  review-effort estimate says how much to trust it
  ([How much review is enough?](#how-much-review-is-enough),
  [Every estimate states how much to trust it](#every-estimate-states-how-much-to-trust-it)).
- **Worst-first review misses confidently wrong labels.** When confidence does not
  rank errors on a set, the review-effort estimate reports **Unreliable** and
  recommends reviewing everything; the audit sample is the only way to find
  confident errors ([When confidence can't be trusted](#when-confidence-cant-be-trusted)).
  A misclassified document is often confidently wrong too, so it ranks low in the
  annotation queue's worst-first order
  ([Finding classification errors](#finding-classification-errors)).
- **A run scores against the set's current labels unless you pin a version.** The
  runner defaults to the set's current labels, including annotation in progress, not
  to the active reference ([Run pinning](#run-pinning)). A version published before 0.6.10
  has no snapshot of its labels ([Publishing a version](#publishing-a-version)).
- **Some profiles make a metric trivially perfect.** The stack-managed
  `realkie-fcc-verified` and `extractbenchpro` profiles disable section splitting, so
  a run on them measures extraction alone
  ([RealKIE-FCC-Verified](#realkie-fcc-verified), [ExtractBench Pro](#extractbench-pro)),
  and on single-section documents every graded packet metric is `1.0`
  ([Graded Packet Metrics](#graded-packet-metrics-run-level)).
- **A run started from the CLI finishes with no one watching.** The scheduled test
  run sweeper (`TestRunSweeperFunction`, run every five minutes by the
  `TestRunSweepRule` EventBridge rule) completes a run whose documents have all
  finished and queues its aggregation, as Test Studio's status poll does while the
  page is open. It visits only runs started in the last seven days, so a run older
  than that which never completed still needs one view in Test Studio
  ([Lifecycle flows](#2-test-run-management)).
- **Test-run documents are not in the Document List's default Production view**
  ([Where a run's documents appear](#where-a-runs-documents-appear)).

### Decisions to make

- **Which dataset to run**: a pre-deployed benchmark, the ConfBench extension, or your
  own documents ([Choosing a dataset](#choosing-a-dataset)).
- **Which pre-deployed test sets the stack deploys**
  ([Choosing which test sets a stack deploys](#choosing-which-test-sets-a-stack-deploys)).
- **Where your ground truth comes from**: uploaded with the documents, drafted by the
  pipeline and reviewed, or generated
  ([Creating Test Sets](#creating-test-sets),
  [Draft labeling](#draft-labeling-unlabeled-documents--ground-truth),
  [Generating synthetic test sets](#generating-synthetic-test-sets)).
- **How many draft labels to review**
  ([How much review is enough?](#how-much-review-is-enough)).
- **Which labels and which configuration a run measures**: current labels or a
  published version, and a profile's current revision or a pinned one
  ([Run pinning](#run-pinning),
  [Configuration Profiles and Revisions](#configuration-profiles-and-revisions)).
- **How to read the results**: per-field accuracy with its margin, and whether
  confidence is calibrated
  ([Field-Level Metrics](#field-level-metrics),
  [Confidence Calibration Metrics](#confidence-calibration-metrics)).

## Overview

The Test Studio consists of two main tabs:
1. **Test Sets**: Create and manage reusable collections of test documents
2. **Test Executions**: Execute tests, view results, and compare test runs



https://github.com/user-attachments/assets/9dfe2aac-f69e-4354-a44e-1fa2cf38fc6a



## Generating synthetic test sets

When the [Test Set Generator](extensions/idp-data-generator.md) extension is
installed, you can generate labeled synthetic documents (PDF + ground-truth JSON)
in two places: choose **Generate synthetic documents** in the
[Create test set](#creating-test-sets) wizard, or open a test set and choose
**Add documents → Generate synthetic documents** to generate into that set.
Either way you generate from a plain-language description of a document type or
from an existing configuration profile's document class. You can add an optional
**scenario** theme (with an AI **Suggest** helper), choose a **quality** level
(faster vs. higher quality), and see an estimated cost/time band before starting.
Generation is available to users in the `Admin` or `Author` group, and an Author
is also held to the profile-write rule for the configuration profile the job writes
its document class into or reads it from
([Who can write which profile](extensions/idp-data-generator.md#who-can-write-which-profile)).
When the request names that profile, a refusal comes back before anything is
queued. Generating from a description alone does not name it: the job writes the
class into `bootstrap-<class>`, a name known only once the schema is written, so the
rule is applied after that one schema-authoring model call. An Author whose scope
does not let them create that profile (for example one scoped to exact profile names,
or to patterns that do not match `bootstrap-*`) sees the job fail with the reason,
and a new test set it was generating into is marked **FAILED**. An Admin can create
the profile first, or give the Author a scope pattern that covers it.
Generation runs as a background job. A new set is listed straight away with a
**Generating** status, and that status shows the job's progress until it
completes. A new set's name whose id is already taken is refused when the job is
submitted, with the same message Test Studio gives. Once generation completes,
click a test set's name to preview its generated documents without running a test
execution. See the [Test Set Generator extension](extensions/idp-data-generator.md)
for details and installation.


## Deploying the ConfBench benchmark on demand

The [Test Set - ConfBench](extensions/confbench-testset.md) extension adds the
**amazon/ConfBench** benchmark — the same 75 FCC invoices as
[RealKIE-FCC-Verified](#realkie-fcc-verified) below, each degraded by up to 21
Augraphy noise pipelines (1,346 documents) — for confidence-calibration and OCR
robustness work.

It ships as an optional extension rather than a pre-deployed test set because
the full dataset is **32.71 GB**, roughly 42x the combined size of the four sets
below. After installing it you choose a size tier (from a 0.02 GB clean baseline
up to the full 32.71 GB) or hand-pick individual noise variants, and the ingest
runs as a background job. See the
[Test Set - ConfBench extension](extensions/confbench-testset.md).


## Pre-Deployed Test Sets

The accelerator deploys benchmark datasets from HuggingFace as ready-to-use test sets during stack deployment. The first four are deployed unless their stack parameters turn them off; ExtractBench Pro is deployed only when its parameter, `EnableTestSetExtractBenchPro`, is `true` (see [Choosing which test sets a stack deploys](#choosing-which-test-sets-a-stack-deploys)):

1. **RealKIE-FCC-Verified**: 75 FCC invoice documents
2. **OmniAI-OCR-Benchmark**: 293 diverse document images across 9 formats
3. **DocSplit-Poly-Seq**: 500 multi-page packets with 13 document types
4. **Fake-W2-Tax-Forms**: 2,000 synthetic US W-2 tax form images with 45-field ground truth
5. **ExtractBench Pro** (opt-in): 100 synthetic documents with hard-to-extract values, as two test sets: all 100 (`ExtractBenchPro`) and a 26-document stratified sample (`ExtractBenchPro-Stratified`)

The deployed datasets need no manual steps. Each test set has a corresponding **managed configuration profile** (e.g., `fake-w2`, `docsplit`) that is auto-selected in Test Studio when the test set is chosen. See [Configuration — Managed Configuration Profiles](configuration.md#managed-configuration-profiles) for details.

### Choosing a dataset

| Dataset | Use it for |
|---|---|
| [RealKIE-FCC-Verified](#realkie-fcc-verified) | Extraction accuracy on invoices; comparing model configurations; testing prompt changes. Its managed profile scores classification and splitting at 1.0 by construction, so a run measures extraction |
| [OmniAI-OCR-Benchmark](#omniai-ocr-benchmark) | Classification across diverse document types; extraction on complex nested schemas; benchmarking multi-format pipelines |
| [DocSplit-Poly-Seq](#docsplit-poly-seq) | Section splitting and classification accuracy; packet processing; page-level classification across diverse document types; section boundary detection in complex packets |
| [Fake-W2-Tax-Forms](#fake-w2-tax-forms) | W-2 extraction accuracy at scale; numeric precision on monetary fields (wages, taxes); structured form data with nested and repeating sections; the effect of image quality on OCR and extraction; comparing models over 2,000 documents for statistical significance |
| [ExtractBench Pro](#extractbench-pro) (opt-in) | Extraction from charts, diagrams, long tables and document-specific rules. `ExtractBenchPro-Stratified` is the 26-document sample for runs that need to finish quickly |
| [ConfBench](#deploying-the-confbench-benchmark-on-demand) (extension) | Confidence calibration and OCR robustness, on the RealKIE-FCC-Verified invoices under up to 21 noise pipelines |
| Your own documents | Measuring the documents you process: [create a test set](#creating-test-sets) from them, then [draft their labels](#draft-labeling-unlabeled-documents--ground-truth) if they have no ground truth |

### Choosing which test sets a stack deploys

Each pre-deployed test set has a `true`/`false` stack parameter in the **Test Sets (Test Studio)** parameter group. The first four default to `true`, and `EnableTestSetExtractBenchPro` defaults to `false` (see [ExtractBench Pro](#extractbench-pro)). Set one to `false` to deploy a stack without that dataset, for example where the stack cannot reach HuggingFace or the data is not wanted. A Terraform deployment takes the same settings as module variables, named in the table.

| Parameter | Terraform variable | Test set | Managed profile |
|---|---|---|---|
| `EnableTestSetRealKieFccVerified` | `enable_test_set_real_kie_fcc_verified` | RealKIE-FCC-Verified (`realkie-fcc-verified`) | `realkie-fcc-verified` |
| `EnableTestSetOcrBenchmark` | `enable_test_set_ocr_benchmark` | OmniAI-OCR-Benchmark (`ocr-benchmark`) | `ocr-benchmark` |
| `EnableTestSetDocSplit` | `enable_test_set_doc_split` | DocSplit-Poly-Seq (`docsplit`) | `docsplit` |
| `EnableTestSetFakeW2` | `enable_test_set_fake_w2` | Fake-W2-Tax-Forms (`fake-w2`) | `fake-w2` |
| `EnableTestSetExtractBenchPro` | `enable_test_set_extract_bench_pro` | ExtractBenchPro (`extractbenchpro`) and ExtractBenchPro-Stratified (`extractbenchpro-stratified`) | `extractbenchpro` |

A parameter set to `false` leaves out both the dataset's deployer and its managed configuration profile. On an existing stack, changing a parameter from `true` to `false` stops the stack refreshing that test set and profile, but does not remove them: the test set, its files under `TestSetBucket` and the profile stay in place, because results and profiles may refer to them. Delete the test set in Test Studio if you no longer want it. The profile left behind is still marked as stack-managed, so it stays read-only and cannot be deleted from the web UI, and no later update refreshes it until the parameter is `true` again; use **Create profile** for an editable copy. Changing it back to `true` returns the test set to the stack on that update: the deployer keeps a test set that is still in place, and deploys it again if it was deleted.

Each dataset's test set id is fixed: `realkie-fcc-verified`, `ocr-benchmark`, `docsplit`, `fake-w2`, `extractbenchpro` and `extractbenchpro-stratified`. A stack create or update refreshes the stack's own set under that id, but if you created a set with one of those ids yourself, the deployment leaves your set and its folder untouched and does not deploy that dataset; the stack still updates, and the custom resource's response reports `ID_IN_USE`. To get the dataset, delete your set; the deployer runs again only on a stack update that changes it, such as an upgrade to a release with a changed deployer, and deploys the dataset then.

---

### RealKIE-FCC-Verified

**Source**: https://huggingface.co/datasets/amazon-agi/RealKIE-FCC-Verified

This dataset contains 75 invoice documents sourced from the Federal Communications Commission (FCC).

https://github.com/user-attachments/assets/d952fd37-1bd0-437f-8f67-5a634e9422e0

#### Deployment Details

During stack deployment, the system automatically:

1. **Downloads Dataset Metadata** from HuggingFace parquet file (75 documents)
2. **Downloads PDFs** directly from HuggingFace's `pdfs/` directory
3. **Uploads PDFs** to `s3://TestSetBucket/realkie-fcc-verified/input/`
4. **Extracts Ground Truth** from `json_response` field (already in accelerator format!)
5. **Uploads Baselines** to `s3://TestSetBucket/realkie-fcc-verified/baseline/`
6. **Registers Test Set** in DynamoDB with metadata

#### Key Features

- **Fully Automatic**: Complete deployment during stack creation with zero user effort
- **Direct PDF Downloads**: PDFs are downloaded directly from HuggingFace's repository (no image conversion needed)
- **Complete Ground Truth**: Structured invoice attributes (Agency, Advertiser, GrossTotal, PaymentTerms, AgencyCommission, NetAmountDue, LineItems)
- **Benchmark Ready**: 75 FCC invoice documents ideal for extraction evaluation

#### Corresponding Config

Use with: the stack-managed `realkie-fcc-verified` profile (`config_library/managed_config/realkie-fcc-verified/config.yaml`)

Test Studio auto-selects the stack-managed `realkie-fcc-verified` profile for this test set. That profile sets `classification.document_shape.sectionSplitting: disabled`, because every document is one invoice: all of a document's pages form one `Invoice` section, and with a single class, classification makes no model call. A run on that profile therefore scores classification and splitting at 1.0 by construction, and measures extraction. `idp-cli process --test-set` and the SDK's `batch.process(test_set=...)` run on the active profile unless you name one, so pass `--config-profile realkie-fcc-verified` (`config_profile="realkie-fcc-verified"` in the SDK) for the same result. A profile copied from `realkie-fcc-verified` is a snapshot and keeps the section splitting it was copied with; to match, open *Advanced - known document shape* in its classification settings and set **Section splitting** to **One section** (stored as `sectionSplitting: disabled`).

The deploy-time preset, `config_library/unified/realkie-fcc-verified/config.yaml`, does not set `classification.document_shape.sectionSplitting`, so it keeps the default, `llm_determined`. A stack deployed with `ConfigurationPreset=realkie-fcc-verified` rebuilds its `default` profile from the preset on every update, and `default` is usually the active profile, so the preset keeps the `sectionSplitting` value that divides a packet into sections. To get one section per document in a profile built from the preset, set **Section splitting** under *Advanced - known document shape* to **One section** (stored as `sectionSplitting: disabled`) in it.

---

### OmniAI-OCR-Benchmark

**Source**: https://huggingface.co/datasets/getomni-ai/ocr-benchmark

This dataset contains 293 pre-selected document images across 9 diverse document formats, filtered from the OmniAI OCR benchmark dataset.

#### Document Classes

| Class | Count | Description |
|-------|-------|-------------|
| BANK_CHECK | 52 | Bank checks with MICR encoding |
| COMMERCIAL_LEASE_AGREEMENT | 52 | Commercial property leases |
| CREDIT_CARD_STATEMENT | 11 | Account statements with transactions |
| DELIVERY_NOTE | 8 | Shipping/delivery documents |
| EQUIPMENT_INSPECTION | 11 | Inspection reports with checkpoints |
| GLOSSARY | 31 | Alphabetized term lists |
| PETITION_FORM | 51 | Election petition forms |
| REAL_ESTATE | 59 | Real estate transaction data |
| SHIFT_SCHEDULE | 18 | Employee scheduling documents |

#### Deployment Details

During stack deployment, the system automatically:

1. **Downloads Metadata** from HuggingFace (metadata.jsonl)
2. **Downloads Images** for 293 pre-selected image IDs
3. **Converts to PNG** and uploads to `s3://TestSetBucket/ocr-benchmark/input/`
4. **Extracts Ground Truth** from `true_json_output` field
5. **Uploads Baselines** to `s3://TestSetBucket/ocr-benchmark/baseline/`
6. **Registers Test Set** in DynamoDB with format distribution metadata

#### Key Features

- **Multi-Format**: 9 different document types for comprehensive testing
- **Nested Schemas**: Complex JSON schemas with nested objects and arrays
- **Pre-Selected**: 293 images filtered for formats with >5 samples per schema
- **Deterministic**: Same images deployed every time for reproducible benchmarks

#### Corresponding Config

Use with: the stack-managed `ocr-benchmark` profile (`config_library/managed_config/ocr-benchmark/config.yaml`), which Test Studio auto-selects for this test set because the profile's name equals the test set id. The `ocr-benchmark` preset in `config_library/unified/` is a separate file and is not identical. Besides turning confidence scoring and document chat off, it changes what is extracted: it adds and rewrites field descriptions (for example, a transaction's `total` is its signed amount rather than the running balance, and an absent deposit or withdrawal is left null rather than set to 0) and adds values to an enum, so scores from the two are not interchangeable. A stack deployed with that preset as its Configuration Preset still runs this test set on the managed profile unless you pick another one.

---

### Common Features

The pre-deployed datasets share these deployment characteristics:

- **Fully Automatic**: Complete deployment during stack creation with zero user effort
- **Version Control**: Each dataset's version is pinned by the `DatasetVersion` property of its deployer custom resource in `template.yaml`
- **Smart Updates**: Skips re-download on stack updates unless version changes
- **Single Public Source**: Everything from HuggingFace - fully reproducible anywhere

### Deployment Time

- **First Deployment**: Adds the time each enabled dataset's deployer takes to download it from HuggingFace, prepare it (the DocSplit deployer also assembles the packet PDFs and their ground truth) and upload it to the test set bucket. That time has not been measured; it depends on HuggingFace and on which test sets are enabled, so set the ones you do not need to `false` (see [Choosing which test sets a stack deploys](#choosing-which-test-sets-a-stack-deploys)) if deployment time matters
- **Stack Updates**: Near-instant (skips if versions unchanged)
- **Version Updates**: Re-downloads and re-processes when DatasetVersion changes

### Usage

All test sets are immediately available after stack deployment:

1. Navigate to **Test Executions** tab
2. Select the test set from the **Select Test Set** dropdown:
   - "RealKIE-FCC-Verified" for invoice extraction testing
   - "OmniAI-OCR-Benchmark" for multi-format document testing
   - "DocSplit-Poly-Seq" for section splitting and classification testing
   - "Fake-W2-Tax-Forms" for W-2 tax form extraction testing
   - "ExtractBenchPro-Stratified" or "ExtractBenchPro" for extraction from charts, diagrams, long tables and document-specific rules
3. Enter a description in the **Context** field
4. Click **Run Test** to start processing
5. Monitor progress and view results when complete

[Choosing a dataset](#choosing-a-dataset) says what each test set is suited to.

---

### DocSplit-Poly-Seq

**DocSplit Dataset**: https://huggingface.co/datasets/amazon/doc_split  
**Documents Source**: https://huggingface.co/datasets/jordyvl/rvl_cdip_n_mp

The DocSplit dataset contains 500 multi-page packet PDFs created by combining pages from 13 different document types. Documents are sourced from the RVL-CDIP-N-MP dataset. Each packet combines several source documents of different types, to test classification and section splitting capabilities.

#### Benchmark Methodology

**DocSplit-Poly-Seq (Multi Category Documents Concatenation Sequentially):** Creates document packets by first determining a target page count (5-20 pages), then sequentially selecting documents from different categories without repetition. For each selected document, all of its pages are included while preserving the original page ordering, and this process continues until the target page count is reached.

This benchmark simulates the most common real-world scenario where heterogeneous documents are assembled into packets, as observed in medical claims processing where prescription records, laboratory results, and insurance forms are concatenated. The varying document types test models' ability to detect section boundaries based on content and structural transitions, a fundamental requirement for accurate packet splitting.

#### Document Types

The dataset includes 13 document types spanning common business and administrative documents:
- **invoice**, **email**, **form**, **letter**, **memo**, **resume**
- **budget**, **news article**, **scientific publication**, **specification**
- **questionnaire**, **handwritten**, **language** (non-English documents)

#### Packet Statistics

| Metric | Value |
|--------|-------|
| Total Document Packets | 500 |
| Total Pages | 7,330 |
| Total Sections | 2,027 |
| Avg Pages/Packet | 14.7 |
| Avg Pages/Sections | 3.62 |
| Avg Sections/Packet | 4.1 |
| Avg Unique Document Type/Packet | 3.67 |

#### Deployment Details

During stack deployment, the system automatically:

1. **Downloads Dataset** from HuggingFace (data.tar.gz containing source PDFs)
2. **Creates Packet PDFs** by merging pages from source documents based on bundled manifest
3. **Uploads Packets** to `s3://TestSetBucket/docsplit/input/`
4. **Generates Ground Truth** with document class and page split information
5. **Uploads Baselines** to `s3://TestSetBucket/docsplit/baseline/`
6. **Registers Test Set** in DynamoDB with metadata and document type distribution

#### Key Features

- **Multi-Section Packets**: Each PDF combines 2-10 source documents of different types
- **Splitting Evaluation**: Tests ability to correctly split packets into sections
- **Classification Diversity**: 13 document types provide comprehensive classification testing
- **Variable Page Counts**: Packets range from 5 to 20 pages with varying complexity
- **Ground Truth Included**: Complete page-level classification and splitting information

#### Corresponding Config

Use with: the stack-managed `docsplit` profile (`config_library/managed_config/docsplit/config.yaml`), which Test Studio auto-selects for this test set because the profile's name equals the test set id. The `docsplit` preset in `config_library/unified/` differs from it only in turning confidence scoring and document chat off; the `rvl-cdip` preset defines the same document classes but is not the profile this test set runs on.

#### Evaluation Metrics

This test set enables evaluation of:
- **Page-Level Classification**: Accuracy of classifying each page to correct document type
- **Section Splitting**: Accuracy of identifying section boundaries within packets
- **Split Order**: Accuracy of maintaining correct page order within each split section

---

### Fake-W2-Tax-Forms

**HuggingFace Source**: https://huggingface.co/datasets/singhsays/fake-w2-us-tax-form-dataset
**Original Source**: https://www.kaggle.com/datasets/mcvishnu1/fake-w2-us-tax-form-dataset (CC0: Public Domain)

This dataset contains 2,000 synthetically generated US W-2 tax form images with comprehensive structured ground truth. The forms contain fake data (names, IDs, addresses, financial figures) with only real city, state, and zip codes used.

#### Dataset Splits

| Split | Count | Description |
|-------|-------|-------------|
| Train | 1,800 | Training set images |
| Test | 100 | Test set images |
| Validation | 100 | Validation set images |

#### Ground Truth Fields (45 per document)

Each document includes structured ground truth in `gt_parse` JSON format covering all standard W-2 boxes:

| Category | Fields | Examples |
|----------|--------|----------|
| **Employer Info** | EIN, name, street address, city/state/zip | `box_b_employer_identification_number`, `box_c_employer_name` |
| **Employee Info** | SSN, name, street address, city/state/zip | `box_a_employee_ssn`, `box_e_employee_name` |
| **Control** | Control number | `box_d_control_number` |
| **Federal Wages** | Wages, SS wages, Medicare wages, SS tips, allocated tips | `box_1_wages`, `box_3_social_security_wages`, `box_5_medicare_wages` |
| **Federal Taxes** | Federal tax, SS tax, Medicare tax | `box_2_federal_tax_withheld`, `box_4_social_security_tax_withheld` |
| **Benefits** | Dependent care, nonqualified plans | `box_10_dependent_care_benefits`, `box_11_nonqualified_plans` |
| **Codes (12a-d)** | Code letter + value (4 entries) | `box_12a_code`, `box_12a_value` |
| **Checkboxes (13)** | Statutory employee, retirement plan, third-party sick pay | `box_13_statutary_employee`, `box_13_retirement_plan` |
| **State/Local (×2)** | State, state ID, state wages, state tax, local wages, local tax, locality | `box_15_1_state`, `box_16_1_state_wages`, `box_20_1_locality` |

#### Deployment Details

During stack deployment, the system automatically:

1. **Downloads Parquet Files** from HuggingFace (all 3 splits: train, test, validation)
2. **Extracts Images** from parquet `image` column (JPG format, 612×792px)
3. **Uploads Images** to `s3://TestSetBucket/fake-w2/input/`
4. **Converts Ground Truth** from `gt_parse` JSON to accelerator `inference_result` format
5. **Uploads Baselines** to `s3://TestSetBucket/fake-w2/baseline/`
6. **Registers Test Set** in DynamoDB with metadata

#### Key Features

- **Comprehensive Ground Truth**: 45 structured fields per document covering all W-2 boxes
- **Large Scale**: 2,000 documents enable statistically significant benchmarking
- **Synthetic = No PII**: Fake data eliminates privacy concerns for testing and sharing
- **Multiple Data Types**: Mix of string identifiers (SSN, EIN), monetary values (wages, taxes), codes, and checkboxes
- **Dual State/Local Entries**: Each form includes two state/local tax jurisdictions for array extraction testing
- **CC0 License**: Public domain — no attribution or redistribution restrictions

#### Corresponding Config

Use with: the stack-managed `fake-w2` profile (`config_library/managed_config/fake-w2/config.yaml`), which Test Studio auto-selects for this test set because the profile's name equals the test set id. The `fake-w2` preset in `config_library/unified/` differs from it only in turning confidence scoring and document chat off.

---

### ExtractBench Pro

**HuggingFace Source**: https://huggingface.co/datasets/llamaindex/ExtractBenchPro (Apache-2.0)
**Code and scoring**: https://github.com/run-llama/ExtractBench

ExtractBench Pro holds 100 synthetic documents (2,622 pages, 1 to 83 pages each) across 86 document types, with 144,141 expected values. Many values cannot be copied from the page: they are read off a chart or a drawing, counted under the document's own rules, or decoded with its own vocabulary. The values are fixed before the pages are rendered, so the expected output is exact.

Each document belongs to one of six challenge subsets:

| Subset | What makes a value hard | Documents | Pages | Expected values |
|---|---|---:|---:|---:|
| `interpretation_rules` | Instructions in the document govern records, versions, codes and units | 22 | 875 | 121,287 |
| `custom_terminology` | Definitions in the document set the meaning of terms | 14 | 606 | 15,242 |
| `conditional_aggregation` | Conditions decide which records count toward totals | 12 | 225 | 409 |
| `relational_diagrams` | The value depends on a line in a diagram | 20 | 352 | 2,349 |
| `charts_and_maps` | The value is read from a chart, map or other graphic | 25 | 557 | 1,347 |
| `long_single_pages` | Hundreds of values on one plotter sheet 13 to 17 feet long | 7 | 7 | 3,507 |

#### Two test sets

- **ExtractBenchPro** (`extractbenchpro`): all 100 documents.
- **ExtractBenchPro-Stratified** (`extractbenchpro-stratified`): 26 documents (688 pages, 38,580 expected values), for runs that need to finish quickly. The sample takes about a quarter of each subset, with at least 2. Within a subset, the documents are sorted by their number of expected values, and the sample takes the document at the middle of each equal interval. The sample therefore covers each subset's range of output sizes. Its mix of scan quality, length and business domain is within two documents of the full set's proportions.

#### Deployment Details

ExtractBench Pro is opt-in. Set the `EnableTestSetExtractBenchPro` stack parameter (in the **Test Sets (Test Studio)** group; `enable_test_set_extract_bench_pro` for a Terraform deployment) to `true` on a create or update. It defaults to `false` because the profile calls Claude Sonnet 5.5 and a run over the full set is a large, long-running job. With the parameter `false`, the stack deploys neither the test sets nor the `extractbenchpro` profile. Setting it back to `false` on a stack that has them stops the stack refreshing them and leaves them in place.

When the parameter is `true`, stack deployment:

1. **Downloads** the six JSONL files and the PDFs from HuggingFace at a pinned revision
2. **Uploads PDFs** to `s3://TestSetBucket/extractbenchpro/input/<document>.pdf`
3. **Uploads Baselines** to `s3://TestSetBucket/extractbenchpro/baseline/`, one section per document whose class is the document's file name
4. **Copies** the stratified sample to `s3://TestSetBucket/extractbenchpro-stratified/`. The sample is drawn only when every document deployed: a document that fails to download would shift every choice in its subset, so in that case the stratified set is recorded as failed rather than filled with different documents. The full set is still registered when documents are missing, with a description that says how many, and the next stack update that runs the deployer deploys it again
5. **Registers** both test sets in DynamoDB

#### Corresponding Config

Use with: the stack-managed `extractbenchpro` profile (`config_library/managed_config/extractbenchpro/config.yaml`), which Test Studio selects for both test sets. The profile holds one document class per document, built from the document's own JSON Schema. Each class matches its document by file name (`x-aws-idp-document-name-regex`) and section splitting is disabled, so classification makes no model call and a run measures extraction alone. Extraction uses Claude Sonnet 5.5, whose 1M-token window lets a long document go to the model in one request; the default extraction model id is held to 200,000 tokens. Request Amazon Bedrock access to Claude Sonnet 5.5 before running either test set. An EU stack calls the `eu.` profile of the model. A GovCloud stack stores the profile's `us.` id as written, so save a copy of the profile there with `us-gov.anthropic.claude-sonnet-5-5`. Numbers are scored with `NUMERIC_EXACT` and other values with `EXACT`. `benchmarks/harness/extractbenchpro_config.py` regenerates the profile from the dataset.

#### Limits

- The accelerator's evaluation scores the values only. The dataset's own metric, unified value F1, and its grounding scores come from the [ExtractBench evaluator](https://github.com/run-llama/ExtractBench), so the two sets of numbers are not directly comparable.
- Simple extraction sends a whole document in one request. Bedrock rejects a request whose page images add up to about 31 MB, with the message "Input is too long for requested model", whatever the model's window; a long scanned document can reach that. Smaller page images (`extraction.image.target_width` and `target_height`) keep the request under it. Advanced extraction splits a long section across requests, but a value that needs a chart or rule from another part of the document can be lost.
- The long single pages are single images many feet long. OCR and the page image see them at a resolution far below the printed scale.
- A run over the full set keeps all its per-field metrics, and its results page shows them. A comparison of several full-set runs is one response, so it can leave out some runs' field metrics; those runs read there as N/A, without a notice, and a comparison in which every run's were left out has no field comparison. See [TestResultsResolver Lambda](#testresultsresolver-lambda).

---

## Test Sets

### Creating Test Sets

Click **Create test set** on the Test Sets tab. A three-step wizard asks what you
are starting from, because each source leaves the set in a materially different
state:

| Source | What you provide | What you have afterwards |
|---|---|---|
| **Upload documents with ground truth** | A zip with `input/` and matching `baseline/` folders | Ready to publish |
| **Upload documents only** | A zip with just `input/` | Needs labeling — run [draft labeling](#draft-labeling-unlabeled-documents--ground-truth) next |
| **From files already in a bucket** (Admin only) | A file pattern (e.g. `*.pdf` or `invoices/**/*.pdf`) over the input or test set bucket | Labeled where baselines exist |
| **Generate synthetic documents** | A configuration or a description | Synthetic, labeled |
| **Start empty** | Just a name | Empty — add documents later from the set's page |

Generating requires the synthetic data generator extension; that option is hidden
when the extension isn't installed. An empty set is created COMPLETED with no
documents and is immediately usable as a destination for any of the sources under
[Adding Documents](#adding-documents-to-existing-test-sets).

Every source shares three optional fields:

- **Name** — letters, numbers, spaces, hyphens and underscores (max 50). Becomes
  the test set id, lowercased with spaces replaced by hyphens, so `My Set` and
  `my-set` are the same id. Uploading, starting from bucket files and starting
  empty all refuse a name whose id is already taken rather than replacing that
  set; to grow an existing set, use
  [Adding Documents](#adding-documents-to-existing-test-sets).
- **Description** — max 500 characters.
- **Document classification type** — metadata describing the mix of documents:
  *Unspecified* (default), *Single Class*, *Multi Class*, or *Packet Splitting*
  (packets that split into several sections).

The **From files already in a bucket** step adds a **Modified after** filter —
a preset (last hour, 24 hours, 7 days, …) or a custom date and time, read as UTC, which makes
it easy to pick up only recently reviewed documents — and a **Check matching
files** button that reports the match count before you commit. The
`addTestSet` and `addDocumentsToTestSet` API operations refuse a **Modified after**
value that is not an ISO 8601 date-time with a 400 naming the value, before writing
the set's record or queuing a copy. Changing the
bucket, the pattern or the time filter clears that count, and a check still
running when you change one of them is discarded rather than shown. When reading from
the input bucket, a matching document with no ground truth in the evaluation baseline
bucket is added **unlabeled**, as it is from every other source: its input is copied
and it waits for [draft labels](#draft-labeling-unlabeled-documents--ground-truth).
A broad pattern therefore brings in every file it matches, labeled or not, and
one unlabeled document makes the whole set read as `unlabeled` until it is
draft-labeled. A pattern re-applied when adding documents leaves every document
already in the set as it is, labeled or not, so labels drafted or reviewed in the set
are never replaced by the copy in the bucket. A set whose every match is unlabeled is created as an unlabeled set.
From either bucket a `.zip` the pattern matches is left out, because a `.zip`
written into a set's folder is read as a test-set upload; a pattern that matches
only `.zip` files fails with that reason. Every other matching file is copied.
Patterns match the full
object key: `*` matches within one folder level, `**` matches across folders, `?`
matches a single character. The folder path before the first wildcard must be typed
as it exists in the bucket; everything after it is matched regardless of case.

**Direct upload** still works as an alternative to the wizard: files placed
directly into the TestSetBucket under `<set-name>/input/…` are auto-detected.

Once a set exists, select it and use **Actions** to browse its documents, annotate
its ground truth, add more documents, edit its details, or delete it. Opening the
set — by clicking its name, or **Actions** → **Browse documents** — is where you
generate draft labels, annotate, prune documents and publish a version.

#### Deleting test sets

Deleting a set removes every file under its folder and then its record. A set that
a job is still writing — status `QUEUED`, `COPYING`, `UPDATING` (adding documents,
or a pre-deployed dataset being refreshed) or `GENERATING` — cannot be deleted
until that job finishes; the delete is refused with the set's status, and any
other selected sets are still deleted. A set whose job died is moved to `FAILED`
after a while (two hours for a copy, twelve for a generation) and can then be
deleted. A set left in one of those statuses by an older release, which recorded
no time for the status and so is never moved to `FAILED`, can be deleted
directly.

While its files are being removed a set shows `DELETING`. If some files cannot be
removed, the set is kept, marked `FAILED` with the reason, and the delete reports
an error; delete it again to finish. The record is kept on purpose: a folder with
no record is picked up as a [direct upload](#creating-test-sets) and would come
back as a new set.

A delete names registered sets only. An id that is not a single top-level folder
(such as `my-set/input`) or that has no record is refused, and nothing under it is
deleted. A folder in the test-set bucket that never became a set (one without an
`input/` folder, for example) is therefore not deletable from Test Studio; remove it
in the S3 console. **Remove** on a set's documents likewise removes only documents that are
in the set: a name that is not one, such as a folder that holds documents, is
reported as not in the set and removes nothing, and removing a document never
removes the ground truth of another document stored beneath its name.

When only some of the selected sets go, the Test Sets list reloads at once, so the
deleted ones disappear, and the error reads **Deleted N of M test sets** followed
by the reason for each set that was refused or could not be finished. If the
list cannot be reloaded either, the error says that some sets may not have been
deleted; refresh the page to see which.

### Browsing Test Set Documents and Ground Truth

Click a COMPLETED test set's name in the table (or select it and click
**Browse Documents**) to open the test set browser at
`/test-studio/sets/<test-set-id>`. It shows a paginated table of the set's
input documents with a first-page thumbnail preview, size, last-modified
time, and ground-truth section count. Thumbnails are rendered lazily in the
browser as rows scroll into view (for PDFs only the byte ranges needed for
page 1 are fetched, so large packets stay cheap). Each document name opens the
document's Test Studio item (`#/review-queues/test-sets/<id>/items/<document>`), the
edit page where its ground truth is read and edited. An older document link,
`#/test-studio/sets/<id>/doc/<document>`, opens the same item (with `?view=source`
kept).

The search box above the table searches the **whole set**, not the page on screen,
so a document several pages along is found from page 1. Pagination then runs over
the matches, and the count beside the heading reads "50 of 73 matching" so the page
is not mistaken for the whole result. Matching is a case-insensitive substring of
the document name, the same rule as elsewhere in the UI. A search reads up to
50,000 document names; past that the count is shown as a floor — `73+ matching` —
and the table asks for a narrower search rather than overstating what it counted.
Sorting is the one control that stays page-scoped — see
[Confidence-guided review](#confidence-guided-review).

This page is where a set is worked on end to end: **Publish version** at the top
acts on the set as a whole, while **Add documents**, **Generate draft labels**,
**Edit ground truth**, **Clear draft labels** and **Remove** sit above the document list and
act on its documents. See [Publishing a version](#publishing-a-version).

**Edit ground truth** means the same here and in the **Test Sets** list's **Actions**: it
opens the review-effort dialog (**Set up team annotation**), which sizes the review and
continues to the set's queue with **Continue to annotation**. For a set whose documents
are all labelled there is no review to size, so the primary button is **Review the set's
documents**, which opens the set's queue with its reviewed documents shown; the
**Nothing to review** alert says that labels can still be corrected one document at a
time, from a document's **Edit**.

A document's Test Studio item is the same edit page as a production review item:

- **Edit | View** switches between the ground-truth editor and the original PDF or
  image.
- The editor shows the document's page images on the left and an editable form over
  the baseline's `inference_result` on the right, plus a raw JSON tab. A
  multi-section baseline has a **Section** dropdown that also scopes the page images
  to that section's `split_document.page_indices`; when a baseline carries
  `explainability_info` geometry (created via **Copy to Baseline**), focusing a field
  highlights its bounding box on the page image. The page images carry **Zoom**,
  **Pan** and **Rotate** controls — rotate turns the page in 90° steps for a
  sideways or upside-down scan, re-fitting it to the panel and carrying any
  bounding-box highlight around with it. Rotation applies to every page you then
  navigate to, and **Reset View** clears it along with zoom and pan.
- Every save goes through the server, which records an `_editHistory` provenance
  entry (who, when, which fields changed). An Author edits a document whose labels
  are authored ground truth; a document with a review copy (draft labels from the
  pipeline) is reviewed by Admins and Annotators, and is view-only for an Author.

Note: page images are rendered in the browser from the source document
(test set documents are unprocessed, so no pipeline page images exist).
TIFF sources cannot be previewed in-browser; ground truth editing still works.

### Editing Test Sets

You can edit a test set's description and document classification type after creation:

1. Select a single test set in the table
2. Click **Edit** to open the edit modal
3. Update the **Description** (max 500 characters) or **Document Classification Type**
4. Click **Update** to save changes

### Adding Documents to Existing Test Sets

You can incrementally add documents to a COMPLETED test set — useful for building up test sets over time as new documents are processed and human-reviewed, or for growing a set you started empty.

The same **Add documents** menu is available in two places: on the Test Sets table (select one COMPLETED set, then **Actions → Add documents**) and on the set's own page (open the set, then **Add documents** above its document list). It offers these sources; **Generate synthetic documents** appears only on the set's own page:

- **From files in a bucket** (Admin only): Select a bucket, enter a file pattern, and optionally filter by modification time. Matching a pattern searches the whole bucket, so this source is not offered to Authors
- **From a zip upload**: Upload a zip file containing new documents and, optionally, their baselines. A document already in the set is skipped, with its baselines in the archive. Labels in the archive are recorded as uploaded ground truth: any `labelSource` or `_editHistory` they carry is removed, because only the server writes those. A zip with only `input/` adds unlabeled documents; a set that was fully labeled then shows as unlabeled until those documents are draft-labeled or reviewed
- **From processed documents**: Pick documents that have finished processing from a list of completed Production documents, newest first, with their configuration profile, a filter, and **Load older documents** for earlier ones. Each is copied into the set with any ground truth already saved for it in the evaluation baseline bucket. A document with **no** ground truth is added **unlabeled** rather than skipped, and the dialog names those documents before you confirm. If the set is labeled or draft-labeled, the dialog instead warns that one unlabeled document is enough to make the whole set read as `unlabeled` until you run **Generate draft labels**; its existing labels are kept. A document already in the set is skipped rather than copied again, so labels reviewed in the set are never overwritten. Available to Admins and Authors. Every selected document is checked on the server before anything is copied: it must have finished processing under a configuration profile the caller may access, so a user scoped to certain profiles cannot add documents outside them. If any selected document fails that check, the whole request is refused with one message that does not say which document or why. Admins can also open this dialog from the Document List: select documents there and choose **Add to test set**, then pick the set (see [Adding documents to a test set](web-ui.md#adding-documents-to-a-test-set)).
- **Generate synthetic documents**: Opens the generator already pointed at this set (requires the synthetic data generator extension)


On the table, the set shows an "Updating..." status while files are being added and the file count updates when it completes. On the set's page, a notice reports that documents are arriving and the list refreshes when they land; for generation it follows the job and refreshes when the job completes.

**Key behaviors:**
- **Documents without ground truth arrive unlabeled**: From the Input Bucket, by pattern or **From processed documents**, a file with no matching baseline data in the evaluation bucket is added without labels rather than skipped. Adding one to a labeled or draft-labeled set makes the set read as `unlabeled` until you run **Generate draft labels**; its existing labels are kept. From the Test Set Bucket, every matching file must still have a baseline folder, or the add fails.
- **Existing documents are kept**: Adding from a bucket, from processed documents or from a zip upload skips a document already in the set, so labels drafted or reviewed in the set are never overwritten by the copy being added. A zip upload skips such a document's input file and every baseline file for it in the archive, and adds the archive's other documents. To replace a document with a newer copy, or to take a newer copy of its ground truth from the evaluation baseline bucket, remove the document from the set and add it again. File counts are always recounted from S3 for accuracy.
- **Prepopulated file pattern**: The file pattern field is pre-filled with the pattern used to create the test set, so you can reuse or adjust it.
- **Time filter**: Use the "Modified after" filter — choose a preset (Last 1 hour, 4 hours, 24 hours, 7 days, 30 days) or select "Custom date/time" with a date picker to specify an exact cutoff, read as UTC; a date or time that is not real is refused beside the field. **Add Documents** copies against the cutoff **Check Files** counted with, so a file counted under a window such as "Last 24 hours" is not left out because it aged out of the window before you pressed **Add Documents**. This makes it easy to pick up recently reviewed documents without crafting complex patterns. It picks up documents new to the set only: a document already in the set keeps its copy even if its ground truth was reviewed again since.

### File Structure Requirements
```
my-test-set/
├── input/
│   ├── document1.pdf
│   └── document2.pdf
└── baseline/                      # optional — omit for an unlabeled test set
    ├── document1.pdf/
    │   └── [ground truth files]
    └── document2.pdf/
        └── [ground truth files]
```

### Validation Rules
- Each input file must have a corresponding baseline folder, **or** the test set
  must have no baseline folder at all
- Baseline folder name must match input filename exactly
- A test set with **no** `baseline/` folder is valid but *unlabeled* — it is
  waiting for [draft labels](#draft-labeling-unlabeled-documents--ground-truth).
  A *partially* labeled set (baselines for some documents but not others) is
  still a validation error, since that indicates an incomplete upload rather
  than a deliberate label-later workflow.
- When using Input Bucket as source, files without baselines are added unlabeled (not treated as an error), so the set can be partially labeled; it reads as `unlabeled` until those documents are draft-labeled
- Status: COMPLETED (valid), FAILED (validation errors), QUEUED/COPYING (creating), UPDATING (adding documents)
- These rules apply to a zip upload exactly as they do to folders found in the bucket: the
  zip extractor accepts an archive with no `baseline/` folder as an unlabeled set and still
  rejects one whose baselines do not line up with its inputs.
- A `result.json` in a zip upload, for a new set or an append, is stored without any
  `labelSource` or `_editHistory` it carries, so its labels count as uploaded ground
  truth rather than as reviewed in the set.

### Label state

Alongside `status` (does the test set's structure validate?), each test set
carries a **label state** describing how much trustworthy ground truth it has:

| Label state | Meaning |
|---|---|
| `unlabeled` | Documents only, no ground truth yet. Run **Generate draft labels**. |
| `draft` | Machine-generated labels present, not yet reviewed by a human. |
| `labeled` | Ground truth was supplied directly (upload or synthetic generation). |

Label state is independent of publishing: you can publish a version of a `draft`
set, and the unreviewed fields stay flagged as machine-generated.

### Removing documents from a test set

Open the set, tick the documents in its list, and choose **Remove**. The
confirmation names the documents, warns when any of them carry reviewed labels
(that review work cannot be recovered), and says when the set will be left empty.
For each document this deletes its `input/` object and its entire
`baseline/<file>/` folder, then recounts `fileCount` from S3.

Removal is refused while the set is busy — a draft-labeling job is running, or a
bucket or zip add is still being written — because either would be writing files
for documents that no longer exist.

A set may be emptied this way. It stays listed, COMPLETED with zero documents,
and can be grown again from **Add documents**. An empty set cannot be run,
published or draft-labeled until it has documents.

Removal edits the **mutable working draft**. Already-published versions are
unaffected as metadata records; see the storage caveat under
[Versioning](#versioning-test-sets).

### Source provenance

Each test set records where its documents came from, shown as a **Source** column:

- **Uploaded** — supplied by a user (zip upload, pattern-based, or direct S3 upload)
- **Synthetic** — produced by the synthetic data generator, which writes a
  `.source` marker into the test set prefix
- **Mixed** — both

## Versioning test sets

A test set is a **versioned benchmark object**, not just a folder of files. It
has one mutable working draft plus zero or more published versions — the same
model as a version-control system: the draft is the working tree, publishing is
a commit, and the *active reference* is a tag naming one of those commits. Which
version a test run is scored against is chosen per run, not taken from the tag —
see the note under [Publishing a version](#publishing-a-version).

### Publishing a version

> **Terminology.** A test set *version* is a published snapshot of the set's
> documents and labels. A Configuration Profile *revision* is a snapshot of a
> configuration, and the **Edit history** tab is a log of label edits — three
> different things. See the
> [terminology table](configuration-profiles.md#terminology-which-word-means-what).

Open the test set and click **Publish version** at the top of its page — beside the
label-generation and annotation controls, since publishing is what completes the pass
those two begin. The dialog names the version number it will create and how many
documents it covers, and takes an optional **Label** and **Notes** that appear
wherever versions are listed.

Publishing records the current document and label state as a numbered version
(`v1`, `v2`, …) and copies the set's labels to `{testSetId}/versions/{n}/baseline/`, so
the number names a fixed set of bytes that later annotation and later draft-labelling runs
cannot change. By default it also marks the version the **active reference** — the version
the **Test Sets** table reports as that set's reference point. Clear **Make this the
active reference** to publish without moving that pointer. Publishing does not require
every document to be reviewed; unreviewed fields keep their machine labels and remain
flagged as such, which supports time-boxed "first pass" golden sets.

The copy is what makes publishing take a moment on a large set, and it has a ceiling of
3000 baseline objects — what fits the 20-second budget the API's request dispatcher allows a
single resolver call, which is deliberately shorter than the gateway's own timeout so that a
slow call comes back as a labelled error rather than a bare one. A set above that is
**refused**, with that as the reason, rather than recorded as a version whose content was
never captured. Publishing such a set needs an asynchronous snapshot, which is not available
yet.

Retrying a publish that reported an error is safe, and the dialog stays open holding what you
entered so that retrying is the obvious thing to do. The copy can outlast that budget, so a
failure message does not always mean nothing happened: the retry either returns the version
the first attempt created, or tells you that attempt is still running and to wait for it —
those two outcomes are what it does instead of publishing again. Closing the dialog ends the
attempt, so publishing afterwards starts a new one.

⚠️ **A version published before 0.6.10 has no such copy.** Its number refers to whatever
the set's labels were when annotation was next started on it, which is not necessarily the
state that was published, and the original state cannot be recovered. Versions published
from 0.6.10 onward report how many objects they froze; earlier ones report nothing, which
is how you tell them apart.

⚠️ **The active reference does not decide what a test run is scored against.** A run
is scored against whichever version you pick in the runner, and that control defaults
to **Current labels** — the set as it stands, including annotation in progress —
rather than to the last published version, so that the ordinary review-then-rerun loop
scores the corrections just made. Pin a run to a published version explicitly if that
is what you want.

The button is available to Admins and Authors, the two groups
`publishTestSetVersion` is restricted to. It is disabled, with the reason on hover,
while a draft-labelling run is still writing labels, while the set is still being
written to, and when it has no documents.

On the **Test Sets** table the **Version** column shows each set's active reference,
and notes when the latest published version is ahead of it.

Concurrency: version numbers are allocated atomically, so two people publishing
at the same moment get distinct versions rather than one silently overwriting
the other. Published version items are also write-protected, and the
active-reference pointer only ever moves forward.

### Run pinning

A test run scores against the set's **current labels** by default — including any
annotation in progress toward the next version. That is the loop the review-effort
panel invites: correct twenty documents, run, see the improvement. A run started that
way records `testSetDraftVersion` when a transition was open, so its result can say
"current labels, draft toward v2" rather than nothing.

To score exactly the labels a published version preserved, pick that version under
**Test set version** on the run form, or pass `--test-set-version` to `idp-cli process
--test-set` (`test_set_version=` to the SDK's `batch.process`). The run records it as `testSetVersion`, and the
file copier stages that version's snapshot (`{testSetId}/versions/{n}/baseline/`)
rather than the live baselines. This is the counterpart of pinning a configuration
revision, and for the same reason: two runs are comparable only when both name what
they measured against, so a metric delta can be attributed to the configuration or to
the ground truth rather than left ambiguous.

A version with no stored labels has nothing to stage, so a run pinned to it falls back to
the set's **current** labels while still recording the version number it was asked for. Two
kinds of version are in that state: one published before 0.6.10 that nobody has annotated
since, and one published from a set that had no labels yet. The version picker marks both,
so the choice is visible before the run rather than only in the file copier's log
afterwards.

Note that a version published before 0.6.10 on a set that *has* been annotated since does
have stored labels — they were captured when annotation started — so a run pinned to it
scores those. They are not necessarily the labels the version was published with, which is
the caveat above.

> **Storage.** Every publish copies the set's whole baseline tree under
> `versions/{n}/baseline/`, and nothing prunes old versions; deleting the test set
> removes them all. For a 2000-document set that is a full copy of its labels per
> version — cheap in absolute terms, but it grows with every publish.

## Draft labeling: unlabeled documents → ground truth


The **Generate draft labels** dialog pages through the set independently of the
document list behind it, and a selection is kept as you page. Leaving *Extract
labels for every document that needs them* checked covers the whole set — the
server decides the scope, so no count from a single page is involved. Paging
offers one page at a time rather than jumping to an arbitrary page, because the
underlying listing is token-based and page N's position is only known once N-1
has been read.

The dialog also says where the labels go: generated labels are written to the set's
ground truth immediately, as draft labels to review, and its current labels are
preserved in the set's published version.

Creating a test set normally requires ground truth up front, which is the
expensive part. Draft labeling inverts that: upload documents **only**, run the
active configuration over them to produce machine-generated ground-truth
candidates with per-field confidence, then review the least trustworthy ones.

### Generating draft labels

1. Create a test set with documents but no `baseline/` folder (it registers with
   label state `unlabeled`)
2. Open the test set and click **Generate draft labels**
3. Progress is reported as documents complete; labels appear in the table as
   they land

Under the hood a labeling job is an ordinary test run: the documents go through
the same OCR → classification → extraction → assessment pipeline that scoring
runs use, and the results are harvested back into the test set's `baseline/`
prefix. This is deliberate — it means the confidence numbers attached to draft
labels are produced the same way as the ones a real evaluation reports, rather
than by a parallel code path that could drift.

By default the job labels every document in the set using the deployment's
active configuration; you can specify a different Configuration Profile, and a
specific revision of it.

### Label provenance

Every label records where it came from, shown as a chip in the document table:

| Chip | Meaning |
|---|---|
| **Draft (machine)** | Generated by draft labeling; unreviewed |
| **Reviewed** | Confirmed or corrected by a person in the ground-truth editor |
| **Uploaded** / **Synthetic** | Supplied as ground truth when the set was created |
| **Unlabeled** | No label yet |

Machine-drafted labels are never styled like human-verified ones — the
distinction is what makes the review loop trustworthy.

**Re-running is safe.** Draft labeling replaces a label only when that label is
itself a machine draft. Human-reviewed labels and hand-uploaded ground truth are
left untouched, so re-running with a newer configuration refreshes the drafts
without destroying confirmed work.

### Confidence-guided review

Each document shows the **lowest** per-field confidence across its sections —
the weakest field, not an average that would hide it. Confidence is colored
against the *configured* alert threshold from your assessment configuration
(red below the threshold, amber just above it), so the colors agree with the
confidence alerts elsewhere in the app instead of using fixed cutoffs.

The table defaults to **worst-first** ordering whenever confidence data is
present, so review starts where the labels are least trustworthy. Sorting
applies to the current page, because the document listing is paginated
server-side and the ranking needs confidence values the page carries and the
rest of the set does not. Search is not page-scoped — it runs over the whole
set — and the table says which of the two is which whenever the page is not the
whole set.

Reviewing a draft label happens on the document's Test Studio item, described
above; **Process Changes** flips the label to *Reviewed*.

**Saved changes are drafts until Process Changes.** A draft is stored under
`<set>/drafts/` in the TestSetBucket, outside `baseline/`, so it is not part of a
published version or a test run, and the label, the queue's progress and the
confidence curve are unchanged until it is applied. **Re-extract** deletes the draft
of each section whose fields it writes back, because the draft's edits were made over
the fields it replaces: those edits are lost, and the section opens with the
re-extracted values. A section the re-extract does not write — another section of the
packet, or authored ground truth, whose values it keeps — keeps its draft. Drafts
survive **Generate draft labels**, **Clear draft labels** and **Reset labels**, move
with their sections on **Edit Page Class**, and are deleted with the document when it
is removed from the set. Once enough of the set is
reviewed, publish a version to freeze it as a benchmark.

**A field you edit stops carrying the model's confidence.** The score describes
the value the model produced, so once you have replaced that value it says nothing
about what is on screen. An edited field shows *"Edited — the model's confidence no
longer applies"* in place of the percentage, and its provenance label changes from
*Ground truth:* to *Your value:*. A test-set document's values are labelled *Ground
truth:* whatever their source (draft, reviewed, synthetic or uploaded), and the JSON
tab's panel is titled **Ground truth**; *Predicted:* labels model output on a
production document only. Suppression is per field: correcting one field does not
hide the confidence of the others.

**Leaving the editor with unsaved edits prompts first.** This covers in-app
navigation as well as closing the tab — clicking a nav link with corrections
pending used to discard them silently.

Each field carries a **Highlight &lt;field&gt; on the page image** button where a
bounding box was recorded, which outlines where the value was read from; where
none was, the same slot explains why. Locating a value was previously available
only by clicking the field, with no visible affordance and no keyboard
equivalent.

## How much review is enough?

Reviewing every document in a large set is expensive, and most of that effort is
spent confirming labels that were already right. The **review-effort estimate**
answers the practical question instead: *how many documents must a human review
to reach a target accuracy?*

It works by measuring a **confidence→accuracy curve** for your test set — the
probability that a field labeled at a given confidence is actually correct. From
that curve it derives:

| Output | Meaning |
|---|---|
| **Documents to review** | Fewest documents that reach the target, taken in confidence-alert order |
| **Implied cutoff** | The confidence value at the boundary of that set |
| **Residual error** | Expected error remaining after that review |
| **Effort** | Estimated review time, including the audit sample below |
| **Audit sample** | Random spot-check of the *high-confidence* documents |
| **Burndown** | Residual error by review depth, charted at up to 500 depths |

On a large set the estimate reads a bounded sample of documents rather than all of
them, and scales what it finds to the whole set — both the confidences and the
share of documents that already carry ground truth, which is not review work. The
sample is taken in listing order, so a set whose labelled files sort together can
be sized off. When a partial sample holds only ground truth, the dialog says how
much of the set it read rather than reporting the set as fully labelled, and still
lets you continue to the annotation queue, which lists every document.

The burndown chart shows every review depth while the set holds up to 499
documents with draft labels. Past that it shows 500 depths: no review, the whole
set, the recommended depth and every depth where the confidence of the next
document changes, with the rest spaced evenly. The remaining error falls in a
straight line between those depths, so the chart draws the curve exactly,
including a steep drop over a handful of documents, and it stays the same size
however large the set is. The documents to review, residual error,
effort and audit sample are always computed over every document, not over the
charted points.

### How the curve is measured and refined

The curve comes from three sources of increasing fidelity:

1. **A prior**, before anything has been measured on your set — carried over from
   other sets so a cold start still gets an answer.
2. **Your reviewers' verdicts.** Every time someone saves a reviewed document,
   each field they *changed* is recorded as a case where the model was wrong and
   each field they *left alone* as a case where it was right. Because review is
   worst-first, these observations land exactly in the low-confidence range the
   estimate is most sensitive to. This is what "self-corrects as your team
   reviews" means concretely.
3. **A scoring run.** Running the test set measures correctness across the
   *whole* confidence range, including the high-confidence documents review never
   opens. This is the only source that can fully validate the estimate.

Curves are stored per **Configuration Profile and revision family**, because
confidence means different things across models, sampling parameters and
assessment settings — but not across prompt tweaks.

> **Which curve the estimate reads.** The estimate resolves the set's configuration
> from, in order: the `configVersion` argument; the set's declared `configVersion`
> (written when a set is created by the confbench planner or the synthetic-data
> generator, and what the class picker and test runner already use); and the
> configuration the set's **draft-labeling jobs** resolved (every labeling job's run
> carries the `ConfigVersion` the runner resolved). A job that failed labeled nothing
> and is not counted. If the jobs disagree — say one document was re-extracted under
> another profile — no single curve applies and the combined curve is used, labeled
> `mixed`. Within that profile it then resolves the
> **revision family**: every run records a *confidence fingerprint* — a hash of the
> confidence-relevant configuration (extraction model and sampling parameters,
> assessment settings), so a prompt edit keeps the fingerprint and a model swap
> changes it — and the harvest copies it onto each drafted label. Observations are
> recorded on the curve for that fingerprint **and** on the profile's pooled curve,
> and the estimate reads, most specific first: the revision family's curve; the
> profile's curve pooled across its revisions (when the current family has no
> observations yet, or the drafting runs used several revisions, labeled
> `mixed-revisions`); the set's combined curve across every configuration; the
> global prior. Whichever it used, it **reports it**: the modal shows a note under
> the confidence banner, and the API returns `curveSource` (`revision` | `config` |
> `aggregate` | `prior`), `configVersionSource` (`argument` | `test-set` | `bound` |
> `drafting-run` | `mixed`) and `confidenceFingerprint` / `confidenceFingerprintSource`
> (`drafting-run` | `mixed-revisions` | `partial` — some drafting runs predate the
> fingerprint, so their labels' family is unknown | null). So after a model swap on a profile the
> estimate does not silently inherit the old curve: it says it is using the pooled
> curve until the new family has observations of its own. While that note shows,
> treat the estimate as provisional — the pooled curve blends the earlier revisions'
> observations with whatever the new one has so far.
>
> Upgrade note: sets whose estimate used to read the combined curve now read the
> per-configuration one, so an estimate can change and a set can drop out of the
> **gold** tier when its own curve is thinner than the blend was. That is the honest
> reading, not a regression.
>
> Runs recorded before the fingerprint was stamped carry none, so their
> observations live only on the profile's pooled curve; the first run and review
> under a stamped revision start its own curve, and the pooled curve keeps
> accumulating as the fallback. There is still no supported way to reset a curve;
> the most reliable reset is a new test set.

### Every estimate states how much to trust it

A docs-to-review number computed from a generic prior looks identical to one
measured on your data, which makes it easy to over-trust. Each estimate therefore
carries an **estimate-confidence** state:

| State | What it means |
|---|---|
| **Prior** | Nothing measured on this set yet. Treat as a rough planning figure. |
| **Partially measured** | Some review observations, but the high-confidence range is still unmeasured. |
| **Measured** | A scoring run has measured the full confidence range. |
| **Unreliable** | Confidence does not predict correctness here — see below. |

Prior-driven estimates are reported as a **range** rather than a point value, and
the range tightens as observations accumulate.

The Test Sets table shows the same estimate as a tier in its **Est. label
accuracy** column.

**A set can move *into* "Not rated" as you review it, and that is the estimator
working.** With no measurements the tier is inferred from a cross-set prior, which
reads Bronze at most. Reviewing documents produces the evidence needed to test
whether confidence actually *ranks* correctness on this set — and if it does not,
the estimator withdraws the number rather than keep quoting an inferred one. So
"91.7% Bronze, 0 measurements" becoming "Not rated, 136 measurements" is a gain in
honesty, not a loss in quality; **Not rated** is deliberately not coloured as an error,
and clicking it shows the reason. Nothing about your labels got worse.

**A low figure on a set of hand-authored ground truth is a statement about the
confidence data, not about the labels.** A tier is always returned — `quality_tier`
yields at least Bronze even at `prior` estimate confidence, where no observation from
this set contributed anything — so a set of uploaded ground truth can read "76.1%
est. Bronze" purely from the cross-set prior. Those labels are the reference other
runs are scored against; the number beside them describes how little evidence the
estimator has, which is exactly what Bronze means.

Where no estimate is returned at all, the column distinguishes the two reasons rather
than showing a bare dash: `Ground truth` for a set whose labels are authored, and
`Not assessed yet` for one whose drafts simply have no curve yet. While the
per-set estimate requests are still in flight it reads `Estimating`, because a pending
request is not a verdict.

The `Est. label accuracy` column header opens a legend covering all four tiers and
their thresholds, so a `Bronze` badge can be read without already knowing the scale.

### When confidence can't be trusted

The whole approach rests on an assumption: lower confidence means a likelier
error. That is usually true, but not guaranteed, and two failure modes would
otherwise let the estimate certify a set that isn't actually accurate:

- **Overconfident model** — wrong *and* confident, so errors sit in the
  high-confidence documents that worst-first review never opens. This is the
  dangerous case: the estimate would report the target as met while real accuracy
  is lower.
- **Degenerate confidence** — every field scores about the same, so there is no
  worst-first signal at all and the review order is effectively arbitrary.

Both are detected. When either is present the estimate reports
**Unreliable** and recommends reviewing everything instead of a small sample,
rather than returning a number that looks actionable but isn't.

The **audit sample** is the standing mitigation for the first case: a small
random sample of the high-confidence, auto-accepted documents. It is the only
way to find confident errors, and it doubles as the only source of observations
for the high-confidence end of the curve. Its cost is included in the reported
effort rather than excluded to make the headline number smaller.

> **Note on the effort model.** Review time is currently estimated from the
> number of fields and sections per document using fixed per-field and per-page
> rates, measured from the test set where possible. It does not yet account for
> field complexity or individual annotator speed, so treat the time figure as
> coarser than the document count.

## Team annotation: the scoped queue

Once a test set has draft labels, several people can review it in parallel from a
shared **worst-first queue**. The queue is a view over the existing HITL review
machinery, so annotation uses the same ground-truth editor, the same claim-to-lock
behavior, and the same audit trail as production review.

### The Annotator role

`Annotator` is a least-privilege role for exactly this job — typically someone
onboarded for a single labeling effort, often external. An annotator is scoped by
**`allowedTestSets`**: the test set(s) they may read and annotate. They cannot
list other test sets, run configurations or publish versions. They review production
documents only in the Production review queues that list them in **Eligible
Annotators**, which `allowedTestSets` does not affect (see
[Review Queues](review-queues.md#annotator-guide)).

Create one from **User Management**: set the persona to `Annotator` and assign the
test set(s), then share the queue link
(`#/review-queues/test-sets/<test-set-id>`; an older
`#/test-studio/sets/<test-set-id>/annotate` link opens it too). You can copy that link from the
**Copy queue link** button on the queue itself, or open the queue for any set via
**Actions → Edit ground truth**, which goes there through the review-effort dialog.

Test sets are optional for an annotator. An account with none is denied every test
set by the scope check, so it has no Test Studio work, and works only the Production
review queues that list it; the form says so while no set is selected. Assignments
can be changed later from **Edit scope** without recreating the account, and
clearing them removes access to every set rather than granting all of them.

A user can hold `Annotator` alongside a higher role, for example a Reviewer who is
also in the Annotator group through the Cognito console or an identity provider
claim. User Management lists such a user under the higher role, and still shows
their test sets in the **Test Set Scope** column and in **Edit scope**, because the
scope check applies `allowedTestSets` to anyone in the Annotator group. Admin and
Author are never test-set scoped, so the field is not offered for them.

### What an annotator sees

Signing in, an annotator lands directly in their queue; if they have several
assigned sets they get a list to choose from. Their navigation contains that one
link and nothing else — no document list, no configuration, no other test sets.

The queue page shows:

- **Team progress** — reviewed / total for the whole set, shared across everyone
  working it, plus how many documents are currently claimed by other people.
- **Review queue** — the documents ordered by **confidence alerts**: the number of
  fields scoring below their configured threshold, most first, with the lowest
  field confidence breaking ties. This matches how human review has always ranked
  work in the Document List — a field below its threshold needs a human whether it
  missed by 2 points or 40 — and it reflects the actual effort in a document,
  which a single lowest score does not. Each card also shows the label source. A
  document claimed by someone else is greyed out and names who has it.
- **Each document opens on its Test Studio item** — the edit page, with the page
  images, per-field confidence, the JSON tab and the history.
- **A document is reviewed once every one of its sections is.** **Process
  Changes** applies every section — your saved changes where you made some, the
  labels as they are otherwise — and leaves only when the server counts the
  document reviewed; if it does not yet, the page stays and says so. (The set's own
  document table shows a part-reviewed document as **Awaiting review** in its Review
  state column.) ⚠️ That is a verdict on *all* the sections — each one is tagged
  human-reviewed, becomes ground truth protected from re-labeling, and is fed to the
  calibration curve as a correct-at-this-confidence signal — so choose it when you
  have actually looked at every section.
- **Show reviewed documents** — the **Assigned** and **Not assigned** filters leave
  out reviewed work, so this switches back to **All documents**: the way back to a
  document whose label you already confirmed, including to search for one by name. Those rows are not held in the browser, so revealing
  them re-reads the queue from the server and takes a few seconds on a large set.

Per-document actions sit in one bar at the top of the edit screen (the same screen as
production review items), so finishing a long document does not mean scrolling past
every field to reach them: **Edit | View**, **Reports** (**History**, **Processing
Report**), **Skip**, **Cancel**, **Save** and **Process Changes**, or the view switch,
**Reports** and **Claim** for an Annotator viewing an unassigned document. **Edit Page
Grouping** is on the **Document Editor** panel, beside its **Section** and **Show Fields**
dropdowns. Editing is draft-first: the fields are editable as soon as you may work the
document, with no step to start. **Save** keeps the open section's changes as a
draft, which is not reviewed and opens no version (*Saved your changes to {name} as a
draft. Process Changes writes them as reviewed ground truth.*): you, a later session or
the next assignee after a **Skip** open the document with it, and switching sections
with unsaved changes asks first. **Process Changes** saves the open section's changes,
applies every section's draft (the rest as they are) and re-runs evaluation and
summarization on the document's review copy (OCR, classification and extraction are not
repeated). Authored ground truth has no review copy, so for it **Process Changes** only
marks the labels reviewed. When no draft version of the set is open, **Process Changes**
first asks **Open a new version and save ground truth**: it opens the next version of
the set, the current version stays as it is, and your labels are written as reviewed
ground truth; **Cancel** leaves everything unchanged. While a draft version is open it
runs at once, and the header shows a `v{base} → v{draft}` badge (*Corrections go into
version v{draft}; v{base} is preserved.*); the queue page shows the same badge. Without
an open version a banner explains the steps: *Save keeps a draft. Process Changes opens
the next version of this set (the current version stays as it is) and writes these
labels as reviewed ground truth. Publish version on the test set freezes it.*

When you can't edit a document, the fields are shown read-only and one notice at the
top says why: it is assigned to someone else (*View only. This document is assigned to
{name}.*), nobody holds it (*View only. Claim this document to work on it; it is then
assigned to you and shows in Home › Tasks.*, with **Claim** in the notice), it isn't
assigned to you, or your role can't edit these labels. **Edit** and **View** keep their
labels. A document with confidence alerts opens on the **Confidence alerts only**
filter, with a notice such as *3 fields are below the confidence threshold.* and **Next
alert**, which steps through the open section's alert fields.

The title is the document's name with its status (**To review**,
**Reviewed** or **Skipped**), and the **Document Editor** panel has a **Section**
dropdown at its top left. The notices share one alert.

On large sets the queue is read a page at a time, and the page says so rather than
implying the whole set has been ranked. What bounds that page is the number of
document sections it can read in the time a request has, so a set of multi-section
packets ranks fewer documents at a time than a set of single-section ones.

> **The link is not a credential.** It only navigates; access is gated by the
> annotator's scoped Cognito session and re-checked server-side on every
> operation. A leaked link is useless without a scoped login, and revoking access
> is a user-management change rather than a URL rotation.

`allowedTestSets` is a separate axis from `allowedConfigVersions` (which restricts
*which configuration profiles'* documents a user sees). A user can carry both.

A **Reviewer** works Production review queues only. Test Studio queues, labelling and
test-set file reads are for Admins, Authors and Annotators: a Reviewer who labels test
sets also needs the Annotator role, with the sets in their `allowedTestSets`. Admins
assign documents to Annotators only.

Test Studio opens for Admins, Authors and Annotators. A Viewer or Reviewer who holds
none of those roles is not shown the documents a test run submits, their evaluation
reports or their ground truth, in the Document List or anywhere else in the API (see
[Test Studio run documents](rbac.md#test-studio-run-documents)).

### Adding and removing list items and fields

Ground truth often needs more than corrected values: a line item or transaction the
extraction missed, a row it invented, or a field it did not return at all. While a
document is yours to edit, the **Visual Editor** tab offers three controls for these, each
driven by the section's class schema in the configuration the labels were written
under:

- **Add item**, under every list whose items the schema describes (an invoice's line
  items, a statement's transactions), adds an empty item with every field the schema
  gives its items. Fill in the values; an item you leave empty is saved with every value
  `null`, which evaluation reads as a row with nothing in it.
- A **remove** button beside each item of such a list removes that item. Its confidence
  and bounding box go with it, so the items after it keep their own.
- **Add field**, under the section's fields and under each group of fields, lists the
  fields the schema declares that the extraction left out, and adds the one you choose,
  empty. A group or list the extraction returned as `null`, such as an address it did
  not find, shows **Add its fields** or **Add item** in place of its input, which fills
  it in from the schema the same way.

A value you type into one of these is yours, so it shows no model confidence, and text
you type into one of their number or true/false fields, or into any such field that
was empty, is saved as a number or a boolean where it reads as one.

The schema's bounds apply: **Add item** is unavailable once a list holds its
`maxItems`, and **remove** once it is down to its `minItems`, each saying why. **Save**
and **Process Changes** also refuse labels that break the schema's list sizes or
required fields, which the **JSON Editor** tab can still do, and name the first five
problems with a count of the rest; problems the labels already had when you opened them
do not block a save. The server applies the same rule when a section's labels are saved
as a draft or as reviewed (`saveTestSetDocumentSectionDraft`,
`saveTestSetDocumentSection`), against the stored labels and the section's
current draft, which is what Process Changes sends, and the class schema of the profile stamped on the stored
labels, else the set's declared profile, a profile bound to it or the one its draft-labeling run used, else a profile named after the set, else the active one, so labels sent by another client or
through the API are refused with the problems named (`LABELS_BREAK_SCHEMA`). The editor
reads only the declared profile and the name, so for a set with a bound or draft-labeling
profile the server can check a different profile than the editor offered. Labels are
not checked where the class schema or the stored labels cannot be read, or where that
profile is not one you may read: the set's own profile always is, another profile must
be in your configuration scope, and the active one is used only for an account with no
scope.
Labels uploaded in a zip and the completion of a review copy (`completeSectionReview`)
are not checked on the server.

The controls are hidden in three cases, and in the first and last a note says why. While
a **Show Fields** filter is on, because an item added there would be hidden as it is
added; a document with confidence alerts opens filtered to them, so choose **All
fields** to add or remove items. While real values of a tokenized document are shown.
And where the section's class schema cannot be read: the configuration the labels were
written under is still loading, is not one your account may read, or does not define the
class in a form the controls can read, such as a class from before the JSON Schema
configuration format. A section whose extraction returned no fields still offers **Add
field** (or **Add its fields**), so its labels can be written from the schema.
Where the class schema refers (`$ref`) to a definition it does not have, a warning names
the reference: the fields there offer no **Add item** or **Add field**, and the save check
does not look at them, until an Admin corrects the class.

The changes are saved like any other edit: **Save** keeps them in the draft and
**Process Changes** writes them as reviewed ground truth, with each changed value in the
label's edit history under your name. A test run evaluates the labels as saved, so an
added item is a row the extraction is expected to find, and a removed one is not.
The label's edit history matches a list's items by their content, so removing or adding
an item records that one item, with its values, and an edit inside an item records the
values that changed.

These controls are in Test Studio annotation only. A Production review, and the direct
edit of a processed document, correct the values a run extracted and keep their
existing controls; their **JSON Editor** tab still edits the whole result.

### Working the queue collaboratively

- **One shared queue per set.** Every annotator works from the same worst-first
  list. An Admin can also assign documents: select them and choose **Assign to…**
  to give them to one of the Annotators listed on the queue, or **Unassign** to
  release them; the **Annotators** table shows who holds what. The queue's
  **Settings** set its eligible Annotators and a time limit, which only schedules a
  reminder to the assigned Annotator: an assignment does not expire.
- **Claim to lock.** A document opens read-only until you choose **Claim**, from its
  row, from the edit screen's notice, or with **Claim (n)** for several selected
  documents; it is then assigned to you (see the
  [Annotator guide](review-queues.md#annotator-guide)). A document claimed by someone
  else drops out of everyone else's "next in queue", so parallel annotators
  self-partition without colliding — and the work self-balances, since whoever
  finishes first takes the next worst document.
- **Resume your own work.** A document you already claimed stays available *to
  you*, so an interrupted session picks up where it left off.
- **Shared progress.** The queue reports set-level counts (reviewed, remaining,
  claimed by others) across all annotators, so everyone sees the same picture.
- **Reviewed documents drop out** of the queue but still count toward progress.

Documents with no labels at all sort **first** — an unlabeled document is the
least trustworthy thing in the set, not the most.

Not yet supported: multi-reviewer agreement and adjudication.

### Correcting a misclassified document

Draft labeling runs the whole configuration, so a multi-class set is labeled by
whatever class the pipeline decided each document was. When that decision is
wrong, correcting it is two steps rather than one: the class *and* the fields
underneath it, which were extracted against the wrong schema.

Each document in the queue shows the class it was assigned. That is there so a
reviewer can notice a wrong one while working the list — it is the only column
that can reveal it. A document extracted against the wrong schema is often
*confidently* wrong, so its confidence and alert count look entirely normal, and
worst-first ordering therefore puts it last.

The class is **shown, not scored.** Nothing in the queue can tell whether a class
is wrong: the draft under review is itself the candidate ground truth, so there is
nothing to compare it against, and classification carries no meaningful
confidence. It is deliberately excluded from the queue ordering and from the
review-effort estimator, whose alert counts and confidence curve are defined in
terms of *field* confidence — folding a different kind of signal into that number
would double-count and corrupt the calibration the estimate depends on.

To find misclassifications *measured against a baseline*, use the
[Classification errors](#finding-classification-errors) panel on a test run.


A section's class is changed in **Edit Page Grouping**, whose class list holds the classes defined by the configuration
profile that produced these labels — not the deployment's currently active
configuration, which may have moved on since. The page does not show which
profile the class list came from, so where it matters, check the order below
against the set: a list of classes from the wrong profile looks exactly like a
list of classes from the right one.

The order is: the config stamped on the baseline; failing that the test set's own
declared profile; failing that a profile named after the test set, if one is listed
for you; failing that the deployment's **active** config. The third step is how the
stack-managed test sets (RealKIE-FCC-Verified, Fake-W2, DocSplit, OCR benchmark) get
the managed profile of the same name, the one **Run Test Set** preselects for them,
and with it the classes and schemas their labels use rather than those of whichever
preset the active profile holds. The same order chooses the class schema
behind **Add item** and **Add field**. Hand-uploaded ground truth carries no stamp —
nothing produced it through the pipeline — so a hand-uploaded set falls to the active
config rather than to the built-in preset. A synthetic set the configuration bootstrap
creates is named after its profile, so it gets that profile through the name step. When the profile the set
declares is outside your configuration scope, a warning above the
fields names it and says that **Edit Page Grouping** lists no classes and the
structure controls are not offered; an Admin can add the profile to your scope.
**Re-extract** runs on the same profile the class list comes from. After a section's class is changed and saved in **Edit Page Grouping**, the
section says **Fields still reflect the previous class** and offers **Re-extract**,
which re-runs that document and waits for the new labels before returning, so you
are never left looking at fields from the previous class. On a document with one
section it re-extracts the whole document; on a document with several it re-extracts
only the section you are looking at (see below). The note names the class the fields
were extracted under, so a section changed twice before it is re-extracted (Invoice to
W2, then to Payslip) still says Invoice, and a section changed back to that class shows
no note. The note stays with its section when a later save moves pages and renumbers
the sections, and when a different section is re-extracted. It also survives a page
reload: the save records the class the fields were extracted under on the section's
ground truth (`extractedAsClass` in its `result.json`, and in its draft if it has one),
and the editor reads it when it opens the section. Re-extracting the section, or a
**Generate draft labels** run that rewrites it, removes it from the section and from its
draft once the new fields are written; a re-extract deletes that section's draft
instead, so the section opens with the re-extracted values. For a section of
authored ground truth, whose values a re-extract keeps, the record goes when the
re-extract corrects the class. Saving or confirming the section's labels keeps it, because the
values are still the ones extracted under the earlier class. A class change saved
by a release that predates this is not recorded, so its note does not survive a reload.

The corrected class is sent into the re-run itself, not merely written onto the
existing labels: the document is re-processed with classification **skipped** and
your chosen class applied to every page, so extraction genuinely runs against that
class's schema. (Writing it onto the labels alone does not work — the run
classifies from the source document and would re-derive the class you just
corrected.) A configuration that uses Blueprint mode (`use_aws_blueprints: true`)
classifies the document itself and does not apply your class, so if the run comes
back under a different class the re-extract fails with that reason and nothing is
written: the class stays corrected and the fields stay as they were, for you to
correct by hand or re-extract under a configuration that does not use Bedrock Data
Automation.

Two consequences worth knowing:

- **Re-extraction replaces the labels it re-extracts**, including confirmed ones:
  the document's on a single-section document, the one section's on a packet.
  Asking to re-extract after correcting the class is a statement that the current
  labels are wrong, so they stop counting as reviewed. Everything else in the set
  is untouched. Authored ground truth (labels with no **Draft** or **Reviewed**
  source) keeps its field values; only the class is corrected.
- **A class the configuration does not define stays selectable** if the document
  already carries it, so a class that was later renamed can still be seen and
  corrected rather than silently blanked.

**On a document with more than one section, Re-extract works on one section.**
Changing the class for the whole document would merge all of its sections into one
and discard their ground truth, because a whole-document re-run applies one class to
every page and produces a single section. So on a packet the notice explains this
and its **Re-extract** button re-extracts only the open section: the document is
re-run with its grouping fixed, every other section keeping the pages and class its
ground truth records, and only that section's labels are replaced. Every other
section's labels, reviewed or not, are left exactly as they were. The re-run still
extracts every section of the document, so it costs about as much as re-extracting
the whole document; only the chosen section is written back. Each section must
record its pages and a class for this to work; set them in **Edit Page Grouping**
first if one does not. If the run does not come back with that section on the same
pages under the corrected class, the re-extract fails and the section's fields are
left as they were, with the reason as the error. That is what happens under a
configuration that uses Blueprint mode (`use_aws_blueprints: true`), which does not
apply a forced grouping.

**Edit Page Grouping cannot save while a re-extract or a draft-labeling job is still
to write that document.** The job writes its sections over the document's ground
truth when it finishes, so a grouping saved in between would be overwritten by a
whole-document re-extract, or would make a section re-extract fail. The save is
refused with a message saying so; wait for the job to finish (a re-extract usually
takes under a minute) and save again. A job that has already written the document,
or one that started more than six hours ago or has no recorded start time, does not
block the save.

The API follows the same rule. `reextractTestSetDocument` takes an optional
`sectionId` with `documentClass` to re-extract one section. A `documentClass` without
`sectionId` on a document whose baseline has more than one section is refused with a
bad-request error, before anything is written, whose message says to pass `sectionId`
instead; `generateDraftLabels` refuses a forced class there too, and forces a class
only onto exactly one named document.

Annotators can do this within their assigned sets; the operation is scope-checked
per test set like every other annotation operation.

To find *which* documents need this, use the
[Classification errors](#finding-classification-errors) panel on a test run
rather than hunting through the queue — a misclassified document often raises few
confidence alerts and so sorts low in worst-first order.

### Correcting a wrong packet split

A packet is split into sections before anything is extracted, and the split can be
wrong: pages grouped into the wrong section, a section that should be two, two that
should be one. That grouping **is** ground truth — `split_document.page_indices` is
what the doc-split metrics score classification against — so a wrong split makes the
classification ground truth wrong, not merely untidy.

**Edit Page Grouping** opens a board with every section side by side and each page as a
thumbnail, where a section's pages and its class are changed. On the queue's edit screen it is in the action bar at the top and opens
the board in a dialog (dismissing the dialog cancels); elsewhere it sits beside the
section selector at the top of the document. Either way it is kept away from the
extracted fields because it changes the document's structure, not one section's values. (**Pages in this section**, in the field
list below, stays as a read-only record of which pages the open section covers.)

Drag a page from one section to another, or use its **Move to section**
menu, which is the keyboard and screen-reader route to the same operation. A page's menu
also offers **View full page**, since a thumbnail is often too small to tell one document
type from another and the grouping decision depends on reading the page. Select several
pages first — shift-click extends over document order — and they move together, which
is usually what is wanted: a bad split normally misplaces a *run* of pages rather than
one.

#### Page order within a section

A section's pages are **ordered**, and the order is ground truth in its own right, not a
display detail. Two metrics read it: **Document Split Accuracy (With Page Order)**
compares the page lists exactly, and the graded packet score is half a page-ordering
score. So a packet whose pages were assembled out of reading order needs that recorded,
or the pipeline is scored against the wrong answer.

Drop a page **onto another page** to place it immediately before that one — within a
section or coming from another. Dropping onto the column's empty space instead puts the
page where document order says it belongs, which is what an ordinary move wants, so
correcting a split does not silently invent a custom order. Without a pointer, use
**Order within this section → Move earlier / Move later**.

A section whose pages are not in document order is marked **Custom page order**, so it
reads as deliberate rather than as a glitch, and that column gets a button to put it back
into document order. Only the section you ask for is re-sorted.

Saving preserves the order exactly as shown — including when you only came to change a
section's class.

**Your field values are kept.** This is the whole point of the feature. Saving a new
grouping writes the page grouping and the class and nothing else: extracted values,
their **Reviewed** provenance and the edit history all survive. Those values
were extracted from a different set of pages, so they may no longer match — the
warning afterwards names the sections that moved so you know which to check, and
**Re-extract**, offered after a class change (on one section at a time on a document with several), is there if you would rather the model redo it. It is
never done for you, because re-extraction is exactly the annotation loss this exists
to avoid.

A few rules the board enforces, all for the same reason — a packet split is a
**partition**, and ground truth that breaks that is worse than none:

- Every page must belong to exactly one section. A page in none would assert, as
  ground truth, that the page is not part of the document.
- A section with no pages blocks the save rather than disappearing. Deleting a section
  discards its field values, so it stays a deliberate act: drag the pages out, then
  delete it.
- A page the split had dropped entirely **can** be added. That is precisely the defect
  a reviewer is here to fix, so it is allowed in.
- A section you add starts with no field values, even when you deleted another section
  in the same edit: the board never gives an added section the number of a section the
  document already had, because a save keeps each section's fields under the number it
  is sent with.
- After a save, **Edit Page Grouping** is unavailable, with the reason *Loading the saved
  grouping…*, until the editor has re-read the saved sections. The save renumbers them,
  so a grouping opened from the sections shown before the re-read would name the wrong
  ones. If the re-read fails, the reason says so instead; choose **Refresh** to load
  the saved grouping.

Sections are renumbered so their ids follow page order. Several consumers take a
section's group index from its position in a list, and nothing otherwise guarantees
that list is in page order, so making ids agree with it removes the ambiguity.

Non-contiguous sections are supported, because the pipeline can produce them.

Annotators can do this within their assigned sets, scope-checked per test set like
every other annotation operation.

The same board is available on a processed document, from **More Actions › Edit Page
Class** on the document page — see [web-ui.md](web-ui.md#re-grouping-a-processed-documents-pages)
for the one difference that matters there.

### A section with no field values

A section can legitimately have nothing extracted, and the editor says which of three
things happened rather than showing an empty form:

- **No document class.** With no class there is no schema, so extraction had nothing to
  extract against. This is the actionable one: set the class in **Edit Page Grouping** first —
  re-extracting before that produces nothing. A section in this state is marked **(no
  class)** in the **Section** list. It
  often means the packet split is wrong and the pages belong with a neighbouring section,
  which **Edit Page Grouping** can merge.
- **Extraction ran and produced nothing**, on a section that does have a class.
- **A section added by re-grouping**, which starts with no values because nothing has
  extracted those pages as a group yet.

Section tabs name each section's class, so the one that is missing a class is visible
without opening each tab in turn.

### Annotating creates a new version of the set

Correcting ground truth changes what every previously-scored run was measured against, so
writing reviewed ground truth opens a *version transition*, shown in the header as e.g.
`v1 → v2`. Editing doesn't need one: **Save** keeps a draft, which changes no ground
truth. The first **Process Changes** on a set with no open transition asks **Open a new
version and save ground truth**, and confirming it opens the transition and writes the
labels.

Opening it is what names the version you are moving away from. The labels themselves
were already copied to `{testSetId}/versions/{n}/baseline/` when that version was
published, so `v1` keeps meaning the bytes it meant when a run scored against it, and
opening the transition does not disturb them. A set that arrived with its own ground truth and
was never published gets that state published first as `v1` — without it, the labels a set
was uploaded with are exactly the ones overwritten with no record of what they were.

That ordering is the point: drafts stay out of the ground truth, and the version opens
before any reviewed label is written, so it records what the labels *were*, not only
what they became.

**Copy queue link** includes the transition (`?v=2`). A link from a transition that has
since been published still works — the set is still annotatable — but the workspace says
the link is out of date and names the current transition, so nobody spends an afternoon
believing they are adding to a version that already shipped.

Publishing a version closes the transition. The next session opens the next one.

### Asking someone about one field

Some values cannot be settled by whoever is reviewing — the reviewer may not know
what a particular reference number means on the documents at hand. Clicking a
field reveals **Copy link to field**, which produces a URL that opens the same
document with that field selected and scrolled into view. Paste it into a chat message or
a ticket to ask for a second opinion.

The link is just navigation: the recipient's access is still checked on arrival,
so sharing one with someone who has no access to that test set grants them
nothing. Annotators see only their assigned sets either way.

This is deliberately a link rather than a formal escalation queue. Routing a
question to a designated subject-matter expert assumes an organisation structured
that way, and adds a workflow to maintain; a URL works for any team that already
has a chat tool, and the reviewer keeps ownership of the document.

### Edit history

Each label records who changed it, when, and which fields moved. Open a document
and use the **Edit history** tab, or **History › Field Edits** on the queue's
edit screen (which has no Edit history tab) — the same view as the edit screen in the main app.

> Not to be confused with a Configuration Profile **revision**, which is an
> immutable numbered snapshot of a *configuration*. This is a log of edits to
> *labels*. See the terminology table in
> [configuration-profiles.md](configuration-profiles.md#terminology-which-word-means-what).

Confirming labels with no edits is recorded too: the sign-off is itself the
auditable event. A confirmation straight after the same person's confirmation from
the same place is not recorded twice, and when the history reaches its limit the
oldest confirmations are dropped before any entry that changed a value.
The history lives inside the label, so it travels with a published version.

This covers "who approved these labels and when". Multi-stage approval chains
(preparer / reviewer / approver with separate sign-offs) are not implemented.

### Clearing draft labels

Re-labeling with a corrected configuration is the normal loop while tuning one, but
a re-run only *replaces* a draft where the new run produces a section for it. A run
that splits a document differently therefore leaves the previous sections behind,
and because a document's confidence is the minimum across its sections, one stale
section keeps the document reading low after the real problem is fixed.

**Clear draft labels** (Admin/Author, on the test set's document list) deletes every
machine draft in the set and leaves the documents in place, ready to re-label.

Only labels tagged `draft-machine` are removed. Reviewed labels, and any ground
truth that was uploaded or generated, are kept — a configuration retry must never
be able to discard the team's annotation work.

### Upload Methods
1. **UI Zip Upload**: S3 event → Lambda extraction → Validation → Status update
2. **Direct S3 Upload**: Detected via refresh button or automatic polling

## Test Executions

### Running Tests
1. Select test set from dropdown
2. **Optional**: Pin a **Test set version** (defaults to the set's current labels)
3. **Optional**: Select a **Configuration Profile**, and optionally a **Configuration revision**
4. **Optional**: Enter number of files to limit processing (useful for quick testing)
5. **Optional**: Add context description for the test run
6. Click "Run Test" (single test execution only)
7. Monitor progress via TestRunnerStatus
8. View results in integrated listing

![Run Test Set form with the test set, test set version, configuration profile and revision, file limit and context fields](../images/test-studio-run-test-set.png)

### Configuration Profiles and Revisions
The Test Studio supports running tests with specific Configuration Profiles and
revisions:
- **Profile selection**: Choose from available Configuration Profiles (e.g., `default`, `Production`, `lending`)
- **Revision selection**: Pin an exact revision of that profile, or leave it on **Current**. The picker appears only when the profile has revision history. A revision other than the current one follows the rule for restoring it: an Author may pin any revision of a profile they can edit, and only an Admin may pin an older revision of `default` or of a stack-managed profile. The same rule applies to a draft-labeling run ([Running a chosen revision](rbac.md#running-a-chosen-revision)).
- **Tracking**: Each run records both the profile and the pinned revision, shown in the run list, results, comparison view, and exports
- **Comparison**: Compare two runs of the *same* profile at different revisions — this is how you tell "the prompt change helped" from "the ground truth moved", because each run also pins the test-set version it scored against
- **Retention**: A revision pinned by a run is exempt from revision pruning, so later saves never push it out of the profile's history, but its body still expires `DataRetentionInDays` after the revision was cut, like every revision's ([Retention](configuration-profiles.md#retention))
- **Validation**: A run that names a profile that does not exist, or a revision whose body cannot be read (deleted, pruned, expired under the Configuration bucket's `DataRetentionInDays` lifecycle rule, or never cut), is rejected when submitted rather than queued to fail per document
- **Context Generation**: Test context automatically includes the selected profile and revision
- **No review queues**: A document processed by a test run is never held in a production review queue, whatever the profile's Review Routing switch and routing rules say, because the run is scored on the machine's output. Test set documents are reviewed in the test set's own queue instead

For full details on configuration profiles and their revisions, see [configuration-profiles.md](configuration-profiles.md).

### Deleting test runs
Deleting a run from **Test Executions** removes its record, its documents, the
ground truth staged for it in the Evaluation Baseline bucket, and its documents'
rows in the [reporting database](reporting-database.md): the evaluation, section,
metering, review and rule validation objects the reporting step wrote for each of
the run's documents. They are found by the names the reporting step gives each
document, so no other run's rows and no other document's are removed. The
reporting bucket is listed from the day before the run was created to the day
after it completed, with no upper bound for an aborted run, whose documents
can finish after the abort. The rows are deleted in the background just after the run is deleted;
if that fails, `clean-test-run-reporting` below removes them. The reporting bucket
is versioned, so each object is deleted with every earlier version and delete
marker it has, and the rows cannot be restored from a noncurrent version. The hourly
and daily metering rollups combine many documents in a row and are not changed.

A run deleted by an earlier release left its reporting rows in place. To remove
them, run `idp-cli clean-test-run-reporting --stack-name <stack>` to see what
would be deleted, then again with `--apply`
([`clean-test-run-reporting`](idp-cli.md#clean-test-run-reporting)). The Analytics
agent leaves out the rows of any folder named like a run either way.

### Test States
- **QUEUED**: File copying jobs queued in SQS
- **RUNNING**: Files being copied and processed
- **EVALUATING**: Documents processed, evaluation in progress
- **COMPLETE**: Test finished successfully, with every document processed and none recorded as failed. Documents are scored too unless the run had nothing to score them against — a test set with no published ground truth, or a configuration profile with `evaluation.enabled` false — in which case the run still completes and reports its cost and timing, and the results page says which of the two applies in place of the accuracy figures. A metric a run has no value for reads **Not scored** on the results and comparison pages, never 0, and a table of metrics none of which was measured is not shown. ⚠️ One case reports COMPLETE while a document did fail: promoting a document to an evaluation baseline overwrites the evaluation outcome the run is counted from, so a promoted document whose evaluation had failed is no longer counted as failed
- **PARTIAL_COMPLETE**: Test finished with some documents failed. A document whose evaluation failed or timed out (`EvaluationStatus` `FAILED` or `TIMED_OUT`) counts as failed, and the run's metrics cover the documents that were scored
- **FAILED**: Errors during processing
- **ABORTED**: Test run manually stopped before completion

### Aborting Test Runs
Test runs with status **QUEUED** or **RUNNING** can be aborted:
1. Click the "Abort" button next to the running test
2. The system will:
   - Stop all pending document processing workflows
   - Preserve results from already-completed documents
   - Update test run status to **ABORTED**
   - Calculate metrics for completed documents
3. View partial results including:
   - Accurate count of completed vs. total files (e.g., "48/50 files processed")
   - Evaluation metrics for completed documents
   - Cost breakdown for processed documents

A run's metrics and cost breakdown are computed from the documents the run itself submitted, the ones its record lists, and never from other documents stored under the run's folder. Uploads into an existing run's folder are refused. Aborting or deleting a run applies the caller's configuration scope (`allowedConfigVersions`) to the run's profile, as viewing it does.

**Note**: Test runs with status **EVALUATING**, **COMPLETE**, **PARTIAL_COMPLETE**, or **FAILED** cannot be aborted.

The abort waits a few seconds for each document's workflow to confirm it has stopped. A document that could not be confirmed stopped is reported rather than hidden. The Test Studio page shows a warning beside the success message. In the abort response, the message ends with the number of such documents, and `errors` gives, for each affected run, how many and why: the stop request could not be made, was refused, or was not answered in time; the document was at a processing step the abort cannot stop, such as rule validation or malware scanning; or the request was too large to wait for in full — each run's documents are sent in stop requests of up to 25, and the abort waits for the answers to at most 20 of them, taking every run's first request before any run's second (so at most 500 documents, and fewer when a run's count is not a multiple of 25) — in which case the remaining stop requests are sent at the same moment without waiting for an answer. The run is still marked **ABORTED**, but those documents may still be processing. Documents that had already finished are not counted among them.

The abort then waits for the run's documents to reach a final status. A document the wait did not see reach one is reported the same way, as not seen to reach a terminal state, even if its stop request was answered: a document can be reported stopped and still be processing, so the response describes what the wait read rather than what the stop requests answered. That includes a document whose status the wait could not read in time. When a stop request is still unanswered at the time by which the wait must end, the wait has no time left to read any status, so every document not already counted is reported this way, including one that had finished. A completed document counts as finished once its evaluation has a final status. Each document is counted at most once across the two counts. A document already reported as not confirmed stopped is not counted again. When the document abort reports that some of a stop request's documents failed without naming them, up to that many of the request's unfinished documents that no error names are taken to be those failures rather than counted a second time, so the two counts together are the fewest documents consistent with both readings, and the number still processing may be higher. If the wait itself fails, every document of the run is reported, because none was observed to finish.

### Results Management
- Lists every test run in the selected date range, up to 5,000. A range with more shows its newest 5,000 and says so; narrow the range to see older runs. If some runs in the range could not be read in time, the list warns that it leaves them out; refresh it or narrow the range
- Filter on any column. Combine filters with **and**, **or** and groups, and use `*` for any characters and `?` for one in text, for example `Test Run ID = invoices-2026*`. Free text searches every text column
- The filter stays in the page address, so you can share or reload a filtered list
- Selected runs stay selected while you change the filter or the page, so you can find two runs one after the other and compare them. They are listed under the filter: dismiss one to deselect it, or turn on **Show only selected** to see just them. A selected run stays selected when you load another date range, marked as outside it, so you can compare runs from different ranges
- Multi-select for comparison
- Navigate to detailed results view
- Abort running test runs
- Delete and export functionality

## Key Features

### Test Set Management
- Reusable collections with file patterns across multiple buckets
- Dual bucket support (Input Bucket and Test Set Bucket)
- Optional description field for documenting test set purpose
- Zip upload with automatic extraction
- Direct upload detection via dual polling
- File structure validation with error reporting

### Test Execution
- Single test concurrency prevention
- Optional file count limiting for quick testing
- Real-time status monitoring
- Global state persistence across navigation
- SQS-based asynchronous processing

### Results Analysis

![Test results for a Fake-W2-Tax-Forms run: cost, confidence and accuracy summary above the weighted overall score distribution](../images/test-studio-results.png)

- Comprehensive metrics display including:
  - **Test run metadata**: Configuration profile and revision, duration, context, file counts
  - **Overall accuracy and confidence metrics**
  - **Cost metrics**: Total cost and average cost per page
  - **Accuracy breakdown** (precision, recall, F1-score, false alarm rate, false discovery rate)
  - **Field-Level Metrics**: Per-field extraction performance table with columns: Field Name, Accuracy, Precision, Recall, TP, FP, TN, FN
  - **Average Document Split Classification Metrics**:
    - Page Level Accuracy (average across documents)
    - Split Accuracy Without Order (average across documents)
    - Split Accuracy With Order (average across documents)  
    - Total Pages, Total Splits (sums across documents)
    - Correctly Classified Pages, Correctly Split counts (sums across documents)
  - **Classification errors**: which documents were misclassified or split
    differently from the ground truth, and how (see
    [Finding classification errors](#finding-classification-errors))
  - **Cost breakdown** by service and context
- Side-by-side test comparison with all metrics including configuration profiles and revisions
- Export capabilities (JSON/CSV downloads include all metrics)
- Integrated delete operations

**Diagnosing a low-scoring document.** Opening a document from *Documents with
Lowest Weighted Overall Scores* lands on its detail page, where any section or
page whose class disagrees with ground truth carries a **Class mismatch** alert
next to its Class/Type value — hover it for the expected class. The edit page
(**Edit Data** in a section row's **⋮** menu, or **View Data** for a read-only role) shows the section's class
comparison in its **Visual Editor** tab as soon as it opens,
without needing the **Show Evaluation** toggle, which adds the per-field
comparison. Check the class before reading the extraction scores: a misclassified
page was extracted against the wrong schema, so its low score is a symptom
rather than the cause. See
[Seeing which pages were misclassified](evaluation.md#seeing-which-pages-were-misclassified-web-ui).

### Bulk Aggregation with Stickler

Test Studio uses Stickler's `BulkStructuredModelEvaluator` for accurate metric aggregation across multiple documents:

**How It Works:**
1. **Individual Evaluation**: Each document is evaluated with `include_confusion_matrix=True` to capture detailed field-level metrics
2. **Storage**: Raw Stickler comparison results are stored in S3 at `{doc_path}/evaluation/results.json` under the `stickler_comparison_result` field
3. **Aggregation**: When viewing test results, the system:
   - Scans DynamoDB for all documents in the test run (PK pattern: `doc#{test_run_id}*`)
   - Loads evaluation results from S3
   - Extracts `stickler_comparison_result` from each document
   - Uses `aggregate_from_comparisons()` to compute aggregate metrics
4. **Fallback**: Athena-based aggregation remains available for backward compatibility with older data

**Benefits:**
- **More Accurate**: Uses Stickler's confusion matrix for precise field-level metrics
- **Consistent**: Same evaluation engine for single documents and bulk aggregation
- **Efficient**: No Athena queries needed for new data
- **Cost Effective**: Reduces Athena query costs

### Graded Packet Metrics (Run-Level)

The exact-match split counters above (`page_level_accuracy`,
`split_accuracy_without_order`, `split_accuracy_with_order`) score packet
classification all-or-nothing — a section that groups 9 of 10 pages correctly
scores 0. Graded packet metrics from
`stickler.doc_split.packet_evaluation_metrics.evaluate_packet` score the same
per-doc partial correctness on five continuous [0.0, 1.0] axes. They were
already computed per document (surfaced in each doc's `evaluation/results.json`
under `doc_split_metrics`) but are now also aggregated at the run level and
rendered in the Additional Metrics panel:

| Metric | What it measures |
|---|---|
| **Final Score** | Composite of the four metrics below — the headline number |
| **Clustering Score** | How well predicted section boundaries match ground-truth grouping (ignoring section identity) |
| **V Measure** | Harmonic mean of homogeneity and completeness of the predicted clustering |
| **Rand Index** | Fraction of page-pairs whose "same section vs different section" relationship matches ground truth |
| **Avg Ordering Score** | How well the pages within each section preserve ground-truth order |

**Aggregation.** Simple unweighted mean across documents that reported each
key — the same idiom as `weightedOverallScores`. Per-doc scores are already
page-count-aware within a document (V-measure / Rand / ordering are computed
over every page of the doc), so averaging per-doc gives each document equal
weight in the run summary. Documents missing a key are excluded from that
key's mean (not zero-filled), so an older `results.json` payload without
graded metrics can't drag the newer docs' scores down.

**When the panel populates.**
- **Multi-section documents** (lending packages, DocSplit-Poly-Seq): metrics
  vary meaningfully per doc and the panel is the
  primary way to see how close-but-not-exact classification is. E.g. a run
  where `split_accuracy_without_order = 0.41` typically shows graded means
  around 0.56–0.69, revealing partial correctness the exact-match view
  clipped to zero.
- **Single-section documents** (OmniAI-OCR-Benchmark, standalone W-2s):
  every metric collapses to `1.0` trivially since there's nothing to
  mis-cluster. The panel still renders but adds no signal beyond the
  existing accuracy row.
- **Classification-only runs** (no class has an extractable field): the graded
  metrics populate as usual, and so does the
  [Classification errors](#finding-classification-errors) panel. With no
  extraction comparisons, every document is counted as excluded from extraction
  scoring, and the run falls back to Athena, which for such a run supplies only
  the split classification metrics and the cost. Overall accuracy, average
  confidence and the average weighted score stay empty, and the weighted overall
  score chart and table have nothing to show: Athena computes no overall
  accuracy, such a run has no compared fields for it to average confidence over,
  and an excluded document has no weighted score. A
  classification-only run that completed before this shipped **must be re-run**
  to show its graded metrics, classification errors and excluded count.
  Re-opening its results page does not recompute them: the stale-cache guard
  (see **Backward compatibility** below) checks only that each key is present,
  and that run's cache already holds all three keys, as `{}` or `0`. The
  exception is a run whose cache was last written before 0.6.7, which added the
  `classificationErrors` key: the guard finds that key missing and re-aggregates
  the run the first time you open its results, so it recovers without a re-run,
  provided its documents are still within the stack's `DataRetentionInDays`.
- **No page overlap between ground-truth and prediction** (rare — usually an
  OCR page-count mismatch): `evaluate_packet` returns nothing for that doc
  and it's absent from the map. If no doc in the run reported any graded
  metric, the panel hides entirely rather than showing an all-null table.

**Backward compatibility.** Runs that completed before the aggregation
Lambda knew about graded metrics re-aggregate once on next view — the stale-
cache guard treats a missing `gradedPacketMetrics` key as "recalculate this
run's cache." No manual migration required.

The recompute is queued asynchronously (aggregation re-reads every document's
`results.json` from S3 and can take minutes on a large run, well past the
API's read timeout), so the **first** view of a pre-existing run still renders
immediately from its cached metrics with the graded panel hidden; reload once
the re-aggregation finishes to see the graded rows. Because the cache write
always includes the `gradedPacketMetrics` key — `{}` when a run legitimately
has no graded metrics, e.g. single-section documents — a run is re-queued at
most once and never loops.

### Finding classification errors

Split accuracy tells you *how often* classification was right. The
**Classification errors** panel tells you *which documents* were wrong and what
they were confused for, so the number is actionable without opening each
document's evaluation report.

This matters more than the percentage suggests. Extraction runs against the
schema of the class a document was assigned, so a wrong class makes every field
for that document unreliable — including fields that look perfectly plausible,
because the model filled in the wrong schema competently. Worse, a misclassified
document can be *confidently* wrong, which means it raises few confidence alerts
and therefore ranks **low priority** in the annotation queue's worst-first order.
Without this panel it is the failure most likely to go unnoticed.

![Classification errors panel for a DocSplit-Poly-Seq run, listing each wrong class and unmatched section with its expected and predicted class and pages](../images/test-studio-classification-errors.png)

Three kinds are distinguished, because they call for different fixes:

| Issue | Meaning | What to do |
|---|---|---|
| **Wrong class** | The document was assigned a different class than the ground truth. | Correct the class in the annotation queue (and re-extract the document, or on a packet the section), then re-run. |
| **No matching section** | No predicted section the evaluation recorded holds exactly the pages the ground truth expects: the prediction split them, merged them with other pages or left some out, or, where the row says *not recorded*, the evaluation's record of the document is incomplete. The row lists the recorded predicted sections over those pages, with their classes and pages. | A *splitting* problem, not a labelling one — look at how classification groups pages into sections ([`sectionSplitting`](./classification.md#section-splitting)) rather than at the class list. A listed section under another class also means those pages were extracted with that class's schema. A row that says *not recorded* need not be a splitting problem: see the limit on classes excluded from processing below. |
| **Page order** | Right class and right pages, wrong order. | Extraction is unaffected. This is what "Split Accuracy With Order" penalises and "Without Order" does not. |

A row is **Wrong class** only when the prediction has a section on exactly the
expected pages under another class. A five-page invoice the prediction split into
three invoices is **No matching section**, predicted **Invoice ×3**, with pages
`1-5 / 1-2 | 3-4 | 5`: pages are numbered from 1, as in the document's
evaluation report, and `|` separates the predicted sections. A **Page order** row
lists each side's pages in the order that side has them, so a three-page section
predicted in reverse reads `1-3 / 3, 2, 1`.

Each row links into the annotation queue for that document, which is where the
class is corrected — see
[Correcting a misclassified document](#correcting-a-misclassified-document).

**Four limits worth knowing:**

- The list is **capped** (200 entries), because a run's whole result set is stored
  as a single record. Wrong-class errors sort first so a run full of page-order
  differences cannot crowd them out, and the panel states the true total when it
  truncates — "Showing the first 200 of 340". For the same reason a
  **No matching section** row lists at most 5 predicted sections, and says how
  many there were ("first 5 of 12 predicted sections"); the document's evaluation
  report lists them all.
- A predicted section of a class
  [excluded from processing](./classification.md#excluding-static-pages-eg-instructions-legal-boilerplate)
  is recorded by the evaluation without its class or its pages, because the
  result extraction writes for it is a stub, and a predicted section whose result
  could not be read is not recorded at all. So the evaluation pairs neither with
  the ground-truth section on its pages, which is **No matching section** whether
  or not the class was right, and the row says *not recorded* for the pages no
  recorded predicted section covers. The panel does not tell whether an
  unreadable result was the prediction's or the baseline's, so an unreadable
  baseline section also makes the document's **No matching section** rows say
  *not recorded* for pages no recorded predicted section covers, and has no row
  of its own. The document's evaluation report lists its excluded
  sections with their classes and pages. A baseline taken while a class was
  excluded records that class's sections the same way, so they are listed with
  expected class *Unknown* and no pages, unless the prediction also has a section
  of an excluded class.
- A run aggregated by an earlier release shows each of its unmatched sections as
  **No matching section** without the predicted sections, because its stored
  result does not carry them. That result also cannot tell a split from a wrong
  class on the right pages, so a wrong class shows the same way. A new run of the
  test set tells the two apart and lists the predicted sections.
- Runs evaluated **before this shipped** show no panel until they re-aggregate,
  which happens automatically the first time you open their results. Runs
  aggregated through the Athena fallback path have the percentages but not the
  per-section detail. The exception is a classification-only run, whose detail
  the aggregation still collects and the fallback keeps. One cached before the
  fallback kept it must be re-run to show it, unless its cache was last written
  before 0.6.7, in which case it re-aggregates like any other run evaluated
  before this shipped (see
  [Graded Packet Metrics](#graded-packet-metrics-run-level)).

### Field-Level Metrics

Test results include detailed per-field extraction performance metrics displayed in an interactive table with optional confidence calibration columns:

**Displayed Columns:**
1. **Field Name**: The name of the extracted field (hierarchical with expand/collapse)
2. **Accuracy**: `(TP + TN) / (TP + FP + TN + FN)` - Overall correctness
3. **Observations**: how many comparisons produced this field's accuracy
4. **95% margin**: sampling uncertainty on that accuracy, in percentage points, with the
   interval itself in the cell tooltip
5. **Precision**: `TP / (TP + FP)` - Accuracy of positive predictions
6. **Recall**: `TP / (TP + FN)` - Coverage of actual positives
7. **AUROC** (when available): Area Under ROC Curve - how well confidence discriminates correct from incorrect (1.0 = perfect)
8. **ECE** (when available): Expected Calibration Error - measures calibration quality (0.0 = perfect)
9. **Brier** (when available): Brier Score - mean squared error between confidence and outcome (0.0 = perfect, 0.25 = random)
10. **ECARB@30** (when available): Error Capture at Budget 30% - practical metric showing % of errors caught when reviewing lowest-confidence 30% of data, with gain multiplier vs random (e.g., "89% (3.0x)")
11. **TP** (True Positives): Correctly extracted values
12. **FP** (False Positives): Incorrectly extracted values
13. **TN** (True Negatives): Correctly identified as absent
14. **FN** (False Negatives): Missed extractions

#### Why the margin matters

A field's accuracy is a proportion measured on however many observations that field
happened to get, and the point estimate alone cannot distinguish 100% measured on 3
observations from 100% measured on 300. The two justify completely different decisions.

This matters more per field than it does overall. A run's overall accuracy firms up
much faster than any single field's, because every field of every document contributes
to it. A field that appears once per document gains one observation per document, so a
badly-broken field can sit inside a healthy-looking overall score until the set is large
enough to expose it. At a measured 90% accuracy:

| Observations | 95% margin |
|---|---|
| 20 | ±13.7 pts |
| 100 | ±6.0 pts |
| 300 | ±3.4 pts |
| 500 | ±2.6 pts |

So a field reading "90%" on 20 observations sits somewhere between 69.9% and 97.2% —
the interval, which is authoritative. (Subtracting the margin from the point estimate
would suggest 76%; the interval is asymmetric near the ends, which is exactly why the
tooltip shows the bounds.)
Fields whose margin exceeds 10 points are rendered in a subdued colour — a statement
about how much evidence there is, not a defect in the field.

The interval is a [Wilson score
interval](https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval),
not the textbook normal approximation. Per-field results routinely sit at 0% or 100% on
few observations, where the normal interval leaves `[0, 1]` entirely — at 20 observations
and 90% accuracy it reports an upper bound of 103%. An impossible accuracy makes a reader
discount the number instead of the sample size, which is the opposite of the intent.

**What the margin does not cover.** It describes sampling uncertainty only — how much this
field's accuracy could move if you scored a different sample of the same size from the
same population. It does not account for:

- **Errors in the ground truth.** If the labels are themselves wrong some of the time, the
  true accuracy lies outside this interval and no sample size fixes it. This is why label
  quality (see [How much review is enough?](#how-much-review-is-enough)) is upstream of
  every number here.
- **Documents that don't look like production.** A non-representative set gives a tight
  interval around the wrong number.
- **Observations that repeat within a document.** For fields appearing many times per
  document (table rows), observations are not independent — 300 line items from 10
  documents carry less information than 300 from 300 documents — so the margin reads
  tighter than it should. Compare **Observations** against the run's document count to see
  when this applies.
- **Fields that never appear in the set.** An observation where the field is absent from
  both the ground truth and the prediction counts as a correct one (a true negative), so a
  field no document in your set contains reports **100% accuracy** — correctly, in that
  the system was right to extract nothing, but it tells you nothing about whether the
  field would be extracted when present. Optional fields on documents that do not carry
  them behave this way routinely: in one 5-document generated set, three of 38 fields were
  legitimately absent from every document. The wide margin flags these (100% on 5
  observations is ±21.7 points), but before acting on any field at 100%, check whether it
  actually appears — a field's accuracy is only about extraction if there was something to
  extract.

Runs aggregated before this was added still show both columns: the values are derived from
the confusion-matrix counts those runs already stored.

**Features:**
- **Hierarchical Display**: Nested fields with expand/collapse controls
- **Searchable**: Filter fields by name to quickly find specific metrics
- **Sortable**: Click any column header to sort by that metric (including confidence columns)
- **Column Preferences**: Show/hide columns via preferences menu (confidence columns auto-added when data available)
- **Expandable Section**: Collapsed by default to keep results view clean
- **Paginated**: 10 fields per page for easy navigation
- **Resizable Columns**: Adjust column widths as needed
- **Backward Compatible**: Confidence columns only appear for test runs whose per-doc results include the `confidenceMetrics` blob (older runs from before this feature landed simply don't show them)
- **Interactive Help**: Info icons next to metric names provide explanatory tooltips with links to documentation (Wikipedia for standard metrics, Stickler docs for ECARB@30). Available for all accuracy metrics, confidence metrics, confusion matrix components, error rates, and split classification metrics

**How It Works:**
- Backend stores confusion matrix values (TP, FP, TN, FN) from Stickler aggregation
- Backend computes confidence calibration metrics (AUROC, ECE, Brier) using Stickler's `BulkStructuredModelEvaluator` in the aggregation Lambda
- UI calculates Accuracy, Precision, and Recall on-the-fly from confusion matrix values
- Confidence columns dynamically appear only when `confidenceMetrics` data is present
- Metrics displayed with 3 decimal precision (e.g., 0.850)

**Use Cases:**
- **Extraction Quality**: Identify which fields have low extraction accuracy
- **Confidence Calibration**: Discover poorly calibrated confidence predictions (high ECE = overconfident or underconfident)
- **Confidence Discrimination**: Check if confidence separates correct from incorrect predictions (low AUROC = poor discrimination)
- **Comparison**: Compare field-level performance across test runs
- **Prioritization**: Prioritize prompt engineering efforts on problematic fields or fields with poor confidence calibration
- **Tracking**: Track improvement in specific fields after configuration changes

#### Confidence Calibration Metrics

https://github.com/user-attachments/assets/1d17ea33-f098-4d9e-a461-1113b9dc3ce9

The evaluation engine uses Stickler's bulk aggregator to compute confidence calibration metrics alongside traditional accuracy metrics. These metrics assess how well the model's confidence scores reflect actual correctness.

**What Are Confidence Calibration Metrics?**

When a model extracts a field with 90% confidence, ideally 90% of such predictions should be correct. Calibration metrics measure how closely confidence aligns with accuracy:

| Metric | What It Measures | Perfect Score | Interpretation |
|--------|------------------|---------------|----------------|
| **AUROC** | Discrimination: Can confidence separate correct from incorrect predictions? | 1.0 | 0.5 = random guessing, 1.0 = perfect discrimination |
| **ECE** | Calibration: How far off is confidence from actual accuracy? | 0.0 | 0.0 = perfectly calibrated, >0.1 = poorly calibrated |
| **Brier** | Overall quality: Mean squared error between confidence and correctness | 0.0 | 0.0 = perfect, 0.25 = random guessing, 1.0 = worst |
| **ECARB@30** | **The business metric**: Errors caught when reviewing 30% of data (sorted by confidence) | 100% (high gain) | Shows practical value - e.g., "89% (3.0x)" = reviewing lowest-confidence 30% catches 89% of errors, 3x better than random sampling |

**Example Scenarios:**

- **Good AUROC (0.95), Low ECE (0.03)**: Model confidences are well-calibrated and discriminate errors effectively
- **Good AUROC (0.92), High ECE (0.18)**: Model can distinguish errors but is systematically overconfident or underconfident
- **Poor AUROC (0.62), Any ECE**: Confidence scores don't correlate with correctness — unreliable even if calibrated
- **ECARB@30 = 89% (3.0x)**: **The business metric** - If you can only manually review 30% of extracted data, sorting by confidence (lowest first) lets you catch 89% of errors with 3x better efficiency than random sampling. This answers the practical question: "How much value does confidence-guided review provide?"

**Empty Predictions:**

AUROC, ECE and Brier above are computed over the fields the extractor returned a value
for. A field it returned as empty (no value, a blank string, or an empty list) is left out
of them, which hides one important failure: a confidence scorer that gives a **missed**
field a high score. Such a field is exactly the one a reviewer most needs to see, and the
headline AUROC cannot show the problem because it never sees the field.

Test results therefore report empty predictions in two extra rows of the breakdown table,
next to the existing figures rather than folded into them, so the meaning of the existing
AUROC does not change between runs:

| Row | What it shows |
|-----|---------------|
| **Confidence: AUROC incl. Empty Values** | AUROC over every scored field with the empty predictions included. Compare it with the AUROC row: a large drop means the scorer ranks missed fields wrongly. |
| **Confidence: Empty Predictions** | How many fields came back empty, how many of those were wrong (the ground truth had a value), and the AUROC over the empty fields alone. Below 0.5 means missed fields score higher than correctly empty ones. |

A run evaluated before this measurement existed has no such rows. If some of a run's
documents were evaluated before it existed and some after, the value says how many older
sections could not be scored, because their empty fields' confidences were never kept.
The figures are stored under `confidenceMetrics.empty_values` in the test run's results.

**How Calibration Metrics Are Computed:**

1. **Document Evaluation**: For each document, the evaluation service:
   - Flattens confidence scores from extraction results (unwraps wrapper keys like `Item_N`, `Record_N`)
   - Patches Stickler's comparison results with `field_path` for matching
   - Stores `stickler_comparison_result` with confidences in `results.json`, including the
     confidence of each empty prediction under `empty_prediction_confidences`

2. **Test Aggregation**: When viewing test results, the aggregation function:
   - Loads all `stickler_comparison_result` records for the test run, and processes them in
     document-key order, so aggregating the same results again gives the same metrics. Where
     several values have the same confidence and the review budget covers only some of them,
     ECARB@30 counts that group's errors in proportion to the share of it the budget covers,
     so the figure does not depend on the order and `errors_found` can be fractional
   - Computes calibration metrics (AUROC, ECE, Brier) via `aggregate_from_comparisons` and a `BulkStructuredModelEvaluator` with the confidence metrics installed as bulk-level accumulators
   - Also runs `BulkStructuredModelEvaluator` with `ErrorCaptureAtBudgetMetric` to compute ECAB (Error Capture at Budget)
   - Aggregates path-based keys (e.g., `LineItems[0].Rate`) to pattern-based keys (`LineItems.Rate`)
   - Merges ECAB metrics into the confidence metrics structure
   - Returns `confidence_metrics` field with overall and per-field calibration data

3. **UI Display**: The test results table:
   - Displays AUROC, ECE, Brier, and ECARB@30 columns alongside accuracy metrics
   - ECARB@30 shows as "XX% (Y.Yx)" format (e.g., "89% (3.0x)")
   - Shows metrics for both leaf fields (e.g., `LineItems.Rate`) and parent fields (e.g., `LineItems`)
   - Dynamically hides columns when no confidence data is available
   - Shows "N/A" for fields lacking confidence data

**Known Limitations:**

- **Coverage**: Confidence metrics only available for fields where extraction service provided confidence scores
- **Backward Compatibility**: Test runs executed before this feature landed will not carry the `confidenceMetrics` blob, so the UI hides those columns

**Architecture:**

- **Evaluation Service**: `lib/idp_common_pkg/idp_common/evaluation/service.py`
  - Flattens confidence scores and patches field_comparisons
- **Confidence Integration**: `lib/idp_common_pkg/idp_common/evaluation/confidence_integration.py`
  - Contains `get_average_confidence_from_metrics`, the small helper used by the aggregation Lambda's confidence merging path
- **Test Aggregation**: `patterns/unified/src/test_execution_aggregation_function/index.py`
  - Computes and aggregates calibration metrics across test run via `aggregate_from_comparisons` + `BulkStructuredModelEvaluator`
- **UI Display**: `src/ui/src/components/test-studio/TestResults.tsx`
  - Renders confidence columns in field metrics table

## Architecture

### Backend Components

The UI reaches every backend operation below through the REST API, as
`POST /op/<operation>` on the API Gateway dispatcher, not through GraphQL.

#### TestSetResolver Lambda
- **Location**: `nested/api-resolvers/src/lambda/test_set_resolver/index.py`
- **Purpose**: Handles the test set management operations
- **Features**: Creates test sets, scans TestSetBucket for direct uploads, validates file matching, manages test set status

#### TestSetFileCopier Lambda
- **Location**: `src/lambda/test_set_file_copier/index.py`
- **Purpose**: Copies files from source buckets to the test set bucket
- **Features**: Pattern-based file matching, baseline validation, Input Bucket documents without a baseline added unlabeled, documents already in the set skipped, time-based file filtering, file count recount, supports both create and append modes

#### TestSetZipExtractor Lambda
- **Location**: `src/lambda/test_set_zip_extractor/index.py`
- **Purpose**: Extracts and validates uploaded zip files
- **Features**: S3 event triggered extraction, file validation, status updates, file count recount for accurate totals

#### TestRunner Lambda
- **Location**: `nested/api-resolvers/src/lambda/test_runner/index.py`
- **Purpose**: Initiates test runs and queues file processing jobs
- **Features**: Test validation, SQS message queuing, fast response optimization

#### TestFileCopier Lambda
- **Location**: `src/lambda/test_file_copier/index.py`
- **Purpose**: Handles asynchronous file copying and processing initiation
- **Features**: SQS message processing, file copying, status management

#### TestResultsResolver Lambda
- **Location**: `nested/api-resolvers/src/lambda/test_results_resolver/index.py`
- **Purpose**: Handles the test results and comparison operations, plus asynchronous cache updates
- **Features**: 
  - Result retrieval with cached metrics
  - Comparison logic and metrics aggregation
  - Dual event handling (API operations from the dispatcher, and SQS messages)
  - Asynchronous cache update processing
  - Progress-aware status updates
- **Cached metrics and the DynamoDB item limit**: a run's aggregated metrics are cached on its `testrun#` record, which DynamoDB limits to 400 KB together with the run's captured configuration. When they do not fit, the per-field and per-document parts (`fieldMetrics`, `confidenceMetrics`, `weightedOverallScores`, the split and packet metrics, classification errors and the cost breakdown) are stored gzip-compressed in a separate attribute and merged back on read, with their numbers carried as JSON floats. If even that does not fit, those parts are dropped in order, `fieldMetrics` first, until the record fits and the uncompressed detail is at most 3 MB, half of the 6 MB Lambda response limit, which holds the detail of a full ExtractBench Pro run. The cache lists what was dropped under `omittedDetail`, which `getTestRun` returns and the results page names in a notice. The headline figures (accuracy, weighted overall score, confidence and total cost) are always kept, so the run list and the comparison show them. Only parts that held data are listed as dropped. A results response is bounded as a whole as well, measured as the API sends it, under the 6 MB Lambda response limit. `getTestRun` does not return the run's captured configuration unless its `includeConfig` argument is `true`, because on a profile with one class per document it is most of the reply (about 1.85 MB on a full ExtractBench Pro run); the results page fetches it only when you export the configuration with the **Config** button, including for a run whose metrics are not aggregated yet, and shows an alert instead of the export when that fetch fails or the run has no configuration, and the SDK and CLI ask for it where they use it. When a run's detail, together with the configuration when it was asked for, would not fit, its field metrics, then its confidence calibration, then its per-document scores are left out of the response and added to `omittedDetail`, and stay in the run's record. A full ExtractBench Pro run fits whole, with or without its configuration. A comparison returns all its runs in one response, so it leaves out each run's captured configuration (it shows the differences between them separately) and applies the same bound to the runs together, taking the largest field metrics first; a comparison of two full ExtractBench Pro runs leaves out one run's field metrics. Each run's `omittedDetail` in a comparison names every part missing from it, and `comparisonOmittedDetail` names only the parts the comparison left out that the run's own `getTestRun` reply still carries; the resolver works that out by fitting the run as `getTestRun` returns it to the results page, without its captured configuration. The comparison page shows a notice listing, run by run with a link to the run's results page, the parts the comparison left out that that page shows, and separately the parts that page does not show either, because the record never stored them or they do not fit its reply. A run's field metrics that were left out read as N/A in the comparison, and when every compared run's were left out, which takes about four full ExtractBench Pro runs, the field comparison is not shown. A run over the full ExtractBench Pro set is the case this exists for.

#### TestResultCacheUpdateQueue
- **Type**: AWS SQS Queue
- **Purpose**: Decouples heavy metric calculations from synchronous API calls
- **Features**: 
  - Encrypted message storage
  - 15-minute visibility timeout for long-running calculations
  - Automatic retry handling

### API Operations
- **Contract**: `nested/api-resolvers/src/api/schema.graphql`. No GraphQL service evaluates it; it is the typed contract the UI's types and the dispatcher's argument validation are generated from (see [architecture.md](./architecture.md))
- **Operations**: `getTestSets`, `addTestSet`, `addTestSetFromUpload`, `createEmptyTestSet`, `addDocumentsToTestSet`, `addDocumentsToTestSetByKey`, `addDocumentsToTestSetFromUpload`, `removeDocumentsFromTestSet`, `deleteTestSets`, `getTestRuns`, `startTestRun`, `abortTestRuns`, `compareTestRuns`

### Frontend Components

#### TestStudioLayout
- **Location**: `src/ui/src/components/test-studio/TestStudioLayout.tsx`
- **Purpose**: Main container with two-tab navigation and global state management

#### TestSets
- **Location**: `src/ui/src/components/test-studio/TestSets.tsx`
- **Purpose**: Manage test set collections
- **Features**: Pattern-based creation, zip upload, direct upload detection, incremental document addition, time-based file filtering, dual polling (3s active, 60s discovery)

#### TestExecutions
- **Location**: `src/ui/src/components/test-studio/TestExecutions.tsx`
- **Purpose**: Unified interface combining TestRunner and TestResultsList
- **Features**: Test execution, results viewing, comparison, export, abort, delete operations

## Component Structure

```
components/
└── test-studio/
    ├── TestStudioLayout.tsx
    ├── TestSets.tsx
    ├── TestExecutions.tsx
    ├── TestRunner.tsx
    ├── TestResultsList.tsx
    ├── TestResults.tsx
    ├── TestComparison.tsx
    ├── TestRunnerStatus.tsx
    ├── DeleteTestModal.tsx
    └── index.ts
```

## Lifecycle flows: online vs offline paths

Test Studio has two subsystems: **test-set management** (creating, updating,
and validating the folder of documents you run against) and **test-run
management** (starting a run, tracking it, and aggregating its metrics).
Each has an **online** path (the user is in the UI and the UI drives every
transition through the REST API) and an **offline** path (something happens
outside the UI — a direct S3 edit, or a CLI command — and the workflow has
to catch up later).

The two paths are not equivalent. What advances *without* a user watching
is worth knowing.

### 1. Test-set management

**1a. Online — created and managed from the UI**

```mermaid
flowchart LR
    User([User in Test Studio]) --> UI[UI TestSets page]
    UI -->|"Create test set → Upload zip"| Zip["S3 ObjectCreated<br/>(.zip filter)"]
    UI -->|"Add documents → From bucket"| SQS[SQS TestSetFileCopyQueue]
    UI -->|"3s fast poll<br/>60s discovery poll<br/>Refresh button"| Resolver{{"getTestSets<br/>resolver"}}

    Zip --> ZipLambda[TestSetZipExtractor]
    SQS --> Copier[TestSetFileCopier]
    ZipLambda -->|"write files + <br/>put_item"| Both[(TestSetBucket +<br/>TrackingTable)]
    Copier -->|"copy files + <br/>update_item"| Both
    Resolver -->|"reconcile row"| Both
```

Every write into DDB happens through a Lambda that the UI triggered directly
(zip upload, add-documents), or through the `getTestSets` resolver the UI
polls. There is no gap: the row is authoritative and current the moment the
UI shows it, because the UI's own actions caused the writes.

**1b. Offline — someone edited S3 directly**

```mermaid
flowchart LR
    Actor([User or CLI]) -->|"aws s3 cp<br/>into <prefix>/input/<br/>or <prefix>/baseline/"| Bucket[(TestSetBucket)]
    Bucket -. no S3 event<br/>no schedule .-> Nothing((nothing fires))
    Bucket -. row is stale<br/>until next getTestSets .-> DDB[(TrackingTable)]

    NextCall{{Next getTestSets call<br/>UI poll / Refresh / CLI auto-detect}} --> Resolver[Reconcile<br/>_reconcile_test_set_tracking_entry]
    Resolver -->|"if signature changed:<br/>update fileCount / status /<br/>error / updatedAt"| DDB
    Resolver -->|"if new folder:<br/>put_item"| DDB
    Resolver -->|"if S3 prefix gone:<br/>delete_item"| DDB
```

Nothing fires when the S3 object appears — the bucket's only event notification
is `.zip` → `TestSetZipExtractor`, and a raw `input/` or `baseline/` write
matches nothing. The DDB row **is stale** until the next `getTestSets` call,
whoever makes it: a UI page load, the fast/discovery polls, the Refresh
button, or `idp-cli run-inference` (which invokes the resolver before every
run for auto-detect).

That resolver call is what runs the reconcile — new folder gets registered,
existing folder gets `fileCount`/`status`/`error` refreshed, and a folder
that has been deleted from S3 gets its row removed. A `contentSignature`
short-circuit means unchanged folders cost no DDB write.

A registered set whose `input/` is empty is not treated as broken: it
reconciles to COMPLETED with `fileCount` 0, which is the state a set created
empty or emptied by **Remove** is in. Its label state becomes `unlabeled`,
except that a set whose inputs were deleted by hand while its machine-draft
baselines survived keeps `draft`, so restoring the inputs cannot promote
unreviewed drafts to ground truth. Such a set keeps a
zero-byte `<prefix>/.keep` marker so the prefix stays listable and the
"folder gone" rule above does not delete its row. Deleting the whole prefix
by hand, marker included, still removes the set.

**Latency caveat.** Each Lambda container memoizes a per-prefix TTL (30 s
by default) so the UI's 3 s fast poll doesn't repeat two paginated
`list_objects_v2` calls per registered set every tick. **The TTL is
server-side and Refresh does not bypass it** — after a direct-S3 add, the
UI can show a stale `fileCount` for up to 30 s. In practice the discovery
poll and any second-tab reload land inside the window, so the delay is
usually invisible; if you're staring at the row after a manual S3 write
and want the new count immediately, wait one TTL and try again.

### 2. Test-run management

**2a. Online — started from Test Studio**

```mermaid
flowchart LR
    User([User in Test Studio]) -->|"Start Test Run"| Runner[TestRunnerFunction]
    Runner -->|"put_item testrun#<br/>Status=QUEUED"| RunDDB[(TrackingTable)]
    Runner --> WF[Document processing workflow]
    WF -->|"docs finish"| RunDDB

    Poll["UI Executions row<br/>getTestRunStatus poll<br/>every 5 s"] -->|"all docs terminal ⇒<br/>update Status=COMPLETE<br/>+ enqueue aggregation"| RunDDB
    Poll --> AggQ[SQS aggregation queue]
    AggQ --> Agg[Metrics aggregation Lambda]
    Agg -->|"write testRunResult"| RunDDB
    RunDDB -->|"next poll ⇒<br/>badge clears"| UI[UI]
```

The tab that started the run stays on Test Studio, so the 5-second
`getTestRunStatus` poll runs against the row. When the workflow finishes and
every document has terminated, that poll — **not** the workflow — transitions
`Status → COMPLETE` and enqueues aggregation. The metrics land, the next
poll reads the fresh row, the `EVALUATING` badge clears. All Test-Studio
transitions happen in real time while the user watches.

**2b. Offline — started from the CLI (`idp-cli run-inference`)**

```mermaid
flowchart LR
    CLI([idp-cli run-inference]) -->|"direct Lambda invoke"| Runner[TestRunnerFunction]
    Runner -->|"put_item testrun#<br/>Status=QUEUED"| RunDDB[(TrackingTable)]
    Runner --> WF[Document processing workflow]
    WF -->|"docs finish"| RunDDB
    CLI -. exits .-> Nothing((no poller))

    Rule["TestRunSweepRule<br/>rate(5 minutes)"] --> Sweeper[TestRunSweeperFunction]
    Sweeper -->|"runs started in the last 7 days:<br/>all docs terminal ⇒<br/>Status→COMPLETE + enqueue"| RunDDB
    Sweeper --> AggQ[SQS aggregation queue]
    AggQ --> Agg[Aggregation]
    Agg -->|"write testRunResult"| RunDDB
```

The CLI creates the run and walks away, and the workflow processes every
document. With no browser polling and no `idp-cli --wait` running, the
scheduled test run sweeper is what moves the run on: the `TestRunSweepRule`
EventBridge rule invokes `TestRunSweeperFunction` every five minutes, and it
reconciles every run that could still change, using the same derivation
(`idp_common.testrun_status`) as the `getTestRunStatus` resolver. When all of a
run's documents have terminated it sets the run's `Status`, `CompletedAt` and
file counts and enqueues aggregation, so `testRunResult` is written and the run
shows its result the next time anyone looks, with nobody having opened Test
Studio in between.

The sweep has two bounds worth knowing. It visits only runs whose
`InitialEventTime` is within the last seven days (`SWEEP_WINDOW_DAYS`), so a run
older than that which never completed, such as one that stalled before the
sweeper was deployed, is still completed by one view in Test Studio, or by
invoking the function by hand with `{"windowDays": N}`. And each pass
reconciles at most 50 runs (`MAX_RUNS_RECONCILED`), so a backlog larger than
that clears over several passes rather than in one.

### Where a run's documents appear

A run copies its inputs into the input bucket under a `{test_run_id}/` prefix, so
each one becomes a first-class document with its own status, confidence alerts and
cost — that is the point, since it makes a test run's numbers comparable to real
traffic. It also means the tracking table fills with documents nobody uploaded, so
the copier tags them (`submission-source` / `test-set-id` S3 object metadata) and
they are recorded under `ItemType = test-document` instead of `document` — a
separate `TypeDateIndex` partition, not a filter.

The consequence for day-to-day use: **test-run documents do not appear in the
Document List's default Production view.** Switch the **Production / Test Studio**
control beside the search box to see them, with a **Test Run** column linking back
to the run's results (see [web-ui.md](web-ui.md#production-vs-test-studio-documents)).
Their mutating actions are held there deliberately — reprocessing or deleting a
document a run was scored against invalidates that run's metrics and the confidence
calibration derived from them, so rerun or delete from **Test Executions** instead.
