# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the document_versions_resolver Lambda."""

import importlib
import json
import os
import sys
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from tests.unit import scope_tables as st

LAMBDA_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../nested/api-resolvers/src/lambda/document_versions_resolver",
    )
)


@pytest.fixture()
def mod(monkeypatch):
    monkeypatch.setenv("OUTPUT_BUCKET", "out-bucket")
    monkeypatch.setenv("INPUT_BUCKET", "in-bucket")
    monkeypatch.setenv("TRACKING_TABLE", "tracking")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    sys.path.insert(0, LAMBDA_DIR)
    if "index" in sys.modules:
        del sys.modules["index"]
    module = importlib.import_module("index")
    yield module
    sys.path.remove(LAMBDA_DIR)
    sys.modules.pop("index", None)


def _event(field, **args):
    return {
        "info": {"fieldName": field},
        "arguments": args,
        "identity": {"claims": {"cognito:groups": ["Admin"]}},
    }


@pytest.mark.unit
class TestListAndGet:
    def test_list_document_versions(self, mod):
        mod.document_service = MagicMock()
        mod.document_service.list_document_runs.return_value = [
            {
                "RunId": "20250707T141530Z-a",
                "SK": "run#20250707T141530Z-a",
                "ObjectKey": "k",
                "FileCount": 5,
                "Sections": [{"Id": "1", "Class": "W2", "OutputJSONUri": "s3://o/k"}],
            }
        ]
        out = mod.handler(_event("listDocumentVersions", objectKey="k"), None)
        assert len(out) == 1
        assert out[0]["RunId"] == "20250707T141530Z-a"
        assert out[0]["Sections"][0]["Class"] == "W2"

    def test_sections_carry_confidence_alerts_and_issues(self, mod):
        """The UI's "Low Confidence Fields" count / section Status read these
        off the snapshot — dropping them made every historical section look
        clean (count 0, no issues)."""
        mod.document_service = MagicMock()
        mod.document_service.list_document_runs.return_value = [
            {
                "RunId": "r1",
                "SK": "run#r1",
                "ObjectKey": "k",
                "Sections": [
                    {
                        "Id": "1",
                        "Class": "W2",
                        "OutputJSONUri": "s3://o/k",
                        "ConfidenceThresholdAlerts": [
                            {
                                "attributeName": "WagesTips",
                                "confidence": 0.42,
                                "confidenceThreshold": 0.8,
                            }
                        ],
                        "ProcessingIssues": [
                            {
                                "stage": "assessment",
                                "severity": "warning",
                                "code": "assessment_incomplete",
                                "message": "some rows unscored",
                                "rootCause": "truncation",
                                # Stored-only blob: must not be returned (not
                                # part of the GraphQL ProcessingIssue type).
                                "details": '{"big": "blob"}',
                            }
                        ],
                    }
                ],
            }
        ]
        out = mod.handler(_event("listDocumentVersions", objectKey="k"), None)
        section = out[0]["Sections"][0]
        assert section["ConfidenceThresholdAlerts"][0]["attributeName"] == "WagesTips"
        assert section["ConfidenceThresholdAlerts"][0]["confidence"] == 0.42
        issue = section["ProcessingIssues"][0]
        assert issue["code"] == "assessment_incomplete"
        assert issue["rootCause"] == "truncation"
        assert "details" not in issue
        assert issue["lowerBound"] is None
        assert issue["extractedCount"] is None

    def test_a_lower_bound_issue_keeps_its_flag(self, mod):
        """A sharded section's multi-instance count is "at least N" (#772); the
        version panel's record-count badge reads ``lowerBound`` to say so."""
        mod.document_service = MagicMock()
        mod.document_service.list_document_runs.return_value = [
            {
                "RunId": "r1",
                "SK": "run#r1",
                "ObjectKey": "k",
                "Sections": [
                    {
                        "Id": "1",
                        "Class": "Statement",
                        "OutputJSONUri": "s3://o/k",
                        "InstanceCount": 3,
                        "ProcessingIssues": [
                            {
                                "stage": "extraction",
                                "severity": "warning",
                                "code": "extraction_multi_instance_suspected",
                                "message": "at least 3",
                                "lowerBound": True,
                                "extractedCount": 2,
                                "details": '{"lower_bound": true}',
                            }
                        ],
                    }
                ],
            }
        ]
        out = mod.handler(_event("listDocumentVersions", objectKey="k"), None)
        issue = out[0]["Sections"][0]["ProcessingIssues"][0]
        assert issue["lowerBound"] is True
        # The popover says "2 of at least 3" from it (#753).
        assert issue["extractedCount"] == 2
        assert "details" not in issue

    def test_sections_from_pre_snapshot_runs_default_to_empty_lists(self, mod):
        """Runs recorded before the quality data was snapshotted have no such
        keys; emit [] (not null) so the UI's Array.isArray() checks match the
        live-document path."""
        mod.document_service = MagicMock()
        mod.document_service.list_document_runs.return_value = [
            {
                "RunId": "r1",
                "SK": "run#r1",
                "ObjectKey": "k",
                "Sections": [{"Id": "1", "Class": "W2", "OutputJSONUri": "s3://o/k"}],
            }
        ]
        out = mod.handler(_event("listDocumentVersions", objectKey="k"), None)
        section = out[0]["Sections"][0]
        assert section["ConfidenceThresholdAlerts"] == []
        assert section["ProcessingIssues"] == []

    def test_sections_carry_exclusion_flags(self, mod):
        """The "Skipped" badge is the only explanation a user gets for why an
        excluded section's panels are empty. This shaping is an explicit
        allow-list, so an omitted key is silently dropped from every historical
        view (GitHub #704)."""
        mod.document_service = MagicMock()
        mod.document_service.list_document_runs.return_value = [
            {
                "RunId": "r1",
                "SK": "run#r1",
                "ObjectKey": "k",
                "Sections": [
                    {
                        "Id": "1",
                        "Class": "Instructions",
                        "OutputJSONUri": "s3://o/k",
                        "Excluded": True,
                        "ExclusionReason": "instructions",
                    },
                    {"Id": "2", "Class": "W2", "OutputJSONUri": "s3://o/k2"},
                ],
            }
        ]
        out = mod.handler(_event("listDocumentVersions", objectKey="k"), None)
        skipped, normal = out[0]["Sections"]
        assert skipped["Excluded"] is True
        assert skipped["ExclusionReason"] == "instructions"
        # Runs recorded before the flags were snapshotted have no such keys.
        assert normal["Excluded"] is False
        assert normal["ExclusionReason"] is None

    def test_classification_confidence_is_shaped_as_a_number(self, mod):
        """Class confidence and reason survive into a historical view.

        DynamoDB returns numbers as Decimal and this resolver serializes with
        json.dumps(default=str), which would emit a Float field as the STRING
        "0.83" — hence the explicit float coercion. Runs recorded before #673
        have no such keys and must read as not scored (None), not 0.0.
        """
        from decimal import Decimal

        mod.document_service = MagicMock()
        mod.document_service.list_document_runs.return_value = [
            {
                "RunId": "r1",
                "SK": "run#r1",
                "ObjectKey": "k",
                "Sections": [
                    {
                        "Id": "1",
                        "Class": "W2",
                        "OutputJSONUri": "s3://o/k",
                        "Confidence": Decimal("0.83"),
                    },
                    {"Id": "2", "Class": "W2", "OutputJSONUri": "s3://o/k2"},
                ],
                "Pages": [
                    {
                        "Id": 1,
                        "Class": "W2",
                        "ClassConfidence": Decimal("0.83"),
                        "ClassReason": "Box 1 wage labels",
                    },
                    {"Id": 2, "Class": "W2"},
                ],
            }
        ]
        out = mod.handler(_event("listDocumentVersions", objectKey="k"), None)
        scored_section, unscored_section = out[0]["Sections"]
        scored_page, unscored_page = out[0]["Pages"]

        assert scored_section["Confidence"] == 0.83
        assert isinstance(scored_section["Confidence"], float)
        assert unscored_section["Confidence"] is None
        assert scored_page["ClassConfidence"] == 0.83
        assert isinstance(scored_page["ClassConfidence"], float)
        assert scored_page["ClassReason"] == "Box 1 wage labels"
        assert unscored_page["ClassConfidence"] is None
        assert unscored_page["ClassReason"] is None

    def test_get_document_version_includes_files(self, mod, monkeypatch):
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = {
            "RunId": "r1",
            "SK": "run#r1",
            "ObjectKey": "k",
            "Sections": [],
        }
        monkeypatch.setattr(
            mod,
            "load_run_manifest",
            lambda *a, **k: {
                "files": [
                    {"key": "k/sections/1/result.json", "version_id": "v1", "size": 10}
                ]
            },
        )
        out = mod.handler(_event("getDocumentVersion", objectKey="k", runId="r1"), None)
        assert out["Files"][0]["VersionId"] == "v1"

    def test_get_missing_version_returns_none(self, mod):
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = None
        out = mod.handler(
            _event("getDocumentVersion", objectKey="k", runId="nope"), None
        )
        assert out is None


