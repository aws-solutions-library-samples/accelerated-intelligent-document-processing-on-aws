# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Who the configuration profile list (``getConfigVersions``) answers.

Admin, Author, Viewer, Reviewer and Annotator are answered, each with the profiles
their ``allowedConfigVersions`` admits (all of them when the scope is unset); a
caller in no group, or only in a group this stack does not create, is refused with an
``Unauthorized`` error before the list is read (and the dispatcher's group floor
refuses that caller before the resolver is invoked). Reviewer and Annotator are answered
because the pages they work on pick a profile from this list (Skip All Reviews by
profile, a document's page, the test-set item editor).
"""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_index_versions_roles", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_index_versions_roles"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()

PROFILES = [{"versionName": name} for name in ("default", "lending", "claims")]


def _event(groups):
    return {
        "info": {"fieldName": "getConfigVersions"},
        "arguments": {},
        "identity": {"claims": {"cognito:groups": groups, "email": "u@example.com"}},
    }


@pytest.fixture
def manager(monkeypatch):
    fake = MagicMock()
    fake.list_config_versions.return_value = [dict(p) for p in PROFILES]
    monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: fake)
    return fake


@pytest.fixture
def scope(monkeypatch):
    """The caller's allowedConfigVersions, as the UsersTable lookup returns it."""

    def _set(allowed):
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda *a, **k: allowed
        )

    return _set


def _names(result):
    assert result["success"] is True, result
    return [v["versionName"] for v in result["versions"]]


@pytest.mark.unit
@pytest.mark.parametrize(
    "group", ["Admin", "Author", "Viewer", "Reviewer", "Annotator"]
)
def test_every_group_is_answered(group, manager, scope):
    scope(None)
    assert _names(index.handler(_event([group]), None)) == [
        "default",
        "lending",
        "claims",
    ]


@pytest.mark.unit
@pytest.mark.parametrize("group", ["Reviewer", "Annotator"])
def test_a_scoped_reviewer_or_annotator_sees_only_their_profiles(group, manager, scope):
    scope(["lending"])
    assert _names(index.handler(_event([group]), None)) == ["lending"]


@pytest.mark.unit
@pytest.mark.parametrize("groups", [[], ["SomeOtherGroup"]])
def test_a_caller_in_no_group_is_refused_before_the_list_is_read(
    groups, manager, scope
):
    scope(None)
    with pytest.raises(Exception, match="Unauthorized"):
        index.handler(_event(groups), None)
    manager.list_config_versions.assert_not_called()


def _activate(name, groups=("Admin",)):
    return {
        "info": {"fieldName": "setActiveVersion"},
        "arguments": {"versionName": name},
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "u@example.com"}
        },
    }


@pytest.mark.unit
@pytest.mark.parametrize("groups", [["Admin"], ["Author"]])
@pytest.mark.parametrize("name", ["__active", "a b", "", ".."])
def test_activating_a_name_no_profile_can_have_is_refused(name, groups, manager, scope):
    scope(None)
    manager.get_configuration.return_value = {"notes": "a row exists"}
    result = index.handler(_activate(name, groups), None)
    assert result["success"] is False
    assert result["error"]["type"] == "ValidationError"
    manager.activate_version.assert_not_called()


@pytest.mark.unit
def test_activating_an_ordinary_profile_still_works(manager, scope):
    scope(None)
    manager.get_configuration.return_value = MagicMock(
        model_dump=lambda **_: {"use_aws_blueprints": False}
    )
    result = index.handler(_activate("lending"), None)
    assert result["success"] is True, result
    manager.activate_version.assert_called_once_with("lending")
