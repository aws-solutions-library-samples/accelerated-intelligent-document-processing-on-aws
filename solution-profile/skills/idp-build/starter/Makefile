# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# Configuration as code for one GenAI IDP Accelerator deployment.
#
# Offline (no AWS call, no credentials):  make setup, make check, make init
# Live (each prints its command and runs it only with CONFIRM=1):
#   make deploy, make update-config, make process-samples, make evaluate, make delete

.DEFAULT_GOAL := help
SHELL := /bin/bash

# A checkout of the accelerator at the release you deploy. The default is right
# while this directory sits inside one (solution-profile/skills/idp-build/starter);
# set it once you copy the starter out: make check IDP_REPO=~/src/idp
IDP_REPO ?= $(abspath $(CURDIR)/../../../..)
PYTHON ?= python3.12
VENV := .venv
VPY := $(VENV)/bin/python
# The CLI from the same checkout, installed by make setup.
IDP_CLI := $(VENV)/bin/idp-cli

CONFIG ?= config/config.yaml
STACK ?=
REGION ?= us-east-1
ADMIN_EMAIL ?=
TEMPLATE_URL ?=
CONFIG_PROFILE ?= default
SAMPLES ?= samples
TEST_SET ?=
# A published version of the test set's labels to score against, so runs stay
# comparable after the labels change; empty scores the current labels.
TEST_SET_VERSION ?=
TEST_SET_VERSION_ARG = $(if $(TEST_SET_VERSION),--test-set-version $(TEST_SET_VERSION))
CONTEXT ?= starter evaluation
PRESET ?=
# idp-cli process reads one glob and defaults to *.pdf; set FILE_PATTERN='*.png' (or
# another routed format) for a sample set that is not PDF.
FILE_PATTERN ?= *.pdf

# Offline runs see no AWS credentials, so a check that reached AWS would fail
# rather than pass on whatever account the shell happens to hold.
OFFLINE := env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE -u AWS_ACCESS_KEY_ID \
	-u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
	AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null \
	AWS_EC2_METADATA_DISABLED=true IDP_PROJECT_ROOT=$(IDP_REPO)

.PHONY: help setup check init deploy update-config process-samples evaluate delete

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /	/'

$(VPY):
	@test -d "$(IDP_REPO)/lib/idp_common_pkg" || { echo "IDP_REPO=$(IDP_REPO) is not an accelerator checkout; set IDP_REPO"; exit 2; }
	$(PYTHON) -m venv $(VENV)
	@# First-party packages come from the checkout, in one pip call, never by bare
	@# name: those names on public PyPI belong to unrelated parties.
	$(VPY) -m pip install --quiet -e "$(IDP_REPO)/lib/idp_common_pkg[image]" -e "$(IDP_REPO)/lib/idp_sdk" -e "$(IDP_REPO)/lib/idp_cli_pkg" "pytest>=8"

setup: $(VPY) ## Create .venv with idp_common, idp_sdk and idp-cli from IDP_REPO, plus pytest

check: $(VPY) ## Offline: validate the configuration and run the tests
	$(OFFLINE) $(VPY) scripts/validate_config.py $(CONFIG)
	$(OFFLINE) $(IDP_CLI) config-validate --config-file $(CONFIG) --strict
	$(OFFLINE) $(VPY) -m pytest -q tests

init: ## Offline: replace config/config.yaml with a preset (PRESET=<name>)
	@test -n "$(PRESET)" || { echo "usage: make init PRESET=<name>; presets: $$(ls $(IDP_REPO)/config_library/unified)"; exit 2; }
	cp "$(IDP_REPO)/config_library/unified/$(PRESET)/config.yaml" $(CONFIG)
	@echo "Copied $(PRESET). Set hitl.confidence_threshold in $(CONFIG), then run make check."

# $(call live,<command>): print the command; run it only with CONFIRM=1.
define live
	@echo "$(1)"
	@if [ "$(CONFIRM)" != "1" ]; then echo "Not run: this calls AWS. Re-run with CONFIRM=1 once a person has approved it."; exit 2; fi
	$(1)
endef

need = @test -n "$($(1))" || { echo "set $(1)=..."; exit 2; }

deploy: ## Live: create or update the stack with this configuration
	$(call need,STACK)
	$(call need,ADMIN_EMAIL)
	$(call need,TEMPLATE_URL)
	$(call live,$(IDP_CLI) deploy --stack-name $(STACK) --region $(REGION) --admin-email $(ADMIN_EMAIL) --custom-config $(CONFIG) --template-url $(TEMPLATE_URL) --wait)

update-config: ## Live: upload the configuration to a profile of a deployed stack
	$(call need,STACK)
	$(call live,$(IDP_CLI) config-upload --stack-name $(STACK) --region $(REGION) --config-file $(CONFIG) --config-profile $(CONFIG_PROFILE))

process-samples: ## Live: process the documents in SAMPLES matching FILE_PATTERN and wait
	$(call need,STACK)
	@skipped=$$(find $(SAMPLES) -type f ! -name README.md ! -iname '$(FILE_PATTERN)' | wc -l | tr -d ' '); \
	if [ "$$skipped" != 0 ]; then echo "Note: $$skipped file(s) in $(SAMPLES) do not match FILE_PATTERN='$(FILE_PATTERN)' and will not be processed."; fi
	$(call live,$(IDP_CLI) process --stack-name $(STACK) --region $(REGION) --dir $(SAMPLES) --file-pattern '$(FILE_PATTERN)' --config-profile $(CONFIG_PROFILE) --monitor)

evaluate: ## Live: run a Test Studio test set (TEST_SET=<id>, optional TEST_SET_VERSION=<n>) and wait; read it with idp-cli test-result
	$(call need,STACK)
	$(call need,TEST_SET)
	$(call live,$(IDP_CLI) process --stack-name $(STACK) --region $(REGION) --test-set $(TEST_SET) $(TEST_SET_VERSION_ARG) --config-profile $(CONFIG_PROFILE) --context "$(CONTEXT)" --monitor)

delete: ## Live: delete the stack (buckets are retained unless you add idp-cli delete flags)
	$(call need,STACK)
	$(call live,$(IDP_CLI) delete --stack-name $(STACK) --region $(REGION) --wait)
