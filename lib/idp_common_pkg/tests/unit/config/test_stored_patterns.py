# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Document name and page-content patterns a profile stores
(``config.stored_patterns``).

Two halves, each tested at every place it applies:

* A save that carries a pattern which is too long or does not compile is refused,
  naming the pattern: every ``handle_update_custom_configuration`` mode,
  ``save_raw_configuration`` and ``validate_config``.
* A stored pattern that does not compile leaves only its own rule without a
  pattern, and is logged: classes (``DocumentType``), policy classes
  (``PolicyClass`` and ``PolicyClassificationService``), page types
  (``resolve_page_types``) and model limit entries. The profile still loads.

``re.compile`` raises more than ``re.error``. An oversized repetition count raises
``OverflowError`` and deeply nested groups raise ``RecursionError``; both escaped
the compile sites before, which is why each case below is parametrised over all
three kinds.
"""

from __future__ import annotations

import logging
import re

import boto3
import pytest
from moto import mock_aws

from idp_common.classification.models import DocumentType
from idp_common.config import hook_only, stored_patterns
from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import CONFIG_TYPE_CONFIG, DEFAULT_VERSION
from idp_common.config.merge_utils import merge_config_with_defaults, validate_config
from idp_common.config.models import IDPConfig, ModelLimitEntry
from idp_common.config.schema_constants import (
    X_AWS_IDP_DOCUMENT_NAME_REGEX,
    X_AWS_IDP_DOCUMENT_TYPE,
    X_AWS_IDP_PAGE_CONTENT_REGEX,
    X_AWS_IDP_PAGE_TYPES,
    X_AWS_IDP_POLICY_TYPE,
)
from idp_common.config.stored_patterns import (
    MAX_PATTERN_LENGTH,
    compile_stored_pattern,
    drop_invalid_patterns,
    pattern_problem,
    pattern_refusals,
    stored_pattern_values,
)
from idp_common.extraction.page_type_resolver import resolve_page_types
from idp_common.rule_validation.models import PolicyClass
from idp_common.rule_validation.policy_classification import (
    PolicyClassificationService,
)

pytestmark = pytest.mark.unit

#: One pattern per exception type ``re.compile`` raises for a bad pattern.
RAISES = {
    "re.error": ("(unclosed", re.error),
    "OverflowError": ("a{99999999999}", OverflowError),
    "RecursionError": ("(" * 500 + "a" + ")" * 500, RecursionError),
}
BAD = {kind: pattern for kind, (pattern, _) in RAISES.items()}
BAD_IDS = list(BAD)
BAD_PATTERNS = list(BAD.values())

TABLE = "stored-patterns-config-table"
BUCKET = "stored-patterns-config-bucket"


@pytest.mark.parametrize("kind", BAD_IDS)
def test_each_bad_pattern_raises_the_type_it_is_named_for(kind):
    """Pins the premise: three kinds of failure, not three re.error cases."""
    pattern, expected = RAISES[kind]
    with pytest.raises(expected):
        re.compile(pattern)


# ---------------------------------------------------------------------------
# pattern_problem / compile_stored_pattern
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", BAD_IDS)
def test_a_pattern_that_does_not_compile_is_a_problem(kind, monkeypatch):
    # Nesting deep enough to raise RecursionError is longer than the save limit,
    # so the limit is lifted here to reach the compile check itself; a deeper
    # call stack (as in a Lambda handler) raises it at a smaller depth.
    monkeypatch.setattr(stored_patterns, "MAX_PATTERN_LENGTH", 10_000)
    problem = pattern_problem(BAD[kind])
    assert problem is not None
    assert "not a valid regular expression" in problem
    # Named as the running Python names it: re.error is PatternError from 3.13.
    assert RAISES[kind][1].__name__ in problem


def test_nesting_too_deep_to_compile_is_refused_as_too_long_first():
    assert "characters long" in str(pattern_problem(BAD["RecursionError"]))


def test_a_pattern_over_the_length_limit_is_a_problem():
    assert pattern_problem("a" * MAX_PATTERN_LENGTH) is None
    problem = pattern_problem("a" * (MAX_PATTERN_LENGTH + 1))
    assert problem is not None
    assert str(MAX_PATTERN_LENGTH) in problem


@pytest.mark.parametrize("value", [123, ["a"], {"a": 1}])
def test_a_pattern_that_is_not_a_string_is_a_problem(value):
    assert "must be a string" in str(pattern_problem(value))


@pytest.mark.parametrize("pattern", ["", r"^invoice_\d+\.pdf$", "(?i)statement"])
def test_a_usable_pattern_is_not_a_problem(pattern):
    assert pattern_problem(pattern) is None


@pytest.mark.parametrize("pattern", BAD_PATTERNS + [123], ids=BAD_IDS + ["int"])
def test_compile_stored_pattern_returns_none_and_logs_an_error(pattern, caplog):
    with caplog.at_level(logging.ERROR, logger="idp_common.config.stored_patterns"):
        assert compile_stored_pattern(pattern, owner="class 'A'", key="k") is None
    assert any("class 'A'" in r.getMessage() for r in caplog.records)


def test_compile_stored_pattern_compiles_a_usable_pattern():
    compiled = compile_stored_pattern("abc", re.IGNORECASE)
    assert compiled is not None and compiled.search("xABCx")
    assert compile_stored_pattern(None) is None
    assert compile_stored_pattern("") is None


def test_a_long_stored_pattern_still_compiles():
    """The length limit is a save rule: a longer pattern already stored keeps
    working where it is compiled."""
    long_pattern = "a|" * MAX_PATTERN_LENGTH + "b"
    assert compile_stored_pattern(long_pattern) is not None


# ---------------------------------------------------------------------------
# pattern_refusals: every place the schema puts a pattern
# ---------------------------------------------------------------------------


def _policy(policy_type: str, **patterns: str) -> dict:
    return {X_AWS_IDP_POLICY_TYPE: policy_type, **patterns}


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
@pytest.mark.parametrize(
    "where",
    [
        "policy name",
        "policy content",
        "legacy policy content",
        "class name",
        "class content",
        "page type",
        "legacy class key",
        "legacy nested key",
    ],
)
def test_every_pattern_position_is_read(where, pattern):
    config = {
        "policy name": {
            "policy_classes": [_policy("P", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: pattern})]
        },
        "policy content": {
            "policy_classes": [_policy("P", **{X_AWS_IDP_PAGE_CONTENT_REGEX: pattern})]
        },
        # Rule validation reads this misspelling on a policy class (#2974).
        "legacy policy content": {
            "policy_classes": [
                _policy("P", **{"x-aws-idp-page-content-regex": pattern})
            ]
        },
        "class name": {
            "classes": [
                {X_AWS_IDP_DOCUMENT_TYPE: "C", X_AWS_IDP_DOCUMENT_NAME_REGEX: pattern}
            ]
        },
        "class content": {
            "classes": [
                {X_AWS_IDP_DOCUMENT_TYPE: "C", X_AWS_IDP_PAGE_CONTENT_REGEX: pattern}
            ]
        },
        "page type": {
            "classes": [
                {
                    X_AWS_IDP_DOCUMENT_TYPE: "C",
                    X_AWS_IDP_PAGE_TYPES: [
                        {"name": "Summary", X_AWS_IDP_PAGE_CONTENT_REGEX: pattern}
                    ],
                }
            ]
        },
        "legacy class key": {
            "classes": [{"name": "C", "document_name_regex": pattern}]
        },
        "legacy nested key": {
            "classes": [
                {
                    X_AWS_IDP_DOCUMENT_TYPE: "C",
                    "x-aws-idp-classification": {"pageContentPattern": pattern},
                }
            ]
        },
    }[where]
    refusals = pattern_refusals(config)
    assert len(refusals) == 1
    # The nesting case is refused by its length before it is compiled.
    assert (
        "not a valid regular expression" in refusals[0]
        or "characters long" in refusals[0]
    )
    # Names the entry, so the message says which pattern to fix.
    owner = {"page type": "'Summary'"}.get(where, "'P'" if "policy" in where else "'C'")
    assert owner in refusals[0]


def test_pattern_refusals_names_every_bad_pattern_and_only_those():
    config = {
        "policy_classes": [
            _policy("Good", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: r"good_\d+"}),
            _policy("Bad1", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: BAD["OverflowError"]}),
            _policy("Bad2", **{X_AWS_IDP_PAGE_CONTENT_REGEX: "x" * 5000}),
            _policy("Empty", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: ""}),
            _policy("Null", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: None}),
        ]
    }
    refusals = pattern_refusals(config)
    assert len(refusals) == 2
    assert "policy_classes[1]" in refusals[0] and "'Bad1'" in refusals[0]
    assert "policy_classes[2]" in refusals[1] and "characters long" in refusals[1]


def test_a_pattern_already_stored_is_not_refused():
    config = _policies(BAD["OverflowError"])
    stored = stored_pattern_values({"policy_classes": [config["policy_classes"][1]]})
    owner = (("policy_classes", "Broken"), X_AWS_IDP_DOCUMENT_NAME_REGEX)
    assert stored == [(owner, BAD["OverflowError"])]
    assert pattern_refusals(config, stored) == []
    assert len(pattern_refusals(config)) == 1


def test_a_stored_pattern_on_another_entry_or_key_is_refused():
    """Carried forward means the same entry and key: the same value copied onto
    another policy class, or moved to the other key, is a new pattern there."""
    bad = BAD["OverflowError"]
    stored = stored_pattern_values(_policies(bad))
    moved = {
        "policy_classes": [
            _policy("Loan", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: bad}),
            _policy("Broken", **{X_AWS_IDP_PAGE_CONTENT_REGEX: bad}),
        ]
    }
    refusals = pattern_refusals(moved, stored)
    assert len(refusals) == 2
    assert "'Loan'" in refusals[0] and "'Broken'" in refusals[1]
    # Reordering the entries keeps each one's own pattern carried forward.
    reordered = {"policy_classes": list(reversed(_policies(bad)["policy_classes"]))}
    assert pattern_refusals(reordered, stored) == []


def _class(name: str, **extra) -> dict:
    return {X_AWS_IDP_DOCUMENT_TYPE: name, **extra}


@pytest.mark.parametrize(
    ("stored", "written"),
    [
        pytest.param(
            {"classes": [_class("A", **{X_AWS_IDP_PAGE_TYPES: [
                {"name": "Summary", X_AWS_IDP_PAGE_CONTENT_REGEX: "X"}]})]},
            {"classes": [_class("B", **{X_AWS_IDP_PAGE_TYPES: [
                {"name": "Summary", X_AWS_IDP_PAGE_CONTENT_REGEX: "X"}]})]},
            id="same page type name on another class",
        ),
        pytest.param(
            {"classes": [_class("Invoice", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: "X"})]},
            {"policy_classes": [_policy("Invoice", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: "X"})]},
            id="policy class named like a class",
        ),
        pytest.param(
            {"classes": [_class("C", **{X_AWS_IDP_PAGE_CONTENT_REGEX: "X"})]},
            {"classes": [_class("C", **{X_AWS_IDP_PAGE_TYPES: [
                {X_AWS_IDP_PAGE_CONTENT_REGEX: "X"}]})]},
            id="unnamed page type under the class that stores it",
        ),
    ],
)  # fmt: skip
def test_an_entry_is_named_by_its_whole_scope(stored, written):
    """The owner is the top-level list and every name down to the entry, so a
    same-named entry elsewhere does not inherit a stored pattern."""
    bad = BAD["OverflowError"]

    def with_bad(node):
        if isinstance(node, dict):
            return {k: (bad if v == "X" else with_bad(v)) for k, v in node.items()}
        if isinstance(node, list):
            return [with_bad(v) for v in node]
        return node

    already = stored_pattern_values(with_bad(stored))
    assert len(pattern_refusals(with_bad(written), already)) == 1
    assert pattern_refusals(with_bad(stored), already) == []


def test_drop_invalid_patterns_removes_only_what_a_save_would_refuse():
    config = {
        "classes": [
            {
                X_AWS_IDP_DOCUMENT_TYPE: "C",
                X_AWS_IDP_DOCUMENT_NAME_REGEX: BAD["OverflowError"],
                X_AWS_IDP_PAGE_CONTENT_REGEX: "",
                "document_name_regex": "(unclosed",
                "properties": {"document_page_content_regex": {"type": "string"}},
                X_AWS_IDP_PAGE_TYPES: [
                    {"name": "S", X_AWS_IDP_PAGE_CONTENT_REGEX: "ok"},
                    {"name": "T", X_AWS_IDP_PAGE_CONTENT_REGEX: None},
                ],
            }
        ]
    }
    dropped = drop_invalid_patterns(config)
    assert len(dropped) == 2
    assert dropped[0].startswith("classes[0].x-aws-idp-document-name-regex: ")
    cls = config["classes"][0]
    assert X_AWS_IDP_DOCUMENT_NAME_REGEX not in cls
    assert "document_name_regex" not in cls
    assert cls[X_AWS_IDP_PAGE_CONTENT_REGEX] == ""
    assert cls["properties"] == {"document_page_content_regex": {"type": "string"}}
    assert cls[X_AWS_IDP_PAGE_TYPES][0][X_AWS_IDP_PAGE_CONTENT_REGEX] == "ok"
    assert pattern_refusals(config) == []


def test_a_legacy_key_name_holding_a_schema_is_not_read_as_a_pattern():
    """The legacy names are not reserved: a field may be called one of them."""
    config = {
        "classes": [
            {
                X_AWS_IDP_DOCUMENT_TYPE: "C",
                "properties": {"document_name_regex": {"type": "string"}},
            }
        ]
    }
    assert pattern_refusals(config) == []


def test_a_schema_key_holding_a_non_string_is_refused():
    config = {"policy_classes": [_policy("P", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: 5})]}
    assert "must be a string" in pattern_refusals(config)[0]


@pytest.mark.parametrize("config", [None, {}, [], "text", {"extraction": {}}])
def test_pattern_refusals_accepts_anything_without_a_pattern(config):
    assert pattern_refusals(config) == []


# ---------------------------------------------------------------------------
# Compile sites: one bad pattern degrades only its own rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_document_type_ignores_a_bad_pattern(pattern):
    doc_type = DocumentType(
        type_name="C",
        description="",
        document_name_regex=pattern,
        document_page_content_regex=pattern,
    )
    assert doc_type._compiled_name_regex is None
    assert doc_type._compiled_content_regex is None


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_policy_class_ignores_a_bad_pattern(pattern):
    policy = PolicyClass(
        policy_type="P",
        document_name_regex=pattern,
        document_page_content_regex=pattern,
    )
    assert policy._compiled_name_regex is None
    assert policy._compiled_content_regex is None


def test_policy_class_still_compiles_case_insensitively():
    policy = PolicyClass(policy_type="P", document_name_regex="^loan")
    assert policy._compiled_name_regex is not None
    assert policy._compiled_name_regex.search("LOAN_1.pdf")


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_one_bad_policy_pattern_leaves_the_other_policy_classes_matching(pattern):
    class _Document:
        id = "loan_application.pdf"
        pages: dict = {}

    service = PolicyClassificationService(
        config={
            "policy_classes": [
                _policy("Broken", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: pattern}),
                _policy("Loan", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: "^loan"}),
            ]
        }
    )
    assert service._check_document_name_regex(_Document.id) == ["Loan"]


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_one_bad_page_type_pattern_leaves_the_others_resolving(pattern):
    schema = {
        X_AWS_IDP_PAGE_TYPES: [
            {"name": "Broken", X_AWS_IDP_PAGE_CONTENT_REGEX: pattern},
            {"name": "Summary", X_AWS_IDP_PAGE_CONTENT_REGEX: "(?i)account summary"},
        ]
    }
    presence = resolve_page_types(schema, {"1": "ACCOUNT SUMMARY"})
    assert presence.page_id_to_page_type == {"1": "Summary"}


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_a_bad_model_limit_pattern_is_skipped(monkeypatch, pattern):
    from idp_common.bedrock import model_utils

    entries = [
        {"pattern": pattern, "max_output_tokens": 1, "max_input_tokens": 1},
        {"pattern": "claude", "max_output_tokens": 4321, "max_input_tokens": 98765},
    ]
    monkeypatch.setattr(model_utils, "_get_effective_model_limits", lambda: entries)
    assert model_utils.get_model_max_output_tokens("us.anthropic.claude-x") == 4321
    assert model_utils.get_model_max_input_tokens("us.anthropic.claude-x") == 98765


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_a_model_limit_entry_with_a_bad_pattern_is_refused(pattern):
    with pytest.raises(ValueError, match="not a valid regular expression"):
        ModelLimitEntry(pattern=pattern, max_output_tokens=1000)


# ---------------------------------------------------------------------------
# The save path (ConfigurationManager, against moto) and validate_config
# ---------------------------------------------------------------------------


@pytest.fixture
def manager(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
        monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        mgr = ConfigurationManager()
        mgr.save_configuration(
            CONFIG_TYPE_CONFIG,
            IDPConfig.model_validate(merge_config_with_defaults({})),
            version=DEFAULT_VERSION,
        )
        assert mgr.ensure_active_pointer() == DEFAULT_VERSION
        hook_only.reset_cache()
        yield mgr
        hook_only.reset_cache()


def _policies(pattern: str) -> dict:
    return {
        "policy_classes": [
            _policy("Loan", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: "^loan"}),
            _policy("Broken", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: pattern}),
        ]
    }


def _body(pattern: str, mode: str) -> dict:
    body = _policies(pattern)
    if mode == "save_as_version":
        body["saveAsVersion"] = True
    if mode == "save_as_default":
        body = {
            **IDPConfig.model_validate(
                merge_config_with_defaults(_policies(pattern))
            ).model_dump(mode="python"),
            "saveAsDefault": True,
        }
    return body


def _stored_policy_types(mgr: ConfigurationManager, version: str):
    stored = mgr._get_full_config_for_version(version)
    if stored is None:
        return None
    return [pc.get(X_AWS_IDP_POLICY_TYPE) for pc in stored.policy_classes]


MODES = ["update", "save_as_version", "save_as_default"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("pattern", BAD_PATTERNS + ["a" * 1001], ids=BAD_IDS + ["long"])
def test_every_write_mode_refuses_a_bad_pattern(manager, mode, pattern):
    before = _stored_policy_types(manager, DEFAULT_VERSION)
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.handle_update_custom_configuration(_body(pattern, mode), "p1")
    message = str(excinfo.value)
    assert message.startswith("Invalid pattern: ")
    assert "'Broken'" in message and X_AWS_IDP_DOCUMENT_NAME_REGEX in message
    assert _stored_policy_types(manager, "p1") in (None, before)
    assert _stored_policy_types(manager, DEFAULT_VERSION) == before


@pytest.mark.parametrize("mode", MODES)
def test_every_write_mode_saves_usable_patterns(manager, mode):
    assert manager.handle_update_custom_configuration(_body(r"^broken_\d+", mode), "p1")
    assert _stored_policy_types(manager, "p1") == ["Loan", "Broken"]


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_a_stored_bad_pattern_still_loads_and_an_unrelated_save_is_accepted(
    manager, pattern
):
    """A profile stored before the save check (or by a path that skips it) must
    still load, be editable, and process documents with the other classes."""
    stored = merge_config_with_defaults(_policies(pattern))
    manager.save_configuration(
        CONFIG_TYPE_CONFIG, IDPConfig.model_validate(stored), version="old"
    )
    loaded = manager.get_configuration(CONFIG_TYPE_CONFIG, "old")
    assert loaded is not None
    service = PolicyClassificationService(config=loaded)
    assert service._check_document_name_regex("loan_1.pdf") == ["Loan"]
    assert manager.handle_update_custom_configuration(
        {"summarization": {"enabled": False}}, "old"
    )
    assert _stored_policy_types(manager, "old") == ["Loan", "Broken"]


STORED_KINDS = {**BAD, "long": "a|" * 600 + "b"}


def _store_old(manager, pattern: str) -> None:
    stored = merge_config_with_defaults(_policies(pattern))
    manager.save_configuration(
        CONFIG_TYPE_CONFIG, IDPConfig.model_validate(stored), version="old"
    )


@pytest.mark.parametrize("pattern", list(STORED_KINDS.values()), ids=list(STORED_KINDS))
def test_an_edit_that_resends_a_stored_pattern_is_accepted(manager, pattern):
    """The web UI sends every policy class on every save, so an edit to one
    policy class carries the others' stored patterns forward unchanged."""
    _store_old(manager, pattern)
    resent = _policies(pattern)
    resent["policy_classes"][0]["description"] = "edited"
    assert manager.handle_update_custom_configuration(resent, "old")
    stored = manager._get_full_config_for_version("old")
    assert stored is not None
    assert stored.policy_classes[0]["description"] == "edited"


