# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Compatibility alias: ``idp_common.bda`` is now ``idp_common.blueprints``.

Blueprint mode runs on Amazon Bedrock Data Automation or Amazon Textract
Insights, so the package that serves both is ``idp_common.blueprints``, and
Bedrock Data Automation used as an OCR backend is ``idp_common.ocr.bda_ocr``.
Every module this package used to hold is still importable under its old name,
and is the **same module object** as its new home (registered in
``sys.modules`` on first import), so ``mock.patch("idp_common.bda.<module>.<name>")``
patches the code that runs. Importing through this package emits a
``DeprecationWarning`` naming the new module.

Submodules are resolved lazily, so importing ``idp_common.bda.bda_ocr`` does not
import the blueprint sync and its dependencies.
"""

import importlib
import importlib.abc
import importlib.machinery
import sys
import warnings
from typing import Any

#: Old submodule name -> the module that now holds it.
MOVED_MODULES = {
    "bda_blueprint_service": "idp_common.blueprints.service",
    "bda_blueprint_creator": "idp_common.blueprints.bda_backend",
    "bda_service": "idp_common.blueprints.runtime",
    "bda_invocation": "idp_common.blueprints.results",
    "blueprint_class": "idp_common.blueprints.blueprint_class",
    "blueprint_optimizer": "idp_common.blueprints.optimizer",
    "schema_converter": "idp_common.blueprints.schema_converter",
    "textract_insights": "idp_common.blueprints.textract_insights",
    "bda_ocr": "idp_common.ocr.bda_ocr",
}

#: Names this package exported itself -> the module that now holds them. The two
#: classes are also importable there under these names, as aliases of
#: ``BlueprintJobResults`` and ``BlueprintRuntime``.
MOVED_NAMES = {
    "BdaInvocation": "idp_common.blueprints.results",
    "BdaService": "idp_common.blueprints.runtime",
    "bda_standard_output_to_textract_blocks": "idp_common.ocr.bda_ocr",
    "build_ocr_project_standard_output_config": "idp_common.ocr.bda_ocr",
    "extract_markdown": "idp_common.ocr.bda_ocr",
}

__all__ = [
    "BdaInvocation",
    "BdaService",
    "bda_standard_output_to_textract_blocks",
    "build_ocr_project_standard_output_config",
    "extract_markdown",
]


def _warn(old: str, new: str) -> None:
    warnings.warn(
        f"{old} is deprecated; import {new} instead.", DeprecationWarning, stacklevel=3
    )


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, target: str):
        self._target = target

    def create_module(self, spec):
        return importlib.import_module(self._target)

    def exec_module(self, module) -> None:
        # The target module is already executed; registering it under the old
        # name is all that is needed.
        return None


class _AliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        prefix = f"{__name__}."
        if not fullname.startswith(prefix):
            return None
        new = MOVED_MODULES.get(fullname[len(prefix) :])
        if new is None:
            return None
        _warn(fullname, new)
        return importlib.machinery.ModuleSpec(fullname, _AliasLoader(new))


if not any(isinstance(f, _AliasFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _AliasFinder())


def __getattr__(name: str) -> Any:
    if name in MOVED_MODULES:
        return importlib.import_module(f"{__name__}.{name}")
    if name in MOVED_NAMES:
        _warn(f"{__name__}.{name}", f"{MOVED_NAMES[name]}.{name}")
        return getattr(importlib.import_module(MOVED_NAMES[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
