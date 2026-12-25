---
title: "Run Your First Emulator Test"
description: "A guided first run: process a document on the emulator, break the code, see the test fail, and read why"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Run Your First Emulator Test

In this tutorial you process a document through the whole accelerator on your own machine.
Then you break one line of a Lambda handler, see the test fail, and find the broken line
from the test's report. You do not need an AWS account.

## Before you start

You need:

- A checkout of this repository. Run every command from its root.
- [Docker](https://docs.docker.com/get-started/get-docker/), running, with at least 6 GB of
  memory.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python for
  you.

On Windows, use WSL.

## Step 1: Install the test environment

1. Run this command once:

   ```bash
   make -f emulator-tests/Makefile emulator-setup
   ```

It creates a Python environment and installs a browser. Both go inside `emulator-tests/`,
and Git ignores them.

## Step 2: Process a document

1. Run one scenario, and keep its stack for the next steps:

   ```bash
   make -f emulator-tests/Makefile emulator-test ONLY=processing/direct_upload KEEP=1
   ```

The first run builds the emulator's Docker image, so it takes a few minutes longer than
later runs. The run ends with lines like these:

```text
emulator-tests/tests/processing/direct_upload_test.py .                  [100%]
Verdict: /path/to/checkout/scratch/emulator-tests/verdict.json
=================== 1 passed, 1 warning in 129.58s (0:02:09) ===================
```

The test deployed the accelerator to the emulator and uploaded an invoice. The upload
started the document workflow, and the workflow wrote its results. The test then compared
the results with what the invoice says.

## Step 3: Look at the scenario

A scenario is one Python file and a folder of data. Open these files:

| File | What it holds |
|---|---|
| `emulator-tests/tests/processing/direct_upload_test.py` | The test: upload, wait, compare |
| `emulator-tests/tests/processing/data/direct_upload/invoice.txt` | The document. The tests turn it into a PDF |
| `emulator-tests/tests/processing/data/direct_upload/profile.yaml` | The configuration: which document classes exist, and their fields |
| `emulator-tests/tests/processing/data/direct_upload/answers.yaml` | What the fake model answers at each step |

The test asks for the total of 125.5. That value is in `invoice.txt`, and the fake model
returns it at the `Extraction` step. The code between the two is the accelerator's own.

## Step 4: Break the code

The workflow gives the extraction function the number of the section to extract, in a field
named `section_id`. In this step you make the function read a field with another name.

1. Open `patterns/unified/src/extraction_function/index.py`.
2. Find this line:

   ```python
   section_id = event.get("section_id")
   ```

3. Change it to:

   ```python
   section_id = event.get("section_number")
   ```

4. Run the scenario again:

   ```bash
   make -f emulator-tests/Makefile emulator-test ONLY=processing/direct_upload KEEP=1
   ```

This run is shorter, because it uses the stack you kept. The tests always run handler
code from your checkout, so a change to it needs no new deployment.

The test fails:

```text
AssertionError: direct_upload/5bf404e2/invoice.pdf has the status FAILED, not COMPLETED
```

## Step 5: Read why

The assertion says that the document failed. It does not say where. The verdict does.

1. Open `scratch/emulator-tests/verdict.json`.
2. Find `failures`, in `workflows`. Its first entry names the workflow state that failed, and
   the input the state had:

   ```json
   {
     "state": "ExtractionStep",
     "input": "{ ... \"section_id\":\"1\", ... }",
     "error": "ValueError",
     "cause": "{\"errorMessage\": \"No section_id found in event\", ... }"
   }
   ```

3. Find `functions`. It has the same error with the handler's traceback, which ends at the
   line that raised it.

Together they show the fault: the workflow sent `section_id`, and the function did not read
it.

## Step 6: Restore the code

1. Change the line back:

   ```python
   section_id = event.get("section_id")
   ```

2. Run the scenario again, and see it pass:

   ```bash
   make -f emulator-tests/Makefile emulator-test ONLY=processing/direct_upload KEEP=1
   ```

3. Remove the stack you kept:

   ```bash
   make -f emulator-tests/Makefile emulator-test-stop
   ```

## What to do next

- To run everything, leave out `ONLY`:
  `make -f emulator-tests/Makefile emulator-test`.
- To cover your own change, read [Add an emulator test](./add-a-test.md).
- To see what the emulator replaces, read [How the emulator tests work](./how-it-works.md).