@pytest.mark.parametrize("pattern", list(STORED_KINDS.values()), ids=list(STORED_KINDS))
def test_a_raw_write_that_resends_a_stored_pattern_is_accepted(manager, pattern):
    _store_old(manager, pattern)
    resent = _policies(pattern)
    resent["classes"] = [{X_AWS_IDP_DOCUMENT_TYPE: "Discovered", "type": "object"}]
    manager.save_raw_configuration(CONFIG_TYPE_CONFIG, resent, version="old")
    assert _stored_policy_types(manager, "old") == ["Loan", "Broken"]


def test_a_new_bad_pattern_is_refused_beside_a_stored_one(manager):
    _store_old(manager, BAD["OverflowError"])
    resent = _policies(BAD["OverflowError"])
    resent["policy_classes"].append(
        _policy("Added", **{X_AWS_IDP_PAGE_CONTENT_REGEX: BAD["re.error"]})
    )
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.handle_update_custom_configuration(resent, "old")
    message = str(excinfo.value)
    assert "'Added'" in message and "'Broken'" not in message


def test_a_stored_pattern_in_another_profile_is_not_carried_into_a_new_one(manager):
    """A Save as that does not name the profile it copies (``copyOf``) carries
    nothing forward from it: only the profile written to and the default
    profile count as storing a pattern."""
    _store_old(manager, BAD["OverflowError"])
    body = {**_policies(BAD["OverflowError"]), "saveAsVersion": True}
    with pytest.raises(ConfigurationValidationError):
        manager.handle_update_custom_configuration(body, "copy")
    assert manager._get_full_config_for_version("copy") is None


