# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`idp-feature-cli`'s image build flags are `idp-cli publish`'s.

`idp_feature_sdk/cli.py` declares the mirror flags itself, so that its commands that
build no image load without `idp_sdk`, and hands them to the same image build
`idp-cli publish` runs. A flag added to one list and not the other would be refused,
or silently ignored, by one of the two publishers, so this holds them equal. It
lives here rather than in either package's suite because it reads both, and only
the gate tests may read `idp_sdk._core`.
"""

from __future__ import annotations

from idp_feature_sdk import cli as feature_cli
from idp_sdk._core import publish as idp_publish


def test_the_feature_cli_mirror_flags_are_idp_cli_publishs():
    assert feature_cli.IMAGE_MIRROR_FLAGS == idp_publish.MIRROR_FLAGS


def test_the_same_settings_are_repeatable_in_both():
    assert set(feature_cli.REPEATABLE_IMAGE_SETTINGS) == set(
        idp_publish.REPEATABLE_MIRROR_SETTINGS
    )
