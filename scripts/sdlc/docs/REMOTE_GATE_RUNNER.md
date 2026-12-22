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
queues, and one still queued after 30 minutes fails with no verdict (exit 125).

The log streams to stdout as the build writes it. When the build ends, the result
files (every `test-reports/` directory, every coverage and JUnit XML, the SRT
summaries, and `phases.tsv` with the time each setup phase took) are downloaded into
`test-reports/remote/<run id>/` of the worktree.

The client's exit status is the remote command's exit status, read from the
`exit_code` file the build writes after the command returns. Only that file is a
verdict. When it is absent the client prints "this is not a gate verdict" and exits
with one of these instead:

| Exit | Meaning |
|---|---|
| 2 | A configuration or account problem: no configuration file, or credentials for another account. Nothing was uploaded |
| 123 | The client lost contact with AWS mid-run (after botocore's standard retries). It stops the build |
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
  command, any `--env` variables, and every path HEAD or the index holds that is not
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

MEASUREMENTS_PLACEHOLDER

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