@pytest.mark.unit
class TestDelete:
    def test_delete_requires_admin(self, mod, monkeypatch):
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = {"SK": "run#r1"}
        monkeypatch.setattr(mod, "delete_run_artifacts", lambda *a, **k: 3)
        event = _event("deleteDocumentVersion", objectKey="k", runId="r1")
        event["identity"]["claims"]["cognito:groups"] = ["Author"]
        # Unscoped, so it is the Admin check below that refuses -- not the
        # configuration-scope check the handler applies first.
        monkeypatch.setattr(
            mod.document_scope, "resolve_caller_scope", lambda *a, **k: None
        )
        with pytest.raises(PermissionError, match="requires Admin group"):
            mod.handler(event, None)

    def test_delete_admin_ok(self, mod, monkeypatch):
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = {
            "RunId": "r1",
            "SK": "run#r1",
        }
        # r1 is NOT the newest (r2 is), so deletion is allowed.
        mod.document_service.list_document_runs.return_value = [
            {"RunId": "r2", "SK": "run#r2"},
            {"RunId": "r1", "SK": "run#r1"},
        ]
        seen = {}
        monkeypatch.setattr(
            mod, "delete_run_artifacts", lambda *a, **k: seen.update(k) or 3
        )
        out = mod.handler(
            _event("deleteDocumentVersion", objectKey="k", runId="r1"), None
        )
        assert out is True
        mod.document_service.delete_document_run.assert_called_once_with("k", "r1")
        # The input bucket is what keeps a nested document's versions out of it.
        assert seen == {"input_bucket": "in-bucket"}

    def test_delete_without_an_input_bucket_deletes_nothing(self, mod, monkeypatch):
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = {"RunId": "r1"}
        mod.document_service.list_document_runs.return_value = [
            {"RunId": "r2"},
            {"RunId": "r1"},
        ]
        deleted = MagicMock()
        monkeypatch.setattr(mod, "delete_run_artifacts", deleted)
        monkeypatch.setattr(mod, "input_bucket", None)

        with pytest.raises(RuntimeError, match="INPUT_BUCKET"):
            mod.handler(
                _event("deleteDocumentVersion", objectKey="k", runId="r1"), None
            )
        deleted.assert_not_called()
        mod.document_service.delete_document_run.assert_not_called()

    def test_cannot_delete_current_version(self, mod, monkeypatch):
        """Deleting the newest run would destroy the live document's outputs."""
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = {
            "RunId": "r2",
            "SK": "run#r2",
        }
        mod.document_service.list_document_runs.return_value = [
            {"RunId": "r2", "SK": "run#r2"},
            {"RunId": "r1", "SK": "run#r1"},
        ]
        deleted = {"called": False}
        monkeypatch.setattr(
            mod, "delete_run_artifacts", lambda *a, **k: deleted.update(called=True)
        )
        with pytest.raises(ValueError, match="current"):
            mod.handler(
                _event("deleteDocumentVersion", objectKey="k", runId="r2"), None
            )
        # Must not have touched S3 or the record.
        assert deleted["called"] is False
        mod.document_service.delete_document_run.assert_not_called()


