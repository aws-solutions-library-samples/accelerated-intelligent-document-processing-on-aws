# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The resource-scope suppression of cfn-lint's E2530 (SnapStart Regions), held finite.

**Why the suppression exists.** cfn-lint's E2530 carries its own list of the Regions
that have Lambda SnapStart, and in 1.51.0 that list has no GovCloud Region. Java
SnapStart is available in both: the GovCloud (US) User Guide's document history
records "Lambda SnapStart is now available in the AWS GovCloud (US-East) and AWS
GovCloud (US-West) Regions" on September 26, 2024
(https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/history.html), and its
Lambda page excludes only SnapStart for Python and .NET
(https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-lambda.html).

**Why it broke a publish.** ``IDPPublisher.setup_environment`` sets
``AWS_DEFAULT_REGION`` to the publish Region, and ``_validate_cfn_lint`` then runs
``cfn-lint <template>`` with no ``--regions`` on every packaged nested and pattern
template, failing the publish on any ``E`` line. cfn-lint takes its Region from
``AWS_REGION``, then ``AWS_DEFAULT_REGION``, then ``us-east-1``. So a publish to
``us-gov-west-1`` linted the DMN engine's template for that Region and stopped on
E2530. ``make cfn-lint`` lints in the default Region, and the ``--govcloud``
transform's own lint reads only the transformed main template, so neither saw it.

**What this module holds.** ``E2530_SUPPRESSED`` is every (template, resource) that
may suppress E2530, and four things about it:

* The set is the whole universe: a suppression of E2530 on any other resource, or
  across a whole template, is unregistered and fails; a listed member whose template
  no longer suppresses it is stale and fails.
* Each member is a Java function with SnapStart on, which is what makes the GovCloud
  statement above apply to it. SnapStart for Python and .NET is not available in
  GovCloud, so suppressing E2530 on one of those would hide a real deploy failure.
* Each member's suppression still hides a finding: with it removed, the pinned
  cfn-lint reports E2530 for the member in GovCloud. When a cfn-lint release learns
  the GovCloud Regions, this fails and the suppression is to be deleted.
* The template lints clean in both GovCloud Regions and in ``us-east-1``, and another
  rule still fires on the member, so the suppression switches off one rule and the
  commercial lint still checks the resource.
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import gate_premises
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RULE = "E2530"

#: Every (template, logical id) that may suppress E2530 at resource scope. Each one
#: is registered in gate_exemptions.json, with the GovCloud citation as its reason.
E2530_SUPPRESSED = frozenset({("nested/dmn-engine/template.yaml", "DmnEngineFunction")})

GOVCLOUD_REGIONS = ("us-gov-west-1", "us-gov-east-1")
COMMERCIAL_REGION = "us-east-1"
_LAMBDA_TYPES = {"AWS::Lambda::Function", "AWS::Serverless::Function"}


