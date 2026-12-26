# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The live RBAC matrix drives the one-document reads with a document it seeds.

getDocument, the four version and history reads and the three object reads refuse
a Viewer or Reviewer (a caller without Test Studio) a key no document is tracked
under, with the refusal a withheld document gets, so the expectations file's old
bogus keys made those allowed-role cells measure that per-document rule instead of
the group floor: ten read "DENIED but allowed" and six "could not be run". The
harness now seeds one tracking row for a document every matrix role may read,
points all eight operations at it, and removes it in teardown. The resolver half
(such a row is admitted to a Viewer and a Reviewer) is asserted here against the
real ``idp_common.document_scope`` and object-read rules, so a row shape they would
refuse fails offline rather than on the next live run.
"""

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


h = _load("_rbac_harness_matrix_document", ROOT / "scripts" / "test_api_rbac.py")
EXPECTED = h.load_expectations()[0]
FIELDS = (
    *h.MATRIX_DOCUMENT_ARGS,
    *h.MATRIX_DOCUMENT_URI_FIELDS,
    *h.MATRIX_DOCUMENT_URI_LIST_FIELDS,
)


class _FakeAws:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def __call__(self, *args, region=None):
        self.calls.append(args)
        if self.fail:
            raise RuntimeError("AccessDenied")
        return ""


def _ops():
    return {f: json.loads(json.dumps(EXPECTED[f])) for f in FIELDS}


@pytest.fixture
def harness(monkeypatch):
    fake = _FakeAws()
    monkeypatch.setattr(h, "aws", fake)
    monkeypatch.setattr(h, "_input_bucket", lambda ctx: "input-bucket")
    monkeypatch.setattr(
        h,
        "_stack_resource",
        lambda ctx, logical: "Tracking" if logical == "TrackingTable" else "",
    )
    return fake


def _put_item(fake):
    (put,) = [c for c in fake.calls if c[1] == "put-item"]
    assert put[put.index("--table-name") + 1] == "Tracking"
    return json.loads(put[put.index("--item") + 1])


@pytest.mark.parametrize("field", sorted(h.MATRIX_DOCUMENT_ARGS))
def test_the_expectations_file_leaves_the_document_key_to_the_harness(field):
    name = h.MATRIX_DOCUMENT_ARGS[field]
    assert EXPECTED[field]["args"][name] == h.RESOLVED_AT_RUNTIME
    # The object the cell names is recorded now, so the Strict-isolation skip
    # for an unrecorded object no longer describes it.
    assert "strict_refusal" not in EXPECTED[field]


def test_every_field_is_pointed_at_the_one_seeded_document(harness):
    ops = _ops()
    ctx = {"region": "us-west-2", "stack": "s"}
    skip = h.apply_dynamic_args(ops, ctx, {})
    assert not skip & set(FIELDS)
    item = _put_item(harness)
    key = item["ObjectKey"]["S"]
    assert item["PK"] == {"S": f"doc#{key}"}
    assert item["SK"] == {"S": "none"}
    for field, name in h.MATRIX_DOCUMENT_ARGS.items():
        args = ops[field]["args"]
        assert args[name] == key
        # The other arguments (run ids) are the expectations file's.
        rest = {k: v for k, v in EXPECTED[field]["args"].items() if k != name}
        assert {k: v for k, v in args.items() if k != name} == rest
    uri = f"s3://input-bucket/{key}"
    for field in h.MATRIX_DOCUMENT_URI_FIELDS:
        assert ops[field]["args"] == {"s3Uri": uri}
    for field in h.MATRIX_DOCUMENT_URI_LIST_FIELDS:
        assert ops[field]["args"] == {"files": [{"s3Uri": uri}]}


def test_the_seeded_row_is_one_every_matrix_role_may_read(harness):
    """Checked against the real rules rather than restated: a Viewer and a Reviewer
    are admitted by the document reads' Test Studio rule and by the object-read
    path's, and the profile is one ``MATRIX_SCOPE`` covers."""
    from idp_common import document_scope, testrun_documents
    from idp_common.config_scope import scope_allows

    h.apply_dynamic_args(_ops(), {"region": "us-west-2", "stack": "s"}, {})
    item = _put_item(harness)
    key = item["ObjectKey"]["S"]
    row = {k: next(iter(v.values())) for k, v in item.items()}

    assert not testrun_documents.has_test_run_marker(row)
    assert row["HITLStatus"] == h.MATRIX_DOCUMENT_HITL_STATUS
    assert testrun_documents.candidate_run_id(key) is None
    assert scope_allows(list(h.MATRIX_SCOPE), row["ConfigVersion"])
    assert int(row["ExpiresAfter"]) > time.time()
    for groups in (["Viewer"], ["Reviewer"]):
        document_scope.assert_not_hidden_test_run_document(
            {"cognito:groups": groups},
            key,
            tracking_table=lambda: pytest.fail("the row is handed in"),
            item=row,
        )

    # The object-read path's own copy, which imports its sibling modules by bare
    # name. A module of the same name another suite already imported (there is a
    # `cognito_groups` under scripts/security/live_checks) must not stand in for a
    # sibling, so those are set aside first; afterwards the sibling modules this
    # import added are removed and the set-aside ones are put back, so no other
    # test sees a difference. Only siblings: a library module first imported here
    # (boto3, botocore) stays, because the loaded copy keeps references to it, and
    # evicting it would leave a later import with a second copy of its classes.
    lambda_dir = ROOT / "nested" / "api-resolvers" / "src" / "lambda"
    lambda_dir = lambda_dir / "get_file_contents_resolver"
    siblings = {path.stem for path in lambda_dir.glob("*.py")}
    set_aside = {name: sys.modules.pop(name) for name in siblings & set(sys.modules)}
    before = set(sys.modules)
    sys.path.insert(0, str(lambda_dir))
    try:
        reader = _load("_gfc_document_scope", lambda_dir / "document_scope.py")
    finally:
        sys.path.remove(str(lambda_dir))
        for name in (set(sys.modules) - before) & siblings:
            del sys.modules[name]
        sys.modules.update(set_aside)

    class _Resolver:
        def owning_record(self, candidates):
            return (key, row) if key in candidates else None

        def run_exists(self, _run_id):
            return False

    reader.assert_not_test_run_document(
        "input-bucket", key, _Resolver(), input_bucket="input-bucket"
    )


