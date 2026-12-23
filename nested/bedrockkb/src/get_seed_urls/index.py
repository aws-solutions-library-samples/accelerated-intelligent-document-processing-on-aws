# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Split the comma-separated web crawler URLs into seed URLs (``Custom::GetSeedUrls``).

The knowledge base's web data source takes ``SeedUrls`` as a list of
``{"Url": ...}`` objects; the stack parameter is one comma-separated string.

Answered through the custom-resource contract (``idp_common.cfn.custom_resource``):
the physical id is the one CloudFormation sent, else one fixed per stack and resource,
and a Delete removes nothing in any row, because nothing is created.
"""

import logging
import os

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(getattr(logging, os.environ.get("LOG_LEVEL", "INFO")))


def seed_urls(properties: dict) -> list[dict]:
    """The ``SeedUrls`` for one resource's properties."""
    urls = str(properties.get("WebCrawlerURLs", "")).split(",")
    return [{"Url": url.strip()} for url in urls]


def compute(request):
    """Create and Update: the same pure computation."""
    return custom_resource.Created(data={"SeedUrls": seed_urls(request.properties)})


def handler(event, context):
    logger.info("%s %s", event.get("RequestType"), event.get("LogicalResourceId"))
    return custom_resource.run(event, context, create=compute, remove_created=None)
