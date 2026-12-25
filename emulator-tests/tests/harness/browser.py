# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A browser that reaches the emulator, and nothing else."""

from __future__ import annotations

import email
import importlib.util
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

import boto3
from botocore.exceptions import ClientError

from .emulator import API_PORT, REGION
from .scenario import Deployment
from .templates import SHARED

NODE = 26  # What src/ui/package.json asks for.
#: Browsers go here, not to the user's cache.
BROWSERS = SHARED / "browsers"
#: The host names the web UI calls, all of which the emulator answers on one port.
HOSTS = f"MAP *.amazonaws.com 127.0.0.1:{API_PORT}, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"
VIEWPORT = {"width": 1440, "height": 1000}
#: What the page gets from this process instead of from the emulator, for the verdict.
SUBSTITUTIONS = [
    "web UI: the page's calls are relayed without their origin, which the emulator "
    "refuses, and the answers of AWS's own services are allowed for every origin",
    "web UI: an upload is written with the role session that signed its form, because "
    "the emulator refuses the form; the limits in the signed policy are not checked",
]

#: The calls this process makes for the page. The emulator refuses a call that names the
#: page's origin, to keep web sites from using an emulator on a developer's machine, and
#: has no setting that admits one origin.
RELAYED = re.compile(r"^https://[^/]+\.amazonaws\.com/")
#: A bucket's address as the handlers sign it, which the page's security policy refuses.
SIGNED = re.compile(rf"https://127\.0\.0\.1:{API_PORT}/([a-z0-9.-]+)")
BUCKET = re.compile(r"^(.+)\.s3\.[a-z0-9-]+\.amazonaws\.com$")


def unavailable() -> str | None:
    """Why this host cannot run a browser scenario, or None when it can."""
    node = shutil.which("node")
    version = (
        subprocess.run([node, "--version"], capture_output=True, text=True).stdout
        if node
        else ""
    )
    found = re.match(r"v(\d+)", version)
    if not found or int(found[1]) < NODE:
        return (
            f"building the web UI needs Node {NODE}; found {version.strip() or 'none'}"
        )
    if importlib.util.find_spec("playwright") is None or not list(
        BROWSERS.glob("chromium*")
    ):
        return "the browser is not installed; run the target emulator-setup"
    return None


@contextmanager
def page(deployment: Deployment) -> Iterator[Any]:
    """The web UI's first page, in a new browser profile."""
    from playwright.sync_api import sync_playwright

    deployment.substitutions += [
        line for line in SUBSTITUTIONS if line not in deployment.substitutions
    ]
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            args=[
                f"--host-resolver-rules={HOSTS}",
                "--no-proxy-server",
                # On some macOS hosts the separate process draws nothing, and every
                # click then waits for a page that never settles.
                "--in-process-gpu",
            ]
        )
        # The emulator's certificate names this host only, not the hosts of AWS.
        context = browser.new_context(ignore_https_errors=True, viewport=VIEWPORT)
        context.route(RELAYED, lambda route: _relay(route, deployment.worker.sessions))
        try:
            page = context.new_page()
            page.goto(deployment.outputs["ApplicationWebURL"])
            yield page
        finally:
            browser.close()


def _store(form: Any, bucket: str, sessions: Mapping[str, Mapping[str, str]]) -> int:
    """Do a form upload with the role session that signed the form; returns the status.

    The emulator refuses every form a role signed, because it cannot work out what the
    signature should be. A plain write by the same session needs the same grants. What the
    signed policy limits, such as the size of the file, is not checked.
    """
    kind = form.headers["content-type"]
    message = email.message_from_bytes(
        f"Content-Type: {kind}\r\n\r\n".encode() + form.post_data_buffer
    )
    parts = {
        str(part.get_param("name", header="content-disposition")): part.get_payload(
            decode=True
        )
        for part in message.get_payload()
    }
    fields = {name: value.decode() for name, value in parts.items() if name != "file"}
    session = sessions[fields["x-amz-credential"].split("/")[0]]
    client = boto3.client(
        "s3",
        aws_access_key_id=session["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=session["AWS_SECRET_ACCESS_KEY"],
        aws_session_token=session["AWS_SESSION_TOKEN"],
    )
    prefix = "x-amz-meta-"
    try:
        client.put_object(
            Bucket=bucket,
            Key=fields["key"],
            Body=parts["file"],
            ContentType=fields["Content-Type"],
            Metadata={
                name.removeprefix(prefix): value
                for name, value in fields.items()
                if name.startswith(prefix)
            },
        )
    except ClientError as error:
        return error.response["ResponseMetadata"]["HTTPStatusCode"]
    return 204


def _relay(route: Any, sessions: Mapping[str, Mapping[str, str]]) -> None:
    """Make a page's call for it, without its origin.

    The accelerator's own API has to allow the page itself, so nothing is added to its
    answers. The services of AWS allow every origin, and the emulator does not say so. It
    creates the buckets without the rules the template gives them, so their answers are
    allowed here too.
    """
    sent = route.request
    address = urlsplit(sent.url)
    bucket = BUCKET.match(address.netloc)
    added = (
        {}
        if ".execute-api." in address.netloc
        else {
            "access-control-allow-origin": "*",
            "access-control-allow-headers": "*",
            "access-control-expose-headers": "*",
        }
    )
    if added and sent.method == "OPTIONS":
        route.fulfill(status=200, headers=added)
        return
    if bucket and sent.method == "POST":
        route.fulfill(status=_store(sent, bucket[1], sessions), headers=added)
        return
    host = f"127.0.0.1:{API_PORT}" if bucket else address.netloc
    path = f"/{bucket[1]}{address.path}" if bucket else address.path
    if address.query:
        path = f"{path}?{address.query}"
    request = urllib.request.Request(
        f"https://127.0.0.1:{API_PORT}{path}",
        data=sent.post_data_buffer,
        headers={
            **{name: v for name, v in sent.headers.items() if name != "origin"},
            "Host": host,
        },
        method=sent.method,
    )
    try:
        reply = urllib.request.urlopen(request, timeout=30)  # nosec B310
    except urllib.error.HTTPError as error:
        reply = error
    with reply:
        headers = {name.lower(): value for name, value in reply.headers.items()}
        body = reply.read()
    if ".execute-api." in address.netloc:
        body = SIGNED.sub(
            rf"https://\1.s3.{REGION}.amazonaws.com", body.decode()
        ).encode()
        headers.pop("content-length", None)
    route.fulfill(status=reply.status, headers={**headers, **added}, body=body)