@pytest.mark.unit
class TestCompare:
    def test_diff_detects_changed_value(self, mod, monkeypatch):
        mod.document_service = MagicMock()
        runs = {
            "rA": {
                "SK": "run#rA",
                "ConfigVersion": "v1",
                "Sections": [
                    {
                        "Id": "1",
                        "Class": "Invoice",
                        "OutputJSONUri": "s3://out-bucket/k/sections/1/result.json",
                    }
                ],
            },
            "rB": {
                "SK": "run#rB",
                "ConfigVersion": "v2",
                "Sections": [
                    {
                        "Id": "1",
                        "Class": "Invoice",
                        "OutputJSONUri": "s3://out-bucket/k/sections/1/result.json",
                    }
                ],
            },
        }
        mod.document_service.get_document_run.side_effect = lambda ok, rid: runs[rid]
        monkeypatch.setattr(mod, "load_run_manifest", lambda *a, **k: {"files": []})

        results = {
            "rA": {"inference_result": {"total": "100.00", "vendor": "Acme"}},
            "rB": {"inference_result": {"total": "125.00", "vendor": "Acme"}},
        }

        # Patch _load_section_results directly for determinism
        monkeypatch.setattr(
            mod,
            "_load_section_results",
            lambda ok, run, rid: (
                {
                    "Invoice": {
                        "class": "Invoice",
                        "result": results[rid]["inference_result"],
                    }
                },
                [],
            ),
        )

        out = mod.handler(
            _event("compareDocumentVersions", objectKey="k", runIdA="rA", runIdB="rB"),
            None,
        )
        parsed = json.loads(out)
        assert parsed["identical"] is False
        invoice = [s for s in parsed["sections"] if s["section"] == "Invoice"][0]
        assert invoice["status"] == "changed"
        change = [c for c in invoice["changes"] if c["path"] == "total"][0]
        assert change["a"] == "100.00"
        assert change["b"] == "125.00"

    def test_identical_runs(self, mod, monkeypatch):
        mod.document_service = MagicMock()
        run = {"SK": "run#r", "Sections": [{"Id": "1", "Class": "Invoice"}]}
        mod.document_service.get_document_run.return_value = run
        monkeypatch.setattr(
            mod,
            "_load_section_results",
            lambda ok, r, rid: (
                {"Invoice": {"class": "Invoice", "result": {"a": 1}}},
                [],
            ),
        )
        out = mod.handler(
            _event("compareDocumentVersions", objectKey="k", runIdA="r1", runIdB="r2"),
            None,
        )
        assert json.loads(out)["identical"] is True


