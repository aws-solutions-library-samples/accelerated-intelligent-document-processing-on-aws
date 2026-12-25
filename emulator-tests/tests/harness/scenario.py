# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What a scenario does: installs its profile, submits its documents, reads results."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml

from idp_common.config.lambda_hook_coverage import HOOKABLE_SETTINGS, LAMBDA_HOOK_MODEL
from idp_sdk import IDPClient

from . import documents
from .emulator import ACCOUNT_ID, REGION
from .model import FakeModel, MissingAnswer
from .stack import STACK, forwarder_package
from .worker import Worker

MODEL_ROLE = "idp-emulator-model"
WORKFLOW_SECONDS = 90
#: How long the emulator may take to list what a workflow did.
SETTLE_SECONDS = 20
EXECUTION_ENDS = {
    "ExecutionSucceeded",
    "ExecutionFailed",
    "ExecutionAborted",
    "ExecutionTimedOut",
}
OCR_FEATURES = [{"name": "TABLES"}, {"name": "LAYOUT"}]


@dataclass
class Deployment:
    """The deployed stack every scenario of a run shares."""

    session: Any
    worker: Worker
    outputs: dict[str, str]
    substitutions: list[str]
    #: Requests a client or a handler made to anything but the emulator.
    escaped: list[str]
    #: Part of every document's key, because a kept stack holds earlier documents.
    run: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def client(self, service: str) -> Any:
        return self.session.client(service)

    def table(self, output: str) -> Any:
        return self.session.resource("dynamodb").Table(self.outputs[output])