def _discovered_class(pattern: str) -> dict:
    return {
        X_AWS_IDP_DOCUMENT_TYPE: "Discovered",
        "$id": "Discovered",
        "type": "object",
        "properties": {},
        X_AWS_IDP_PAGE_CONTENT_REGEX: pattern,
    }


def test_copying_a_profile_carries_its_stored_patterns_forward(manager):
    """Create profile (Save as with ``copyOf``) copies the source profile's
    stored values, so a long pattern discovery wrote there is not a new write;
    a new invalid pattern added in the same save is still refused."""
    long_pattern = "a|" * 600 + "b"
    manager.save_raw_configuration(
        CONFIG_TYPE_CONFIG, {"classes": [_discovered_class(long_pattern)]}, "src"
    )
    source = manager._get_full_config_for_version("src")
    assert source is not None
    copied = source.model_dump(mode="python")

    added = {**copied, "classes": list(copied["classes"])}
    added["classes"].append(
        {
            X_AWS_IDP_DOCUMENT_TYPE: "Added",
            "$id": "Added",
            "type": "object",
            "properties": {},
            X_AWS_IDP_DOCUMENT_NAME_REGEX: BAD["OverflowError"],
        }
    )
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.handle_update_custom_configuration(
            {**added, "saveAsVersion": True, "copyOf": "src"}, "copy"
        )
    message = str(excinfo.value)
    assert "'Added'" in message and "'Discovered'" not in message
    assert manager._get_full_config_for_version("copy") is None

    assert manager.handle_update_custom_configuration(
        {**copied, "saveAsVersion": True, "copyOf": "src"}, "copy"
    )
    stored = manager._get_full_config_for_version("copy")
    assert stored is not None
    assert [
        c[X_AWS_IDP_PAGE_CONTENT_REGEX]
        for c in stored.classes
        if c.get(X_AWS_IDP_DOCUMENT_TYPE) == "Discovered"
    ] == [long_pattern]


