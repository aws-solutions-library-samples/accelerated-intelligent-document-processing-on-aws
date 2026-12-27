# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
A Test Studio run follows the revision rule upload and reprocess follow.

``startTestRun`` and the runs the Test Studio resolver starts on a user's behalf
(``generateDraftLabels``, ``reextractTestSetDocument``) apply
``ConfigurationManager.revision_run_refusal`` to the ``configRevision`` a caller who
is not an Admin names: the published revision is open, another revision only of a
profile the caller may write, and another revision of ``default`` or of a
stack-managed profile is Admin-only. The rule itself is the real one; only what it
reads (the published revision and whether the profile is Admin-only to write) is
stubbed.
"""

import importlib.util
import os
import sys
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock

import pytest

from idp_common.config.configuration_manager import (  # type: ignore
    ConfigurationManager,
)

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("TRACKING_TABLE", "tracking")
os.environ.setdefault("CONFIG_TABLE", "config")
os.environ.setdefault("FILE_COPY_QUEUE_URL", "https://sqs.example/queue")

PUBLISHED = 4
#: The profiles only an Admin may write, as ``profile_write_refusal`` decides it.
ADMIN_ONLY_PROFILES = {"default": "default is Admin-only", "lending-managed": "managed"}


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def index(monkeypatch):
    def _init(self, *args, **kwargs):
        self.table = MagicMock()

    def _published(self, profile):
        return PUBLISHED

    def _write_refusal(self, profile, *args, **kwargs) -> Optional[str]:
        return ADMIN_ONLY_PROFILES.get(profile)

    monkeypatch.setattr(ConfigurationManager, "__init__", _init)
    monkeypatch.setattr(ConfigurationManager, "resolve_published_revision", _published)
    monkeypatch.setattr(ConfigurationManager, "profile_write_refusal", _write_refusal)

    module = _load("test_runner_index_revision_rule")
    module.sqs = MagicMock()
    module.dynamodb = MagicMock()
    module._get_test_set = MagicMock(
        return_value={"name": "lending", "fileCount": 3, "latestVersion": 0}
    )
    module._active_config_version = MagicMock(return_value="default")
    module._require_profile = MagicMock()
    module._require_profile_in_scope = MagicMock()
    module._capture_config = MagicMock(return_value={"Config": {"notes": "x"}})
    module._published_revision = MagicMock(return_value=PUBLISHED)
    module._store_test_run_metadata = MagicMock()
    return module


CLAIMS = {"email": "author@example.com", "sub": "sub-1"}


def _event(profile, revision, *, groups=("Author",), route="identity"):
    run_input = {"testSetId": "lending", "configVersion": profile}
    if revision is not None:
        run_input["configRevision"] = revision
    event = {"info": {"fieldName": "startTestRun"}, "arguments": {"input": run_input}}
    claims = {**CLAIMS, "cognito:groups": list(groups)}
    if route == "identity":
        event["identity"] = {"claims": claims}
    elif route == "onBehalfOf":
        # generateDraftLabels and reextractTestSetDocument start a run this way.
        run_input["draftLabeling"] = True
        event["onBehalfOf"] = {"claims": claims, "exemptProfile": profile}
    return event


ROUTES = ["identity", "onBehalfOf"]


@pytest.mark.unit
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("profile", sorted(ADMIN_ONLY_PROFILES))
def test_an_author_is_refused_an_older_revision_of_an_admin_only_profile(
    index, profile, route
):
    with pytest.raises(PermissionError, match="Only an Admin can run a revision"):
        index.handler(_event(profile, PUBLISHED - 1, route=route), None)
    index._capture_config.assert_not_called()
    index._store_test_run_metadata.assert_not_called()
    index.sqs.send_message.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("revision", [PUBLISHED, None])
def test_an_author_may_run_the_published_revision_of_any_profile(
    index, revision, route
):
    index.handler(_event("default", revision, route=route), None)
    index._store_test_run_metadata.assert_called()


@pytest.mark.unit
@pytest.mark.parametrize("route", ROUTES)
def test_an_author_may_run_any_revision_of_a_profile_they_can_write(index, route):
    index.handler(_event("acme-invoices", 1, route=route), None)
    index._store_test_run_metadata.assert_called()
    assert index._capture_config.call_args.args[1:] == ("acme-invoices", 1)


@pytest.mark.unit
@pytest.mark.parametrize("route", ROUTES)
def test_an_admin_may_run_any_revision_of_default(index, route):
    index.handler(_event("default", 1, groups=("Admin",), route=route), None)
    index._store_test_run_metadata.assert_called()


@pytest.mark.unit
def test_a_direct_invocation_is_not_checked(index):
    index.handler(_event("default", 1, route="none"), None)
    index._store_test_run_metadata.assert_called()


@pytest.mark.unit
def test_a_revision_that_is_not_a_number_is_a_bad_request(index):
    with pytest.raises(ValueError, match="whole number"):
        index.handler(_event("default", "latest"), None)
    index._store_test_run_metadata.assert_not_called()