def _templates() -> list[str]:
    """The templates ``make cfn-lint`` lints, from the same discovery script."""
    out = subprocess.run(  # nosec B603 B607 - fixed argv, no shell
        ["scripts/discover_templates.sh", "cfn"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found = [line.strip().removeprefix("./") for line in out.splitlines()]
    return [path for path in found if path]


def _ignored(metadata: object) -> list[str]:
    if not isinstance(metadata, dict):
        return []
    checks = ((metadata.get("cfn-lint") or {}).get("config") or {}).get(
        "ignore_checks"
    ) or []
    return [str(check) for check in checks] if isinstance(checks, list) else []


def _suppressions() -> tuple[set[tuple[str, str]], list[str]]:
    """(resource-scope suppressions of the rule, templates suppressing it everywhere)."""
    resources: set[tuple[str, str]] = set()
    whole_templates: list[str] = []
    for rel in _templates():
        template = gate_premises.load_template(rel)
        if not isinstance(template, dict):
            continue
        if RULE in _ignored(template.get("Metadata")):
            whole_templates.append(rel)
        for logical_id, body in (template.get("Resources") or {}).items():
            if isinstance(body, dict) and RULE in _ignored(body.get("Metadata")):
                resources.add((rel, logical_id))
    return resources, whole_templates


def test_every_e2530_suppression_is_registered_and_none_is_stale() -> None:
    assert _templates(), "scripts/discover_templates.sh found no template"
    found, whole_templates = _suppressions()
    assert not whole_templates, (
        f"{whole_templates} suppress {RULE} for the whole template. Suppress it on "
        "the one Java SnapStart function it is a false positive for, and register "
        "that resource in E2530_SUPPRESSED."
    )
    unregistered = sorted(found - E2530_SUPPRESSED)
    assert not unregistered, (
        f"unregistered {RULE} suppressions: {unregistered}. Add each to "
        "E2530_SUPPRESSED and to scripts/tests/gate_exemptions.json, with the reason "
        "it is a false positive for that resource."
    )
    stale = sorted(E2530_SUPPRESSED - found)
    assert not stale, (
        f"stale E2530_SUPPRESSED members, whose template no longer suppresses "
        f"{RULE}: {stale}. Remove them here."
    )


def test_the_rule_is_not_switched_off_repo_wide() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^CFN_LINT_IGNORE\s*:=\s*(.*)$", makefile, re.MULTILINE)
    assert match, "CFN_LINT_IGNORE is no longer assigned in the root Makefile"
    assert RULE not in match.group(1), (
        f"{RULE} is in CFN_LINT_IGNORE, which turns it off for every template. It is "
        "a false positive for Java SnapStart functions in GovCloud only."
    )


def _resource(rel: str, logical_id: str) -> dict:
    return gate_premises.load_template(rel)["Resources"][logical_id]


@pytest.mark.parametrize("member", sorted(E2530_SUPPRESSED))
def test_a_suppressed_member_is_a_java_function_with_snapstart(member) -> None:
    rel, logical_id = member
    body = _resource(rel, logical_id)
    properties = body.get("Properties") or {}
    # An image function has no Runtime; the recipe its image is built with says it.
    recipe = ((body.get("Metadata") or {}).get("IdpImage") or {}).get("recipe")
    assert body.get("Type") in _LAMBDA_TYPES, f"{member} is not a Lambda function"
    assert recipe == "java", (
        f"{member}'s image recipe is {recipe!r}. GovCloud has SnapStart for Java only, "
        f"not for Python or .NET, so {RULE} is a real finding for it there."
    )
    condition, on, _ = (properties.get("SnapStart") or {}).get(
        "Fn::If", [None, properties.get("SnapStart"), None]
    )
    assert (on or {}).get("ApplyOn") == "PublishedVersions", (
        f"{member} no longer turns SnapStart on, so the suppression has nothing to "
        "hide. Remove it."
    )
    # The suppression covers every Region, so the Regions that really have no
    # SnapStart are the template's to leave out: Asia Pacific (New Zealand) and Asia
    # Pacific (Taipei), as the Lambda Developer Guide lists them
    # (https://docs.aws.amazon.com/lambda/latest/dg/snapstart.html#snapstart-supported-regions).
    excluded = gate_premises.load_template(rel)["Conditions"][condition]
    assert excluded == {
        "Fn::Not": [
            {
                "Fn::Or": [
                    {"Fn::Equals": [{"Fn::Ref": "AWS::Region"}, region]}
                    for region in ("ap-southeast-6", "ap-east-2")
                ]
            }
        ]
    }, f"{member} asks for SnapStart in a Region that has none, and fails to deploy"


def _cfnlint():
    api = pytest.importorskip("cfnlint.api")
    from cfnlint.config import ManualArgs  # noqa: PLC0415 - after the skip
    from cfnlint.decode.decode import decode_str  # noqa: PLC0415 - after the skip

    return api.lint, ManualArgs, decode_str


def _pinned_version() -> str:
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^CFN_LINT_VERSION\s*:=\s*(\S+)", makefile, re.MULTILINE)
    assert match, "CFN_LINT_VERSION is no longer assigned in the root Makefile"
    return match.group(1)


def _errors(matches, logical_id: str | None = None) -> list[tuple[str, list]]:
    """The error-level findings, as (rule id, path), on ``logical_id`` if given."""
    found = []
    for match in matches:
        rule_id = match.rule.id
        path = list(getattr(match, "path", None) or [])
        if not rule_id.startswith("E"):
            continue
        if logical_id is not None and path[:2] != ["Resources", logical_id]:
            continue
        found.append((rule_id, path))
    return found


def _decoded(rel: str) -> dict:
    _, _, decode_str = _cfnlint()
    template, errors = decode_str((REPO_ROOT / rel).read_text(encoding="utf-8"))
    assert not errors and template is not None, f"{rel} does not decode: {errors}"
    return template


def _lint(template: dict, region: str):
    lint, manual_args, _ = _cfnlint()
    return lint(json.dumps(template, default=str), config=manual_args(regions=[region]))


@pytest.mark.parametrize("member", sorted(E2530_SUPPRESSED))
@pytest.mark.parametrize("region", GOVCLOUD_REGIONS)
def test_the_suppression_still_hides_a_govcloud_finding(member, region) -> None:
    """Non-vacuity: without the suppression the pinned cfn-lint reports the rule."""
    import cfnlint.version  # noqa: PLC0415 - _cfnlint skips when it is absent

    _cfnlint()
    pinned = _pinned_version()
    if cfnlint.version.__version__ != pinned:
        pytest.skip(
            f"cfn-lint {cfnlint.version.__version__} is installed and the gate is "
            f"pinned to {pinned}; whether {RULE} knows the GovCloud Regions is a "
            "property of the version"
        )
    rel, logical_id = member
    template = copy.deepcopy(_decoded(rel))
    metadata = template["Resources"][logical_id]["Metadata"]
    metadata["cfn-lint"]["config"]["ignore_checks"] = [
        check
        for check in metadata["cfn-lint"]["config"]["ignore_checks"]
        if check != RULE
    ]
    reported = {rule for rule, _ in _errors(_lint(template, region), logical_id)}
    assert RULE in reported, (
        f"With its suppression removed, {member} gets no {RULE} from cfn-lint "
        f"{pinned} in {region}: the suppression hides nothing. Delete it from the "
        "template, E2530_SUPPRESSED and gate_exemptions.json."
    )


@pytest.mark.parametrize("member", sorted(E2530_SUPPRESSED))
@pytest.mark.parametrize("region", (*GOVCLOUD_REGIONS, COMMERCIAL_REGION))
def test_the_template_lints_clean_in_govcloud_and_commercial(member, region) -> None:
    rel, _ = member
    errors = _errors(_lint(_decoded(rel), region))
    assert not errors, f"{rel} has cfn-lint errors in {region}: {errors}"


@pytest.mark.parametrize("member", sorted(E2530_SUPPRESSED))
@pytest.mark.parametrize("region", (GOVCLOUD_REGIONS[0], COMMERCIAL_REGION))
def test_other_rules_still_check_the_suppressed_resource(member, region) -> None:
    """The suppression is one rule: a bad value on the member is still an error."""
    rel, logical_id = member
    template = copy.deepcopy(_decoded(rel))
    template["Resources"][logical_id]["Properties"]["MemorySize"] = 1
    reported = {rule for rule, _ in _errors(_lint(template, region), logical_id)}
    assert reported - {RULE}, (
        f"An invalid MemorySize on {member} reports no error in {region}, so the "
        "resource is not being linted beyond the suppressed rule."
    )


@pytest.mark.parametrize("region", GOVCLOUD_REGIONS)
def test_the_publisher_s_lint_passes_in_govcloud(region) -> None:
    """The publisher's own call: the linter's CLI, Region from the environment only.

    ``IDPPublisher.setup_environment`` sets ``AWS_DEFAULT_REGION``, and
    ``_validate_cfn_lint`` passes no ``--regions``. ``AWS_REGION`` is removed here,
    because cfn-lint reads it first and a developer shell often sets it.
    """
    _cfnlint()
    env = {**os.environ, "AWS_DEFAULT_REGION": region}
    env.pop("AWS_REGION", None)
    for rel, _ in sorted(E2530_SUPPRESSED):
        result = subprocess.run(  # nosec B603 - fixed argv, no shell
            [
                sys.executable,
                "-c",
                "import sys; from cfnlint.runner import main; sys.exit(main())",
                rel,
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        errors = [
            line
            for line in (result.stdout + result.stderr).splitlines()
            if re.match(r"^E\d{4}\b", line.strip())
        ]
        assert not errors, f"cfn-lint in {region} reports {errors} for {rel}"
