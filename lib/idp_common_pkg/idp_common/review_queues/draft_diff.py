# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The leaf values of a section result, and the fields a draft changed.

A light module: the standard library at import, and :mod:`idp_common.field_diff`
(which loads ``idp_common.evaluation``) when ``changed_fields`` is first called, so
a step that compares a reviewer's draft with a section result can use it without
the review-queue service.

A path is written in the grammar of :mod:`idp_common.field_paths`
(``Vendor.Name``, ``Lines[2].Amount``, ``Lines[3]`` for a whole row), so a path
this module returns can be read with ``extract_path`` and written with
``set_path``.
"""

from __future__ import annotations

from typing import Any

__all__ = ["changed_fields", "leaf_values"]


def leaf_values(value: Any, prefix: str = "") -> dict[str, Any]:
    """Every leaf of ``value`` by its path. An empty dict or list has no leaves."""
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for k, v in value.items():
            out.update(leaf_values(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out.update(leaf_values(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = value
    return out


def changed_fields(base: Any, new: Any) -> list[str]:
    """The paths under ``inference_result`` whose value differs (D71), sorted.

    The diff is :func:`idp_common.field_diff.diff_field_values`, the one every edit
    history uses, so list rows are matched by content: a row the reviewer removed
    or added is one path naming the row (``Lines[1]``), and only the values of a
    row paired with a differing row are named one by one. Compared by position,
    removing one row named every value of every later row.
    """
    # Imported here so that importing this module stays as light as it was.
    from idp_common.field_diff import diff_field_values

    return sorted(diff_field_values(_inference(base), _inference(new)))


def _inference(result: Any) -> Any:
    return result.get("inference_result", {}) if isinstance(result, dict) else {}
