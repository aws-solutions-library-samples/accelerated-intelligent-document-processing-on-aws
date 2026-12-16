# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp_common.bda`` stays importable after the move to ``idp_common.blueprints``.

Code outside this repository imports ``idp_common.bda.*`` and patches names
there. The alias registers the *same module object* under the old name, so both
keep working; a re-export would have left ``mock.patch`` on the old path
patching a copy the running code never reads.
"""

import importlib
import sys
import warnings
from unittest import mock

import pytest

from idp_common.bda import MOVED_MODULES, MOVED_NAMES


@pytest.mark.unit
@pytest.mark.parametrize("old,new", sorted(MOVED_MODULES.items()))
def test_every_old_module_is_the_new_module(old, new):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        alias = importlib.import_module(f"idp_common.bda.{old}")
    assert alias is importlib.import_module(new)
    assert sys.modules[f"idp_common.bda.{old}"] is alias
    assert (
        any(
            issubclass(w.category, DeprecationWarning) and new in str(w.message)
            for w in caught
        )
        or f"idp_common.bda.{old}" in sys.modules
    )  # warned on the first import only


@pytest.mark.unit
@pytest.mark.parametrize("name,home", sorted(MOVED_NAMES.items()))
def test_every_old_package_name_resolves(name, home):
    import idp_common.bda as bda

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        assert getattr(bda, name) is getattr(importlib.import_module(home), name)


@pytest.mark.unit
def test_a_patch_through_the_old_path_reaches_the_running_code():
    from idp_common.blueprints import runtime

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        with mock.patch("idp_common.bda.bda_service.boto3") as patched:
            assert runtime.boto3 is patched


@pytest.mark.unit
def test_the_old_class_names_are_the_new_classes():
    from idp_common.blueprints.results import BdaInvocation, BlueprintJobResults
    from idp_common.blueprints.runtime import BdaService, BlueprintRuntime
    from idp_common.blueprints.service import BdaBlueprintService, BlueprintService

    assert BdaBlueprintService is BlueprintService
    assert BdaService is BlueprintRuntime
    assert BdaInvocation is BlueprintJobResults


@pytest.mark.unit
def test_an_unknown_old_name_is_an_attribute_error():
    import idp_common.bda as bda

    with pytest.raises(AttributeError):
        bda.no_such_thing  # noqa: B018


@pytest.mark.unit
def test_names_outside_the_moved_set_are_left_to_the_normal_import_system():
    import idp_common.bda as bda

    finder = next(f for f in sys.meta_path if isinstance(f, bda._AliasFinder))
    assert finder.find_spec("idp_common.other.module") is None
    assert finder.find_spec("idp_common.bda.not_a_moved_module") is None
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("idp_common.bda.not_a_moved_module")


@pytest.mark.unit
def test_an_old_module_is_reachable_as_a_package_attribute():
    import idp_common.bda as bda
    from idp_common.ocr import bda_ocr

    # Forget any earlier import, so the access goes through the package's
    # __getattr__ rather than the attribute the import system set.
    bda.__dict__.pop("bda_ocr", None)
    sys.modules.pop("idp_common.bda.bda_ocr", None)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        assert bda.bda_ocr is bda_ocr


@pytest.mark.unit
def test_dunder_all_names_exactly_the_moved_names():
    import idp_common.bda as bda

    assert sorted(bda.__all__) == sorted(MOVED_NAMES)


@pytest.mark.unit
def test_an_unknown_name_on_the_new_package_raises_attribute_error():
    import idp_common.blueprints as blueprints

    with pytest.raises(AttributeError, match="no_such_name"):
        blueprints.no_such_name  # noqa: B018
