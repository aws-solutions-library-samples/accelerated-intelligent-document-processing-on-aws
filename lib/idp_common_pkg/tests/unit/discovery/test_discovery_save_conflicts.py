# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Discovery saves that lose to a concurrent save of the same profile.

Several discovery jobs routinely merge into one profile at once, and each save is
conditional on the profile it read (``ConfigurationConflictError`` when another
save landed first). A job that loses re-reads the profile, merges again and saves,
after a jittered exponential backoff so jobs that collided do not collide again;
after ``DISCOVERY_SAVE_ATTEMPTS`` it fails with the conflict. The sleep is patched
so these run fast, and recorded so the backoff is asserted rather than assumed.
"""

from unittest.mock import MagicMock, patch

import pytest

from idp_common.config import configuration_manager as cm
from idp_common.config.configuration_manager import (
    DISCOVERY_SAVE_ATTEMPTS,
    ConfigurationConflictError,
    conflict_backoff_seconds,
)
from idp_common.config.models import IDPConfig
from idp_common.discovery.classes_discovery import ClassesDiscovery
from idp_common.discovery.rules_discovery import RulesDiscovery

pytestmark = pytest.mark.unit

RULE = {"x-aws-idp-rule-type": "r", "rule_properties": {}}


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []
    monkeypatch.setattr(cm.time, "sleep", recorded.append)
    return recorded


def _conflicting(times, then=None):
    """A save that loses `times` times, then succeeds."""
    calls = {"n": 0}

    def save(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= times:
            raise ConfigurationConflictError("Configuration profile 'v1' changed")
        return then

    return save, calls


@pytest.fixture
def classes():
    with (
        patch("boto3.resource"),
        patch("idp_common.bedrock.BedrockClient"),
        patch("idp_common.discovery.classes_discovery.ConfigurationReader") as reader,
        patch("idp_common.discovery.classes_discovery.ConfigurationManager"),
        patch.dict("os.environ", {"CONFIGURATION_TABLE_NAME": "test-config-table"}),
    ):
        reader.return_value.get_merged_configuration.return_value = IDPConfig()
        svc = ClassesDiscovery(
            input_bucket="b", input_prefix="d.pdf", region="us-west-2", version="v1"
        )
    svc.config_manager = MagicMock()
    svc.config_manager.get_raw_configuration.return_value = {}
    return svc


def _new_class():
    return {"$id": "Invoice", "type": "object", "properties": {}}


@pytest.fixture
def rules():
    d = RulesDiscovery(input_bucket="b", input_prefix="p.pdf", config=IDPConfig())
    d.bedrock_client = MagicMock()
    d.config_manager = MagicMock()
    d.config_manager.get_configuration.return_value = None
    d.version = "v1"
    return d


class TestClassesDiscovery:
    def test_a_lost_save_is_merged_again_and_saved(self, classes, sleeps):
        save, calls = _conflicting(2)
        classes.config_manager.save_raw_configuration.side_effect = save
        new_class = _new_class()

        classes._merge_and_save_class(new_class)

        assert calls["n"] == 3
        # Each attempt re-read the profile it then saved into.
        assert classes.config_manager.read_profile_token.call_count == 3
        assert classes.config_manager.get_raw_configuration.call_count == 3
        assert len(sleeps) == 2
        # The class the caller holds is the one that was saved.
        saved = classes.config_manager.save_raw_configuration.call_args[0][1]
        assert saved["classes"] == [new_class]

    def test_exhausted_attempts_fail_with_the_conflict(self, classes, sleeps):
        save, calls = _conflicting(DISCOVERY_SAVE_ATTEMPTS)
        classes.config_manager.save_raw_configuration.side_effect = save

        with pytest.raises(ConfigurationConflictError, match="'v1' changed"):
            classes._merge_and_save_class(_new_class())

        assert calls["n"] == DISCOVERY_SAVE_ATTEMPTS
        assert len(sleeps) == DISCOVERY_SAVE_ATTEMPTS - 1


class TestRulesDiscovery:
    def test_a_lost_save_is_saved_again_and_reflected_back(self, rules, sleeps):
        save, calls = _conflicting(2)
        rules.config_manager.save_configuration.side_effect = save
        mine = [dict(RULE)]

        assigned = rules._save_rules_to_config(mine)

        assert calls["n"] == 3
        assert rules.config_manager.read_profile_token.call_count == 3
        assert len(sleeps) == 2
        assert mine[0]["x-aws-idp-policy-type"] == assigned[0]

    def test_exhausted_attempts_fail_with_the_conflict(self, rules, sleeps):
        save, calls = _conflicting(DISCOVERY_SAVE_ATTEMPTS)
        rules.config_manager.save_configuration.side_effect = save

        with pytest.raises(ConfigurationConflictError, match="'v1' changed"):
            rules._save_rules_to_config([dict(RULE)])

        assert calls["n"] == DISCOVERY_SAVE_ATTEMPTS
        assert len(sleeps) == DISCOVERY_SAVE_ATTEMPTS - 1


class TestTheBackoff:
    def test_it_grows_with_full_jitter_and_is_capped(self, monkeypatch):
        monkeypatch.setattr(cm._backoff_random, "uniform", lambda low, high: high)
        ceilings = [conflict_backoff_seconds(a) for a in range(1, 10)]

        assert ceilings[:3] == pytest.approx([0.2, 0.4, 0.8])
        assert max(ceilings) == pytest.approx(5.0)
        monkeypatch.setattr(cm._backoff_random, "uniform", lambda low, high: low)
        assert conflict_backoff_seconds(4) == 0.0
