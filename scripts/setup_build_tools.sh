#!/bin/sh
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# Check, and where it is safe install, the toolchain `idp-cli publish` builds with:
# Docker with a reachable daemon, the buildx plugin, a docker-container builder named
# idp-publish whose BuildKit is new enough, Node and npm, and uv.
#
# Usage: scripts/setup_build_tools.sh [check|auto|required]   (default: check)
#
#   check     report every tool and its version, install and create nothing, and exit
#             1 if anything publishing needs is missing.
#   auto      the step `make setup` and `make setup-venv` run. Installs the buildx
#             plugin into the user's Docker config directory when it is missing,
#             creates the builder without starting it (publish starts it and checks
#             its BuildKit), and reports the rest. A missing piece prints a warning
#             with the install command and exits 0,
#             because those targets also install idp-cli for operators who only
#             deploy a published template, which needs none of this. It does nothing
#             in CI (CI or CODEBUILD_BUILD_ID set) or with NO_BUILD_TOOLS_SETUP=1:
#             publish checks the same things itself and creates the builder.
#   required  `make setup-build-tools`. The same steps as auto, then starts the
#             builder to read its BuildKit version, and exits 1 if anything is
#             still missing.
#
# The buildx client version is not checked: the client passes exporter options to
# BuildKit unchanged, so the floor that matters is the BuildKit inside the builder.
# Publishing (check_prerequisites in lib/idp_sdk/idp_sdk/_core/publish.py) applies the
# same floors, and scripts/tests/test_setup_build_tools.py keeps the two in step.
#
# Nothing here runs sudo. Docker itself is a system package, so the script prints the
# command for this host instead of running it. The buildx plugin is a single user-level
# file (${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins/docker-buildx), downloaded from the
# official docker/buildx release and checked against the SHA-256 pinned below before it
# is installed.
#
# BUILDKIT_IMAGE, when set, is the BuildKit image the builder is created from (for a
# registry mirror). Unset, it is the image images/base-images.lock.json pins, which is
# the one the publisher's image build uses; only when that file cannot be read does
# buildx fall back to its own default image.
set -u

# The pinned BuildKit image, <ref>@<digest>, read from the lock file beside this
# script with the shell alone (this script must not depend on python or jq).
pinned_buildkit() {
	lock="${0%/*}/../images/base-images.lock.json"
	[ -r "$lock" ] || return 1
	in_entry=no ref="" digest=""
	while IFS= read -r line; do
		case "$line" in
		*'"buildkit": {'*) in_entry=yes ;;
		*'}'*) [ "$in_entry" = yes ] && break ;;
		*'"ref":'*) [ "$in_entry" = yes ] && { ref=${line#*\"ref\": \"}; ref=${ref%%\"*}; } ;;
		*'"digest":'*) [ "$in_entry" = yes ] && { digest=${line#*\"digest\": \"}; digest=${digest%%\"*}; } ;;
		esac
	done <"$lock"
	[ -n "$ref" ] && [ -n "$digest" ] || return 1
	echo "$ref@$digest"
}
USER_BUILDKIT_IMAGE=${BUILDKIT_IMAGE:-}
if [ -z "$USER_BUILDKIT_IMAGE" ]; then
	BUILDKIT_IMAGE=$(pinned_buildkit) || BUILDKIT_IMAGE=""
fi

MODE=${1:-check}
case "$MODE" in
check | auto | required) ;;
*)
	echo "usage: $0 check|auto|required" >&2
	exit 2
	;;
esac

MIN_BUILDKIT=0.13.0
MIN_NODE=26.0.0
BUILDER=idp-publish
# The release `auto` installs, and the SHA-256 of each Linux binary as published in
# that release's checksums.txt. Bump all three together.
BUILDX_RELEASE=0.39.1
BUILDX_SHA256_AMD64=903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4
BUILDX_SHA256_ARM64=05c88e0f9152825e609a1cdb391faf14d5f94d23d071eaecb87bae69d98da8b8

if [ -t 1 ]; then
	YELLOW='\033[1;33m' RED='\033[0;31m' GREEN='\033[0;32m' NC='\033[0m'
else
	YELLOW='' RED='' GREEN='' NC=''
fi

if [ "$MODE" = auto ]; then
	if [ -n "${NO_BUILD_TOOLS_SETUP:-}" ]; then
		echo "Build tools: not checked (NO_BUILD_TOOLS_SETUP is set)."
		exit 0
	fi
	if [ -n "${CI:-}" ] || [ -n "${CODEBUILD_BUILD_ID:-}" ]; then
		echo "Build tools: not checked here (idp-cli publish checks them in CI)."
		exit 0
	fi
fi

PROBLEMS=""
unverified=no
problem() {
	PROBLEMS="${PROBLEMS}
  - $1"
	printf '%b  ✗ %s%b\n' "$YELLOW" "$1" "$NC"
}
ok() { printf "  ✓ %s\n" "$1"; }
hint() { printf "      %s\n" "$1"; }