@pytest.mark.unit
class TestConfigurationScope:
    """Every field acts on one document's runs, so the caller's scope must cover it."""

    @pytest.fixture()
    def scoped(self, mod, monkeypatch):
        monkeypatch.setenv("USERS_TABLE_NAME", st.USERS)
        monkeypatch.setenv("TRACKING_TABLE", st.TRACKING)
        monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            st.make_tables(ddb)
            mod._dynamodb = ddb
            mod._user_scope_cache.clear()
            mod.document_service = MagicMock()
            mod.document_service.list_document_runs.return_value = []
            yield mod

    @staticmethod
    def _ev(field, key, email, *groups, **args):
        return {
            "info": {"fieldName": field},
            "arguments": {"objectKey": key, **args},
            "identity": {"claims": st.claims(email, *groups)},
        }

    @pytest.mark.parametrize(
        "field,args",
        [
            ("listDocumentVersions", {}),
            ("getDocumentVersion", {"runId": "r1"}),
            ("compareDocumentVersions", {"runIdA": "r1", "runIdB": "r2"}),
        ],
    )
    def test_a_scoped_caller_is_refused_another_profiles_document(
        self, scoped, field, args
    ):
        with pytest.raises(PermissionError, match="^Unauthorized"):
            scoped.handler(
                self._ev(field, st.OUT_OF_SCOPE_KEY, st.SCOPED_EMAIL, "Viewer", **args),
                None,
            )
        scoped.document_service.get_document_run.assert_not_called()

    def test_a_scoped_caller_reaches_their_own_document(self, scoped):
        out = scoped.handler(
            self._ev(
                "listDocumentVersions", st.IN_SCOPE_KEY, st.SCOPED_EMAIL, "Viewer"
            ),
            None,
        )
        assert out == []
        scoped.document_service.list_document_runs.assert_called_once_with(
            st.IN_SCOPE_KEY
        )

    def test_an_admin_and_an_unscoped_user_are_unaffected(self, scoped):
        for email, group in (("admin@example.com", "Admin"), (st.OPEN_EMAIL, "Viewer")):
            assert (
                scoped.handler(
                    self._ev("listDocumentVersions", st.OUT_OF_SCOPE_KEY, email, group),
                    None,
                )
                == []
            )

    @pytest.mark.parametrize(
        "field,args",
        [
            ("listDocumentVersions", {}),
            ("getDocumentVersion", {"runId": "r1"}),
            ("compareDocumentVersions", {"runIdA": "r1", "runIdB": "r2"}),
        ],
    )
    def test_a_test_run_document_is_refused_to_a_role_without_test_studio(
        self, scoped, field, args
    ):
        key = "run-7/inv.pdf"
        scoped._dynamodb.Table(st.TRACKING).put_item(
            Item={"PK": f"doc#{key}", "SK": "none", "TestSetId": "set-1"}
        )
        for group in ("Viewer", "Reviewer"):
            with pytest.raises(PermissionError, match="^Unauthorized"):
                scoped.handler(self._ev(field, key, st.OPEN_EMAIL, group, **args), None)
        scoped.document_service.get_document_run.assert_not_called()
        scoped.document_service.list_document_runs.assert_not_called()
        # An Author reaches it, and a Viewer still reaches an upload.
        assert (
            scoped.handler(
                self._ev("listDocumentVersions", key, st.OPEN_EMAIL, "Author"), None
            )
            == []
        )
        scoped._dynamodb.Table(st.TRACKING).put_item(
            Item={"PK": "doc#up/inv.pdf", "SK": "none"}
        )
        assert (
            scoped.handler(
                self._ev("listDocumentVersions", "up/inv.pdf", st.OPEN_EMAIL, "Viewer"),
                None,
            )
            == []
        )

    @pytest.mark.parametrize(
        "field,args",
        [
            ("listDocumentVersions", {}),
            ("getDocumentVersion", {"runId": "r1"}),
            ("listDocumentHistory", {}),
        ],
    )
    def test_an_untracked_key_is_refused_like_a_withheld_one(self, scoped, field, args):
        # A role without Test Studio gets the same answer for a key under a run's
        # folder, a key under any other folder, and a run's document, so the answer
        # does not say which runs or documents exist.
        scoped._dynamodb.Table(st.TRACKING).put_item(
            Item={"PK": "testrun#run-7", "SK": "metadata"}
        )
        scoped._dynamodb.Table(st.TRACKING).put_item(
            Item={"PK": "doc#run-7/inv.pdf", "SK": "none", "TestSetId": "set-1"}
        )
        answers = set()
        for key in ("run-7/missing.pdf", "nowhere/missing.pdf", "run-7/inv.pdf"):
            with pytest.raises(PermissionError) as refused:
                scoped.handler(
                    self._ev(field, key, st.OPEN_EMAIL, "Viewer", **args), None
                )
            answers.add(str(refused.value))
        assert answers == {
            "Unauthorized: you are not permitted to act on that document."
        }
        # A role with Test Studio is answered as before for a missing key.
        assert (
            scoped.handler(
                self._ev(
                    "listDocumentVersions",
                    "nowhere/missing.pdf",
                    st.OPEN_EMAIL,
                    "Author",
                ),
                None,
            )
            == []
        )

    def test_strict_mode_refuses_an_unscoped_non_admin(self, scoped, monkeypatch):
        monkeypatch.setenv("TENANT_ISOLATION_MODE", "Strict")
        with pytest.raises(PermissionError):
            scoped.handler(
                self._ev(
                    "listDocumentVersions", st.IN_SCOPE_KEY, st.OPEN_EMAIL, "Viewer"
                ),
                None,
            )


