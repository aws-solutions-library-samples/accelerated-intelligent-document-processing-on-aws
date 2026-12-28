#!/bin/bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# The build half of the remote gate runner (scripts/remote_gate.py is the client,
# scripts/sdlc/cfn/remote-gate-runner.yml the CodeBuild project, and
# scripts/sdlc/docs/REMOTE_GATE_RUNNER.md the description). It runs inside a
# CodeBuild build, as root, in the image both CIs run their Python gate jobs in.
#
# Usage: remote_gate_build.sh <source dir> <work dir>
#
#   <source dir>  the extracted upload: meta.json, worktree.tar.gz and, when the
#                 caller's HEAD has commits the upstream repository lacks,
#                 history.bundle.
#   <work dir>    scratch space; the checkout is rebuilt at <work dir>/repo.
#
# What it does, in order, each phase timed:
#   1. the toolchain both CIs install: make, git, curl and jq (dep_audit.py) from the distribution; uv;
#      a uv-managed CPython 3.12 for the image build's bytecode; Node 26 and
#      basedpyright; a Docker daemon with the buildx plugin and the idp-publish
#      builder (images-smoke, and dmn-engine-test's container form). The Node and
#      Docker archives are checked against a SHA-256 pinned below; uv is pinned by
#      version only and basedpyright not at all, as in both CIs.
#   2. the checkout: a blobless clone of the upstream, the caller's commits from the
#      bundle, HEAD checked out on the caller's branch name, then the uploaded tree
#      laid over it and the files the caller deleted removed, so `git status` here
#      reports what it reports on the caller's machine.
#   3. the Python environment exactly as .github/actions/python-env builds it: a uv
#      venv, the lock constraints, the pinned ruff and cfn-lint, and every
#      first-party package from this checkout.
#   4. the requested command (meta.json's argv, `make premerge` by default) with
#      every AWS_* and CODEBUILD_* variable removed from its environment, so a gate
#      sees what it sees in GitHub CI: no credentials, no Region, no CodeBuild.
#   5. the result files (every test-reports/ directory, coverage XML, the SRT
#      summaries) copied to /idp-remote-gate/results, which CodeBuild uploads.
#
# The exit status is the command's, or 125 when the environment could not be
# built. Only the command's own status is written to results/exit_code; a setup
# failure writes results/failed_in instead and no exit_code, so the client can
# tell it apart from a command that itself exited 125.
# -u but not -e: every step's status is checked explicitly (setup_failed), and the
# command under test must be allowed to fail so its exit code can be recorded.
set -u

SRC_DIR="$1"
WORK_DIR="$2"
REPO="$WORK_DIR/repo"
RESULTS=/idp-remote-gate/results
mkdir -p "$RESULTS" "$WORK_DIR"
PHASES="$RESULTS/phases.tsv"
: >"$PHASES"

NODE_VERSION=26.13.1
NODE_SHA256_X64=5c063e46bab0fbc1c17cc445d7ff129cbdcd0471be6ed83b6ab864f8143bc864
# The Docker release the GitLab images-smoke job's docker-in-docker service runs.
DOCKER_VERSION=27.5.1
DOCKER_SHA256_X64=4f798b3ee1e0140eab5bf30b0edc4e84f4cdb53255a429dc3bbae9524845d640
# The uv the GitLab images-smoke job installs, and the one the shared host runs.
UV_VERSION=0.13.9

phase_started=0
phase_name=""
begin_phase() {
	phase_name="$1"
	phase_started=$(date +%s)
	echo ""
	echo "##### remote-gate: $phase_name ($(date -u +%H:%M:%SZ))"
}
end_phase() {
	echo "$phase_name	$(($(date +%s) - phase_started))" >>"$PHASES"
}
setup_failed() {
	echo "##### remote-gate: SETUP FAILED in phase '$phase_name': $1" >&2
	end_phase
	echo "setup" >"$RESULTS/failed_in"
	exit 125
}

meta() {
	python3 -c 'import json, sys; v = json.load(open(sys.argv[1]))[sys.argv[2]]; print(v if v is not None else "")' "$SRC_DIR/meta.json" "$1"
}

verify_sha256() {
	echo "$2  $1" | sha256sum -c - >/dev/null || setup_failed "checksum mismatch for $1"
}

