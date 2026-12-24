# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``cognito:groups`` claim parser shared by the REST adapter and document_scope.

An extension behind an API Gateway HTTP API JWT authorizer receives the claim as
one bracketed string (``"[Admin Reviewer]"``) and calls ``document_scope`` directly,
without the REST adapter in front of it; these tests pin that both entry points
read every delivered form the same way, and that no malformed or look-alike value
yields a group the claim does not literally name.
"""

import pytest

from idp_common import api_adapter, document_scope
from idp_common.cognito_groups import groups_from_claim, is_unreadable_claim

pytestmark = pytest.mark.unit

# Every form a transport delivers, with the groups it names.
WELL_FORMED = [
    pytest.param(None, [], id="missing"),
    pytest.param("", [], id="empty-string"),
    pytest.param("  \t\n", [], id="ascii-whitespace-only"),
    pytest.param([], [], id="empty-list"),
    pytest.param(["Admin"], ["Admin"], id="list-one"),
    pytest.param(["Admin", "Reviewer"], ["Admin", "Reviewer"], id="list-two"),
    pytest.param(("Admin", "Reviewer"), ["Admin", "Reviewer"], id="tuple"),
    pytest.param(["Admin,Reviewer"], ["Admin,Reviewer"], id="list-name-with-comma"),
    pytest.param("Admin", ["Admin"], id="bare-one"),
    pytest.param(" Admin ", ["Admin"], id="bare-padded"),
    pytest.param("Admin,Reviewer", ["Admin", "Reviewer"], id="rest-comma"),
    pytest.param("Admin, Reviewer", ["Admin", "Reviewer"], id="rest-comma-space"),
    pytest.param("Admin\nReviewer", ["Admin", "Reviewer"], id="rest-newline"),
    pytest.param("Admin\r\nReviewer", ["Admin", "Reviewer"], id="rest-crlf"),
    pytest.param("Admin,\r\nReviewer", ["Admin", "Reviewer"], id="rest-comma-crlf"),
    pytest.param("Admin\r,Reviewer", ["Admin", "Reviewer"], id="rest-cr-before-comma"),
    # A bare carriage return is not a separator: no authorizer sends one, and
    # the previous parser read this as one name that matches nothing.
    pytest.param("Admin\rReviewer", ["Admin\rReviewer"], id="rest-bare-cr-not-split"),
    pytest.param("\rAdmin\rReviewer\r", ["Admin\rReviewer"], id="rest-bare-cr-padded"),
    pytest.param("Admin,x", ["Admin", "x"], id="rest-divides-name-with-comma"),
    pytest.param("[]", [], id="http-empty"),
    pytest.param("[ ]", [], id="http-empty-space"),
    pytest.param("[Admin]", ["Admin"], id="http-one"),
    pytest.param("[Admin Reviewer]", ["Admin", "Reviewer"], id="http-two"),
    pytest.param("[Admin  Reviewer]", ["Admin", "Reviewer"], id="http-double-space"),
    pytest.param(" [Admin] ", ["Admin"], id="http-padded"),
    pytest.param("[Admin,Reviewer]", ["Admin,Reviewer"], id="http-name-with-comma"),
    pytest.param("[Admin\tReviewer]", ["Admin\tReviewer"], id="http-tab-not-split"),
    pytest.param('["Admin","Reviewer"]', ["Admin", "Reviewer"], id="json-two"),
    pytest.param('["Admin"]', ["Admin"], id="json-one"),
]

# Values that must yield no group, or only the literal text, never "Admin".
ADVERSARIAL = [
    pytest.param("[Admin", [], id="unclosed-bracket"),
    pytest.param("Admin]", [], id="unopened-bracket"),
    pytest.param("[", [], id="lone-open"),
    pytest.param("]", [], id="lone-close"),
    pytest.param("[Admin][Reviewer]", [], id="two-bracket-groups"),
    pytest.param("[[Admin]]", [], id="nested-brackets"),
    pytest.param("[Admin] Reviewer", [], id="trailing-text-after-bracket"),
    pytest.param("Reviewer [Admin]", [], id="leading-text-before-bracket"),
    pytest.param('["\\u0041dmin"]', ['"\\u0041dmin"'], id="json-escape-not-decoded"),
    pytest.param('["Admin",]', ['"Admin",'], id="invalid-json-stays-literal"),
    pytest.param('["Admin", 1]', ['"Admin",', "1"], id="json-non-string-stays-literal"),
    pytest.param('["Admin",""]', ['"Admin",""'], id="json-empty-name-stays-literal"),
    pytest.param('"Admin"', ['"Admin"'], id="quoted-bare-not-unquoted"),
    pytest.param('"Admin" x', ['"Admin"', "x"], id="quoted-rest-not-unquoted"),
    pytest.param('["Admin" x]', ['"Admin"', "x"], id="quoted-http-not-unquoted"),
    pytest.param("admin", ["admin"], id="case-preserved"),
    pytest.param("[ADMIN]", ["ADMIN"], id="case-preserved-http"),
    pytest.param("\u0410dmin", ["\u0410dmin"], id="cyrillic-a"),
    pytest.param("[\u0410dmin]", ["\u0410dmin"], id="cyrillic-a-http"),
    pytest.param("\uff3bAdmin\uff3d", ["\uff3bAdmin\uff3d"], id="fullwidth-brackets"),
    pytest.param("\uff21dmin", ["\uff21dmin"], id="fullwidth-a"),
    pytest.param("Admin\u200b", ["Admin\u200b"], id="zero-width-space"),
    pytest.param("\u00a0Admin", ["\u00a0Admin"], id="nbsp-not-stripped"),
    pytest.param("[Admin\u00a0Reviewer]", ["Admin\u00a0Reviewer"], id="nbsp-not-split"),
    pytest.param("[Admin\u3000]", ["Admin\u3000"], id="ideographic-space-kept"),
    pytest.param(42, [], id="int"),
    pytest.param({"Admin": True}, [], id="dict"),
    pytest.param({"Admin"}, [], id="set"),
    pytest.param(b"Admin", [], id="bytes"),
]


@pytest.mark.parametrize("raw,expected", WELL_FORMED + ADVERSARIAL)
def test_groups_from_claim(raw, expected):
    assert groups_from_claim(raw) == expected


@pytest.mark.parametrize("raw,expected", WELL_FORMED + ADVERSARIAL)
def test_document_scope_and_adapter_read_the_claim_identically(raw, expected):
    claims = {"cognito:groups": raw}
    assert document_scope.caller_groups(claims) == expected
    assert api_adapter._coerce_groups(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["[Admin]", "[Reviewer Admin]", "Admin", "Admin,Reviewer", ["Admin"]],
)
def test_an_http_api_admin_is_unscoped(raw):
    assert document_scope.is_unscoped_caller({"cognito:groups": raw})


@pytest.mark.parametrize(
    "raw",
    [
        "[Admin",
        "Admin]",
        "[]",
        "[ ]",
        "[Admin][Reviewer]",
        "[admin]",
        "[\u0410dmin]",
        "\uff3bAdmin\uff3d",
        '["\\u0041dmin"]',
        '"Admin"',
        "[Reviewer]",
        "Admin\rReviewer",
        "Reviewer\rAdmin",
    ],
)
def test_no_malformed_or_lookalike_claim_is_unscoped(raw):
    assert not document_scope.is_unscoped_caller({"cognito:groups": raw})


@pytest.mark.parametrize(
    "raw",
    [42, {"Admin": True}, {"Admin"}, b"Admin", "[Admin", "Admin]", "[A][B]", "[[A]]"],
)
def test_a_claim_that_states_something_unreadable_is_flagged(raw):
    assert groups_from_claim(raw) == []
    assert is_unreadable_claim(raw)


@pytest.mark.parametrize(
    "raw",
    [None, "", "  ", [], (), "[]", "[ ]", " [ ] ", "Admin", "[Admin]", ["Admin"]],
)
def test_an_empty_or_readable_claim_is_not_flagged(raw):
    assert not is_unreadable_claim(raw)


def test_an_absent_claim_has_no_groups():
    assert document_scope.caller_groups({}) == []
    assert not document_scope.is_unscoped_caller({})


@pytest.mark.parametrize("raw,expected", WELL_FORMED + ADVERSARIAL)
def test_every_library_reader_reads_the_claim_as_the_parser_does(raw, expected):
    """The library's other readers of the claim agree with the parser on every form.

    Each of these used to parse the claim itself: a string was read as one group, or
    unwrapped with ``strip("[]")``, which reads the malformed ``"[Admin"`` as Admin.
    """
    from idp_common import testrun_documents, testset_scope
    from idp_common.review_queues import caller_scope
    from idp_common.workflows import api as workflows_api

    claims = {"cognito:groups": raw, "sub": "user-1"}
    assert testset_scope.caller_groups({"identity": {"claims": claims}}) == expected
    assert testrun_documents.groups_from_claims(claims) == expected
    assert caller_scope._groups(claims) == frozenset(expected)
    assert workflows_api.principal_from_claims(claims).groups == frozenset(expected)
