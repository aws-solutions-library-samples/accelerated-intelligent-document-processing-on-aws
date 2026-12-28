# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# The workflows DMN engine, built and tested in a JDK 21 container so a developer
# needs Docker but no local JDK. CodeBuild builds the deployed jar the same way.

MAVEN_IMAGE ?= public.ecr.aws/docker/library/maven:3-amazoncorretto-21
M2_CACHE ?= $(HOME)/.cache/m2-idp-workflows
ENGINE_DIR := $(abspath src/dmn_engine)

# The container is removed when Maven exits (docker's --rm); nothing on the host is.
MAVEN = mkdir -p $(M2_CACHE) && docker run --rm -u $$(id -u):$$(id -g) \
	-v $(M2_CACHE):/m2 -v $(ENGINE_DIR):/src -w /src $(MAVEN_IMAGE) \
	mvn -B -q -Dmaven.repo.local=/m2/repository

.PHONY: dmn-engine golden test

# Compile, run the JUnit suite (golden answers included) and build the jar.
dmn-engine:
	$(MAVEN) package

# Rewrite the engine's recorded answers after a deliberate change; review the diff.
golden:
	$(MAVEN) -Dgolden.write=true test

test: dmn-engine
