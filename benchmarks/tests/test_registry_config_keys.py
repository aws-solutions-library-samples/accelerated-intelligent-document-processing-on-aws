# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every configuration key a benchmark registry sets must be a real setting.

Both registries write dotted keys into a configuration without checking them:
``run_guidance_ablation.set_path`` and ``make_configs.set_path`` create any
intermediate mapping they need, and the configuration models load with
``extra="ignore"``, so a misspelled or renamed setting is dropped without a word.
The run then measures the default under the setting's name, and the published
page presents that number as measuring the setting.

The authority here is the configuration model itself: a key resolves when every
segment of it is a field of ``IDPConfig().model_dump()``.
"""

from __future__ import annotations

import os
from typing import Any, Iterator

import pytest

yaml = pytest.importorskip("yaml")

BENCH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ABLATIONS = os.path.join(BENCH, "matrices", "guidance_ablations.yaml")
CFG_MATRIX = os.path.join(BENCH, "matrices", "config_matrix.yaml")


@pytest.fixture(scope="module")
def defaults() -> dict[str, Any]:
    from idp_common.config.models import IDPConfig

    return IDPConfig().model_dump()


def _resolves(config: dict[str, Any], dotted: str) -> bool:
    node: Any = config
    for key in dotted.split("."):
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def _keys(spec: Any) -> Iterator[str]:
    """The dotted keys of a `set`, which is one mapping or a list of them."""
    if isinstance(spec, dict):
        yield from spec
    elif isinstance(spec, list):
        for item in spec:
            yield from _keys(item)


def _ablation_keys() -> Iterator[tuple[str, str]]:
    with open(ABLATIONS) as fh:
        registry = yaml.safe_load(fh)
    for name, baseline in (registry.get("baselines") or {}).items():
        for key in _keys(baseline.get("set")):
            yield f"baseline {name}", key
    for ablation in registry.get("ablations") or []:
        for key in _keys(ablation.get("set")):
            yield ablation["id"], key


def _axis_keys() -> Iterator[tuple[str, str]]:
    with open(CFG_MATRIX) as fh:
        matrix = yaml.safe_load(fh)
    for axis, choices in matrix["axes"].items():
        for choice, knobs in choices.items():
            for key in knobs or {}:
                # `classes.<extension>` is written onto every class schema by
                # make_configs.set_path, so it is a class annotation, not a path
                # into the configuration.
                if key.startswith("classes.") and key.count(".") == 1:
                    continue
                yield f"axis {axis}={choice}", key


@pytest.mark.unit
def test_the_registries_are_read():
    assert any(True for _ in _ablation_keys())
    assert any(True for _ in _axis_keys())


@pytest.mark.unit
def test_every_ablation_key_is_a_setting(defaults):
    bad = sorted(
        {(who, key) for who, key in _ablation_keys() if not _resolves(defaults, key)}
    )
    assert not bad, (
        f"guidance_ablations.yaml sets keys the configuration does not have: {bad}"
    )


@pytest.mark.unit
def test_every_axis_key_is_a_setting(defaults):
    bad = sorted(
        {(who, key) for who, key in _axis_keys() if not _resolves(defaults, key)}
    )
    assert not bad, (
        f"config_matrix.yaml axes set keys the configuration does not have: {bad}"
    )


@pytest.mark.unit
def test_an_unknown_key_does_not_resolve(defaults):
    """Guard the guard: a key one segment off is reported."""
    assert _resolves(defaults, "extraction.structured_output.enabled")
    assert not _resolves(defaults, "extraction.schema_enforcement.mode")
