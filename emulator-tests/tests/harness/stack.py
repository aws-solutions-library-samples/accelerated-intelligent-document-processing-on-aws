# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Uploads what a publish would, and deploys the root stack to the emulator."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from . import templates
from .emulator import ACCOUNT_ID, REGION
from .templates import ARTIFACT_PREFIX, REPO, SHARED

from idp_sdk._core import webui_bundle  # noqa: E402  isort: skip
from idp_sdk._core.publish import IDPPublisher  # noqa: E402  isort: skip

STACK = "idp-emulator"
ADMIN_EMAIL = "admin@example.com"
ARTIFACT_BUCKET = "idp-emulator-artifacts"
PARAMETERS = {
    "AdminEmail": ADMIN_EMAIL,
    "LogLevel": "INFO",
    # The emulator refuses a distribution whose geo restriction lists no country.
    "CloudFrontAllowedGeos": "US",
    # The emulator's repository URIs name this host, which the templates refuse. No image
    # is published, so nothing is read from this repository.
    "ExternalImageRepositoryUri": f"{ACCOUNT_ID}.dkr.ecr.{REGION}.amazonaws.com/idp",
    # Queries need a managed model, and the emulator cannot create this stack's data
    # source: it has no Value attribute for an SSM parameter.
    "DocumentKnowledgeBase": "DISABLED",
    # The emulator checks textract:CreateProject against every resource, and the
    # template grants it on projects only.
    "EnableTextractInsightsOCRProject": "false",
    # The sample datasets are downloads from outside AWS, which this tier cannot reach.
    "EnableTestSetRealKieFccVerified": "false",
    "EnableTestSetOcrBenchmark": "false",
    "EnableTestSetDocSplit": "false",
    "EnableTestSetFakeW2": "false",
}


class DeployError(RuntimeError):
    """The stack did not reach CREATE_COMPLETE."""


def _web_ui_bundle(needed: bool, out: Path) -> webui_bundle.Bundle:
    """The bundle of the checkout's web UI, or of one placeholder page.

    Only the ``web_ui`` theme opens the UI, and building it takes a minute the first
    time, so the other themes deploy the placeholder. Once it is built they deploy it as
    well, so that a kept stack serves every theme.
    """
    ui = REPO / "src" / "ui"
    checksum = webui_bundle.source_checksum(ui)
    built = SHARED / "web-ui"
    if needed or list(built.glob(f"{checksum[:16]}-nolint/webui-*.zip")):
        bundle, _ = webui_bundle.build_bundle(
            ui, built, checksum, lint=False, env=os.environ
        )
        return bundle
    page = out / "placeholder"
    page.mkdir()
    (page / "index.html").write_text("<!doctype html><title>IDP</title>")
    return webui_bundle.write_bundle(page, out)


def artifacts(web_ui: bool) -> tuple[dict[str, bytes], templates.Substituted]:
    """Everything the stack reads from the artifacts bucket, by key."""
    objects: dict[str, bytes] = {}
    publisher = IDPPublisher()
    configs = sorted(
        str(path.relative_to(REPO / "config_library"))
        for path in (REPO / "config_library").rglob("*")
        if path.is_file()
    )
    publisher._SAMPLES_DIR = str(REPO / "samples")
    samples = publisher.generate_sample_file_list()
    for name in configs:
        path = REPO / "config_library" / name
        objects[f"{ARTIFACT_PREFIX}/config_library/{name}"] = path.read_bytes()
    for name in samples:
        path = REPO / "samples" / name
        objects[f"{ARTIFACT_PREFIX}/samples/{name}"] = path.read_bytes()
    with tempfile.TemporaryDirectory() as scratch:
        bundle = _web_ui_bundle(web_ui, Path(scratch))
        objects[f"{ARTIFACT_PREFIX}/{bundle.key}"] = bundle.path.read_bytes()
    objects[templates.FORWARDER_KEY] = forwarder_package()

    done = templates.substitute(
        ARTIFACT_BUCKET,
        {
            "<CONFIG_FILES_LIST_TOKEN>": json.dumps(configs),
            "<SAMPLE_FILES_LIST_TOKEN>": json.dumps(samples),
            "<WEBUI_ZIPFILE_TOKEN>": bundle.key,
        },
        {**PARAMETERS, "AWS::Region": REGION, "AWS::Partition": "aws"},
    )
    objects.update(done.files)
    for template, document in done.templates.items():
        objects[templates.template_key(template)] = templates.render(document).encode()
    return objects, done


