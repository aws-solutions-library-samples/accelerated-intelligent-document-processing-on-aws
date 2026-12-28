# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Regenerate the published JSON Schemas: ``python -m idp_common.workflows.schemas``."""

import json
from pathlib import Path

from idp_common.workflows.models import json_schemas

if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    for name, schema in json_schemas().items():
        path = here / f"{name}.schema.json"
        path.write_text(
            json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(path)
