# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A document that arrives while the workflow limit is reached waits for a free slot."""

import time
from contextlib import contextmanager, suppress

from harness import resources
from harness.scenario import WORKFLOW_SECONDS
from harness.stack import STACK

PROCESSOR = "template.yaml#QueueProcessor"
#: How long a refused document waits for its next try. The queue's own minute would be
#: most of this scenario's time.
RETRY_SECONDS = 3


@contextmanager
def one_workflow_at_a_time(deployment):
    """The deployed stack with a workflow limit of one."""
    functions = deployment.client("lambda")
    name = resources.physical_ids(deployment.session, STACK)["QueueProcessor"]
    deployed = functions.get_function_configuration(FunctionName=name)
    variables = deployed["Environment"]["Variables"]

    def configure(limit):
        functions.update_function_configuration(
            FunctionName=name,
            Environment={"Variables": {**variables, "MAX_CONCURRENT": limit}},
        )
        deployment.worker.reconfigured(PROCESSOR)

    configure("1")
    try:
        yield
    finally:
        configure(variables["MAX_CONCURRENT"])


def receipts(deployment, key):
    """The receipt of each time the processor was given the message of ``key``."""
    return [
        record["receiptHandle"]
        for call in deployment.worker.calls
        if call.function == PROCESSOR
        for record in call.event["Records"]
        if key in record["body"]
    ]


def retry_sooner_until_accepted(scenario, key):
    """Shorten the wait after each refusal, until the document has a workflow.

    The queue's setting cannot be shortened instead: the emulator's mapping keeps the
    one it was created with.
    """
    sqs = scenario.deployment.client("sqs")
    queue = resources.physical_ids(scenario.deployment.session, STACK)["DocumentQueue"]
    shortened = 0
    deadline = time.monotonic() + WORKFLOW_SECONDS
    while time.monotonic() < deadline:
        if "WorkflowExecutionArn" in scenario.tracking_row(key):
            return
        read = receipts(scenario.deployment, key)
        for receipt in read[shortened:]:
            # The message is gone when this read was the one that was accepted.
            with suppress(sqs.exceptions.ClientError):
                sqs.change_message_visibility(
                    QueueUrl=queue,
                    ReceiptHandle=receipt,
                    VisibilityTimeout=RETRY_SECONDS,
                )
        shortened = len(read)
        time.sleep(0.2)


def test_the_second_document_waits_for_the_first(scenario):
    deployment = scenario.deployment
    profile = scenario.install_profile()

    with one_workflow_at_a_time(deployment):
        first = scenario.upload("first", profile)
        retry_sooner_until_accepted(scenario, first)
        second = scenario.upload("second", profile)
        retry_sooner_until_accepted(scenario, second)
        rows = [scenario.wait(key) for key in (first, second)]

    states = deployment.client("stepfunctions")
    earlier, later = (
        states.describe_execution(executionArn=row["WorkflowExecutionArn"])
        for row in rows
    )
    assert len(receipts(deployment, second)) > 1, "the second was never refused"
    assert earlier["stopDate"] <= later["startDate"]
