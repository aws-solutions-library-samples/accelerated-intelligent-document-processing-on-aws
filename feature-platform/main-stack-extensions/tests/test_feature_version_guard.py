"""The version guard of the three feature removal operations.

`unregisterFeature`, `unregisterFeatureHooks` and `removeFeatureConfigPreset` are
called by an extension stack's `RegisterFeature` custom resource. During an
extension upgrade CloudFormation can deliver the replaced release's Delete after the
new release has registered, and that Delete names the old `featureVersion`. When the
host's InstalledFeatures row records a newer `installedVersion`, each operation must
acknowledge the call and leave everything in place; in every other case it must
behave as it did before the guard (see lambdas/*/feature_version_guard.py).
"""

from __future__ import annotations

import logging
from pathlib import Path

import boto3
import pytest
from _helpers import make_appsync_event
from moto import mock_aws

pytestmark = pytest.mark.unit

LAMBDAS_DIR = Path(__file__).resolve().parents[1] / "lambdas"
GUARD_USERS = (
    "register_feature",
    "register_feature_hooks",
    "apply_feature_config_preset",
)

_INSTALLED = "TestInstalledFeatures"
_CONFIG = "TestConfigurationTable"
_FID = "claims-pack"
_ACTIVE = "Config#active-profile"
_HOOK_ARN = "arn:aws:lambda:us-east-1:123456789012:function:claims-hook"
_NO_ROW = object()
_ABSENT = object()

# (requested featureVersion, registered installedVersion, removal carried out?)
CASES = {
    # Numeric, not lexicographic: "0.2.9" sorts after "0.2.16" as text.
    "older": ("0.2.9", "0.2.16", False),
    "older-major": ("0.9.99", "1.0", False),
    "absent": (_ABSENT, "0.2.16", True),
    "equal": ("0.2.16", "0.2.16", True),
    "equal-with-trailing-zero": ("1.0", "1.0.0", True),
    "newer": ("0.2.17", "0.2.16", True),
    "unparsable-requested": ("0.2.9-rc1", "0.2.16", True),
    "unparsable-installed": ("0.2.9", "latest", True),
    "non-string-requested": (9, "0.2.16", True),
    "no-row": ("0.2.9", _NO_ROW, True),
}


@pytest.fixture
def host_tables(aws_credentials, monkeypatch):
    """The InstalledFeatures and Configuration tables, in one moto context."""
    monkeypatch.setenv("INSTALLED_FEATURES_TABLE", _INSTALLED)
    monkeypatch.setenv("CONFIGURATION_TABLE", _CONFIG)
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        for name, key in ((_INSTALLED, "featureId"), (_CONFIG, "Configuration")):
            ddb.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            ).wait_until_exists()
        yield ddb


def _seed(ddb, installed) -> None:
    """A registered feature (unless _NO_ROW), its hooks in the active profile, and
    its config preset profile."""
    if installed is not _NO_ROW:
        ddb.Table(_INSTALLED).put_item(
            Item={"featureId": _FID, "installedVersion": installed, "stackName": "s"}
        )
    config = ddb.Table(_CONFIG)
    config.put_item(
        Item={
            "Configuration": _ACTIVE,
            "IsActive": True,
            "_config_format": "full",
            "rule_validation": {
                "postHook": [
                    {
                        "featureId": _FID,
                        "arn": _HOOK_ARN,
                        "order": 50,
                        "onError": "continue",
                        "enabled": True,
                    }
                ]
            },
            "preprocessing": {
                "enabled": True,
                "featureId": _FID,
                "arn": _HOOK_ARN,
                "onError": "fail",
                "args": [],
            },
        }
    )
    config.put_item(Item={"Configuration": "Config#default", "IsActive": False})
    config.put_item(
        Item={"Configuration": f"Config#{_FID}", "IsActive": False, "_feature_id": _FID}
    )


def _arguments(requested) -> dict:
    args = {"featureId": _FID}
    if requested is not _ABSENT:
        args["featureVersion"] = requested
    return args


def _row(ddb):
    return ddb.Table(_INSTALLED).get_item(Key={"featureId": _FID}).get("Item")


def _active(ddb):
    return ddb.Table(_CONFIG).get_item(Key={"Configuration": _ACTIVE})["Item"]


def _preset(ddb):
    return (
        ddb.Table(_CONFIG).get_item(Key={"Configuration": f"Config#{_FID}"}).get("Item")
    )


def _hooks_in_place(ddb) -> bool:
    item = _active(ddb)
    listed = [h["featureId"] for h in item["rule_validation"]["postHook"]]
    flat = item["preprocessing"]
    return listed == [_FID] and flat["arn"] == _HOOK_ARN and flat["enabled"] is True


# --------------------------------------------------------------------------- #
# The copies
# --------------------------------------------------------------------------- #


def test_every_guard_user_ships_an_identical_copy() -> None:
    """Each lambda is built as its own image from its own directory, so the helper is
    copied beside each index that uses it; the copies must not drift."""
    copies = {
        name: (LAMBDAS_DIR / name / "feature_version_guard.py") for name in GUARD_USERS
    }
    missing = [name for name, path in copies.items() if not path.is_file()]
    assert not missing, f"no feature_version_guard.py beside {missing}"
    texts = {name: path.read_bytes() for name, path in copies.items()}
    reference = texts[GUARD_USERS[0]]
    differing = [name for name, text in texts.items() if text != reference]
    assert not differing, (
        f"feature_version_guard.py in {differing} differs from the copy in "
        f"{GUARD_USERS[0]}; copy one over the others"
    )


