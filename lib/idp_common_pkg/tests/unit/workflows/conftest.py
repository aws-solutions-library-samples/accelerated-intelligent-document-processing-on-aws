# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared fixtures: the DMN engine's own test models and its recorded answers.

The DMN models and the engine responses live with the Java engine
(``nested/workflows/src/dmn_engine/src/test/resources``), where ``GoldenResponsesTest``
fails if the engine's real answer to a recorded request drifts. Reading them here means the
Python semantics are tested against what the engine actually returns.
"""

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
ENGINE_RESOURCES = REPO / "nested/workflows/src/dmn_engine/src/test/resources"


def model(name: str) -> str:
    return (ENGINE_RESOURCES / name).read_text(encoding="utf-8")


def golden(name: str) -> dict:
    from idp_common.decision_tables.kie import loads_exact

    return loads_exact(
        (ENGINE_RESOURCES / "golden" / f"{name}.json").read_text(encoding="utf-8")
    )


class RecordedEngine:
    """An invoker that answers with a recorded engine response and keeps the request."""

    def __init__(self, response: dict) -> None:
        self.response = response
        self.requests: list[dict] = []

    def __call__(self, request: dict) -> dict:
        self.requests.append(request)
        return self.response


@pytest.fixture
def payable_model() -> str:
    return model("payable.dmn")
