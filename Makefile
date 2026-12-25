# Makefile for code quality and formatting
#
# Run 'make help' to see all available targets.

# Define color codes
RED := \033[0;31m
GREEN := \033[0;32m
YELLOW := \033[1;33m
CYAN := \033[0;36m
BOLD := \033[1m
NC := \033[0m  # No Color

# Virtual environment configuration
VENV_DIR := .venv
# Use the venv python/pip if the venv exists, otherwise fall back to system
ifeq ($(wildcard $(VENV_DIR)/bin/python),)
  PYTHON := $(shell command -v python3 2>/dev/null || pyenv which python 2>/dev/null || echo python)
  PIP := $(shell command -v pip3 2>/dev/null || echo pip)
else
  PYTHON := $(CURDIR)/$(VENV_DIR)/bin/python
  PIP := $(CURDIR)/$(VENV_DIR)/bin/pip
endif

# HERMETIC_AWS / PYTEST_HERMETIC — the AWS environment a CI runner has, stripped
# of everything a developer machine adds. Defined once and shared with
# lib/idp_common_pkg/Makefile, which includes the same file; see the comment there
# for why each source has to be neutralised and which failures it prevents.
include make/hermetic_aws.mk

# idp-cli invocation — uses `python -m idp_cli.cli` so it works whether or not
# the virtualenv is activated (picks up $(PYTHON) which prefers .venv).
IDP_CLI := $(PYTHON) -m idp_cli.cli
# Extension-author CLI (idp_feature_sdk). Used by the seller-side targets.
IDP_FEATURE_CLI := $(PYTHON) -m idp_feature_sdk.cli

# First-party packages that live in THIS repo and are NOT published to PyPI.
#
# SECURITY — dependency confusion: these packages depend on each other by bare
# name (idp_cli_pkg -> "idp-sdk", idp_sdk -> "idp_common"), and those names are
# squatted by third parties on public PyPI. If they are installed one pip
# invocation at a time, pip resolves a not-yet-installed sibling from PyPI and
# silently pulls in the squatted package. Installing them all in a SINGLE pip
# invocation lets pip satisfy those names from the local checkout instead.
# Keep this list complete, and never split it across multiple pip calls.
FIRST_PARTY_EDITABLES := \
	-e "lib/idp_common_pkg[all,dev,test]" \
	-e "lib/idp_sdk[terraform]" \
	-e lib/idp_cli_pkg \
	-e lib/idp_mcp_connector_pkg \
	-e lib/idp_feature_sdk

##@ General
.PHONY: help
help: ## Show this help message
	@echo ""
	@echo "Usage: make [target]"
	@echo ""
	@awk 'BEGIN {FS = ":.*##"; section=""} \
		/^##@/ { section=substr($$0, 5); next } \
		/^[a-zA-Z0-9_-]+:.*?## / { \
			if (section != "" && section != last_section) { \
				printf "\n  \033[1m%s\033[0m\n", section; \
				last_section = section \
			}; \
			printf "  \033[36m%-25s\033[0m %s\n", $$1, $$2 \
		}' $(MAKEFILE_LIST)
	@echo ""

# Default target - run both lint and test
.DEFAULT_GOAL := all
all: lint test ## Run lint + test (default)

# lib/idp_common_pkg/uv.lock, as a constraints file. Without it the install
# resolved every dependency afresh against the index, so CI tested a different
# dependency set from the one the lock records — and the one Dependabot bumps and
# `make dep-audit` audits. Measured on a fresh environment built with each CI's
# recipe: about half of the packages present in both the environment and the lock
# were at a version other than the locked one; constrained to this export, none
# were (#1707).
#
# Constraints rather than `uv sync`: the lock is idp_common_pkg's alone, while CI
# installs all five first-party packages into one environment in one pass. A
# constraint pins a package only if something asks for it, so the extras each CI
# selects still decide WHAT is installed and the lock decides AT WHICH VERSION.
# A package only the other four first-party packages require would therefore not
# be pinned at all, so idp_common_pkg's `first-party-siblings` dependency group
# names those and the lock records them too; scripts/tests/test_ci_gate_parity.py
# fails on a first-party requirement the lock does not record (#1729).
#
# --locked, not --frozen: --frozen exports whatever the lock holds even when
# pyproject.toml has moved on, so a dependency added without re-locking would be
# left out of the constraints and resolve from the index with every check green.
# --locked refuses a lock that no longer matches pyproject.toml; the remedy is
# `uv lock` in lib/idp_common_pkg. Every extra and group is exported because a
# constraint that nothing requests has no effect.
#
# ⚠️ This makes CI test the LOCKED versions. What is deployed does not use the
# lock: the Lambda requirements and layers that publish.py builds resolve
# against the index when they are built. So CI is now faithful to the lock, which
# is what Dependabot bumps and `make dep-audit` audits, and not to a deployed
# artifact. Closing that gap means building the artifacts from the lock too, which
# is a separate change.
#
# Overridable, and both CI configs set it, so each passes the same file to `-c`.
LOCK_CONSTRAINTS ?= $(CURDIR)/build/lock-constraints/idp_common_pkg.txt

.PHONY: lock-constraints
lock-constraints: ## Export lib/idp_common_pkg/uv.lock as a pip constraints file (needs uv)
	@command -v uv >/dev/null 2>&1 || { \
		echo -e "$(RED)ERROR: uv is required to read lib/idp_common_pkg/uv.lock, which make setup, make setup-venv and CI install against. Install it with pip install uv, or see https://docs.astral.sh/uv/.$(NC)"; \
		exit 1; }
	@mkdir -p "$(dir $(LOCK_CONSTRAINTS))"
	uv export --locked --project lib/idp_common_pkg --all-extras --all-groups \
		--no-emit-project --no-hashes --quiet --output-file "$(LOCK_CONSTRAINTS)"

##@ Setup
.PHONY: install-first-party
install-first-party: lock-constraints ## Install ALL first-party packages in ONE pip pass, constrained to uv.lock (CI: make install-first-party PIP="uv pip")
	@# ONE invocation, deliberately — see the dependency-confusion note on
	@# FIRST_PARTY_EDITABLES above. Splitting this lets pip resolve a
	@# not-yet-installed sibling ("idp-sdk", "idp_common") from public PyPI, where
	@# those names are squatted by third parties.
	@#
	@# PIP is overridable because CI builds its venv with `uv venv`, which does not
	@# install pip into it; CI passes PIP="uv pip".
	@#
	@# -c: the versions come from lib/idp_common_pkg/uv.lock — see LOCK_CONSTRAINTS.
	$(PIP) install -c "$(LOCK_CONSTRAINTS)" $(FIRST_PARTY_EDITABLES)
	@# Fails if any first-party package resolved from PyPI rather than the checkout.
	$(PYTHON) scripts/check_first_party_deps.py

setup: lock-constraints ## Install all packages into current Python environment (no venv), constrained to uv.lock
	@# Always use the current shell's pip, ignoring .venv even if it exists.
	@# Every package install takes -c $(LOCK_CONSTRAINTS), the same lock export both
	@# CIs install against, so a local environment holds the versions CI tests
	@# (#1729). Only pip's own upgrade is unconstrained: it is the installer, not
	@# part of the environment under test.
	@SETUP_PIP=$$(python3 -m pip --version >/dev/null 2>&1 && echo "python3 -m pip" || echo "pip3"); \
	SETUP_PYTHON=$$(command -v python3 2>/dev/null || echo python); \
	echo "Installing packages into current Python environment..."; \
	echo "Python: $$($$SETUP_PYTHON --version) at $$(which $$SETUP_PYTHON)"; \
	echo "Pip: $$SETUP_PIP"; \
	echo ""; \
	echo "Upgrading pip..."; \
	$$SETUP_PIP install --upgrade pip && \
	echo "Installing all first-party packages (single resolution pass)..." && \
	$$SETUP_PIP install -c "$(LOCK_CONSTRAINTS)" $(FIRST_PARTY_EDITABLES) && \
	echo "Verifying first-party packages resolved locally (not from PyPI)..." && \
	$$SETUP_PYTHON scripts/check_first_party_deps.py && \
	echo "Installing capacity planning test dependencies..." && \
	$$SETUP_PIP install -c "$(LOCK_CONSTRAINTS)" -r src/lambda/calculate_capacity/requirements-test.txt && \
	echo "Installing cfn-lint for CloudFormation template validation..." && \
	$$SETUP_PIP install -c "$(LOCK_CONSTRAINTS)" cfn-lint==$(CFN_LINT_VERSION) && \
	echo "Installing the pinned ruff for the lint gates..." && \
	$$SETUP_PIP install -c "$(LOCK_CONSTRAINTS)" ruff==$(RUFF_VERSION) && \
	echo "" && \
	echo -e "$(GREEN)✅ Setup complete! idp_common, idp-cli, idp_sdk, idp_mcp_connector, idp_feature_sdk, and test dependencies are now installed.$(NC)" && \
	echo -e "$(YELLOW)   Tip: Use 'make setup-venv' instead to install into an isolated virtual environment.$(NC)"
	@# The Node side (src/ui, docs-site, basedpyright) when Node is available; a
	@# visible warning otherwise. Deploy-only users need no Node, so this never fails
	@# the target. `make setup-node` is the strict form.
	@scripts/setup_node.sh auto
	@# The publish toolchain (Docker, buildx, the idp-publish builder, Node, uv):
	@# installs the user-level buildx plugin and creates the builder, and otherwise
	@# prints the install command. Deploy-only users need none of it, so this never
	@# fails the target either. `make setup-build-tools` is the strict form.
	@scripts/setup_build_tools.sh auto

setup-venv: lock-constraints ## Create .venv and install all packages into it, constrained to uv.lock
	@echo "Creating virtual environment in $(VENV_DIR)..."
	@# The first-party packages declare requires-python ">=3.12,<3.14", so the base
	@# interpreter is the first SUPPORTED one found, not merely the first `python3`
	@# on PATH: on a host whose `python3` is 3.9, a venv built from it fails much
	@# later with "No matching distribution found for setuptools>=84.1.0", which
	@# names a build dependency rather than the interpreter. An existing .venv on an
	@# unsupported interpreter is rebuilt (--clear), because `python -m venv` on an
	@# existing directory keeps its old interpreter.
	@BASE_PYTHON=""; \
	for c in "$$(pyenv which python 2>/dev/null)" "$$(command -v python3.13 2>/dev/null)" "$$(command -v python3.12 2>/dev/null)" "$$(command -v python3 2>/dev/null)"; do \
		[ -n "$$c" ] || continue; \
		if "$$c" -c 'import sys; sys.exit(0 if (3, 12) <= sys.version_info[:2] < (3, 14) else 1)' 2>/dev/null; then BASE_PYTHON="$$c"; break; fi; \
	done; \
	if [ -z "$$BASE_PYTHON" ]; then \
		echo -e "$(RED)ERROR: no Python 3.12 or 3.13 found (checked pyenv, python3.13, python3.12, python3$$(command -v python3 >/dev/null && echo " = $$(python3 --version 2>&1)")). Install one first.$(NC)"; \
		exit 1; \
	fi; \
	echo "Using base Python: $$BASE_PYTHON ($$($$BASE_PYTHON --version))"; \
	CLEAR=""; \
	if [ -x $(VENV_DIR)/bin/python ] && ! $(VENV_DIR)/bin/python -c 'import sys; sys.exit(0 if (3, 12) <= sys.version_info[:2] < (3, 14) else 1)' 2>/dev/null; then \
		echo "Existing $(VENV_DIR) uses $$($(VENV_DIR)/bin/python --version 2>&1), which is unsupported; rebuilding it."; \
		CLEAR="--clear"; \
	fi; \
	$$BASE_PYTHON -m venv $$CLEAR $(VENV_DIR)
	@echo "Upgrading pip..."
	$(VENV_DIR)/bin/pip install --upgrade pip
	@echo "Installing all first-party packages (single resolution pass)..."
	@# -c on every package install, as in `setup` above (#1729).
	$(VENV_DIR)/bin/pip install -c "$(LOCK_CONSTRAINTS)" $(FIRST_PARTY_EDITABLES)
	@echo "Verifying first-party packages resolved locally (not from PyPI)..."
	$(VENV_DIR)/bin/python scripts/check_first_party_deps.py
	@echo "Installing capacity planning test dependencies..."
	$(VENV_DIR)/bin/pip install -c "$(LOCK_CONSTRAINTS)" -r src/lambda/calculate_capacity/requirements-test.txt
	@echo "Installing cfn-lint for CloudFormation template validation..."
	$(VENV_DIR)/bin/pip install -c "$(LOCK_CONSTRAINTS)" cfn-lint==$(CFN_LINT_VERSION)
	@# lib/idp_common_pkg declares ruff as a RANGE (>=0.14.0,<0.16), so the pass
	@# above resolves to whatever the newest matching release is on the day. This
	@# narrows it to the exact version CI runs — see RUFF_VERSION.
	@echo "Installing the pinned ruff for the lint gates..."
	$(VENV_DIR)/bin/pip install -c "$(LOCK_CONSTRAINTS)" ruff==$(RUFF_VERSION)
	@echo ""
	@echo -e "$(GREEN)✅ Setup complete! Virtual environment created at $(VENV_DIR)$(NC)"
	@echo -e "$(GREEN)   idp_common, idp-cli, idp_sdk, idp_mcp_connector, idp_feature_sdk, and test dependencies are now installed.$(NC)"
	@# This message used to say only that "all make targets will automatically use
	@# .venv/bin/python", which is true of PYTHON/PIP but NOT of the lint and
	@# type-check recipes: those invoke `ruff`, `cfn-lint` and `basedpyright` as
	@# bare commands, and nothing here puts $(VENV_DIR)/bin on PATH. Reading the
	@# old wording as "nothing further is needed" is how CONTRIBUTING.md came to
	@# document a setup sequence that fails with `ruff: No such file or directory`.
	@# The Node step runs before the activation reminder, so the reminder is the
	@# last thing printed: printed first, it scrolled away under the npm output.
	@# setup_node.sh and setup_build_tools.sh exit 0 in auto mode even when
	@# something is missing.
	@scripts/setup_node.sh auto
	@scripts/setup_build_tools.sh auto
	@echo ""
	@echo -e "$(YELLOW)   'make' targets that go through \$$(PYTHON)/\$$(PIP) will use $(VENV_DIR)/bin automatically.$(NC)"
	@echo -e "$(YELLOW)   The lint gates call 'ruff' and 'cfn-lint' as bare commands, so they need$(NC)"
	@echo -e "$(YELLOW)   $(VENV_DIR)/bin on PATH; without activation 'make ruff-lint' fails with Error 127.$(NC)"
	@echo -e "$(YELLOW)   ACTIVATE IT ANYWAY: source $(VENV_DIR)/bin/activate$(NC)"

setup-node: ## Install src/ui and docs-site npm dependencies from their lockfiles, plus basedpyright (needs Node 26+; fails on any error)
	@scripts/setup_node.sh required

setup-build-tools: ## Check the publish toolchain (Docker, buildx, BuildKit 0.13+, Node 26+, uv), install the buildx plugin for this user and create the idp-publish builder; fails if anything is missing
	@scripts/setup_build_tools.sh required

check-build-tools: ## Report the publish toolchain and its versions without installing or creating anything; fails if anything is missing
	@scripts/setup_build_tools.sh check

##@ Code Quality
lint: ruff-lint format check-lint-debt check-arn-partitions check-account-ids check-filtered-scans check-data-plane-tags check-retired-services check-threat-model-currency check-markdown-links solution-profile-check validate-buildspec cfn-lint ui-lint check-ui-i18n-catalog check-ui-string-debt codegen-check ## Run all linting (ruff, format, ARN checks, account-id scan, filtered scans, retired-service docs, threat-model currency, Markdown links, buildspec, UI, then the UI message catalog and string debt, codegen). Use FORCE=1 to force UI lint re-run despite checksum match.
fastlint: ruff-lint format check-lint-debt check-ui-i18n-catalog check-ui-string-debt check-arn-partitions check-account-ids check-filtered-scans check-data-plane-tags check-retired-services check-threat-model-currency check-markdown-links solution-profile-check validate-buildspec ## Quick lint: lint without ui-lint, cfn-lint and codegen-check. The two UI i18n gates still run when src/ui/node_modules exists; without it they print a visible SKIP (not a pass)

# Pin the linter, for the same reason spelled out at CFN_LINT_VERSION below: an
# UNPINNED tool on a blocking gate is the one realistic way this red-lines the
# branch with no code change. ruff ships new rules often, promotes checks to
# ERROR class, and changes `ruff format` output between releases — and a
# formatting change arrives as a diff on a file nobody touched rather than as an
# error, which is the hardest shape to triage. ruff 0.16 began formatting Python
# code blocks inside Markdown, failing `ruff format --check` on ~49 README and
# skill-file snippets; that is what the <0.16 cap in
# lib/idp_common_pkg/pyproject.toml is holding off, and this pin is the exact
# version inside that range the tree is formatted against.
#
# This is the SINGLE SOURCE OF TRUTH for the ruff version. Both CI configs
# install this exact version, `make setup` and `make setup-venv` install it, and
# scripts/check_lint_debt.py reads it from here so that a finding-count mismatch
# measured under a different ruff says so instead of looking like a code change.
# scripts/tests/test_ci_gate_parity.py fails if any of those drift from this.
RUFF_VERSION := 0.15.13

# `make setup` and `make setup-venv` install RUFF_VERSION exactly, so an
# environment built through this Makefile runs the pinned linter rather than
# whatever the pyproject range happens to resolve to today.
#
# The recipes below still invoke `ruff` as a BARE command, and that is a
# decision rather than an oversight. `$(VENV_DIR)/bin/ruff` does not exist in a
# linked git worktree — a worktree has no .venv of its own, so `ruff` resolves
# through PATH to the main checkout's — and does not exist at all after `make
# setup`, which installs into the ambient environment. Hardcoding the venv path
# would hard-fail both. So the pin is CONSTRUCTED at install time, ASSERTED by
# test, and REPORTED rather than enforced at invocation: the remedy for a
# mismatch is a network install, and a lint gate that cannot run offline is a
# worse problem than one that measured a near neighbour and said so. `cfn-lint`
# has the same bare-command property.
define ruff_version_note
@RUNNING=$$(ruff --version 2>/dev/null | awk '{print $$2}'); \
if [ -n "$$RUNNING" ] && [ "$$RUNNING" != "$(RUFF_VERSION)" ]; then \
echo -e "$(YELLOW)⚠️  ruff $$RUNNING is first on PATH, but this repo pins ruff $(RUFF_VERSION) (RUFF_VERSION in the Makefile).$(NC)"; \
echo -e "$(YELLOW)   Findings and formatting are both properties of the linter version, so this run may not match CI.$(NC)"; \
echo -e "$(YELLOW)   Align it with: pip install 'ruff==$(RUFF_VERSION)'$(NC)"; \
fi
endef

ruff-lint: ## Run ruff linting with auto-fix
	$(ruff_version_note)
	ruff check --fix

format: ## Format Python code with ruff
	$(ruff_version_note)
	ruff format

lint-cicd: ## CI/CD lint — checks only, no modifications
	@echo "Running code quality checks..."
	$(ruff_version_note)
	@if ! ruff check; then \
		echo -e "$(RED)ERROR: Ruff linting failed!$(NC)"; \
		echo -e "$(YELLOW)Please run 'make ruff-lint' locally to fix these issues.$(NC)"; \
		exit 1; \
	fi
	@if ! ruff format --check; then \
		echo -e "$(RED)ERROR: Code formatting check failed!$(NC)"; \
		echo -e "$(YELLOW)Please run 'make format' locally to fix these issues.$(NC)"; \
		exit 1; \
	fi; \
	echo "All checks passed!"
	@# The two ruff invocations above are only as strong as what they are
	@# allowed to read. This asserts the exclusion baseline they honour is still
	@# the one that was measured -- see issue #975.
	@if ! make check-lint-debt; then \
		echo -e "$(RED)ERROR: ruff exclusion baseline is out of date$(NC)"; \
		echo -e "$(YELLOW)Run 'python3 scripts/check_lint_debt.py --write' after fixing the findings.$(NC)"; \
		exit 1; \
	fi
	@echo "Frontend checks"
	@# UI_LINT_NO_SKIP=1 is load-bearing here. `ui-lint` caches on a checksum of
	@# src/ui, and this target reported overall success on a warm local tree
	@# without having run eslint or tsc at all (issue #1152). CI never hits the
	@# skip — `.checksum` is gitignored, so a fresh checkout has no stored hash —
	@# which is precisely why the CI-equivalent target must not be able to either:
	@# the one gate in this set whose green mark could mean nothing is the one
	@# people read when the Actions queue is slow. `lint` and `fastlint` keep the
	@# cache, since iteration latency is what it was added for.
	@if ! make ui-lint UI_LINT_NO_SKIP=1; then \
		echo -e "$(RED)ERROR: UI lint failed$(NC)"; \
		exit 1; \
	fi
	@# After ui-lint, which installed src/ui/node_modules: the extraction it replays
	@# needs them, and in CI their absence is an error rather than a skip.
	@if ! make check-ui-i18n-catalog; then \
		echo -e "$(RED)ERROR: UI message catalog check failed (see issue #1770)$(NC)"; \
		exit 1; \
	fi
	@# Same node_modules, same CI rule: the string-debt ratchet counts the UI's
	@# hardcoded user-facing strings per file and fails when a file gains one.
	@if ! make check-ui-string-debt; then \
		echo -e "$(RED)ERROR: UI string-debt ratchet failed: a file gained a hardcoded user-facing string (see issue #1770)$(NC)"; \
		exit 1; \
	fi

	@# ui-build-only (vite build, NO lint/typecheck) — ui-lint above already ran
	@# eslint + tsc, so the default `ui-build` would redundantly run them again.
	@if ! make ui-build-only; then \
		echo -e "$(RED)ERROR: UI build failed$(NC)"; \
		exit 1; \
	fi

	@if ! make codegen-check; then \
		echo -e "$(RED)ERROR: GraphQL codegen check failed$(NC)"; \
		exit 1; \
	fi

	@# validate-buildspec and cfn-lint were in `lint`/`fastlint` but NOT here, so
	@# neither CI ran them — the same gap this target exists to prevent.
	@if ! make validate-buildspec; then \
		echo -e "$(RED)ERROR: buildspec validation failed$(NC)"; \
		exit 1; \
	fi
	@if ! make cfn-lint; then \
		echo -e "$(RED)ERROR: CloudFormation template validation failed$(NC)"; \
		exit 1; \
	fi
	@echo "GovCloud ARN partition check"
	@if ! make check-arn-partitions; then \
		echo -e "$(RED)ERROR: Hardcoded ARN partitions/service principals found (breaks GovCloud)$(NC)"; \
		exit 1; \
	fi

	@echo "Committed AWS account id check"
	@if ! make check-account-ids; then \
		echo -e "$(RED)ERROR: a private AWS account id is committed in a tracked file (see issue #1067)$(NC)"; \
		exit 1; \
	fi

	@echo "DynamoDB filtered-scan pagination check"
	@if ! make check-filtered-scans; then \
		echo -e "$(RED)ERROR: Filtered DynamoDB scan(s) cannot see all their matches (see issue #599)$(NC)"; \
		exit 1; \
	fi

	@echo "Data-plane Lambda tag check"
	@if ! make check-data-plane-tags; then \
		echo -e "$(RED)ERROR: Data-plane Lambda tag check failed (see docs/reporting-sql-layer.md §10.3)$(NC)"; \
		exit 1; \
	fi

	@echo "Solution profile check"
	@if ! make solution-profile-check; then \
		echo -e "$(RED)ERROR: the solution profile in solution-profile/ is invalid or behind the code (see docs/solution-profile.md)$(NC)"; \
		exit 1; \
	fi

	@echo "Retired-service documentation check"
	@if ! make check-retired-services; then \
		echo -e "$(RED)ERROR: Documentation presents a retired service as part of the current architecture (see issue #929)$(NC)"; \
		exit 1; \
	fi

	@echo "Threat model currency check"
	@if ! make check-threat-model-currency; then \
		echo -e "$(RED)ERROR: Threat model currency check failed (see security/threat-modeling/README.md)$(NC)"; \
		exit 1; \
	fi

	@echo "Markdown link check"
	@if ! make check-markdown-links; then \
		echo -e "$(RED)ERROR: A Markdown link does not resolve (see issue #1068)$(NC)"; \
		exit 1; \
	fi

	@echo -e "$(GREEN)All code quality checks passed!$(NC)"

coverage: ## Re-measure idp_common and print its table, worst-covered first (other trees: coverage-all)
	@$(MAKE) --no-print-directory -C lib/idp_common_pkg test-cicd SKIP_INSTALL=1 COV_FLOOR= >/dev/null 2>&1 || true
	@python3 scripts/coverage_table.py $(COVERAGE_ARGS)

coverage-table: ## Print a tree's table from the last run, without re-measuring (COVERAGE_ARGS=--tree=NAME)
	@python3 scripts/coverage_table.py $(COVERAGE_ARGS)

coverage-all: ## Measure EVERY tree the registry names and print each one's figure
	@python3 scripts/coverage_all.py $(COVERAGE_ARGS)

# What both CIs run, and the reason the ratchet can now reach more than one tree.
# Before this, the only report either CI produced was lib/idp_common_pkg's, so
# check_coverage_debt reported EIGHT of its nine trees as "not checked (no report
# from this run)" and exited 0 -- an advisory-but-passing gate over the trees where
# coverage had actually been lost, including this repository's own hook guards
# (issue #1256).
#
# Two things keep the added wall clock down, and neither is a cache:
#   --jobs   measures trees concurrently, and it has to be concurrency ACROSS trees
#            because a tree may decline xdist: Tree.serial records that, per entry,
#            with the measurement. It is NOT a claim that a suite cannot be
#            parallelised -- `scripts` carried the flag on that belief and lost it
#            when the figures turned out identical per file, serial against the
#            worker count CI gives it. The job therefore costs its slowest tree
#            rather than the sum, and which tree that is moves; measure rather than
#            reading a figure here.
#   --skip   by default leaves out the one tree an earlier CI step already measured
#            (idp_common). The ratchet step below still requires it BY NAME, so
#            dropping the wrong tree here turns the gate red rather than quietly
#            narrowing it. GitHub's unit_tests also skips `scripts`, which its
#            scripts_coverage job measures and ratchets instead; the ratchet there passes
#            --measured-elsewhere scripts, and test_coverage_debt.py's cross-job
#            closure test asserts the other job requires it.
COVERAGE_CICD_JOBS ?= 4
COVERAGE_CICD_SKIP ?= --skip idp_common
coverage-all-cicd: ## Produce a coverage report for every tree except those an earlier step measured, trees run concurrently
	@python3 scripts/coverage_all.py --jobs $(COVERAGE_CICD_JOBS) --fail-on-empty $(COVERAGE_CICD_SKIP) $(COVERAGE_ARGS)

coverage-summary: ## Print the recorded per-tree figures, without measuring anything
	@python3 scripts/check_coverage_debt.py --summary

# Deliberately NOT a prerequisite of `lint` or `fastlint`: it reads the coverage
# report that `make test-cicd -C lib/idp_common_pkg` writes, and the lint targets
# never build one. Wired there it would find no report and refuse (exit 2), red-lining
# every lint run for a condition the lint targets themselves cause.
# Both CI configurations invoke it immediately after the test step instead. GitLab
# passes no arguments; GitHub, which splits the coverage trees across two jobs, passes
# --measured-elsewhere in one and reaches this bare target with --require-tree in the
# other (see test_every_tree_is_measured_and_ratcheted_by_some_github_job). Neither
# needs more than that: with no usable report the gate refuses rather than reporting
# success, for every caller (#1190). CHECK_COVERAGE_DEBT_ARGS is how a caller that knows
# which tree it just measured adds `--require-tree=<name>` and gets a failure that names
# the tree instead of one that says only that nothing was checked.
CHECK_COVERAGE_DEBT_ARGS ?=
check-coverage-debt: ## Ratchet per-file coverage across every registered tree: fail if a file loses coverage, or a new module arrives unratcheted
	@python3 scripts/check_coverage_debt.py $(CHECK_COVERAGE_DEBT_ARGS)

# The CI form. `--require-all-trees` is the difference and it is not cosmetic: with no
# argument this gate NAMES an unmeasured tree and exits 0, so the eight trees CI never
# measured were reported and passed for as long as that was the arrangement. Requiring
# every tree turns a missing report into a red mark that names the tree. The required
# list is derived from TREES inside the script, so adding a Tree cannot leave it behind
# and no Makefile or CI config holds a second copy of the registry's names.
check-coverage-debt-cicd: ## The ratchet, failing by name if ANY registry tree has no report from this run
	@python3 scripts/check_coverage_debt.py --require-all-trees $(CHECK_COVERAGE_DEBT_ARGS)

check-lint-debt: ## Ratchet ruff's per-file exclusions: fail if an excluded file gains a finding, or is now clean (issue #975)
	@# ruff.toml used to exclude five BARE directory names, which match at any
	@# path depth, so 442 of 1230 tracked .py files were read by neither the
	@# linter nor the formatter. The exclusions are now per-file and generated;
	@# this re-measures them with the exclusions bypassed so a listed file cannot
	@# quietly accumulate more. Regenerate with --write after fixing findings.
	@$(PYTHON) scripts/check_lint_debt.py || \
		(echo -e "$(RED)ERROR: ruff exclusion baseline is out of date (see issue #975)$(NC)" && exit 1)

check-ui-i18n-catalog: ## Fail if src/ui/src/i18n/en.json is stale against the UI's messages, or a translation catalog would fail the UI build or holds a stale entry, whose English changed after it was translated (issues #1770, #2080)
	@# Check-only: re-extracts into a temp file and diffs; `make ui-i18n-extract` is
	@# the writer. Off CI without src/ui/node_modules it prints a SKIP (not a pass);
	@# in CI that is an error. It runs a node tool out of src/ui/node_modules, so it
	@# takes the same lock as the UI targets (issue #1447).
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/check_ui_i18n_catalog.py' || \
		(echo -e "$(RED)ERROR: UI message catalog check failed (see issue #1770)$(NC)" && exit 1)

check-ui-string-debt: ## Ratchet the UI's hardcoded user-facing strings: fail if a file gains one, an unlisted file has any, or the baseline is stale (issue #1770)
	@# src/ui/eslint.i18n.config.js is the counting rule (eslint-plugin-i18next, kept
	@# out of the UI's lint script); scripts/ui_string_debt.json pins the count per
	@# file and may only shrink — `python3 scripts/check_ui_string_debt.py --write`
	@# re-records it after a file is converted. Off CI without src/ui/node_modules it
	@# prints a SKIP (not a pass); in CI that is an error. It runs eslint out of
	@# src/ui/node_modules, so it takes the same lock as the UI targets (issue #1447).
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/check_ui_string_debt.py' || \
		(echo -e "$(RED)ERROR: UI string-debt ratchet failed (see issue #1770)$(NC)" && exit 1)

check-account-ids: ## Fail if a private AWS account id is committed in a tracked file's contents (issue #1067)
	@# The PreToolUse hook scripts/hooks/check_commit_text.py inspects the COMMAND
	@# text of a commit or a PR creation. A 12-digit id inside a file never appears
	@# there, so no pattern could have caught the 175 occurrences this gate was
	@# written for. This one reads the files instead.
	@$(PYTHON) scripts/check_account_ids.py || \
		(echo -e "$(RED)ERROR: an unaccounted AWS account id is committed in a tracked file!$(NC)" && exit 1)

check-filtered-scans: ## Check for DynamoDB filtered Scans that can't see all matches (issue #599)
	@$(PYTHON) scripts/check_filtered_scans.py || \
		(echo -e "$(RED)ERROR: Unpaginated filtered DynamoDB scan(s) found!$(NC)" && exit 1)

check-data-plane-tags: ## Enforce idp:plane=data on the whitelisted data-plane Lambdas (see docs/reporting-sql-layer.md §10.3)
	@$(PYTHON) scripts/check_data_plane_tags.py || \
		(echo -e "$(RED)ERROR: Data-plane Lambda tag check failed!$(NC)" && exit 1)

check-threat-model-currency: ## Fail if security/threat-modeling/ is >1 release behind VERSION, its export is stale, or a document's stated counts disagree with the export
	@$(PYTHON) scripts/check_threat_model_currency.py || \
		(echo -e "$(RED)ERROR: Threat model is overdue for re-review!$(NC)" && exit 1)
	@# The Threat Composer export is generated from the Markdown corpus. It fell
	@# silently out of sync before (an added threat with no STATUS entry made it
	@# unbuildable), so the same target verifies it rebuilds byte-identical.
	@#
	@# --check ALSO reads the corpus's prose tallies back and compares them with the
	@# generated ones. The export is where the counts are computed and a dozen
	@# documents restate them, and nothing compared the two: the export carried 99
	@# threats while four documents said 98, and three were a release behind on the
	@# status tally. Every one of those was written by someone who had just read the
	@# generated numbers, which is why this has to be a gate and not a habit.
	@$(PYTHON) security/threat-modeling/scripts/build_threat_model.py --check || \
		(echo -e "$(RED)ERROR: threat-model.tc.json is stale, or a document's counts disagree with it$(NC)" && \
		 echo -e "$(YELLOW)  regenerate: python3 security/threat-modeling/scripts/build_threat_model.py$(NC)" && \
		 echo -e "$(YELLOW)  a count mismatch is fixed in the DOCUMENT, not the export$(NC)" && exit 1)

check-markdown-links: ## Resolve every relative Markdown link, anchor, and published-page target offline (issue #1068)
	@# Discovery is `git ls-files '*.md'` at run time, not a glob list: the glob
	@# list in the template gates missed five directories, and a docs gate that
	@# reads only docs/ misses the CHANGELOG, every README under nested/ and
	@# feature-platform/, and the skill files. External http(s) URLs are never
	@# fetched -- a blocking gate must not depend on egress.
	@$(PYTHON) scripts/check_markdown_links.py || \
		(echo -e "$(RED)ERROR: broken Markdown link(s) found!$(NC)" && exit 1)

check-retired-services: ## Fail if documentation presents a retired service (AppSync) as current (issue #929)
	@$(PYTHON) scripts/sdlc/check_retired_services.py || \
		(echo -e "$(RED)ERROR: Retired-service documentation check failed!$(NC)" && exit 1)

# The solution profile (solution-profile/, docs/solution-profile.md): the vendored
# reference validator, then cross-checks that fail when the code gains a hook point,
# preset, file format, selectable model or launch Region the profile does not cover.
# The contract's release rules (reviewed_for_version == version, a changes.yaml entry
# for it) apply automatically when VERSION is a final X.Y.Z, or with
# SOLUTION_PROFILE_RELEASE=1. The asset is built by `solution-profile-build`
# (under Version Management), which the release workflow runs.
solution-profile-check: ## Validate solution-profile/ against its contract and cross-check it with the code
	@$(PYTHON) scripts/check_solution_profile.py || \
		(echo -e "$(RED)ERROR: solution profile check failed!$(NC)" && exit 1)

# Discovered from `git ls-files` rather than listed. The previous
# `patterns/*/buildspec.yml` glob read ONE of the four buildspec files in the tree,
# and of the three it skipped, two (`buildspec-bda.yml`, `buildspec-pipeline.yml`)
# carried the #1310 defect while the data generator's former in-account buildspec
# had no loop at all. Note the glob DID read the file #1310 was filed against, so
# widening discovery is not the diagnosis for #1310 -- the absence of a rule was.
# What it buys is that the next buildspec is covered without being listed.
#
# ⚠️ Discovery is by FILENAME, where `check-arn-partitions` and `cfn-lint` share a
# CONTENT-based discovery (anything declaring `AWSTemplateFormatVersion`). A
# buildspec does have an equivalent marker -- a top-level `version: 0.1|0.2` plus
# `phases:`, the pair `validate_buildspec.py` itself requires -- so this is a
# weaker rule than those two by choice of expedience, not for want of a marker. A
# `ui-buildspec.yml`, or a `BuildSpec` property pointed at some other filename,
# would not be read. `test_every_tracked_buildspec_is_handed_to_the_gate` derives
# the universe by content and fails if the two definitions ever disagree, so the
# gap is measured rather than assumed. What IS shared with those two gates is the
# empty-set contract below: a discovery that stops working is a red gate rather
# than a green one.
BUILDSPEC_FILES = $(shell git ls-files | grep -E '(^|/)buildspec[^/]*\.ya?ml$$')

validate-buildspec: ## Validate AWS CodeBuild buildspec files (all of them, discovered)
	@echo "Validating buildspec files..."
	@# Every CodeBuild build is gone (images and the web UI are built at publish
	@# time), so the tree may track no buildspec at all. An empty set is reported
	@# rather than refused; scripts/sdlc/tests/test_validate_buildspec_fail_fast.py
	@# still fails if any tracked file is a buildspec by content and this glob
	@# misses it, which is the discovery failure the refusal guarded against.
	@if [ -z "$(BUILDSPEC_FILES)" ]; then \
		echo "No buildspec file is tracked; nothing to validate."; \
	else \
		$(PYTHON) scripts/sdlc/validate_buildspec.py $(BUILDSPEC_FILES) || \
			(echo -e "$(RED)ERROR: Buildspec validation failed!$(NC)" && exit 1); \
		echo -e "$(GREEN)✅ All buildspec files are valid!$(NC)"; \
	fi

# Lines the ARN-partition gate does NOT flag, each with its reason. Entries are
# `<path>:<line-pattern>`, the same shape scripts/sdlc/retired_services.json uses,
# so a file can be PARTLY exempt. A bare `<path>` (or `<path>/` prefix) still works
# and skips the whole file, but prefer the per-line form: this is never a per-RULE
# exemption, and it should not be a per-DIRECTORY one either.
#
# Why per line. This used to read `scripts/sdlc/cfn/` — one directory entry, one
# reason, four templates — justified on the ground that the SDLC pipeline templates
# "name a commercial cross-account principal that has no counterpart in another
# partition". Measured with this gate's own greps, that was true of 2 lines out of
# the 51 the entry hid: one template contained no ARN at all, and the other 49 were
# own-account or AWS-managed ARNs and service principals that simply needed
# parameterising, which they now have. The premise was a property of two lines and
# was attached to a directory, so reading it in aggregate ("do these deploy only in
# the commercial account?" — yes) confirmed it while it shielded 49 fixable
# findings. Naming the lines makes the mismatch impossible to write down.
#
#   scripts/sdlc/cfn/credential-vendor.yml:gitlab-runners-prod — three statements
#     (two on GitLabRole, one on GitLabReviewRole) trust a named role in the
#     commercial CI account that owns this pipeline.
#     Cross-partition IAM trust does not exist, so `arn:${AWS::Partition}:` here
#     would render an ARN naming a GovCloud account that is not the one meant.
#
#   scripts/sdlc/cfn/github-oidc-review-role.yml:sts.amazon — two lines carry the
#     literal `sts.amazonaws.com`: the OIDC provider's ClientIdList and the `aud`
#     condition on the role's trust policy, which must agree. That string is an
#     OpenID Connect AUDIENCE CLAIM, not an endpoint — nothing resolves it as a
#     hostname, GitHub mints the token with it as an opaque value, and
#     `aws-actions/configure-aws-credentials` requests it verbatim in every
#     partition. `${AWS::URLSuffix}` would render an audience GitHub never issues,
#     so the gate's suggested fix is the one thing that breaks it.
#     ⚠️ The pattern is spelled `sts.amazon` rather than `sts.amazonaws.com`
#     because test_no_exemption_hides_more_lines_than_a_reason_can_cover rejects a
#     line pattern that CONTAINS the gate's own `.amazonaws.com` needle — such a
#     pattern would hide every finding in the file, which is the thing that ratchet
#     exists to stop. `sts.amazon` matches the two intended lines and no needle.
#
# scripts/tests/test_discover_templates.py checks the shape, requires a reason, and
# fails if an entry hides nothing — a dead exemption is a standing licence for
# whatever next occupies the path.
ARN_PARTITION_EXEMPT := scripts/sdlc/cfn/credential-vendor.yml:gitlab-runners-prod scripts/sdlc/cfn/github-oidc-review-role.yml:sts.amazon

check-arn-partitions: ## Check CloudFormation templates for hardcoded ARN partitions
	@echo "Checking CloudFormation templates for hardcoded ARN partitions and service principals..."
	@# Templates are discovered by CONTENT (anything declaring AWSTemplateFormatVersion),
	@# via the same script as `make cfn-lint`. The hardcoded glob list this replaced
	@# never looked at nested/, samples/, notebooks/, scripts/ or iam-roles/.
	@FOUND_ISSUES=0; \
	TEMPLATES=$$(scripts/discover_templates.sh cfn); \
	if [ -z "$$TEMPLATES" ]; then \
		echo -e "$(RED)ERROR: no CloudFormation templates discovered — check scripts/discover_templates.sh$(NC)"; \
		exit 1; \
	fi; \
	for template in $$TEMPLATES; do \
		SKIP=0; LINEFILTER=cat; \
		for exempt in $(ARN_PARTITION_EXEMPT); do \
			case "$$exempt" in \
				*:*) epath=$${exempt%%:*}; epat=$${exempt#*:};; \
				*)   epath=$$exempt; epat='';; \
			esac; \
			if [ -n "$$epat" ]; then \
				if [ "$$template" = "$$epath" ]; then LINEFILTER="grep -v $$epat"; fi; \
			else \
				case "$$template" in $$epath*) SKIP=1;; esac; \
			fi; \
		done; \
		if [ $$SKIP -eq 1 ]; then \
			echo "Skipping $$template (ARN_PARTITION_EXEMPT — see Makefile for the reason)"; \
		elif [ -f "$$template" ]; then \
			if [ "$$LINEFILTER" = cat ]; then echo "Checking $$template..."; \
			else echo "Checking $$template (ARN_PARTITION_EXEMPT hides lines matching '$${LINEFILTER#grep -v }' — see Makefile)"; fi; \
			ARN_MATCHES=$$(grep -n "arn:aws:" "$$template" | grep -v "arn:\$${AWS::Partition}:" | grep -v "^[0-9]*:[[:space:]]*#" | $$LINEFILTER || true); \
			if [ -n "$$ARN_MATCHES" ]; then \
				echo -e "$(RED)ERROR: Found hardcoded 'arn:aws:' references in $$template:$(NC)"; \
				echo "$$ARN_MATCHES" | sed 's/^/  /'; \
				echo -e "$(YELLOW)  These should use 'arn:\$${AWS::Partition}:' instead for GovCloud compatibility$(NC)"; \
				FOUND_ISSUES=1; \
			fi; \
			SERVICE_MATCHES=$$(grep -n "\.amazonaws\.com" "$$template" | grep -v "\$${AWS::URLSuffix}" | grep -v "^[0-9]*:[[:space:]]*#" | grep -v "Description:" | grep -v "Comment:" | grep -v "reason:" | grep -v "cognito" | grep -v "ContentSecurityPolicy" | $$LINEFILTER || true); \
			if [ -n "$$SERVICE_MATCHES" ]; then \
				echo -e "$(RED)ERROR: Found hardcoded service principal references in $$template:$(NC)"; \
				echo "$$SERVICE_MATCHES" | sed 's/^/  /'; \
				echo -e "$(YELLOW)  These should use '\$${AWS::URLSuffix}' instead of 'amazonaws.com' for GovCloud compatibility$(NC)"; \
				echo -e "$(YELLOW)  Example: 'lambda.amazonaws.com' should be 'lambda.\$${AWS::URLSuffix}'$(NC)"; \
				FOUND_ISSUES=1; \
			fi; \
			CONSOLE_MATCHES=$$(grep -n "console\.aws\.amazon\.com\|s3\.console\.aws\.amazon\.com" "$$template" | grep -v "^[0-9]*:[[:space:]]*#" | grep -v "Domain:" | grep -v "Description:" | grep -v "Comment:" | $$LINEFILTER || true); \
			if [ -n "$$CONSOLE_MATCHES" ]; then \
				echo -e "$(RED)ERROR: Found hardcoded AWS console domain references in $$template:$(NC)"; \
				echo "$$CONSOLE_MATCHES" | sed 's/^/  /'; \
				echo -e "$(YELLOW)  Console URLs must be partition-aware for GovCloud (console.amazonaws-us-gov.com).$(NC)"; \
				echo -e "$(YELLOW)  Use !FindInMap [ConsoleDomainMap, !Ref \"AWS::Partition\", Domain] and the$(NC)"; \
				echo -e "$(YELLOW)  regional host form 'https://\$${AWS::Region}.\$${ConsoleDomain}/...' (works for S3 too).$(NC)"; \
				FOUND_ISSUES=1; \
			fi; \
		fi; \
	done; \
	for asl in $$(scripts/discover_templates.sh asl); do \
		if [ -f "$$asl" ]; then \
			echo "Checking $$asl..."; \
			ASL_MATCHES=$$(grep -n "arn:aws:" "$$asl" | grep -v "arn:\$${Partition}:" || true); \
			if [ -n "$$ASL_MATCHES" ]; then \
				echo -e "$(RED)ERROR: Found hardcoded 'arn:aws:' references in $$asl:$(NC)"; \
				echo "$$ASL_MATCHES" | sed 's/^/  /'; \
				echo -e "$(YELLOW)  State-machine ASL uses DefinitionSubstitutions, so these should use$(NC)"; \
				echo -e "$(YELLOW)  'arn:\$${Partition}:' (add 'Partition: !Ref AWS::Partition' to$(NC)"; \
				echo -e "$(YELLOW)  DefinitionSubstitutions). Hardcoded 'aws' breaks Step Functions in GovCloud.$(NC)"; \
				FOUND_ISSUES=1; \
			fi; \
		fi; \
	done; \
	if [ $$FOUND_ISSUES -eq 0 ]; then \
		echo -e "$(GREEN)✅ No hardcoded ARN partition or service principal references found!$(NC)"; \
	else \
		echo -e "$(RED)❌ Found hardcoded references that need to be fixed for GovCloud compatibility$(NC)"; \
		exit 1; \
	fi
	@# The loops above cover CloudFormation templates and Step Functions ASL only.
	@# Python was never scanned, which is how a hardcoded arn:aws: reached runtime
	@# and broke every Bedrock Data Automation invoke in GovCloud (issue #527).
	@$(PYTHON) scripts/check_python_arn_partitions.py

# Pin the linter. An UNPINNED tool on a blocking gate is the one realistic way
# this red-lines develop with no code change: cfn-lint ships new rules and
# refreshed resource specs often, and any check promoted to ERROR class would
# fail every build until someone triaged it. Everything comparable here is
# pinned (ruff, node, npm, actions by SHA), so this is too. Bump deliberately.
CFN_LINT_VERSION := 1.51.0
#
# E3043 (parent's Parameters vs the nested stack's) cannot work in CI: TemplateURL
# points at .aws-sam/packaged.yaml, a BUILD artifact absent from a fresh checkout,
# so cfn-lint logs "Template file not found" and skips the check. In a *built*
# local tree it does run, and then reports false positives against a stale
# packaged.yaml. So it is noise in both environments — off, with the parent/nested
# parameter wiring asserted directly by
# scripts/tests/test_nested_stack_parameters.py instead.
CFN_LINT_IGNORE := E3043
#
# Warnings (W*/I*) never fail the gate, and by default they are not LISTED
# either: ~112 of them are a single false-positive class (W1030/W1031 — an
# optional `Default: ""` parameter such as LambdaSecurityGroupId "is not a valid
# sg-... id", which cfn-lint reports without noticing the referencing resource is
# behind a DeployInVPC condition) plus a handful of W1028/W1001 condition
# inferences of the same shape. Printed in full they buried the one line that
# matters. The rules stay ENABLED — a genuinely malformed hardcoded id or ARN is
# still detected — but only a per-rule count is shown. Set
# CFN_LINT_SHOW_WARNINGS=1 (or run `make cfn-lint-warnings`) to list them.
CFN_LINT_SHOW_WARNINGS ?=

cfn-lint: ## Validate every CloudFormation template (fails on errors; warnings counted, listed by cfn-lint-warnings)
	@echo "Validating CloudFormation templates with cfn-lint..."
	@command -v cfn-lint >/dev/null 2>&1 || { \
		echo -e "$(RED)ERROR: cfn-lint not installed. Run 'make setup' or$(NC)"; \
		echo -e "$(RED)       pip install cfn-lint==$(CFN_LINT_VERSION)$(NC)"; \
		exit 1; \
	}
	@HAVE=$$(cfn-lint --version 2>/dev/null | awk '{print $$NF}'); \
	if [ "$$HAVE" != "$(CFN_LINT_VERSION)" ]; then \
		echo -e "$(YELLOW)NOTE: cfn-lint $$HAVE installed, gate is pinned to $(CFN_LINT_VERSION).$(NC)"; \
		echo -e "$(YELLOW)      A newer release may report findings CI does not, or miss ones it does.$(NC)"; \
	fi
	@# cfn-lint's DECODER logs one ERROR per nested TemplateURL it cannot read.
	@# Those point at .aws-sam/packaged.yaml, a build artifact absent from any clean
	@# checkout, so CI emitted 15 red ERROR lines every run for an expected,
	@# already-handled condition (E3043 is off; the wiring is asserted by
	@# scripts/tests/test_nested_stack_parameters.py). Only that exact message is
	@# filtered, and the count is reported, so a genuine decode failure for a real
	@# template still surfaces.
	@#
	@# Templates are discovered by CONTENT, not by filename. A hardcoded glob list
	@# is how check-arn-partitions came to miss nested/, samples/ and notebooks/;
	@# anything declaring AWSTemplateFormatVersion is a CloudFormation template and
	@# gets linted, so a new one cannot be added without being covered. The
	@# discovery lives in scripts/discover_templates.sh and is shared with
	@# check-arn-partitions so the two gates see the same set.
	@TEMPLATES=$$(scripts/discover_templates.sh cfn); \
	if [ -z "$$TEMPLATES" ]; then \
		echo -e "$(RED)ERROR: no CloudFormation templates discovered — check scripts/discover_templates.sh$(NC)"; \
		exit 1; \
	fi; \
	echo "$$TEMPLATES" | sed 's|^\./||;s|^|  |'; \
	OUT=$$(mktemp); \
	echo "$$TEMPLATES" | xargs cfn-lint \
		--ignore-checks $(CFN_LINT_IGNORE) \
		--non-zero-exit-code error >"$$OUT" 2>&1; \
	STATUS=$$?; \
	NOISE="cfnlint\.decode\.decode - ERROR - Template file not found:.*\.aws-sam/packaged\.ya\?ml"; \
	MISSING=$$(grep -c "$$NOISE" "$$OUT" || true); \
	FILTERED=$$(mktemp); \
	grep -v "$$NOISE" "$$OUT" >"$$FILTERED" || true; \
	rm -f "$$OUT"; \
	WARNINGS=$$(grep -cE '^[WI][0-9]{4} ' "$$FILTERED" || true); \
	if [ -n "$(CFN_LINT_SHOW_WARNINGS)" ]; then \
		cat "$$FILTERED"; \
	else \
		awk '/^[WI][0-9]{4} /{skip=2; next} skip>0{skip--; next} {print}' "$$FILTERED"; \
	fi; \
	if [ "$$WARNINGS" -gt 0 ]; then \
		BYRULE=$$(grep -oE '^[WI][0-9]{4}' "$$FILTERED" | sort | uniq -c | sort -rn \
			| awk '{printf "%s%s x%d", (NR>1 ? ", " : ""), $$2, $$1}'); \
		if [ -n "$(CFN_LINT_SHOW_WARNINGS)" ]; then \
			echo -e "$(YELLOW)  $$WARNINGS advisory warning(s) listed above ($$BYRULE); none fail this gate$(NC)"; \
		else \
			echo -e "$(YELLOW)  $$WARNINGS advisory warning(s) not listed ($$BYRULE) — run 'make cfn-lint-warnings' to see them$(NC)"; \
		fi; \
	fi; \
	rm -f "$$FILTERED"; \
	if [ "$$MISSING" -gt 0 ]; then \
		echo "  ($$MISSING nested TemplateURL(s) unbuilt — expected on a clean checkout)"; \
	fi; \
	if [ $$STATUS -ne 0 ]; then \
		echo -e "$(RED)❌ cfn-lint found template ERRORS (warnings alone do not fail this gate)$(NC)"; \
		exit 1; \
	fi; \
	echo -e "$(GREEN)✅ cfn-lint: no template errors$(NC)"

cfn-lint-warnings: ## Same as cfn-lint but lists every advisory warning (W*/I*) in full
	@$(MAKE) --no-print-directory cfn-lint CFN_LINT_SHOW_WARNINGS=1

# Terraform offline gate: translate template.yaml with terraform/translator, then
# `init -backend=false` and `validate` the generated module under each binary in
# TERRAFORM_CHECK_BINARIES. It proves the generated HCL loads and type-checks
# against the provider schemas. With each Terraform (not OpenTofu) binary it then
# plans every variant offline: `terraform test`, `command = plan` runs and
# mock_provider blocks, under the defaults, every true/false parameter inverted,
# and a probe a template rule must refuse. That evaluates what validate leaves
# unknown: count/for_each, parameter-keyed lookups, variable validations and the
# template's rules (rules.tf). A real `terraform plan` cannot run offline, because
# the module's aws_caller_identity data source calls AWS
# even with -refresh=false and every skip_* provider setting; a
# mock plan does not run the real provider's own plan logic. OpenTofu is not
# planned because its mocks fill computed attributes with random strings at plan
# time, which the provider's validators reject. Nothing it runs reaches AWS, so
# AWS-side rejections are out of its reach: the generated module is never applied,
# and the plan runs with no credentials and a proxy on a closed local port.
# terraform-binary-tests plans and applies offline on fixtures with local state
# holding only terraform_data resources and the module's own variables and rules.
# See scripts/terraform_check.py for the reasoning and the measurements.
#
# Pinned for the reason CFN_LINT_VERSION is. Each floor is the oldest release the
# module supports: for Terraform what the generated versions.tf admits
# (`required_version = ">= 1.7.0"`); for OpenTofu 1.10, the first release that
# parses `removed { lifecycle { destroy = false } }` (a renamed custom resource's
# block), which idp-cli enforces (OPENTOFU_MIN_VERSION in
# lib/idp_sdk/idp_sdk/_core/terraform_deploy.py). The other pin is the latest
# stable when last bumped; both CI configs pass the same four versions and
# scripts/tests/test_ci_gate_parity.py fails if any of them drift. A new version
# also needs its archive hashes in scripts/terraform_binaries.lock.json:
#   python3 scripts/terraform_check.py --update-lock terraform@<v>
TERRAFORM_FLOOR_VERSION := 1.7.5
TERRAFORM_LATEST_VERSION := 1.17.1
OPENTOFU_FLOOR_VERSION := 1.10.10
OPENTOFU_LATEST_VERSION := 1.13.9
TERRAFORM_CHECK_BINARIES ?= terraform@$(TERRAFORM_FLOOR_VERSION) terraform@$(TERRAFORM_LATEST_VERSION) tofu@$(OPENTOFU_FLOOR_VERSION) tofu@$(OPENTOFU_LATEST_VERSION)
# Provider versions are pinned in scripts/terraform_binaries.lock.json, beside the
# binaries' hashes, so both CI caches can key on one file.
# Verified binaries and the provider plugin cache. Outside the checkout by default
# (the plugin cache is ~2 GB, which would otherwise sit inside every scanner's walk);
# CI points it at a cached directory.
TERRAFORM_CHECK_CACHE ?= $(HOME)/.cache/idp-terraform-check

terraform-check: ## Translate template.yaml to Terraform offline, init + validate it with each pinned Terraform/OpenTofu, mock-plan it with each Terraform, then diff a static scan of both (needs network for binaries, providers and checkov)
	@$(PYTHON) scripts/terraform_check.py \
		--binaries "$(TERRAFORM_CHECK_BINARIES)" \
		--cache-dir "$(TERRAFORM_CHECK_CACHE)"
	@$(MAKE) --no-print-directory terraform-binary-tests
	@$(MAKE) --no-print-directory terraform-scan-diff
	@$(MAKE) --no-print-directory terraform-replay-releases

# The tests that run a real Terraform binary (offline: `init -plugin-dir` over the
# cache above, then `validate` or `plan`). Everywhere else they skip without the
# cache, which is what they did in every CI job, because only this job has one. So
# terraform-check runs them here, after filling the cache, with
# IDP_REQUIRE_TERRAFORM_CACHE=1, which turns each of those skips into a failure: a
# cache that stops providing a binary or a provider reds this gate instead of
# quietly emptying the suite. Whole files rather than selected tests, so a new
# binary test added to one of them is covered without being listed. The cache path
# is passed absolute because the translator suite runs from its own directory.
# tests/test_forget_old.py applies a translated custom-resource rename with every
# binary in TERRAFORM_CHECK_BINARIES, which is passed so it follows an override.
TERRAFORM_BINARY_TESTS_TRANSLATOR := tests/test_module_tags.py \
	tests/test_offline_templates.py tests/test_upgrade_safety.py tests/test_plugin.py \
	tests/test_forget_old.py tests/test_aws_mappers_storage.py
TERRAFORM_BINARY_TESTS_SCRIPTS := scripts/tests/test_terraform_assume_role_validate.py \
    scripts/tests/test_terraform_stale_dependency_cycle.py \
    scripts/tests/test_terraform_plan_check.py
TERRAFORM_BINARY_TESTS_ENV = IDP_REQUIRE_TERRAFORM_CACHE=1 \
	TERRAFORM_CHECK_BINARIES="$(TERRAFORM_CHECK_BINARIES)" \
	TERRAFORM_CHECK_CACHE="$(abspath $(TERRAFORM_CHECK_CACHE))" \
	IDP_TERRAFORM_CHECK_CACHE="$(abspath $(TERRAFORM_CHECK_CACHE))"

terraform-binary-tests: ## Run the tests that need a real Terraform binary over the cache terraform-check fills; a missing binary or provider fails instead of skipping
	cd terraform/translator && $(TERRAFORM_BINARY_TESTS_ENV) $(PYTEST_HERMETIC) \
		-q -p no:cacheprovider -rs $(PYTEST_XDIST) $(TERRAFORM_BINARY_TESTS_TRANSLATOR)
	$(TERRAFORM_BINARY_TESTS_ENV) $(PYTEST_HERMETIC) -q -p no:cacheprovider -rs \
		$(TERRAFORM_BINARY_TESTS_SCRIPTS)

# The current translator over the template tree of every release listed in
# terraform/tools/replay_releases.json, each at the commit recorded there, offline:
# a translator change that breaks the translation of a release a deployment may
# still be on fails here rather than at that deployment's upgrade. It reads the
# repository's own history (git archive of the recorded commits), so it needs a
# clone holding them and no network; both CI jobs check out full history for it.
# Add a release to the file when it is tagged.
TERRAFORM_REPLAY_JOBS ?= 4
terraform-replay-releases: ## Replay the current translator offline over the template tree of each release in terraform/tools/replay_releases.json; fail on any failure
	@$(PYTHON) terraform/tools/replay_releases.py --check --jobs $(TERRAFORM_REPLAY_JOBS)

# The static-scan diff: checkov over the CloudFormation templates and over the
# Terraform generated from them, failing when the Terraform side has a finding the
# CloudFormation side does not (softer than upstream), beyond the explained entries
# in scripts/terraform_scan_baseline.json. Pinned for the reason CFN_LINT_VERSION is:
# a scanner release adds rules, and an unpinned one changes the verdict with no code
# change. checkov is installed into its own venv under TERRAFORM_CHECK_CACHE. See
# scripts/terraform_scan_diff.py for what it does and does not prove.
CHECKOV_VERSION := 3.4.0
terraform-scan-diff: ## Diff a pinned checkov scan of the CloudFormation templates against the generated Terraform; fail on a Terraform-only finding not in the baseline
	@$(PYTHON) scripts/terraform_scan_diff.py \
		--checkov-version "$(CHECKOV_VERSION)" \
		--cache-dir "$(TERRAFORM_CHECK_CACHE)"

# Release-time property parity between a CloudFormation stack and a Terraform
# deployment of the same release with the same parameters: every resource of both,
# main and nested stacks, read through Cloud Control and diffed, with explained
# differences in terraform/tools/parity_baseline.json. Read-only, but it needs AWS
# credentials and both deployments, so it is a release-validation tier, not a CI gate.
# A Terraform schedule carrying IDP_TERRAFORM_PARITY=true runs the same comparison
# against a CloudFormation twin it deploys itself (scripts/sdlc/docs/CI_TEST_COVERAGE.md).
terraform-parity: ## Compare every resource of a Terraform deployment with its CloudFormation twin (CFN_STACK=<name> TF_STACK=<label stack>; needs AWS)
	@test -n "$(CFN_STACK)" -a -n "$(TF_STACK)" || { echo "usage: make terraform-parity CFN_STACK=<name> TF_STACK=<name> [REGION=<region>]"; exit 2; }
	@$(PYTHON) terraform/tools/parity.py --cfn-stack "$(CFN_STACK)" --tf-stack "$(TF_STACK)" $(if $(REGION),--region "$(REGION)")

# Deliberately NOT part of `lint`, `fastlint` or `lint-cicd`, and deliberately NOT
# in test_ci_gate_parity.py's SHARED_GATES. It needs network access and a token
# with administration:read, and on this repository it reports "not protected" on
# BOTH long-lived branches: `develop`, which pull requests target and which is the
# default branch, and `main`, which releases are cut from. Wiring it into a
# blocking gate would red-line every branch for a condition nobody working in the
# tree can fix. test_check_branch_protection.py fails if it is added to a lint
# target, to SHARED_GATES, or to either CI configuration.
#
# That is an accepted residual, not pending work: enabling classic protection
# needs repository ADMIN, which no contributor and no CI token here has, and the
# decision to stop pursuing it from the tree is recorded in closed issue #933.
# Nothing here can substitute -- enforcement is server-side, so a merge taken
# through GitHub's Merge button runs no code from this tree.
#
# It becomes a required, blocking check when a repository SETTING changes — either
# somebody with repository admin enables protection, or an organization/enterprise
# owner publishes a branch ruleset targeting these branches (that second route
# needs no repository admin). At that point add it to lint-cicd and pass
# --fail-on-skip so a missing token is an error rather than a silent pass.
#
# Run it twice: one invocation reads one branch.
#   make check-branch-protection
#   make check-branch-protection BRANCH_PROTECTION_ARGS=--branch=main
check-branch-protection: ## Report whether branch protection actually requires the CI checks (opt-in, needs a GitHub token; reads one branch per run)
	@$(PYTHON) scripts/sdlc/check_branch_protection.py $(BRANCH_PROTECTION_ARGS)

check-retired-models: ## Ask Bedrock whether any model this repo offers has been retired (opt-in, needs AWS credentials; NOT a CI gate)
	@$(RUN_FIRST_PARTY) scripts/sdlc/check_retired_models.py $(RETIRED_MODELS_ARGS)

##@ Type Checking
# `typecheck` is THE type gate, and it is what both CIs run. It reads
# pyrightconfig.json's 12-entry `include`, whose closure over every tracked .py
# file scripts/tests/test_pyright_config.py derives from `git ls-files` — so the
# set it covers cannot silently shrink. A full run is ~1 minute through make
# (48-60s measured; the bare binary is ~47s) over every tracked .py file, which is
# why there is no cheaper CI variant: the PR-scoped form below narrows the file set and
# therefore cannot see a break your change caused in a file it did not select.
#
# It needs NO environment: pyrightconfig.json's `extraPaths` puts every
# first-party package root on the import path, so `idp_common` resolves whatever
# PYTHONPATH says. Do NOT "fix" resolution by exporting PYTHONPATH here — this
# machine carries editable installs pointing at a sibling worktree and another
# project (#1094), so an environment-level answer can type-check somebody else's
# copy of the library. See #1109 and scripts/tests/test_pyright_config.py.
typecheck: ## Run type checks with basedpyright over the whole tree (the CI gate)
	@echo "Running type checks..."
	basedpyright

typecheck-stats: ## Type checks with detailed statistics
	@echo "Running type checks with statistics..."
	basedpyright --stats

# Usage: make typecheck-pr [TARGET_BRANCH=branch_name]
#
# A DEVELOPER CONVENIENCE, NOT A GATE. It narrows basedpyright to the files you
# changed for fast local feedback; it is deliberately in neither CI, because a
# file-scoped check passes on a signature change whose broken caller lives in a
# file the diff did not touch. Run `make typecheck` before you push.
TARGET_BRANCH ?= develop
typecheck-pr: ## Fast local type check of only the files changed vs TARGET_BRANCH (default: develop) — not a gate
	@echo "Type checking changed files against $(TARGET_BRANCH)..."
	$(PYTHON) scripts/sdlc/typecheck_pr_changes.py $(TARGET_BRANCH)

##@ Tests — pytest suites (offline unless noted)
# Three tiers of tests in this repo, split across two groups so it's obvious
# what each needs:
#   1. Offline pytest (no AWS)          → this group (`test`, `test-*`,
#      `api-test-static`). Safe in CI / on any machine.
#   2. Integration pytest (hits AWS)    → this group, marked "(requires AWS)"
#      (`test-integration-all`). Uses live AWS but deploys NO stack.
#   3. Stack tests (deploy/validate a   → the "Stack tests" group below
#      full IDP stack; heavy, manual)     (`stacktest-*`, `api-test`).
#
# The repo's Python tests live in ~30 separate roots (packages + per-Lambda
# dirs), each with its own conftest/mini-environment — a single `pytest` from
# the repo root fails because the many `tests/conftest.py` files collide. So
# `scripts/run_all_tests.py` DISCOVERS every test directory and runs each as an
# isolated pytest invocation. It also fails if it finds a test dir that isn't
# registered (RUN or QUARANTINE), so new tests can never be silently skipped —
# the gap that let the old hand-maintained list here miss ~200 Lambda tests.
#
# `test` itself is NOT a CI target: neither .gitlab-ci.yml nor any workflow in
# .github/workflows/ invokes it. CI runs `test-packages-cicd` below and
# `test-cicd -C lib/idp_common_pkg`, and registering a root above buys nothing on
# a pull request until it is named in one of those two. That is what
# scripts/tests/test_src_lambda_tests_in_ci.py enforces, over the whole tree.

# Distribute the LARGE suites in `test-packages-cicd` across cores. Same default
# as lib/idp_common_pkg/Makefile's `PYTEST_PARALLEL`, and for the same reason —
# `pytest-xdist` is a declared `[test]` dependency and nothing here passed `-n`,
# so every invocation below ran serial on a 16-vCPU runner.
#
# ⚠️ The variable NAME differs, and only the default is shared: this file reads
# `PYTEST_XDIST` and lib/idp_common_pkg/Makefile reads `PYTEST_PARALLEL`. So one
# override does not cap both, and `PYTEST_PARALLEL=-n 4` on a root target is
# silently ignored — the target keeps `-n auto` and takes every core, which is the
# failure you get precisely when you were trying to bound it. Capping a whole run
# means passing both:
#
#     make test-packages-cicd PYTEST_XDIST="-n 4"
#     make test-cicd -C lib/idp_common_pkg PYTEST_PARALLEL="-n 4"
#
# The two suites that once dominated this target, `scripts/tests` and `lib/idp_sdk`,
# no longer run in it: `coverage-all-cicd` is their one CI run, and its worker share
# comes from `coverage_all.worker_share`, never from this variable.
#
# ⚠️ Applied PER-SUITE rather than to every invocation, because xdist is not free:
# spinning up N workers costs a second or two before the first test runs, which is
# longer than most of these invocations take — a majority finish in under a second.
# The rule is **above 20s measured in CI**; grep the recipe for $(PYTEST_XDIST) to
# see which invocations carry it today. Re-derive it by TIMING, not by counting tests: the test
# count is a poor proxy here, `benchmarks/tests` runs 454 tests in 5s while
# `src/lambda/complete_section_review` takes 7x longer for 115.
#
# ⚠️ Count the `$(PYTEST_HERMETIC)` lines, not the `@echo` headers, if you need to
# know how many invocations this recipe has. There are far more invocations than
# echoes — most echoes introduce a GROUP, because suites that each define a module
# named `index` need one invocation apiece — and a count taken off the echoes is
# wrong by more than a factor of two.
#
# `PYTEST_XDIST=` restores serial execution everywhere, for a debugging run where
# interleaved worker output breaks `-s`, `--pdb` and live logging.
PYTEST_XDIST ?= -n auto

test: ## Run every non-integration test suite (auto-discovered; see scripts/run_all_tests.py)
	$(PYTHON) scripts/run_all_tests.py

test-integration-all: ## Run every integration-marked suite across all roots (requires AWS)
	$(PYTHON) scripts/run_all_tests.py --integration

test-list: ## List the discovered test roots (run vs quarantined) without running them
	$(PYTHON) scripts/run_all_tests.py --list

test-packages-cicd: ## CI-safe: run the package/Lambda suites that neither idp_common_pkg test-cicd nor coverage-all-cicd runs (all green headless, no AWS)
	@# The suites a coverage tree measures are NOT run here: `make coverage-all-cicd`
	@# runs each of them, under coverage, in both CIs, and running them a second time
	@# without coverage cost about 20 minutes of every pull request's longest job for
	@# no added check. Those are the `scripts` gate suites, idp_sdk, idp_cli,
	@# idp_feature_sdk, main-stack-extensions, seller-entitlement-service and the
	@# pii-anonymizer hook, tokenizer and feature API -- every non-fan-out tree in
	@# scripts/check_coverage_debt.py TREES. scripts/tests/test_src_lambda_tests_in_ci.py
	@# credits those trees as run, so a suite dropped from here that no tree measures
	@# fails there. The Lambda and resolver directories a fan-out tree measures are
	@# still listed below: their runs are seconds each, and several are scoped
	@# differently from the fan-out's invocation. `make test` runs every root locally.
	@echo "Running Terraform translator and bridge tests..."
	cd terraform/translator && $(PYTEST_HERMETIC) $(PYTEST_XDIST) -q -p no:cacheprovider tests
	cd terraform/bridge && $(PYTEST_HERMETIC) -q -p no:cacheprovider tests
	@echo "Running the solution profile's build-starter tests..."
	cd solution-profile/skills/idp-build/starter && $(PYTEST_HERMETIC) -q -p no:cacheprovider tests
	cd feature-platform/feature-template/feature-api && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running pii-anonymizer UI deployer tests..."
	@# These three ran in NO CI gate until #974. The feature API and hook suites are
	@# now measured by their coverage trees (see the note at the top of this recipe). `make test` picked them up via
	@# scripts/run_all_tests.py, but nothing on a PR did — which is how an
	@# order-dependent failure in the feature API sat unnoticed long enough to be
	@# written into the docs as a standing failure. All offline (moto), ~2.5s total.
	cd feature-platform/pii-anonymizer/ui-deployer && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running capacity planning Lambda tests..."
	cd src/lambda/calculate_capacity && $(PYTEST_HERMETIC) $(PYTEST_XDIST) -q -p no:cacheprovider
	@echo "Running circuit breaker + queue processor + workflow tracker Lambda tests (slot ownership, counter reconcile + negative repair, decrement floor/idempotency #915 #916, config pin, idempotent start #904)..."
	$(PYTEST_HERMETIC) -q -p no:cacheprovider \
	    src/lambda/circuit_breaker_manager \
	    src/lambda/queue_processor \
	    src/lambda/workflow_tracker
	@echo "Running queue_sender Lambda tests (folder-skip, #719 re-upload cleanup, config prefix mappings)..."
	@# Each Lambda suite imports its own ``index`` module; run each in its own
	@# directory to prevent the sys.path collision that fails a combined pytest
	@# invocation across directories. Within one directory that collision does not
	@# arise, so this names the DIRECTORY rather than ``test_index.py``: a named
	@# file covers only itself, so a second test module added beside it would reach
	@# neither CI, and test_src_lambda_tests_in_ci.py cannot see that gap because it
	@# records a file target as its parent directory.
	cd src/lambda/queue_sender && $(PYTEST_HERMETIC) . -q -p no:cacheprovider
	@# reprocess_document_resolver's suite is run below with the other five
	@# config-version-scope resolvers, as a whole directory rather than one named
	@# file — a named file covers only itself, which is how a second test module
	@# added beside it would silently reach no CI.
	@echo "Running the remaining src/lambda Lambda suites (157 tests that reached NEITHER CI)..."
	@# Every directory in the repository holding a test_*.py must appear in this
	@# recipe or in lib/idp_common_pkg's test-unit-cicd — asserted by
	@# scripts/tests/test_src_lambda_tests_in_ci.py, which derives both sides
	@# (git ls-files vs these two recipes) rather than listing them.
	@# Each gets its own invocation for the same reason as queue_sender above:
	@# they all define a module named ``index``, so a combined pytest run fails
	@# collection on the basename collision.
	@#
	@# Three of them -- external_idp_group_mapping, save_reporting_data and
	@# test_file_copier -- used to be run with AWS_DEFAULT_REGION pinned on the
	@# recipe line, because the handler each one imports builds a boto3 client at
	@# module scope and botocore raises NoRegionError with no region to resolve.
	@# The pins are gone: each suite now supplies its own region from its own
	@# conftest.py (save_reporting_data needed no conftest in the end -- its
	@# region dependency came from idp_common.utils.settings_helper, which was
	@# building an SSM client at import and now does so lazily). Running them
	@# through $(PYTEST_HERMETIC) like everything else is what proves that, since
	@# the wrapper takes the region away rather than handing one over. See #988.
	cd src/lambda/api_handler && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/batch_pre_processor && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/complete_section_review && $(PYTEST_HERMETIC) $(PYTEST_XDIST) -q -p no:cacheprovider
	cd src/lambda/extractbenchpro_dataset_deployer && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/external_idp_group_mapping && $(PYTEST_HERMETIC) $(PYTEST_XDIST) -q -p no:cacheprovider
	cd src/lambda/finetuning_deployment_handler && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/job_tracker && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/review_queue_sweeper && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/save_reporting_data && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/section_vector_sweep && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/test_run_sweeper && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# The CodeBuild-run handler's ECR image verification (only the root's UI build
	@# calls it now): the bounded scan wait (#1336) and
	@# the presence poll (#1310). `crhelper` is a Lambda-layer dependency and not a
	@# test dependency here, so the suite stubs it in sys.modules before importing
	@# index.py -- which also means this needs no region pin, as every boto3 client
	@# is a MagicMock.
	cd src/lambda/start_codebuild && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# AgentCore gateway custom resource: no toolkit observability on create, and
	@# Delete removes the log group and delivery resources older versions left
	@# (#1731). The toolkit is stubbed in sys.modules; the logs client is a real
	@# botocore client behind a Stubber with an explicit region.
	cd src/lambda/agentcore_gateway_manager && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# The handlers that were inline code in template.yaml, moved to their own
	@# directories when every function became an image.
	cd src/lambda/cognito_email_domain_verify && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/configuration_copy && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/data_mart_migration_dispatcher && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/get_domain && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# Custom-resource handlers under the contract (idp_common.cfn): the Delete
	@# in each row of its table, and adopt-or-create.
	cd src/lambda/backfill_gsi_attributes && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/dashboard_merger && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/initialize_counter && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/read_previous_idp_pattern && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/update_settings && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/bedrockkb/src/opensearch_index_custom_resource/tests && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd feature-platform/idp-data-generator/agentcore_runtime_lambda && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/resolve_oidc_client_secret && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/test_set_bucket_auto_delete && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/test_set_bucket_notification && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/webui_client_oauth_urls && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# The upgrade neutraliser: shimming the previous release's functions, the
	@# exact undo on rollback, and the fail-closed checks (model-validated fakes).
	cd src/lambda/upgrade_neutraliser && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# The prebuilt web UI's deployer: cache classes, two-generation cleanup, features/,
	@# re-encryption, invalidation, and the rollback Delete (moto S3, versioned bucket).
	cd src/lambda/webui_deployer && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# The supplied key's CloudFront decrypt-grant check: verdicts against the key
	@# policy, and the custom-resource contract's Delete table (botocore Stubber).
	cd src/lambda/customer_managed_kms_key_grant_check && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# MCP caller interceptor (token -> role and scope, signed caller block, listing
	@# filters) and the custom resource that attaches it to the gateway. moto for
	@# Cognito, DynamoDB and Secrets Manager; the gateway is a model-validated fake.
	cd src/lambda/mcp_identity_interceptor && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/mcp_interceptor_attach && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# MCP credential manager: Admin-only routing, the scoped-Admin rule, the sweep.
	cd src/lambda/mcp_credential_manager && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@# Registers the stack-created MCP client as "Default (stack-created)".
	cd src/lambda/mcp_default_credential && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/test_file_copier && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/update_configuration && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/user_management && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd src/lambda/version_check_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running Test Studio runner tests (revision pinning + run-id collision #879)..."
	cd nested/api-resolvers/src/lambda/test_runner && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running Test Studio results tests (captured-config format on both storage shapes)..."
	@# Its own invocation: this directory defines a module named ``index`` too, so a
	@# combined run collides with test_runner above on the basename.
	cd nested/api-resolvers/src/lambda/test_results_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running the config-version scope suites for the six API resolvers that enforce it..."
	@# The fail-closed UsersTable scope lookup: an absent `email` claim or a failed
	@# Query must DENY, an empty page must stay unrestricted. Each resolver gets its
	@# own invocation because they all define a module named ``index``, so a combined
	@# pytest run fails collection on the basename collision (same reason as
	@# queue_sender above). Four of these directories reached NEITHER CI before,
	@# which is the omission scripts/tests/test_src_lambda_tests_in_ci.py now detects
	@# over the whole tree rather than just src/lambda (#980).
	cd nested/api-resolvers/src/lambda/configuration_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/get_stepfunction_execution_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/value_protection_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/list_documents_gsi_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/list_documents_range_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/reprocess_document_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/sync_bda_idp_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running the Inbox and review-queue resolver dispatcher suites..."
	cd nested/api-resolvers/src/lambda/notifications_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/review_queues_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/bulk_review_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/bulk_review_worker && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running Chat-with-Document Lambda tests..."
	$(PYTEST_HERMETIC) -q -p no:cacheprovider \
	    src/lambda/chat_with_document_processor/tests \
	    nested/api-resolvers/src/lambda/send_chat_document_message_resolver/tests
	@echo "Running Chat-stream processor tests (incl. vendored-in-sync guard)..."
	cd src/lambda/chat_stream_processor && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running BDA OCR project custom-resource tests (incl. library drift guard)..."
	cd src/lambda/bda_ocr_project && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running Textract Insights OCR project custom-resource tests (incl. library drift guard)..."
	cd src/lambda/textract_insights_ocr_project && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running S3 Vectors custom-resource tests (handler behaviour + IAM scope)..."
	@# The directory, not just its `tests` subdirectory: test_handler.py sits beside
	@# handler.py and covers the custom resource's own behaviour, so naming `tests`
	@# ran the IAM-scope suite and skipped the handler's.
	cd nested/bedrockkb/src/s3_vectors_manager && $(PYTEST_HERMETIC) . -q -p no:cacheprovider
	@echo "Running fine-tuning job creator tests (ARN partition passthrough)..."
	cd src/lambda/finetuning_job_creator && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running the remaining API resolver suites (download allow-list, upload target, filtered scans)..."
	@# These eight directories held 105 tests that reached NEITHER CI. The recipe
	@# below and scripts/run_all_tests.py were diffed to find them, and
	@# scripts/tests/test_src_lambda_tests_in_ci.py now derives that diff on every
	@# run over the WHOLE tree rather than just src/lambda/, which is what #980
	@# asked for and what kept these eight invisible.
	@#
	@# Each gets its own invocation because they all define a module named ``index``,
	@# so a combined pytest run fails collection on the basename collision.
	cd nested/api-resolvers/src/lambda/get_file_contents_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/upload_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/finetuning_jobs_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/test_set_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/get_sample_document_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/discovery_upload_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/delete_agent_chat_session_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/get_agent_chat_messages_resolver && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd nested/api-resolvers/src/lambda/list_agent_chat_sessions_resolver && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running the KB-ingestion custom-resource suite..."
	@# It built a boto3 client at import time with no region, so it errored at
	@# COLLECTION under $(PYTEST_HERMETIC) while passing on a developer machine. It
	@# now supplies its own region from its own conftest.py, which is what makes
	@# running it through the wrapper meaningful -- the wrapper takes the region
	@# away rather than handing one over. See #988. (The multi-document-discovery
	@# build-run handler that sat beside it is now src/lambda/start_codebuild,
	@# tested above; #1824.)
	cd nested/bedrockkb/src/start_ingestion_job_custom_resource && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running the feature-platform extension suites that reached neither CI..."
	@# The three pii-anonymizer suites above were added by #974; these eight are the
	@# rest of the same tree -- the ConfBench test-set extension, the data generator's
	@# feature API, the two sample features, the health-insurance-review sample and the
	@# feature template's UI deployer. confbench-testset's test_planner.py
	@# self-skips unless huggingface_hub + pyarrow are installed, which they are not in
	@# CI; the other modules in it run unconditionally.
	cd feature-platform/confbench-testset && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/idp-data-generator/feature-api && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd nested/bedrockkb/src/get_adjusted_stack_name && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd nested/bedrockkb/src/get_seed_urls && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd nested/workflows/src/workflows_api && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd nested/workflows/src/workflow_steps && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd nested/workflows/src/document_signal && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd nested/workflows/src/workflow_triggers && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/decision-model-decider/ui-deployer && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/feature-template/ui-deployer && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/sample-feature/feature-api && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/sample-feature/ui-deployer && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/sample-health-insurance-review/feature-api && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/sample-health-insurance-review/hook && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	cd feature-platform/sample-health-insurance-review/ui-deployer && $(PYTEST_HERMETIC) tests -q -p no:cacheprovider
	@echo "Running the Lambda hook-inference sample suites..."
	@# Own invocation each: all three define a module named ``index``.
	cd samples/lambda-hook-inference/GENAIIDP-cohere-parse-hook && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd samples/lambda-hook-inference/GENAIIDP-mistral-ocr-hook && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	cd samples/lambda-hook-inference/GENAIIDP-w2-copy-consistency && $(PYTEST_HERMETIC) -q -p no:cacheprovider
	@echo "Running benchmark harness tests (what a release report claims, and which config a run executes)..."
	@# A bug in this tree becomes a wrong published number rather than a visible
	@# failure, which is what happened at v0.6.5. Pure dict/YAML logic, no AWS, and
	@# the largest of the suites added here at a couple of seconds.
	$(PYTEST_HERMETIC) benchmarks/tests -q -p no:cacheprovider
	@echo "Running unified state-machine structure tests (hook fail-closed ordering, retry/timeout shape)..."
	@# These parse patterns/unified/statemachine/workflow.asl.json only — no AWS.
	@# They were registered in scripts/run_all_tests.py but in NEITHER CI, so the
	@# ASL invariants they pin (e.g. the HookFatalError catcher that must precede
	@# States.ALL, #919) were unguarded on every PR.
	$(PYTEST_HERMETIC) patterns/unified/tests -q -p no:cacheprovider
	@echo "Validating config library files..."
	$(PYTEST_HERMETIC) config_library/test_config_library.py -q -p no:cacheprovider
	@echo -e "$(GREEN)✅ All package/Lambda CI suites passed!$(NC)"

test-cli: ## Run only IDP CLI tests
	@echo "Running IDP CLI tests..."
	cd lib/idp_cli_pkg && $(PYTEST_HERMETIC) -v
	@echo -e "$(GREEN)✅ All CLI tests passed!$(NC)"

test-config-library: ## Run only config library validation tests
	@echo "Validating config library YAML/JSON files..."
	$(PYTEST_HERMETIC) config_library/test_config_library.py -v

test-hooks: ## Run only the hook tests (commit/PR text, shared-branch, agent filing, worktree reach, loop liveness)
	@echo "Running Claude hook tests..."
	$(PYTEST_HERMETIC) scripts/tests/test_check_commit_text.py \
		scripts/tests/test_check_shared_branch.py \
		scripts/tests/test_check_agent_filing.py \
		scripts/tests/test_check_worktree_reach.py \
		scripts/tests/test_check_loop_liveness.py -v

test-capacity: ## Run only capacity planning tests
	@echo "Running capacity planning Lambda tests..."
	cd src/lambda/calculate_capacity && $(PYTEST_HERMETIC) -v

test-capacity-coverage: ## Run capacity planning tests with coverage report
	@echo "Running capacity planning Lambda tests with coverage..."
	cd src/lambda/calculate_capacity && $(PYTEST_HERMETIC) --cov=. --cov-report=term --cov-report=html -v
	@echo -e "$(GREEN)✅ Coverage report generated at src/lambda/calculate_capacity/htmlcov/index.html$(NC)"

test-circuit-breaker: ## Run only circuit breaker tests
	@echo "Running circuit breaker Lambda tests..."
	$(PYTEST_HERMETIC) -v \
	    src/lambda/circuit_breaker_manager \
	    src/lambda/queue_processor/test_check_circuit_breaker.py \
	    src/lambda/workflow_tracker/test_notify_circuit_breaker.py

# The workflows DMN engine (Java): compile, run its JUnit suite (golden answers
# included) and build the jar, the same `mvn -B -q package` the workflows stack's
# CodeBuild project runs during deployment. A failure here is a stack that rolls
# back on create or update with EnableWorkflows=true, so both CIs run it on every
# change, including Dependabot's Maven bumps. GitLab runs it in a JDK 21 Maven
# image; GitHub runs it on the runner with Corretto 21 from actions/setup-java and
# the runner's Maven, and checks for `mvn` first rather than reach the fallback
# (#2939). Without `mvn` on the PATH it falls back to the container form in
# nested/workflows/Makefile, which needs Docker. DMN_ENGINE_MAVEN_REPO points Maven
# at a cached local repository (CI sets it).
DMN_ENGINE_MAVEN_REPO ?=
.PHONY: dmn-engine-test
dmn-engine-test: ## Build and test the workflows DMN engine (Maven + JDK 21, or Docker)
	@if command -v mvn >/dev/null 2>&1; then \
		cd nested/workflows/src/dmn_engine && mvn -B -q $(if $(DMN_ENGINE_MAVEN_REPO),-Dmaven.repo.local=$(DMN_ENGINE_MAVEN_REPO),) package; \
	else \
		$(MAKE) --no-print-directory -C nested/workflows dmn-engine; \
	fi

# The publish-time image build (idp_sdk/_core/images) with the real tools: Docker
# and the idp-publish BuildKit builder, uv, a CPython 3.12 and the pinned Maven
# container. It builds one image per recipe (python with and without the shared
# idp_common layer, python-lwa, java) twice into different directories, the second
# with every cache bypassed, and fails unless the two images.json files are
# byte-identical, every Python image carries unchecked-hash bytecode for every .py,
# no layer holds a path of this machine, every locked pin is installed, and no file
# is left owned by another user. Needs network access for the base
# images and the package index. Without Docker it prints SKIPPED and exits 0, unless
# IMAGES_SMOKE_REQUIRE_DOCKER=1, which both CIs set. See scripts/images_smoke.py.
.PHONY: images-smoke
images-smoke: ## Build a handful of real arm64 Lambda images twice and compare them (needs Docker)
	$(PYTHON) scripts/images_smoke.py

# api-test-static is the OFFLINE half (tier 1, CI-safe) — it stays in this
# pytest group. The full api-test (tier 3, needs a live stack) lives in the
# "Stack tests" group below, alongside its `stacktest-rbac` alias.
api-test-static: ## Static RBAC/authorization scan of all API operations (no AWS; CI-safe)
	@echo "Running static API RBAC scan..."
	$(PYTHON) scripts/sdlc/scan_api_rbac.py $(if $(STRICT),--strict,)
	@echo "Checking the dispatcher's required-groups manifest against the expectations file..."
	$(PYTHON) scripts/sdlc/generate_api_rbac_manifest.py --check

##@ Stack tests (stacktest-*: run against / deploy a live stack, manual)
# One family for every test that exercises a REAL deployed stack (as opposed to
# the offline unit suites under `make test`). These run OUTSIDE the CI pipeline
# — on a dev box with AWS creds (AWS_PROFILE=default or idp-ci) — so heavy,
# concurrent, or infra-variant tests don't burst the account-wide control planes
# the way running them all at once in one pipeline did.
#
# The deploy-variant stack-tests (APIGateway hosting, WAF, PRIVATE/VPC, Jobs API,
# ZAP DAST, tenant isolation) in particular run in CI only on the weekly variant-probe schedule,
# never on the nightly; run them here on demand, each on its own stack. Two modes:
#   * STACK_NAME=<existing>  → validate that already-deployed stack (fast)
#   * omit STACK_NAME        → self-deploy a throwaway stack + validate + teardown
#     (needs TEMPLATE_URL from publish.py).
# VPC stack-tests (jobsapi, apigwpriv) take VPC wiring as make params:
#   VPC_ID=... SUBNET_IDS=a,b LAMBDA_SG_ID=... APIGW_VPCE_ID=...
# (falls back to IDP_TEST_* env vars; the run-stack-tests skill can
# discover a suitable VPC and fill these in for you).
_STACKTEST_VPC_ARGS = $(if $(VPC_ID),--vpc-id $(VPC_ID),) $(if $(SUBNET_IDS),--subnet-ids $(SUBNET_IDS),) $(if $(LAMBDA_SG_ID),--lambda-sg-id $(LAMBDA_SG_ID),) $(if $(APIGW_VPCE_ID),--apigw-vpce-id $(APIGW_VPCE_ID),)
_STACKTEST_ARGS = $(if $(STACK_NAME),--stack-name $(STACK_NAME),) $(if $(REGION),--region $(REGION),) $(if $(TEMPLATE_URL),--template-url $(TEMPLATE_URL),) $(if $(ADMIN_EMAIL),--admin-email $(ADMIN_EMAIL),) $(_STACKTEST_VPC_ARGS)

stacktest-list: ## List the available deploy-variant stack-tests
	$(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py --list

# Usage: make api-test STACK_NAME=<stack-name> [REGION=<region>] [REPORT_DIR=<dir>] [NO_TEARDOWN=1]
# Full RBAC test: runs the offline static scan (api-test-static) first, then
# dynamic tests against the DEPLOYED stack — creates temporary Cognito users (one
# per group + a config-version-scoped Author), exercises every API op across all
# roles + unauthenticated + token negatives, and tears the test users down after.
# Requires AWS creds (see CLAUDE.md — use AWS_PROFILE=default).
api-test: api-test-static ## Full RBAC test: static scan + live API tests (requires STACK_NAME)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make api-test STACK_NAME=<stack-name> [REGION=...])
endif
	@echo "Running dynamic API RBAC tests against stack $(STACK_NAME)..."
	$(RUN_FIRST_PARTY) scripts/test_api_rbac.py \
	    --stack-name $(STACK_NAME) \
	    $(if $(REGION),--region $(REGION),) \
	    --report-dir $(if $(REPORT_DIR),$(REPORT_DIR),./scratch/api-test-results) \
	    $(if $(NO_TEARDOWN),--no-teardown,)
	@echo -e "$(GREEN)✅ API RBAC report written to $(if $(REPORT_DIR),$(REPORT_DIR),./scratch/api-test-results)$(NC)"

# Alias so the RBAC test shows up under the consistent stacktest-* name too.
stacktest-rbac: api-test ## RBAC/API authorization test (alias: api-test) — needs STACK_NAME

# Usage: make stacktest-inbox STACK_NAME=<stack-name> [REGION=<region>]
# End-to-end Inbox check against a DEPLOYED stack: posts through
# idp_common.notifications with local credentials (direct, group fan-out,
# idempotency, dedupe), then reads back through the REST API with real ID tokens.
# Creates and removes a temporary Cognito group, two temporary users and their
# Inbox items, and restores the app client's auth flows. Exit 0 = PASS,
# 1 = FAIL, 2 = a check errored or was skipped (never a pass).
stacktest-inbox: ## Inbox live check: posts through idp_common.notifications and reads via the API (STACK_NAME=...; creates and removes temporary Cognito users and a group)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-inbox STACK_NAME=<stack-name> [REGION=...])
endif
	$(RUN_FIRST_PARTY) scripts/inbox_live_check.py --stack-name $(STACK_NAME) $(if $(REGION),--region $(REGION),)

# Usage: make stacktest-review-queues STACK_NAME=<stack-name> [REGION=<region>] [CHECK_EVENTS=1]
# End-to-end review-queue check against a DEPLOYED stack: routes a sample document
# under a temporary profile, claims it, saves a draft and completes it through
# the REST API with a real Annotator ID token, then waits for the finalize
# run and the final review status object. Creates and removes a temporary
# profile, Annotator, Admin and document, and lists the Annotator on the Default
# queue for the run (CHECK_EVENTS=1 adds a temporary EventBridge rule and SQS
# queue). Exit 0 = PASS, 1 = FAIL, 2 = a check errored or was skipped.
stacktest-review-queues: ## Review queues live check: routes a document, claims, completes and waits for the final status object (STACK_NAME=...; creates and removes a temporary profile and users)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-review-queues STACK_NAME=<stack-name> [REGION=...])
endif
	$(RUN_FIRST_PARTY) scripts/review_queues_live_check.py --stack-name $(STACK_NAME) $(if $(REGION),--region $(REGION),) $(if $(CHECK_EVENTS),--check-events,)

# Usage: make stacktest-load STACK_NAME=<stack-name> [REGION=<region>] [DRY_RUN=1]
#        [LOAD_PROBE_ARGS="--docs-per-arm 8 --max-cost-usd 25 --cleanup on-pass ..."]
# Load probe against an EXISTING stack: uploads one NEW configuration profile per
# arm (split-then-classify, holistic packet classification, agentic extraction,
# and decision-model confidence when --decision-model-endpoint is given), submits
# a few dozen sample packets at once, waits with a deadline, and fails on any
# document failed for a transient (or unreadable) cause and on any section with
# values but no confidence score. Step retries are reported as a trend, not
# asserted. Refuses before creating anything when the document cap or the
# estimated-cost cap is exceeded. DRY_RUN=1 validates the plan and configurations
# offline and touches nothing. Exit 0 = PASS, 1 = FAIL, 2 = could not run.
# Report: ./scratch/load-probe/<run id>/report.json. Also the GitLab `load_probe`
# job, on its own schedule only (scripts/sdlc/docs/CI_TEST_COVERAGE.md).
stacktest-load: ## Load probe: a few dozen packets at once against an existing stack, under a document and dollar cap (STACK_NAME=...; DRY_RUN=1 touches nothing)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-load STACK_NAME=<stack-name> [REGION=...] [DRY_RUN=1])
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/load_probe.py --stack-name $(STACK_NAME) $(if $(REGION),--region $(REGION),) $(if $(DRY_RUN),--dry-run,) $(LOAD_PROBE_ARGS)

# Usage: make stacktest-decision-window STACK_NAME=<host> [INSTALL=1] [UNINSTALL=1]
#        [BUCKET_BASENAME=<artifacts bucket basename>] [REGION=<region>]
#        make stacktest-decision-window ENDPOINT=<decider function or alias ARN>
#        make stacktest-decision-window DRY_RUN=1
# Decision-model window check (#2051): sends the largest request each caller
# builds (section classification and extraction confidence, in text, both and
# images, at the largest max_pages and the max_input_tokens cap) to a DEPLOYED
# Strands Decider, plus calibration probes either side of its window, and fails
# when a request is refused for its size, when a measured token count beats the
# estimate plus PROMPT_RESERVE_TOKENS, or when the window, prompt or image cost no
# longer matches the constants in idp_common.decision_model. With STACK_NAME the
# endpoint is the decision-model-decider extension's DeciderEndpoint output;
# INSTALL=1 installs the extension on that host from this checkout first (and
# refuses if it is already there); UNINSTALL=1, with INSTALL=1, deletes the
# extension stack this run created afterwards. Only 1, true or yes turn either on.
# The host stack is never touched.
# DRY_RUN=1 builds and estimates the requests offline. Opt-in, in neither CI.
# Exit 0 = PASS, 1 = FAIL, 2 = could not run. Report:
# ./scratch/window-check/<timestamp>/report.json.
stacktest-decision-window: ## Decision-model window check: the callers' largest requests against a deployed decider (STACK_NAME=... [INSTALL=1] [UNINSTALL=1], or ENDPOINT=...; DRY_RUN=1 touches nothing)
ifeq ($(DRY_RUN)$(STACK_NAME)$(ENDPOINT),)
	$(error Set STACK_NAME=<host stack>, ENDPOINT=<decider ARN> or DRY_RUN=1. Usage: make stacktest-decision-window STACK_NAME=<host> [INSTALL=1] [UNINSTALL=1])
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/decision_model_window_check.py $(if $(DRY_RUN),--dry-run,$(if $(ENDPOINT),--endpoint $(ENDPOINT),--stack-name $(STACK_NAME))) $(if $(REGION),--region $(REGION),) $(if $(filter 1 true yes,$(INSTALL)),--install,) $(if $(filter 1 true yes,$(UNINSTALL)),--uninstall,) $(if $(BUCKET_BASENAME),--bucket-basename $(BUCKET_BASENAME),)

# Usage: make stacktest-pii-tokenize STACK_NAME=<host> [REGION=<region>] [INSTALL=1] [UNINSTALL=1] [BUCKET_BASENAME=<basename>]
# PII Anonymization tokenize-and-restore live check against a DEPLOYED host stack:
# one generated document with synthetic values goes through a temporary tokenize
# profile (with detect_on_parsed_text and detect_on_confidence_text on), and the
# check fails if a value survives in any text artifact in the Output bucket, if an
# extracted field holds no token or a token of the wrong address component, or if
# the restored result puts a value in the wrong field. It refuses to run when the
# installed extension's version is not this checkout's feature.yaml version;
# INSTALL=1 installs or updates it from the checkout, and UNINSTALL=1 removes an
# extension this run installed, with the two buckets its template retains. The
# profile and the document are always removed. Opt-in; in CI it is the weekly
# variant probe `piitok`. Exit 0 = PASS, 1 = FAIL, 2 = could not run.
stacktest-pii-tokenize: ## PII tokenize-and-restore live check: synthetic document through a temporary tokenize profile (STACK_NAME=... [INSTALL=1] [UNINSTALL=1])
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-pii-tokenize STACK_NAME=<host> [INSTALL=1] [UNINSTALL=1])
endif
	$(RUN_FIRST_PARTY) scripts/pii_tokenize_live_check.py --stack-name $(STACK_NAME) $(if $(REGION),--region $(REGION),) $(if $(filter 1 true yes,$(INSTALL)),--install,) $(if $(filter 1 true yes,$(UNINSTALL)),--uninstall,) $(if $(BUCKET_BASENAME),--bucket-basename $(BUCKET_BASENAME),)

# Usage: make stacktest-review-routing STACK_NAME=<stack-name> [REGION=<region>] [STATE_FILE=<path>]
# Review routing and run plan check against a DEPLOYED stack. Creates the review
# queues approvals, compliance and specialist and the profile
# review-routing-showcase when they do not exist, a temporary Annotator, Reviewer,
# Author and Admin, and uploads the showcase samples. It then reads the execution
# history of every run it causes: where each sample lands, that a Test Studio
# document is not routed, where a run starts after a completed, a rejected and a
# sent-back review and after a reprocess from a later step, who may save routing
# rules, the fallback to the Default queue, the routing test and the DMN
# conversion. The cleanup always runs afterwards and removes what the check
# created; a queue or profile that existed before is kept. Processes the lending
# package twice, so allow most of an hour. Exit 0 = PASS, 1 = FAIL, 2 = a check
# errored or was skipped.
_REVIEW_ROUTING_ARGS = --stack-name $(STACK_NAME) $(if $(REGION),--region $(REGION),) --state-file $(if $(STATE_FILE),$(STATE_FILE),scratch/review-routing-live-$(STACK_NAME).json)
stacktest-review-routing: ## Review routing live check: where documents are routed and where each run starts, read from the execution histories (STACK_NAME=...; creates and removes temporary queues, a profile, users and documents)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-review-routing STACK_NAME=<stack-name> [REGION=...])
endif
	@$(RUN_FIRST_PARTY) scripts/review_routing_live_check.py scenarios $(_REVIEW_ROUTING_ARGS); checked=$$?; \
	$(RUN_FIRST_PARTY) scripts/review_routing_live_check.py cleanup $(_REVIEW_ROUTING_ARGS); cleaned=$$?; \
	if [ $$checked -ne 0 ]; then exit $$checked; fi; exit $$cleaned

# Live authorization checks that need real AWS behaviour rather than mocks, but
# NOT a deployed stack: each creates its own throwaway Cognito pool / state
# machines / IAM roles and deletes them again. Not in CI (they create IAM roles).
# See .claude/skills/live-auth-checks/SKILL.md.
live-auth-checks: ## Live authorization checks vs real AWS (throwaway resources, no stack needed)
	@echo "Running live authorization checks (creates and deletes throwaway resources)..."
	$(PYTHON) scripts/security/live_checks/verify_idp_group_mapping.py
	$(PYTHON) scripts/security/live_checks/verify_execution_scope.py
	@echo -e "$(GREEN)✅ Live authorization checks passed$(NC)"

# Federated sign-in verification. Needs a stack deployed against the throwaway
# OIDC provider — see .claude/skills/live-auth-checks/SKILL.md for the sequence, since
# the provider has to exist before the stack that federates to it.
verify-idp-federation: ## Federated sign-in checks vs a deployed stack (STACK_NAME, IDP_FUNCTION, POOL_ID, CLIENT_ID, DOMAIN, TRIGGER_FUNCTION)
ifndef STACK_NAME
	$(error STACK_NAME is not set. See .claude/skills/live-auth-checks/SKILL.md)
endif
	$(RUN_FIRST_PARTY) scripts/security/live_checks/verify_federated_signin.py \
	    --stack-name $(STACK_NAME) \
	    --region $(if $(REGION),$(REGION),us-west-2) \
	    --idp-function $(IDP_FUNCTION) \
	    --idp-name $(if $(IDP_NAME),$(IDP_NAME),VerifyIdP) \
	    --trigger-function $(TRIGGER_FUNCTION) \
	    --pool-id $(POOL_ID) \
	    --client-id $(CLIENT_ID) \
	    --domain $(DOMAIN)

# Live tenant-isolation check against a stack deployed with TenantIsolationMode=Strict.
# Creates throwaway profiles, tenants, users, IAM roles and an access point stack,
# and removes them. In CI it runs only as the weekly variant-probe `tenancy` probe,
# on a throwaway Strict stack; `make stacktest-tenancy` is that probe run by hand.
# See docs/multi-tenancy.md.
verify-tenant-isolation: ## Live tenant-isolation checks vs a Strict stack (STACK_NAME, REGION, YES=1 to skip the prompt)
ifndef STACK_NAME
	$(error STACK_NAME is not set. See docs/multi-tenancy.md)
endif
	$(RUN_FIRST_PARTY) scripts/security/live_checks/verify_tenant_isolation.py \
	    --stack-name $(STACK_NAME) \
	    --region $(if $(REGION),$(REGION),us-west-2) $(if $(YES),--yes)

# Live check of tenant grants from the IdP claim (TenantGrantSource=IdpClaim), against
# a stack federated to the throwaway OIDC provider driven to issue Entra-shaped
# tokens (a `roles` app-role claim). See .claude/skills/live-auth-checks/SKILL.md.
verify-tenant-grants-federation: ## Tenant grants from the IdP claim vs a federated stack (STACK_NAME, REGION, IDP_FUNCTION, IDP_NAME, POOL_ID, CLIENT_ID, DOMAIN)
ifndef STACK_NAME
	$(error STACK_NAME is not set. See .claude/skills/live-auth-checks/SKILL.md)
endif
	$(RUN_FIRST_PARTY) scripts/security/live_checks/verify_tenant_grants_federation.py \
	    --stack-name $(STACK_NAME) \
	    --region $(if $(REGION),$(REGION),us-west-2) \
	    --idp-function $(IDP_FUNCTION) \
	    --idp-name $(if $(IDP_NAME),$(IDP_NAME),VerifyIdP) \
	    --pool-id $(POOL_ID) \
	    --client-id $(CLIENT_ID) \
	    --domain $(DOMAIN)

# Usage: make ux-test STACK_NAME=<stack-name> [REGION=<region>] [GROUP=Admin]
# Browser-driven UX test. Not a self-contained target on purpose: the browsing and
# the usability judgement are done by the agent following
# .claude/skills/ux-test/SKILL.md, so this prepares a throwaway session and prints what
# to do next rather than pretending a shell script can assess a user experience.
ux-test: ## Set up a browser UX-test session (requires STACK_NAME; see .claude/skills/ux-test/SKILL.md; ux-record-deps for recording)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make ux-test STACK_NAME=<stack-name> [REGION=... GROUP=...])
endif
	@echo "Creating a throwaway UX-test session for $(STACK_NAME)..."
	@$(RUN_FIRST_PARTY) scripts/ux_test_session.py setup $(STACK_NAME) \
	    --group $(if $(GROUP),$(GROUP),Admin) \
	    $(if $(REGION),--region $(REGION),)
	@echo -e "$(YELLOW)Now drive the flows in scripts/ux_flows.yaml — see .claude/skills/ux-test/SKILL.md$(NC)"
	@echo -e "$(YELLOW)Remember to run the teardown command printed above.$(NC)"

# The UX review recorder (scripts/ux_recorder.py) needs ffmpeg/ffprobe for the
# video, boto3 for Polly narration and Pillow for the title/end cards. This only
# checks; the recording itself is driven by the agent between browser steps.
ux-record-deps: ## Check the tools the UX review recorder needs (ffmpeg, ffprobe, boto3, Pillow)
	@$(PYTHON) scripts/ux_recorder.py deps

# Reports default under ./scratch (gitignored) so a manual run never litters the
# working tree; override the location with REPORT_DIR=.
stacktest-zap: ## ZAP DAST scan (STACK_NAME=... [REPORT_DIR=./dir] or self-deploy w/ TEMPLATE_URL=...)
	IDP_ZAP_REPORT_DIR=$(if $(REPORT_DIR),$(REPORT_DIR),./scratch/zap-reports) $(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py zapdast $(_STACKTEST_ARGS)

stacktest-hosting-global: ## APIGateway GLOBAL hosting variant
	$(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py apigw $(_STACKTEST_ARGS)

stacktest-waf: ## WAF-enabled hosting variant
	$(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py waf $(_STACKTEST_ARGS)

stacktest-hosting-private: ## APIGateway PRIVATE (VPC) hosting variant (needs VPC_ID=...)
	$(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py apigwpriv $(_STACKTEST_ARGS)

stacktest-jobsapi: ## Jobs API (VPC) variant (needs VPC_ID=...)
	$(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py jobsapi $(_STACKTEST_ARGS)

# Runs the same harness as verify-tenant-isolation. Against STACK_NAME, that stack must
# already be TenantIsolationMode=Strict; the self-deploy form deploys one. Either way it
# creates and removes throwaway profiles, tenants, users, two IAM roles and an access
# point stack. See docs/multi-tenancy.md.
stacktest-tenancy: ## Tenant isolation (TenantIsolationMode=Strict) variant: runs verify-tenant-isolation (STACK_NAME=... or self-deploy w/ TEMPLATE_URL=...)
	$(RUN_FIRST_PARTY) scripts/sdlc/run_stacktest.py tenancy $(_STACKTEST_ARGS)

# --- Template-TRANSFORM deploy tests (--headless / --govcloud) ---------------
# These do NOT go through run_stacktest.py: every probe there deploys the
# STANDARD template with different parameters, whereas these deploy the
# TRANSFORMED template via the documented user path (idp-cli deploy --headless /
# --govcloud --from-code .) and then process a real sample document. That is the
# only tier that can prove a transform produces a DEPLOYABLE stack — the gap that
# shipped issues #676, #677 and the SuppressAdminInvite dangling parameter.
# Each run is a full publish + deploy (~1h+). Not wired into CI; see
# .claude/skills/transform-deploy-test/SKILL.md.
_TRANSFORM_ARGS = $(if $(REGION),--region $(REGION),) \
	$(if $(ADMIN_EMAIL),--admin-email $(ADMIN_EMAIL),) \
	$(if $(STACK_NAME),--stack-name $(STACK_NAME),) \
	$(if $(KEEP),--keep,) $(if $(SKIP_DOC_TEST),--skip-doc-test,) \
	$(if $(JSON_OUT),--json-out $(JSON_OUT),) \
	$(if $(PHASE),--phase $(PHASE),) \
	$(if $(STATE_FILE),--state-file $(STATE_FILE),)

transform-deploy-test-list: ## List the transform deploy-tests
	$(RUN_FIRST_PARTY) scripts/sdlc/transform_deploy_test.py --list

transform-deploy-test-headless: ## Deploy a REAL --headless stack + process a sample doc
	$(RUN_FIRST_PARTY) scripts/sdlc/transform_deploy_test.py headless $(_TRANSFORM_ARGS)

transform-deploy-test-govcloud: ## Deploy a REAL --govcloud stack + process a sample doc (REGION=us-gov-west-1 for a true GovCloud run)
	$(RUN_FIRST_PARTY) scripts/sdlc/transform_deploy_test.py govcloud $(_TRANSFORM_ARGS)

transform-deploy-test-all: ## Both transform deploy-tests, one after the other
	$(RUN_FIRST_PARTY) scripts/sdlc/transform_deploy_test.py both $(_TRANSFORM_ARGS)

# Seller Entitlement Service e2e. Not a main-stack variant, so it does not go
# through run_stacktest.py: it deploys its own standalone stack (into a seller
# account) and tears it down again.
#
# This is the guard for deploy-time defects, which the offline suites structurally
# cannot see. Both real failures in this service so far — SAM's CALLER_CREDENTIALS
# default conflicting with the resource policy, and the missing account-level API
# Gateway CloudWatch role — were caught only by attempting a deploy.
#
# Needs no real Marketplace listing: every assertion is a refusal, so it registers
# a synthetic product id and skips the ownership check.
stacktest-seller: ## Seller Entitlement Service e2e: deploy throwaway stack, probe live API, teardown
	feature-platform/seller-entitlement-service/tests/stacktest.sh \
	    $(if $(STACK_NAME),--stack-name $(STACK_NAME)) \
	    $(if $(REGION),--region $(REGION)) \
	    $(if $(NO_TEARDOWN),--no-teardown)

# Network reach of the analytics agent's Python interpreter. Needs no IDP stack:
# it starts a session on the AWS-managed Bedrock AgentCore Code Interpreter the
# analytics tool uses, runs a fixed probe program in it, and compares what it
# reaches with the posture recorded in scripts/sdlc/sandbox_network_probe.py.
# Creates and deletes its own throwaway bucket (ab-sandbox-probe-<random>).
# Exit 0 = matches the recorded posture, 1 = differs, 2 = could not run.
# Manual only: no CI job runs it (see .claude/skills/run-stack-tests/SKILL.md).
stacktest-sandbox-network: ## Analytics interpreter network reach: DNS, HTTPS, S3 presigned PUT, raw TCP, credential presence (no stack; [REGION=us-west-2])
	$(RUN_FIRST_PARTY) scripts/sdlc/sandbox_network_probe.py --region $(if $(REGION),$(REGION),us-west-2) $(if $(JSON_OUT),--json-out $(JSON_OUT),)

# AWS Continuum (`aws securityagent`) penetration test of a throwaway stack. A
# per-release validation tier, MANUAL ONLY: no CI schedule runs it, because one run
# bills up to about 50 USD per task-hour (MAX_TASK_HOURS, at least 20, is the cap).
# It deploys a CloudFront proxy (scripts/sdlc/cfn/continuum-proxy.yml, the host whose
# ownership the service verifies) and an IDP stack behind it, or reuses STACK_NAME,
# creates test users, a service role and a context bucket, and creates the pentest.
# Nothing is started without CONFIRM=1. DRY_RUN=1 prints the plan and touches nothing.
#   make stacktest-continuum DRY_RUN=1 MAX_TASK_HOURS=20 TEMPLATE_URL=<idp-main.yaml> ADMIN_EMAIL=<you>
#   make stacktest-continuum CONFIRM=1 MAX_TASK_HOURS=20 TEMPLATE_URL=<idp-main.yaml> ADMIN_EMAIL=<you> [REGION=us-west-2]
#   make stacktest-continuum ACTION=teardown RUN_ID=<id from the run>
# Optional: STACK_NAME (reuse; its CustomDomainUrl is updated), RUN_ID, REPORT_DIR
# (default ./scratch/continuum/<run id>), KEEP_AGENT_SPACE=0 (also delete the agent
# space and its findings), NO_TEARDOWN=1. Exit 0 = job completed and exported,
# 1 = teardown left something behind, 2 = could not run or the job did not complete.
# Findings are not a pass/fail verdict; triage them (see run-stack-tests).
stacktest-continuum: ## AWS Continuum pentest of a throwaway stack (MAX_TASK_HOURS>=20 + TEMPLATE_URL/ADMIN_EMAIL or STACK_NAME; CONFIRM=1 starts the job, DRY_RUN=1 touches nothing; costs up to ~$50/task-hour)
ifneq ($(ACTION),teardown)
ifndef MAX_TASK_HOURS
	$(error MAX_TASK_HOURS is not set (at least 20). Usage: make stacktest-continuum MAX_TASK_HOURS=20 TEMPLATE_URL=<idp-main.yaml> ADMIN_EMAIL=<email> [CONFIRM=1] [DRY_RUN=1])
endif
else
ifndef RUN_ID
	$(error RUN_ID is not set. Usage: make stacktest-continuum ACTION=teardown RUN_ID=<id>)
endif
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/continuum_pentest.py \
	    $(if $(ACTION),--action $(ACTION),) \
	    $(if $(REGION),--region $(REGION),) \
	    $(if $(RUN_ID),--run-id $(RUN_ID),) \
	    $(if $(STACK_NAME),--stack-name $(STACK_NAME),) \
	    $(if $(TEMPLATE_URL),--template-url $(TEMPLATE_URL),) \
	    $(if $(ADMIN_EMAIL),--admin-email $(ADMIN_EMAIL),) \
	    $(if $(MAX_TASK_HOURS),--max-task-hours $(MAX_TASK_HOURS),) \
	    $(if $(REPORT_DIR),--output-dir $(REPORT_DIR),) \
	    $(if $(filter 1,$(CONFIRM)),--confirm,) \
	    $(if $(filter 1,$(DRY_RUN)),--dry-run,) \
	    $(if $(filter 1,$(NO_TEARDOWN)),--no-teardown,) \
	    $(if $(filter 0,$(KEEP_AGENT_SPACE)),--no-keep-agent-space,)

# Release-vs-release benchmark audit (alias to benchmark-release).
stacktest-benchmark: benchmark-release ## Release benchmark audit (alias: benchmark-release)

# In-place stack upgrade validation (X→Y). No standalone harness in-repo yet —
# see .claude/skills/test-upgrade/SKILL.md for the procedure.
stacktest-upgrade: ## Show how to run the in-place upgrade test (see test-upgrade skill)
	@echo "Upgrade testing is documented in .claude/skills/test-upgrade/SKILL.md"
	@echo "It deploys a FROM release, update-stacks to a TO release, and watches"
	@echo "the UpdateDefaultConfigG2 custom resource. Follow that skill's steps."

# In-place migration of an awslabs/genai-idp-terraform deployment onto this
# repository's Terraform module: deploys the pinned upstream tag as OLD_NAME, seeds
# it (documents, users, a config edit, a baseline and test set), runs every phase of
# `idp-cli terraform migrate-from-genai-idp-terraform` with --apply onto a new
# deployment NEW_NAME of TERRAFORM_MODULE_URL, verifies nothing was lost and the old
# passwords still sign in, then destroys both and sweeps what they retained. Measured
# at 166 minutes, 76 of them waiting on DynamoDB's TTL intervals. Tears down on failure too, unless KEEP=1 or STOP_AFTER=<phase>; RESUME=1
# continues a stopped or failed run from WORK_DIR. UPSTREAM_TAG=<tag> picks one of the
# upstream releases the driver pins (default: the release a RESUME=1 run recorded,
# else the newest; `rotate` takes this week's, as the weekly schedule does). VARIANT=mcp
# also deploys upstream's MCP integration and runs the guide's manual procedure for it
# before plan (VARIANT=mcp-datasets adds both test datasets). See docs/testing.md and
# .claude/skills/release-validation/SKILL.md (tier J).
#   make stacktest-terraform-migration OLD_NAME=gitf2 NEW_NAME=gitfnew2 \
#       TERRAFORM_MODULE_URL=https://.../idp-terraform-<version>.zip
_TFMIG_ARGS = --old-name $(OLD_NAME) --new-name $(NEW_NAME) \
	--terraform-module-url $(TERRAFORM_MODULE_URL) \
	$(if $(REGION),--region $(REGION),) \
	$(if $(WORK_DIR),--work-dir $(WORK_DIR),) \
	$(if $(TERRAFORM_BIN),--terraform-bin $(TERRAFORM_BIN),) \
	$(if $(EXPECTED_ACCOUNT),--expected-account $(EXPECTED_ACCOUNT),) \
	$(if $(STOP_AFTER),--stop-after $(STOP_AFTER),) \
	$(if $(UPSTREAM_TAG),--upstream-tag $(UPSTREAM_TAG),) \
	$(if $(VARIANT),--variant $(VARIANT),) \
	$(if $(KEEP),--keep,) $(if $(RESUME),--resume,)

stacktest-terraform-migration: ## Migrate a live genai-idp-terraform deployment onto the built-in module in place, verify, tear both down (OLD_NAME= NEW_NAME= TERRAFORM_MODULE_URL=)
ifndef OLD_NAME
	$(error OLD_NAME is not set. Usage: make stacktest-terraform-migration OLD_NAME=<prefix> NEW_NAME=<stack> TERRAFORM_MODULE_URL=<zip url>)
endif
ifndef NEW_NAME
	$(error NEW_NAME is not set. Usage: make stacktest-terraform-migration OLD_NAME=<prefix> NEW_NAME=<stack> TERRAFORM_MODULE_URL=<zip url>)
endif
ifndef TERRAFORM_MODULE_URL
	$(error TERRAFORM_MODULE_URL is not set: the module zip `idp-cli publish --terraform` prints)
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/terraform_migration_test.py $(_TFMIG_ARGS)

# In-place upgrade of a Terraform deployment between two releases of the module:
# deploys FROM_MODULE_URL as STACK_NAME, seeds it (documents, users, a config edit,
# a baseline and a test set), runs `idp-cli deploy --terraform` again against
# TO_MODULE_URL, and verifies that every bucket, table, user pool and key kept its
# physical identity, that the data in them is unchanged, that both users still sign
# in with their old passwords, and that a new document still processes. It never
# passes --terraform-allow-replace-stateful, so a plan the deploy guard refuses
# fails the run. The Terraform counterpart of stacktest-upgrade. Budget about two
# and a half hours. Tears down on failure too, unless KEEP=1 or STOP_AFTER=<phase>;
# RESUME=1 continues a stopped or failed run from WORK_DIR. See docs/testing.md and
# .claude/skills/release-validation/SKILL.md (tier K).
#   make stacktest-terraform-upgrade STACK_NAME=tfup1 ADMIN_EMAIL=you@example.com \
#       FROM_MODULE_URL=https://.../idp-terraform-<old>.zip \
#       TO_MODULE_URL=https://.../idp-terraform-<new>.zip
_TFUP_ARGS = --stack-name $(STACK_NAME) --admin-email $(ADMIN_EMAIL) \
	--from-module-url $(FROM_MODULE_URL) --to-module-url $(TO_MODULE_URL) \
	$(if $(REGION),--region $(REGION),) \
	$(if $(WORK_DIR),--work-dir $(WORK_DIR),) \
	$(if $(TERRAFORM_BIN),--terraform-bin $(TERRAFORM_BIN),) \
	$(if $(PARAMETERS),--parameters $(PARAMETERS),) \
	$(if $(EXPECTED_ACCOUNT),--expected-account $(EXPECTED_ACCOUNT),) \
	$(if $(STOP_AFTER),--stop-after $(STOP_AFTER),) \
	$(if $(KEEP),--keep,) $(if $(RESUME),--resume,)

stacktest-terraform-upgrade: ## Upgrade a live Terraform deployment from one release's module to another in place, verify nothing was lost, tear it down (STACK_NAME= ADMIN_EMAIL= FROM_MODULE_URL= TO_MODULE_URL=)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-terraform-upgrade STACK_NAME=<stack> ADMIN_EMAIL=<email> FROM_MODULE_URL=<zip url> TO_MODULE_URL=<zip url>)
endif
ifndef ADMIN_EMAIL
	$(error ADMIN_EMAIL is not set: the first deploy sends it a temporary password)
endif
ifndef FROM_MODULE_URL
	$(error FROM_MODULE_URL is not set: the module zip of the release to upgrade FROM)
endif
ifndef TO_MODULE_URL
	$(error TO_MODULE_URL is not set: the module zip to upgrade TO, which `idp-cli publish --terraform` prints)
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/terraform_upgrade_test.py $(_TFUP_ARGS)

# The Terraform module deployed where every cloudformation: action is denied: runs
# `idp-cli deploy --terraform --terraform-no-label` with credentials assumed from
# DEPLOY_ROLE_ARN (default: the role of your own session, which must trust itself)
# with a session policy that denies cloudformation:*, after a probe proves the
# deny bites; then re-plans under the same deny (must be empty), checks no label
# stack exists, processes samples/lending_package.pdf, installs, re-plans,
# updates and uninstalls the sample extension with idp-feature-cli deploy
# --terraform under the same deny, installs and uninstalls it with the extension
# Terraform runner through the web UI's API, and fails if CloudTrail recorded any
# CloudFormation or Cloud Control call by those sessions, the runner's roles or
# the deployment's roles. A role-chained session lasts one hour, so the apply must
# finish inside it. Needs cloudtrail:LookupEvents, a deploy role that may create
# ECS clusters and task definitions, and a default VPC. Budget about two hours.
# STACK_NAME defaults to nocfn-MMDD-HHMM (required with RESUME=1).
# Tears down on failure too, unless KEEP=1 or STOP_AFTER=<phase>; RESUME=1
# continues a stopped or failed run from WORK_DIR. See docs/testing.md and
# docs/terraform.md ("What still uses CloudFormation").
# A MODULE_URL naming the headless module (idp-terraform-headless-<version>.zip,
# which every release publishes) tests that module the same way, without the
# extension and runner phases: the headless module has no web UI, Cognito or
# feature platform. That run is the headless module's apply test.
#   make stacktest-terraform-no-cloudformation \
#       MODULE_URL=https://.../idp-terraform-<version>.zip [STACK_NAME=nocfn1]
#   make stacktest-terraform-no-cloudformation \
#       MODULE_URL=https://.../idp-terraform-headless-<version>.zip
_TFNOCFN_ARGS = --module-url $(MODULE_URL) \
	$(if $(STACK_NAME),--stack-name $(STACK_NAME),) \
	$(if $(ADMIN_EMAIL),--admin-email $(ADMIN_EMAIL),) \
	$(if $(REGION),--region $(REGION),) \
	$(if $(WORK_DIR),--work-dir $(WORK_DIR),) \
	$(if $(TERRAFORM_BIN),--terraform-bin $(TERRAFORM_BIN),) \
	$(if $(DEPLOY_ROLE_ARN),--deploy-role-arn $(DEPLOY_ROLE_ARN),) \
	$(if $(PARAMETERS),--parameters $(PARAMETERS),) \
	$(if $(EXPECTED_ACCOUNT),--expected-account $(EXPECTED_ACCOUNT),) \
	$(if $(STOP_AFTER),--stop-after $(STOP_AFTER),) \
	$(if $(KEEP),--keep,) $(if $(RESUME),--resume,)

stacktest-terraform-no-cloudformation: ## Deploy the Terraform module (standard or headless) with every cloudformation: action denied, process a document, install and uninstall an extension with the CLI and the runner (standard only), check CloudTrail for CloudFormation calls, tear it down (MODULE_URL= [STACK_NAME=] [DEPLOY_ROLE_ARN=])
ifndef MODULE_URL
	$(error MODULE_URL is not set. Usage: make stacktest-terraform-no-cloudformation MODULE_URL=<zip url> [STACK_NAME=<stack>] [DEPLOY_ROLE_ARN=<role arn>])
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/terraform_no_cloudformation_test.py $(_TFNOCFN_ARGS)

# The CloudFormation in-place upgrade with an extension installed: deploys the
# newest published release's version-pinned idp-main_<version>.yaml (or
# FROM_VERSION's), installs that release's published docs-by-status extension,
# processes one document, creates an Admin and saves a profile, then checks that
# updating the main stack first is refused by `idp-cli upgrade check` and by
# ImageBootstrapPreflight naming the extension and rolls back, updates the
# extension and then the main stack to TO_TEMPLATE_URL (the idp-main.yaml
# `idp-cli publish` prints; the extension template beside it is used), runs the
# integration suite's Step 3, and verifies the extension, the seed, the upgrade
# shim and both neutralisers before deleting both stacks. ROLE_ARN and
# PERMISSIONS_BOUNDARY_ARN are a CloudFormation service role and the boundary it
# requires, for every stack. Budget about an hour and a half. Tears down
# on failure too, unless KEEP=1 or STOP_AFTER=<phase>; RESUME=1 continues a stopped
# or failed run from WORK_DIR. See docs/testing.md and
# .claude/skills/release-validation/SKILL.md (tier N).
#   make stacktest-cfn-upgrade STACK_NAME=cfnup1 \
#       TO_TEMPLATE_URL=https://s3.<region>.amazonaws.com/<bucket>/<prefix>/idp-main.yaml
_CFNUP_ARGS = --stack-name $(STACK_NAME) --to-template-url $(TO_TEMPLATE_URL) \
	$(if $(FROM_VERSION),--from-version $(FROM_VERSION),) \
	$(if $(ADMIN_EMAIL),--admin-email $(ADMIN_EMAIL),) \
	$(if $(REGION),--region $(REGION),) \
	$(if $(WORK_DIR),--work-dir $(WORK_DIR),) \
	$(if $(ROLE_ARN),--role-arn $(ROLE_ARN),) \
	$(if $(PERMISSIONS_BOUNDARY_ARN),--permissions-boundary-arn $(PERMISSIONS_BOUNDARY_ARN),) \
	$(if $(EXPECTED_ACCOUNT),--expected-account $(EXPECTED_ACCOUNT),) \
	$(if $(STOP_AFTER),--stop-after $(STOP_AFTER),) \
	$(if $(KEEP),--keep,) $(if $(RESUME),--resume,)

stacktest-cfn-upgrade: ## Upgrade a live CloudFormation stack of the newest release, with an extension installed, to a build in the documented order, verify nothing was lost, tear it down (STACK_NAME= TO_TEMPLATE_URL= [FROM_VERSION=] [ROLE_ARN=])
ifndef TO_TEMPLATE_URL
	$(error TO_TEMPLATE_URL is not set: the idp-main.yaml to upgrade TO, which `idp-cli publish` prints. Usage: make stacktest-cfn-upgrade STACK_NAME=<stack> TO_TEMPLATE_URL=<url>)
endif
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make stacktest-cfn-upgrade STACK_NAME=<stack> TO_TEMPLATE_URL=<url>)
endif
	$(RUN_FIRST_PARTY) scripts/sdlc/cfn_upgrade_test.py $(_CFNUP_ARGS)

##@ UI Development

# ⚠️ EVERY TARGET IN THIS SECTION SHARES ONE src/ui/node_modules, AND EVERY ONE WHOSE
# RECIPE RUNS $(NPM_CI) WIPES IT. `npm ci` deletes node_modules before rebuilding it,
# by design. Each of those targets then runs a node tool out of that same tree. So
# two UI targets at once in ONE checkout corrupt each other, and the loser does not
# report contention — it reports a missing or half-deleted module from whatever
# package the other lane was unpacking (issue #1447). The set of targets is pinned
# by UI_TARGETS in scripts/tests/test_ui_deps_lock.py, which fails when one joins or
# leaves; no count is written here for that reason.
#
# `make lint-cicd` performs some of them itself (ui-lint, check-ui-i18n-catalog,
# check-ui-string-debt, ui-build-only, codegen-check — pinned as
# TARGETS_LINT_CICD_PERFORMS in the same test), so lint-cicd PLUS ANY ONE UI TARGET
# is enough to collide. The realistic composition is "lint in one lane, UI tests in
# another", which looks like two unrelated things and is not.
#
# $(UI_DEPS_LOCK) is why that is now safe rather than merely documented: it holds
# an exclusive lock for the whole command, so a second UI target waits instead of
# racing. Uncontended it costs one exec and prints nothing; contended it says it is
# waiting and gives up with an error after UI_DEPS_LOCK_WAIT_SECONDS (default 900,
# settable either as `make <target> UI_DEPS_LOCK_WAIT_SECONDS=n` or in the
# environment) rather than blocking forever. There is no stale-lock state — the kernel
# drops the lock when the holder exits, however it exits. The full rationale,
# including why nesting cannot deadlock, is in the script's header.
#
# Two residuals, stated so a green run is not over-read. `ui-start`'s dev SERVER
# runs unlocked (it is long-lived, and holding the lock for hours would block every
# gate), so its `npm ci` is guarded but its `npm run start` is not — do not reinstall
# UI deps under a running dev server. And a target invoked NOT through make, by
# running `npm` in src/ui by hand, takes no lock at all.
UI_DEPS_LOCK := scripts/ui_deps_lock.sh

# Usage: make ui-start STACK_NAME=<stack-name>
ui-start: ## Start UI dev server (requires STACK_NAME for .env generation)
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make ui-start STACK_NAME)
endif
	@if [ -n "$(STACK_NAME)" ]; then \
		echo "Retrieving .env configuration from stack $(STACK_NAME)..."; \
		ENV_CONTENT=$$(aws cloudformation describe-stacks \
			--stack-name $(STACK_NAME) \
			--query "Stacks[0].Outputs[?OutputKey=='WebUITestEnvFile'].OutputValue" \
			--output text 2>/dev/null); \
		if [ -z "$$ENV_CONTENT" ] || [ "$$ENV_CONTENT" = "None" ]; then \
			echo -e "$(RED)ERROR: Could not retrieve WebUITestEnvFile from stack $(STACK_NAME)$(NC)"; \
			echo -e "$(YELLOW)Make sure the stack exists and has completed deployment.$(NC)"; \
			exit 1; \
		fi; \
		echo "$$ENV_CONTENT" > src/ui/.env; \
		echo -e "$(GREEN)✅ Created src/ui/.env from stack outputs$(NC)"; \
	fi
	@if [ ! -f src/ui/.env ]; then \
		echo -e "$(RED)ERROR: src/ui/.env not found$(NC)"; \
		echo -e "$(YELLOW)Either provide STACK_NAME to auto-generate, or create .env manually.$(NC)"; \
		echo -e "$(YELLOW)Usage: make ui-start STACK_NAME=<your-stack-name>$(NC)"; \
		exit 1; \
	fi
	@echo "Installing UI dependencies..."
	$(UI_DEPS_LOCK) 'npm ci --prefer-offline --no-audit'
	@echo "Starting UI development server..."
	cd src/ui && npm run start

# `npm ci` wipes and reinstalls node_modules (~1 min). The UI targets below each
# ran it, so a single `make lint-cicd` did it 3× (ui-lint + ui-build-only +
# codegen-check). Set SKIP_NPM_CI=1 when the caller has ALREADY installed UI
# deps (the CI code_checks job installs once in before_script) to make these a
# no-op; unset (local) installs as before.
#
# ⚠️ The skip is a COST optimisation and nothing more. It does not make two UI
# targets safe to run at the same time: the second one still reads node_modules
# while the first may be rebuilding it, which is the half of the hazard that
# produced the missing-eslint-formatter failure in #1447. $(UI_DEPS_LOCK) above is
# what makes concurrency safe, and every target below takes it whether or not the
# install is skipped.
NPM_CI := $(if $(SKIP_NPM_CI),true,npm ci --prefer-offline --no-audit)

# THE GATE CHECKS; THE FIXER FIXES. Never the same invocation.
#
# This recipe used to run `npm run lint -- --fix`, and it is reached from both
# `make lint` and `make lint-cicd` — so in CI it repaired the ephemeral checkout
# and then reported it clean. `prettier/prettier` is configured 'error' in
# src/ui/eslint.config.js and is entirely auto-fixable, which left the UI
# formatting gate with no failure mode at all. `npm run lint` also carried no
# --max-warnings 0, so five warn-level rules (no-unused-vars, no-explicit-any,
# no-shadow, react/no-array-index-key, react/jsx-filename-extension) were
# advisory forever.
#
# `npm run lint` now spells out `--max-warnings 0` and does not fix. Use
# `make ui-lint-fix` to apply what is auto-fixable.
# UI_LINT_NO_SKIP disables the checksum cache for callers that cannot afford a
# skip, and it is deliberately a second variable rather than a reuse of FORCE.
# FORCE is the operator saying "run it anyway"; UI_LINT_NO_SKIP is a property of
# the calling target — `lint-cicd` sets it because its whole purpose is to mirror
# CI, where `.checksum` is gitignored, no stored hash exists and the lint always
# runs. Keeping them apart is what lets the log say WHY the lint ran.
#
# The skip branch reports a SKIP, not a pass. It used to print a green ✅, so a
# warm tree produced a success line for work that did not happen — `npm run
# lint` AND `npm run typecheck`, the second of which the target's name does not
# even imply. Issue #1152.
#
# The checksum is written to `src/ui/.checksum` by its full path, and that is
# load-bearing rather than tidiness. This whole recipe is ONE shell: the lint line
# used to begin `cd src/ui &&`, and the bare `.checksum` that followed it landed in
# src/ui only by inheriting that cd. The lint now runs through $(UI_DEPS_LOCK),
# which is a child process, so this shell stays at the repository root — and a root
# `.checksum` is gitignored as well, so the cache would have gone to a file
# STORED_HASH never reads and simply stopped hitting, with nothing to see.
ui-lint: ## Run UI linting with checksum caching (skips if unchanged). Use FORCE=1 to force re-run; UI_LINT_NO_SKIP=1 forbids the skip.
	@echo "Checking if UI lint is needed..."
	@CURRENT_HASH=$$($(PYTHON) -c "from publish import IDPPublisher; p = IDPPublisher(); print(p.get_directory_checksum('src/ui'))"); \
	STORED_HASH=$$(test -f src/ui/.checksum && cat src/ui/.checksum || echo ""); \
	if [ -n "$(FORCE)" ] || [ -n "$(UI_LINT_NO_SKIP)" ] || [ "$$CURRENT_HASH" != "$$STORED_HASH" ]; then \
		if [ -n "$(FORCE)" ]; then \
			echo "FORCE=1 set - running lint..."; \
		elif [ -n "$(UI_LINT_NO_SKIP)" ]; then \
			echo "UI_LINT_NO_SKIP=1 set by the calling gate - running lint..."; \
		else \
			echo "UI code checksum changed - running lint..."; \
		fi; \
		$(UI_DEPS_LOCK) '$(NPM_CI) && npm run lint && npm run typecheck' || exit 1; \
		echo "$$CURRENT_HASH" > src/ui/.checksum; \
		echo -e "$(GREEN)✅ UI lint and typecheck completed and checksum updated$(NC)"; \
	else \
		echo -e "$(YELLOW)⏭️  UI lint SKIPPED - src/ui matches src/ui/.checksum, so eslint and tsc did NOT run.$(NC)"; \
		echo -e "$(YELLOW)   This is a cache hit, not a pass. Run 'make ui-lint FORCE=1' to check the tree.$(NC)"; \
	fi

ui-lint-fix: ## Auto-fix what eslint can fix in src/ui, then re-run the strict gate
	@echo "Applying eslint --fix to src/ui..."
	@# The `-` prefix is load-bearing. `eslint --fix` exits non-zero when anything
	@# it could NOT fix remains, which is the common case — so without it make
	@# aborts here and the re-check below never runs, leaving the operator with the
	@# fixer's output instead of the gate's. Ignoring this line's status is safe:
	@# the gate runs next and decides the target's exit status.
	-@$(UI_DEPS_LOCK) '$(NPM_CI) && npm run lint:fix'
	@# Deliberately re-runs the CHECKING form, so the exit status reflects what is
	@# left rather than what was repaired.
	@$(MAKE) --no-print-directory ui-lint FORCE=1

ui-build: ## Build UI for production (runs lint + typecheck + vite build)
	@echo "Checking UI build"
	$(UI_DEPS_LOCK) '$(NPM_CI) && npm run build'

ui-build-only: ## Vite production build ONLY (no lint/typecheck) — for CI, where ui-lint already ran them
	@echo "Building UI (vite only; lint+typecheck already done by ui-lint)"
	$(UI_DEPS_LOCK) '$(NPM_CI) && npm run build:checked'

# $(NPM_CI), not a hardcoded `npm ci`. The literal here was not a decision: this
# target landed ten days before NPM_CI existed, and the commit that introduced the
# variable converted the four install sites among the lint/build/codegen gates it
# was speeding up — this one is not in that set. So SKIP_NPM_CI=1 could not make
# this target a no-op, and an install-once-then-skip ordering had to carry it as a
# special case. Nothing in either CI depends on the literal: both inline their own
# `npm ci && npx vitest run --silent` rather than invoking this target.
#
# `ui-start`'s install above stays literal, and that one IS deliberate — it starts
# a dev server, so an install it was told to skip leaves nothing to serve.
ui-test: ## Run UI unit tests (Vitest, jsdom — no browser required)
	@echo "Running UI unit tests..."
	$(UI_DEPS_LOCK) '$(NPM_CI) && npx vitest run'

# THE WRITER for `make check-ui-i18n-catalog`, which is check-only by design (the
# `codegen-check` auto-update is the shape CONTRIBUTING documents as a wart).
ui-i18n-extract: ## Re-extract the UI's English message catalog into src/ui/src/i18n/en.json (then commit it)
	@echo "Extracting UI messages into src/ui/src/i18n/en.json..."
	$(UI_DEPS_LOCK) '$(NPM_CI) && npm run i18n:extract'
	@echo -e "$(GREEN)✅ src/ui/src/i18n/en.json re-extracted. Commit it if it changed.$(NC)"

# The configuration editor's labels, help text and option names come from the
# configuration schema in patterns/unified/template.yaml, not from the UI's source, so
# they are written into a generated messages module that the extraction above reads
# (issue #3061). The UI test suite fails when that module is out of date.
ui-i18n-config-schema: ## Re-write the configuration editor's schema text as UI messages (src/ui/src/components/configuration-layout/config-schema-messages.generated.ts), then run make ui-i18n-extract (issue #3061)
	@echo "Writing the configuration schema's text as UI messages..."
	$(UI_DEPS_LOCK) '$(NPM_CI) && node scripts/i18n/config-schema-messages.mjs'

# ADVISORY BY DESIGN (decision D17 of #1770): this target never fails, so it is
# not a prerequisite of `lint` or `fastlint`, is not in the `lint-cicd` recipe, and
# its name matches none of the check shapes test_ci_gate_parity.py classifies by.
# A missing or stale translation is an English fallback on screen, not a broken
# build; this report makes it visible without turning every English-only string
# into a red gate. Invalid entries are enforced by `check-ui-i18n-catalog` and the
# UI build, and only listed here. Flags go through UI_I18N_COVERAGE_ARGS, e.g.
# `make ui-i18n-coverage UI_I18N_COVERAGE_ARGS=--json` (nothing else is printed,
# so the output is the JSON) or `UI_I18N_COVERAGE_ARGS="--locale fr-CA"`.
UI_I18N_COVERAGE_ARGS ?=
ui-i18n-coverage: ## Report translation coverage for each locale catalog present in src/ui/src/i18n: missing, stale (English changed since translation) and invalid entries; advisory, never fails (issue #1770)
	@# It runs node out of src/ui/node_modules, so it takes the same lock as the UI
	@# targets (issue #1447). Off CI without node_modules it prints a SKIP (not a
	@# report); in CI that is an error. Exit 2 only when no report could be made.
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_coverage.py $(UI_I18N_COVERAGE_ARGS)'

# THE PER-CHANGE TRANSLATION TOOLS (issue #2080), NOT GATES: they call no AWS service and
# no model, no CI job runs them, they are prerequisites of none of `lint`, `fastlint` or
# `lint-cicd`, and their names match none of the check shapes test_ci_gate_parity.py
# classifies by. In the change that edits the English, `ui-i18n-todo` prints the missing
# and stale entries of src/ui/src/i18n/<LOCALE>.json as JSON (nothing else on stdout);
# `ui-i18n-ingest FILE=<list>` writes that list once each entry has a "message",
# refusing any message the build's parity check rejects; `ui-i18n-drop-stale` deletes
# the stale entries (and the dead ones), so the English shows. `todo` and `ingest` run
# node out of src/ui/node_modules (the coverage worker), and `ingest` and `drop-stale`
# write the catalog, which the lock keeps to one writer, so all three take the same lock
# as the UI targets (issue #1447). FILE is taken from the command line only, not from an
# environment variable of that common name.
FILE :=
ui-i18n-todo: ## List the missing and stale entries of src/ui/src/i18n/<LOCALE>.json as JSON, with their English, description and glossary terms, for the change that edits the English to translate (LOCALE=fr-CA) (issue #2080)
	@if [ -z "$(LOCALE)" ]; then echo -e "$(RED)ERROR: LOCALE is required, e.g. make ui-i18n-todo LOCALE=fr-CA$(NC)" >&2; exit 2; fi
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_catalog.py todo --locale $(LOCALE)'

ui-i18n-ingest: ## Write a ui-i18n-todo list, given a "message" per entry, into src/ui/src/i18n/<LOCALE>.json with each entry's sourceHash, refusing any message the build's parity check rejects (LOCALE=fr-CA FILE=<list.json>) (issue #2080)
	@if [ -z "$(LOCALE)" ]; then echo -e "$(RED)ERROR: LOCALE is required, e.g. make ui-i18n-ingest LOCALE=fr-CA FILE=todo.json$(NC)" >&2; exit 2; fi
	@if [ -z "$(FILE)" ]; then echo -e "$(RED)ERROR: FILE is required, e.g. make ui-i18n-ingest LOCALE=fr-CA FILE=todo.json$(NC)" >&2; exit 2; fi
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_catalog.py ingest --locale $(LOCALE) "$(FILE)"'

ui-i18n-drop-stale: ## Delete the stale and dead entries of src/ui/src/i18n/<LOCALE>.json, so the English shows until they are translated again (LOCALE=fr-CA) (issue #2080)
	@if [ -z "$(LOCALE)" ]; then echo -e "$(RED)ERROR: LOCALE is required, e.g. make ui-i18n-drop-stale LOCALE=fr-CA$(NC)" >&2; exit 2; fi
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_catalog.py drop-stale --locale $(LOCALE)'

# A DEVELOPER TOOL, NOT A GATE: it calls Amazon Translate with the developer's own
# AWS credentials, so no CI job runs it, it is a prerequisite of none of `lint`,
# `fastlint` or `lint-cicd`, and its name matches none of the check shapes
# test_ci_gate_parity.py classifies by. It writes the missing and stale entries of
# src/ui/src/i18n/<LOCALE>.json (review and commit them) and a provenance file under
# test-reports/. Flags go through UI_I18N_TRANSLATE_ARGS: start with
# `make ui-i18n-translate LOCALE=fr-CA UI_I18N_TRANSLATE_ARGS=--dry-run`, then e.g.
# `UI_I18N_TRANSLATE_ARGS="--region ca-central-1 --profile <name> --limit 20"`.
LOCALE ?=
UI_I18N_TRANSLATE_ARGS ?=
ui-i18n-translate: ## Draft the missing and stale entries of src/ui/src/i18n/<LOCALE>.json with Amazon Translate, using your AWS credentials (LOCALE=fr-CA; UI_I18N_TRANSLATE_ARGS=--dry-run first) (issue #1770)
	@if [ -z "$(LOCALE)" ]; then echo -e "$(RED)ERROR: LOCALE is required, e.g. make ui-i18n-translate LOCALE=fr-CA$(NC)"; exit 2; fi
	@# It runs node out of src/ui/node_modules, so it takes the same lock as the UI
	@# targets (issue #1447).
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_translate.py --locale $(LOCALE) $(UI_I18N_TRANSLATE_ARGS)'

# A DEVELOPER TOOL, NOT A GATE: it calls Amazon Bedrock with the developer's own AWS
# credentials, so no CI job runs it, it is a prerequisite of none of `lint`,
# `fastlint` or `lint-cicd`, and its name matches none of the check shapes
# test_ci_gate_parity.py classifies by. It changes no catalog: it reviews
# src/ui/src/i18n/<LOCALE>.json and writes a report under test-reports/ for a person
# to act on. Flags go through UI_I18N_REVIEW_ARGS: start with
# `make ui-i18n-review LOCALE=fr-CA UI_I18N_REVIEW_ARGS=--dry-run`, then e.g.
# `UI_I18N_REVIEW_ARGS="--region ca-central-1 --profile <name> --limit 40"`.
UI_I18N_REVIEW_ARGS ?=
ui-i18n-review: ## Review src/ui/src/i18n/<LOCALE>.json with a Bedrock model and write a report, using your AWS credentials (LOCALE=fr-CA; UI_I18N_REVIEW_ARGS=--dry-run first) (issue #1770)
	@if [ -z "$(LOCALE)" ]; then echo -e "$(RED)ERROR: LOCALE is required, e.g. make ui-i18n-review LOCALE=fr-CA$(NC)"; exit 2; fi
	@# It runs node out of src/ui/node_modules (the coverage worker), so it takes the
	@# same lock as the UI targets (issue #1447).
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_review.py --locale $(LOCALE) $(UI_I18N_REVIEW_ARGS)'

# A DEVELOPER TOOL, NOT A GATE: it calls Amazon Bedrock with the developer's own AWS
# credentials, so no CI job runs it, it is a prerequisite of none of `lint`,
# `fastlint` or `lint-cicd`, and its name matches none of the check shapes
# test_ci_gate_parity.py classifies by. It rewrites the entries of
# src/ui/src/i18n/<LOCALE>.json that a ui-i18n-review report flagged, or with
# --refresh every missing and stale entry, writes each answer that passes the
# build's parity check (review and commit them), and writes a provenance file under
# test-reports/. Flags go through UI_I18N_REVISE_ARGS: start with
# `make ui-i18n-revise LOCALE=fr-CA UI_I18N_REVISE_ARGS="--review <report.json> --dry-run"`,
# then e.g. `UI_I18N_REVISE_ARGS="--review <report.json> --region ca-central-1 --profile <name>"`.
UI_I18N_REVISE_ARGS ?=
ui-i18n-revise: ## Rewrite the entries of src/ui/src/i18n/<LOCALE>.json that a review flagged, or with --refresh every missing and stale one, with a Bedrock model, writing only answers that pass the build's parity check, using your AWS credentials (LOCALE=fr-CA; UI_I18N_REVISE_ARGS="--review <report.json> --dry-run" or "--refresh --dry-run" first) (issue #1770)
	@if [ -z "$(LOCALE)" ]; then echo -e "$(RED)ERROR: LOCALE is required, e.g. make ui-i18n-revise LOCALE=fr-CA$(NC)"; exit 2; fi
	@# It runs node out of src/ui/node_modules (the coverage worker), so it takes the
	@# same lock as the UI targets (issue #1447).
	@$(UI_DEPS_LOCK) 'cd "$(CURDIR)" && $(PYTHON) scripts/ui_i18n_revise.py --locale $(LOCALE) $(UI_I18N_REVISE_ARGS)'

##@ Code Generation
codegen: ## Regenerate GraphQL types and operations
	@$(UI_DEPS_LOCK) 'npm run codegen'
	@echo -e "$(GREEN)✅ GraphQL types regenerated. Don't forget to commit the changes.$(NC)"

codegen-check: ## Verify GraphQL codegen output is up-to-date
	@echo "Checking if GraphQL codegen output is up-to-date..."
	@$(UI_DEPS_LOCK) '$(NPM_CI) && npm run codegen'
	@if ! git diff --quiet src/ui/src/graphql/generated/; then \
		if [ -n "$$CI" ] || [ -n "$$GITHUB_ACTIONS" ]; then \
			echo -e "$(RED)ERROR: Generated GraphQL files are out of date!$(NC)"; \
			echo -e "$(YELLOW)Run 'make codegen' and commit the updated files.$(NC)"; \
			git --no-pager diff --stat src/ui/src/graphql/generated/; \
			exit 1; \
		else \
			echo -e "$(YELLOW)Generated GraphQL files were out of date — auto-updated.$(NC)"; \
			git --no-pager diff --stat src/ui/src/graphql/generated/; \
			echo -e "$(YELLOW)Please commit the changes above.$(NC)"; \
		fi \
	else \
		echo -e "$(GREEN)✅ GraphQL codegen output is up-to-date$(NC)"; \
	fi

classes-from-bda: ## Generate standard class catalog from BDA blueprints
	@echo "Generating standard class catalog from BDA standard blueprints..."
	$(PYTHON) scripts/generate_standard_classes.py --region us-east-1 --output src/ui/src/data/standard-classes.json
	@echo -e "$(GREEN)✅ Standard class catalog updated! Review changes in src/ui/src/data/standard-classes.json$(NC)"

##@ Git Workflow
# `install-git-hooks` installs scripts/hooks/pre-push, which refuses a push whose
# destination is develop or main (override: ALLOW_SHARED_BRANCH=1). git does not
# clone hooks, so this is a per-checkout step; the tracked script is the shared
# copy. The assistant-side half of the same guard needs no install — it is a
# PreToolUse hook in .claude/settings.json. Neither is a substitute for branch
# protection, which is a repository setting and needs admin (issue #933).
#
# The destination is $(git rev-parse --git-common-dir)/hooks, NOT `git rev-parse
# --git-path hooks`: the latter honours core.hooksPath, and a managed developer
# machine may set that system-wide (in /etc/gitconfig) to a root-owned directory
# of hook runners belonging to a security tool, so it resolves to a path this
# must never write to. The common dir is also the right answer inside a worktree,
# where hooks are shared with the main checkout.
#
# When core.hooksPath does point elsewhere, the repository's own hook is reached
# only if that runner chains to it. The runners seen here do chain, and forward
# the hook's arguments, but not its stdin — so the pre-push hook gets no ref list
# and falls back to judging by HEAD. This target says so rather than printing an
# unqualified success, because "installed" and "effective" are different claims.
#
# Note the redirect is not the only way the hook sees no ref list: git supplies
# none for an up-to-date push either, on any machine. That is why the warning below
# is about what the fallback costs and the hook's own refusal names both causes.
.PHONY: install-git-hooks
install-git-hooks: ## Install the shared-branch pre-push guard into this checkout
	@set -e; \
	COMMON_DIR=$$(git rev-parse --git-common-dir); \
	HOOK_DIR="$$COMMON_DIR/hooks"; \
	mkdir -p "$$HOOK_DIR"; \
	if [ -e "$$HOOK_DIR/pre-push" ] && ! cmp -s scripts/hooks/pre-push "$$HOOK_DIR/pre-push"; then \
		BACKUP="$$HOOK_DIR/pre-push.bak"; N=1; \
		while [ -e "$$BACKUP" ]; do BACKUP="$$HOOK_DIR/pre-push.bak.$$N"; N=$$((N+1)); done; \
		echo -e "$(YELLOW)$$HOOK_DIR/pre-push exists and differs — copying it to $$BACKUP$(NC)"; \
		echo -e "$(YELLOW)   The guard REPLACES that hook rather than chaining to it, so whatever it did stops happening.$(NC)"; \
		cp "$$HOOK_DIR/pre-push" "$$BACKUP"; \
	fi; \
	cp scripts/hooks/pre-push "$$HOOK_DIR/pre-push"; \
	chmod +x "$$HOOK_DIR/pre-push"; \
	HOOKS_PATH=$$(git config --get core.hooksPath || true); \
	if [ -n "$$HOOKS_PATH" ] && [ "$$(cd "$$HOOKS_PATH" 2>/dev/null && pwd -P)" != "$$(cd "$$HOOK_DIR" && pwd -P)" ]; then \
		echo -e "$(GREEN)✅ Installed $$HOOK_DIR/pre-push$(NC)"; \
		echo -e "$(YELLOW)⚠️  core.hooksPath is set to $$HOOKS_PATH, outside this repository.$(NC)"; \
		echo -e "$(YELLOW)   git runs that directory's hooks, so this one is reached only if they chain to it.$(NC)"; \
		echo -e "$(YELLOW)   A chaining runner may not forward the ref list; the hook then judges by HEAD,$(NC)"; \
		echo -e "$(YELLOW)   which refuses any push made while HEAD is on develop or main AND allows one$(NC)"; \
		echo -e "$(YELLOW)   whose destination IS develop or main while HEAD is not. Treat it as a reminder$(NC)"; \
		echo -e "$(YELLOW)   rather than a guard here. Override a refusal: ALLOW_SHARED_BRANCH=1$(NC)"; \
	else \
		echo -e "$(GREEN)✅ Installed $$HOOK_DIR/pre-push (override a refusal with ALLOW_SHARED_BRANCH=1)$(NC)"; \
	fi

# `premerge` runs exactly the gates both CIs run -- the SHARED_GATES list in
# scripts/tests/test_ci_gate_parity.py, read by scripts/premerge.py rather than
# copied here -- and reports every failure rather than stopping at the first. A
# hand-picked local run missed three of them once and the merge turned develop red
# (#2115). It checks this working tree, not the merge result CI checks, so merge
# the base in first. `PREMERGE_ARGS=--list` prints the plan without running it.
PREMERGE_ARGS ?=
.PHONY: premerge
premerge: ## Run the full CI gate set (SHARED_GATES) locally, before merging
	@python3 scripts/premerge.py $(PREMERGE_ARGS)

# The same gates, or one target, on the remote gate runner (a CodeBuild project in
# a development account) instead of this machine: the working tree is uploaded, the
# log streams here, result files land in test-reports/remote/<run id>/, and the exit
# code is the gate's. A developer tool, not a CI gate. Configure once with
# `python3 scripts/remote_gate.py configure --account <id> --region <region>`; see
# scripts/sdlc/docs/REMOTE_GATE_RUNNER.md. REMOTE_GATE_ARGS passes client options
# (--compute-type, --timeout-minutes, --env KEY=VALUE).
REMOTE_GATE_ARGS ?=
.PHONY: premerge-remote remote-gate
premerge-remote: ## Run `make premerge` on the remote gate runner instead of this host
	@python3 scripts/remote_gate.py run $(REMOTE_GATE_ARGS) --target premerge

# TARGET reaches the client through the environment rather than the command line,
# so a value holding quotes (COVERAGE_ARGS='--only scripts') arrives intact.
remote-gate: export REMOTE_GATE_TARGET = $(TARGET)
remote-gate: ## Run one make target remotely: make remote-gate TARGET="test-packages-cicd"
	@test -n "$$REMOTE_GATE_TARGET" || { echo 'usage: make remote-gate TARGET="<make target and arguments>"' >&2; exit 2; }
	@python3 scripts/remote_gate.py run $(REMOTE_GATE_ARGS)

commit: lint test ## Lint, test, auto-generate commit message, commit, and push
	@echo "Generating commit message via Bedrock..."
	@git add . && \
	COMMIT_MESSAGE=$$(bash scripts/generate_commit_message.sh) && \
	echo "Commit message: $$COMMIT_MESSAGE" && \
	git commit -m "$$COMMIT_MESSAGE" && \
	git push

fastcommit: fastlint ## Fast lint only, auto-generate commit message, commit, and push
	@echo "Generating commit message via Bedrock..."
	@git add . && \
	COMMIT_MESSAGE=$$(bash scripts/generate_commit_message.sh) && \
	echo "Commit message: $$COMMIT_MESSAGE" && \
	git commit -m "$$COMMIT_MESSAGE" && \
	git push

##@ Release
# Usage: make release [CONFIRM=x.y.z] [PHASE=all|git|publish|post] [DRY_RUN=1] [SKIP_DOCS=1] [SKIP_BUMP=1]
# See scripts/release.py and .claude/skills/release/SKILL.md. PHASE=publish needs
# the publishing account's credentials in the environment (RELEASE_ACCOUNT_ID optional).
.PHONY: release
release: ## Merge develop to main, tag, publish, release, deploy docs, bump develop (CONFIRM=x.y.z; IDP_SKIP_DOCKERFILE_IMAGES=1 in the environment leaves out the decider and generator images)
	@$(PYTHON) scripts/release.py --phase $(or $(PHASE),all) $(if $(DRY_RUN),--dry-run) $(if $(SKIP_DOCS),--skip-docs) $(if $(SKIP_BUMP),--skip-bump) $(if $(CONFIRM),--confirm $(CONFIRM))

##@ Version Management
# Usage: make version V=0.6.0
# Validates PEP 440 compliance before updating (e.g., 0.5.3, 1.0.0, 0.6.0.dev1, 1.0.0rc1)
.PHONY: version
version: ## Update version across all packages (Usage: make version V=x.y.z)
ifndef V
	$(error VERSION is not set. Usage: make version V=x.y.z)
endif
	@$(PYTHON) -c "from packaging.version import Version; Version('$(V)')" 2>/dev/null || \
		(echo -e "$(RED)ERROR: '$(V)' is not a valid PEP 440 version.$(NC)" && \
		 echo -e "$(YELLOW)Valid examples: 0.5.3, 1.0.0, 0.6.0.dev1, 1.0.0a1, 1.0.0rc1, 1.0.0.post1$(NC)" && \
		 echo -e "$(YELLOW)Invalid examples: 0.5.3.wip5, 1.0-beta, v1.0.0$(NC)" && \
		 exit 1)
	@# Before anything is written: the solution profile needs a contract form of the
	@# version (X.Y.Z with an optional suffix), and a refusal after the files below
	@# were stamped would leave the tree half-bumped.
	@$(PYTHON) scripts/check_solution_profile.py --check-version $(V)
	@echo "Updating version to $(V)..."
	@echo "$(V)" > VERSION
	@sed -i.bak 's/^version = ".*"/version = "$(V)"/' lib/idp_cli_pkg/pyproject.toml && rm -f lib/idp_cli_pkg/pyproject.toml.bak
	@sed -i.bak 's/^version = ".*"/version = "$(V)"/' lib/idp_sdk/pyproject.toml && rm -f lib/idp_sdk/pyproject.toml.bak
	@sed -i.bak 's/^version = ".*"/version = "$(V)"/' lib/idp_common_pkg/pyproject.toml && rm -f lib/idp_common_pkg/pyproject.toml.bak
	@sed -i.bak 's/@click.version_option(version=".*")/@click.version_option(version="$(V)")/' lib/idp_cli_pkg/idp_cli/cli.py && rm -f lib/idp_cli_pkg/idp_cli/cli.py.bak
	@sed -i.bak 's/^__version__ = ".*"/__version__ = "$(V)"/' lib/idp_sdk/idp_sdk/__init__.py && rm -f lib/idp_sdk/idp_sdk/__init__.py.bak
	@sed -i.bak 's/^version = ".*"/version = "$(V)"/' lib/idp_mcp_connector_pkg/pyproject.toml && rm -f lib/idp_mcp_connector_pkg/pyproject.toml.bak
	@sed -i.bak 's/^__version__ = ".*"/__version__ = "$(V)"/' lib/idp_mcp_connector_pkg/idp_mcp_connector/__init__.py && rm -f lib/idp_mcp_connector_pkg/idp_mcp_connector/__init__.py.bak
	@sed -i.bak 's/^version = ".*"/version = "$(V)"/' lib/idp_feature_sdk/pyproject.toml && rm -f lib/idp_feature_sdk/pyproject.toml.bak
	@sed -i.bak 's/^__version__ = ".*"/__version__ = "$(V)"/' lib/idp_feature_sdk/idp_feature_sdk/__init__.py && rm -f lib/idp_feature_sdk/idp_feature_sdk/__init__.py.bak
	@# Seller Entitlement Service template. Deployed directly by a seller (sam
	@# deploy / idp-feature-cli), NOT via `idp-cli publish`, so it carries a
	@# literal version rather than the `<VERSION>` placeholder the published host
	@# template uses — nothing would substitute a placeholder here.
	@$(PYTHON) -c "import re,pathlib; p=pathlib.Path('feature-platform/seller-entitlement-service/template.yaml'); t=p.read_text(); n,c=re.subn(r\"(ServiceVersion:\\s*\\n\\s*Value: )'[^']*'\", r\"\\g<1>'$(V)'\", t); p.write_text(n); raise SystemExit(0 if c==1 else f'ERROR: expected 1 ServiceVersion replacement, made {c}')"
	@# The lockfile records the project's own version, and `uv export --locked`
	@# (make lock-constraints, run by make setup and by every CI job that builds
	@# the Python environment) refuses a lockfile whose project version disagrees
	@# with pyproject.toml, so the bump has to reach it. Only the project's own
	@# version line moves; nothing is re-resolved, so no dependency pin can change
	@# as a side effect of a version bump (#1818).
	@$(PYTHON) -c "import re,pathlib; p=pathlib.Path('lib/idp_common_pkg/uv.lock'); t=p.read_text(); n,c=re.subn(r'(\[\[package\]\]\nname = \"idp-common\"\nversion = \")[^\"]*(\")', r'\g<1>$(V)\g<2>', t); p.write_text(n); raise SystemExit(0 if c==1 else f'ERROR: expected 1 idp-common version line in lib/idp_common_pkg/uv.lock, replaced {c}')"
	@# The solution profile carries the version in its contract's form
	@# (0.6.16.dev1 -> 0.6.16-dev1); see scripts/check_solution_profile.py.
	@$(PYTHON) scripts/check_solution_profile.py --stamp-version $(V)
	@echo -e "$(GREEN)✅ Version updated to $(V) in:$(NC)"
	@echo "  - VERSION"
	@echo "  - lib/idp_cli_pkg/pyproject.toml"
	@echo "  - lib/idp_cli_pkg/idp_cli/cli.py"
	@echo "  - lib/idp_sdk/pyproject.toml"
	@echo "  - lib/idp_sdk/idp_sdk/__init__.py"
	@echo "  - lib/idp_common_pkg/pyproject.toml"
	@echo "  - lib/idp_common_pkg/uv.lock"
	@echo "  - lib/idp_mcp_connector_pkg/pyproject.toml"
	@echo "  - lib/idp_mcp_connector_pkg/idp_mcp_connector/__init__.py"
	@echo "  - lib/idp_feature_sdk/pyproject.toml"
	@echo "  - lib/idp_feature_sdk/idp_feature_sdk/__init__.py"
	@echo "  - feature-platform/seller-entitlement-service/template.yaml"
	@echo "  - solution-profile/solution-profile.yaml"


# The release asset for the solution profile (docs/solution-profile.md). Not a
# gate: .github/workflows/solution-profile-release.yml builds it when a release is
# published, and scripts/tests/test_solution_profile.py proves it byte-identical.
solution-profile-build: ## Build the deterministic solution-profile release tarball and .sha256 into dist/ (TAG=v<x.y.z> optional)
	@$(PYTHON) scripts/build_solution_profile.py --out-dir dist --validate $(if $(TAG),--tag $(TAG),)

##@ Documentation
docs: docs-build ## Build and serve the documentation site locally
	@echo "Starting docs preview server..."
	cd docs-site && npm run preview

docs-setup: ## One-time docs site setup (symlinks + npm install)
	@echo "Setting up documentation site..."
	cd docs-site && bash setup.sh && npm install
	@echo -e "$(GREEN)✅ Docs site setup complete!$(NC)"

docs-build: docs-setup ## Build documentation site (no serve)
	@echo "Syncing sidebar with new docs..."
	cd docs-site && node sync-sidebar.mjs
	@echo "Building documentation site..."
	cd docs-site && npm run build
	@echo -e "$(GREEN)✅ Docs site built! $(NC)"
	@echo "Preview at: http://localhost:4321"

docs-index: ## Regenerate docs/README.md from the docs site's sidebar (checked by scripts/tests/test_docs_index.py)
	@$(PYTHON) scripts/generate_docs_index.py

docs-deploy: docs-build ## Deploy docs to GitHub Pages (from local build)
	@echo "Deploying documentation site to GitHub Pages..."
	touch docs-site/dist/.nojekyll
	cd docs-site && npx --yes gh-pages -d dist --dotfiles --repo https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws.git
	@echo -e "$(GREEN)✅ Docs deployed to GitHub Pages!$(NC)"

##@ Security (SRT)
srt-clean: ## Remove gitignored build/temp dirs that pollute local SRT scans
	@echo "Removing build artifacts that pollute SRT scans..."
	find . -name node_modules -prune -o -name .venv -prune -o \
		-type d \( -name .aws-sam -o -path '*/layer/python' \) -prune -print \
		| xargs -r rm -rf
# Also drop SRT scan dirs whose template no longer exists. They outlive the
# template — `srt assess` never removes a scan dir — so scanner_health.py keeps
# reporting them as "checkov did not complete" and prints "this scan cannot prove
# the tree is clean" on a run that is clean. See the module docstring.
	@$(PYTHON) scripts/srt/prune_stale_scans.py
	@echo -e "$(GREEN)✅ Scan-polluting artifacts removed (CI checkouts are already clean)$(NC)"

srt: ## Run full SRT workflow (clean → setup → scan → optional fix)
	@$(MAKE) srt-clean
	@$(MAKE) srt-setup
	@$(MAKE) srt-scan
	@echo ""
	@echo "Do you want to run SRT fix? (y/N):"
	@read answer && \
	if [ "$$answer" = "y" ] || [ "$$answer" = "Y" ]; then \
		$(MAKE) srt-fix; \
	fi

srt-setup: ## Download and configure SRT tool
	@echo "Setting up SRT tool..."
	$(PYTHON) scripts/srt/setup.py

srt-scan: ## Run SRT security assessment
	@echo "Running SRT security assessment..."
	$(PYTHON) scripts/srt/run.py

srt-fix: ## Run SRT interactive fix
	@echo "Running SRT interactive fix..."
	$(PYTHON) scripts/srt/fix.py

security-results: ## Run security tests + curate a public-safe snapshot into security/test-results/<version>/ (STACK_NAME=... for the live ZAP+RBAC tests; CONTINUUM_DIR=<export dir with dispositions.json> for the Continuum record; omit for offline-only)
	PYTHON="$(PYTHON)" bash scripts/security/run_security_tests.sh

##@ Dependencies
dep-manifest: ## Generate dependency manifests for artifact repository mirroring (Python + Node)
	@bash scripts/generate-dep-manifest.sh

# SRT (the security gate) runs syft, which inventories dependencies but does no
# vulnerability matching — so nothing in CI used to fail on a known-vulnerable
# pin. This target closes that gap by matching the generated manifests against
# OSV. Findings that are genuinely unreachable go in
# scripts/security/dep_audit_allowlist.json WITH a justification.
# DEP_AUDIT_ARGS passes flags through, e.g. DEP_AUDIT_ARGS=--no-unmapped to skip
# the unmapped-advisory report and its ~330 GitHub API requests.
dep-audit: ## Audit all pinned Python + Node dependencies against OSV (fails on HIGH+)
	@$(PYTHON) scripts/security/dep_audit.py $(DEP_AUDIT_ARGS)

dep-audit-fast: ## Same as dep-audit but reuses existing dist/manifests (no regeneration)
	@$(PYTHON) scripts/security/dep_audit.py --no-generate $(DEP_AUDIT_ARGS)

##@ Automated review (advisory — reviews an MR or the edge map, gates nothing)
# Runs Claude Code over open GitLab MRs or GitHub PRs with
# .claude/skills/pr-review/SKILL.md and posts the review as a comment. Deliberately
# NOT a gate and deliberately NOT check-shaped in name or section: a model's
# opinion must not decide whether code merges, and
# scripts/tests/test_ci_gate_parity.py derives its universe of gates from the
# Makefile's sections and target names. Both CI jobs that run this are advisory
# for the same reason — `allow_failure: true` on GitLab, and a context pinned as
# must-stay-advisory on GitHub. Needs AWS credentials with bedrock:InvokeModel,
# plus GITLAB_REVIEW_TOKEN (api scope) or GITHUB_TOKEN (pull-requests: write).
.PHONY: ai-mr-review ai-mr-review-dry ai-mr-review-local
.PHONY: ai-pr-review ai-pr-review-dry

ai-mr-review: ## Review every open non-Draft MR -> develop and post the reviews (MR=<iid> for one)
	@$(PYTHON) scripts/sdlc/ai_mr_review.py \
		$(if $(MR),--mr $(MR),--all-open) $(EXTRA_ARGS)

ai-mr-review-dry: ## Same, but write reviews to ai-reviews/ instead of posting them
	@$(PYTHON) scripts/sdlc/ai_mr_review.py \
		$(if $(MR),--mr $(MR),--all-open) --dry-run $(EXTRA_ARGS)

# For a laptop: code.aws.dev's REST API sits behind an authenticating proxy
# that redirects every request to federated sign-in, so a PRIVATE-TOKEN alone
# cannot reach it from here. This form takes the MR head from git over SSH
# instead — no token, always a dry run, and no MR description/comments/CI status.
ai-mr-review-local: ## Dry-run one MR with NO token, from git over SSH (MR=<iid> required)
	@$(if $(MR),,$(error set MR=<iid>, e.g. make ai-mr-review-local MR=786))
	@$(PYTHON) scripts/sdlc/ai_mr_review.py --mr $(MR) --no-api $(EXTRA_ARGS)

# The GitHub side. `--forge github` is stated rather than detected, so these two
# targets are the local equivalents of .github/workflows/ai-pr-review.yml. A fork
# PR's head is fetchable from this repository, so a fork PR can be reviewed from
# here as well as by the workflow's scheduled run.
#
# Three things the workflow gets from its environment and a laptop does not, each
# of which turns into a skip or a failure rather than a review if it is left out:
#   GITHUB_TOKEN       the workflow maps it from secrets; here it comes from
#                      `gh auth token`, and the script reads only this variable.
#   GITHUB_REPOSITORY  set by Actions; passed as --repo here.
#   --remote github    ⚠️ `origin` is the GITLAB remote in this checkout, and the
#                      head ref is fetched from whatever remote is named. Without
#                      this, --forge github asks GitLab for a refs/pull/ ref that
#                      cannot exist there and fails at the fetch.
# Override any of them through EXTRA_ARGS or the environment.
GH_REVIEW_REPO ?= aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws
GH_REVIEW_REMOTE ?= github

ai-pr-review: ## Review every open non-draft GitHub PR -> develop and post them (PR=<n> for one)
	@GITHUB_TOKEN="$${GITHUB_TOKEN:-$$(gh auth token)}" $(PYTHON) scripts/sdlc/ai_mr_review.py \
		--forge github --repo $(GH_REVIEW_REPO) --remote $(GH_REVIEW_REMOTE) \
		$(if $(PR),--mr $(PR),--all-open) $(EXTRA_ARGS)

ai-pr-review-dry: ## Same, but write reviews to ai-reviews/ instead of posting them
	@GITHUB_TOKEN="$${GITHUB_TOKEN:-$$(gh auth token)}" $(PYTHON) scripts/sdlc/ai_mr_review.py \
		--forge github --repo $(GH_REVIEW_REPO) --remote $(GH_REVIEW_REMOTE) \
		$(if $(PR),--mr $(PR),--all-open) --dry-run $(EXTRA_ARGS)

# The nightly cross-feature edge sweep (scripts/sdlc/edge_sweep.py), locally: the
# edges of scripts/tests/feature_edges.yaml that the last day's commits touched,
# one review each, written to edge-sweep/ and posted nowhere. SCOPE=all reviews
# every edge. The -plan form runs no model and needs no credential; the other
# needs AWS credentials with bedrock:InvokeModel and the `claude` CLI, and spends
# on them up to the script's dollar cap: 12 USD by default, 500 USD with SCOPE=all
# (pass EXTRA_ARGS="--max-usd N" or "--full-max-usd N" to lower it).
.PHONY: ai-edge-sweep ai-edge-sweep-plan

ai-edge-sweep: ## Review the cross-feature edges the last day's commits touched (SCOPE=all for every edge)
	@$(PYTHON) scripts/sdlc/edge_sweep.py $(if $(SCOPE),--scope $(SCOPE)) $(EXTRA_ARGS)

ai-edge-sweep-plan: ## Print which edges the edge sweep would review, without running a model
	@$(PYTHON) scripts/sdlc/edge_sweep.py --plan-only $(if $(SCOPE),--scope $(SCOPE)) $(EXTRA_ARGS)

# The MR UX test locally (scripts/ux_runner/run_in_docker.py), in the Docker image
# built from scripts/ux_runner/install.sh, the same toolchain definition CI runs:
# Mac (Apple Silicon too), Windows (Docker Desktop, or call the wrapper with `py`)
# or a Linux devbox. ai-ux-test-local builds the MR's UI in a container with no
# credentials, then runs the CI-equivalent test as a DRY RUN: section.md and the
# mp4 land under scratch/ux-docker/ and nothing is posted. POST=1 (or true, yes,
# y, on) posts; any other value, POST=0 included, does not.
# ai-ux-browser starts only the confined headless Chrome, egress proxy and
# recorder, with DevTools on 127.0.0.1:9222, for an interactive ux-test or
# product-demo session. Both need host AWS credentials (exported on the host and
# passed by name), plus UX_TEST_PERSONAS and UX_TEST_AWS_ACCOUNT_ID.
.PHONY: ai-ux-test-local ai-ux-browser

ai-ux-test-local: ## Dry-run the MR UX test in the Docker runner (MR=<iid> required; POST=1 posts; STACK=idp-ux-nightly)
	@$(if $(MR),,$(error set MR=<iid>, e.g. make ai-ux-test-local MR=812))
	@$(PYTHON) scripts/ux_runner/run_in_docker.py review --mr $(MR) \
		$(if $(STACK),--stack $(STACK)) $(if $(filter 1 true yes y on,$(POST)),--post) \
		$(EXTRA_ARGS)

ai-ux-browser: ## Start the confined headless Chrome + egress proxy + recorder in Docker, CDP on 127.0.0.1:9222 (STACK=<name>)
	@$(PYTHON) scripts/ux_runner/run_in_docker.py browser \
		$(if $(STACK),--stack $(STACK)) $(EXTRA_ARGS)

# First-time-user stories, authored in scripts/ux_stories.toml. Both targets run on
# the host with no Docker, credentials or stack. JSON=1 prints the flows as one JSON
# object and nothing after it. Q reaches the search recipe through the environment,
# because GNU make exports a variable set on its command line, so a quote in the
# query cannot break the shell line.
.PHONY: ai-ux-test-stories-list ai-ux-test-stories-search

ai-ux-test-stories-list: ## Validate scripts/ux_stories.toml, list its flows, then the [Unreleased] CHANGELOG leads no story covers (TIER=p0|p1|all; JSON=1 prints one JSON object)
	@$(PYTHON) scripts/ux_runner/stories.py list \
		$(if $(TIER),--tier $(TIER)) $(if $(filter 1 true yes y on,$(JSON)),--json) \
		$(EXTRA_ARGS)
	$(if $(filter 1 true yes y on,$(JSON)),,@echo "[Unreleased] CHANGELOG leads no story covers:")
	$(if $(filter 1 true yes y on,$(JSON)),,@$(PYTHON) -B scripts/ux_runner/changelog_select.py nudge)

ai-ux-test-stories-search: ## What a first-time user finds in the published docs (Q="prefix mapping" required)
	@test -n "$$Q" || { echo 'usage: make ai-ux-test-stories-search Q="what a first-time user would type"'; exit 2; }
	@$(PYTHON) scripts/ux_runner/docs_index.py search -- "$$Q"

# First-time-user stories in the Docker runner (scripts/ux_runner/run_in_docker.py
# stories). ai-ux-test-stories-local is a dry run unless POST=1, which posts an MR
# run's reply against idp-ux-nightly only: STORY=<id> [AS=<persona>], MR=<iid> or
# ALL=1 [JOBS=n]. INTERACTIVE=1 watches one flow live from a terminal of your own
# (PORT= when 9222 is taken), and REPLAY=<dir> re-runs a run from its own harness
# commit. ai-ux-test-stories-pair starts the confined browser and prints the command
# for a Claude session you start; PAIR=full opts into your whole session and
# PAIR=keychain keeps a keychain sign-in. ai-ux-test-stories-judge re-judges a run
# on the host with no Docker, rewriting results.json, section.md and report.html:
# CHECK=1 writes nothing, SUMMARY=1 prints the table. ai-ux-test-stories-report
# writes report.html alone, for any run directory, a downloaded CI artifact
# included, with the standard library only, and prints its path. RUN and REPLAY
# reach their recipes through the environment, as Q does for the search target, so
# a path holding a quote or a space arrives whole. AS is one of make's own variables
# (the assembler, `as` by default), so it is read only when it is set on the
# command line.
.PHONY: ai-ux-test-stories-local ai-ux-test-stories-pair ai-ux-test-stories-judge ai-ux-test-stories-report

ai-ux-test-stories-local: ## First-time-user stories in Docker, a dry run unless POST=1 (STORY=<id> [AS=] | MR=<iid> | ALL=1 [JOBS=n]; INTERACTIVE=1 [PORT=]; REPLAY=<dir>)
	@$(PYTHON) scripts/ux_runner/run_in_docker.py stories \
		$(if $(STORY),--story $(STORY)) $(if $(filter command line,$(origin AS)),--as $(AS)) $(if $(MR),--mr $(MR)) \
		$(if $(filter 1 true yes y on,$(ALL)),--all) $(if $(JOBS),--jobs $(JOBS)) \
		$(if $(VIDEO),--video $(VIDEO)) $(if $(filter 1 true yes y on,$(POST)),--post) \
		$(if $(filter 1 true yes y on,$(INTERACTIVE)),--interactive) \
		$(if $(PORT),--port $(PORT)) $(if $(REPLAY),--replay "$$REPLAY") \
		$(if $(STACK),--stack $(STACK)) $(if $(WEB_URL),--web-url $(WEB_URL)) \
		$(if $(DOCS),--docs $(DOCS)) $(if $(RUN_USD),--run-usd $(RUN_USD)) \
		$(if $(RERUNS),--reruns $(RERUNS)) \
		$(if $(filter 1 true yes y on,$(NARRATE)),--narrate-with-own-credentials) $(EXTRA_ARGS)

ai-ux-test-stories-pair: ## Start the confined browser for one flow and print the command for a Claude session you start (STORY=<id> [AS=] [STACK=] [WEB_URL=] [PAIR=full|keychain])
	@$(if $(STORY),,$(error set STORY=<id>, e.g. make ai-ux-test-stories-pair STORY=route-folder-to-profile AS=platform-admin))
	@$(if $(filter-out full keychain,$(PAIR)),$(error PAIR is full or keychain, or unset for the confined session))
	@$(PYTHON) scripts/ux_runner/run_in_docker.py stories --pair --story $(STORY) \
		$(if $(filter command line,$(origin AS)),--as $(AS)) $(if $(STACK),--stack $(STACK)) \
		$(if $(WEB_URL),--web-url $(WEB_URL)) $(if $(PORT),--port $(PORT)) \
		$(if $(filter full,$(PAIR)),--pair-full) \
		$(if $(filter keychain,$(PAIR)),--pair-keychain) $(EXTRA_ARGS)

ai-ux-test-stories-judge: ## Re-judge a story run on the host, rewriting results.json, section.md and report.html (RUN=<dir holding story-run.json> required; CHECK=1 writes nothing; SUMMARY=1 prints the table; REJUDGE=1 judges a run of another JUDGEMENT_REVISION under this one)
	@test -n "$$RUN" || { echo 'usage: make ai-ux-test-stories-judge RUN=<dir holding story-run.json> [CHECK=1] [SUMMARY=1] [REJUDGE=1]'; exit 2; }
	@$(PYTHON) -B scripts/sdlc/ai_ux_test_stories.py --judge "$$RUN" \
		$(if $(filter 1 true yes y on,$(CHECK)),--check) \
		$(if $(filter 1 true yes y on,$(SUMMARY)),--summary) \
		$(if $(filter 1 true yes y on,$(REJUDGE)),--rejudge)

ai-ux-test-stories-report: ## Write report.html, a story run as one page to open in a browser, and print its path (RUN=<dir holding story-run.json> required)
	@test -n "$$RUN" || { echo 'usage: make ai-ux-test-stories-report RUN=<dir holding story-run.json>'; exit 2; }
	@$(PYTHON) -B scripts/ux_runner/story_report.py "$$RUN"

# The screen review of the translated web UI (scripts/sdlc/ai_ux_translation_review.py)
# in the Docker runner (scripts/ux_runner/run_in_docker.py translation): fr-CA, then the
# pseudo-locale en-XA, and ko when LOCALE=ko names it, each in its own confined browser, with a model that may only
# look (no click, no typing) under a spending cap (MAX_USD, default 40). STACK names
# the stack; the UI is its web URL, or WEB_URL=, or BUILD_DIR=, and must hold the
# locales (src/ui/src/i18n/README.md, "Reviewing translated screens"). GLOSSARY is the
# one translated locale's CSV (default src/ui/src/i18n/glossary.fr-CA.csv; the others are read
# from glossary.<locale>.csv beside it); LOCALE= reviews one locale.
# BUILD_DIR and GLOSSARY reach the recipe through the environment, so a path with a
# space arrives whole. Writes test-reports/ux-translation-review/<time>-review/ and
# posts nothing. Needs host AWS credentials, UX_TEST_PERSONAS and
# UX_TEST_AWS_ACCOUNT_ID, as ai-ux-test-local.
.PHONY: ai-ux-translation-review

ai-ux-translation-review: ## Review the translated UI's screens in fr-CA and the pseudo-locale (LOCALE=ko for Korean) in Docker, look-only, posting nothing (STACK= required; WEB_URL= or BUILD_DIR=; GLOSSARY=; LOCALE=; MAX_USD=)
	@$(if $(STACK),,$(error set STACK=<stack name>, e.g. make ai-ux-translation-review STACK=idp-fr-test))
	@$(PYTHON) scripts/ux_runner/run_in_docker.py translation --stack $(STACK) \
		$(if $(WEB_URL),--web-url $(WEB_URL)) $(if $(BUILD_DIR),--build-dir "$$BUILD_DIR") \
		$(if $(GLOSSARY),--glossary "$$GLOSSARY") $(if $(LOCALE),--locale $(LOCALE)) \
		$(if $(MAX_USD),--max-usd $(MAX_USD)) $(EXTRA_ARGS)

##@ Deploy
# Thin wrappers around `idp-cli publish` / `deploy` / `delete` for the common
# 80% case. Uncommon flags can still be passed via EXTRA_ARGS="--foo --bar".
# See 'docs/idp-cli.md' (or 'idp-cli <cmd> --help') for the full option list.

.PHONY: publish deploy delete-stack

# Usage examples:
#   make publish REGION=us-east-1
#   make publish REGION=us-east-1 BUCKET_BASENAME=my-idp-artifacts PREFIX=v1
#   make publish REGION=us-gov-west-1 HEADLESS=1
#   make publish REGION=us-east-1 PUBLIC=1 EXTRA_ARGS="--clean-build --verbose"
publish: ## Build & publish IDP artifacts to S3 (Usage: make publish REGION=... [BUCKET_BASENAME=...] [PREFIX=...] [HEADLESS=1] [PUBLIC=1] [EXTRA_ARGS=...])
ifndef REGION
	$(error REGION is not set. Usage: make publish REGION=us-east-1 [BUCKET_BASENAME=...] [PREFIX=...] [HEADLESS=1] [PUBLIC=1] [EXTRA_ARGS=...])
endif
	@echo -e "$(CYAN)Running idp-cli publish (region=$(REGION))...$(NC)"
	$(IDP_CLI) publish \
		--source-dir . \
		--region $(REGION) \
		$(if $(BUCKET_BASENAME),--bucket-basename $(BUCKET_BASENAME)) \
		$(if $(PREFIX),--prefix $(PREFIX)) \
		$(if $(HEADLESS),--headless) \
		$(if $(PUBLIC),--public) \
		$(EXTRA_ARGS)

# Usage examples:
#   make deploy STACK_NAME=my-idp ADMIN_EMAIL=me@example.com                 # create new stack
#   make deploy STACK_NAME=my-idp                                             # update existing stack
#   make deploy STACK_NAME=my-idp-dev ADMIN_EMAIL=me@example.com FROM_CODE=1  # build & deploy from local source
#   make deploy STACK_NAME=my-idp ADMIN_EMAIL=me@example.com HEADLESS=1       # headless (no UI)
#   make deploy STACK_NAME=my-idp CUSTOM_CONFIG=./my-config.yaml              # update config on existing stack
#   make deploy STACK_NAME=my-idp TAGS="Owner=docs-team,Environment=prod"     # stack tags (propagated to all resources)
#   make deploy STACK_NAME=my-idp NO_WAIT=1                                   # fire-and-forget (default is --wait)
#   make deploy STACK_NAME=my-idp EXTRA_ARGS="--max-concurrent 200 --log-level DEBUG"
deploy: ## Deploy/update IDP CloudFormation stack (Usage: make deploy STACK_NAME=... [ADMIN_EMAIL=...] [REGION=...] [FROM_CODE=1] [HEADLESS=1] [CUSTOM_CONFIG=...] [TAGS=...] [TEMPLATE_URL=...] [TEMPLATE_FILE=...] [NO_WAIT=1] [EXTRA_ARGS=...])
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make deploy STACK_NAME=my-stack [ADMIN_EMAIL=...] [REGION=...] [FROM_CODE=1] [HEADLESS=1] [CUSTOM_CONFIG=...] [TAGS=...] [NO_WAIT=1] [EXTRA_ARGS=...])
endif
	@echo -e "$(CYAN)Running idp-cli deploy (stack=$(STACK_NAME))...$(NC)"
	$(IDP_CLI) deploy \
		--stack-name $(STACK_NAME) \
		$(if $(ADMIN_EMAIL),--admin-email $(ADMIN_EMAIL)) \
		$(if $(REGION),--region $(REGION)) \
		$(if $(FROM_CODE),--from-code .) \
		$(if $(HEADLESS),--headless) \
		$(if $(CUSTOM_CONFIG),--custom-config $(CUSTOM_CONFIG)) \
		$(if $(TAGS),--tags "$(TAGS)") \
		$(if $(TEMPLATE_URL),--template-url $(TEMPLATE_URL)) \
		$(if $(TEMPLATE_FILE),--template-file $(TEMPLATE_FILE)) \
		$(if $(NO_WAIT),,--wait) \
		$(EXTRA_ARGS)

# Usage examples:
#   make delete-stack STACK_NAME=test-stack                                   # interactive
#   make delete-stack STACK_NAME=test-stack FORCE=1                            # skip confirmation
#   make delete-stack STACK_NAME=test-stack FORCE=1 EMPTY_BUCKETS=1            # empty buckets first
#   make delete-stack STACK_NAME=test-stack FORCE=1 FORCE_DELETE_ALL=1         # comprehensive cleanup
delete-stack: ## Delete an IDP CloudFormation stack (Usage: make delete-stack STACK_NAME=... [FORCE=1] [EMPTY_BUCKETS=1] [FORCE_DELETE_ALL=1] [REGION=...] [NO_WAIT=1] [EXTRA_ARGS=...])
ifndef STACK_NAME
	$(error STACK_NAME is not set. Usage: make delete-stack STACK_NAME=my-stack [FORCE=1] [EMPTY_BUCKETS=1] [FORCE_DELETE_ALL=1])
endif
	@echo -e "$(YELLOW)Running idp-cli delete (stack=$(STACK_NAME))...$(NC)"
	$(IDP_CLI) delete \
		--stack-name $(STACK_NAME) \
		$(if $(FORCE),--force) \
		$(if $(EMPTY_BUCKETS),--empty-buckets) \
		$(if $(FORCE_DELETE_ALL),--force-delete-all) \
		$(if $(REGION),--region $(REGION)) \
		$(if $(NO_WAIT),,--wait) \
		$(EXTRA_ARGS)



##@ Marketplace (seller-side)
# The Seller Entitlement Service is deployed by an extension SELLER into their
# OWN AWS Marketplace seller account — not into a customer account, and not as
# part of the IDP main stack. See
# feature-platform/seller-entitlement-service/README.md.
#
# These are thin wrappers around `idp-feature-cli seller-service`, which is where
# the logic lives: the audience is extension authors (who already use that CLI to
# publish and deploy), and the preflight is a safety guard that deserves unit
# tests — which a shell snippet in a Makefile would not get.

.PHONY: seller-entitlement-service seller-entitlement-service-preflight seller-entitlement-service-activations

# Usage:
#   make seller-entitlement-service-preflight PRODUCT_REGISTRY='{"prod-xxx":{"productCode":"yyy"}}'
seller-entitlement-service-preflight: ## Check current creds are the SELLER for these products (read-only) (Usage: make seller-entitlement-service-preflight PRODUCT_REGISTRY='{...}' [SELLER_ACCOUNT_ID=...] [REGION=...])
ifndef PRODUCT_REGISTRY
	$(error PRODUCT_REGISTRY is not set. Usage: make seller-entitlement-service-preflight PRODUCT_REGISTRY='{"prod-xxx":{"productCode":"yyy","allowFreeTier":true}}')
endif
	@$(IDP_FEATURE_CLI) seller-service preflight \
		--product-registry '$(PRODUCT_REGISTRY)' \
		$(if $(SELLER_ACCOUNT_ID),--seller-account-id $(SELLER_ACCOUNT_ID)) \
		$(if $(REGION),--region $(REGION)) \
		$(if $(SKIP_OWNERSHIP_CHECK),--skip-ownership-check) \
		$(EXTRA_ARGS)

# Usage:
#   make seller-entitlement-service PRODUCT_REGISTRY='{"prod-xxx":{"productCode":"yyy","allowFreeTier":true}}'
#   make seller-entitlement-service PRODUCT_REGISTRY='{...}' SELLER_ACCOUNT_ID=123456789012 YES=1
seller-entitlement-service: ## Preflight + deploy the Seller Entitlement Service into the SELLER account (Usage: make seller-entitlement-service PRODUCT_REGISTRY='{...}' [STACK_NAME=...] [SELLER_ACCOUNT_ID=...] [REGION=...] [YES=1])
ifndef PRODUCT_REGISTRY
	$(error PRODUCT_REGISTRY is not set. Usage: make seller-entitlement-service PRODUCT_REGISTRY='{"prod-xxx":{"productCode":"yyy","allowFreeTier":true}}')
endif
	@$(IDP_FEATURE_CLI) seller-service deploy \
		--product-registry '$(PRODUCT_REGISTRY)' \
		$(if $(STACK_NAME),--stack-name $(STACK_NAME)) \
		$(if $(SELLER_ACCOUNT_ID),--seller-account-id $(SELLER_ACCOUNT_ID)) \
		$(if $(REGION),--region $(REGION)) \
		$(if $(ALLOWED_ACCOUNTS),--allowed-accounts $(ALLOWED_ACCOUNTS)) \
		$(if $(TOKEN_TTL_SECONDS),--token-ttl-seconds $(TOKEN_TTL_SECONDS)) \
		$(if $(SKIP_OWNERSHIP_CHECK),--skip-ownership-check) \
		$(if $(YES),--yes) \
		$(EXTRA_ARGS)
# Usage:
#   make seller-entitlement-service-activations
#   make seller-entitlement-service-activations PRODUCT_ID=prod-xxx OUTCOME=refused
seller-entitlement-service-activations: ## Show which buyer accounts activated / were refused which products (Usage: make seller-entitlement-service-activations [PRODUCT_ID=...] [OUTCOME=granted|refused] [SINCE=...] [REGION=...])
	@$(IDP_FEATURE_CLI) seller-service activations \
		$(if $(STACK_NAME),--stack-name $(STACK_NAME)) \
		$(if $(PRODUCT_ID),--product-id $(PRODUCT_ID)) \
		$(if $(BUYER_ACCOUNT_ID),--buyer-account-id $(BUYER_ACCOUNT_ID)) \
		$(if $(OUTCOME),--outcome $(OUTCOME)) \
		$(if $(SINCE),--since $(SINCE)) \
		$(if $(REGION),--region $(REGION)) \
		$(EXTRA_ARGS)


##@ Benchmarking

.PHONY: guidance-benchmarks
# Re-measure the Benchmarks by Problem Set pages (docs/benchmark-guidance/) on a
# deployed stack: every measured benchmark of benchmarks/matrices/guidance_ablations.yaml
# (or GUIDANCE_ONLY, comma-separated IDs and page slugs) is run again on the release,
# its results collected, the pages rendered, and a report printed of each Finding
# against its re-measured results. The report informs the release validation report;
# it is not a gate. Live Bedrock and Textract spend: estimate it first (see the
# run-benchmarks skill).
#
# Usage:
#   make guidance-benchmarks STACK=my-stack REGION=us-west-2 RELEASE=0.7.1 MEASURED="January 2027"
#   make guidance-benchmarks STACK=my-stack REGION=us-west-2 RELEASE=0.7.1 MEASURED="January 2027" GUIDANCE_ONLY=EX-02,digitization
#   Without GUIDANCE_CONFIRM=1 it prints the estimated spend per benchmark, from the
#   committed results, and runs nothing; with it, it prints the estimate and runs.
#   GUIDANCE_PARALLEL=2 runs two benchmarks at once (each with four Test Studio runs);
#   a benchmark whose registry entry sets `concurrency: 1` (TU-06) runs alone afterwards.
guidance-benchmarks: ## Re-measure the Benchmarks by Problem Set pages on a stack (Usage: make guidance-benchmarks STACK=... REGION=... RELEASE=... MEASURED="Month YYYY" [GUIDANCE_ONLY=...])
ifndef STACK
	$(error STACK is not set. Usage: make guidance-benchmarks STACK=... REGION=... RELEASE=... MEASURED="Month YYYY")
endif
ifndef REGION
	$(error REGION is not set. Usage: make guidance-benchmarks STACK=... REGION=... RELEASE=... MEASURED="Month YYYY")
endif
ifndef RELEASE
	$(error RELEASE is not set. Usage: make guidance-benchmarks STACK=... REGION=... RELEASE=... MEASURED="Month YYYY")
endif
ifndef MEASURED
	$(error MEASURED is not set, for example MEASURED="January 2027")
endif
	$(PYTHON) benchmarks/harness/guidance_release.py run --stack "$(STACK)" --region "$(REGION)" \
		--release "$(RELEASE)" --measured "$(MEASURED)" --checkout "$(CURDIR)" \
		$(if $(GUIDANCE_ONLY),--only "$(GUIDANCE_ONLY)") \
		$(if $(GUIDANCE_PARALLEL),--parallel $(GUIDANCE_PARALLEL)) \
		$(if $(filter 1 yes true,$(GUIDANCE_CONFIRM)),--confirm-spend)

.PHONY: benchmark-release
# The release-cycle benchmark is skill-driven (it needs judgment: cross-version config
# compatibility, corefast scoping, failure honesty). This target is a thin wrapper that
# invokes Claude Code to run the `run-benchmarks` skill for a prev-published-vs-develop
# comparison, producing docs/benchmarking/releases/v<VERSION>.md.
#
# Usage:
#   make benchmark-release VERSION=0.6.0 PREV=0.5.16
#   make benchmark-release VERSION=0.6.0 PREV=0.5.16 STACK_NAME=idpbench0516   # reuse a stack
benchmark-release: ## Run the release-vs-release benchmark audit trail (Usage: make benchmark-release VERSION=... PREV=... [STACK_NAME=...])
ifndef VERSION
	$(error VERSION is not set. Usage: make benchmark-release VERSION=0.6.0 PREV=0.5.16)
endif
ifndef PREV
	$(error PREV is not set (previous PUBLISHED release). Usage: make benchmark-release VERSION=0.6.0 PREV=0.5.16)
endif
	@command -v claude >/dev/null 2>&1 || { echo -e "$(RED)claude CLI not found. Run the 'run-benchmarks' skill manually (see .claude/skills/run-benchmarks/SKILL.md).$(NC)"; exit 1; }
	@echo -e "$(CYAN)Invoking Claude Code to run the release benchmark (v$(PREV) published -> v$(VERSION) develop)...$(NC)"
	@echo -e "$(YELLOW)This deploys/upgrades a real stack and runs live Bedrock jobs (~1-2h, costs \$$). Ctrl-C to abort.$(NC)"
	claude --dangerously-skip-permissions -p "Use the run-benchmarks skill to produce the release-cycle audit-trail entry comparing the previous PUBLISHED release v$(PREV) to the current develop prerelease v$(VERSION). Follow the skill's 'Release-cycle audit trail' procedure end to end: deploy the published v$(PREV) template$(if $(STACK_NAME), (reuse stack $(STACK_NAME))), run the corefast suite with --native-upload, save + promote baseline, upgrade the SAME stack in place to develop via --from-code --clean-build, re-run corefast, aggregate + compare + figures, then write docs/benchmarking/releases/v$(VERSION).md and append a row to docs/benchmarking/releases/README.md. Work autonomously and report the deltas."
