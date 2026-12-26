---
title: "Measure, Tune, Re-measure"
description: "Scoring a configuration on your own documents, changing one setting, and telling a real difference from run-to-run variation"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Measure, Tune, Re-measure

This guide is the loop behind [Step 4 of Get Started](get-started.md#step-4-improve-it):
score a configuration on a sample of your own documents, change one thing, score it
again, and keep the change only when the difference is real. It puts in order the steps
that [Measure with ground truth](idp-fundamentals/index.md#4-measure-with-ground-truth)
describes, and links to the [Test Studio](test-studio.md) and
[IDP CLI](idp-cli.md) reference for each one.

You need a deployed stack, a few dozen documents that look like your production
traffic, and a [configuration profile](configuration-profiles.md) to tune. The
[benchmark decision table](benchmark-guidance/index.md#choosing-a-configuration) gives a
configuration to start from.

## 1. Build a test set from your own documents

Choose documents the way production will send them: the same document classes in about
the same mix, the same scan quality, and the hard cases you already know about. A set
that does not look like production gives a precise score for the wrong question.

Upload them to Test Studio and let the accelerator draft the answers, then check the
drafts worst-first and save the result as a test set. See
[Bootstrap the labels](creating-custom-test-sets.md#path-a--bootstrap-the-labels-recommended)
and [How much review is enough?](test-studio.md#how-much-review-is-enough).

Draft the labels with a stronger configuration than the one you will tune, and check
them, because a configuration scored against labels it drafted itself reports
near-perfect accuracy whatever it does. Test Studio refuses that run. See
[Why there are no shortcuts](creating-custom-test-sets.md#why-there-are-no-shortcuts).

How many documents you need depends on the fields you care about, not on the overall
score: a field that appears once per document gets one observation per document.
[How much data](creating-custom-test-sets.md#how-much-data) shows how the 95% margin on
a field's accuracy narrows as the set grows.

## 2. Pin what you measure

Two runs are comparable only when each names the labels and the configuration it was
scored with.

- **The test set version.** Click **Publish version** on the test set, then pick that
  version under **Test set version** on the run form, or pass `--test-set-version` to
  `idp-cli process --test-set`. A run left on **Current labels**, or started from the
  CLI without `--test-set-version`, scores the set as it stands, including corrections
  still in progress. A version marked *No stored labels* is scored against the current
  labels too; the CLI warns when you pin one. See
  [Publishing a version](test-studio.md#publishing-a-version) and
  [Run pinning](test-studio.md#run-pinning).
- **The configuration revision.** Every save of a profile cuts a revision. Pick it
  under **Configuration revision** on the run form, or pass `--config-revision` with
  `--config-profile` to `idp-cli process`. See
  [Configuration Profiles and Revisions](test-studio.md#configuration-profiles-and-revisions).

## 3. Run a baseline

Run the test set under the profile and revision you start from, from
[Test Studio](test-studio.md#running-tests) or from the CLI:

```bash
idp-cli process --stack-name <stack-name> --test-set <test-set-id> \
    --test-set-version <version> --config-profile <profile> \
    --config-revision <revision> --context "baseline"
idp-cli test-result --stack-name <stack-name> --test-run-id <test-run-id> --wait
```

Run the baseline at least twice. Model output varies slightly from run to run, so the
same configuration on the same documents does not score the same twice, and the second
run is how you measure how much. The [benchmarks](benchmark-guidance/index.md#benchmark-process)
run each configuration three times for this reason.

## 4. Read the result

Start with the run's **Weighted Overall Score**, then the per-field table
([Field-Level Metrics](test-studio.md#field-level-metrics)). Each field shows its
accuracy, how many observations produced it, and a **95% margin**. A field whose
margin is wide has too few observations to judge; Test Studio shows a field whose
margin exceeds 10 points in a subdued colour.

The document's Evaluation Report labels each score with a band. The bands are a
display convention for reading a report at a glance, not targets, and the right
threshold for your use depends on what an error costs you:

| Band | Accuracy, precision, recall, F1 and weighted score | False alarm and false discovery rate |
|---|---|---|
| 🟢 Excellent | 0.9 or more | 0.1 or less |
| 🟡 Good | 0.7 to under 0.9 | over 0.1, up to 0.3 |
| 🟠 Fair | 0.5 to under 0.7 | over 0.3, up to 0.5 |
| 🔴 Poor | under 0.5 | over 0.5 |

Before you change the configuration, open the documents with the lowest scores and
check each reported error against the page. A wrong label counts as an extraction
error, and in our experience annotation errors are more than half of what Test Studio
reports ([Drivers of extraction accuracy](benchmark-guidance/extraction.md#drivers-of-extraction-accuracy)).
Fix the label when the extraction was right. Then look for the earliest step that is
wrong: a section given the wrong document class is extracted against the wrong schema,
so its low extraction score is a symptom
([Diagnosing a low-scoring document](test-studio.md#results-analysis)).

## 5. Change one setting and re-run

Change one thing: a field description, the model, or one setting. Save it to the same
profile, which cuts a new revision, and run the same test set version under that
revision, as many times as you ran the baseline. Changing two things at once tells you
what the pair did, not which of them did it. To try changes without doing it by hand,
the [Auto Optimizer](extensions/auto-optimizer.md) runs this loop within a cost budget
you set. It maximises the mean Weighted Overall Score Test Studio gives the test set
you select, scored with the evaluation methods, thresholds and weights you configured,
which it cannot change
([what it optimizes](extensions/auto-optimizer.md#what-it-optimizes-and-checking-the-result)).
It chooses its recommendation on that same set, with no held-out split, so the gain it
reports is measured on the documents it tuned on and overstates what new documents will
show. Check what it recommends on a held-out test set version it did not tune on, the
same way as any other change.

## 6. Decide whether a difference is real

Select the runs in the Test Studio run list and choose **Test Comparison**, or run
`idp-cli test-compare` ([test-compare](idp-cli.md#test-compare)), which also lists the
configuration settings that differ between the runs. First confirm that both runs name
the same test set version: a difference between runs scored against different versions
may come from the labels rather than the configuration
([comparing two revisions of one profile](configuration-profiles.md#test-studio-comparing-two-revisions-of-one-profile)).

Then ask two questions.

**Is it larger than the variation between runs?** Take the mean score of each
configuration's runs and its standard error (the standard deviation of the run scores
divided by the square root of the number of runs). Combine the two standard errors as
the square root of the sum of their squares. Treat the difference as real only when it
is more than twice that combined standard error. This is the rule the
[benchmarks](benchmark-guidance/index.md#benchmark-process) use. With a single run of
each configuration you cannot apply it, which is why step 3 runs the baseline more than
once.

**Would it hold on other documents?** The 95% margin on each field is a
[Wilson score interval](test-studio.md#why-the-margin-matters): how far that field's
accuracy could move on a different sample of the same size. When two runs' intervals
for a field do not overlap, the difference is larger than that sampling uncertainty.
When they overlap, the runs do not show a difference for that field: the change may
make little or no difference, or the test set may be too small to resolve one, and only
a larger test set tells the two apart. Repeating runs does not help, because it reruns
the same documents. The
margin does not cover wrong labels, documents unlike production, or rows that repeat
within one document, which make it read tighter than it should
([What the margin does not cover](test-studio.md#why-the-margin-matters)).

A change that passes both is real on this test set. Keep it when the gain is worth what
it costs; [Marginal Cost of Error](benchmark-guidance/marginal-cost-of-error.md#calculating-it-on-your-documents)
puts the two in one number.

## 7. Promote the winning revision

The revision you saved last is the profile's current revision, which new documents run
under. If an earlier revision won, open **Configuration revisions** on the profile and
**Restore** it, which saves it as a new current revision; label it, for example
`known good`, so later saves never prune it from the history
([Viewing history](configuration-profiles.md#viewing-history)). If you tuned in a
separate profile, upload the winning configuration to the profile production uses:
download it with `idp-cli config-download --config-revision`, then upload it with
`idp-cli config-upload` ([Revisions from the CLI and SDK](configuration-profiles.md#revisions-from-the-cli-and-sdk)).

Keep the test set. Run it again whenever you change the configuration or upgrade the
stack, and a regression shows in the scores before it shows in your data.

## How benchmark accuracy relates to Test Studio accuracy

The [benchmarks](benchmark-guidance/index.md) are Test Studio runs on public datasets,
scored by the same [Stickler](https://github.com/awslabs/stickler) evaluation, so their
numbers and yours are computed the same way. They differ in what they summarise:

- **Weighted accuracy** on a benchmark page is the run's **Weighted Overall Score** in
  Test Studio: each document's field-weighted score against ground truth, averaged over
  the documents. A benchmark reports the mean over three runs with two standard
  errors, where one Test Studio run is one of those runs.
- **Accuracy** in Test Studio's breakdown and field table is
  `(TP + TN) / (TP + FP + TN + FN)`, which counts a field correctly left empty as a
  correct answer. It is a different measure from weighted accuracy and can read
  higher, so compare like with like.
- A benchmark page states how many failed documents it left out of its scores. Check
  how many documents of your own run failed before you compare it with anything.
- A benchmark result holds for its dataset, release and models. It tells you where to
  start, not what your documents will score; only your own test set answers that
  ([Limits](benchmark-guidance/index.md#limits)).

The other benchmark metrics, such as sections exactly right and ECARB, are defined in
the benchmark [Terms](benchmark-guidance/index.md#terms), each with a link to the Stickler
definition behind it.
