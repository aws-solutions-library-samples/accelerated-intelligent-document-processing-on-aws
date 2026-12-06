# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``getConfigVersion`` reports policy rules that may hold values from one document.

The check itself lives in ``idp_common.config.rule_specificity``; this suite pins
which policy classes the resolver hands it, the response shape, the error shape,
and that an Annotator's reduced response carries none of it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit

_LITERAL = "Is the statement dated 10/31/2024?"
_GENERAL = "Is the statement dated within its period?"


def _load_index():
    name = "config_resolver_policy_findings_index"
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _classes(rule_key: str, description: str) -> list:
    return [
        {
            "x-aws-idp-policy-type": "statement_checks",
            "rule_properties": {
                rule_key: {"type": "string", "description": description}
            },
        }
    ]


def _manager(default_classes=None, custom=None):
    manager = MagicMock()
    default = MagicMock(spec=index.IDPConfig)
    default.model_dump.return_value = (
        {} if default_classes is None else {"policy_classes": default_classes}
    )
    manager.get_configuration.side_effect = lambda kind, *a: default if a else None
    manager.get_raw_configuration.return_value = custom or {}
    return manager


def _findings(result) -> dict:
    return json.loads(result["policyRuleFindings"])


class TestPolicyRuleFindings:
    def test_findings_for_custom_policy_classes(self):
        result = index.handle_get_configuration(
            _manager(
                default_classes=_classes("in_period", _GENERAL),
                custom={"policy_classes": _classes("dated", _LITERAL)},
            ),
            "statements",
        )
        assert _findings(result) == {
            "findings": [
                {
                    "policyType": "statement_checks",
                    "rule": "dated",
                    "description": _LITERAL,
                    "triggers": [{"kind": "DATE", "text": "10/31/2024"}],
                    "reviewed": False,
                    "message": (
                        "Rule 'dated' may hold values from one document: 10/31/2024"
                    ),
                }
            ],
            "error": None,
        }

    def test_default_used_when_custom_has_none(self):
        result = index.handle_get_configuration(
            _manager(default_classes=_classes("dated", _LITERAL), custom={"x": 1}),
            "statements",
        )
        assert [f["rule"] for f in _findings(result)["findings"]] == ["dated"]

        # A version that sets the key, even to an empty list, replaces Default's.
        cleared = index.handle_get_configuration(
            _manager(
                default_classes=_classes("dated", _LITERAL),
                custom={"policy_classes": []},
            ),
            "statements",
        )
        assert _findings(cleared) == {"findings": [], "error": None}

    def test_check_failure_returns_error_shape(self, monkeypatch, caplog):
        def broken(_classes):
            raise RuntimeError(_LITERAL)

        monkeypatch.setattr(index, "find_document_specific_rules", broken)
        result = index.handle_get_configuration(
            _manager(custom={"policy_classes": _classes("dated", _LITERAL)}),
            "statements",
        )
        assert _findings(result) == {"findings": [], "error": "CHECK_FAILED"}
        assert result["success"] is True
        assert all(
            "10/31/2024" not in r.getMessage()
            for r in caplog.records
            if r.getMessage() == "policy rule check failed"
        )

    def test_annotator_response_has_no_findings(self, monkeypatch):
        manager = _manager(custom={"policy_classes": _classes("dated", _LITERAL)})
        monkeypatch.setattr(index, "ConfigurationManager", lambda *a, **k: manager)
        # An unscoped Annotator: the scope lookup answers "no restriction".
        monkeypatch.setattr(
            index, "_get_user_allowed_config_versions", lambda *a, **k: None
        )
        event = {
            "info": {"fieldName": "getConfigVersion"},
            "arguments": {"versionName": "statements"},
            "identity": {
                "claims": {
                    "cognito:groups": ["Annotator"],
                    "email": "annotator@example.com",
                }
            },
        }
        result = index.handler(event, None)
        assert "policyRuleFindings" not in result
        assert set(result) == {"success", "Schema", "Default", "Custom"}

        admin = dict(
            event,
            identity={
                "claims": {"cognito:groups": ["Admin"], "email": "admin@example.com"}
            },
        )
        assert "policyRuleFindings" in index.handler(admin, None)