def test_it_removes_the_seeded_document(harness):
    ctx = {"region": "us-west-2", "stack": "s"}
    h.apply_dynamic_args(_ops(), ctx, {})
    key = _put_item(harness)["ObjectKey"]["S"]
    h.cleanup_seeded_matrix_document(ctx)
    (delete,) = [c for c in harness.calls if c[1] == "delete-item"]
    assert json.loads(delete[delete.index("--key") + 1]) == {
        "PK": {"S": f"doc#{key}"},
        "SK": {"S": "none"},
    }


def test_a_document_it_cannot_seed_skips_every_field(harness):
    harness.fail = True
    skip = h.apply_dynamic_args(_ops(), {"region": "us-west-2", "stack": "s"}, {})
    assert set(FIELDS) <= skip


def test_a_fixed_key_in_the_expectations_file_is_refused(harness):
    ops = _ops()
    ops["getDocument"]["args"] = {"ObjectKey": "__nonexistent__.pdf"}
    with pytest.raises(ValueError, match="__resolved-at-runtime__"):
        h.apply_dynamic_args(ops, {"region": "us-west-2", "stack": "s"}, {})


@pytest.mark.parametrize(
    "field,args",
    [
        ("getFileContents", {"s3Uri": "s3://some-bucket/a.pdf"}),
        ("getFilePresignedUrl", {"s3Uri": "s3://some-bucket/a.pdf"}),
        ("getFilePresignedUrls", {"files": [{"s3Uri": "s3://some-bucket/a.pdf"}]}),
    ],
)
def test_a_fixed_uri_in_the_expectations_file_is_refused(harness, field, args):
    """The URI arguments are rebuilt from the stack, so a real one written into the
    expectations file would be discarded without a word."""
    ops = _ops()
    ops[field]["args"] = args
    with pytest.raises(ValueError, match=f"^{field}: its s3Uri must be"):
        h.apply_dynamic_args(ops, {"region": "us-west-2", "stack": "s"}, {})


