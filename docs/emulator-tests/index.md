---
title: "Emulator Tests"
description: "End-to-end tests that run this repository's templates and Lambda handlers on AWS's emulator in Docker, with no AWS account"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Emulator Tests

The emulator tests check that the parts of the accelerator work together, on your own
machine, with no AWS account and no credentials. They deploy this checkout's templates to
[AWS's emulator](https://github.com/aws/aws-emulator) in Docker, put documents through the
real workflow and the real Lambda handlers, and check what comes out. A scripted fake
answers every model call, so the same code gives the same result.

The tests are in the folder `emulator-tests/`. `make test` does not run them.

## Find the page you need

| You want to | Read |
|---|---|
| Try the tests for the first time | [Run your first emulator test](./tutorial-run-your-first-test.md) |
| Cover a change with a test | [Add an emulator test](./add-a-test.md) |
| Understand why a test failed | [Diagnose a failure](./diagnose-a-failure.md) |
| Look up a command, a file format or a fixture | [Reference](./reference.md) |
| Know what is real and what is replaced | [How the emulator tests work](./how-it-works.md) |

A coding agent starts at
[emulator-tests/CLAUDE.md](../../emulator-tests/CLAUDE.md), which has the short rules and
links back to these pages.

## When to run them

Run them after a **structural change**: a change to how two or more parts work together.
Unit tests check each part alone, so they can all pass while the connection is broken.

| Changed | Example |
|---|---|
| An event or its rule | The rule that starts processing when a file is uploaded |
| A queue or its handler | The limit on workflows that run at once |
| A workflow state | A new step, a branch, a retry or a caught error |
| A connection in a template | An environment variable, an IAM grant or an output that another stack reads |
| A value that one step writes and another reads | A field of the document, or a key in a bucket |

You do not need them for a change inside one function that its unit tests cover, or for
text, styling and documentation.

They do not replace the other tests. Run `make test` and `make lint` as well, and see
[Testing](../testing.md) for every tier.

## What the tests cover

Each folder in `emulator-tests/tests/` is a **theme**: one area of the application. Each
test file in it is a **scenario**.

| Theme | Its tests check |
|---|---|
| `install` | The resources, outputs and default configuration that a deployment leaves |
| `ingest` | What happens between an upload and the start of its workflow |
| `processing` | The document workflow, from OCR to summarization and evaluation |
| `access` | Sign-in, and what the REST API answers with and without a session |
| `cli` | An `idp-cli` command against a running stack |
| `web_ui` | Sign-in, upload and results in a browser |

To list the scenarios, run `make -f emulator-tests/Makefile emulator-test-list`.

## What a pass does not prove

The emulator does not run container-image functions, and it is not AWS. A pass leaves these
things unproved:

| Not proved | What covers it |
|---|---|
| A function's image, the packages in it, and its delivery to the stack | `make images-smoke`, and the [integration suite](../testing.md#5-integration-smoke-suite-ci-only) |
| Permissions in AWS. The emulator checks each role's grants, but the tests remove a few conditions that it cannot evaluate | The integration suite |
| A function's memory, timeout and cold start | The integration suite |
| The quality of a model's answers, and the text of a prompt | [Benchmarks](../testing.md#7-benchmarks) |
| Textract on scans and dense pages | Benchmarks, and the integration suite |
| Blueprint mode, the document knowledge base and the sample datasets | The integration suite |
| The decision engine of case workflows, which is Java | `make dmn-engine-test` |
| Chat replies, which stream from a function URL | The [UX review](../testing.md#the-ux-review-and-recording-it) |
| The buckets' cross-origin rules, and the limits in the signed upload form | The UX review |
| An upgrade from an earlier release | The [upgrade tests](../testing.md#6-live-stack-tiers-manual-plus-the-weekly-probe-schedule) |

Every run also lists what it changed in the templates. See
[the verdict](./reference.md#the-verdict).