# ---------------------------------------------------------------- toolchain
begin_phase toolchain
export DEBIAN_FRONTEND=noninteractive
apt-get update -y -qq >/dev/null || setup_failed "apt-get update"
apt-get install -y -qq make curl git jq xz-utils iptables >/dev/null || setup_failed "apt-get install"
python3 -m pip install --quiet --root-user-action=ignore "uv==$UV_VERSION" || setup_failed "pip install uv"
uv --version
uv python install 3.12 >/dev/null || setup_failed "uv python install 3.12"

curl -fsSL --retry 3 --retry-all-errors -o /tmp/node.tar.xz \
	"https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz" || setup_failed "download node"
verify_sha256 /tmp/node.tar.xz "$NODE_SHA256_X64"
tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 || setup_failed "unpack node"
rm -f /tmp/node.tar.xz
node --version && npm --version
npm install -g --silent basedpyright >/dev/null || setup_failed "npm install basedpyright"

curl -fsSL --retry 3 --retry-all-errors -o /tmp/docker.tgz \
	"https://download.docker.com/linux/static/stable/x86_64/docker-$DOCKER_VERSION.tgz" || setup_failed "download docker"
verify_sha256 /tmp/docker.tgz "$DOCKER_SHA256_X64"
tar -xzf /tmp/docker.tgz -C /usr/local/bin --strip-components=1 || setup_failed "unpack docker"
rm -f /tmp/docker.tgz
# The daemon CodeBuild's privileged mode allows. overlay2 cannot stack on the
# build container's own overlay root, so Docker's data root goes on the first
# candidate that is a different filesystem: CodeBuild's source volume is a bind
# mount of the host's disk. Its log goes to a file so it does not interleave with
# the gates' output; the tail is printed if it never starts.
docker_root=""
for candidate in "$SRC_DIR" /codebuild/output /tmp; do
	fstype=$(stat -f -c %T "$candidate" 2>/dev/null) || continue
	case "$fstype" in
	overlay* | tmpfs) ;;
	*)
		docker_root="$candidate/idp-remote-gate-docker"
		break
		;;
	esac
done
if [ -z "$docker_root" ]; then
	df -T
	setup_failed "no filesystem other than overlay or tmpfs for Docker's data root"
fi
echo "Docker data root $docker_root ($fstype)"
mkdir -p "$docker_root"
nohup dockerd --host=unix:///var/run/docker.sock --data-root="$docker_root" --storage-driver=overlay2 >/var/log/dockerd.log 2>&1 &
waited=0
until docker info >/dev/null 2>&1; do
	if [ "$waited" -ge 60 ]; then
		tail -n 40 /var/log/dockerd.log
		setup_failed "dockerd did not start within 60s"
	fi
	sleep 2
	waited=$((waited + 2))
done
docker --version
end_phase

# ---------------------------------------------------------------- checkout
begin_phase checkout
HEAD_SHA=$(meta head)
BRANCH=$(meta branch)
upstream="${IDP_REMOTE_GATE_UPSTREAM:-}"
[ -n "$upstream" ] || setup_failed "IDP_REMOTE_GATE_UPSTREAM is not set on the project"
git config --global --add safe.directory '*'
git config --global advice.detachedHead false
git clone --quiet --filter=blob:none --no-checkout "$upstream" "$REPO" || setup_failed "clone $upstream"
if [ -f "$SRC_DIR/history.bundle" ]; then
	git -C "$REPO" fetch --quiet "$SRC_DIR/history.bundle" HEAD || setup_failed "fetch the history bundle"
fi
git -C "$REPO" cat-file -e "$HEAD_SHA^{commit}" 2>/dev/null || setup_failed "HEAD $HEAD_SHA is in neither the upstream nor the bundle"
if [ -n "$BRANCH" ]; then
	git -C "$REPO" checkout --quiet -B "$BRANCH" "$HEAD_SHA" || setup_failed "check out $HEAD_SHA"
else
	git -C "$REPO" checkout --quiet --detach "$HEAD_SHA" || setup_failed "check out $HEAD_SHA"
fi
# The caller's tree, as uploaded. --touch: every file gets the extraction time,
# as a fresh checkout's files do.
tar -xzf "$SRC_DIR/worktree.tar.gz" -C "$REPO" --touch || setup_failed "unpack the working tree"
python3 -c 'import json, os, sys
root = sys.argv[2]
for rel in json.load(open(sys.argv[1]))["deleted"]:
    path = os.path.join(root, rel)
    if os.path.lexists(path):
        os.remove(path)' "$SRC_DIR/meta.json" "$REPO" || setup_failed "remove the files deleted in the caller's tree"
