# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The template transforms keep the upgrade neutraliser's ordering consistent.

``UpgradeNeutraliser`` is ordered after every other root resource, so a transform
that removes resources must remove them from its ``DependsOn`` and ``OrderAfter``,
and the ordering must not be read as a reason to keep a resource.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from idp_sdk._core import template_transform as tt
from idp_sdk._core.cfn_yaml import load_cfn_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
#: The variants the publisher makes (the `transformed_variant` fixture in conftest.py).
TRANSFORM_VARIANTS = ("headless", "headless-govcloud-config", "govcloud")


def _ordering_rule():
    """``scripts/upgrade_neutraliser_targets.py``, which writes the neutraliser's
    ordering into template.yaml and whose rule the transform output must still meet.
    Loaded under a private name, with ``sys.path`` restored afterwards (the module
    adds ``scripts/`` to it)."""
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location(
            "_neutraliser_ordering_rule",
            REPO / "scripts" / "upgrade_neutraliser_targets.py",
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path[:] = saved


UNT = _ordering_rule()


def ordering_gaps(template):
    """What keeps ``template``'s neutraliser from running after every other root
    resource, as ``(kind, name)`` pairs; empty when the ordering is complete.

    The rule ``scripts/upgrade_neutraliser_targets.py`` writes into the template:
    every other resource is in ``DependsOn`` (unconditional ones only, since
    CloudFormation refuses a ``DependsOn`` naming a resource whose condition is
    false), in ``OrderAfter`` as ``If [<its condition>, Ref <it>, Ref
    AWS::NoValue]``, already waited for through the neutraliser function's own
    references, or under the stack key's condition (waited for through the log
    group's ``KmsKeyId``).
    """
    resources = template["Resources"]
    body = resources[UNT.NEUTRALISER]
    gaps = []
    depends = body.get("DependsOn") or []
    for name in depends:
        if name not in resources:
            gaps.append(("DependsOn names a missing resource", name))
        elif resources[name].get("Condition"):
            gaps.append(("DependsOn names a conditional resource", name))
    ordered = set(depends)
    for entry in body["Properties"].get("OrderAfter") or []:
        if not (isinstance(entry, dict) and len(entry.get("Fn::If") or ()) == 3):
            gaps.append(("OrderAfter entry is not an If", str(entry)))
            continue
        condition, then, otherwise = entry["Fn::If"]
        name = then.get("Ref")
        if otherwise != {"Ref": "AWS::NoValue"} or name not in resources:
            gaps.append(("OrderAfter entry names nothing declared", str(entry)))
            continue
        if resources[name].get("Condition") != condition:
            gaps.append(("OrderAfter entry under another condition", name))
        ordered.add(name)
    implied = {UNT.NEUTRALISER_FUNCTION}
    pending = [UNT.NEUTRALISER_FUNCTION]
    while pending:
        for ref in UNT.references(resources[pending.pop()]) & set(resources):
            if ref not in implied:
                implied.add(ref)
                pending.append(ref)
    for name, resource in resources.items():
        if name == UNT.NEUTRALISER or name in ordered or name in implied:
            continue
        if resource.get("Condition") == UNT.STACK_KEY_CONDITION:
            continue
        gaps.append(("not ordered before the neutraliser", name))
    return gaps


@pytest.mark.parametrize("variant", ("source",) + TRANSFORM_VARIANTS)
def test_every_variant_keeps_the_neutraliser_with_a_complete_depends_on(
    variant, stamped_main_template, transformed_variant
):
    """Each published template keeps the neutraliser and its function, and the
    neutraliser still runs after everything else the variant declares: a resource
    the transform removed is gone from the ordering, and every survivor is in it."""
    import yaml

    if variant == "source":
        template = yaml.safe_load(stamped_main_template.read_text(encoding="utf-8"))
    else:
        template, _ = transformed_variant(variant)
    resources = template["Resources"]
    assert resources[UNT.NEUTRALISER]["Type"] == "Custom::IdpUpgradeNeutraliser"
    assert UNT.NEUTRALISER_FUNCTION in resources
    assert len(resources[UNT.NEUTRALISER]["DependsOn"]) > 100
    assert ordering_gaps(template) == []


def test_ordering_gaps_reports_each_way_the_ordering_can_be_incomplete(
    transformed_variant,
):
    """Mutations of a real variant: the check is not vacuous."""
    import copy

    template, _ = transformed_variant("headless")
    body = template["Resources"][UNT.NEUTRALISER]
    first = body["DependsOn"][0]
    conditional = body["Properties"]["OrderAfter"][0]["Fn::If"][1]["Ref"]

    dropped = copy.deepcopy(template)
    dropped["Resources"][UNT.NEUTRALISER]["DependsOn"].remove(first)
    assert ordering_gaps(dropped) == [("not ordered before the neutraliser", first)]

    dangling = copy.deepcopy(template)
    dangling["Resources"][UNT.NEUTRALISER]["DependsOn"].append("GoneResource")
    assert ordering_gaps(dangling) == [
        ("DependsOn names a missing resource", "GoneResource")
    ]

    moved = copy.deepcopy(template)
    moved["Resources"][UNT.NEUTRALISER]["DependsOn"].append(conditional)
    assert ordering_gaps(moved) == [
        ("DependsOn names a conditional resource", conditional)
    ]

    added = copy.deepcopy(template)
    added["Resources"]["ZzProbeQueue"] = {"Type": "AWS::SQS::Queue"}
    assert ordering_gaps(added) == [
        ("not ordered before the neutraliser", "ZzProbeQueue")
    ]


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


def test_prune_drops_an_entry_that_orders_nothing():
    """What the GovCloud transform leaves of an entry for a CloudFront resource once
    it collapses ``If [UseCloudFrontHosting, ...]`` to its else-branch."""
    template = _template()
    body = template["Resources"]["UpgradeNeutraliser"]
    body["Properties"]["OrderAfter"] = [
        {"Ref": "AWS::NoValue"},
        {"Fn::If": ["C", {"Ref": "Kept"}, {"Ref": "AWS::NoValue"}]},
        {"!Ref": "AWS::NoValue"},
    ]
    body["DependsOn"] = ["Kept"]

    assert tt.prune_upgrade_neutraliser_ordering(template) == 2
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
