# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Blueprint mode: document processing by an AWS managed blueprint service.

A configuration profile with ``use_aws_blueprints: true`` hands OCR, splitting,
classification and extraction to Amazon Bedrock Data Automation or Amazon
Textract Insights (``blueprint_service``), each running a project of blueprints
built from the profile's document classes. See ``README.md`` in this package.

Names are loaded on first use, so importing one submodule does not import the
others' dependencies.
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from idp_common.blueprints.backend import BlueprintBackend as BlueprintBackend
    from idp_common.blueprints.results import BlueprintJobResults as BlueprintJobResults
    from idp_common.blueprints.runtime import BlueprintRuntime as BlueprintRuntime
    from idp_common.blueprints.service import BlueprintService as BlueprintService

_EXPORTS = {
    "BlueprintBackend": "idp_common.blueprints.backend",
    "BlueprintJobResults": "idp_common.blueprints.results",
    "BlueprintRuntime": "idp_common.blueprints.runtime",
    "BlueprintService": "idp_common.blueprints.service",
}

__all__ = [
    "BlueprintBackend",
    "BlueprintJobResults",
    "BlueprintRuntime",
    "BlueprintService",
]


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        return getattr(importlib.import_module(_EXPORTS[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