echo "HEAD $(git -C "$REPO" rev-parse HEAD) on ${BRANCH:-<detached>}; caller dirty=$(meta dirty)"
git -C "$REPO" status --short | head -n 40
end_phase

# ---------------------------------------------------------------- python env
begin_phase python-env
cd "$REPO" || setup_failed "cd $REPO"
# ruff is pinned literally because test_ci_gate_parity.py's
# test_every_executing_ruff_install_pins_the_version reads install lines as text
# and holds every one to the Makefile's RUFF_VERSION, so a bump there fails until
# this line follows it. cfn-lint is read from the Makefile, which nothing else
# cross-checks here.
cfn_lint_version=$(sed -n 's/^CFN_LINT_VERSION := //p' Makefile)
[ -n "$cfn_lint_version" ] || setup_failed "cannot read the cfn-lint pin from the Makefile"
uv venv --quiet --python "$(command -v python3)" .venv || setup_failed "uv venv"
export PATH="$REPO/.venv/bin:$PATH"
export VIRTUAL_ENV="$REPO/.venv"
export LOCK_CONSTRAINTS="$REPO/build/lock-constraints/idp_common_pkg.txt"
make --no-print-directory lock-constraints >/dev/null || setup_failed "make lock-constraints"
uv pip install --quiet -c "$LOCK_CONSTRAINTS" "ruff==0.15.13" "cfn-lint==$cfn_lint_version" typer rich boto3 || setup_failed "install ruff, cfn-lint, typer, rich and boto3"
make --no-print-directory install-first-party PIP="uv pip" || setup_failed "make install-first-party"
(cd src/ui && npm ci --prefer-offline --no-audit --silent) || setup_failed "npm ci in src/ui"
# The buildx plugin and the idp-publish builder. The script does nothing when it
# sees CI or CODEBUILD_BUILD_ID, so both are removed for this one call.
env -u CI -u CODEBUILD_BUILD_ID sh scripts/setup_build_tools.sh required || setup_failed "scripts/setup_build_tools.sh required"
end_phase

# ---------------------------------------------------------------- run
begin_phase run
mapfile -d '' -t argv < <(python3 -c 'import json, sys; sys.stdout.write("\0".join(json.load(open(sys.argv[1]))["argv"]))' "$SRC_DIR/meta.json")
# `exec` with no arguments exits 0, which would report a pass for a command that
# never ran, so an empty or unreadable argv is a setup failure.
[ "${#argv[@]}" -gt 0 ] || setup_failed "meta.json holds no command to run"
echo "\$ ${argv[*]}"
(
	for name in $(compgen -e); do
		case "$name" in
		AWS_* | CODEBUILD_*) unset "$name" ;;
		esac
	done
	python3 -c 'import json, os, sys
for key, value in json.load(open(sys.argv[1])).get("env", {}).items():
    print(f"{key}={value}")' "$SRC_DIR/meta.json" >"$WORK_DIR/extra.env"
	while IFS='=' read -r key value; do
		[ -n "$key" ] && export "$key=$value"
	done <"$WORK_DIR/extra.env"
	exec "${argv[@]}"
)
rc=$?
echo "$rc" >"$RESULTS/exit_code"
end_phase

# ---------------------------------------------------------------- results
begin_phase results
mkdir -p "$RESULTS/files"
find . \( -path ./.venv -o -name node_modules -o -path ./.git \) -prune -o \
	\( -type d -name test-reports -print \) >"$WORK_DIR/report-dirs.txt"
while IFS= read -r dir; do
	mkdir -p "$RESULTS/files/$dir"
	cp -R "$dir/." "$RESULTS/files/$dir/"
done <"$WORK_DIR/report-dirs.txt"
find . \( -path ./.venv -o -name node_modules -o -path ./.git -o -name test-reports \) -prune -o \
	\( -type f \( -name 'coverage*.xml' -o -name 'junit*.xml' -o -name 'test-results*.xml' \) -print \) >"$WORK_DIR/report-files.txt"
for f in .srt/issues.json .srt/bandit-summary.json .srt/syft-summary.json; do
	[ -f "$f" ] && echo "$f" >>"$WORK_DIR/report-files.txt"
done
while IFS= read -r f; do
	mkdir -p "$RESULTS/files/$(dirname "$f")"
	cp "$f" "$RESULTS/files/$f"
done <"$WORK_DIR/report-files.txt"
end_phase

echo ""
echo "##### remote-gate: phase seconds"
cat "$PHASES"
echo "##### remote-gate: exit $rc"
exit "$rc"
