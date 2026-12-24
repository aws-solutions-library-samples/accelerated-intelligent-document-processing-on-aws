# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Who may create a configuration profile: `profile_create_refusal` (#2366).

An Admin creates any profile and is never asked. For a caller who is not an
Admin the rule is a function of the name and of the caller's resolved scope, so
it is tested as a table: an unscoped Author may create any new name, a scoped
Author only a name one of their pattern entries matches, and `default` and the
stack-managed names are Admin-only whatever the scope.
"""

from pathlib import Path

import pytest
import yaml

from idp_common.config.configuration_manager import (
    NO_CREATE,
    admin_only_write_reason,
    profile_create_refusal,
)
from idp_common.config.constants import STACK_MANAGED_PROFILE_NAMES
from idp_common.config_scope import STRICT_UNSCOPED_DENY

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[5]


@pytest.mark.parametrize(
    "name, scope, allowed",
    [
        # Unscoped Author: any new name.
        ("claims-auto", None, True),
        ("claims-auto", [], True),
        # Scoped by pattern: names a pattern entry matches.
        ("claims-auto", ["claims-*"], True),
        ("uc1-prod", ["uc?-prod"], True),
        ("claims-auto", ["lending", "claims-*"], True),
        ("lending-auto", ["claims-*"], False),
        ("Claims-auto", ["claims-*"], False),
        # Scoped to exact names only: nothing new, not even a listed name.
        ("claims-auto", ["claims-auto"], False),
        ("claims-auto", ["lending"], False),
        # Strict tenant isolation: an unscoped caller resolves to this.
        ("claims-auto", [STRICT_UNSCOPED_DENY], False),
        # Scope unknown: only an Admin.
        ("claims-auto", NO_CREATE, False),
        # Admin-only names, whatever the scope.
        ("default", None, False),
        ("default", ["*"], False),
        ("fake-w2", None, False),
        ("lending-package-bda", ["lending-*"], False),
    ],
)
def test_the_rule(name, scope, allowed):
    assert (profile_create_refusal(name, scope) is None) is allowed


def test_the_default_is_admin_only():
    assert "only an Admin" in (profile_create_refusal("claims-auto") or "")


def test_an_out_of_pattern_refusal_names_the_scope_and_the_next_step():
    refusal = profile_create_refusal("lending-auto", ["claims-*", "x"]) or ""

    assert "claims-*" in refusal
    assert "Ask an Admin" in refusal


def test_an_exact_only_refusal_says_why():
    refusal = profile_create_refusal("claims-auto", ["claims-auto"]) or ""

    assert "exactly" in refusal
    assert "pattern" in refusal


def test_a_mixed_scope_names_the_exact_entry_not_an_outside_scope():
    """A name an exact entry covers is in scope; the refusal must say why."""
    refusal = profile_create_refusal("lending", ["claims-*", "lending"]) or ""

    assert "names it exactly" in refusal
    assert "outside your scope" not in refusal


def test_an_outside_scope_refusal_lists_every_entry():
    refusal = profile_create_refusal("other", ["claims-*", "lending"]) or ""

    assert "claims-*, lending" in refusal


def test_the_strict_sentinel_is_never_printed():
    refusal = profile_create_refusal("claims-auto", [STRICT_UNSCOPED_DENY]) or ""

    assert STRICT_UNSCOPED_DENY not in refusal


@pytest.mark.parametrize("scope", [None, ["claims-*"]])
def test_an_existing_profile_is_decided_without_the_scope(scope):
    """The scope widens creating only; an existing profile keeps its rule."""
    assert (
        admin_only_write_reason(
            "claims-auto", exists=True, managed=False, creator_scope=scope
        )
        is None
    )
    assert admin_only_write_reason(
        "claims-auto", exists=True, managed=True, creator_scope=scope
    )
    assert admin_only_write_reason(
        "default", exists=True, managed=False, creator_scope=scope
    )


def test_stack_managed_profile_names():
    """The set is every profile a stack deployment writes as stack-managed.

    One directory per profile under config_library/managed_config, and each is a
    property of the pattern stack's UpdateDefaultConfigG2 custom resource naming
    that directory. A name added to either and not to the set would let an Author
    create a profile a later stack update takes over.
    """
    directories = {
        p.name
        for p in (REPO / "config_library" / "managed_config").iterdir()
        if p.is_dir()
    }

    class _Loader(yaml.SafeLoader):
        pass

    def _any(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return loader.construct_scalar(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_mapping(node, deep=True)

    _Loader.add_multi_constructor("!", _any)
    template = yaml.load(
        (REPO / "patterns" / "unified" / "template.yaml").read_text(), Loader=_Loader
    )
    properties = template["Resources"]["UpdateDefaultConfigG2"]["Properties"]
    written = {
        key
        for key, value in properties.items()
        if "config_library/managed_config/" in str(value)
    }

    assert directories == set(STACK_MANAGED_PROFILE_NAMES)
    assert written == set(STACK_MANAGED_PROFILE_NAMES)
