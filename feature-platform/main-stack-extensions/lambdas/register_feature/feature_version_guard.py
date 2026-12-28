# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Decides whether a feature removal names a release older than the one installed.

The three removal operations of the feature platform host (`unregisterFeature`,
`unregisterFeatureHooks` and `removeFeatureConfigPreset`) are called by an
extension stack's `RegisterFeature` custom resource. Extension releases from this
one on send their own version as `featureVersion` with each call; older releases
send none.

During an extension upgrade, CloudFormation can deliver the previous release's
Delete of its old registration resource AFTER the new release's resource has
registered the new version. That Delete names the old version. When the
`InstalledFeatures` row already records a newer `installedVersion`, the removal is
stale: carrying it out would uninstall the release that was just installed. The
operations then acknowledge it and do nothing.

Anything this module cannot decide falls back to the behaviour the operations had
before the guard existed, which is to carry out the removal:

* no `featureVersion` (an extension release older than the guard): proceed, silently;
* no row, or a row without `installedVersion`: proceed;
* either version not a dotted numeric release (`0.2.17`, `1.0`): proceed, and log
  that the comparison was not possible;
* `featureVersion` equal to or newer than `installedVersion`: proceed.

Each lambda image is built from its own directory, so this file is shipped as
byte-identical copies beside each `index.py` that uses it.
`tests/test_feature_version_guard.py` fails when the copies differ.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional, Tuple

_RELEASE = re.compile(r"\d+(?:\.\d+)*")


def parse_release(value: Any) -> Optional[Tuple[int, ...]]:
    """`"0.2.16"` as `(0, 2, 16)`, or None when it is not a dotted numeric release.

    Trailing zero components are dropped, so `1.0` and `1.0.0` compare equal.
    """
    if not isinstance(value, str) or not _RELEASE.fullmatch(value.strip()):
        return None
    parts = [int(p) for p in value.strip().split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def requested_version(arguments: Any) -> Optional[Any]:
    """The `featureVersion` a removal call carries, or None when it names none."""
    if not isinstance(arguments, dict):
        return None
    value = arguments.get("featureVersion")
    if value is None or value == "":
        return None
    return value


def is_stale_removal(
    operation: str,
    feature_id: str,
    requested: Any,
    installed: Any,
    log: logging.Logger,
) -> bool:
    """True when `requested` is older than `installed`, so the removal is ignored.

    `requested` is the call's `featureVersion` (None when it sent none) and
    `installed` is the row's `installedVersion` (None when there is no row). Logs
    one line when the removal is ignored, and one when the versions could not be
    compared.
    """
    if requested is None or installed is None:
        return False
    old, new = parse_release(requested), parse_release(installed)
    if old is None or new is None:
        log.warning(
            "%s(%s): cannot compare featureVersion %r with the registered "
            "installedVersion %r as dotted numeric releases; carrying out the removal",
            operation,
            feature_id,
            requested,
            installed,
        )
        return False
    if old < new:
        log.warning(
            "%s(%s): ignored, because it names version %s and version %s is "
            "registered; it is a stale removal from the release that was replaced",
            operation,
            feature_id,
            requested,
            installed,
        )
        return True
    return False


def installed_version(table: Any, feature_id: str, log: logging.Logger) -> Any:
    """The registered `installedVersion` of `feature_id`, or None.

    None when there is no row, the row has no `installedVersion`, or the row could
    not be read; an unreadable row is logged, and the caller carries out the
    removal as it would without the guard.
    """
    try:
        item = table.get_item(Key={"featureId": feature_id}, ConsistentRead=True).get(
            "Item"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Could not read the InstalledFeatures row of %s (%s); carrying out the "
            "removal without the version check",
            feature_id,
            type(exc).__name__,
        )
        return None
    return (item or {}).get("installedVersion")
