# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The document-sections crawler must merge columns, never replace them.

``DocumentSectionsCrawler`` crawls the same ``document_sections_*`` tables the
reporting writer creates, on a schedule. The writer fills each column's
``Comment`` from configuration and never rewrites one
(``idp_common/reporting/schema_columns.py``). That holds only while the crawler
merges new columns into a table: a crawler that replaced the column list would
wipe the comments on every crawl, and the writer would refill them, archiving a
table version each time, with no test or gate noticing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]


class _CfnLoader(_YamlLoaderBase):
    """CloudFormation short-form tags are not valid YAML tags; keep the value."""


def _passthrough(loader, _tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CfnLoader.add_multi_constructor("!", _passthrough)


def _crawler_properties() -> dict:
    template = yaml.load(
        (REPO_ROOT / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnLoader
    )
    crawler = template["Resources"]["DocumentSectionsCrawler"]
    assert crawler["Type"] == "AWS::Glue::Crawler"
    return crawler["Properties"]


@pytest.mark.unit
def test_the_crawler_merges_new_columns_into_existing_tables():
    configuration = json.loads(_crawler_properties()["Configuration"])
    assert configuration["CrawlerOutput"]["Tables"]["AddOrUpdateBehavior"] == (
        "MergeNewColumns"
    ), (
        "DocumentSectionsCrawler must keep Tables.AddOrUpdateBehavior at "
        "MergeNewColumns: any other value replaces the column list on each crawl, "
        "wiping the column comments the reporting writer fills from configuration."
    )


@pytest.mark.unit
def test_the_crawler_only_updates_the_tables_it_crawls():
    policy = _crawler_properties()["SchemaChangePolicy"]
    assert policy["DeleteBehavior"] == "LOG"