@pytest.mark.unit
class TestAttributeLookup:
    """lookupDocumentsByAttribute and listIndexedAttributeKeys (#1851)."""

    @pytest.fixture()
    def stack(self, mod, monkeypatch):
        from idp_common import attribute_lookup as al
        from idp_common import page_tokens
        from tests.unit.test_attribute_lookup import TRACKING as TEMPLATE_TRACKING

        monkeypatch.setenv("USERS_TABLE_NAME", st.USERS)
        monkeypatch.setenv("TRACKING_TABLE", "lookup-tracking")
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "lookup-config")
        monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            st.make_users_table(ddb)
            tracking = ddb.create_table(
                TableName="lookup-tracking",
                KeySchema=TEMPLATE_TRACKING["KeySchema"],
                AttributeDefinitions=TEMPLATE_TRACKING["AttributeDefinitions"],
                GlobalSecondaryIndexes=[
                    {k: g[k] for k in ("IndexName", "KeySchema", "Projection")}
                    for g in TEMPLATE_TRACKING["GlobalSecondaryIndexes"]
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            config = ddb.create_table(
                TableName="lookup-config",
                KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "Configuration", "AttributeType": "S"}
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            al.IndexedKeysStore(config).put(["account_id"])
            for i, profile in enumerate(
                ["acme-invoices", "globex-w2", "acme-invoices", "acme-invoices"]
            ):
                key = f"doc{i}.pdf"
                attrs = {"account_id": "ACME-0042"}
                tracking.put_item(
                    Item={
                        "PK": f"doc#{key}",
                        "SK": "none",
                        "ObjectKey": key,
                        "ConfigVersion": profile,
                        "DocumentAttributes": attrs,
                    }
                )
                al.sync_document_lookups(tracking, key, attrs, ["account_id"])
            kms = boto3.client("kms", region_name="us-east-1")
            monkeypatch.setenv(
                "PAGE_TOKEN_KMS_KEY_ARN", kms.create_key()["KeyMetadata"]["Arn"]
            )
            page_tokens.clear_client_cache()
            mod._dynamodb = ddb
            mod._user_scope_cache.clear()
            yield mod
            page_tokens.clear_client_cache()

    @staticmethod
    def _ev(field, email, *groups, **args):
        claims = st.claims(email, *groups)
        claims["sub"] = f"sub-{email}"
        return {
            "info": {"fieldName": field},
            "arguments": args,
            "identity": {"claims": claims},
        }

    def _lookup(self, stack, email, *groups, **args):
        args.setdefault("key", "account_id")
        args.setdefault("value", json.dumps("ACME-0042"))
        return stack.handler(
            self._ev("lookupDocumentsByAttribute", email, *groups, **args), None
        )

    def test_a_scoped_caller_sees_only_documents_in_scope(self, stack):
        out = self._lookup(stack, st.SCOPED_EMAIL, "Viewer")
        assert sorted(d["ObjectKey"] for d in out["documents"]) == [
            "doc0.pdf",
            "doc2.pdf",
            "doc3.pdf",
        ]
        admin = self._lookup(stack, "admin@example.com", "Admin")
        assert len(admin["documents"]) == 4

    def test_the_page_token_is_sealed_bound_to_the_caller_and_resumes(self, stack):
        first = self._lookup(stack, st.SCOPED_EMAIL, "Viewer", limit=1)
        token = first["nextToken"]
        assert token and token.startswith("pt1.")
        # Sealed: the token does not name the document it resumes after.
        assert "doc" not in token
        seen = [d["ObjectKey"] for d in first["documents"]]
        while token:
            page = self._lookup(
                stack, st.SCOPED_EMAIL, "Viewer", limit=1, nextToken=token
            )
            seen += [d["ObjectKey"] for d in page["documents"]]
            token = page["nextToken"]
        assert sorted(seen) == ["doc0.pdf", "doc2.pdf", "doc3.pdf"]
        # Another caller, or another value, cannot use it.
        with pytest.raises(ValueError, match="BAD_CURSOR"):
            self._lookup(stack, st.OPEN_EMAIL, "Viewer", nextToken=first["nextToken"])
        with pytest.raises(ValueError, match="BAD_CURSOR"):
            self._lookup(
                stack,
                st.SCOPED_EMAIL,
                "Viewer",
                value=json.dumps("ACME-9999"),
                nextToken=first["nextToken"],
            )

    @staticmethod
    def _add_run_documents(stack):
        """Two Test Studio run documents holding the looked-up value: one marked by
        its row, one known only by its key's folder naming a run with a record."""
        from idp_common import attribute_lookup as al

        tracking = stack._dynamodb.Table("lookup-tracking")
        tracking.put_item(Item={"PK": "testrun#run-1", "SK": "metadata"})
        for key, extra in (
            ("x/marked.pdf", {"SubmissionSource": "test-studio"}),
            ("run-1/legacy.pdf", {}),
        ):
            attrs = {"account_id": "ACME-0042"}
            tracking.put_item(
                Item={
                    "PK": f"doc#{key}",
                    "SK": "none",
                    "ObjectKey": key,
                    "ConfigVersion": "acme-invoices",
                    "DocumentAttributes": attrs,
                    **extra,
                }
            )
            al.sync_document_lookups(tracking, key, attrs, ["account_id"])

    def test_a_viewer_is_not_shown_test_run_documents(self, stack):
        self._add_run_documents(stack)
        out = self._lookup(stack, st.OPEN_EMAIL, "Viewer")
        assert sorted(d["ObjectKey"] for d in out["documents"]) == [
            "doc0.pdf",
            "doc1.pdf",
            "doc2.pdf",
            "doc3.pdf",
        ]
        # The markers are read for the filter, not returned.
        assert all("SubmissionSource" not in d for d in out["documents"])

    @pytest.mark.parametrize("groups", [("Admin",), ("Author",), ("Viewer", "Author")])
    def test_a_role_with_test_studio_is_shown_them(self, stack, groups):
        self._add_run_documents(stack)
        out = self._lookup(stack, st.OPEN_EMAIL, *groups)
        keys = {d["ObjectKey"] for d in out["documents"]}
        assert {"x/marked.pdf", "run-1/legacy.pdf"} <= keys

    def test_a_viewers_token_still_resumes_past_a_hidden_document(self, stack):
        """The page's resume point can be a document the filter left out; the
        token is sealed, so it does not name it, and paging still reaches the end."""
        self._add_run_documents(stack)
        seen, token = [], None
        for _ in range(10):
            args = {"limit": 1, **({"nextToken": token} if token else {})}
            page = self._lookup(stack, st.OPEN_EMAIL, "Viewer", **args)
            seen += [d["ObjectKey"] for d in page["documents"]]
            token = page["nextToken"]
            if not token:
                break
            assert token.startswith("pt1.") and "run-1" not in token
        assert sorted(seen) == ["doc0.pdf", "doc1.pdf", "doc2.pdf", "doc3.pdf"]

    @pytest.mark.parametrize("groups", [("Reviewer",), ("Annotator",), ()])
    def test_groups_outside_the_document_list_are_refused(self, stack, groups):
        with pytest.raises(PermissionError, match="^Unauthorized"):
            self._lookup(stack, "admin@example.com", *groups)

    def test_a_key_that_is_not_indexed_is_a_bad_request(self, stack):
        with pytest.raises(ValueError, match="not indexed"):
            self._lookup(stack, "admin@example.com", "Admin", key="claim")

    def test_the_value_keeps_its_json_type(self, stack):
        out = self._lookup(stack, "admin@example.com", "Admin", value="42")
        assert out["documents"] == []
        with pytest.raises(ValueError):
            self._lookup(stack, "admin@example.com", "Admin", value="not json")

    def test_the_indexed_keys_are_readable_by_any_group_and_no_one_else(self, stack):
        out = stack.handler(
            self._ev("listIndexedAttributeKeys", st.SCOPED_EMAIL, "Reviewer"), None
        )
        assert out == {"keys": ["account_id"]}
        with pytest.raises(PermissionError):
            stack.handler(self._ev("listIndexedAttributeKeys", st.SCOPED_EMAIL), None)


@pytest.mark.unit
class TestDocumentHistory:
    """listDocumentHistory (IDP-0015): the version fields' scope and Test Studio
    rule, any group in scope, a sealed token bound to caller, document and kind."""

    @pytest.fixture()
    def stack(self, mod, monkeypatch):
        from idp_common import page_tokens
        from idp_common.document_history import DocumentHistoryEntry, to_item

        monkeypatch.setenv("USERS_TABLE_NAME", st.USERS)
        monkeypatch.setenv("TRACKING_TABLE", st.TRACKING)
        monkeypatch.setenv("HITL_TABLE_NAME", "scope-hitl")
        monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            _, tracking = st.make_tables(ddb)
            hitl = ddb.create_table(
                TableName="scope-hitl",
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            for key in (st.IN_SCOPE_KEY, st.OUT_OF_SCOPE_KEY):
                for i, event in enumerate(("uploaded", "rejected", "field_edited")):
                    tracking.put_item(
                        Item=to_item(
                            DocumentHistoryEntry.new(
                                key,
                                event,
                                source="doc",
                                source_id=f"s{i}",
                                actor="rev@example.com",
                                details={"note": "private note"},
                                now_ms=1_000 + i,
                            ),
                            None,
                        )
                    )
            hitl.put_item(
                Item={
                    "PK": f"DOC#{st.IN_SCOPE_KEY}",
                    "SK": f"H#{'0' * 21}#{500:013d}#ab12",
                    "At": "1970-01-01T00:00:00.500Z",
                    "Event": "claimed",
                    "Actor": "rev@example.com",
                    "Details": {},
                }
            )
            kms = boto3.client("kms", region_name="us-east-1")
            monkeypatch.setenv(
                "PAGE_TOKEN_KMS_KEY_ARN", kms.create_key()["KeyMetadata"]["Arn"]
            )
            page_tokens.clear_client_cache()
            mod._dynamodb = ddb
            mod._user_scope_cache.clear()
            mod._history_clients.clear()
            mod.s3_client = boto3.client("s3", region_name="us-east-1")
            yield mod
            mod._history_clients.clear()
            page_tokens.clear_client_cache()

    @staticmethod
    def _ev(email, *groups, **args):
        claims = st.claims(email, *groups)
        claims["sub"] = f"sub-{email}"
        return {
            "info": {"fieldName": "listDocumentHistory"},
            "arguments": args,
            "identity": {"claims": claims},
        }

    def _read(self, stack, email, *groups, **args):
        args.setdefault("objectKey", st.IN_SCOPE_KEY)
        return stack.handler(self._ev(email, *groups, **args), None)

    def test_history_scope_refused(self, stack):
        with pytest.raises(PermissionError, match="^Unauthorized"):
            self._read(stack, st.SCOPED_EMAIL, "Viewer", objectKey=st.OUT_OF_SCOPE_KEY)
        # In scope, the same caller reads it.
        out = self._read(stack, st.SCOPED_EMAIL, "Viewer")
        assert [e["event"] for e in out["entries"]] == [
            "field_edited",
            "rejected",
            "uploaded",
            "claimed",
        ]
        assert out["entries"][-1]["legacy"] is True

    def test_history_hidden_test_run_refused(self, stack):
        key = "run-7/inv.pdf"
        stack._dynamodb.Table(st.TRACKING).put_item(
            Item={"PK": f"doc#{key}", "SK": "none", "TestSetId": "set-1"}
        )
        for group in ("Viewer", "Reviewer"):
            with pytest.raises(PermissionError, match="^Unauthorized"):
                self._read(stack, st.OPEN_EMAIL, group, objectKey=key)
        assert self._read(stack, st.OPEN_EMAIL, "Author", objectKey=key) == {
            "entries": [],
            "nextToken": None,
        }

    @pytest.mark.parametrize(
        "groups", [("Admin",), ("Author",), ("Viewer",), ("Reviewer",), ("Annotator",)]
    )
    def test_history_any_group_in_scope_reads_notes(self, stack, groups):
        out = self._read(stack, st.OPEN_EMAIL, *groups, kind="REVIEW_RESULTS")
        assert [e["event"] for e in out["entries"]] == ["rejected"]
        assert json.loads(out["entries"][0]["details"]) == {"note": "private note"}
        assert out["entries"][0]["actor"] == "rev@example.com"

    def test_history_token_sealed_and_bound(self, stack):
        first = self._read(stack, st.SCOPED_EMAIL, "Viewer", limit=1)
        token = first["nextToken"]
        assert token and token.startswith("pt1.") and "hist" not in token
        seen = [e["id"] for e in first["entries"]]
        while token:
            page = self._read(
                stack, st.SCOPED_EMAIL, "Viewer", limit=1, nextToken=token
            )
            seen += [e["id"] for e in page["entries"]]
            token = page["nextToken"]
        assert len(seen) == 4 and len(set(seen)) == 4
        for other in (
            {"email": st.OPEN_EMAIL},
            {"kind": "FIELD_EDITS"},
            {"objectKey": "up/other.pdf"},
        ):
            args = {"limit": 1, "nextToken": first["nextToken"]}
            email = other.pop("email", st.SCOPED_EMAIL)
            if "objectKey" in other:
                email = "admin@example.com"
            with pytest.raises(ValueError, match="^BAD_CURSOR"):
                self._read(
                    stack,
                    email,
                    "Admin" if email == "admin@example.com" else "Viewer",
                    **args,
                    **other,
                )

    def test_history_limit_and_kind_are_validated(self, stack):
        assert (
            len(self._read(stack, "admin@example.com", "Admin", limit=500)["entries"])
            == 4
        )
        with pytest.raises(ValueError, match="^BAD_ARGUMENT"):
            self._read(stack, "admin@example.com", "Admin", kind="EVERYTHING")

    def test_history_without_a_hitl_table_skips_the_queue_history(
        self, stack, monkeypatch
    ):
        monkeypatch.delenv("HITL_TABLE_NAME")
        out = self._read(stack, "admin@example.com", "Admin")
        assert "claimed" not in [e["event"] for e in out["entries"]]


class TestAPastRunIsReadOnlyFromItsPinnedVersions:
    """A past run's section result is the object version its manifest pins. A
    section the manifest does not pin is reported unavailable for that run; the
    current object at the key is never read in its place, because it holds
    whatever was written last."""

    RUN = {
        "SK": "run#r",
        "Sections": [
            {
                "Id": "1",
                "Class": "Invoice",
                "OutputJSONUri": "s3://out-bucket/k/sections/1/result.json",
            }
        ],
    }

    def _bucket(self):
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="out-bucket")
        s3.put_bucket_versioning(
            Bucket="out-bucket", VersioningConfiguration={"Status": "Enabled"}
        )
        first = s3.put_object(
            Bucket="out-bucket",
            Key="k/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": "1"}}).encode(),
        )["VersionId"]
        s3.put_object(
            Bucket="out-bucket",
            Key="k/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": "rewritten"}}).encode(),
        )
        return s3, first

    def test_an_unpinned_section_is_unavailable_and_the_current_object_unread(
        self, mod, monkeypatch
    ):
        with mock_aws():
            s3, _first = self._bucket()
            mod.s3_client = s3
            monkeypatch.setattr(mod, "load_run_manifest", lambda *a, **k: {"files": []})
            results, unavailable = mod._load_section_results("k", self.RUN, "r")
        assert results == {}
        assert unavailable == [{"id": "1", "class": "Invoice"}]

    def test_a_pinned_section_reads_its_own_version(self, mod, monkeypatch):
        with mock_aws():
            s3, first = self._bucket()
            mod.s3_client = s3
            monkeypatch.setattr(
                mod,
                "load_run_manifest",
                lambda *a, **k: {
                    "files": [{"key": "k/sections/1/result.json", "version_id": first}]
                },
            )
            results, unavailable = mod._load_section_results("k", self.RUN, "r")
        assert results["1"]["result"] == {"total": "1"}
        assert unavailable == []

    def test_compare_leaves_out_a_section_either_run_cannot_account_for(
        self, mod, monkeypatch
    ):
        mod.document_service = MagicMock()
        mod.document_service.get_document_run.return_value = self.RUN
        answers = {
            "rA": ({"1": {"class": "Invoice", "result": {"total": "1"}}}, []),
            "rB": ({}, [{"id": "1", "class": "Invoice"}]),
        }
        monkeypatch.setattr(
            mod, "_load_section_results", lambda ok, run, rid: answers[rid]
        )
        out = json.loads(
            mod.handler(
                _event(
                    "compareDocumentVersions", objectKey="k", runIdA="rA", runIdB="rB"
                ),
                None,
            )
        )
        assert out["sections"] == []
        assert out["identical"] is False
        assert out["unavailableSections"]["b"] == [{"id": "1", "class": "Invoice"}]