@dataclass
class Scenario:
    name: str
    data: Path
    deployment: Deployment

    @cached_property
    def model(self) -> FakeModel:
        """This scenario's fake model, deployed on first use."""
        path = self.data / "answers.yaml"
        answers = yaml.safe_load(path.read_text()) if path.is_file() else {}
        model = FakeModel(self.name, answers, self.deployment.worker.logs)
        member = f"the fake model {self.model_name}"
        self.deployment.worker.add_builtin(member, model)
        _deploy_model(self.deployment.session, self.model_name, member)
        return model

    @property
    def model_name(self) -> str:
        # The accelerator's functions may invoke only names with this prefix. The run is
        # in the name so that a document an earlier run left in a kept stack asks that
        # run's model, not this one's.
        return f"GENAIIDP-emulator-{self.name}-{self.deployment.run}"

    def install_profile(self, settings: Mapping[str, Any] | None = None) -> str:
        """Save ``profile.yaml`` with every model on the hook; returns its name.

        ``settings`` adds values known only at run time, by dotted path.
        """
        assert self.model is not None
        profile = yaml.safe_load((self.data / "profile.yaml").read_text())
        arn = f"arn:aws:lambda:{REGION}:{ACCOUNT_ID}:function:{self.model_name}"
        for setting in HOOKABLE_SETTINGS.values():
            _set(profile, setting.path, LAMBDA_HOOK_MODEL)
            _set(profile, setting.hook_field, arn)
        # The emulator's Textract does not implement the default's SIGNATURES feature.
        profile.setdefault("ocr", {}).setdefault("features", OCR_FEATURES)
        # Saving is refused when a model would be called any other way.
        _set(profile, "model_routing.require_lambda_hook", True)
        for setting, value in (settings or {}).items():
            _set(profile, setting, value)
        path = self.deployment.worker.logs / f"{self.name}.profile.yaml"
        path.write_text(yaml.safe_dump(profile))
        result = IDPClient(stack_name=STACK, region=REGION).config.upload(
            config_file=str(path), config_profile=self.name
        )
        assert result.success, result
        return self.name

    def pdf(self, document: str) -> bytes:
        """``<document>.txt`` as a PDF."""
        return documents.pdf(self.data / f"{document}.txt")

    def key(self, document: str) -> str:
        """The input bucket key :meth:`upload` gives ``document``."""
        return f"{self.name}/{self.deployment.run}/{document}.pdf"

    def upload(self, document: str, profile: str | None = None) -> str:
        """Put ``<document>.txt``, as a PDF, in the input bucket; returns its key."""
        return self.upload_bytes(f"{document}.pdf", self.pdf(document), profile)

    def upload_bytes(self, name: str, body: bytes, profile: str | None = None) -> str:
        key = f"{self.name}/{self.deployment.run}/{name}"
        self.deployment.client("s3").put_object(
            Bucket=self.deployment.outputs["S3InputBucketName"],
            Key=key,
            Body=body,
            Metadata={"config-version": profile} if profile else {},
        )
        return key

    def tracking_row(self, key: str) -> dict[str, Any]:
        table = self.deployment.table("TrackingTableName")
        return table.get_item(Key={"PK": f"doc#{key}", "SK": "none"}).get("Item", {})

    def wait(self, key: str, *statuses: str) -> dict[str, Any]:
        """The tracking row once the document has one of ``statuses``."""
        wanted = statuses or ("COMPLETED",)
        row: dict[str, Any] = {}
        deadline = time.monotonic() + WORKFLOW_SECONDS
        while time.monotonic() < deadline:
            if self.model.missing:
                raise MissingAnswer(self.model.missing[0])
            row = self.tracking_row(key)
            status = row.get("ObjectStatus")
            if status in wanted:
                return row
            if status in ("COMPLETED", "FAILED", "ABORTED"):
                break
            time.sleep(0.25)
        raise AssertionError(
            f"{key} has the status {row.get('ObjectStatus')}, not {' or '.join(wanted)}"
        )

    def results(self, key: str) -> list[dict[str, Any]]:
        """The ``inference_result`` of each section, in section order."""
        bucket = self.deployment.outputs["S3OutputBucketName"]
        s3 = self.deployment.client("s3")
        listed = s3.list_objects_v2(Bucket=bucket, Prefix=f"{key}/sections/")
        keys = [
            item["Key"]
            for item in listed.get("Contents", [])
            if item["Key"].endswith("/result.json")
        ]
        return [
            json.loads(s3.get_object(Bucket=bucket, Key=name)["Body"].read())[
                "inference_result"
            ]
            for name in sorted(keys, key=lambda name: int(name.split("/")[-2]))
        ]

    def executions(self, key: str = "") -> list[str]:
        """The workflows started so far for ``key``, or for any of its documents."""
        states = self.deployment.client("stepfunctions")
        names = [key] if key else [self.name, self.deployment.run]
        pages = states.get_paginator("list_executions").paginate(
            stateMachineArn=self.deployment.outputs["StateMachineArn"]
        )
        started = [
            execution["executionArn"]
            for page in pages
            for execution in page["executions"]
        ]
        return [
            arn
            for arn in started
            if all(
                name in states.describe_execution(executionArn=arn)["input"]
                for name in names
            )
        ]

    def history(self, key: str) -> list[dict[str, Any]]:
        """The events of the document's workflow, which has to have ended.

        The emulator lists an event some time after it happened, so this waits for the
        last one.
        """
        arn = self.tracking_row(key)["WorkflowExecutionArn"]
        states = self.deployment.client("stepfunctions")
        deadline = time.monotonic() + SETTLE_SECONDS
        while True:
            pages = states.get_paginator("get_execution_history").paginate(
                executionArn=arn
            )
            events = [event for page in pages for event in page["events"]]
            if events and events[-1]["type"] in EXECUTION_ENDS:
                return events
            if time.monotonic() > deadline:
                raise AssertionError(f"the workflow {arn} has not ended")
            time.sleep(0.5)

    def states_entered(self, key: str) -> list[str]:
        """The workflow states the document reached, in order, those of a Map included."""
        return [
            event["stateEnteredEventDetails"]["name"]
            for event in self.history(key)
            if "stateEnteredEventDetails" in event
        ]


def _set(profile: dict[str, Any], path: str, value: Any) -> None:
    *parents, last = path.split(".")
    for name in parents:
        profile = profile.setdefault(name, {})
    profile[last] = value


def _deploy_model(session: Any, name: str, member: str) -> None:
    iam = session.client("iam")
    trust = {
        "Effect": "Allow",
        "Principal": {"Service": "lambda.amazonaws.com"},
        "Action": "sts:AssumeRole",
    }
    try:
        iam.create_role(
            RoleName=MODEL_ROLE,
            AssumeRolePolicyDocument=json.dumps(
                {"Version": "2012-10-17", "Statement": [trust]}
            ),
        )
    except iam.exceptions.EntityAlreadyExistsException:
        pass
    functions = session.client("lambda")
    functions.create_function(
        FunctionName=name,
        Runtime="python3.12",
        Handler="index.handler",
        Role=f"arn:aws:iam::{ACCOUNT_ID}:role/{MODEL_ROLE}",
        Code={"ZipFile": forwarder_package()},
        Timeout=30,
        Environment={"Variables": {"IDP_EMULATOR_FUNCTION": member}},
    )
    functions.get_waiter("function_active_v2").wait(
        FunctionName=name, WaiterConfig={"Delay": 1}
    )
