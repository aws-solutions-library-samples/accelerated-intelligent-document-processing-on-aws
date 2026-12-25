---
title: "Emulator Tests Reference"
description: "The commands, options, scenario files, fixtures and output files of the emulator tests"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Emulator Tests Reference

## Requirements

| Needed | For |
|---|---|
| Docker, with 6 GB of memory for the container | Every test, [on Linux too](./how-it-works.md#why-the-emulator-runs-in-docker) |
| `uv` | `emulator-setup`, which installs Python 3.12 with it |
| Node.js 26, on the path or installed with nvm | The `web_ui` theme, which builds the web UI |
| `make` and a POSIX shell. On Windows, use WSL | Every command |

The tests use no AWS credentials. The Makefile removes them from the environment.

## Commands

Run them from the root of the checkout, as `make -f emulator-tests/Makefile <target>`.

| Target | What it does |
|---|---|
| `emulator-setup` | Creates the Python environment and installs the browser, both inside `emulator-tests/`. Run it once, and again when the dependencies in `lib/` change |
| `emulator-test` | Deploys the checkout to the emulator and runs the tests |
| `emulator-test-list` | Lists the themes and their scenarios. Needs no Docker |
| `emulator-test-stop` | Removes the emulator that `KEEP=1` left running |
| `emulator-check` | Checks the test support code and the folder layout. Needs no Docker |

`emulator-test` takes two options:

| Option | Effect |
|---|---|
| `ONLY=<name>` | Runs one theme (`ONLY=processing`), one scenario (`ONLY=direct_upload`), or both named (`ONLY=processing/direct_upload`) |
| `KEEP=1` | Leaves the emulator and its stack running, and uses the ones an earlier run left. The stack is deployed again when a template or a file it uploads has changed. Handler code always comes from the checkout |

One run at a time uses the emulator on a machine. A second run, from any checkout, waits for
the first.

## Folders

| Path | What it holds |
|---|---|
| `emulator-tests/Makefile` | The commands |
| `emulator-tests/CLAUDE.md` | The rules for a coding agent, and what each theme is for |
| `emulator-tests/tests/<theme>/` | The tests of one area, its data and its own `CLAUDE.md` |
| `emulator-tests/tests/harness/` | The support code: the emulator, the deployment, the fake model and the verdict |
| `emulator-tests/checks/` | The tests of the support code and of the folder layout |

## Scenario files

A scenario is `<theme>/<scenario>_test.py`, with its data in `<theme>/data/<scenario>/`. The
data folder can have the files below. A test that uploads no document needs none of them.

### The document

`<document>.txt` holds the text of a document. `scenario.upload("<document>")` makes it a PDF
and uploads it.

- A line of `---` starts a new page.
- The letters `C`, `G`, `Q` and `ff` are refused, because the emulator's Textract mistakes
  them for others.

### The profile

`profile.yaml` is a [configuration profile](../configuration.md). Write only the classes and
settings that the test needs. The defaults fill in the rest.

`install_profile` sends every model in it to the fake. If the profile names no Textract
features, it sets `TABLES` and `LAYOUT`.

With one class and one page, the pipeline does not ask the model for the class. Add a second
class to get that call.

### The answers

`answers.yaml` holds the fake model's answers, by processing step:

```yaml
Extraction:                      # the step, as the pipeline names it
  - document: Harbor Supplies    # text that is in the request
    answer: {supplier: Harbor Supplies, total_due: 125.5}
```

| Key | Meaning |
|---|---|
| The step | The request's `context`, such as `Classification`, `Extraction`, `Assessment` or `Summarization` |
| `document` | Text to find in the request. Use a line of the document, so that a changed prompt does not change the match. Leave it out to match every request of the step |
| `answer` | What the model returns: text, or a mapping that becomes JSON |

The first entry that matches answers the request, so put the most specific one first. If
none matches, the test fails and names the step and the file that holds the request.

## Fixtures

### `scenario`

The test's own profile, documents and results.

| Call | Returns |
|---|---|
| `install_profile(settings=None)` | Saves `profile.yaml` to the stack, and returns its name. `settings` adds values known only when the test runs, by dotted path |
| `upload(document, profile=None)` | Uploads `<document>.txt` as a PDF, and returns its key in the input bucket |
| `upload_bytes(name, body, profile=None)` | Uploads a file as it is, and returns its key |
| `wait(key, *statuses)` | Waits until the document has one of the statuses, `COMPLETED` when none is given. Returns its row in the tracking table |
| `tracking_row(key)` | The document's row now |
| `results(key)` | The extracted values of each section, in section order |
| `states_entered(key)` | The workflow states the document reached, in order |
| `history(key)` | Every event of the document's workflow |
| `executions(key="")` | The workflows started for the document, or for any document of the scenario |
| `model.steps()` | The step of each call to the fake model, in order |
| `model.requests` | The requests themselves |
| `deployment` | The `deployment` fixture |

### `deployment`

The stack that all tests of a run share.

| Call | Returns |
|---|---|
| `client(service)` | A boto3 client for the emulator |
| `table(output)` | The DynamoDB table that a stack output names |
| `outputs` | The root stack's outputs, by name |
| `worker.fail_next(member, message, error="RuntimeError")` | Makes the next call to a function fail. `member` is the template and logical ID, such as `patterns/unified/template.yaml#EvaluationFunction` |
| `worker.reconfigured(member)` | Reads a function's environment variables again, after the test changed them |
| `worker.wait_until_idle()` | Waits until no function is running |

Every test also fails when anything it ran called a host other than the emulator.

## Output

A run writes these files in the checkout. Git ignores them.

| Path | What it holds |
|---|---|
| `scratch/emulator-tests/verdict.json` | The result of each test, and the evidence for each failure |
| `scratch/emulator-tests/logs/` | One log for each function, and `calls.log`, which lists every call in order |
| `test-reports/emulator-tests.xml` | The results as JUnit XML, for a CI system. A test that was not run is reported as skipped |

### The verdict

| Field | Meaning |
|---|---|
| `result` | `passed` or `failed`, for the run |
| `emulator` | The emulator's version |
| `seconds` | How long the run took |
| `tests` | One entry for each test, as below |
| `substitutions` | Everything the run changed or replaced in the templates |

Each entry in `tests`:

| Field | Meaning |
|---|---|
| `theme`, `scenario`, `test` | Which test it is |
| `result` | `passed`, `failed` or `not run` |
| `reason` | Why a test was not run |
| `phase` | Where it failed: `setup`, `call` or `teardown` |
| `error` | The assertion or the exception |
| `workflows` | For a failure: each workflow of the scenario, its status, the `states` it entered, and its `failures` |
| `functions` | For a failure: each function that raised, with its event, traceback and the end of its log |

## The emulator's version

`EMULATOR_VERSION` in `emulator-tests/tests/harness/emulator.py` pins the version, with a
checksum for each processor type. To raise it:

1. Change the version and both checksums.
2. Run every test.
3. Remove each workaround in `harness/templates.py` that the new version no longer needs.
