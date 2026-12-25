---
title: "Add an Emulator Test"
description: "Decide whether a change needs an emulator test, choose its folder, write it, and prove that it can fail"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Add an Emulator Test

This guide takes you from a change to a test that covers it. If you have not run these tests
before, start with [Run your first emulator test](./tutorial-run-your-first-test.md).

## Decide whether you need one

Add an emulator test when you change how two or more functions or services work together,
and no emulator test asserts that behaviour yet. To see what exists, run
`make -f emulator-tests/Makefile emulator-test-list`.

Write a unit test instead when the behaviour is inside one function. A unit test is faster,
and it names the fault more exactly. An emulator test that repeats a unit test only adds
time to every run.

## Choose where it goes

Each folder in `emulator-tests/tests/` is a theme. The table in
[emulator-tests/CLAUDE.md](../../emulator-tests/CLAUDE.md#where-a-test-goes) says what a
test in each theme asserts. Each theme also has its own `CLAUDE.md`, which says what belongs
there and what goes elsewhere.

If a test crosses themes, put it where its last assertion is. An upload through the browser
that checks the result on the screen goes in `web_ui`. An upload that checks the result in
the output bucket goes in `processing`.

## Write the test

1. Copy the closest test in the theme, and its folder in `data/`.
2. Name both for the behaviour: `<scenario>_test.py` and `data/<scenario>/`. The two names
   must match, because the `scenario` fixture finds the data by the test file's name.
3. Write each document as a text file, `data/<scenario>/<document>.txt`. The tests make it a
   PDF.
4. Write `data/<scenario>/profile.yaml` with only the classes and settings that this test
   needs.
5. Write `data/<scenario>/answers.yaml` with the fake model's answer for each step.
6. Write the test. Install the profile, upload the document, wait for it, and compare.

This is a complete test:

```python
def test_direct_upload(scenario):
    profile = scenario.install_profile()
    key = scenario.upload("invoice", profile)

    scenario.wait(key)

    assert scenario.results(key) == [
        {"supplier": "Harbor Supplies", "invoice_number": "HS-1042", "total_due": 125.5}
    ]
```

[Scenario files](./reference.md#scenario-files) describes the three files, and
[Fixtures](./reference.md#fixtures) lists what a test can call.

### Assert the mechanism as well as the result

The right result can come from the wrong path. If the test is about a workflow state, assert
that the state ran:

```python
assert "ExtractionShardMap" in scenario.states_entered(key)
```

### Test a failure

To make a handler fail once, name the function by its template and logical ID:

```python
scenario.deployment.worker.fail_next(
    "patterns/unified/template.yaml#EvaluationFunction", "no room", "ValueError"
)
```

The third argument is the error's class name, which a workflow's `Retry` and `Catch` match.

### Keep it independent

All tests of a run share one deployed stack.

- Find a document by the key that `scenario.upload` returns, not by listing a bucket.
- If the test changes a setting of the stack, put it back, also when the test fails.
- Do not depend on another test having run first.

## Run it

1. Run only your scenario, and keep the stack for the next run:

   ```bash
   make -f emulator-tests/Makefile emulator-test ONLY=<theme>/<scenario> KEEP=1
   ```

2. If it fails, read [Diagnose a failure](./diagnose-a-failure.md).
3. When you have finished, remove the stack:

   ```bash
   make -f emulator-tests/Makefile emulator-test-stop
   ```

## Prove that it can fail

A test that has never failed proves nothing.

1. Break the application code that the test covers. For example, rename the field that one
   step writes, or remove the grant from the template.
2. Run the test. If it still passes, change the test until it fails.
3. Restore the code, and see the test pass.

If the test covers new behaviour, write it before the code. Its first run is then the
failure you need.

## Before you commit

1. Check the folder layout and the test support code:
   `make -f emulator-tests/Makefile emulator-check`.
2. Run the whole theme: `make -f emulator-tests/Makefile emulator-test ONLY=<theme>`.
3. Run `make lint` and `make test`.

## Add a theme

Use an existing theme if one fits. If none does:

1. Create `emulator-tests/tests/<theme>/` with its first test. Use one of the reserved names
   in [emulator-tests/CLAUDE.md](../../emulator-tests/CLAUDE.md#where-a-test-goes) if it
   fits.
2. Write `emulator-tests/tests/<theme>/CLAUDE.md`. Say what belongs in the theme, and what
   goes elsewhere.
3. Add the theme's row to the table in `emulator-tests/CLAUDE.md`. If the name was reserved,
   remove its reserved row.
4. Add the theme's row to
   [What the tests cover](./index.md#what-the-tests-cover).
5. Run `make -f emulator-tests/Makefile emulator-check`. It fails when the folders and the
   table in `emulator-tests/CLAUDE.md` disagree.
