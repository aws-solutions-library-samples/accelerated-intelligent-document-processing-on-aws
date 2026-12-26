---
title: "Auto Optimizer (Beta)"
description: "Agentic optimization of a document processing configuration"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Auto Optimizer (Beta)

The **Auto Optimizer** is a fully autonomous AI agentic system that optimizes your document processing configuration — no manual prompt engineering or technical expertise required. It performs the same work a human expert would do manually over days or weeks, but fully autonomously in just a few hours.

## Demo Video

#### Non Technical

**Duration**: ~1.5 minutes

https://github.com/user-attachments/assets/57f70099-0909-4d13-ba8e-7f365b63eaa8


#### Technical

**Duration**: ~3.5 minutes

https://github.com/user-attachments/assets/981ae354-bb5d-4613-bf01-ac17675be25b



## What it does

![IDP Auto Optimizer Overview Diagram](../../images/IDPAutoOptimizer-Diagram.png)


You provide:
- A labeled dataset (as few as 5 documents)
- A cost-per-page budget reflecting your business requirements

The Auto Optimizer handles the rest. It iteratively runs experiments to refine:
- Extraction and classification prompts
- Model selection
- Processing pipeline configurations
- Formatting instructions

The agent is equipped with curated, expert-authored domain knowledge about the IDP system, enabling informed optimization decisions rather than blind trial-and-error.

## How it works

1. **Dataset exploration** — The agent examines both ground truth labels and document images using a multimodal model to understand your document types.
2. **Baseline creation** — It determines the document classes present and creates an initial IDP configuration.
3. **Iterative optimization** — The agent inferences the test set, downloads results, identifies poorly performing classes and documents, performs prompt engineering and pipeline reconfigurations, and evaluates again.
4. **Convergence** — After multiple iterations, it recommends the best configuration found within your cost budget.

Throughout the process, the agent produces:
- A **live stream** of its reasoning and actions, visible in the UI in real time
- A succinct **markdown optimization log**
- A structured **final report** showing all experiments tried and which configuration it recommends

## What it optimizes, and checking the result

The Auto Optimizer is a closed-source extension, so its code is not part of this
repository. What follows describes the shipped extension's implementation (version
0.2.x).

