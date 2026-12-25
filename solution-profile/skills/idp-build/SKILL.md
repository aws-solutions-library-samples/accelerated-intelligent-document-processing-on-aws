---
name: idp-build
description: Build a GenAI IDP Accelerator delivery as configuration as code, using its solution profile and the starter repository beside this file. Use once the accelerator is chosen, to set up a customer configuration repository from a preset, change classes, schemas and prompts, validate offline, deploy or update a stack, process samples and run an evaluation, with every live step approved by a person first.
---

# Build an IDP delivery as configuration as code

This skill turns the accelerator's solution profile into working configuration. The
profile files sit two directories above this file, beside `solution-profile.yaml`.
Read the profile of the release you deploy, not a newer or older one: the starter
validates against the checkout you point it at, so pin both to the same release tag.

## What needs a person's approval

Nothing in this skill reaches AWS until a person approves that exact step. Ask first,
show the command, and wait, for the commands `deployment.yaml` lists under
`live_commands` (a command it lists in neither `live_commands` nor `offline_commands`
counts as live), and in particular for:

- every stack **deploy**, **update** and **delete**;
- every **configuration upload** to a deployed stack;
- every **processing call**: processing samples, running a test set, a load test.

Offline work needs no approval: copying a preset, editing configuration, `make check`.
The starter enforces the same rule. Each live target prints its command and stops
unless it is run with `CONFIRM=1`, and its offline targets run with AWS credentials
removed from the environment, so an offline check cannot pass by reaching an account.

## 1. Read the profile first

Before anything else, settle `delivery.yaml`'s `decisions` with the customer:
processing mode, starting configuration, where the changes live (a configuration
repository, which this skill builds, or a fork), Region, and web UI hosting. Each lists
its options and when to choose each.

| File | What the build takes from it |
|---|---|
| `delivery.yaml` | The day-one items and typical work, each with a `kind` and `acceptance` criteria: these are the build's units of work and their definitions of done |
| `deployment.yaml` | The deployment options and prerequisites, and `aws_services`: check it against the account's allowed and blocked services **before** the first deploy |
| `evaluation.yaml` | The metrics to report, and the command or screen that measures each |
| `capabilities.yaml`, `extension-points.yaml` | What to configure, and where code is needed instead |
| `limitations.yaml` | Limits the documents may hit; check each one that applies before promising a result |

Prefer configuration over code, in the order of the gap taxonomy: configuration, then a
hook, then an extension, and only then a change to the accelerator itself.

## 2. Set up the configuration repository

`starter/` is a minimal configuration repository. Copy it into the customer's own
version control and rename `gitignore.template` to `.gitignore`: the profile's release
asset leaves out dot-files, so the file ships under that name, and it is what keeps
customer documents in `samples/` and the `.venv/` out of version control. Then:

```bash
cd <customer-config-repo>
mv gitignore.template .gitignore
make setup IDP_REPO=<accelerator checkout at the deployed release>
make init PRESET=<nearest preset> IDP_REPO=...   # optional: replace the starter config
make check IDP_REPO=...
```

- `IDP_REPO` is a checkout of the accelerator. `make setup` installs `idp_common`,
  `idp_sdk` and `idp-cli` from it into `.venv`, and the live targets use that
  `idp-cli`, so the CLI matches the release the configuration is validated against. Never install them by bare package name: those
  names on public PyPI belong to unrelated parties.
- The presets are the directories of `config_library/unified/` in that checkout.
  Choose by the documents, not the processing mode: every preset runs in pipeline
  mode, and Blueprint mode is `use_aws_blueprints: true` on whichever preset is nearest.
- After `make init`, set `hitl.confidence_threshold` again; the tests require it.

## 3. Change classes, schemas and prompts

All changes go into `config/config.yaml`, which overrides the system defaults:

- **Classes** are JSON Schema documents under `classes:`. Each needs `$schema`, `$id`,
  `x-aws-idp-document-type`, a `description`, `type: object`, `properties` and a
  `required` list naming properties it defines. Descriptions are prompts: say what the
  field is and the format to return.