def forwarder_package() -> bytes:
    archive = io.BytesIO()
    # A fixed date, so that the same code gives the same bytes.
    entry = zipfile.ZipInfo("index.py", date_time=(2026, 1, 1, 0, 0, 0))
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr(entry, Path(__file__).with_name("forwarder.py").read_text())
    return archive.getvalue()


def upload(session: Any, objects: dict[str, bytes]) -> None:
    s3 = session.client("s3")
    s3.create_bucket(Bucket=ARTIFACT_BUCKET)
    for key, body in objects.items():
        s3.put_object(Bucket=ARTIFACT_BUCKET, Key=key, Body=body)


def create(session: Any) -> None:
    """Create the root stack and wait for it."""
    cloudformation = session.client("cloudformation")
    key = templates.template_key("template.yaml")
    cloudformation.create_stack(
        StackName=STACK,
        TemplateURL=f"https://{ARTIFACT_BUCKET}.s3.amazonaws.com/{key}",
        Parameters=[
            {"ParameterKey": name, "ParameterValue": value}
            for name, value in PARAMETERS.items()
        ],
        Capabilities=[
            "CAPABILITY_IAM",
            "CAPABILITY_NAMED_IAM",
            "CAPABILITY_AUTO_EXPAND",
        ],
        DisableRollback=True,
        # The emulator's own validation gives up part-way through a template this size,
        # and then reports properties it did not evaluate as missing.
        DisableValidation=True,
    )
    status = "CREATE_IN_PROGRESS"
    while status == "CREATE_IN_PROGRESS":
        time.sleep(0.25)
        reply = cloudformation.describe_stacks(StackName=STACK)
        status = reply["Stacks"][0]["StackStatus"]
    if status != "CREATE_COMPLETE":
        failures = "\n".join(
            f"  {event['LogicalResourceId']} ({event['ResourceType']}): "
            f"{event.get('ResourceStatusReason', '')}"
            for event in failed_events(session)
        )
        raise DeployError(f"the stack ended {status}:\n{failures}")


def stacks(session: Any) -> list[str]:
    """The root stack and every stack nested in it, by name."""
    pages = session.client("cloudformation").get_paginator("describe_stacks")
    return sorted(
        stack["StackName"]
        for page in pages.paginate()
        for stack in page["Stacks"]
        if stack["StackName"] == STACK or stack["StackName"].startswith(f"{STACK}-")
    )


def resources_of(session: Any, stack: str) -> list[dict[str, Any]]:
    pages = session.client("cloudformation").get_paginator("list_stack_resources")
    return [
        summary
        for page in pages.paginate(StackName=stack)
        for summary in page["StackResourceSummaries"]
    ]


def failed_events(session: Any) -> list[dict[str, Any]]:
    """Every failure, in the root stack and the nested ones, oldest first."""
    pages = session.client("cloudformation").get_paginator("describe_stack_events")
    found = []
    for stack in stacks(session):
        for page in pages.paginate(StackName=stack):
            for event in page["StackEvents"]:
                if event["ResourceStatus"].endswith("FAILED"):
                    found.append(event)
    return sorted(found, key=lambda event: event["Timestamp"])


def outputs(session: Any, stack: str = STACK) -> dict[str, str]:
    reply = session.client("cloudformation").describe_stacks(StackName=stack)
    return {
        output["OutputKey"]: output["OutputValue"]
        for output in reply["Stacks"][0].get("Outputs", [])
    }
