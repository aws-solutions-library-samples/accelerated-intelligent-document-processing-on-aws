# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Synthesis module: bootstrap IDP configurations and synthetic, labeled test
sets from a prompt and/or example documents.

Pieces:
  * ``schema_bridge`` - convert IDP config-class schemas <-> the SEED document
    generator's ``schema.json`` format, preserving leaf field names exactly.
  * ``schema_author`` - author a document-class schema from a natural-language
    prompt (optionally adapting a catalog seed schema).
  * ``catalog`` - a unified index of reusable schema/sample assets across the
    generator's built-ins and IDP's ``config_library``.
  * ``engine`` - runtime-agnostic adapter to the SEED generator. Imported
    lazily because it pulls heavy/optional native dependencies.

The ``engine`` submodule is intentionally NOT imported here so that schema
authoring, catalog lookup and the bridge work without the generator installed.
Import it explicitly: ``from idp_common.synthesis import engine``.

Job status for a bootstrap/synthesis run is **not** reported from this package.
It is owned by the ``idp-data-generator`` extension, which writes each job's
status to its own ``BootstrapTrackingTable`` (``bootstrap-processor/index.py``
and ``agent-source/runtime/handler.py``) and serves it back over the extension's
FeatureApi as ``GET /jobs/{jobId}``, which the Web UI polls. The host has no
status channel of its own to post to.
"""

import os
from typing import Optional

from idp_common.regional_models import (
    SONNET_4_6_MODEL_ID,
    regional_default,
    stack_region,
)
from idp_common.synthesis.schema_bridge import (
    config_class_to_generator_schema,
    field_names,
    inline_refs,
    leaf_field_paths,
)

#: The environment variable the data generator's ``GeneratorModelId`` parameter
#: sets. The parameter defaults to empty.
GENERATOR_MODEL_ENV = "GENERATOR_MODEL_ID"


def generator_model_id(
    requested: Optional[str] = None, region: Optional[str] = None
) -> str:
    """The model a generation or schema-authoring job runs on.

    ``requested`` (a job's own ``modelId``) when given, else
    ``GENERATOR_MODEL_ID`` when set, else Claude Sonnet 4.6 through the
    inference profile of ``region``, or of the Region this runs in: a ``us.``
    profile cannot be invoked from an EU Region, so a fixed ``us.`` default would
    fail there.
    """
    return (
        requested
        or os.environ.get(GENERATOR_MODEL_ENV)
        or regional_default(SONNET_4_6_MODEL_ID, region or stack_region())
    )


__all__ = [
    "GENERATOR_MODEL_ENV",
    "generator_model_id",
    "config_class_to_generator_schema",
    "leaf_field_paths",
    "field_names",
    "inline_refs",
]
