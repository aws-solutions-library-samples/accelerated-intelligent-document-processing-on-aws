# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""One function's process: imports its handler once, then answers calls on stdin.

``python runner.py <source directory> <module.function>`` with the environment the
deployed function has. Each line on stdin is a call and each line it writes is that
call's answer. Everything a handler prints goes to stderr, which is the function's log.
"""

import importlib
import json
import os
import sys
import time
import traceback
from decimal import Decimal


class Context:
    """The parts of the Lambda context object handlers read."""

    def __init__(self, call, timeout):
        self.function_name = call["name"]
        self.function_version = "$LATEST"
        self.invoked_function_arn = call["arn"]
        self.aws_request_id = call["request"]
        self.memory_limit_in_mb = os.environ["AWS_LAMBDA_FUNCTION_MEMORY_SIZE"]
        self.log_group_name = os.environ["AWS_LAMBDA_LOG_GROUP_NAME"]
        self.log_stream_name = "emulator-tests"
        self.identity = None
        self.client_context = None
        self._deadline = time.monotonic() + timeout

    def get_remaining_time_in_millis(self):
        return max(0, int((self._deadline - time.monotonic()) * 1000))


def _plain(value):
    # Lambda's Python runtime writes a Decimal as a number and refuses anything else.
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def main():
    answers = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    source, handler_name = sys.argv[1:3]
    timeout = float(os.environ.pop("IDP_EMULATOR_TIMEOUT"))
    # The function's own directory first, and not this file's, as Lambda has it.
    sys.path[0] = source
    os.chdir(source)
    handler, load_error = None, None
    try:
        module, _, name = handler_name.rpartition(".")
        handler = getattr(importlib.import_module(module), name)
    except BaseException as error:  # noqa: BLE001 - reported as the call's answer
        load_error = error
    for line in sys.stdin:
        call = json.loads(line)
        try:
            if load_error is not None:
                raise load_error
            result = handler(call["event"], Context(call, timeout))
            answer = json.dumps({"result": result}, default=_plain)
        except BaseException as error:  # noqa: BLE001 - reported as the call's answer
            answer = json.dumps(
                {
                    "type": type(error).__name__,
                    "error": str(error),
                    "traceback": "".join(traceback.format_exception(error)),
                }
            )
        answers.write(answer + "\n")
        answers.flush()


if __name__ == "__main__":
    main()
