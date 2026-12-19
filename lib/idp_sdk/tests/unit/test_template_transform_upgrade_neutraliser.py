# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The template transforms keep the upgrade neutraliser's ordering consistent.

``UpgradeNeutraliser`` is ordered after every other root resource, so a transform
that removes resources must remove them from its ``DependsOn`` and ``OrderAfter``,
and the ordering must not be read as a reason to keep a resource.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from idp_sdk._core import template_transform as tt
from idp_sdk._core.cfn_yaml import load_cfn_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]


def _template():
    return {
        "Conditions": {"C": {}, "D": {}},
        "Resources": {
            "Kept": {"Type": "AWS::SQS::Queue"},
            "UpgradeNeutraliser": {
                "Type": "Custom::IdpUpgradeNeutraliser",
                "DependsOn": ["Kept", "Gone"],
                "Properties": {
                    "OrderAfter": [
                        {"Fn::If": ["C", {"Ref": "Kept"}, {"Ref": "AWS::NoValue"}]},
                        {"Fn::If": ["C", {"Ref": "Gone"}, {"Ref": "AWS::NoValue"}]},
                        {
                            "!If": [
                                "Removed",
                                {"!Ref": "Kept"},
                                {"!Ref": "AWS::NoValue"},
                            ]
                        },
                    ]
                },
            },
        },
    }


def test_prune_drops_only_entries_naming_what_is_gone():
    template = _template()
    assert tt.prune_upgrade_neutraliser_ordering(template) == 3
    body = template["Resources"]["UpgradeNeutraliser"]
    assert body["DependsOn"] == ["Kept"]
    assert body["Properties"]["OrderAfter"] == [
        {"Fn::If": ["C", {"Ref": "Kept"}, {"Ref": "AWS::NoValue"}]}
    ]


def test_prune_without_a_neutraliser_changes_nothing():
    template = {"Resources": {"Kept": {"Type": "AWS::SQS::Queue"}}}
    assert tt.prune_upgrade_neutraliser_ordering(template) == 0
    assert template == {"Resources": {"Kept": {"Type": "AWS::SQS::Queue"}}}


def test_the_ordering_is_no_reason_to_keep_a_resource():
    template = _template()
    template["Resources"]["UpgradeNeutraliser"]["DependsOn"].append("LogGroupX")
    assert not tt.GovCloudTemplateTransformer._logical_id_referenced(
        template, "LogGroupX"
    )
    template["Resources"]["Kept"]["Properties"] = {"Ref": "LogGroupX"}
    assert tt.GovCloudTemplateTransformer._logical_id_referenced(template, "LogGroupX")
    # The check reads a copy: the neutraliser's ordering is left in place.
    assert "LogGroupX" in template["Resources"]["UpgradeNeutraliser"]["DependsOn"]


@pytest.mark.parametrize("variant", ["headless", "govcloud"])
def test_every_name_the_neutraliser_refers_to_survives_the_transform(variant):
    template = load_cfn_template(str(REPO / "template.yaml"))
    if variant == "headless":
        out = tt.HeadlessTemplateTransformer().apply_transforms(template)
    else:
        out = tt.GovCloudTemplateTransformer().apply_transforms(template)
    resources = out["Resources"]
    known = (
        set(resources)
        | set(out.get("Conditions") or {})
        | set(out.get("Parameters") or {})
    )
    for name in ("UpgradeNeutraliser", "UpgradeNeutraliserFunction"):
        dangling = {
            n
            for n in tt._named_in(resources[name])
            if n not in known and not n.startswith("AWS::")
        }
        assert not dangling, (name, dangling)
    assert set(resources["UpgradeNeutraliser"]["DependsOn"]) <= set(resources)
