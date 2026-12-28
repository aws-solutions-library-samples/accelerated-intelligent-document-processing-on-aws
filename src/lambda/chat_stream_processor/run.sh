#!/bin/bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# The ENTRYPOINT of the chat-stream image (the python-lwa recipe). The AWS Lambda
# Web Adapter runs as an extension from /opt/extensions and owns the Lambda Runtime
# API; this script is the runtime process, and only has to serve HTTP on the port
# the adapter probes (8080 unless AWS_LWA_PORT/PORT says otherwise). The adapter
# bridges the Function URL's RESPONSE_STREAM invocation to the app's streamed
# response.
#
# The image's code layer is this directory as it is in the repository, so the two
# vendored processor modules are under vendored/. They are imported by their own
# module names (chat_with_document_processor, agent_chat_processor), so that
# directory goes on the path after the task root. idp_common and the third-party
# packages are installed at the top of the task root.
set -euo pipefail
TASK_ROOT="${LAMBDA_TASK_ROOT:-/var/task}"
PORT="${PORT:-8080}"
export PYTHONPATH="${TASK_ROOT}:${TASK_ROOT}/vendored${PYTHONPATH:+:${PYTHONPATH}}"
cd "${TASK_ROOT}"
exec python -m uvicorn app:app --host 0.0.0.0 --port "${PORT}" --no-access-log
