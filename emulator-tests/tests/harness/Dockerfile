# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# The pinned AWS emulator (github.com/aws/aws-emulator). harness/emulator.py passes the
# version and the package's SHA-256; this file names neither, so the pin has one home.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal
ARG EMULATOR_VERSION
ARG PACKAGE_SHA256
RUN curl -fsSL "https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/aws-emulator-${EMULATOR_VERSION}-1-$(uname -m).rpm" \
      -o /tmp/aws-emulator.rpm \
    && echo "${PACKAGE_SHA256}  /tmp/aws-emulator.rpm" | sha256sum -c - \
    && rpm -i /tmp/aws-emulator.rpm && rm /tmp/aws-emulator.rpm
# Every interface INSIDE the container. harness/emulator.py publishes the ports on
# 127.0.0.1 only, so nothing outside this host can reach them.
ENV EMULATOR_BIND_ADDRESS=0.0.0.0
ENTRYPOINT ["aws-emulator"]