def test_save_raw_configuration_accepts_a_long_pattern_that_compiles(manager):
    """The length limit is for a person's edit; the raw writers store
    discovered and generated classes and refuse only what does not compile."""
    long_pattern = "a|" * 600 + "b"
    manager.save_raw_configuration(
        CONFIG_TYPE_CONFIG,
        {
            "classes": [
                {
                    X_AWS_IDP_DOCUMENT_TYPE: "Discovered",
                    "type": "object",
                    X_AWS_IDP_PAGE_CONTENT_REGEX: long_pattern,
                }
            ]
        },
        version="raw",
    )
    stored = manager._get_full_config_for_version("raw")
    assert stored is not None
    assert stored.classes[0][X_AWS_IDP_PAGE_CONTENT_REGEX] == long_pattern


def test_drop_invalid_patterns_keeps_a_long_pattern_that_compiles():
    long_pattern = "a|" * 600 + "b"
    config = {"classes": [_class("C", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: long_pattern})]}
    assert drop_invalid_patterns(config) == []
    assert config["classes"][0][X_AWS_IDP_DOCUMENT_NAME_REGEX] == long_pattern


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_save_raw_configuration_refuses_a_bad_pattern(manager, pattern):
    with pytest.raises(ConfigurationValidationError) as excinfo:
        manager.save_raw_configuration(
            CONFIG_TYPE_CONFIG,
            {
                "classes": [
                    {
                        X_AWS_IDP_DOCUMENT_TYPE: "Discovered",
                        "type": "object",
                        X_AWS_IDP_PAGE_CONTENT_REGEX: pattern,
                    }
                ]
            },
            version="raw",
        )
    assert "'raw' was not saved" in str(excinfo.value)
    assert "'Discovered'" in str(excinfo.value)
    assert manager._get_full_config_for_version("raw") is None


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_validate_config_reports_a_bad_pattern(pattern):
    result = validate_config(_policies(pattern))
    assert result["valid"] is False
    assert any(
        e.startswith("Invalid pattern: ") and "'Broken'" in e for e in result["errors"]
    )


def test_validate_config_accepts_usable_patterns():
    result = validate_config(_policies(r"^broken_\d+"))
    assert not any(e.startswith("Invalid pattern") for e in result["errors"])


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_validate_config_does_not_report_a_pattern_the_profile_already_stores(
    pattern,
):
    # As a save does not refuse it: validation given what the profiles store
    # answers the same as the save path for the same file.
    stored = stored_pattern_values(_policies(pattern))
    result = validate_config(_policies(pattern), stored_patterns=stored)
    assert not any(e.startswith("Invalid pattern") for e in result["errors"])


@pytest.mark.parametrize("pattern", BAD_PATTERNS, ids=BAD_IDS)
def test_validate_config_reports_a_stored_pattern_moved_to_another_entry(pattern):
    stored = stored_pattern_values(
        {
            "policy_classes": [
                _policy("Other", **{X_AWS_IDP_DOCUMENT_NAME_REGEX: pattern})
            ]
        }
    )
    result = validate_config(_policies(pattern), stored_patterns=stored)
    assert any(
        e.startswith("Invalid pattern: ") and "'Broken'" in e for e in result["errors"]
    )
