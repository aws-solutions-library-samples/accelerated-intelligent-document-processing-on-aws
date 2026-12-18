# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Split the comma-separated web crawler URLs into seed URLs (``Custom::GetSeedUrls``).

The knowledge base's web data source takes ``SeedUrls`` as a list of
``{"Url": ...}`` objects; the stack parameter is one comma-separated string.

The physical id is the one CloudFormation sent, else one fixed per stack and
resource: a new id on an Update reads as a replacement, and CloudFormation then
sends a Delete for the old one.
"""

import logging
import os

import cfnresponse

logger = logging.getLogger()
logger.setLevel(getattr(logging, os.environ.get("LOG_LEVEL", "INFO")))


def seed_urls(properties: dict) -> list[dict]:
    """The ``SeedUrls`` for one resource's properties."""
    urls = str(properties.get("WebCrawlerURLs", "")).split(",")
    return [{"Url": url.strip()} for url in urls]


def handler(event, context):
    logger.info("%s %s", event.get("RequestType"), event.get("LogicalResourceId"))
    response_data = {"SeedUrls": seed_urls(event["ResourceProperties"])}
    cfnresponse.send(
        event,
        context,
        cfnresponse.SUCCESS,
        response_data,
        physicalResourceId=cfnresponse.stable_physical_id(event),
    )
