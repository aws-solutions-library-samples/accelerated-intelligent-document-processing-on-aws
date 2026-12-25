# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The pinned AWS emulator: its container, and the environment that reaches only it.

The version is pinned here and nowhere else. To raise it, change
:data:`EMULATOR_VERSION` and both checksums, then run the whole suite.
"""

from __future__ import annotations

import os
import platform
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

EMULATOR_VERSION = "1.0.1367"
#: SHA-256 of ``aws-emulator-<version>-1-<arch>.rpm``, by ``uname -m`` in the container.
PACKAGE_SHA256 = {
    "aarch64": "f4c98a3138c82961572171dd788975f3fd71dfbb84a8f39adbbbc8b91759bdfe",
    "x86_64": "0d40d2b82469a212125e7b0c3abce41d0e804e12d674665ae192d2c80f3e1c2d",
}
CONTAINER = "idp-emulator-tests"
#: The API port, and the range resource endpoints (REST APIs, function URLs, web
#: distributions) are served on. Neither is the emulator's default, so a developer's
#: own emulator can keep running beside the tests.
API_PORT = 19397
ENDPOINT_PORTS = (19398, 19427)
REGION = "us-east-1"
ACCOUNT_ID = "000000000000"
MEMORY = "6g"
START_TIMEOUT_SECONDS = 60
#: How long one Docker command may take. Docker Desktop can hang while it publishes ports.
DOCKER_TIMEOUT_SECONDS = 60
BUILD_TIMEOUT_SECONDS = 900


class EmulatorError(RuntimeError):
    """The emulator could not be built, started or reached."""


def _docker(
    *args: str, check: bool = True, timeout: float = DOCKER_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["docker", *args],
            check=check,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as error:
        raise EmulatorError("Docker is required and was not found") from error
    except subprocess.TimeoutExpired as error:
        raise EmulatorError(
            f"docker {args[0]} did not finish within {timeout:.0f} s. "
            "Restart Docker, then run the tests again"
        ) from error
    except subprocess.CalledProcessError as error:
        raise EmulatorError(
            f"docker {args[0]} failed: {(error.stderr or error.stdout).strip()}"
        ) from error


def image_tag() -> str:
    return f"idp-aws-emulator:{EMULATOR_VERSION}"


def build_image() -> None:
    """Build the pinned image unless this host already has it."""
    if _docker("image", "inspect", image_tag(), check=False).returncode == 0:
        return
    machine = platform.machine().lower()
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    _docker(
        "build",
        "--build-arg",
        f"EMULATOR_VERSION={EMULATOR_VERSION}",
        "--build-arg",
        f"PACKAGE_SHA256={PACKAGE_SHA256[arch]}",
        "-t",
        image_tag(),
        str(Path(__file__).parent),
        timeout=BUILD_TIMEOUT_SECONDS,
    )


@dataclass(frozen=True)
class Emulator:
    """A running emulator."""

    #: Home of the emulator's generated files, and of every client this run starts.
    home: Path

    @property
    def endpoint(self) -> str:
        return f"https://127.0.0.1:{API_PORT}"

    @property
    def files(self) -> Path:
        return self.home / ".aws" / "emulator" / str(API_PORT)

    @property
    def ca_file(self) -> Path:
        return self.files / "ca.pem"

    def client_env(self, proxy: str) -> dict[str, str]:
        """The environment of every process that talks to the emulator.

        It is built from nothing, not copied from the caller's: a profile, a key or a
        region of the developer's own cannot reach a handler. ``proxy`` receives every
        request that is not to this host, and refuses it (``harness/no_aws.py``).
        """
        return {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.home),
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),  # nosec B108
            "LANG": "C.UTF-8",
            "AWS_CONFIG_FILE": str(self.files / "config"),
            "AWS_SHARED_CREDENTIALS_FILE": str(self.files / "emulator_credentials"),
            "AWS_REGION": REGION,
            "AWS_DEFAULT_REGION": REGION,
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_CA_BUNDLE": str(self.ca_file),
            "SSL_CERT_FILE": str(self.ca_file),
            "REQUESTS_CA_BUNDLE": str(self.ca_file),
            "HTTPS_PROXY": proxy,
            "HTTP_PROXY": proxy,
            "https_proxy": proxy,
            "http_proxy": proxy,
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }

    def logs(self, lines: int = 200) -> str:
        done = _docker("logs", "--tail", str(lines), CONTAINER, check=False)
        return done.stdout + done.stderr


def _healthy(emulator: Emulator) -> bool:
    if not emulator.ca_file.is_file():
        return False
    context = ssl.create_default_context(cafile=str(emulator.ca_file))
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )
    try:
        with opener.open(f"{emulator.endpoint}/__admin/health", timeout=2) as reply:
            return reply.status == 200
    except (OSError, urllib.error.URLError):
        return False


def start(home: Path) -> Emulator:
    """Start a fresh emulator, replacing one an earlier run of these tests left."""
    build_image()
    stop()
    shutil.rmtree(home, ignore_errors=True)
    (home / ".aws" / "emulator").mkdir(parents=True)
    emulator = Emulator(home)
    first, last = ENDPOINT_PORTS
    _docker(
        "run",
        "--detach",
        "--name",
        CONTAINER,
        f"--memory={MEMORY}",
        f"--memory-swap={MEMORY}",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--publish",
        f"127.0.0.1:{API_PORT}:{API_PORT}",
        "--publish",
        f"127.0.0.1:{first}-{last}:{first}-{last}",
        "--env",
        f"EMULATOR_LISTENER_PORT_RANGE={first}-{last}",
        # The same path inside and outside, because the generated config file names the
        # certificate by its path.
        "--env",
        f"HOME={home}",
        "--volume",
        f"{home / '.aws' / 'emulator'}:{home / '.aws' / 'emulator'}",
        image_tag(),
        "--telemetry",
        "off",
        "--port",
        str(API_PORT),
    )
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _healthy(emulator):
            return emulator
        time.sleep(0.25)
    log = emulator.logs()
    stop()
    raise EmulatorError(
        f"the emulator did not answer within {START_TIMEOUT_SECONDS} s:\n{log}"
    )


def running(home: Path) -> Emulator | None:
    """The emulator an earlier command left running, if it still answers."""
    emulator = Emulator(home)
    return emulator if _healthy(emulator) else None


def stop() -> None:
    """Remove the tests' container. Never touches a container of another name."""
    _docker("rm", "--force", "--volumes", CONTAINER, check=False)
