# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The upgrade neutraliser covers every previous-release Delete that would destroy state.

An upgrade from a supported release (``SUPPORTED_FROM`` onward) renames or removes
every custom resource, and each old one's Delete then runs the old release's code.
``UpgradeNeutraliser`` in ``template.yaml`` shims the old functions behind them so that
those Deletes are answered without acting. This file holds that coverage, derived from
the templates rather than from a list:

* the snapshot of the released templates (``scripts/upgrade_source_releases.json``)
  covers every release from ``SUPPORTED_FROM`` to the newest one CHANGELOG.md records,
  and, where the tags are present, is what the tags say;
* the neutraliser's blocks in ``template.yaml`` (its targets, the role's logical-id
  condition, the pass-through list, the legacy buckets and its ordering) are what
  ``scripts/upgrade_neutraliser_targets.py`` computes;
* **every old custom resource the upgrade renames or removes is covered**: each of its
  backing functions is a target, and its Delete is passed to the old code only when
  its own identity is in ``PASS_DELETES``, so a shared logical id cannot carry a
  destructive Delete through;
* every pass-through entry names a custom resource the upgrade removes (never one it
  renames, whose successor has adopted the state), and holds in the snapshot;
* the rename list (``renames.yaml``'s ``neutralise``, when present) is covered: every
  core-stack entry's old function is a target, and no entry's ``from`` is passed;
* the premise the neutraliser relies on holds for every target in every supported
  release: a Python zip function with at most four layers, no code signing, a handler
  whose encoded form fits Lambda's limit, and a name the neutraliser finds;
* the neutraliser is ordered after every other root resource;
* no upgrade code calls ``DescribeStackResources``, which stops at 100 resources.
"""

from __future__ import annotations

import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "lib" / "idp_common_pkg"))

import upgrade_neutraliser_targets as unt  # noqa: E402

from idp_common.cfn import upgrade_shim  # noqa: E402

pytestmark = pytest.mark.unit

TEMPLATE = REPO / "template.yaml"
#: Every module that walks a stack or talks to CloudFormation for an upgrade.
UPGRADE_CODE = (
    "src/lambda/upgrade_neutraliser/index.py",
    "lib/idp_common_pkg/idp_common/cfn/upgrade_shim.py",
    "lib/idp_common_pkg/idp_common/cfn/custom_resource.py",
    "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py",
    "lib/idp_sdk/idp_sdk/_core/upgrade.py",
    "lib/idp_sdk/idp_sdk/operations/upgrade.py",
    "lib/idp_cli_pkg/idp_cli/upgrade.py",
    "scripts/upgrade_neutraliser_targets.py",
)


@pytest.fixture(scope="module")
def snapshot():
    return unt.load_snapshot()


@pytest.fixture(scope="module")
def current():
    return unt.read_tree(unt.working_tree_reader())


@pytest.fixture(scope="module")
def result(snapshot, current):
    return unt.classify(
        snapshot, current, unt.forget_old_renames(), unt.neutralise_list()
    )


@pytest.fixture(scope="module")
def neutraliser():
    template = unt.image_inventory.load_template("template.yaml")
    return template["Resources"][unt.NEUTRALISER]


def _role_statements():
    template = unt.image_inventory.load_template("template.yaml")
    function = template["Resources"][unt.NEUTRALISER_FUNCTION]
    out = []
    for policy in function["Properties"]["Policies"]:
        out.extend(policy["Statement"])
    return out


def _actions(statement):
    action = statement["Action"]
    return [action] if isinstance(action, str) else list(action)


# --- the snapshot ---------------------------------------------------------------------


def test_the_snapshot_covers_every_supported_release(snapshot):
    assert snapshot["supportedFrom"] == unt.SUPPORTED_FROM
    expected = unt.released_changelog_versions()
    assert expected, "CHANGELOG.md records no release; the walk read nothing"
    assert sorted(snapshot["releases"], key=unt.version_key) == expected, (
        "the snapshot of the released templates does not match the releases "
        "CHANGELOG.md records; refresh it with "
        "`python3 scripts/upgrade_neutraliser_targets.py --write` and then "
        "`--write-template`"
    )


def test_the_version_being_built_is_not_a_source_release(tmp_path):
    """Release preparation writes ``## [<VERSION>]`` before the tag exists, and the
    snapshot is read from tags, so the heading for the version the tree builds must
    not be asked for. A heading for any other version still is."""
    (tmp_path / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## [9.9.9]\n\n## [9.9.8]\n\n## [{unt.SUPPORTED_FROM}]\n",
        encoding="utf-8",
    )
    for stamp in ("9.9.9\n", "9.9.9.dev2\n", "9.9.9rc1\n"):
        (tmp_path / "VERSION").write_text(stamp, encoding="utf-8")
        assert unt.released_changelog_versions(tmp_path) == [
            unt.SUPPORTED_FROM,
            "9.9.8",
        ], stamp
    (tmp_path / "VERSION").write_text("9.9.10.dev1\n", encoding="utf-8")
    assert unt.released_changelog_versions(tmp_path) == [
        unt.SUPPORTED_FROM,
        "9.9.8",
        "9.9.9",
    ]


def _have_tags() -> bool:
    tags = subprocess.run(
        ["git", "tag", "--list", f"v{unt.SUPPORTED_FROM}"],
        cwd=REPO,
        capture_output=True,
        text=True,
    ).stdout.split()
    return bool(tags)


@pytest.mark.skipif(not _have_tags(), reason="this clone has no release tags")
def test_the_snapshot_is_what_the_tags_say(snapshot):
    rebuilt = unt.build_snapshot(sorted(snapshot["releases"], key=unt.version_key))
    assert json.loads(json.dumps(rebuilt, sort_keys=True)) == snapshot, (
        "the snapshot differs from the tagged templates; refresh it with "
        "`python3 scripts/upgrade_neutraliser_targets.py --write`"
    )


_ROOT_V1 = """\
Conditions:
  HasLayers: !Equals [a, a]
Globals:
  Function:
    Runtime: python3.12
Resources:
  Data:
    Type: AWS::S3::Bucket
    DeletionPolicy: Retain
  Backer:
    Type: AWS::Serverless::Function
    Properties:
      Handler: index.handler
      FunctionName: !Sub "${AWS::StackName}-backer"
      Layers: !If
        - HasLayers
        - - !Ref LayerA
          - !If [HasLayers, !Ref LayerB, !Ref AWS::NoValue]
          - !Ref AWS::NoValue
        - !Ref AWS::NoValue
  Other:
    Type: AWS::Lambda::Function
    Properties:
      Layers: !If [HasLayers, !Ref LayerA, !Ref AWS::NoValue]
  Build:
    Type: AWS::CodeBuild::Project
    Properties:
      Name: !Sub "${AWS::StackName}-build"
  Setup:
    Type: Custom::Setup
    Properties:
      ServiceToken: !GetAtt Backer.Arn
  OtherSetup:
    Type: AWS::CloudFormation::CustomResource
    Properties:
      ServiceToken: !GetAtt [Other, Arn]
"""

_ROOT_V2 = (
    _ROOT_V1
    + """\
  CHILDSTACK:
    Type: AWS::CloudFormation::Stack
    Properties:
      TemplateURL: ./nested/child/.aws-sam/packaged.yaml
      Parameters:
        Token: !GetAtt Backer.Arn
"""
)

_CHILD = """\
Parameters:
  Token:
    Type: String
Resources:
  Uses:
    Type: Custom::Child
    Properties:
      ServiceToken: !Ref Token
"""


from git_revisions import GitError  # noqa: E402
from tag_repository import drop_object, tagged_repo  # noqa: E402


def test_build_snapshot_reads_each_release_from_its_own_tag(tmp_path):
    """The tag walk behind the snapshot, over a repository built here.

    ``test_the_snapshot_is_what_the_tags_say`` runs it over this clone's own tags and
    skips without them, which a CI clone that fetches no tags does every time. This
    one owns its tags, so reading a release through ``git show``, following a nested
    stack, counting conditional layers and recording each release is exercised, and
    checked, in every clone."""
    repo = tagged_repo(
        tmp_path,
        [
            (["v0.5.15"], {"template.yaml": _ROOT_V1}),
            (["v0.5.16"], {"template.yaml": _ROOT_V1}),
            (
                ["v0.6.0", "v0.10.0"],
                {"template.yaml": _ROOT_V2, "nested/child/template.yaml": _CHILD},
            ),
            (["v0.7.0-rc1"], {}),
        ],
    )

    # At or after SUPPORTED_FROM, release tags only, in numeric order.
    versions = unt.release_tags(repo)
    assert versions == ["0.5.16", "0.6.0", "0.10.0"]

    # The release the tree builds is not a source release, tagged or not.
    (repo / "VERSION").write_text("0.10.0\n", encoding="utf-8")
    assert unt.release_tags(repo) == ["0.5.16", "0.6.0"]
    (repo / "VERSION").unlink()

    # A path the tag does not hold reads as absent rather than raising.
    assert unt.tag_reader("v0.5.16", repo)("nested/child/template.yaml") is None
    assert unt.tag_reader("v0.6.0", repo)("nested/child/template.yaml") == _CHILD

    built = unt.build_snapshot(versions, repo)
    assert built["supportedFrom"] == unt.SUPPORTED_FROM
    assert list(built["releases"]) == versions
    old, new = built["releases"]["0.5.16"], built["releases"]["0.6.0"]

    assert old["nestedStacks"] == []
    assert new["nestedStacks"] == ["CHILDSTACK"]
    assert set(old["customResources"]) == {"OtherSetup", "Setup"}
    # The child's ServiceToken is a parameter, resolved to the parent's function.
    assert new["customResources"]["CHILDSTACK/Uses"] == {
        "type": "Custom::Child",
        "backers": ["Backer"],
    }
    assert new["backingFunctions"]["Backer"] == {
        "package": "Zip",
        "runtime": "python3.12",  # from Globals, for a Serverless function
        "layers": 2,  # the widest branch, with AWS::NoValue items not counted
        "codeSigning": False,
        "handler": "index.handler",
        "functionName": "${AWS::StackName}-backer",
        "nameHasStackPrefix": True,
    }
    other = new["backingFunctions"]["Other"]
    assert (other["runtime"], other["layers"], other["functionName"]) == (
        None,  # Globals applies to Serverless functions only
        1,
        None,
    )
    assert new["rootBuckets"] == {"Data": "Retain"}
    assert new["buildProjects"] == {
        "Build": {
            "name": "${AWS::StackName}-build",
            "nameHasStackPrefix": True,
            "defaultLogGroup": True,
        }
    }


def _absent_child_repo(tmp_path: Path) -> Path:
    return tagged_repo(
        tmp_path,
        [
            (["v0.5.16"], {"template.yaml": _ROOT_V1}),
            (
                ["v0.6.0"],
                {"template.yaml": _ROOT_V2, "nested/child/template.yaml": _CHILD},
            ),
        ],
    )


def test_a_tag_whose_commit_is_missing_is_not_read_as_an_absent_path(tmp_path):
    """``git show <tag>:<path>`` on a tag whose commit the clone lacks reports the
    path as not in the tag, which ``tag_reader`` used to return as None (#2758)."""
    repo = _absent_child_repo(tmp_path)
    drop_object(repo, "v0.6.0^{commit}")
    with pytest.raises(GitError, match=r"v0\.6\.0\^\{commit\}"):
        unt.tag_reader("v0.6.0", repo)("nested/child/template.yaml")
    with pytest.raises(GitError, match=r"v0\.6\.0"):
        unt.build_snapshot(["0.5.16", "0.6.0"], repo)
    # The release whose objects are present still reads, absences included.
    assert unt.tag_reader("v0.5.16", repo)("nested/child/template.yaml") is None
    assert unt.tag_reader("v0.5.16", repo)("template.yaml") == _ROOT_V1


def test_a_listed_path_whose_blob_is_missing_is_not_read_as_absent(tmp_path):
    repo = _absent_child_repo(tmp_path)
    drop_object(repo, "v0.6.0:nested/child/template.yaml")
    with pytest.raises(GitError, match=r"`git show v0\.6\.0:"):
        unt.tag_reader("v0.6.0", repo)("nested/child/template.yaml")
    assert unt.tag_reader("v0.6.0", repo)("nested/other/template.yaml") is None


@pytest.mark.parametrize("name", ["caf\u00e9", 'a"b', "with space"])
def test_a_path_git_would_quote_is_read_not_reported_absent(tmp_path, name):
    """``ls-tree`` quotes a non-ASCII name or one holding ``"`` unless ``-z`` is
    passed, and the quoted name never equals the path asked for."""
    path = f"nested/{name}/template.yaml"
    repo = tagged_repo(tmp_path, [(["v0.5.16"], {path: _CHILD})])
    assert unt.tag_reader("v0.5.16", repo)(path) == _CHILD


def test_the_snapshot_reads_the_tree(snapshot):
    """Non-vacuity: every release has custom resources in the root and nested stacks,
    including the cross-stack ServiceToken the pattern stack's configuration uses."""
    for version, record in snapshot["releases"].items():
        crs = record["customResources"]
        assert len(crs) > 20, version
        assert any("/" in cr for cr in crs), f"{version}: no nested custom resource"
        # Renamed with the G2 suffix in 0.7.0, when its function became an image.
        schema = [
            crs[cr]
            for cr in (
                "PATTERNSTACK/UpdateSchemaConfig",
                "PATTERNSTACK/UpdateSchemaConfigG2",
            )
            if cr in crs
        ]
        assert [s["backers"] for s in schema] == [["UpdateConfigurationFunction"]], (
            version
        )


# --- the template ------------------------------------------------------------------------


def test_the_template_blocks_are_what_the_releases_say(result, current):
    text = TEMPLATE.read_text(encoding="utf-8")
    found = unt.template_blocks(text)
    expected = unt.render_blocks(result, current)
    assert set(found) == set(unt.BLOCKS), sorted(set(unt.BLOCKS) ^ set(found))
    stale = sorted(name for name in expected if found[name] != expected[name])
    assert not stale, (
        f"the upgrade-neutraliser blocks {stale} in template.yaml are stale; run "
        "`python3 scripts/upgrade_neutraliser_targets.py --write-template`"
    )


def test_the_template_targets_and_the_role_condition_agree(neutraliser):
    targets = neutraliser["Properties"]["Targets"]
    statement = next(
        s
        for s in _role_statements()
        if "lambda:UpdateFunctionConfiguration" in _actions(s)
    )
    listed = statement["Condition"]["StringEquals"][
        "aws:ResourceTag/aws:cloudformation:logical-id"
    ]
    assert sorted(listed) == unt.target_logical_ids(targets)


# --- coverage -----------------------------------------------------------------------------


def test_every_old_custom_resource_that_receives_a_delete_is_covered(
    result, neutraliser
):
    props = neutraliser["Properties"]
    targets = set(props["Targets"])
    passed = set(props["PassDeleteLogicalIds"])
    uncovered, carried = [], []
    for cr, cls in result.classes.items():
        if cls == "kept":
            continue
        # The backers of the releases whose upgrade changes it; a release that keeps
        # it (an image still an image) sends no Delete, so its backer is no target.
        missing = [b for b in result.changed_backers[cr] if b not in targets]
        if missing:
            uncovered.append(f"{cr} ({cls}) <- {missing}")
        if cr.rsplit("/", 1)[-1] in passed and cr not in unt.PASS_DELETES:
            carried.append(cr)
    assert not uncovered, (
        "these old custom resources receive a Delete from the previous release's "
        f"code during an upgrade, and the neutraliser does not shim it: {uncovered}"
    )
    assert not carried, (
        "these old custom resources share a logical id with a pass-through entry, "
        "so their old Delete would run; list each in PASS_DELETES with its own "
        f"reason, or rename the entry: {carried}"
    )


def test_the_universe_is_not_empty(result):
    counts = {c: sum(1 for v in result.classes.values() if v == c) for c in unt.CLASSES}
    assert counts["removed"] >= 5, counts
    assert counts["removed"] + counts["renamed"] + counts["token-changes"] > 40, counts


def test_every_pass_delete_names_a_removed_custom_resource(result):
    bad = {
        cr: result.classes.get(cr, "not in any supported release")
        for cr in unt.PASS_DELETES
        if result.classes.get(cr) != "removed"
    }
    assert not bad, (
        "a pass-through entry must name an old custom resource this release removes; "
        "a renamed one's successor has adopted the state its old Delete would "
        f"destroy: {bad}"
    )
    for cr, reason in unt.PASS_DELETES.items():
        assert len(reason) > 40, f"{cr}: give the reason its old Delete may run"


def test_the_repository_the_old_cleanup_empties_cannot_be_the_new_one():
    """``PATTERNSTACK/EcrRepositoryCleanup``'s old Delete empties the repository its
    ``RepositoryName`` names, which in every supported release is the pattern
    stack's ``!Ref ECRRepository``, a repository with a generated name. That is safe
    only while the repository this release's functions pull from is a different
    one. The new ``ImageRepository`` is created during the update, while the old
    repository still exists, and ECR names are unique per account and Region, so a
    generated name cannot coincide with the old one; an explicit ``RepositoryName``
    could, and so could another core template keeping a repository of its own."""
    root = unt.REPO_ROOT
    paths = ["template.yaml"] + sorted(
        str(p.relative_to(root))
        for pattern in ("nested/*/template.yaml", "patterns/*/template.yaml")
        for p in root.glob(pattern)
    )
    assert len(paths) > 5, paths
    found = {}
    for path in paths:
        template = unt.image_inventory.load_template(path)
        for lid, res in (template.get("Resources") or {}).items():
            if res.get("Type") == "AWS::ECR::Repository":
                found[f"{path}:{lid}"] = res.get("Properties", {})
    assert set(found) == {"template.yaml:ImageRepository"}, found
    assert "RepositoryName" not in found["template.yaml:ImageRepository"]


def test_the_rename_list_is_covered(neutraliser, current, result, snapshot):
    """Every core-stack ``neutralise`` entry of ``renames.yaml`` is covered, and its
    ``oldFunction`` is checked against the releases rather than the current tree: for
    a resource a supported release declared, it must be the function that release's
    template backs the resource with (``CustomerManagedKmsKeyCheckFunction`` exists in
    no current template), in every release that declares the resource. Feature-stack
    entries (``stack: null``) are stacks of their own that a main-stack update does
    not reach; each extension template's own neutraliser covers them
    (``scripts/feature_upgrade_neutraliser.py``, checked by
    ``test_feature_stack_host_contract.py::test_every_feature_neutralise_entry_is_a_target_of_its_templates_neutraliser``)."""
    entries = unt.neutralise_list()
    assert entries is not None, "renames.yaml has no neutralise list"
    assert entries, "the neutralise list is empty; the walk read nothing"
    props = neutraliser["Properties"]
    targets = set(props["Targets"])
    passed = set(props["PassDeleteLogicalIds"])
    released = set(result.classes)
    missing, carried, wrong, unknown = [], [], [], []
    core = [e for e in entries if e.get("stack") is not None]
    assert core, "no core-stack entry; the filter reads nothing"
    for entry in core:
        old = unt.old_function_identity(entry, current)
        renamed = unt.identity(str(entry["stack"]), str(entry["from"]))
        if entry["from"] in passed:
            carried.append(entry["from"])
        if old not in targets:
            missing.append(f"{renamed} <- {old}")
        if renamed in released:
            for version, record in snapshot["releases"].items():
                body = record["customResources"].get(renamed)
                if body and body["backers"] != [old]:
                    wrong.append(
                        f"{renamed} in {version}: {body['backers']}, not {old}"
                    )
        elif renamed not in current.custom_resources and (
            unt.identity(str(entry["stack"]), str(entry["to"]))
            not in current.custom_resources
        ):
            unknown.append(renamed)
    assert not missing, (
        f"renamed resources whose old function is not a target: {missing}"
    )
    assert not carried, f"renamed resources whose old Delete would be passed: {carried}"
    assert not wrong, f"oldFunction is not what the release backs it with: {wrong}"
    assert not unknown, f"rename entries naming nothing released or current: {unknown}"


def test_every_released_rename_is_in_the_neutralise_list(result, current):
    """The other direction: each custom resource a supported release declared and this
    release renames appears in the list with the right new name."""
    entries = {
        unt.identity(str(e["stack"]), str(e["from"])): str(e["to"])
        for e in unt.neutralise_list() or []
        if e.get("stack") is not None
    }
    renamed = [cr for cr, cls in result.classes.items() if cls == "renamed"]
    assert renamed, "nothing is renamed; the classification read nothing"
    absent = [cr for cr in renamed if cr not in entries]
    assert not absent, f"renamed but not in the neutralise list: {absent}"


def test_a_template_that_renames_custom_resources_carries_the_neutraliser(neutraliser):
    """Without the neutraliser, an upgrade runs the previous release's destructive
    Deletes for every renamed custom resource, so a release that renames any must
    keep it, ordered and pointing at its function."""
    if not (unt.forget_old_renames() or unt.neutralise_list()):
        pytest.skip("this release renames no custom resource")
    assert neutraliser["Type"] == "Custom::IdpUpgradeNeutraliser"
    token = neutraliser["Properties"]["ServiceToken"]
    assert token in (
        {"!GetAtt": f"{unt.NEUTRALISER_FUNCTION}.Arn"},
        {"Fn::GetAtt": [unt.NEUTRALISER_FUNCTION, "Arn"]},
    ), token
    assert neutraliser["DependsOn"] and neutraliser["Properties"]["Targets"]


def test_no_target_is_a_zip_function_this_release_declares(result, neutraliser):
    assert result.current_zip, "the walk found no zip function (the bootstrap is one)"
    overlap = set(neutraliser["Properties"]["Targets"]) & set(result.current_zip)
    assert not overlap, f"these would shim a current function: {overlap}"


# --- the premise -----------------------------------------------------------------------------


def test_every_target_can_carry_the_shim_in_every_supported_release(snapshot, result):
    problems = []
    for version, record in snapshot["releases"].items():
        for ident, fn in record["backingFunctions"].items():
            if ident not in result.targets or fn["package"] != "Zip":
                continue
            where = f"{version} {ident}"
            if not str(fn["runtime"] or "").startswith("python3."):
                problems.append(f"{where}: runtime {fn['runtime']}")
            if fn["layers"] > 4:
                problems.append(f"{where}: {fn['layers']} layers")
            if fn["codeSigning"]:
                problems.append(f"{where}: code signing")
            handler = fn["handler"] or ""
            encoded = f"{upgrade_shim.MODULE}.{upgrade_shim.encode(handler)}"
            if not handler or len(encoded) > 128:
                problems.append(
                    f"{where}: shimmed handler of {len(encoded)} characters"
                )
            if not fn["nameHasStackPrefix"]:
                problems.append(f"{where}: FunctionName {fn['functionName']} hides it")
    assert not problems, problems


# --- ordering -------------------------------------------------------------------------------


def test_the_neutraliser_waits_for_every_other_root_resource(current, neutraliser):
    depends = set(neutraliser["DependsOn"])
    order = set()
    for item in neutraliser["Properties"]["OrderAfter"]:
        condition, then, otherwise = item["!If"]
        assert otherwise == {"!Ref": "AWS::NoValue"}
        order.add(then["!Ref"])
        assert current.root_resources[then["!Ref"]] == condition
    implied = unt.already_ordered(current)
    key = {
        lid
        for lid, cond in current.root_resources.items()
        if cond == unt.STACK_KEY_CONDITION
    }
    every = set(current.root_resources) - {unt.NEUTRALISER}
    assert every - depends - order - implied - key == set()
    assert not {lid for lid in depends if current.root_resources[lid]}, (
        "DependsOn names a conditional resource, which CloudFormation refuses when "
        "the condition is false"
    )
    assert (
        unt.NEUTRALISER_FUNCTION in implied
        and "UpgradeNeutraliserFunctionLogGroup" in implied
    )
    # The key itself is waited for through the log group's KmsKeyId.
    assert "CustomerManagedEncryptionKey" in implied


def test_the_ordering_rule_reaches_a_new_resource(current, result):
    """Mutation: a resource added to the template appears in the computed ordering."""
    probe = copy.deepcopy(current)
    probe.root_resources["ZzProbeQueue"] = None
    probe.root_resources["ZzProbeTopic"] = "IsWorkflowsEnabled"
    depends, order = unt.ordering(probe)
    assert "ZzProbeQueue" in depends
    assert ("IsWorkflowsEnabled", "ZzProbeTopic") in order


# --- the role -------------------------------------------------------------------------------


def test_the_role_grants_only_what_the_neutraliser_calls():
    granted = set()
    for statement in _role_statements():
        if statement["Effect"] == "Allow":
            granted.update(_actions(statement))
    assert granted == {
        "cloudformation:DescribeStacks",
        "cloudformation:ListStackResources",
        "lambda:ListFunctions",
        "lambda:ListTags",
        "lambda:GetFunctionConfiguration",
        "lambda:GetFunctionCodeSigningConfig",
        "lambda:UpdateFunctionConfiguration",
        "lambda:InvokeFunction",
        "lambda:GetCodeSigningConfig",
        "lambda:PublishLayerVersion",
        "lambda:ListLayerVersions",
        "lambda:DeleteLayerVersion",
        "lambda:GetLayerVersion",
        "s3:ListBucketVersions",
        "s3:DeleteObjectVersion",
        "logs:DeleteLogGroup",
        # Whether a group it may not delete exists, before it reports it (#2796).
        "logs:DescribeLogGroups",
        "sns:Publish",
        "kms:GenerateDataKey",
        "kms:Decrypt",
    }
    for statement in _role_statements():
        if "lambda:UpdateFunctionConfiguration" in _actions(statement):
            condition = statement["Condition"]
            assert set(condition) == {"StringLike", "StringEquals"}
            assert set(condition["StringLike"]) == {
                "aws:ResourceTag/aws:cloudformation:stack-id"
            }
        if statement["Resource"] == "*":
            assert set(_actions(statement)) <= {
                "lambda:ListFunctions",
                "lambda:GetLayerVersion",
            }


def test_the_log_group_existence_check_is_scoped_to_this_accounts_log_groups():
    """DescribeLogGroups cannot name individual groups; it is held to this account's
    and Region's log groups, never ``*``."""
    statements = [
        s for s in _role_statements() if "logs:DescribeLogGroups" in _actions(s)
    ]
    assert len(statements) == 1, statements
    (statement,) = statements
    assert statement["Effect"] == "Allow"
    assert _actions(statement) == ["logs:DescribeLogGroups"]
    assert statement["Resource"] == {
        "!Sub": "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}"
        ":log-group:*"
    }


def test_the_legacy_bucket_grant_names_each_legacy_bucket(neutraliser):
    resources = []
    for statement in _role_statements():
        if "s3:DeleteObjectVersion" in _actions(statement):
            resources = [r["!Sub"] for r in statement["Resource"]]
    for lid in neutraliser["Properties"]["LegacyCleanup"]:
        assert any(f"-{lid.lower()}-" in r for r in resources), lid


def test_the_log_group_grant_names_exactly_the_legacy_projects_groups():
    """DeleteLogGroup on each LegacyBuildProjects project's group, in both ARN forms,
    and nothing broader: no pattern that a stack whose name merely starts with this
    one's would also match."""
    statements = [s for s in _role_statements() if "logs:DeleteLogGroup" in _actions(s)]
    assert len(statements) == 1, statements
    (statement,) = statements
    assert statement["Effect"] == "Allow"
    assert _actions(statement) == ["logs:DeleteLogGroup"]
    prefix = "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:"
    assert sorted(r["!Sub"] for r in statement["Resource"]) == sorted(
        prefix + name + suffix
        for name in (
            "/aws/codebuild/${AWS::StackName}-PATTERNSTACK-*-docker-build",
            "/aws/codebuild/${AWS::StackName}-webui-build",
        )
        for suffix in ("", ":*")
    )


def test_a_nested_projects_group_pattern_names_each_nesting_level():
    snapshot = {
        "releases": {
            "1": {
                "buildProjects": {
                    "A/B/P": _project("${AWS::StackName}-build", True, True),
                    "R": _project("${AWS::StackName}-ui", True, True),
                }
            }
        }
    }
    assert unt.build_log_group_names(snapshot, ["A/B/P", "R"]) == [
        "/aws/codebuild/${AWS::StackName}-A-*-B-*-build",
        "/aws/codebuild/${AWS::StackName}-ui",
    ]
    snapshot["releases"]["1"]["buildProjects"]["X"] = _project("fixed", False, True)
    with pytest.raises(unt.TargetError):
        unt.build_log_group_names(snapshot, ["X"])


# --- the CodeBuild projects of older releases ---------------------------------------------------


def test_the_legacy_build_projects_are_what_the_releases_say(result, current, snapshot):
    """Non-vacuity and the scoping premise, against the released templates: the UI and
    unified-pattern projects wrote CodeBuild's own group before 0.6.15 and were named
    from the stack's name in every release; the multi-document project's name was
    generated, so it is left to the operator. This release declares no build project."""
    assert current.build_projects == {}
    assert result.legacy_build_projects == [
        "PATTERNSTACK/DockerBuildProject",
        "UICodeBuildProject",
    ]
    assert result.unscoped_build_projects == [
        "MULTIDOCDISCOVERYSTACK/DockerBuildProject"
    ]
    for ident in result.legacy_build_projects:
        records = [
            r["buildProjects"][ident]
            for r in snapshot["releases"].values()
            if ident in r.get("buildProjects", {})
        ]
        assert records, ident
        assert all(
            p["name"].startswith("${AWS::StackName}-") and p["nameHasStackPrefix"]
            for p in records
        ), ident
        assert any(p["defaultLogGroup"] for p in records), ident


def _release(projects):
    return {"customResources": {}, "backingFunctions": {}, "buildProjects": projects}


def _project(name, prefixed, default):
    return {"name": name, "nameHasStackPrefix": prefixed, "defaultLogGroup": default}


def _fn(package):
    return {"package": package}


def test_a_custom_resource_is_classified_per_release_by_its_backers_package():
    """An image backer that is still an image is updated in place under the same ARN,
    so a custom resource every release backs that way is kept; one an older release
    backs with a zip function changes its ServiceToken, and only that release's
    backers become targets."""
    snapshot = {
        "releases": {
            "0.6.0": {
                "customResources": {
                    "Converted": {"backers": ["OldZip"]},
                    "ZipKept": {"backers": ["Boot"]},
                },
                "backingFunctions": {"OldZip": _fn("Zip"), "Boot": _fn("Zip")},
            },
            "0.7.0": {
                "customResources": {
                    "Converted": {"backers": ["NewImage"]},
                    "ImageOnly": {"backers": ["NewImage"]},
                    "ZipKept": {"backers": ["Boot"]},
                },
                "backingFunctions": {"NewImage": _fn("Image"), "Boot": _fn("Zip")},
            },
        }
    }
    current = unt.Tree()
    image = unt.Function("Image", None, 0, False, None)
    current.functions["NewImage"] = image
    current.functions["Boot"] = unt.Function("Zip", "python3.12", 0, False, "i.h")
    for cr in ("Converted", "ImageOnly"):
        current.custom_resources[cr] = ["NewImage"]
    current.custom_resources["ZipKept"] = ["Boot"]
    result = unt.classify(snapshot, current, {})
    assert result.classes == {
        "Converted": "token-changes",
        "ImageOnly": "kept",
        "ZipKept": "kept",
    }
    assert result.targets == ["OldZip"]
    assert result.changed_backers == {
        "Converted": ["OldZip"],
        "ImageOnly": [],
        "ZipKept": [],
    }
    # An image backer that becomes a zip changes the ServiceToken too.
    current.functions["NewImage"] = unt.Function("Zip", "python3.12", 0, False, "i.h")
    assert unt.classify(snapshot, current, {}).classes["ImageOnly"] == "token-changes"


def test_a_changed_function_name_changes_the_service_token():
    """A fixed FunctionName that differs between a release and this one replaces the
    function on upgrade, so its ARN and the custom resource's ServiceToken change even
    though the logical id and the package type are the same (#2898)."""
    old = _fn("Image")
    old["functionName"] = "${AWS::StackName}-manager"
    snapshot = {
        "releases": {
            "0.7.0": {
                "customResources": {"Renamed": {"backers": ["Manager"]}},
                "backingFunctions": {"Manager": old},
            }
        }
    }
    current = unt.Tree()
    current.custom_resources["Renamed"] = ["Manager"]
    current.functions["Manager"] = unt.Function(
        "Image", None, 0, False, None, name="${AWS::StackName}-manager"
    )
    assert unt.classify(snapshot, current, {}).classes == {"Renamed": "kept"}
    current.functions["Manager"] = unt.Function(
        "Image", None, 0, False, None, name="${AWS::StackName}-manager-v2"
    )
    result = unt.classify(snapshot, current, {})
    assert result.classes == {"Renamed": "token-changes"}
    assert result.changed_backers == {"Renamed": ["Manager"]}


def test_a_build_project_is_classified_by_its_name_and_logs_in_every_release():
    snapshot = {
        "releases": {
            "0.1.0": _release(
                {
                    "Named": _project("${AWS::StackName}-a", True, True),
                    "OwnGroupAlways": _project("${AWS::StackName}-b", True, False),
                    "Generated": _project(None, False, True),
                    "NamedLater": _project(None, False, True),
                    "Kept": _project("${AWS::StackName}-k", True, True),
                }
            ),
            "0.2.0": _release(
                {
                    "Named": _project("${AWS::StackName}-a", True, False),
                    "NamedLater": _project("${AWS::StackName}-c", True, False),
                }
            ),
        }
    }
    current = unt.Tree()
    current.build_projects["Kept"] = unt.BuildProject("${AWS::StackName}-k", True, True)
    result = unt.classify(snapshot, current, {})
    assert result.legacy_build_projects == ["Named"]
    assert result.unscoped_build_projects == ["Generated", "NamedLater"]


@pytest.mark.parametrize(
    "props, expected",
    [
        ({}, (None, False, True)),
        ({"Name": {"Sub": "${AWS::StackName}-x"}}, ("${AWS::StackName}-x", True, True)),
        ({"Name": "fixed"}, ('"fixed"', False, True)),
        (
            {"LogsConfig": {"CloudWatchLogs": {"Status": "ENABLED", "GroupName": "g"}}},
            (None, False, False),
        ),
        (
            {"LogsConfig": {"CloudWatchLogs": {"Status": "DISABLED"}}},
            (None, False, False),
        ),
        ({"LogsConfig": {"S3Logs": {"Status": "ENABLED"}}}, (None, False, True)),
    ],
)
def test_reading_one_build_project(props, expected):
    project = unt._build_project(props, {"AWS::StackName"})
    assert (
        project.name,
        project.name_has_stack_prefix,
        project.default_log_group,
    ) == expected


# --- no truncated resource lists ------------------------------------------------------------


@pytest.mark.parametrize("path", UPGRADE_CODE)
def test_no_upgrade_code_calls_describe_stack_resources(path):
    source = REPO / path
    assert source.is_file(), f"{path} is gone; update UPGRADE_CODE"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("describe_stack_resources", "describe_stack_resource")
    ]
    assert not calls, f"{path}:{calls} calls DescribeStackResources, which stops at 100"


def test_every_name_the_neutraliser_resources_refer_to_is_declared():
    """A rename elsewhere in the template (``GetLowercase`` to ``GetLowercaseG2``)
    must reach the neutraliser's hand-written properties too: every ``Ref``,
    ``GetAtt`` and ``Sub`` name in its three resources is a declared resource,
    parameter or condition, or a pseudo-parameter."""
    template = unt.image_inventory.load_template("template.yaml")
    known = (
        set(template["Resources"])
        | set(template.get("Parameters") or {})
        | set(template.get("Conditions") or {})
    )
    for lid in (
        unt.NEUTRALISER,
        unt.NEUTRALISER_FUNCTION,
        "UpgradeNeutraliserFunctionLogGroup",
    ):
        body = template["Resources"][lid]
        dangling = sorted(
            n
            for n in unt.references(body)
            if n not in known and not n.startswith("AWS::")
        )
        assert not dangling, (
            f"{lid} names what the template does not declare: {dangling}"
        )
