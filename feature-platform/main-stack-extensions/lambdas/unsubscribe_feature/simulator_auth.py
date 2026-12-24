# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""SigV4 signing for a marketplace simulator's IAM-authorized control endpoint.

A marketplace simulator may serve its control routes (``/admin/*`` and
``/buyer/*``) only through a separate **control endpoint**: a Lambda function URL
with ``AuthType: AWS_IAM``. Its public endpoint (the host's
``FeaturePlatformSimulatorEndpoint``) then refuses those routes with HTTP 403 and
``{"__type": "ControlPlaneNotServedHere"}``. A request to the control endpoint
must carry a SigV4 signature for service ``lambda`` in the Region the URL names,
from a principal allowed ``lambda:InvokeFunctionUrl`` on the function; Lambda
checks both before the simulator sees the request.

The control endpoint cannot be discovered from the public one, so it is passed
in: ``IDP_SIMULATOR_CONTROL_ENDPOINT`` in the environment of ``idp-feature-cli``,
or the host's ``FeaturePlatformSimulatorControlEndpoint`` stack parameter (also
published as ``/idp/<host>/FeaturePlatformSimulatorControlEndpoint`` from host
contract revision 5).

Only an ``https`` Lambda function URL is ever signed, so credentials are never
used to sign a request to any other host or over plain HTTP. Nothing here logs a
request's headers, its signature or the credentials, and :func:`sign` drops the
DEBUG records of botocore's own ``botocore.auth`` logger while it signs, because
at DEBUG that logger writes the canonical request, session token included. It
filters rather than changing the logger's level, so the level stays what the
caller's ``LOG_LEVEL`` made it.

This module is the canonical copy. The host's ``unsubscribe_feature`` function,
whose image does not install ``idp_feature_sdk``, imports a byte-identical copy
committed beside its code; ``scripts/tests/test_simulator_auth_vendored.py`` fails
if the two differ. Keep it to the standard library plus ``boto3``/``botocore``,
imported lazily, and free of package-relative imports.
"""

from __future__ import annotations

import logging
import os
import re
import urllib.request
from typing import Any, Optional
from urllib.parse import urlparse

#: Environment variable naming the simulator's control endpoint.
CONTROL_ENDPOINT_ENV = "IDP_SIMULATOR_CONTROL_ENDPOINT"

#: The host stack parameter, and the host contract name under ``/idp/<host>/``,
#: carrying the same value.
CONTROL_ENDPOINT_HOST_KEY = "FeaturePlatformSimulatorControlEndpoint"

#: ``__type`` of the public endpoint's refusal of a control route.
CONTROL_REFUSAL_TYPE = "ControlPlaneNotServedHere"

#: The SigV4 signing name of a Lambda function URL.
SIGV4_SERVICE = "lambda"

#: ``<url-id>.lambda-url.<region>.on.aws``, the function URL host in the ``aws`` and
#: ``aws-us-gov`` partitions. A partition whose function URLs use another domain is
#: not recognised, so a request there is never signed.
_FUNCTION_URL_HOST = re.compile(r"^[a-z0-9]+\.lambda-url\.([a-z0-9-]+)\.on\.aws$")


class _DropDebug(logging.Filter):
    """Drops records below INFO: botocore's signing detail at DEBUG."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.INFO


class SimulatorAuthError(RuntimeError):
    """The control-endpoint request could not be signed (no or unusable credentials)."""


def function_url_region(url: str) -> Optional[str]:
    """The Region of an ``https`` Lambda function URL, else None."""
    try:
        parsed = urlparse(url or "")
        hostname = parsed.hostname or ""
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    match = _FUNCTION_URL_HOST.match(hostname)
    return match.group(1) if match else None


def control_endpoint_from_env() -> Optional[str]:
    """``IDP_SIMULATOR_CONTROL_ENDPOINT`` without a trailing slash, or None."""
    value = (os.environ.get(CONTROL_ENDPOINT_ENV) or "").strip()
    return value.rstrip("/") or None


def sign(req: urllib.request.Request, region: str, session: Any = None) -> None:
    """Add a SigV4 ``Authorization`` header (and its date and token headers) to ``req``.

    Signs the method, URL, ``Content-Type`` and body for service ``lambda`` in
    ``region``, with the credentials of ``session`` (default: a new
    ``boto3.Session()``, which reads the usual environment, profile and role
    chain). Raises :class:`SimulatorAuthError` when no credentials are available;
    the message names no credential. Refuses a URL that is not an ``https``
    Lambda function URL, so a caller cannot sign a request to another host.
    """
    if function_url_region(req.full_url) is None:
        raise SimulatorAuthError(
            "Refusing to sign a request that is not to an https Lambda function URL."
        )
    import boto3
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.exceptions import BotoCoreError

    try:
        session = session or boto3.Session()
        creds = session.get_credentials()
        frozen = creds.get_frozen_credentials() if creds is not None else None
    except BotoCoreError as exc:
        raise SimulatorAuthError(
            f"Could not load AWS credentials to sign the simulator control "
            f"request ({type(exc).__name__})."
        ) from None
    if frozen is None or not frozen.access_key:
        raise SimulatorAuthError(
            "No AWS credentials to sign the simulator control request with."
        )
    aws_req = AWSRequest(
        method=req.get_method(),
        url=req.full_url,
        data=req.data or b"",
        headers=dict(req.header_items()),
    )
    auth_logger = logging.getLogger("botocore.auth")
    drop_debug = _DropDebug()
    auth_logger.addFilter(drop_debug)
    try:
        SigV4Auth(frozen, SIGV4_SERVICE, region).add_auth(aws_req)
    finally:
        auth_logger.removeFilter(drop_debug)
    for key, value in aws_req.headers.items():
        req.add_header(key, value)
