# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The document-specific check for policy rules (``config.rule_specificity``).

Positives are rules written from one sample document; negatives are general rules,
including limits a policy states and every rule the shipped presets carry.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
import yaml

from idp_common.config import rule_specificity
from idp_common.config.rule_specificity import (
    find_document_specific_rules,
    is_reviewed,
    rule_triggers,
)
from idp_common.config.schema_constants import X_AWS_IDP_SPECIFICITY_REVIEWED

REPO_ROOT = Path(__file__).resolve().parents[5]

POSITIVES = [
    (
        "amounts",
        "Does the checking account balance of $5,657.47 equal the result of "
        "previous balance ($41,982.42) minus checks ($1,177.33)…?",
        {"AMOUNT", "AMOUNTS"},
    ),
    ("numeric_date", "Is the statement dated 10/31/2024?", {"DATE"}),
    (
        "month_date",
        "Is the closing balance on March 31, 2024 equal to the summary total?",
        {"DATE"},
    ),
    ("account_number", "Does account 1234567890 show a positive balance?", {"ACCOUNT"}),
    ("account_ending", "Is the card ending in 4321 active?", {"ACCOUNT"}),
    ("account_masked", "Is XXXX4321 the account shown?", {"ACCOUNT"}),
    ("reference_invoice", "Is invoice INV-20481 paid in full?", {"REFERENCE"}),
    ("reference_check", "Was check #1043 cleared?", {"REFERENCE"}),
    ("person", "Is the payee Mr. Smith?", {"PERSON"}),
    (
        "round_amounts",
        "Does the total of 1,250.00 and 340.00 equal 1,590.00?",
        {"AMOUNTS"},
    ),
]

NEGATIVES = [
    "Transactions over $10,000.00 must be reported",
    "Is any single withdrawal of 2,499.99 or more approved by a manager?",
    "The deductible of 1,500.00 must be met before coinsurance applies",
    "Is the amount at most $499.99?",
    "A copay of $25 applies",
    "Claims dated on or after January 1, 2025 use the new fee schedule",
    "Claims must be submitted by 12/31/2025",
    "Claims must be filed within 90 days of the date of service",
    "Is the member ID present?",
]


def _policy(rules: dict, policy_type: str = "statement_checks") -> dict:
    return {"x-aws-idp-policy-type": policy_type, "rule_properties": rules}


@pytest.mark.unit
class TestDocumentSpecificRules:
    @pytest.mark.parametrize(
        "description,kinds",
        [(text, kinds) for _, text, kinds in POSITIVES],
        ids=[case_id for case_id, _, _ in POSITIVES],
    )
    def test_flags_document_values(self, description, kinds):
        found = {t.kind for t in rule_triggers("rule", description)}
        assert kinds <= found

    def test_flags_document_values_in_rule_key(self):
        assert [t.kind for t in rule_triggers("balance_20240331_matches", "")] == [
            "ACCOUNT"
        ]

    @pytest.mark.parametrize("description", NEGATIVES)
    def test_keeps_policy_limits(self, description):
        assert rule_triggers("rule", description) == []

    def test_keeps_code_ranges_in_rule_key(self):
        assert rule_triggers("bundling_30801_30802_30803", "") == []

    def test_no_shipped_preset_rule_is_flagged(self):
        paths = sorted(REPO_ROOT.glob("config_library/unified/*/config.yaml")) + sorted(
            REPO_ROOT.glob("feature-platform/*/config-preset/*.yaml")
        )
        checked = 0
        flagged = []
        for path in paths:
            classes = (yaml.safe_load(path.read_text()) or {}).get(
                "policy_classes"
            ) or []
            checked += sum(len(c.get("rule_properties") or {}) for c in classes)
            flagged += [
                (path.name, f.rule, f.triggers)
                for f in find_document_specific_rules(classes)
            ]
        assert checked > 0, "no shipped policy rules were found to check"
        assert flagged == []

    def test_finding_names_rule_type_and_triggers(self):
        [finding] = find_document_specific_rules(
            [_policy({"dated": {"description": "Is the statement dated 10/31/2024?"}})]
        )
        assert finding.policy_type == "statement_checks"
        assert finding.message() == (
            "Rule 'dated' may hold values from one document: 10/31/2024"
        )
        assert finding.to_dict() == {
            "policyType": "statement_checks",
            "rule": "dated",
            "description": "Is the statement dated 10/31/2024?",
            "triggers": [{"kind": "DATE", "text": "10/31/2024"}],
            "reviewed": False,
            "message": finding.message(),
        }

    def test_legacy_rule_type_and_properties_are_read(self):
        [finding] = find_document_specific_rules(
            [
                {
                    "x-aws-idp-rule-type": "legacy",
                    "properties": {"r": {"description": "Was check #1043 cleared?"}},
                }
            ]
        )
        assert finding.policy_type == "legacy"

    def test_marked_rule_is_reported_reviewed(self):
        text = "Is the statement dated 10/31/2024?"
        rule = {
            "description": text,
            X_AWS_IDP_SPECIFICITY_REVIEWED: {"name": "dated", "description": text},
        }
        [finding] = find_document_specific_rules([_policy({"dated": rule})])
        assert finding.reviewed is True
        assert is_reviewed("dated", rule)

    def test_stale_mark_is_not_reviewed(self):
        mark = {"name": "dated", "description": "Is the statement dated 10/31/2024?"}
        edited = {
            "description": "Is the statement dated 11/30/2024?",
            X_AWS_IDP_SPECIFICITY_REVIEWED: mark,
        }
        renamed = {
            "description": mark["description"],
            X_AWS_IDP_SPECIFICITY_REVIEWED: mark,
        }
        assert not is_reviewed("dated", edited)
        assert not is_reviewed("renamed", renamed)
        findings = find_document_specific_rules(
            [_policy({"dated": edited, "renamed": renamed})]
        )
        assert [f.reviewed for f in findings] == [False, False]

    def test_non_dict_and_non_string_rules_are_skipped(self):
        classes = [
            "not a class",
            _policy({"a": "Was check #1043 cleared?", "b": {"description": 1043}}),
            {"x-aws-idp-policy-type": "x", "rule_properties": ["Was check #1043?"]},
        ]
        assert find_document_specific_rules(classes) == []

    def test_triggers_are_bounded(self):
        text = " ".join(f"account {10_000_000 + i}" for i in range(8)) + " " + "9" * 60
        triggers = rule_triggers("r", text)
        assert len(triggers) == rule_specificity.MAX_TRIGGERS
        assert all(len(t.text) <= rule_specificity.MAX_TRIGGER_TEXT for t in triggers)

    def test_module_imports_stdlib_only(self):
        tree = ast.parse(Path(rule_specificity.__file__).read_text())
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        first_party = {m for m in modules if m.startswith("idp_common")}
        assert first_party <= {"idp_common.config.schema_constants"}
        third_party = {
            m
            for m in modules - first_party
            if m.split(".")[0] not in sys.stdlib_module_names
        }
        assert third_party == set()