**The objective is the host's own Test Studio score.** For each candidate
configuration the optimizer runs the test set you selected and takes the mean of Test
Studio's per-document **Weighted Overall Score** (`weightedOverallScores`) across that
set's files, subject to the cost-per-page ceiling you set. Those scores come from the
accelerator's own evaluator, which compares each field with the evaluation method
configured for it in `x-aws-idp-evaluation-method` (`EXACT`, `NUMERIC_EXACT`, `FUZZY`,
`SEMANTIC` or `LLM`), using that field's threshold and weight
([Evaluation Methods](../evaluation.md#evaluation-methods),
[Field Weighting](../evaluation.md#field-weighting-for-business-criticality)). The
optimizer cannot change those settings: its configuration editing refuses the
evaluation keys, so it cannot raise its score by loosening how it is scored. Exact
matching therefore applies only to the fields you configured as `EXACT`.

**It has no scorer of its own.** Empty values and partial matches are handled the way
the host evaluator handles them. Partial credit is whatever the `FUZZY`, `SEMANTIC` and
`LLM` methods give at the configured thresholds. For a field that is empty in most
documents, the optimizer reports accuracy, which counts a field that is empty in both
the ground truth and the extraction as correct, rather than F1.

**It selects on the same documents it scores.** There is no train/test split: the
optimizer evaluates every candidate on the test set you pick and recommends the one that
scored best there. A configuration chosen that way usually scores better on that set
than it will on new documents, because part of its lead over the other candidates is
fitted to those particular files, so its reported gain overstates what you will see in
production. Confirm the recommendation yourself on documents it never saw before you
promote it:

1. Keep a **held-out test set** in Test Studio: documents of the same kinds that are
   not in the set you give the optimizer. Publish a version of it.
2. Run that test set version under your current configuration revision and under the
   recommended one, each more than once, from Test Studio or with
   `idp-cli process --test-set <id> --test-set-version <n>`.
3. Compare the runs as [Measure, Tune, Re-measure](../measure-tune-remeasure.md#6-decide-whether-a-difference-is-real)
   describes. Compare the two configurations with each other on the held-out set rather
   than with the score the optimizer reported, which was measured on the set it tuned
   on.

## Scientific validation

The research behind the Auto Optimizer is described in [this paper submitted to the 2026 Conference on Empirical Methods in Natural Language Processing (EMNLP)](https://arxiv.org/abs/2607.26075). It is background on the research method, which may differ from the shipped extension described above: in the paper's IDP experiments the score is field-level extraction accuracy with strict exact match, and the agent optimizes on one set while a separate test set it never sees is kept for the final evaluation. In those controlled experiments it surpassed human expert accuracy on multiple real-world document datasets, and on those datasets its improvements carried over to the held-out documents. The shipped extension keeps no such held-out set, and your documents are not the paper's datasets, so confirm the result on a held-out test set of your own, as [What it optimizes, and checking the result](#what-it-optimizes-and-checking-the-result) describes.

## Availability

The Auto Optimizer is a paid extension to the IDP Accelerator, available as a subscription on [AWS Marketplace](https://aws.amazon.com/marketplace/pp/prodview-44jb64lvdxr3y). It is in **beta**: subscribing means accepting the beta licence terms shown on the listing, and it is labelled **Auto Optimizer (Beta)** in the IDP web UI until it reaches general availability.

It is published for **us-east-1**, **us-west-2** and **eu-central-1** only — a smaller set than the Regions the accelerator itself is published to, which also include **ca-central-1**. Your IDP Accelerator stack has to run in one of the three; an extension page in any other Region, Canada included, says so instead of offering an install.

Once installed, it appears under **Extensions** in the IDP web UI navigation.

## Starting an optimization run

From the Auto Optimizer page in the UI:

1. **Test set** — Select a labeled dataset you've uploaded to the IDP accelerator
2. **Max cost per page** — The cost-per-page budget your business can afford (e.g., $0.03/page)
3. **Max optimization cost** — A cap on total spend for this optimization run
4. **Max iterations** — Number of experiment iterations the agent should complete
5. **Starting config** (optional) — An existing configuration to start from, or leave empty to start from scratch
6. **Guidance** (optional) — Free-text instructions to steer the agent

Once started, the agent streams its progress live to the UI. You are free to log out — the agent continues running autonomously.

## Getting access

1. **Deploy the IDP Accelerator** if you haven't already — the extension installs into a host stack you run, so it has nothing to attach to on its own. See [Quick Start](../quick-start.md).
2. **Subscribe on [AWS Marketplace](https://aws.amazon.com/marketplace/pp/prodview-44jb64lvdxr3y)**, where you accept pricing, the beta licence terms, and the AWS Customer Agreement. Subscribe with the same AWS account your IDP Accelerator stack runs in — a subscription held by another account in your organization isn't visible to a member account's stack.
3. **Install it from the IDP web UI.** Sign in as an `Admin`, open **Auto Optimizer (Beta)** under **Extensions**, and choose **Install**, which opens a dialog offering the pre-filled stack in the CloudFormation console and the `idp-feature-cli deploy` command (on a Terraform deployment, its Terraform configuration and command); see [Installing, updating and uninstalling from the Extensions page](../feature-platform.md#installing-updating-and-uninstalling-from-the-extensions-page). Full walkthrough: [After Subscribing on AWS Marketplace](../marketplace-subscription-next-steps.md).



https://github.com/user-attachments/assets/5a3345ce-f52f-44de-993d-a3b1efae0aad



Manage or cancel the subscription any time from the [AWS Marketplace subscriptions console](https://console.aws.amazon.com/marketplace/home#/subscriptions). Cancelling does not delete the extension's CloudFormation stack — delete that separately if you want its resources removed.

For questions about the beta, reach out to your AWS account team.