# True when version $1 >= version $2. Both are reduced to their leading
# MAJOR.MINOR.PATCH first, so "v0.39.1" and "0.12.2-m.2" compare as numbers.
numeric_version() {
	printf '%s\n' "$1" | sed -n 's/^[^0-9]*\([0-9][0-9]*\(\.[0-9][0-9]*\)*\).*/\1/p'
}
version_at_least() {
	_have=$(numeric_version "$1")
	_need=$(numeric_version "$2")
	[ -n "$_have" ] || return 1
	awk -v have="$_have" -v need="$_need" 'BEGIN {
		n = split(have, h, "."); m = split(need, w, ".")
		for (i = 1; i <= (n > m ? n : m); i++) {
			a = (i <= n) ? h[i] + 0 : 0; b = (i <= m) ? w[i] + 0 : 0
			if (a > b) exit 0
			if (a < b) exit 1
		}
		exit 0
	}'
}

# The client version from `docker buildx version`, whose second field is the version:
# "github.com/docker/buildx v0.39.1 <commit>" or "... 0.12.2-m.2 <commit>".
buildx_client_version() {
	numeric_version "$(printf '%s\n' "$1" | awk 'NR == 1 { print $2 }')"
}

# The BuildKit version from `docker buildx inspect`. Newer clients print
# "BuildKit version: v0.35.2", older ones "Buildkit:  v0.12.6".
buildkit_version() {
	printf '%s\n' "$1" |
		sed -n 's/^[[:space:]]*[Bb]uild[Kk]it\( [Vv]ersion\)\{0,1\}:[[:space:]]*\(.*\)$/\2/p' |
		head -n 1 | {
		read -r line || true
		numeric_version "${line:-}"
	}
}

# The driver from `docker buildx inspect`: "Driver:        docker-container".
builder_driver() {
	printf '%s\n' "$1" | sed -n 's/^Driver:[[:space:]]*\([^[:space:]]*\).*/\1/p' | head -n 1
}

# The command that installs Docker on this host, or the page that says how.
docker_install_hint() {
	case "$(uname -s 2>/dev/null)" in
	Darwin)
		hint "Install Docker Desktop, which includes buildx: https://docs.docker.com/get-started/get-docker/"
		return
		;;
	MINGW* | MSYS* | CYGWIN*)
		hint "Install Docker Desktop with the WSL 2 backend: https://docs.docker.com/get-started/get-docker/"
		return
		;;
	esac
	os_id="" os_version=""
	if [ -r /etc/os-release ]; then
		os_id=$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"')
		os_version=$(sed -n 's/^VERSION_ID=//p' /etc/os-release | tr -d '"')
	fi
	case "$os_id" in
	amzn)
		if [ "$os_version" = 2 ]; then
			hint "sudo yum install -y docker && sudo systemctl enable --now docker && sudo usermod -aG docker \"\$USER\""
		else
			hint "sudo dnf install -y docker && sudo systemctl enable --now docker && sudo usermod -aG docker \"\$USER\""
		fi
		hint "Then log out and back in so the docker group applies."
		;;
	ubuntu | debian | fedora | rhel | centos)
		hint "Follow https://docs.docker.com/engine/install/$os_id/ (it installs the buildx plugin too),"
		hint "then: sudo usermod -aG docker \"\$USER\" and log out and back in."
		;;
	*)
		hint "Install Docker Engine with the buildx plugin: https://docs.docker.com/engine/install/"
		;;
	esac
}