def test_the_expectations_file_leaves_every_document_uri_to_the_harness():
    ops = _ops()
    for field in h.MATRIX_DOCUMENT_URI_FIELDS:
        assert ops[field]["args"] == {"s3Uri": h.MATRIX_DOCUMENT_URI_PLACEHOLDER}
    for field in h.MATRIX_DOCUMENT_URI_LIST_FIELDS:
        assert ops[field]["args"] == {
            "files": [{"s3Uri": h.MATRIX_DOCUMENT_URI_PLACEHOLDER}]
        }


def test_it_waits_until_the_restricted_role_is_served_the_document(
    harness, monkeypatch
):
    """The dispatcher reads the row with an eventually-consistent GetItem, so the
    first call after the put can find no row and be refused as for a missing key."""
    answers = iter([403, 403, 200])
    seen = []

    def call_body(api_base, field, args, token):
        seen.append((field, token))
        return next(answers), "{}"

    monkeypatch.setattr(h, "call_body", call_body)
    monkeypatch.setattr(h, "_sleep", lambda _s: None)
    ctx = {"region": "us-west-2", "stack": "s", "api_base": "https://api"}
    h.apply_dynamic_args(_ops(), ctx, {"Viewer": "viewer-token"})
    assert seen == [("getDocument", "viewer-token")] * 3


#: The roles the matrix drives that hold no Test Studio group, so a key no document
#: is tracked under is refused to them on every operation that names a document.
_WITHOUT_TEST_STUDIO = ("Viewer", "Reviewer")


def _admits(cfg, role):
    groups = cfg.get("groups")
    return groups in ("ANY_GROUP", "ANY") or (
        isinstance(groups, list) and role in groups
    )


def test_every_document_key_a_restricted_role_is_driven_with_is_one_it_may_name():
    """Universe closure over the operations a Viewer or Reviewer is admitted to that
    name one document by key: each is driven with the seeded document, or with an
    empty key its resolver refuses as a bad argument before reading anything, or
    declares that role object-scoped. A bogus key anywhere else makes that cell
    measure the untracked-key rule instead of the group floor."""
    unmeasured = []
    for field, cfg in h.load_expectations()[0].items():
        args = cfg.get("args") or {}
        for name in ("objectKey", "ObjectKey"):
            if name not in args:
                continue
            for role in _WITHOUT_TEST_STUDIO:
                if not _admits(cfg, role):
                    continue
                if role in (cfg.get("object_scoped_roles") or []):
                    continue
                if args[name] == "":
                    continue
                if h.MATRIX_DOCUMENT_ARGS.get(field) == name:
                    assert args[name] == h.RESOLVED_AT_RUNTIME, field
                    continue
                unmeasured.append(f"{field} ({role}): {name}={args[name]!r}")
    assert unmeasured == []


def test_the_seeded_documents_review_is_finished():
    """The legacy review operations the matrix drives with the seeded document
    refuse a finished review to every role before acting on it, which is what keeps
    an Admin's call from claiming or completing it."""
    from idp_common.review_queues.statuses import (
        is_review_finished,
        normalize_hitl_status,
    )

    assert is_review_finished(h.MATRIX_DOCUMENT_HITL_STATUS)
    assert not normalize_hitl_status(h.MATRIX_DOCUMENT_HITL_STATUS).queue_managed
