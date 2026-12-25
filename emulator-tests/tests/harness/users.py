# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Signs users in, and calls the REST API the way the web UI does."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .emulator import API_PORT
from .scenario import Deployment
from .stack import ADMIN_EMAIL
from .templates import REPO

sys.path.insert(0, str(REPO / "scripts" / "sdlc"))
import cognito_srp  # noqa: E402

#: For the emulator's user pool only, which is gone when the emulator stops.
TEMPORARY_PASSWORD = "Temporary-Example-1"  # nosec B105
PASSWORD = "Permanent-Example-1"  # nosec B105


def web_ui_settings(deployment: Deployment) -> dict[str, str]:
    """The settings the stack publishes for the web UI, by ``VITE_`` name."""
    lines = deployment.outputs["WebUITestEnvFile"].splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def first_login(deployment: Deployment) -> str:
    """Sign the admin in with a temporary password and set a permanent one.

    Returns the ID token. The emulator sends no email, so the temporary password is set
    through the Cognito admin API; the user stays in the state the invitation leaves.
    """
    settings = web_ui_settings(deployment)
    pool = settings["VITE_USER_POOL_ID"]
    client = settings["VITE_USER_POOL_CLIENT_ID"]
    cognito = deployment.client("cognito-idp")
    cognito.admin_set_user_password(
        UserPoolId=pool,
        Username=ADMIN_EMAIL,
        Password=TEMPORARY_PASSWORD,
        Permanent=False,
    )
    challenge = _answer_password_challenge(cognito, pool, client, TEMPORARY_PASSWORD)
    assert challenge.get("ChallengeName") == "NEW_PASSWORD_REQUIRED", challenge
    cognito.respond_to_auth_challenge(
        ClientId=client,
        ChallengeName="NEW_PASSWORD_REQUIRED",
        Session=challenge["Session"],
        ChallengeResponses={"USERNAME": ADMIN_EMAIL, "NEW_PASSWORD": PASSWORD},
    )
    return sign_in(deployment)


def sign_in(deployment: Deployment) -> str:
    """The admin's ID token, with the permanent password."""
    settings = web_ui_settings(deployment)
    tokens, _ = cognito_srp.srp_sign_in(
        deployment.client("cognito-idp"),
        settings["VITE_USER_POOL_ID"],
        settings["VITE_USER_POOL_CLIENT_ID"],
        ADMIN_EMAIL,
        PASSWORD,
    )
    return tokens["IdToken"]


def _answer_password_challenge(
    cognito: Any, pool: str, client: str, password: str
) -> dict[str, Any]:
    small_a = cognito_srp.new_small_a()
    started = cognito.initiate_auth(
        ClientId=client,
        AuthFlow="USER_SRP_AUTH",
        AuthParameters={
            "USERNAME": ADMIN_EMAIL,
            "SRP_A": format(cognito_srp.large_a(small_a), "x"),
        },
    )
    return cognito.respond_to_auth_challenge(
        ClientId=client,
        ChallengeName=started["ChallengeName"],
        ChallengeResponses=cognito_srp.password_claim(
            pool, password, started["ChallengeParameters"], small_a
        ),
    )


@dataclass
class ApiReply:
    status: int
    body: Any


def call_api(
    deployment: Deployment, operation: str, token: str | None = None, **arguments: Any
) -> ApiReply:
    """POST one operation, as ``src/ui/src/api/rest-client.ts`` does."""
    address = urlsplit(web_ui_settings(deployment)["VITE_API_BASE_URL"])
    headers = {"Content-Type": "application/json", "Host": address.netloc}
    if token:
        headers["Authorization"] = token
    request = urllib.request.Request(
        # The emulator serves every API on its own port and tells them apart by host.
        f"https://127.0.0.1:{API_PORT}{address.path}/op/{operation}",
        data=json.dumps({"arguments": arguments}).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:  # nosec B310
            return ApiReply(reply.status, json.loads(reply.read()))
    except urllib.error.HTTPError as error:
        return ApiReply(error.code, error.read().decode())
