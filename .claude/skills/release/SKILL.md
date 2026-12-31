---
name: release
description: "Use for 'release <x.y.z>' or 'ship the release' after prep-develop-for-release: merge develop to main, tag, publish the artifacts, create the GitHub Release, deploy the docs and start the next cycle on develop, with make release."
---

# Release — GenAI IDP Accelerator

Use this skill once [prep-develop-for-release](../prep-develop-for-release/SKILL.md) has
been done and committed, and `develop` is pushed to both remotes. It drives
`scripts/release.py` (`make release`), which does the mechanical steps of
[docs/release-runbook.md](../../../docs/release-runbook.md) in a fixed order and checks
each step's preconditions first. The script is the authority. This file says when to
run each phase and what to tell the user.

Trigger phrases: "release 0.6.17", "ship the release", "do the release now".

## What `make release` does

Run it from a terminal that already holds the publishing account's temporary
credentials. `make release CONFIRM=<x.y.z>` (phase `all`, the default) runs every check
before it changes anything, including `aws sts get-caller-identity`, so wrong or expired
credentials stop the release before the merge. It then asks once, naming the version,
the account and the role, and runs the phases below in order. Each phase can also be
run on its own with `PHASE=`, which is how a stopped release is resumed.

| Phase | Command | Steps |
|---|---|---|
| `git` | `make release PHASE=git` | Preflight: `VERSION` final, tree clean, `develop` and `main` identical locally and on both remotes, `main` an ancestor of `develop`, no `v<x.y.z>` tag or GitHub Release yet, the CHANGELOG section's Templates block naming every Region `scripts/aws-release.sh` publishes, and `make solution-profile-check` passing. Then it merges `develop` into `main` with `--no-ff` and the message `Merge branch 'develop' v<x.y.z>`, tags `v<x.y.z>`, and pushes `main` and the tag to both remotes |
| `publish` | `make release PHASE=publish` | Preflight: HEAD is the tag on both remotes, tree clean, `idp-cli --version` matches, and the account and role of the credentials, which the confirmation names. With `RELEASE_ACCOUNT_ID` set, a different account is refused. Then it runs `scripts/aws-release.sh` (log in `scratch/release-<x.y.z>-publish.log`; the Decider and Test Set Generator images are built and released, from an x86_64 host in the remote arm64 builder, so the credentials need its permissions (`docs/release-runbook.md` section 1.4, and `iam-roles/publisher/` for a ready-made role covering one bucket basename); `IDP_SKIP_DOCKERFILE_IMAGES=1` in the environment leaves them out, any other value is refused, and the publish step prints which it is doing. The decider adds about 8 minutes of CodeBuild time to the first Region, and about 2.7 GB per Region once the image layout is uploaded), printing each Region's start and finish with its duration, a heartbeat every minute with the publisher's latest status line, and a warning after five minutes with no output. While that runs it creates the GitHub Release as a **draft**, titled `v<x.y.z>`, with the CHANGELOG section from its heading through its Templates block as the notes. It then verifies, without credentials, every Region's versioned template, floating template, `idp-main-latest.json` and template `Description`, and only then publishes the release as latest. After that it runs phase `post` |
| `post` | `make release PHASE=post` | `make docs-deploy` from the tag. Then it switches to `develop`, fast-forwards it to `main`, runs `make version V=<x.y.z+1>.dev1` and `python3 scripts/tests/test_feature_stack_host_contract.py --write` (the previous release's host snapshot, which the host-contract checks fail without), commits `Start <x.y.z+1>.dev1 development`, and pushes `develop` to both remotes. `SKIP_DOCS=1` or `SKIP_BUMP=1` leaves out one half |

`DRY_RUN=1` prints every command and runs only the read-only checks; with a dirty tree or
before the tag exists it reports those as warnings instead of stopping. At a terminal the
confirmation can be typed instead of passing `CONFIRM=`; the Bash tool and `!` commands
have no terminal, so they must pass it.

The publish builds every Lambda container image and the web UI on the host it runs
on, so that terminal also needs the publish toolchain: Docker with a reachable daemon
and the buildx plugin, the `idp-publish` builder, Node.js 26 or later and npm. `make
check-build-tools` reports it and `make setup-build-tools` installs buildx and creates
the builder; without them the publish stops at its prerequisite check in the first
Region. The publish took 17 minutes for 0.6.16, whose functions were zip files: about 6
for the first Region, which builds, and 3 to 5 for each later one, which reuses that
build and only uploads. From 0.7.0 the first Region also builds every container image,
so it takes longer; that duration has not been recorded here yet. The publishing
account's credentials can expire during a long run; start with a fresh session.

## Procedure

1. **GovCloud test of the release candidate.** Confirm that the release candidate's
   commit (the `develop` head with the final `VERSION`) has passed the GovCloud test:
   the "GovCloud integration tests (PASS)" post in the CI/CD Slack channel, or a
   passing `make transform-deploy-test-govcloud REGION=us-gov-west-1` run by hand. If neither exists, stop
   and ask; `make release` tags, so this cannot wait until after it, and it checks
   nothing itself (the result is a Slack post, not something the script can read).
   The pass must cover the commit being released: CI asks once, when `VERSION` turns
   final, so if `develop` has moved since, ask again for its head with Run pipeline on
   `develop` and `REQUEST_GOVCLOUD_TEST=true`. See `docs/release-runbook.md`, Step 5.
   After the `main` push, CI builds the images and asks for a test of the release
   itself as well, which a GovCloud tester starts by pressing `govcloud_validation`
   in the GovCloud child pipeline; never press it yourself, and never ask an
   automation to. The request job, `govcloud_test_request` in that child pipeline,
   is green whether or not it posted, so report what its log says: `GovCloud test
   request posted through ...`, or the line saying why it did not post. It posts
   only after the image build succeeded, which takes up to two hours; a failed
   build posts a FAIL instead.
2. **Dry run.** `make release DRY_RUN=1`. Report any `STOPPED:` line and stop there.
3. **Credentials.** Each `!` command and each Bash tool call starts a new shell, so
   exported credentials do not carry over. Recommend the user runs the release in their
   own terminal: paste the credentials, then `make release CONFIRM=<x.y.z>`. To run it
   from the session instead, ask them to write the export lines to
   `scratch/release-creds.env` from a terminal (`umask 077; cat > scratch/release-creds.env`),
   run `source scratch/release-creds.env && make release CONFIRM=<x.y.z>` in the
   background, and delete the file afterwards. Never ask for credentials in the chat,
   and never write the account id into a tracked file: the repository is public and
   `scripts/check_account_ids.py` refuses it.
4. **Check the account** the preflight prints before the confirmation is given, and stop
   if it is not the publishing account.
5. **Report.** Give the release URL (`gh release view v<x.y.z> --json url`), the
   per-Region durations and verification results, the docs deploy result, and the new
   `develop` version and commit. Check that the *Solution profile release asset* workflow
   succeeded (`gh run list --workflow solution-profile-release.yml --limit 1`) and that
   the release carries its tarball and `.sha256`. New docs pages return 404 until the
   GitHub Pages build that `docs-deploy` starts has finished, a few minutes later.
6. **Hand over** the live validation battery, which this skill does not run:
   [release-validation](../release-validation/SKILL.md).

## When a phase stops

Every stop prints `STOPPED:` with the reason, and nothing after the failing step has
run.

- **A preflight check fails.** Nothing was changed. Fix the cause and rerun the phase.
- **`aws-release.sh` fails.** The GitHub Release stays a draft. Read the log's last
  lines, fix the cause, and rerun `PHASE=publish`: it reuses the draft and republishes
  every Region, which overwrites the same keys.
- **Verification fails.** The release stays a draft. Report each failing Region. Do not
  publish the release by hand until every check passes.
- **`docs-deploy` or the `develop` bump fails.** The release is already out. Rerun
  `PHASE=post`, with `SKIP_DOCS=1` if the docs were deployed.

Do not delete or move a pushed tag, and do not force-push `main` or `develop`. If a
published release turns out to be broken, follow section 3.2 of the runbook.
