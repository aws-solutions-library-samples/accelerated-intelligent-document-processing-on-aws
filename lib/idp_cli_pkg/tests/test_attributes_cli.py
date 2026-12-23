# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp-cli attributes`` (#1851): every command is a thin call into the SDK."""

import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from idp_cli.cli import cli

pytestmark = pytest.mark.unit


def test_indexed_keys_shows_and_sets_through_the_sdk():
    with patch("idp_sdk.IDPClient") as cls:
        client = cls.return_value
        client.attributes.indexed_keys.return_value = ["account_id"]
        result = CliRunner().invoke(
            cli, ["attributes", "indexed-keys", "--stack-name", "s", "--json"]
        )
    assert result.exit_code == 0, result.output
    client.attributes.indexed_keys.assert_called_once_with()
    client.attributes.set_indexed_keys.assert_not_called()
    assert json.loads(result.stdout) == {"indexed_keys": ["account_id"]}

    with patch("idp_sdk.IDPClient") as cls:
        client = cls.return_value
        client.attributes.set_indexed_keys.return_value = ["a", "b"]
        result = CliRunner().invoke(
            cli,
            [
                "attributes",
                "indexed-keys",
                "--stack-name",
                "s",
                "--set",
                "b",
                "--set",
                "a",
                "--json",
            ],
        )
    assert result.exit_code == 0, result.output
    client.attributes.set_indexed_keys.assert_called_once_with(["b", "a"])
    assert json.loads(result.stdout) == {"indexed_keys": ["a", "b"]}


@pytest.mark.parametrize(
    "value_type, text, expected",
    [
        ("string", "42", "42"),
        ("number", "42", 42),
        ("number", "1.5", 1.5),
        ("boolean", "TRUE", True),
    ],
)
def test_lookup_passes_the_value_as_its_declared_type(value_type, text, expected):
    from idp_sdk.models import AttributeLookupResult

    with patch("idp_sdk.IDPClient") as cls:
        client = cls.return_value
        client.attributes.lookup.return_value = AttributeLookupResult()
        result = CliRunner().invoke(
            cli,
            [
                "attributes",
                "lookup",
                "--stack-name",
                "s",
                "--key",
                "account_id",
                "--value",
                text,
                "--type",
                value_type,
                "--json",
            ],
        )
    assert result.exit_code == 0, result.output
    args, kwargs = client.attributes.lookup.call_args
    assert args == ("account_id", expected) and type(args[1]) is type(expected)
    assert json.loads(result.stdout) == {"documents": [], "next_token": None}


def test_a_bad_number_is_refused_before_the_sdk_is_called():
    with patch("idp_sdk.IDPClient") as cls:
        result = CliRunner().invoke(
            cli,
            [
                "attributes",
                "lookup",
                "--stack-name",
                "s",
                "--key",
                "k",
                "--value",
                "x",
                "--type",
                "number",
            ],
        )
    assert result.exit_code == 1
    cls.return_value.attributes.lookup.assert_not_called()


def test_backfill_index_passes_dry_run():
    from idp_sdk.models import AttributeIndexBackfillResult

    with patch("idp_sdk.IDPClient") as cls:
        client = cls.return_value
        client.attributes.backfill_index.return_value = AttributeIndexBackfillResult(
            documents=1, written=2, deleted=0, skipped_values=0, dry_run=True
        )
        result = CliRunner().invoke(
            cli,
            [
                "attributes",
                "backfill-index",
                "--stack-name",
                "s",
                "--dry-run",
                "--json",
            ],
        )
    assert result.exit_code == 0, result.output
    client.attributes.backfill_index.assert_called_once_with(dry_run=True)
    assert json.loads(result.stdout)["written"] == 2