# Download the pinned buildx release into the user's CLI plugin directory. Returns
# non-zero, having said why, if this host is not one it can install for.
install_buildx() {
	case "$(uname -s 2>/dev/null)" in
	Linux) ;;
	*)
		echo "      buildx is installed with Docker Desktop on this OS; reinstall or update it."
		return 1
		;;
	esac
	case "$(uname -m 2>/dev/null)" in
	x86_64 | amd64) arch=amd64 sha=$BUILDX_SHA256_AMD64 ;;
	aarch64 | arm64) arch=arm64 sha=$BUILDX_SHA256_ARM64 ;;
	*)
		echo "      no pinned buildx binary for $(uname -m); install it from https://github.com/docker/buildx/releases"
		return 1
		;;
	esac
	command -v curl >/dev/null 2>&1 || {
		echo "      curl is not on PATH, so buildx cannot be downloaded"
		return 1
	}
	asset="buildx-v${BUILDX_RELEASE}.linux-${arch}"
	url="https://github.com/docker/buildx/releases/download/v${BUILDX_RELEASE}/${asset}"
	if [ -z "${DOCKER_CONFIG:-}" ] && [ -z "${HOME:-}" ]; then
		echo "      neither DOCKER_CONFIG nor HOME is set, so there is no plugin directory to install into"
		return 1
	fi
	plugin_dir="${DOCKER_CONFIG:-${HOME:-}/.docker}/cli-plugins"
	work=$(mktemp -d) || return 1
	echo "      downloading $url"
	if ! curl -fsSL --retry 3 -o "$work/$asset" "$url"; then
		rm -rf "$work"
		echo "      the download failed"
		return 1
	fi
	if command -v sha256sum >/dev/null 2>&1; then
		got=$(sha256sum "$work/$asset" | awk '{ print $1 }')
	elif command -v shasum >/dev/null 2>&1; then
		got=$(shasum -a 256 "$work/$asset" | awk '{ print $1 }')
	else
		rm -rf "$work"
		echo "      neither sha256sum nor shasum is on PATH, so the download cannot be verified; nothing was installed"
		return 1
	fi
	if [ "$got" != "$sha" ]; then
		rm -rf "$work"
		echo "      the download's SHA-256 is $got, not the pinned $sha; nothing was installed"
		return 1
	fi
	mkdir -p "$plugin_dir" && chmod 0755 "$work/$asset" &&
		mv "$work/$asset" "$plugin_dir/docker-buildx"
	status=$?
	rm -rf "$work"
	[ "$status" -eq 0 ] && echo "      installed buildx $BUILDX_RELEASE into $plugin_dir"
	return "$status"
}

echo "Checking the publish toolchain (mode: $MODE)..."

# -- Docker --------------------------------------------------------------------
daemon=no
if ! command -v docker >/dev/null 2>&1; then
	problem "docker is not on PATH. Publishing builds every Lambda image with it."
	docker_install_hint
elif ! docker info >/dev/null 2>&1; then
	problem "docker is installed but its daemon is not reachable (docker info failed)."
	hint "Start it (sudo systemctl start docker, or open Docker Desktop), and make sure"
	hint "this user may use it (sudo usermod -aG docker \"\$USER\", then log in again)."
else
	daemon=yes
	ok "Docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo '(version unknown)'), daemon reachable"
fi

# -- buildx --------------------------------------------------------------------
if command -v docker >/dev/null 2>&1; then
	buildx_out=$(docker buildx version 2>/dev/null) || buildx_out=""
	client=$(buildx_client_version "$buildx_out")
	if [ -n "$client" ]; then
		ok "buildx $client"
	elif [ "$MODE" = check ]; then
		problem "the docker buildx plugin is not installed. 'make setup-build-tools' installs buildx $BUILDX_RELEASE for this user."
	else
		echo "  … the docker buildx plugin is not installed; installing buildx $BUILDX_RELEASE for this user"
		if install_buildx; then
			buildx_out=$(docker buildx version 2>/dev/null) || buildx_out=""
			client=$(buildx_client_version "$buildx_out")
			if [ -n "$client" ]; then
				ok "buildx $client"
			else
				problem "buildx was installed but docker does not find it; check ${DOCKER_CONFIG:-${HOME:-}/.docker}/cli-plugins."
			fi
		else
			problem "the docker buildx plugin is not installed, and it could not be installed (see above)."
		fi
	fi
fi

# -- The publish builder -------------------------------------------------------
if [ "$daemon" = yes ] && [ -n "${client:-}" ]; then
	if ! docker buildx inspect "$BUILDER" >/dev/null 2>&1; then
		if [ "$MODE" = check ]; then
			echo "  · the docker-container builder '$BUILDER' does not exist yet; 'make setup-build-tools' or the first publish creates it"
			unverified=yes
		else
			set -- --name "$BUILDER" --driver docker-container
			if [ -n "${BUILDKIT_IMAGE:-}" ]; then
				set -- "$@" --driver-opt "image=$BUILDKIT_IMAGE"
			fi
			if docker buildx create "$@" >/dev/null; then
				echo "  … created the docker-container builder '$BUILDER'"
			elif docker buildx inspect "$BUILDER" >/dev/null 2>&1; then
				# Another setup or publish created it between the two calls.
				echo "  … the docker-container builder '$BUILDER' was created concurrently"
			else
				problem "could not create the builder '$BUILDER' (docker buildx create failed)."
			fi
		fi
	fi
	if [ -n "$USER_BUILDKIT_IMAGE" ] && [ "$MODE" != check ]; then
		echo "  · BUILDKIT_IMAGE applies when the builder is created; to switch an existing builder to it, run docker buildx rm $BUILDER first"
	fi
	if docker buildx inspect "$BUILDER" >/dev/null 2>&1; then
		started=yes
		if [ "$MODE" = required ]; then
			# --bootstrap starts the BuildKit container, which is what reports its version.
			inspect_out=$(docker buildx inspect --bootstrap "$BUILDER" 2>/dev/null) || started=no
		else
			inspect_out=$(docker buildx inspect "$BUILDER" 2>/dev/null)
		fi
		driver=$(builder_driver "$inspect_out")
		buildkit=$(buildkit_version "$inspect_out")
		if [ "$started" = no ]; then
			problem "the builder '$BUILDER' did not start (docker buildx inspect --bootstrap failed); a pull of the BuildKit image may have been refused or rate limited. Set BUILDKIT_IMAGE to a mirror if so."
		elif [ "$driver" != docker-container ]; then
			problem "the builder '$BUILDER' uses the '${driver:-unknown}' driver, and publishing needs the docker-container driver; remove it (docker buildx rm $BUILDER) and rerun."
		elif [ -z "$buildkit" ]; then
			ok "builder '$BUILDER' (docker-container; not running, so publish starts it and checks its BuildKit)"
			unverified=yes
		elif version_at_least "$buildkit" "$MIN_BUILDKIT"; then
			ok "builder '$BUILDER' (docker-container, BuildKit $buildkit)"
		else
			problem "the builder '$BUILDER' runs BuildKit $buildkit, older than $MIN_BUILDKIT; remove it (docker buildx rm $BUILDER) and rerun, with BUILDKIT_IMAGE naming a newer image if you use a mirror."
		fi
	fi
