# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The profile-write rule a generation job's ``writer`` is held to."""

from __future__ import annotations

import pytest

from idp_common.config import profile_writer as pw
from idp_common.config.configuration_manager import (
    ProfileWriteCheck,
    admin_only_write_reason,
)
from idp_common.config_scope import STRICT_UNSCOPED_DENY

pytestmark = pytest.mark.unit


class _Store:
    """Decides a write with the host's own rule over a set of stored profiles."""

    def __init__(self, existing=(), managed=()):
        self.existing = set(existing) | set(managed)
        self.managed = set(managed)

    def profile_write_check(self, profile, creator_scope):
        exists = profile == "default" or profile in self.existing
        return ProfileWriteCheck(
            admin_only_write_reason(
                profile,
                exists=exists,
                managed=profile in self.managed,
                creator_scope=creator_scope,
            ),
            exists=exists,
        )


STORE = _Store(existing={"claims-a", "exact-one", "other"}, managed={"docsplit"})
SCOPED = pw.writer_decision(admin=False, scope=["claims-*", "exact-one"])


def test_the_decision_has_the_documented_shape():
    assert pw.writer_decision(admin=True, scope=["x"]) == {"admin": True, "scope": None}
    assert pw.writer_decision(admin=False, scope=None) == {
        "admin": False,
        "scope": None,
    }
    assert SCOPED == {"admin": False, "scope": ["claims-*", "exact-one"]}


@pytest.mark.parametrize(
    "profile,allowed",
    [
        ("claims-a", True),  # exists, matched by a pattern
        ("exact-one", True),  # exists, named exactly
        ("claims-new", True),  # new, a pattern covers it
        ("other", False),  # exists, outside the scope
        ("exact-two", False),  # new, nothing covers it
        ("default", False),
        ("docsplit", False),  # stack-managed
    ],
)
def test_a_scoped_writer_gets_the_hosts_two_checks(profile, allowed):
    refusal = pw.write_refusal(profile, SCOPED, config_manager=STORE)
    assert (refusal is None) is allowed, refusal


@pytest.mark.parametrize("profile", ["other", "brand-new"])
def test_an_unrestricted_author_may_write_any_profile_but_the_admin_only_ones(profile):
    writer = pw.writer_decision(admin=False, scope=None)
    assert pw.write_refusal(profile, writer, config_manager=STORE) is None
    assert pw.write_refusal("default", writer, config_manager=STORE)
    assert pw.write_refusal("docsplit", writer, config_manager=STORE)


def test_the_strict_isolation_sentinel_writes_and_reads_nothing():
    writer = pw.writer_decision(admin=False, scope=[STRICT_UNSCOPED_DENY])
    assert pw.write_refusal("brand-new", writer, config_manager=STORE)
    assert pw.write_refusal("other", writer, config_manager=STORE)
    assert pw.read_refusal("other", writer)


@pytest.mark.parametrize("writer", [None, {"admin": True, "scope": None}])
def test_an_admin_or_a_job_with_no_writer_is_not_checked(writer):
    class _Untouched:
        def profile_write_check(self, *a):
            raise AssertionError("checked")

    assert pw.write_refusal("other", writer, config_manager=_Untouched()) is None
    assert pw.read_refusal("other", writer) is None


@pytest.mark.parametrize(
    "profile,allowed", [("claims-a", True), ("exact-one", True), ("other", False)]
)
def test_a_class_is_read_only_from_a_profile_in_scope(profile, allowed):
    assert (pw.read_refusal(profile, SCOPED) is None) is allowed


@pytest.mark.parametrize(
    "raw",
    [
        {"admin": "true", "scope": None},
        {"scope": None},
        {"admin": False, "scope": "claims-*"},
        {"admin": False, "scope": [1]},
        "Admin",
        [],
    ],
)
def test_a_malformed_writer_is_refused(raw):
    with pytest.raises(pw.ProfileWriteRefused):
        pw.parse_writer(raw)


def test_a_well_formed_writer_and_no_writer_parse():
    assert pw.parse_writer(None) is None
    assert pw.parse_writer(SCOPED) == SCOPED
    assert pw.parse_writer({"admin": True, "scope": None}) == {
        "admin": True,
        "scope": None,
    }