def test_every_lambda_shipping_the_guard_imports_it() -> None:
    """A copy nothing imports is a copy nothing tests; a user without one fails above."""
    shipping = sorted(
        d.name
        for d in LAMBDAS_DIR.iterdir()
        if (d / "feature_version_guard.py").is_file()
    )
    assert shipping == sorted(GUARD_USERS)
    for name in shipping:
        assert (
            "from feature_version_guard import"
            in (LAMBDAS_DIR / name / "index.py").read_text()
        )


# --------------------------------------------------------------------------- #
# unregisterFeature
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", sorted(CASES))
def test_unregister_feature(case, host_tables, load_lambda) -> None:
    requested, installed, carried_out = CASES[case]
    _seed(host_tables, installed)
    mod = load_lambda("register_feature")

    result = mod.handler(
        make_appsync_event("unregisterFeature", _arguments(requested)), None
    )

    assert result is True
    if carried_out:
        assert _row(host_tables) is None
    else:
        assert _row(host_tables)["installedVersion"] == installed


def test_unregister_feature_ignores_a_registration_that_lands_after_the_read(
    host_tables, load_lambda, monkeypatch
) -> None:
    """The race: the row read names 0.2.16 (so 0.2.16 is not stale), and a 0.2.17
    registration replaces it before the delete. The delete is conditional on the
    version read, so the newer registration survives and the call is acknowledged."""
    _seed(host_tables, "0.2.16")
    mod = load_lambda("register_feature")
    real_table = mod._dynamodb.Table(_INSTALLED)

    class _RacingTable:
        def __getattr__(self, name):
            return getattr(real_table, name)

        def get_item(self, **kwargs):
            out = real_table.get_item(**kwargs)
            real_table.put_item(
                Item={"featureId": _FID, "installedVersion": "0.2.17", "stackName": "s"}
            )
            return out

    class _Resource:
        def Table(self, _name):  # noqa: N802 - mirrors boto3
            return _RacingTable()

    monkeypatch.setattr(mod, "_dynamodb", _Resource())

    result = mod.handler(
        make_appsync_event(
            "unregisterFeature", {"featureId": _FID, "featureVersion": "0.2.16"}
        ),
        None,
    )

    assert result is True
    assert _row(host_tables)["installedVersion"] == "0.2.17"


def test_an_ignored_removal_says_why_in_one_line(
    host_tables, load_lambda, caplog
) -> None:
    _seed(host_tables, "0.2.16")
    mod = load_lambda("register_feature")
    with caplog.at_level(logging.INFO):
        mod.handler(
            make_appsync_event(
                "unregisterFeature", {"featureId": _FID, "featureVersion": "0.2.9"}
            ),
            None,
        )
    ignored = [r.getMessage() for r in caplog.records if "ignored" in r.getMessage()]
    assert len(ignored) == 1, ignored
    assert "0.2.9" in ignored[0] and "0.2.16" in ignored[0]


def test_an_uncomparable_version_is_logged(host_tables, load_lambda, caplog) -> None:
    _seed(host_tables, "latest")
    mod = load_lambda("register_feature")
    with caplog.at_level(logging.INFO):
        mod.handler(
            make_appsync_event(
                "unregisterFeature", {"featureId": _FID, "featureVersion": "0.2.9"}
            ),
            None,
        )
    assert any("cannot compare" in r.getMessage() for r in caplog.records)
    assert _row(host_tables) is None


# --------------------------------------------------------------------------- #
# unregisterFeatureHooks
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", sorted(CASES))
def test_unregister_feature_hooks(case, host_tables, load_lambda) -> None:
    requested, installed, carried_out = CASES[case]
    _seed(host_tables, installed)
    mod = load_lambda("register_feature_hooks")

    result = mod.handler(
        make_appsync_event("unregisterFeatureHooks", _arguments(requested)), None
    )

    assert result is True
    if carried_out:
        item = _active(host_tables)
        assert item["rule_validation"]["postHook"] == []
        assert item["preprocessing"]["enabled"] is False
        assert item["preprocessing"].get("arn") is None
    else:
        assert _hooks_in_place(host_tables)
    # The guard reads the row; it never changes it.
    if installed is not _NO_ROW:
        assert _row(host_tables)["installedVersion"] == installed


# --------------------------------------------------------------------------- #
# removeFeatureConfigPreset
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", sorted(CASES))
def test_remove_feature_config_preset(case, host_tables, load_lambda) -> None:
    requested, installed, carried_out = CASES[case]
    _seed(host_tables, installed)
    mod = load_lambda("apply_feature_config_preset")

    result = mod.handler(
        make_appsync_event("removeFeatureConfigPreset", _arguments(requested)), None
    )

    assert result is True
    if carried_out:
        assert _preset(host_tables) is None
    else:
        assert _preset(host_tables) is not None
    if installed is not _NO_ROW:
        assert _row(host_tables)["installedVersion"] == installed


# --------------------------------------------------------------------------- #
# An older template, without INSTALLED_FEATURES_TABLE on these two functions
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("lambda_name", "field"),
    [
        ("register_feature_hooks", "unregisterFeatureHooks"),
        ("apply_feature_config_preset", "removeFeatureConfigPreset"),
    ],
)
def test_without_the_table_the_removal_proceeds(
    lambda_name, field, host_tables, load_lambda, monkeypatch
) -> None:
    monkeypatch.delenv("INSTALLED_FEATURES_TABLE")
    _seed(host_tables, "0.2.16")
    mod = load_lambda(lambda_name)

    assert mod.handler(make_appsync_event(field, _arguments("0.2.9")), None) is True
    if field == "unregisterFeatureHooks":
        assert _active(host_tables)["rule_validation"]["postHook"] == []
    else:
        assert _preset(host_tables) is None
