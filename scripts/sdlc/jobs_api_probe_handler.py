# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Handler of the throwaway Lambda that calls the private Jobs API from its VPC.

The Jobs REST API (``EnableJobsApi=true``) is a PRIVATE API Gateway, reachable
only through the stack's execute-api VPC endpoint, so the stack test cannot call
it from the machine it runs on. ``jobs_api_probe.py`` deploys this file as the
whole code of a short-lived Lambda in the stack's private subnets, invokes it
with a list of requests, and deletes it.

The handler is deliberately a relay: it sends each request exactly as given and
returns the status and body. Every assertion is made by the driver, where it can
be unit-tested, so nothing here decides whether the API is correct.

It uses only the standard library, because it is deployed as a single file with
no layer.
"""

import urllib.error
import urllib.request

#: The most of one response body returned to the driver. The bodies the probe
#: expects are a few hundred bytes; the cap only bounds the invoke response.
MAX_BODY_CHARS = 16384

#: Seconds one request may take before it is reported as a transport error.
REQUEST_TIMEOUT_SECONDS = 15


def _send(base_url, request, token, extra_headers):
    url = base_url.rstrip("/") + request["path"]
    body = request.get("body")
    headers = {"Content-Type": "application/json", **(extra_headers or {})}
    if request.get("auth", True) and token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url,
        data=body.encode("utf-8") if body is not None else None,
        method=request["method"],
        headers=headers,
    )
    try:
        # The URL is the stack's own execute-api endpoint, built by the driver.
        timeout = REQUEST_TIMEOUT_SECONDS
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except Exception as e:  # noqa: BLE001 - reported to the driver as a transport error
        return {
            "name": request["name"],
            "status": None,
            "body": "",
            "transport_error": f"{type(e).__name__}: {e}",
        }
    return {
        "name": request["name"],
        "status": status,
        "body": raw.decode("utf-8", "replace")[:MAX_BODY_CHARS],
    }


def handler(event, context):
    """Send every request in ``event["requests"]`` and return what came back."""
    base_url = event["base_url"]
    token = event.get("token")
    extra_headers = event.get("headers") or {}
    responses = [
        _send(base_url, request, token, extra_headers)
        for request in event.get("requests", [])
    ]
    return {"responses": responses}
