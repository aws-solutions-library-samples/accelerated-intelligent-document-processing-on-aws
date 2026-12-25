# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Starts the emulator, deploys the checkout to it, and takes both down again."""

from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import boto3

from . import emulator, stack
from .no_aws import RefusingProxy
from .scenario import Deployment
from .templates import SHARED, WORK
from .worker import Worker

HOME = SHARED / "home"
LOGS = WORK / "logs"
#: Names what a kept stack was deployed from.
DEPLOYED = SHARED / "deployed.sha256"
#: Outside the checkout, because every worktree starts a container of the same name.
LOCK = Path(tempfile.gettempdir()) / f"idp-emulator-tests-{os.getuid()}.lock"


@contextmanager
def the_only_run(tell: Callable[[str], None]) -> Iterator[None]:
    """Wait for a run that another checkout started: they share the container's name."""
    SHARED.mkdir(exist_ok=True)
    with LOCK.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            tell("waiting for another run of the emulator tests to finish")
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def deployed(*, keep: bool, web_ui: bool = False) -> Iterator[Deployment]:
    """The stack of this checkout, with the host worker answering for its functions.

    ``keep`` leaves the emulator running afterwards, and uses the one an earlier run
    left when it was deployed from the same templates and files. Handler code is not
    part of that: the worker always runs it from the checkout.
    """
    objects, substituted = stack.artifacts(web_ui)
    digest = hashlib.sha256()
    for key, body in sorted(objects.items()):
        digest.update(f"{key} {len(body)}\n".encode() + body)
    fingerprint = digest.hexdigest()
    running = emulator.running(HOME) if keep else None
    reuse = (
        running is not None
        and DEPLOYED.is_file()
        and DEPLOYED.read_text() == fingerprint
    )
    DEPLOYED.unlink(missing_ok=True)
    for log in LOGS.glob("*.log"):
        log.unlink()
    instance = running if running and reuse else emulator.start(HOME)
    proxy = RefusingProxy()
    environment = instance.client_env(proxy.url)
    caller = dict(os.environ)
    os.environ.clear()
    os.environ.update(environment)
    try:
        session = boto3.Session()
        worker = Worker(session, substituted.functions, environment, LOGS)
        worker.start()
        try:
            if not reuse:
                stack.upload(session, objects)
                stack.create(session)
            DEPLOYED.write_text(fingerprint)
            yield Deployment(
                session=session,
                worker=worker,
                outputs=stack.outputs(session),
                substitutions=substituted.substitutions,
                escaped=proxy.attempts,
            )
        finally:
            worker.stop()
    finally:
        os.environ.clear()
        os.environ.update(caller)
        proxy.close()
        if not keep:
            emulator.stop()