- **Per-field settings** sit on the property: `x-aws-idp-confidence-threshold`,
  `x-aws-idp-evaluation-method`, and the extraction-model overrides.
- **Prompts and models** are under each step (`classification`, `extraction`,
  `summarization` and so on). A custom prompt must keep the placeholders the step
  needs; `make check` reports one that is missing.
- Change one thing at a time, and measure each change against the accuracy baseline
  (step 6) rather than judging it on one document.

List the fields the customer needs in `config/expected_fields.yaml` (copy the
example), so a later edit cannot drop or un-require one. Every field needs a
`description`; the tests fail on a field without one. Add a test in `tests/` for every
other rule the customer cares about (a field that must be
required, a threshold that must not drop). `make check` must pass before any upload.

## 4. Validate offline

`make check` runs `scripts/validate_config.py`, which calls the accelerator's own
`client.config.validate()` (the check `idp-cli config-validate` and
`idp-cli config-upload` run) and also fails on a key the configuration does not read, and then the tests. It needs no AWS credentials and makes
no AWS call. A failure there is a configuration error, not an environment problem,
unless it says the checks could not run, in which case run `make setup`.

## 5. Deploy, or update a deployed stack (approval required)

Before the first deploy, compare `deployment.yaml`'s `aws_services` with the account's
policies, and confirm the prerequisites there: Bedrock model access for every model the
configuration names, service quotas and the deploying identity.

```bash
make deploy STACK=<name> REGION=<region> ADMIN_EMAIL=<email> \
  TEMPLATE_URL=<published template URL for the release>      # prints the command
make deploy ... CONFIRM=1                                    # after approval
```

Always set `TEMPLATE_URL` to a version-pinned template, `idp-main_<version>.yaml`,
from the Templates list in that release's CHANGELOG section. Without it the CLI deploys
the unversioned `idp-main.yaml`, which always points at the newest release. When the
profile's `version` is a development build with no published template, use its
`reviewed_for_version` release's template, the release the profile was last reviewed
against, and the matching checkout as `IDP_REPO`.

The admin email receives the web UI's temporary password and the alerts-subscription
confirmation, so it must be a mailbox a person on the delivery can read during the
deploy.

To change only the configuration of a deployed stack, use
`make update-config STACK=... CONFIG_PROFILE=<profile>` instead of a stack update: it
cuts a new configuration revision that can be compared with and rolled back to.

## 6. Process samples and evaluate (approval required)

```bash
make process-samples STACK=... SAMPLES=<dir>   # then CONFIRM=1
make evaluate STACK=... TEST_SET=<test set id> # then CONFIRM=1
```

To compare runs over time, pin the labels as well as the configuration: add
`TEST_SET_VERSION=<n>` to `make evaluate` to score against published version *n* of the
test set's labels (`idp-cli process --test-set-version`), so a difference between two
runs comes from the configuration rather than from edited labels. Without it a run
scores the current labels.

`--monitor` waits with no deadline and exits 0 even when documents fail, so take the
verdict from `idp-cli status --stack-name <stack> --batch-id <id> --format json`
(`exit_code` 0 means every document completed), with a timeout around it.

Then read the metrics in `evaluation.yaml` the way each entry's `how` describes:
`idp-cli test-result --stack-name <stack> --test-run-id <id> --wait` for accuracy,
`idp-cli test-compare` to compare configurations, the web UI for cost per document, and
the stack's CloudWatch dashboard for latency and throughput. Report each metric with the
number of documents it was measured on.

Sample documents are customer data. Keep them out of the configuration repository
(`samples/` is ignored) and out of anything you send to another service.

## 7. Done means the acceptance criteria hold

A work item is done when every one of its `acceptance` criteria in `delivery.yaml` has
been checked, by a script where one can check it and by a named person otherwise.
Record which, with the evidence: the test run id, the configuration revision, the stack
name and Region.

## 8. Clean up (approval required)

`make delete STACK=... CONFIRM=1` deletes the stack. Its data buckets, log groups and
KMS key are retained by design; deleting them is a separate decision for the customer,
taken with `idp-cli delete` options described in the accelerator's CLI guide.
