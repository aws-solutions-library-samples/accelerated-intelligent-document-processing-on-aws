# The remote gate runner

The remote gate runner runs this repository's offline gates on a CodeBuild project in
a development account instead of on the machine you are working on. It exists because
a shared development host saturates when several sessions run `make premerge`, the
test suites and publishes at the same time. The sessions themselves are light; the
commands they start are not. On-demand compute removes the local limit, and it costs
money only while a run lasts.

It is a developer tool. It is in neither CI, it is not one of the `SHARED_GATES` in
`scripts/tests/test_ci_gate_parity.py`, and nothing in the product templates refers to
it.

## Using it

```bash
# Once per host: record the account and read the stack's outputs.
python3 scripts/remote_gate.py configure --account <dev account id> --region us-west-2

# The whole CI gate set, as `make premerge` runs it.
make premerge-remote

# One make target, with its arguments.
make remote-gate TARGET="test-packages-cicd"
make remote-gate TARGET="coverage-all-cicd COVERAGE_ARGS='--only scripts'"

# Any command, and client options.
python3 scripts/remote_gate.py run --compute-type BUILD_GENERAL1_LARGE -- python3 scripts/security/dep_audit.py
make premerge-remote REMOTE_GATE_ARGS="--timeout-minutes 90"
```

The client works from any worktree; it packages the worktree it is run in, or the one
`--repo` names. Each run gets its own run id, its own keys in the staging bucket, its
own build and its own output directory, so sessions can run it at once with nothing
shared between them. The project allows 20 concurrent builds; a build past that
queues, the client prints a line saying so, and a build still queued after 30
minutes fails with no verdict (exit 125).

