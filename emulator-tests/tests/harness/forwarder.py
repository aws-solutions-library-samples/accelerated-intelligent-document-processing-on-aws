# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The code every image function runs inside the emulator.

It sends the event to the host worker (``harness/worker.py``), which runs the real
handler, and returns the answer. The emulator's Python has no compiled modules and can
reach only the emulator, so this file uses boto3 and the standard library, and passes
events and answers through S3 with a queue message as the signal.
"""

import json
import os
import time
import uuid

import boto3

FUNCTION = os.environ["IDP_EMULATOR_FUNCTION"]
#: The bucket and the queue shared with the host worker, both of this name.
EXCHANGE = "idp-emulator-exchange"
#: The emulator really waits for about 20 seconds of one invocation, whatever the
#: function's Timeout says (aws/aws-emulator#641).
WAIT_SECONDS = 19


class HostHandlerError(Exception):
    """The handler raised on the host; the message starts with its error type."""


def handler(event, context):
    bucket = EXCHANGE
    s3 = boto3.client("s3")
    sqs = boto3.client("sqs")
    call = str(uuid.uuid4())
    s3.put_object(Bucket=bucket, Key=f"events/{call}", Body=json.dumps(event).encode())
    message = {
        "call": call,
        "function": FUNCTION,
        "name": context.function_name,
        "arn": context.invoked_function_arn,
        "request": context.aws_request_id,
        # The function's own role session, which the emulator issued for this run. The
        # handler makes its calls with it, so a grant the template forgot is refused.
        "credentials": {
            name: os.environ[name]
            for name in (
                "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY",
                "AWS_SESSION_TOKEN",
            )
        },
    }
    queue = sqs.get_queue_url(QueueName=EXCHANGE)["QueueUrl"]
    sqs.send_message(QueueUrl=queue, MessageBody=json.dumps(message))
    if isinstance(event, dict) and "ResponseURL" in event and "RequestType" in event:
        # A custom resource answers CloudFormation itself, at its ResponseURL, so it
        # may take as long as it likes.
        return None
    started = time.time()
    pause = 0.05
    while time.time() - started < WAIT_SECONDS:
        time.sleep(pause)
        pause = min(pause * 1.5, 0.4)
        try:
            body = s3.get_object(Bucket=bucket, Key=f"answers/{call}")["Body"].read()
        except Exception as error:
            if "NoSuchKey" in str(error) or "NoSuchKey" in type(error).__name__:
                continue
            raise
        answer = json.loads(body)
        if "error" in answer:
            # The type is created by name, because Step Functions matches a Retry or
            # Catch on the error's class name.
            raise type(answer["type"], (HostHandlerError,), {})(answer["error"])
        return answer["result"]
    raise TimeoutError(
        f"{FUNCTION} did not answer within {time.time() - started:.0f} s, the longest "
        "a function in the emulator can wait"
    )
