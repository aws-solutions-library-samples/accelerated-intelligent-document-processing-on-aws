# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deleting reporting rows is granted the versioned S3 actions, on the row folders only.

The reporting bucket is versioned, so deleting a Test Studio run's reporting rows
deletes every version and delete marker of each object
(``idp_common.reporting.document_objects.delete_every_version``). That issues
``ListObjectVersions``, which needs ``s3:ListBucketVersions``, and ``DeleteObjects``
with a ``VersionId``, which needs ``s3:DeleteObjectVersion``. SAM's
``S3CrudPolicy`` and the existing statements grant neither, and ``DeleteObjects``
reports a refused version in its response with HTTP 200, so a missing grant shows up
only as a run whose rows stay recoverable.

The grants are limited to the folders that hold per-document rows
(``REPORTING_ROW_FOLDERS``), so the Athena query-result folders and anything an
extension writes elsewhere in the bucket are out of reach. These tests read that
tuple from the module source and hold the Delete Tests resolver's grant equal to it,
and the writer's grant equal to the folders of every ``legacy_key`` it passes, read
from ``save_reporting_data.py``. The metering hour migration's grant is held to the
old ``metering/date=X/`` layout, with a deny on the hour-partitioned copies.
The partition-projection check at the end holds every Glue table in the templates to
an open-ended date range.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Dict, List, Set

import yaml

_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "template.yaml"
API_RESOLVERS = REPO_ROOT / "nested" / "api-resolvers" / "template.yaml"
DOCUMENT_OBJECTS = (
    REPO_ROOT / "lib/idp_common_pkg/idp_common/reporting/document_objects.py"
)

SAVE_REPORTING_DATA = (
    REPO_ROOT / "lib/idp_common_pkg/idp_common/reporting/save_reporting_data.py"
)


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


def _resources(path: Path) -> Dict[str, Any]:
    return (yaml.load(path.read_text(), Loader=_CfnLoader) or {})["Resources"]


def _row_folders() -> Set[str]:
    tree = ast.parse(DOCUMENT_OBJECTS.read_text())
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "REPORTING_ROW_FOLDERS"
                for t in node.targets
            )
            and isinstance(node.value, ast.Tuple)
        ):
            return {
                e.value
                for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            }
    raise AssertionError("REPORTING_ROW_FOLDERS is not a tuple in document_objects.py")


