# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The section vector index the root template declares matches the code (#2176).

``Dimension`` and ``NonFilterableMetadataKeys`` are fixed when the index is
created, so a drift between the template and ``idp_common.section_vectors`` cannot
be repaired by a stack update: a different dimension makes every PutVectors fail,
and a key missing from the non-filterable list pushes the object key into the
2 KB filterable-metadata budget.
"""

from pathlib import Path

import pytest
import yaml

from idp_common import section_vectors

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


class _Loader(_YamlLoaderBase):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _index() -> dict:
    template = yaml.load((ROOT / "template.yaml").read_text(), Loader=_Loader)
    return template["Resources"]["SectionVectorIndex"]["Properties"]


def test_the_dimension_is_the_code_s():
    assert _index()["Dimension"] == section_vectors.DIMENSION


def test_the_non_filterable_keys_are_the_code_s():
    keys = _index()["MetadataConfiguration"]["NonFilterableMetadataKeys"]
    assert keys == list(section_vectors.NON_FILTERABLE_KEYS)


def test_the_distance_is_cosine_which_the_similarity_assumes():
    # The search tool reports similarity as 1 - distance.
    assert _index()["DistanceMetric"] == "cosine"