Every run is billed. A full `make premerge` on the default compute type costs about
$5 (see [Measurements](#measurements)), so twenty sessions running it at once
spend about $100 an hour, and the concurrency limit is the only ceiling the stack
sets. Run one target when one target is what you need; it costs cents.

The log streams to stdout as the build writes it. When the build ends, the result
files (every `test-reports/` directory, every coverage and JUnit XML, the SRT
summaries, and `phases.tsv` with the time each setup phase took) are downloaded into
`test-reports/remote/<run id>/` of the worktree.

A coverage report downloaded there names the build's checkout in its `<source>`
element, and the coverage ratchet (`scripts/check_coverage_debt.py`) and
`scripts/coverage_table.py` re-root it onto this worktree, so it can be copied to
the tree's own `test-reports/` and compared without editing it. Where the build's
path could stand for more than one directory here, as it can for a tree whose root and
package share a name (`lib/idp_sdk/idp_sdk`), each file is placed where it exists in
this worktree. A file that exists under none of them makes the ratchet refuse that
tree's whole report, naming the file, instead of guessing; the usual cause is a report
measured at a different commit, so compare it from a worktree at that commit.

The client's exit status is the remote command's exit status, read from the
`exit_code` file the build writes after the command returns. Only that file is a
verdict. On every other exit the client prints a line ending "this is not a gate
verdict" and exits with one of these instead:

| Exit | Meaning |
|---|---|
| 2 | Any failure before the upload: no configuration file, credentials for another account, an upstream ref this checkout does not have, a tree that packs past the size limit, or a malformed `--env` value. Nothing was uploaded |
| 123 | The client itself failed: an AWS call failed after botocore's standard retries (uploading, starting, polling or downloading), or an unexpected error, whose traceback it prints. A build already started is stopped |
| 124 | The build timed out (CodeBuild's timeout, or the client's own deadline 15 minutes later, when it stops the build) |
| 125 | The build ended without running the command to completion: the environment could not be built (`failed_in` and the log name the phase), the build failed some other way, or it never left the queue |
| 130 | The build was stopped, or you interrupted the client, which stops it |

A command that itself exits with one of these numbers is still reported as that
number, and the absence of the "not a gate verdict" line is what tells the two apart.
`make` reports any failing recipe as 2, so `make premerge-remote` and
`make remote-gate` exit 2 for any failure; run `python3 scripts/remote_gate.py run`
directly when you need the exact code.

Credentials come from the `default` profile (`--profile` at configure time). The
client removes `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN`
from its own environment first, because ambient credentials outrank a named profile
and on the shared host they belong to a different account. It then refuses to upload
anything unless `sts get-caller-identity` returns the account the configuration names.

## What is uploaded

The client uploads one zip under `sources/<run id>/`:

- `worktree.tar.gz` holds exactly the files `git ls-files` lists that are present,
  plus the untracked files git does not ignore (`git ls-files --others
  --exclude-standard`). Anything gitignored is left out. Paths under `.git`, `.venv`,
  `.aws-sam` or any `node_modules` are never packaged even when git would list them,
  because an untracked `.venv` symlink in a worktree is a real case. The tarball is
  deterministic: members are sorted, owned by 0:0 with no names, have mode 0755 or
  0644 by the executable bit, share one mtime (the HEAD commit's), and the gzip header
  carries no name or timestamp, so the same tree gives the same bytes.
- `history.bundle` is a git bundle of the commits reachable from HEAD and not from
  `github/develop` (the `upstream_ref`), and is present only when there are any.
- `meta.json` records the HEAD commit, the branch name, whether the tree is dirty, the
  command, any `--env` variables (written to the staging bucket and the build's
  environment as given, so never pass a credential this way), and every path HEAD
  or the index holds that is not
  uploaded: files deleted from the working tree, files removed with `git rm`, and the
  old names of `git mv`.
- `remote_gate_build.sh` is the client's copy of `scripts/sdlc/remote_gate_build.sh`,
  so a tree that predates the script (an older branch) runs the same way.

## What the build does

The project runs `scripts/sdlc/remote_gate_build.sh` as root in
`public.ecr.aws/docker/library/python:3.13-bookworm`, the image both CIs run their
Python gate jobs in. It reproduces the CI environment rather than the shared host's:

1. **Toolchain.** `make`, `git`, `curl` and `jq` from the distribution (the dependency
   audit refuses to run without `jq`, and both CIs provide it); uv; a uv-managed CPython
   3.12, which the image build needs to write Lambda bytecode; Node 26.13.1, the
   release the GitLab node setup installs, and basedpyright; and Docker 27.5.1, the
   release of the GitLab docker-in-docker service, as static binaries. The Node and
   Docker archives are checked against SHA-256 values pinned in the script; uv is
   pinned by version and basedpyright is not pinned, as in both CIs. The Docker daemon runs in
   CodeBuild's privileged mode with its data root on the build's source volume, because
   overlay2 cannot stack on the container's own overlay root filesystem.
2. **Checkout.** A blobless clone of the public repository, the bundle fetched into
   it, HEAD checked out on the caller's branch name, then the tarball extracted over it
   and the paths `meta.json` lists as not uploaded removed. The working tree then holds
   exactly the uploaded files, and gates that read history see the same commits. The
   index is HEAD's, so what the caller had staged shows up remotely as an unstaged
   change; a gate that reads the index rather than the files would see that
   difference.
3. **Python environment**, the way `.github/actions/python-env` builds it: `uv venv`
   on the image's Python 3.13, the lock constraints, the pinned ruff and cfn-lint,
   `typer`, `rich` and `boto3`, every first-party package from the checkout via
   `make install-first-party`, `npm ci` in `src/ui`, and the buildx plugin and
   `idp-publish` builder from `scripts/setup_build_tools.sh`.
4. **The command**, with every `AWS_*` and `CODEBUILD_*` variable removed from its
   environment. A gate sees what it sees in GitHub CI: no credentials, no Region and no
   sign that it is in CodeBuild. This is a property of the environment, not a
   boundary: the command runs as root in a privileged container, and a process there
   could still reach the build role's credentials. The role can only write logs, read
   uploaded sources and write run results, and the users are trusted developers in the
   same account, so this matters only as a reason not to read it as isolation. `CI` is not set, matching a local `make premerge`
   (which sets it only for the SRT scan); pass `--env CI=true` to get the CI behaviour
   of the gates that read it.
5. **Results** copied to the artifact directory, which CodeBuild uploads to
   `runs/<run id>/results/` even when the command failed.

There is no Java or Maven in the environment, so `make dmn-engine-test` takes its
container form (Maven in `maven:3-amazoncorretto-21`), as it does on the shared host.

## The stack

`scripts/sdlc/cfn/remote-gate-runner.yml`, deployed once per development account as
`idp-remote-gate-runner` with `CAPABILITY_NAMED_IAM`. Every name it creates starts
with `idp-remote-gate-`:

| Resource | Name | Notes |
|---|---|---|
| CodeBuild project | `idp-remote-gate-runner` | Linux container, privileged, default compute `BUILD_GENERAL1_XLARGE`, 120-minute timeout, 20 concurrent builds |
| Service role | `idp-remote-gate-codebuild-<region>` | Trusted only by CodeBuild for this project in this account. Logs to its own log group, reads `sources/*`, writes `runs/*`, reads the bucket's ACL and location. Nothing else |
| Staging bucket | `idp-remote-gate-<account>-<region>` | Default encryption SSE-S3 (the result files CodeBuild uploads are encrypted with the account's `aws/s3` KMS key), public access blocked, TLS-only policy, every object expires after 3 days |
| Log group | `idp-remote-gate-builds` | 14-day retention |

The role needs no AWS permission for any gate, because no gate in `make premerge` calls
AWS: the network access the gates need (PyPI, npm, the OSV database for the dependency
audit, GitHub releases for the SRT tools and buildx, the Terraform registry, Docker
registries) is ordinary internet egress, which a CodeBuild project outside a VPC has.

To change the stack, edit the template and run `aws cloudformation deploy
--stack-name idp-remote-gate-runner --template-file scripts/sdlc/cfn/remote-gate-runner.yml
--capabilities CAPABILITY_NAMED_IAM --region us-west-2`, with
`AWS_PROFILE=default` and the ambient credential variables unset.

## Measurements

Measured on 2026-12-22 against `develop` at commit 362842947 and against one open
pull request's head, with the shared development host (32 vCPU) running other
sessions' work at a load average between 30 and 65 throughout. Each figure is one run.

### Compute type and cost

The same `make premerge` of `develop` on each Linux x86 size. CodeBuild bills by the
minute, rounded up; the rates are the us-west-2 on-demand prices from the public
price list. Queueing and provisioning took about 14 seconds in every build, and the
environment setup (toolchain, checkout, Python environment) about 90 seconds.

| Compute type | vCPU / memory | Build time | Cost per run | Result |
|---|---|---|---|---|
| `BUILD_GENERAL1_LARGE` | 8 / 15 GB | 89.1 min | 90 min x $0.02 = $1.80 | Two false failures: an xdist worker crashed in `make test-cicd`, which also made the coverage ratchet refuse its report |
| `BUILD_GENERAL1_XLARGE` | 36 / 72 GB | 60.6 min | 61 min x $0.0798 = $4.87 | As expected |
| `BUILD_GENERAL1_2XLARGE` | 72 / 144 GB | 78.2 min | 79 min x $0.20 = $15.80 | As expected |

`XLARGE` is the default. It was the fastest, and `LARGE` both took half as long again
and produced a failure the other two did not; the crash is most likely memory, eight
workers in 15 GB, though the log says only that the worker crashed. `2XLARGE` was
slower than `XLARGE`. `make premerge` runs its gates one after another, so past the
size one gate can use the extra cores buy little; why it was slower rather than equal
was not investigated. A single target costs proportionally less: `make
api-test-static` took 2 minutes of billed time ($0.16 on `XLARGE`), and a targeted
pytest run 3 minutes on `LARGE` ($0.06).

### Against a local run

The local `make premerge` of the same commit ran in a separate worktree on the shared
host, restricted to four CPUs (`taskset -c 0-3`) with pytest capped at four workers
(`PYTEST_XDIST=-n 4`, `PYTEST_PARALLEL=-n 4`) so as not to add to an already loaded
host. To repeat it, pass `TEST_CPUS=4` as well, which is what caps `make
test-packages-cicd`. That is a constrained local run, not a typical one, and the time is not a fair
measure of the host at rest.

| | Local (4 CPUs, loaded host) | Remote (`XLARGE`) |
|---|---|---|
| Wall-clock | 247.7 min | 60.6 min build, 61.7 min from the client's start |
| Gates failed | 4 | 1 (the dependency audit; see its row) |

Gate by gate:

| Gate | Local | Remote | Why they differ |
|---|---|---|---|
| `make lint-cicd` | PASS | PASS | |
| `make typecheck` | PASS | PASS | |
| `make api-test-static` | PASS | PASS | |
| `make test-cicd` | PASS | PASS | |
| `make test-packages-cicd` | PASS | PASS | |
| `make coverage-all-cicd` | PASS | PASS | |
| `make check-coverage-debt-cicd` | PASS | PASS | |
| `npx vitest run` | FAIL | PASS | Three `PricingLayout.restoreDefault` tests hit vitest's 30-second timeout locally, in a suite that took 1699 s there and 93 s remotely: starvation on the capped, loaded host (inferred from the timeouts, not otherwise measured) |
| `scripts/check_first_party_deps.py` | FAIL | PASS | The host's shared interpreter has editable installs pointing at another checkout, which the gate refuses; the remote environment installs this tree's packages into its own venv |
| `scripts/sdlc/validate_service_role_permissions.py` | PASS | PASS | |
| `make srt-scan` | FAIL | PASS | semgrep failed to install and verify on the host, and the scan refuses to report without its findings; it installs cleanly remotely |
| `scripts/security/dep_audit.py` | FAIL | FAIL | The `XLARGE` run predates the build installing `jq`, and the audit refused to run without it; the `LARGE` and `2XLARGE` runs and a later re-run had it. With it, both report the same three HIGH advisories against `develop`'s npm dependencies (domutils, es-toolkit, xlsx), which is a real finding on that commit. The secondary counts differ (local: 6 stale allowlist entries and 30 unmapped advisories; remote: none), which does not change the verdict and was not explained |
| `make terraform-check` | PASS | PASS | |
| `make dmn-engine-test` | PASS | PASS | |
| `make images-smoke` | PASS | PASS | |

The three local-only failures are all properties of the shared host, not of the
commit. The remote run reproduces none of them, which is the second reason to use it
beyond the load it takes off the host.

### Against GitHub CI

An open pull request's head was run remotely and compared with the pull request's own
GitHub CI checks at that same commit. Every gate CI ran agreed: each check passed
there and the corresponding gates passed remotely. The dependency audit has no CI
result for that pull request, because its workflow is path-filtered and the pull
request touches no dependency file; remotely it was the run before `jq` was
installed, and refused to run.

The `XLARGE` run of that head took 60.4 minutes ($4.87). Two other `XLARGE` builds
and the `LARGE` and `2XLARGE` ones ran at the same time with no interference, which is
the concurrency the tool is for.

## What it does not do

- It runs the working tree, as `make premerge` does, not the merge result of a pull
  request with its base, which is what CI runs. Merge the base in first when the branch
  is behind.
- Its verdict is not CI's. It is a third instance of each gate, closer to CI than the
  shared host is, and a green remote run is evidence about this tree in this
  environment, not a check-run conclusion. GitHub CI still runs on the pull request.
- It holds no cache between runs, so every run pays its setup again; the setup phase
  times are in each run's `phases.tsv`.
- Gates whose verdict depends on a live external source, such as the dependency audit
  against the OSV database, can change between two runs of the same tree.
