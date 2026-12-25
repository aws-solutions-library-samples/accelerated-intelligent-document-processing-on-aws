# Emulator tests

These tests deploy this checkout's templates to AWS's emulator in Docker, run its Lambda
handlers, and check what comes out. They need no AWS account and no credentials. A scripted
fake answers every model call.

This file has the rules for a coding agent. The detail is in
[docs/emulator-tests/](../docs/emulator-tests/index.md).

## Verify a structural change

Run these tests after you change an event, a queue, a workflow state, a connection in a
template, or a value that one step writes and another reads. They do not replace `make test`,
`make lint` or a real deployment.

```bash
make -f emulator-tests/Makefile emulator-setup                 # once
make -f emulator-tests/Makefile emulator-test ONLY=processing  # one theme
make -f emulator-tests/Makefile emulator-test                  # everything
```

1. Pick the theme that covers the change, or leave out `ONLY` to run everything.
2. If a test fails, read `scratch/emulator-tests/verdict.json`. It names the workflow state,
   its input and the handler's traceback.
3. Fix the failure in the change you are making, even if you did not cause it. If the product
   is wrong, fix the product. If the behaviour changed on purpose, update the test.
   [Diagnose a failure](../docs/emulator-tests/diagnose-a-failure.md) says how to tell.
4. If the changed behaviour has no test, add one.
   [Add a test](../docs/emulator-tests/add-a-test.md) has the steps.

One emulator runs at a time on a machine. A second run, from any worktree, waits for the
first.

## Where a test goes

Each folder in `tests/` is a theme: one area of the application, named for the outcome its
tests assert. Each has its own `CLAUDE.md` that says what belongs in it.

| Theme | A test belongs here when it asserts |
|---|---|
| [`install`](tests/install/CLAUDE.md) | What the stack holds after a deployment: resources, outputs, the default configuration |
| [`ingest`](tests/ingest/CLAUDE.md) | What happens between an upload and the start of its workflow: events, queues, the workflow limit |
| [`processing`](tests/processing/CLAUDE.md) | What the document workflow does: OCR to summarization, shards, retries, failures |
| [`access`](tests/access/CLAUDE.md) | Who gets in: sign-in, sessions, the REST API's answers to them |
| [`cli`](tests/cli/CLAUDE.md) | What an `idp-cli` command does to a running stack |
| [`web_ui`](tests/web_ui/CLAUDE.md) | What a user sees and does in the browser |

These names are reserved for areas that have no test yet. Create the folder with its first
test, and move its row to the table above.

| Reserved theme | For |
|---|---|
| `agents` | What passes between the application and an agent: a call, its reply, and a workflow step that waits for a result |
| `configuration` | Profiles, revisions and activation |
| `review` | Review holds, review queues, and what runs again after a review |
| `evaluation` | Baselines, test sets, Test Studio runs and reporting data |
| `discovery` | Finding document classes from sample documents |
| `workflows` | Case workflows, their triggers and their decisions |

A test that crosses themes goes where its last assertion is. An upload through the browser
that checks the result on the screen is `web_ui`. An upload that checks the result in the
output bucket is `processing`.

## Rules for a test

- Name the test and its data folder for the behaviour: `<scenario>_test.py` and
  `data/<scenario>/`. The names must match, because the `scenario` fixture finds the data by
  the file's name.
- Assert the mechanism as well as the result, for example the workflow state that ran.
- Keep each test independent. All tests share one deployed stack, so put back any setting you
  change.
- Break the application code that the test covers, and see the test fail. Then restore the
  code. A test that has never failed proves nothing.
- If the emulator itself is wrong, leave the product code alone. Work around it in
  `tests/harness/`, say why in a comment, and add the change to `substitutions`, so that the
  verdict lists it.
- After a change to `tests/harness/` or to the folders, run
  `make -f emulator-tests/Makefile emulator-check`.
