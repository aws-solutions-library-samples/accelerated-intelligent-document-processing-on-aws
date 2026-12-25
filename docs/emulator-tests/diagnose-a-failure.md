---
title: "Diagnose an Emulator Test Failure"
description: "Find where an emulator test failed, and decide whether the product, the test or the emulator is wrong"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Diagnose an Emulator Test Failure

A failure has one of three causes: the product is wrong, the test is out of date, or the
emulator is at fault. This guide helps you find which one, and says what to do for each.

Fix the failure in the change you are working on, even if you did not cause it. The next
person cannot tell an old failure from a new one.

## Find where it failed

1. Open `scratch/emulator-tests/verdict.json`.
2. Find the test whose `result` is `failed`, and read its `error`. That is the assertion.
3. Read `failures` in `workflows`. It names the workflow state that failed, its input and
   its error.
4. Read `functions`. It has each handler that raised an error, with the traceback and the
   end of its log.
5. If you need the order of events, read `scratch/emulator-tests/logs/calls.log`. It lists
   every call to a function, with its start and duration. The same folder has one log for
   each function.

If `workflows` is empty, no workflow started. The fault is before it: the upload event, the
queue, or the function that starts the workflow. Look for that function in `calls.log`.

## Decide which one is wrong

Ask these questions in order:

1. **Did the stack deploy?** If every test ended with an error before it started, see
   [The stack does not deploy](#the-stack-does-not-deploy).
2. **Did the test run before your change?** Put your change aside with `git stash`, run the
   test, then run `git stash pop`. If the test fails without your change, the cause was
   there already.
3. **Did the behaviour change on purpose?** Compare the assertion with what the code should
   do now. `git log -p` on the handler or template in the traceback shows a recent change.
4. **Would AWS do the same?** If the code is right and the test is right, suspect the
   emulator. See [The emulator is at fault](#the-emulator-is-at-fault).

### The product is wrong

Fix the product, not the test. Then run the theme again.

### The test is out of date

The behaviour changed on purpose, and the test still expects the old one.

1. Change the test, its profile or its answers to match the new behaviour. Keep what the
   test is about. For example, a test of a section split into parts still needs a section
   that is split.
2. Break the code that the test covers, and see the updated test fail. Then restore the
   code.
3. Say in the commit message which behaviour changed.

### The emulator is at fault

Leave the product code alone. A workaround for the emulator does not belong in it.

1. Search the [emulator's issues](https://github.com/aws/aws-emulator/issues) for the
   service and the error.
2. Work around it in `emulator-tests/tests/harness/`. Say why in a comment.
3. Add the workaround to the run's `substitutions`, so that the verdict lists it.
   `_work_around` in `harness/templates.py` has examples.
4. Run `make -f emulator-tests/Makefile emulator-check`.

## Common failures

| What you see | Cause | What to do |
|---|---|---|
| `the scenario … has no answer for the step …` | The pipeline asked the fake model something that `answers.yaml` does not cover | Read the request in the file the message names. If the new call is intended, add an answer. If it is not, the product asks the model too often |
| `calls to hosts other than the emulator` | A handler or a client called a real endpoint | Find the client that ignores the endpoint in its environment. The tests refuse every such call, so nothing left your machine |
| `AccessDenied` in a traceback | The function's role in the template lacks a grant | Add the grant to the template. The handler runs with that role's own session |
| `… mistakes for another letter` | A document has a letter that the emulator's Textract misreads | Reword the line. See [The document](./reference.md#the-document) |
| `test_every_resource_can_be_read_back` names a type | A template has a resource type that the tests cannot read | Add a reader for the type, as `emulator-tests/tests/install/CLAUDE.md` says |
| `has the status None` | The upload did not reach the queue | Look for `QueueSender` in `calls.log` |

## The stack does not deploy

Every test then ends with the same `DeployError`. It lists each resource that failed, with
the reason.

1. If the reason names something you changed in a template, fix the template.
2. If the reason says that the emulator does not know a type or a property, the emulator is
   at fault. Follow [The emulator is at fault](#the-emulator-is-at-fault).
3. Confirm that the template is valid: `make cfn-lint`.

## The run does not start

| What you see | What to do |
|---|---|
| `Docker is required and was not found` | Install Docker, or start it |
| `docker … did not finish within … s` | Restart Docker, then run the tests again |
| `waiting for another run of the emulator tests to finish` | Another checkout on this machine is running them. Wait, or stop that run |
| `NOT RUN web_ui/…` | The message gives the reason: Node is too old, or the browser is missing. Run `emulator-setup` again for the browser |
| No module named … | Run `make -f emulator-tests/Makefile emulator-setup`. The dependencies of the packages in `lib/` have changed |
