---
title: "How the Emulator Tests Work"
description: "What is real, what is replaced and why, when the accelerator runs on AWS's emulator"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# How the Emulator Tests Work

The emulator tests run as much of the accelerator as a laptop can, and replace the rest in
the open. This page explains which parts are which, so that you can judge what a pass means.

## What is real

| Part | Where it comes from |
|---|---|
| The templates | This checkout's `template.yaml` and every stack nested in it, with the changes listed below |
| The workflow | This checkout's state machine definition, run by the emulator's Step Functions |
| The Lambda handlers | This checkout's source, with the environment variables and the role that the deployed function has |
| Events, queues, tables and buckets | The emulator's own services |
| The web UI and `idp-cli` | Built or run from this checkout |

## What happens to a document

1. The test uploads a PDF to the input bucket in the emulator.
2. The emulator's EventBridge starts the function that queues the document, and the queue
   starts the function that starts the workflow.
3. Each function in the emulator is a **forwarder**, a few lines that stand in for the
   function's image. It leaves the event in a bucket and a message in a queue.
4. The **worker**, a part of the test process on your machine, reads the message. It runs
   the real handler in a process of its own.
5. The handler calls S3, DynamoDB, Textract and the other services in the emulator, with the
   credentials of the function's own role.
6. The worker leaves the handler's answer in the bucket. The forwarder returns it, or raises
   the handler's error under its own name, so that the workflow's `Retry` and `Catch` work.
7. The workflow goes on to its next state.

## Why the emulator runs in Docker

On macOS and Windows, the emulator needs Docker. On Linux it can also
[run as a local process](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-linux.html).
These tests use Docker on every system, Linux included, because it gives:

- **One setup.** A laptop and a CI runner start the emulator in the same way.
- **One version.** The image pins the emulator's version and checks the package's checksum. A
  local install would use the version that the machine has.
- **A clean machine.** Nothing is installed on the host, the container has a memory limit, and
  removing the container removes everything in it.

## Why the functions are forwarded

The accelerator's functions are container images, and the emulator runs only functions that
are zip files. Its Python also has no compiled packages. The forwarder is the smallest
piece that fits in the gap.

The handler, its environment variables, its grants, its errors and its place in the workflow
are therefore tested. The image that carries the handler is not, and neither are the packages
in the image, its memory or its cold start. `make images-smoke` and the
[integration suite](../testing.md#5-integration-smoke-suite-ci-only) test those.

Because the handler runs from your checkout, a changed handler needs no new deployment. That
is why a second run with `KEEP=1` is fast.

## Why the model is a fake

A real model would need credentials, cost money and answer differently each time. These tests
are about how the parts connect, so the answers must not change.

The accelerator can already send a model call to a Lambda function instead of to Amazon
Bedrock, through its [Lambda hook](../lambda-hook-inference.md). The tests use that feature.
Each scenario's profile sends every model to the hook, and the function behind it reads the
scenario's `answers.yaml`. The code that builds the request and reads the reply is the
accelerator's own.

The fake finds an answer by the step and by a line of the document. It ignores the prompt, so
these tests say nothing about a prompt's quality.

## What else is replaced

The emulator refuses or mishandles a few things in the templates. The support code changes
them before the deployment, and records each change. The main ones are:

| Changed | Why |
|---|---|
| A few conditions in IAM policies are removed | The emulator has no value for their keys, and would refuse every call |
| Tables have no item expiry and no point-in-time recovery | Each adds a wait that would push the deployment past the emulator's time limit |
| The workflow waits one second before its first state | Without a wait, the emulator runs the whole workflow inside the call that starts it |
| The conditions of a very large template are resolved first | The emulator reads a limited number of nodes |
| The sample datasets and the knowledge base are off | They need downloads from outside, or a managed model |
| The web UI is one placeholder page, unless the `web_ui` tests run | Building it takes time, and no other test opens it |
| In the browser tests, the test process relays the page's calls | The emulator refuses a call that names a web page's origin |

Two rules keep the changes honest:

- **The changes are in the verdict.** `substitutions` in
  [the verdict](./reference.md#the-verdict) lists what a run changed in the templates,
  resource by resource. The stack's parameters are in `PARAMETERS`, in
  `emulator-tests/tests/harness/stack.py`.
- **A workaround stays out of the product.** It goes in `emulator-tests/tests/harness/`, with
  a comment that says which fault it is for.

## Why nothing can reach AWS

The tests run without credentials, and each client gets the emulator's address and a proxy
that refuses every other host. The proxy also records each refused call. A test fails when
there is one, even if the handler hid the error.

## Why the tests share one stack

A deployment takes longer than most tests, so a run deploys once and every test uses the same
stack. Each scenario has its own profile, and each run puts its own ID in the keys of its
documents. That keeps the tests apart, as long as a test puts back any setting it changes.

The emulator's container has a fixed name, so one run at a time uses it on a machine. A lock
makes a second run wait, whichever checkout it starts from.

## Why these tests are not a gate

The emulator is software with faults of its own, and a merge should not wait for them. The
tests therefore run on demand, `make test` leaves them out, and the GitHub job that runs them
on a pull request is advisory. The emulator's version is
pinned, so a new release of it cannot change a result by itself.