fi

# -- arm64 build steps ---------------------------------------------------------
# Two images (the decision-model decider and the Test Set Generator's container) run
# arm64 commands while they build. This is reported, never a problem: where this host
# cannot run them, publish builds them in AWS CodeBuild in the publishing account
# (lib/idp_sdk/idp_sdk/_core/images/remote.py), or IDP_SKIP_DOCKERFILE_IMAGES=1 leaves
# them out.
case "$(uname -m 2>/dev/null)" in
aarch64 | arm64)
	ok "arm64 host: images whose build steps run arm64 code are built natively"
	;;
*)
	if [ "$(head -n 1 /proc/sys/fs/binfmt_misc/qemu-aarch64 2>/dev/null)" = enabled ]; then
		echo "  · QEMU is registered for arm64: images declared qemuSafe build here under emulation;"
	else
		echo "  · this $(uname -m 2>/dev/null) host cannot run arm64 build steps;"
	fi
	echo "    the decision-model decider (and any image not declared qemuSafe) is built by publish"
	echo "    in an AWS CodeBuild arm64 build in your account (--remote-arm64-builder auto|always|never),"
	echo "    which needs CodeBuild, IAM, CloudWatch Logs and S3 staging permissions there; see"
	echo "    docs/deployment.md, and iam-roles/publisher/ for a least-privilege publisher role."
	echo "    IDP_SKIP_DOCKERFILE_IMAGES=1 leaves those images out instead."
	;;
esac

# -- Node, npm and uv ----------------------------------------------------------
if command -v node >/dev/null 2>&1; then
	node_version=$(node --version 2>/dev/null | sed 's/^v//')
	if version_at_least "$node_version" "$MIN_NODE"; then
		ok "Node $node_version"
	else
		problem "Node $node_version is older than $MIN_NODE, which publishing the web UI needs."
		hint "Install Node $MIN_NODE or later: https://nodejs.org/en/download"
	fi
else
	problem "node is not on PATH; publishing builds the web UI with Node $MIN_NODE or later."
	hint "Install it: https://nodejs.org/en/download"
fi
if command -v npm >/dev/null 2>&1; then
	ok "npm $(npm --version 2>/dev/null)"
else
	problem "npm is not on PATH (it ships with Node)."
fi
if command -v uv >/dev/null 2>&1; then
	ok "$(uv --version 2>/dev/null)"
else
	problem "uv is not on PATH; publishing resolves Python dependencies with it."
	hint "Install it: pip install uv, or see https://docs.astral.sh/uv/"
fi

if [ -z "$PROBLEMS" ]; then
	if [ "$unverified" = yes ]; then
		printf '%b✅ The publish toolchain is ready, except that the builder'"'"'s BuildKit version is unverified until it starts (make setup-build-tools starts it and checks it).%b\n' "$GREEN" "$NC"
	else
		printf '%b✅ The publish toolchain is ready.%b\n' "$GREEN" "$NC"
	fi
	exit 0
fi
if [ "$MODE" = auto ]; then
	printf '%b⚠️  The publish toolchain is incomplete:%s%b\n' "$YELLOW" "$PROBLEMS" "$NC"
	printf '%b   Deploying a published template does not need it; idp-cli publish does.%b\n' "$YELLOW" "$NC"
	printf "%b   Fix the above, then run 'make setup-build-tools'.%b\n" "$YELLOW" "$NC"
	exit 0
fi
printf '%bERROR: the publish toolchain is incomplete:%s%b\n' "$RED" "$PROBLEMS" "$NC" >&2
exit 1
