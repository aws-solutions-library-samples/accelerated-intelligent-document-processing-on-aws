# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The custom resources this release renames (the ``…G2`` renames) are listed, and
listed where the upgrade's two halves read them.

CloudFormation refuses to change a custom resource's ``ServiceToken`` ("Modifying
service token is not allowed"). Every function of this release is a container
image, so every function that served a custom resource is replaced and gets a new
ARN, and every custom resource it served is renamed instead: the update creates
the new logical id through the new function and, in
``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS``, sends the old logical id's Delete to the
old function, which runs the previous release's code. Two lists in
``terraform/translator/renames.yaml`` carry the consequences:

* ``neutralise`` names every renamed resource in every template, the feature
  stacks included. The upgrade neutraliser reads it: each ``from`` is an old
  Delete it must stop, so none may be in its pass-through list.
* ``renames`` holds, for every one of them in the main template's tree, a
  ``forget_old`` entry, which makes Terraform forget the old invocation instead
  of destroying it (a destroy sends the old handler its Delete).

The universe is derived: every custom resource in every template
``scripts/discover_templates.sh cfn`` finds. Each is either renamed (its logical id
ends ``G2`` and it is on the ``neutralise`` list) or new in this release
(:data:`NEW_IN_THIS_RELEASE`), so a custom resource added on ``develop`` and merged
here without a rename fails, as does a list entry naming nothing.

And no release renames a nested stack. The contract
(``idp_common.cfn.custom_resource``) reads a Delete arriving in
``DELETE_IN_PROGRESS`` as a stack delete. A nested stack that its parent's update
removes reports that status, which is right when the resources go for good and
wrong when the stack is renamed, because then a successor stack adopts what each
handler destroys. :data:`NESTED_STACKS` pins the main template's nested stacks to
the ones every supported release deployed, and no ``renames`` entry may name one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest
import test_custom_resource_contract as contract
import yaml

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
RENAMES = REPO / "terraform" / "translator" / "renames.yaml"
ROOT = "template.yaml"
SUFFIX = "G2"

#: The custom resources this release adds rather than renames: none of them was in
#: an earlier release, so there is no old Delete to stop.
#: The extension stacks whose functions are images (each copies its own).
EXTENSIONS_WITH_IMAGES = (
    "confbench-testset",
    "decision-model-decider",
    "feature-template",
    "idp-data-generator",
    "pii-anonymizer",
    "sample-feature",
    "sample-health-insurance-review",
)
NEW_IN_THIS_RELEASE = frozenset(
    {
        (ROOT, "ImageBootstrapPreflight"),
        (ROOT, "ImageBootstrap"),
        (ROOT, "WebUIDeployment"),
        (ROOT, "UpgradeNeutraliser"),
        # The supplied key's CloudFront decrypt-grant check (#2626), first released
        # in this release.
        (ROOT, "CustomerManagedKmsKeyCloudFrontGrantCheck"),
    }
    # Each extension stack's own image bootstrap and upgrade neutraliser.
    | {
        (f"feature-platform/{f}/template.yaml", resource)
        for f in EXTENSIONS_WITH_IMAGES
        for resource in ("ImageBootstrap", "UpgradeNeutraliser")
    }
)

#: The main template's nested stacks, by logical id: the ones v0.5.16 to v0.6.18
#: deploy (``FeaturePlatformStack`` from v0.6.0, ``WORKFLOWSSTACK`` from v0.6.16), and
#: ``DMNENGINESTACK``, added after v0.7.1 with no custom resource in it.
#: A change here is a nested stack renamed, added or removed. A rename must not
#: happen before the contract handles it: the old stack's handlers would read their
#: Deletes as a stack delete and destroy what the renamed stack adopted.
NESTED_STACKS = frozenset(
    {
        "DMNENGINESTACK",
        "DOCUMENTKB",
        "PATTERNSTACK",
        "APIRESOLVERSTACK",
        "FeaturePlatformStack",
        "MULTIDOCDISCOVERYSTACK",
        "WORKFLOWSSTACK",
    }
)

NEUTRALISE_KEYS = {"template", "stack", "from", "to", "oldFunction", "since"}


def _table() -> Dict[str, Any]:
    return yaml.safe_load(RENAMES.read_text(encoding="utf-8")) or {}


