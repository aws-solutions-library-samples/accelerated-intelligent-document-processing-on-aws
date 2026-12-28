#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The pin that ties a benchmark's Finding to the results it was written against.

Each results file under benchmarks/results/guidance/ carries its Finding as `verdict`
and, beside it, a `finding` pin:

    "finding": {
      "release": "0.6.15.dev1",          the release the Finding was written for
      "measured": "November 2026",       when those results were measured
      "data": "sha256:3f9c0d2a7b41"      the fingerprint of the results it rests on
    }

The fingerprint is a SHA-256 over the measured data a Finding can quote: the `cells`,
the `sample` sizes and the billed `usage` the page prices into costs (canonical JSON,
sorted keys). It is not over the page text, so a new price in pricing.yaml, which
changes the costs a page shows, does not move it; a re-run does.

The renderers print the pin on the Finding itself. When the results have moved since
the pin was written (a re-run collected new data), the label says the Finding has not
been re-confirmed on the new results, so a stale conclusion is visible next to the new
numbers. Nothing fails on it: `guidance_release.py compare` reports which Findings
moved, and `guidance_release.py confirm` re-pins a Finding once someone has re-read it
against the new numbers (or rewritten it).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

#: The results keys a Finding's numbers come from.
FINGERPRINTED_KEYS = ("cells", "sample", "usage")

#: How many hex digits of the SHA-256 a pin keeps: enough to tell results apart.
DIGITS = 12


def fingerprint(results: dict[str, Any]) -> str:
    """`sha256:<hex>` over the measured data of a results file."""
    data = {key: results.get(key) for key in FINGERPRINTED_KEYS}
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:DIGITS]


def pin_for(results: dict[str, Any]) -> dict[str, str]:
    """A pin of the Finding to these results as they are now."""
    return {
        "release": str(results.get("release") or ""),
        "measured": str(results.get("measured") or ""),
        "data": fingerprint(results),
    }


def is_current(results: dict[str, Any]) -> bool:
    """Whether the Finding's pin names the data the results file holds now."""
    pin = results.get("finding") or {}
    return bool(pin) and pin.get("data") == fingerprint(results)


def label(results: dict[str, Any] | None) -> str:
    """The words in brackets after **Finding**, or "" with no results or no pin."""
    if not results:
        return ""
    pin = results.get("finding") or {}
    if not pin:
        return ""
    when = ", ".join(x for x in (pin.get("release"), pin.get("measured")) if x)
    if is_current(results):
        return f"{when}; data `{pin.get('data')}`"
    now = ", ".join(x for x in (results.get("release"), results.get("measured")) if x)
    return f"written for {when}; not yet re-confirmed on the results measured on {now}"


def heading(results: dict[str, Any] | None) -> str:
    """`**Finding:**`, or `**Finding** (<pin>):` when the results carry a pin."""
    text = label(results)
    return f"**Finding** ({text}):" if text else "**Finding:**"
