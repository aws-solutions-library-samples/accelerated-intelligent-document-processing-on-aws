# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Config migration: ``use_bda`` is ``use_aws_blueprints`` (Blueprint mode).

Blueprint mode hands a document to an AWS managed blueprint service, which since
v0.6.19 is Amazon Bedrock Data Automation or Amazon Textract Insights
(``blueprint_service``). The switch that selected the mode was ``use_bda``, named
after the one service there used to be; it is now ``use_aws_blueprints``. This
hop moves the old key to the new one.

It is a key relocation, not a format change, so it does not bump
``config_format_version`` and runs on every read regardless of the stamp: the
trigger is the old key being present, as for the flat classification keys.
Applied to sparse deltas as well as full configurations, which is what makes a
profile whose saved delta says ``use_bda: true`` keep Blueprint mode once it is
merged over system defaults that say ``use_aws_blueprints: false`` — the rename
has to happen before the merge, not after it.

When both keys are present the new one wins and the old one is dropped, with a
warning when the two disagree, because a configuration that carries both was
edited after the rename.
The value is moved as it is: stored rows hold it stringified (``"true"``), and
every reader of the flag already coerces that.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from idp_common.config.flags import flag_is_true

logger = logging.getLogger(__name__)

OLD_KEY = "use_bda"
NEW_KEY = "use_aws_blueprints"


def has_legacy_key(config: Any) -> bool:
    return isinstance(config, dict) and OLD_KEY in config


def migrate_blueprint_mode(config: Any) -> Any:
    """``config`` with ``use_bda`` moved to ``use_aws_blueprints``; idempotent."""
    if not has_legacy_key(config):
        return config
    out = copy.copy(config)
    old = out.pop(OLD_KEY)
    if NEW_KEY in out:
        if flag_is_true(out[NEW_KEY]) != flag_is_true(old):
            logger.warning(
                "Configuration carries both '%s' (%r) and '%s' (%r); using '%s'.",
                OLD_KEY,
                old,
                NEW_KEY,
                out[NEW_KEY],
                NEW_KEY,
            )
        return out
    out[NEW_KEY] = old
    logger.info("Migrated config key '%s' → '%s'", OLD_KEY, NEW_KEY)
    return out