def _leading_text(value: ast.expr, names: Dict[str, ast.expr]) -> str:
    """The literal text a string or f-string starts with, following one name."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    if isinstance(value, ast.JoinedStr) and value.values:
        first = value.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
        if (
            isinstance(first, ast.FormattedValue)
            and isinstance(first.value, ast.Name)
            and first.value.id in names
        ):
            return _leading_text(names[first.value.id], {})
    return ""


def _writer_folders() -> Set[str]:
    """The folders of every ``legacy_key`` the writer passes, from its source.

    Each is an object the writer deletes, with every version, after writing the
    same rows under the current name, so its role needs the versioned grants
    there. A ``legacy_key`` whose folder cannot be read from the source fails,
    so a new site is not missed.
    """
    tree = ast.parse(SAVE_REPORTING_DATA.read_text())
    names: Dict[str, ast.expr] = {}
    values: List[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if target.id == "legacy_key":
                        values.append(node.value)
                    else:
                        names[target.id] = node.value
        elif isinstance(node, ast.keyword) and node.arg == "legacy_key":
            values.append(node.value)
    folders: Set[str] = set()
    for value in values:
        if isinstance(value, ast.Constant) and value.value is None:
            continue
        if isinstance(value, ast.Name) and value.id == "legacy_key":
            continue
        text = _leading_text(value, names)
        assert "/" in text, f"no folder in legacy_key at line {value.lineno}"
        folders.add(text.split("/", 1)[0] + "/")
    assert folders, "no legacy_key site found in save_reporting_data.py"
    return folders


def _statements(function: Dict[str, Any]) -> List[Dict[str, Any]]:
    found = []
    for entry in function["Properties"].get("Policies") or []:
        if isinstance(entry, dict):
            for statement in entry.get("Statement") or []:
                if isinstance(statement, dict) and statement.get("Effect") == "Allow":
                    found.append(statement)
    return found


def _actions(statement: Dict[str, Any]) -> List[str]:
    action = statement.get("Action") or []
    return [action] if isinstance(action, str) else list(action)


def _sub_text(value: Any) -> str:
    """The format string of a ``!Sub``, in either of its forms."""
    sub = value["Fn::Sub"]
    return sub if isinstance(sub, str) else sub[0]


def _version_grants(function: Dict[str, Any]):
    """The folders ``s3:DeleteObjectVersion`` and ``s3:ListBucketVersions`` reach."""
    delete_folders: Set[str] = set()
    list_folders: Set[str] = set()
    for statement in _statements(function):
        actions = _actions(statement)
        resources = statement["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        if "s3:DeleteObjectVersion" in actions:
            assert actions == ["s3:DeleteObjectVersion"], actions
            for resource in resources:
                text = _sub_text(resource)
                folder = text.split("}/", 1)[1]
                assert folder.endswith("/*"), text
                delete_folders.add(folder[:-1])
        if "s3:ListBucketVersions" in actions:
            assert actions == ["s3:ListBucketVersions"], actions
            prefixes = statement["Condition"]["StringLike"]["s3:prefix"]
            prefixes = prefixes if isinstance(prefixes, list) else [prefixes]
            for prefix in prefixes:
                assert prefix.endswith("/*"), prefix
                list_folders.add(prefix[:-1])
            for resource in resources:
                assert not _sub_text(resource).endswith("/*")
    return delete_folders, list_folders


def test_the_delete_tests_resolver_may_delete_every_version_of_row_objects():
    function = _resources(API_RESOLVERS)["DeleteTestsResolverFunction"]
    delete_folders, list_folders = _version_grants(function)
    assert delete_folders == _row_folders()
    assert list_folders == _row_folders()


def test_the_row_folders_exclude_the_query_result_folders():
    folders = _row_folders()
    assert not {"athena-results/", "athena_query_results/"} & folders
    assert all(f.endswith("/") and "*" not in f for f in folders)


def test_the_writer_may_delete_every_version_of_an_earlier_name():
    function = _resources(TEMPLATE)["SaveReportingDataFunctionV2"]
    delete_folders, list_folders = _version_grants(function)
    assert delete_folders == _writer_folders()
    assert list_folders == _writer_folders()
    assert _writer_folders() <= _row_folders()


def test_no_reporting_table_has_a_fixed_end_date():
    """A fixed end in ``projection.date.range`` hides every row dated after it."""
    checked = 0
    for path in (TEMPLATE, API_RESOLVERS):
        for name, resource in _resources(path).items():
            if resource.get("Type") != "AWS::Glue::Table":
                continue
            parameters = resource["Properties"]["TableInput"].get("Parameters") or {}
            value = parameters.get("projection.date.range")
            if value is None:
                continue
            checked += 1
            end = value.split(",")[1].strip()
            assert end.startswith("NOW"), f"{name}: {value}"
    assert checked, "no Glue table with a projected date range was found"


def _old_layout_version_grants(function: Dict[str, Any]):
    """What the versioned actions reach in the migration role, by effect."""
    reach: Dict[str, List[str]] = {}
    for entry in function["Properties"].get("Policies") or []:
        if not isinstance(entry, dict):
            continue
        for statement in entry.get("Statement") or []:
            actions = _actions(statement)
            for action in ("s3:DeleteObjectVersion", "s3:ListBucketVersions"):
                if action not in actions:
                    continue
                assert actions == [action], actions
                label = f"{statement['Effect']} {action}"
                if action == "s3:ListBucketVersions":
                    prefixes = statement["Condition"]["StringLike"]["s3:prefix"]
                    reach.setdefault(label, []).extend(
                        prefixes if isinstance(prefixes, list) else [prefixes]
                    )
                    continue
                resources = statement["Resource"]
                for resource in (
                    resources if isinstance(resources, list) else [resources]
                ):
                    reach.setdefault(label, []).append(
                        _sub_text(resource).split("}/", 1)[1]
                    )
    return reach


def test_the_metering_migration_may_delete_every_version_of_old_layout_files_only():
    """The migration deletes a moved original by version id, and only the original.

    An IAM ``*`` also matches ``/``, so ``metering/date=*`` alone would reach the
    hour-partitioned copies as well; the Deny is what keeps them out of reach.
    The keys are checked with ``fnmatch``, whose ``*`` matches ``/`` the same way.
    """
    from fnmatch import fnmatchcase

    function = _resources(TEMPLATE)["MeteringHourMigrationFunction"]
    reach = _old_layout_version_grants(function)
    assert reach == {
        "Allow s3:ListBucketVersions": ["metering/", "metering/date=*"],
        "Allow s3:DeleteObjectVersion": ["metering/date=*"],
        "Deny s3:DeleteObjectVersion": ["metering/date=*/hour=*"],
    }
    old = "metering/date=2026-12-24/0f3c2a.parquet"
    new = "metering/date=2026-12-24/hour=07/0f3c2a.parquet"
    allowed, denied = "metering/date=*", "metering/date=*/hour=*"
    assert fnmatchcase(old, allowed) and not fnmatchcase(old, denied)
    assert fnmatchcase(new, allowed) and fnmatchcase(new, denied)
    assert old.startswith(tuple(_row_folders()))