def _neutralise(table: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return list((table if table is not None else _table()).get("neutralise") or [])


def _renames(table: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return list((table if table is not None else _table()).get("renames") or [])


def nested_stacks(template: str = ROOT) -> Dict[str, str]:
    """``{logical id: source template}`` of the nested stacks ``template`` holds."""
    out = {}
    for lid, body in contract._resources(template).items():
        if (
            not isinstance(body, dict)
            or body.get("Type") != "AWS::CloudFormation::Stack"
        ):
            continue
        nested = contract.gate_premises.source_template_for(
            (body.get("Properties") or {}).get("TemplateURL")
        )
        if nested is not None:
            out[lid] = (Path(template).parent / nested).as_posix()
    return out


def stack_path_of(template: str) -> Optional[str]:
    """The nested-stack path from the main template to ``template`` (``""`` for the
    main template), or ``None`` for a template it does not deploy."""
    if template == ROOT:
        return ""
    for lid, source in nested_stacks().items():
        if source == template:
            return lid
    return None


def identity(entry: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """The ``renames`` identities, ``(from, to)``, a ``neutralise`` entry of the main
    template's tree corresponds to; ``None`` for a stack deployed on its own."""
    stack = entry.get("stack")
    if stack is None:
        return None
    prefix = f"{stack}/" if stack else ""
    return f"{prefix}{entry['from']}", f"{prefix}{entry['to']}"


def list_problems(
    neutralise: List[Dict[str, Any]],
    universe: Set[Tuple[str, str]],
    new: Set[Tuple[str, str]],
) -> List[str]:
    """What is wrong with the ``neutralise`` list against the custom resources the
    templates hold (``universe``, ``(template, logical id)``) and those new in this
    release."""
    problems = []
    listed: Set[Tuple[str, str]] = set()
    for i, entry in enumerate(neutralise):
        where = f"neutralise[{i}] ({entry.get('from')})"
        keys = set(entry)
        if keys != NEUTRALISE_KEYS:
            problems.append(
                f"{where}: keys {sorted(keys)}, not {sorted(NEUTRALISE_KEYS)}"
            )
            continue
        if not isinstance(entry["since"], str):
            problems.append(f"{where}: since is {entry['since']!r}; quote it")
        template, old, new_lid = entry["template"], entry["from"], entry["to"]
        if new_lid != f"{old}{SUFFIX}":
            problems.append(f"{where}: to is {new_lid}, not {old}{SUFFIX}")
        if (template, new_lid) not in universe:
            problems.append(f"{where}: {template} has no custom resource {new_lid}")
        if (template, old) in universe:
            problems.append(f"{where}: {template} still has {old}")
        if entry["stack"] != stack_path_of(template):
            problems.append(
                f"{where}: stack is {entry['stack']!r}, but {template} is deployed "
                f"as {stack_path_of(template)!r}"
            )
        function = str(entry["oldFunction"])
        if function.count("#") != 1 or not all(function.split("#")):
            problems.append(f"{where}: oldFunction {function!r} is not <template>#<id>")
        if (template, new_lid) in listed:
            problems.append(f"{where}: {template}:{new_lid} is listed twice")
        listed.add((template, new_lid))
    for template, lid in sorted(universe - listed - new):
        problems.append(
            f"{template}:{lid} is a custom resource that is neither renamed (on the "
            "neutralise list, with a G2 logical id) nor new in this release "
            "(NEW_IN_THIS_RELEASE)"
        )
    for template, lid in sorted(new - universe):
        problems.append(f"NEW_IN_THIS_RELEASE names {template}:{lid}, which is gone")
    for template, lid in sorted(new & listed):
        problems.append(f"{template}:{lid} is both new and renamed")
    return problems


def forget_problems(
    neutralise: List[Dict[str, Any]], renames: List[Dict[str, Any]]
) -> List[str]:
    """A renamed custom resource of the main template's tree with no ``forget_old``
    entry, or a ``forget_old`` entry with no ``neutralise`` entry."""
    wanted = {identity(e) for e in neutralise} - {None}
    forgotten = {
        (str(e.get("from")), str(e.get("to")))
        for e in renames
        if e.get("forget_old") is True
    }
    problems = [
        f"renames has no forget_old entry {old} -> {new}: Terraform would destroy "
        f"{old}, which sends its old handler the Delete"
        for old, new in sorted(wanted - forgotten)  # type: ignore[type-var]
    ]
    problems += [
        f"renames forgets {old} -> {new}, which the neutralise list does not name"
        for old, new in sorted(forgotten - wanted)  # type: ignore[type-var]
    ]
    return problems


def stack_rename_problems(renames: List[Dict[str, Any]], stacks: Set[str]) -> List[str]:
    """A nested stack renamed: the stack set differs from :data:`NESTED_STACKS`, or a
    ``renames`` entry has a nested stack's logical id as either end."""
    problems = []
    if stacks != NESTED_STACKS:
        problems.append(
            f"the main template's nested stacks are {sorted(stacks)}, not "
            f"{sorted(NESTED_STACKS)}. A nested stack renamed by an update is "
            "removed by its parent, so its handlers read their Deletes as a stack "
            "delete and destroy what the renamed stack adopted: the contract must "
            "tell that case apart before any release renames one. A stack added "
            "or removed for good is safe: update NESTED_STACKS."
        )
    for entry in renames:
        for end in ("from", "to"):
            # The last segment of an identity is the renamed resource itself; a
            # nested stack's logical id there means the entry renames the stack.
            if str(entry.get(end, "")).split("/")[-1] in NESTED_STACKS | stacks:
                problems.append(
                    f"renames {entry.get('from')} -> {entry.get('to')} renames a "
                    "nested stack, which the custom-resource contract does not "
                    "handle yet"
                )
                break
    return problems


def _universe() -> Set[Tuple[str, str]]:
    return {(t, lid) for t, lid, _ft, _f in contract.custom_resources()}


# --- the committed tree ------------------------------------------------------------


def test_every_custom_resource_is_renamed_and_listed_or_new_in_this_release():
    problems = list_problems(_neutralise(), _universe(), set(NEW_IN_THIS_RELEASE))
    assert not problems, "\n".join(problems)


def test_every_renamed_custom_resource_of_the_main_tree_is_forgotten_by_terraform():
    problems = forget_problems(_neutralise(), _renames())
    assert not problems, "\n".join(problems)


def test_every_rename_names_a_resource_of_the_main_templates():
    """The translator skips an entry with neither end in the template it is given,
    because a variant (headless) drops resources; so the main templates are where
    an entry naming nothing is caught."""
    missing = []
    for entry in _renames():
        template, lid = contract._template_of_identity(str(entry["to"]))
        if not template or lid not in contract._resources(template):
            missing.append(f"{entry['from']} -> {entry['to']}")
    assert not missing, f"renames entries naming no resource: {missing}"


def test_no_release_renames_a_nested_stack():
    problems = stack_rename_problems(_renames(), set(nested_stacks()))
    assert not problems, "\n".join(problems)


def test_the_lists_are_not_empty():
    """Non-vacuity: every check above passes on empty lists."""
    neutralise = _neutralise()
    assert len(neutralise) >= 40, "the G2 renames list is (nearly) empty"
    assert any(e["stack"] is None for e in neutralise), "no feature stack is listed"
    assert any(e["stack"] == "PATTERNSTACK" for e in neutralise)
    assert sum(1 for e in _renames() if e.get("forget_old") is True) >= 30
    assert set(nested_stacks()) == NESTED_STACKS


# --- the rules on synthetic input ------------------------------------------------


def _entry(template: str, old: str, stack: Optional[str] = "") -> Dict[str, Any]:
    return {
        "template": template,
        "stack": stack,
        "from": old,
        "to": f"{old}{SUFFIX}",
        "oldFunction": f"{template}#{old}Function",
        "since": "0.7.0",
    }


def test_the_list_rule_finds_an_unlisted_unrenamed_and_stale_resource():
    universe = {(ROOT, "AG2"), (ROOT, "B"), (ROOT, "New")}
    assert list_problems([_entry(ROOT, "A")], universe, {(ROOT, "New")}) == [
        "template.yaml:B is a custom resource that is neither renamed (on the "
        "neutralise list, with a G2 logical id) nor new in this release "
        "(NEW_IN_THIS_RELEASE)"
    ]
    stale = list_problems([_entry(ROOT, "Gone")], {(ROOT, "New")}, {(ROOT, "New")})
    assert any("has no custom resource GoneG2" in p for p in stale)
    gone = list_problems([], set(), {(ROOT, "New")})
    assert gone == ["NEW_IN_THIS_RELEASE names template.yaml:New, which is gone"]


def test_the_list_rule_holds_the_convention_and_the_stack_path():
    universe = {(ROOT, "AV2"), ("patterns/unified/template.yaml", "BG2")}
    wrong_name = dict(_entry(ROOT, "A"), to="AV2")
    wrong_stack = _entry("patterns/unified/template.yaml", "B", stack="DOCUMENTKB")
    problems = list_problems([wrong_name, wrong_stack], universe, set())
    assert any("to is AV2, not AG2" in p for p in problems)
    assert any(
        "but patterns/unified/template.yaml is deployed as" in p for p in problems
    )
    still = list_problems([_entry(ROOT, "A")], {(ROOT, "A"), (ROOT, "AG2")}, set())
    assert any("still has A" in p for p in still)


def test_the_forget_rule_finds_both_directions():
    listed = [_entry(ROOT, "A"), _entry("feature-platform/x/template.yaml", "F", None)]
    forget = {"from": "A", "to": "AG2", "forget_old": True}
    assert forget_problems(listed, [forget]) == []
    assert forget_problems(listed, [])[0].startswith("renames has no forget_old")
    moved_only = dict(forget, forget_old=False)
    assert forget_problems(listed, [moved_only])
    extra = {"from": "Z", "to": "ZG2", "forget_old": True}
    assert "does not name" in forget_problems(listed, [forget, extra])[0]


def test_the_stack_rule_finds_a_renamed_stack_and_a_stack_rename_entry():
    assert stack_rename_problems([], set(NESTED_STACKS)) == []
    renamed = (set(NESTED_STACKS) - {"DOCUMENTKB"}) | {"DOCUMENTKBV2"}
    assert stack_rename_problems([], renamed)
    entry = {"from": "DOCUMENTKB", "to": "DOCUMENTKBV2"}
    assert stack_rename_problems([entry], set(NESTED_STACKS))
    resource = {"from": "DOCUMENTKB/GetSeedUrls", "to": "DOCUMENTKB/GetSeedUrlsG2"}
    assert stack_rename_problems([resource], set(NESTED_STACKS)) == []
