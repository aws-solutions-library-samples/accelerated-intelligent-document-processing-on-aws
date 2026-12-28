# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""CognitoUserPoolEmailDomainVerifyFunction: the Cognito pre-sign-up trigger that allows only the configured email domains.

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import json
import logging
import os

from log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def lambda_handler(event, context):
    # The sign-up's attributes are the user's own data: redacted with the
    # usual secrets, so the log keeps only the trigger's shape.
    logger.info(
        json.dumps(
            sanitize_event_for_logging(
                event,
                extra_deny_keys=("userattributes", "validationdata", "clientmetadata"),
            )
        )
    )
    allowed_domains = [
        domain.strip()
        for domain in os.environ.get("ALLOWED_SIGNUP_EMAIL_DOMAINS", "").split(",")
    ]
    user_attributes = event.get("request", {}).get("userAttributes", {})
    email = user_attributes.get("email")
    if not email or "@" not in email:
        raise ValueError("Username does not exist or invalid email address")
    email_domain = email.split("@")[1]
    if not email_domain or not allowed_domains:
        raise ValueError("Server error - invalid configuration")
    if email_domain not in allowed_domains:
        raise ValueError("Invalid email address domain")
    return event
