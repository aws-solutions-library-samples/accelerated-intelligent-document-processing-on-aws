# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the sample-document operations in upload_resolver.

Covers listSampleDocuments (manifest read) and uploadSampleDocument
(server-side copy of a bundled sample from the ConfigurationBucket into the
InputBucket, including config-version metadata and batch expansion).
"""

import hashlib
import importlib
import json
import os

import boto3
import pytest
from moto import mock_aws

CONFIG_BUCKET = "config-bucket"
INPUT_BUCKET = "input-bucket"
USERS_TABLE = "users-table"
CONFIG_TABLE = "configuration-table"

MANIFEST = {
    "schemaVersion": "1.0",
    "samples": [
        {
            "id": "bank-statement-multipage",
            "name": "Bank Statement (multi-page)",
            "description": "desc",
            "s3Key": "samples/bank-statement-multipage.pdf",
            "kind": "document",
            "fileCount": 1,
            "configId": "bank-statement-sample",
        },
        {
            "id": "w2",
            "name": "W-2 Forms",
            "description": "desc",
            "s3Key": "samples/w2/",
            "kind": "batch",
            "fileCount": 2,
            "configId": "fake-w2",
        },
    ],
}


#: The Configuration Profiles the fixture creates, with the revisions each keeps.
EXISTING_PROFILES = {"bank-statement-sample": (), "fake-w2": (), "chosen": (3,)}


def _put_profile(name, revisions=()):
    from idp_common.config.revisions import REVISION_INDEX_PREFIX

    table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
    table.put_item(Item={"Configuration": f"Config#{name}"})
    if revisions:
        table.put_item(
            Item={
                "Configuration": f"{REVISION_INDEX_PREFIX}#{name}",
                "Revisions": [{"revision": r} for r in revisions],
            }
        )


def _event(field, arguments=None, groups=("Admin",), email="user@example.com"):
    return {
        "info": {"fieldName": field},
        "arguments": arguments or {},
        # `email` is the configuration-scope lookup key. The dispatcher's Cognito
        # authorizer always supplies it; an identity carrying neither it nor a `sub`
        # cannot be placed and so is DENIED, which is what
        # test_an_identity_that_cannot_be_scoped_is_refused covers.
        "identity": {"claims": {"cognito:groups": list(groups), "email": email}},
    }


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setenv("CONFIGURATION_BUCKET", CONFIG_BUCKET)
    monkeypatch.setenv("INPUT_BUCKET", INPUT_BUCKET)
    # Every deployment wires the Output bucket: a new document's key is checked
    # against what it already holds (_assert_new_document_placement).
    monkeypatch.setenv("OUTPUT_BUCKET", OUTPUT)
    monkeypatch.setenv("TRACKING_TABLE", TRACKING)
    # The configuration-scope check on the resolved profile runs against REAL
    # tables under moto rather than a stub. It is a security control, and a stubbed
    # scope lookup proves only that the stub was called.
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("USERS_TABLE_NAME", USERS_TABLE)
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", CONFIG_TABLE)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=USERS_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "email", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "EmailIndex",
                    "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName=CONFIG_TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=CONFIG_BUCKET)
        s3.create_bucket(Bucket=INPUT_BUCKET)
        s3.create_bucket(Bucket=OUTPUT)
        ddb.create_table(
            TableName=TRACKING,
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
        s3.put_object(
            Bucket=CONFIG_BUCKET,
            Key="config_library/samples-manifest.json",
            Body=json.dumps(MANIFEST).encode(),
        )
        s3.put_object(
            Bucket=CONFIG_BUCKET,
            Key="samples/bank-statement-multipage.pdf",
            Body=b"%PDF-1.4 statement",
        )
        s3.put_object(Bucket=CONFIG_BUCKET, Key="samples/w2/W2_0.pdf", Body=b"%PDF a")
        s3.put_object(Bucket=CONFIG_BUCKET, Key="samples/w2/W2_1.pdf", Body=b"%PDF b")
        # The profiles the uploads below name. An upload naming a profile, or a
        # revision of one, that does not exist is refused.
        for name, revisions in EXISTING_PROFILES.items():
            _put_profile(name, revisions)

        # Import after the mock + env are in place so the module-level S3 client
        # is created against moto.
        import index

        importlib.reload(index)
        yield index, s3


@pytest.mark.unit
def test_list_sample_documents(resolver):
    index, _ = resolver
    result = index.handler(_event("listSampleDocuments", groups=("Viewer",)))
    assert result["success"] is True
    ids = {s["id"] for s in result["samples"]}
    assert ids == {"bank-statement-multipage", "w2"}


@pytest.mark.unit
def test_list_sample_documents_denies_unauthorized(resolver):
    index, _ = resolver
    with pytest.raises(PermissionError):
        index.handler(_event("listSampleDocuments", groups=("Reviewer",)))


@pytest.mark.unit
def test_upload_sample_document_copies_with_version_metadata(resolver):
    index, s3 = resolver
    result = index.handler(
        _event(
            "uploadSampleDocument",
            {
                "sampleId": "bank-statement-multipage",
                "prefix": "demo",
                "version": "bank-statement-sample",
            },
        )
    )
    assert result["success"] is True
    assert result["objectKeys"] == ["demo/bank-statement-multipage.pdf"]

    head = s3.head_object(Bucket=INPUT_BUCKET, Key="demo/bank-statement-multipage.pdf")
    assert head["Metadata"]["config-version"] == "bank-statement-sample"


@pytest.mark.unit
def test_upload_sample_document_batch_expands_all_files(resolver):
    index, s3 = resolver
    result = index.handler(
        _event("uploadSampleDocument", {"sampleId": "w2", "version": "fake-w2"})
    )
    assert result["success"] is True
    assert sorted(result["objectKeys"]) == ["W2_0.pdf", "W2_1.pdf"]
    listing = s3.list_objects_v2(Bucket=INPUT_BUCKET)
    assert {o["Key"] for o in listing["Contents"]} == {"W2_0.pdf", "W2_1.pdf"}


@pytest.mark.unit
def test_upload_sample_document_unknown_id(resolver):
    index, _ = resolver
    result = index.handler(_event("uploadSampleDocument", {"sampleId": "nope"}))
    assert result["success"] is False
    assert "Unknown sampleId" in result["error"]


@pytest.mark.unit
def test_an_s3_failure_listing_samples_is_reported_as_a_request_id(
    resolver, monkeypatch
):
    """The S3 error's text names the role and the bucket; the result does not."""
    from botocore.exceptions import ClientError

    index, _ = resolver

    def _refused(**_kwargs):
        raise ClientError(
            {
                "Error": {
                    "Code": "AccessDenied",
                    "Message": "User: arn:aws:sts::123456789012:assumed-role/R/fn",
                }
            },
            "GetObject",
        )

    monkeypatch.setattr(index.s3_client, "get_object", _refused)
    result = index.handler(_event("listSampleDocuments", groups=("Viewer",)))

    assert result["success"] is False
    assert result["error"].startswith("An unexpected server error occurred.")
    assert "123456789012" not in result["error"]


@pytest.mark.unit
def test_upload_sample_document_denies_viewer(resolver):
    index, _ = resolver
    with pytest.raises(PermissionError):
        index.handler(
            _event("uploadSampleDocument", {"sampleId": "w2"}, groups=("Viewer",))
        )


# ---------------------------------------------------------------------------
# Which bucket and key an upload may target
#
# `bucket` and `prefix` are request arguments, and this function's role holds write
# on every bucket the deployment uses, so the request is bounded here or not at all.
# Two controls, from the shared `s3_targets` rule: the same bucket allow-list the read
# path in get_file_contents_resolver applies, plus a write-once key rule that write
# paths consult and the read path does not.
#
# `test_a_legitimate_upload_still_succeeds` is the one that has to hold: this is a
# live path the UI uses on every document upload, so a control that over-refuses
# breaks uploading rather than protecting it.
# ---------------------------------------------------------------------------
@pytest.mark.unit
class TestTheUploadTargetIsConstrained:
    def test_a_legitimate_upload_still_succeeds(self, resolver):
        index, _ = resolver

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "invoice.pdf", "prefix": "lending"},
            )
        )

        assert result["objectKey"] == "lending/invoice.pdf"
        assert result["presignedUrl"]

    def test_an_upload_with_no_prefix_still_succeeds(self, resolver):
        index, _ = resolver

        result = index.handler(_event("uploadDocument", {"fileName": "scan.pdf"}))

        assert result["objectKey"] == "scan.pdf"

    def test_a_bucket_outside_the_deployment_is_refused(self, resolver):
        index, _ = resolver

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "bucket": "someone-elses-bucket"},
                )
            )

        assert str(excinfo.value).startswith("Unauthorized")
        assert "someone-elses-bucket" not in str(excinfo.value)

    def test_a_write_once_prefix_is_refused(self, resolver):
        """Some keys hold objects whose integrity comes from the key: written once,
        then read as the record of what happened."""
        index, _ = resolver

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "000001.json.gz",
                        "prefix": "config_revisions/default",
                        "bucket": CONFIG_BUCKET,
                    },
                )
            )

        assert str(excinfo.value).startswith("Unauthorized")

    def test_the_other_write_once_store_is_refused_too(self, resolver):
        index, _ = resolver

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "manifest.json",
                        "prefix": "mydoc.pdf/runs/20260101T000000Z-abc",
                    },
                )
            )

    def test_no_presigned_url_is_minted_for_a_refused_target(self, resolver):
        """The refusal has to precede the mint, or the capability already exists."""
        index, s3 = resolver
        minted = []
        original = index.s3_client.generate_presigned_post

        def _spy(**kwargs):
            minted.append(kwargs)
            return original(**kwargs)

        index.s3_client.generate_presigned_post = _spy
        try:
            with pytest.raises(PermissionError):
                index.handler(
                    _event(
                        "uploadDocument",
                        {"fileName": "x.pdf", "bucket": "someone-elses-bucket"},
                    )
                )
        finally:
            index.s3_client.generate_presigned_post = original

        assert minted == [], "a presigned URL was minted for a refused target"

    def test_a_sample_copy_into_a_write_once_prefix_is_refused(self, resolver):
        """The sample-copy path takes `prefix` from the request too.

        Uses the revision prefix rather than a run path: the run rule is scoped to the
        manifest object itself, and the copied file's name comes from the sample
        manifest, so a run path here would not land on the protected key. That the
        rule declines to refuse it is correct — see the note on WRITE_ONCE_KEY_RULES
        about why it is not widened to the whole `runs/` directory.
        """
        index, _ = resolver

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "uploadSampleDocument",
                    {
                        "sampleId": "bank-statement-multipage",
                        "prefix": "config_revisions/default",
                    },
                )
            )

    def test_a_document_merely_under_a_runs_path_is_not_refused(self, resolver):
        """The run rule protects the manifest, not every key beneath `runs/`.

        A document key can legitimately contain `runs` as a path segment, and
        refusing those would break uploads for the sake of a key nothing writes.
        """
        index, _ = resolver

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "report.pdf", "prefix": "2026/runs/january"},
            )
        )

        assert result["objectKey"] == "2026/runs/january/report.pdf"

    def test_a_sample_copy_to_an_ordinary_prefix_still_succeeds(self, resolver):
        index, _ = resolver

        result = index.handler(
            _event(
                "uploadSampleDocument",
                {"sampleId": "bank-statement-multipage", "prefix": "inbox"},
            )
        )

        assert result["success"] is True
        assert result["objectKeys"] == ["inbox/bank-statement-multipage.pdf"]


@pytest.mark.unit
class TestABrowserUploadCannotClaimToBeAnInternalProducer:
    """#597: only named ``submission-source`` values skip a prefix mapping, and a
    browser upload must not be able to carry one.

    What stops it is S3, not this resolver: a presigned POST is refused when the
    form carries a field its signed policy does not list. So the property this
    resolver owns, and that is pinned here, is the POLICY -- every condition on a
    metadata field is an exact match on a value the resolver chose, no condition
    is a ``starts-with`` (which would let the browser supply a value), and
    ``submission-source`` is in neither the policy nor the fields. Whether S3
    enforces its own policy rules is not something an offline test can show.
    """

    @staticmethod
    def _policy(result):
        import base64

        presigned = json.loads(result["presignedUrl"])
        return presigned["fields"], json.loads(
            base64.b64decode(presigned["fields"]["policy"])
        )

    @pytest.mark.parametrize(
        "arguments",
        [
            {"fileName": "x.pdf"},
            {"fileName": "x.pdf", "prefix": "acme", "version": "chosen"},
            {"fileName": "x.pdf", "version": "chosen", "revision": 3},
        ],
    )
    def test_the_policy_admits_no_metadata_the_browser_chooses(
        self, resolver, arguments
    ):
        index, _ = resolver
        fields, policy = self._policy(
            index.handler(_event("uploadDocument", arguments))
        )

        assert not any(k.startswith("x-amz-meta-submission") for k in fields)
        for condition in policy["conditions"]:
            if isinstance(condition, list):
                # The only list-form condition the resolver writes is the size range;
                # `starts-with` / `eq` with a prefix would hand the value to the client.
                assert condition[0] == "content-length-range", condition
                continue
            for name, value in condition.items():
                assert "submission" not in name.lower(), condition
                if name.lower().startswith("x-amz-meta-"):
                    assert name in (
                        "x-amz-meta-config-version",
                        "x-amz-meta-config-revision",
                    ), condition
                    assert fields[name] == value, condition


@pytest.mark.unit
class TestTheAllowListFailsClosed:
    def test_an_unconfigured_allow_list_refuses_every_upload(self, monkeypatch):
        for name in (
            "INPUT_BUCKET",
            "OUTPUT_BUCKET",
            "CONFIGURATION_BUCKET",
            "EVALUATION_BASELINE_BUCKET",
            "REPORTING_BUCKET",
            "TEST_SET_BUCKET",
            "DISCOVERY_BUCKET",
            "WORKING_BUCKET",
        ):
            monkeypatch.delenv(name, raising=False)
        with mock_aws():
            import index

            importlib.reload(index)
            assert index.ALLOWED_BUCKETS == set()

            with pytest.raises(PermissionError, match="not configured"):
                index.handler(
                    _event("uploadDocument", {"fileName": "x.pdf", "bucket": "b"})
                )

    def test_an_unset_input_bucket_refuses_even_a_wired_other_bucket(self, monkeypatch):
        """The case a guard written as `and bucket_name not in ALLOWED_BUCKETS`
        cannot catch, because the allow-list check above has already refused
        anything outside it -- so that conjunct is unreachable and the guard is
        inoperative.

        With INPUT_BUCKET unset there is nothing left to recognise the document
        destination by, so the scope check cannot be applied to anything and the
        refusal is total. A deployment in that state is misconfigured: the Input
        bucket is created by the parent stack and wired unconditionally.
        """
        monkeypatch.delenv("INPUT_BUCKET", raising=False)
        monkeypatch.setenv("OUTPUT_BUCKET", "output-bucket")
        with mock_aws():
            import index

            importlib.reload(index)
            # The other bucket IS wired, so the allow-list lets it through and this
            # reaches the guard under test rather than being refused earlier.
            assert "output-bucket" in index.ALLOWED_BUCKETS

            with pytest.raises(PermissionError, match="not configured to accept"):
                index.handler(
                    _event(
                        "uploadDocument",
                        {"fileName": "x.pdf", "bucket": "output-bucket"},
                    )
                )


@pytest.mark.unit
class TestTheDestinationsConfigurationScopeIsEnforced:
    """A scoped caller may not put a document into a profile outside their scope.

    This closes a gap that predates prefix mappings. `uploadDocument` checked the
    caller's Cognito GROUP and the target BUCKET, but never their
    `allowedConfigVersions` -- so a scoped Author could already name any profile in
    the deployment via the `version` argument, and a document's profile is the
    document-visibility partition for every scoped user.

    Prefix mappings add a second route to the same gap, where the DESTINATION
    chooses the profile with no metadata involved. Both are covered here, because
    the check is on the RESOLVED profile rather than on the requested one -- which
    is the only form that can cover both.
    """

    @staticmethod
    def _scope(index, *versions, email="user@example.com"):
        boto3.resource("dynamodb", region_name="us-east-1").Table(USERS_TABLE).put_item(
            Item={
                "PK": "USER#u1",
                "SK": "USER#u1",
                "email": email,
                "allowedConfigVersions": list(versions),
            }
        )
        # The lookup caches successful answers per container; a test that seeds a
        # row after a previous lookup would otherwise read the stale one.
        index._user_scope_cache.clear()

    @staticmethod
    def _activate(profile):
        """Make `profile` this deployment's active Configuration Profile.

        Must be called with the `resolver` fixture in scope, so the writes land in
        moto rather than in a real account.
        """
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        table.put_item(Item={"Configuration": f"Config#{profile}"})
        table.put_item(
            Item={"Configuration": "Config#__active", "ActiveVersion": profile}
        )

    @staticmethod
    def _mapping(index, prefix, profile, **kwargs):
        """Write a mapping, and the profile head item it names.

        The head item is not decoration. This resolver injects `profile_exists`, so
        a mapping naming a profile that is not in the table resolves as *stale* and
        falls through rather than applying — which is the correct behaviour and
        makes a fixture that omits the profile test the opposite of what it says.
        """
        from idp_common.config.prefix_mappings import PrefixMappingStore

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        table.put_item(Item={"Configuration": f"Config#{profile}"})
        PrefixMappingStore(table).put(prefix, profile, **kwargs)

    def test_an_upload_under_a_mapping_to_a_missing_profile_is_refused(self, resolver):
        """#597: refused before a URL is minted, through the real resolver and
        the real existence probe -- the mapping's profile head is absent."""
        from idp_common.config.prefix_mappings import PrefixMappingStore

        index, _ = resolver
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        PrefixMappingStore(table).put("acme/", "deleted-profile")

        with pytest.raises(ValueError, match="does not exist"):
            index.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "prefix": "acme"})
            )

    def test_the_metadata_route_is_refused_out_of_scope(self, resolver):
        index, _ = resolver
        self._scope(index, "teamA")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "version": "finance-prod"},
                )
            )

        assert str(excinfo.value).startswith("Unauthorized")

    def test_the_prefix_route_is_refused_out_of_scope(self, resolver):
        """The route a mapping adds: no `version` argument at all."""
        index, _ = resolver
        self._scope(index, "teamA")
        self._mapping(index, "finance/", "finance-prod")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "prefix": "finance"})
            )

        assert str(excinfo.value).startswith("Unauthorized")

    def test_a_refusal_does_not_name_the_profile_it_refused(self, resolver):
        """A 403 that reports which profile it refused is an enumeration oracle, and
        profile names are themselves access-controlled."""
        index, _ = resolver
        self._scope(index, "teamA")
        self._mapping(index, "finance/", "finance-prod")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "prefix": "finance"})
            )

        assert "finance-prod" not in str(excinfo.value)
        assert "teamA" not in str(excinfo.value)

    @staticmethod
    def _attribute_mapping(profile):
        from idp_common.config.attribute_mappings import AttributeMappingStore

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        table.put_item(Item={"Configuration": f"Config#{profile}"})
        AttributeMappingStore(table).put("document_type", "bordereau", profile)

    def test_the_attribute_route_is_refused_out_of_scope(self, resolver):
        """#1851: an attribute mapping claims a profile the way `version` names
        one, so a scoped caller cannot reach a profile outside their scope by
        attaching an attribute."""
        index, _ = resolver
        self._scope(index, "teamA-*")
        self._activate("teamA-prod")
        self._attribute_mapping("finance-prod")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "x.pdf",
                        "attributes": json.dumps({"document_type": "bordereau"}),
                    },
                )
            )
        assert str(excinfo.value).startswith("Unauthorized")
        assert "finance-prod" not in str(excinfo.value)
        # The same upload without the attribute is in scope.
        result = index.handler(_event("uploadDocument", {"fileName": "x.pdf"}))
        assert result["objectKey"] == "x.pdf"

    def test_an_in_scope_destination_is_allowed(self, resolver):
        index, _ = resolver
        self._scope(index, "teamA-*")
        self._mapping(index, "teamA/", "teamA-prod")

        result = index.handler(
            _event("uploadDocument", {"fileName": "x.pdf", "prefix": "teamA"})
        )

        assert result["objectKey"] == "teamA/x.pdf"

    def test_an_unscoped_caller_is_unrestricted(self, resolver):
        """Scoping is opt-in per user; no row means no restriction, and this must
        stay true or the feature locks every ordinary user out of uploading."""
        index, _ = resolver
        self._mapping(index, "finance/", "finance-prod")

        result = index.handler(
            _event("uploadDocument", {"fileName": "x.pdf", "prefix": "finance"})
        )

        assert result["objectKey"] == "finance/x.pdf"

    def test_a_sample_copy_is_refused_out_of_scope_too(self, resolver):
        """uploadSampleDocument is the second caller-chosen-prefix writer into the
        Input bucket, so it needs the identical check."""
        index, _ = resolver
        self._scope(index, "teamA")
        self._mapping(index, "finance/", "finance-prod")

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "uploadSampleDocument",
                    {"sampleId": "bank-statement-multipage", "prefix": "finance"},
                )
            )

    def test_an_identity_that_cannot_be_scoped_is_refused(self, resolver):
        """Fail closed: "cannot evaluate" is not "unrestricted"."""
        index, _ = resolver
        event = _event("uploadDocument", {"fileName": "x.pdf"})
        event["identity"]["claims"].pop("email")

        with pytest.raises(PermissionError):
            index.handler(event)

    def test_a_reject_mapping_refuses_before_minting_a_url(self, resolver):
        """The upload would fail at ingest, so refusing here is strictly better than
        handing out a URL for an upload that cannot succeed."""
        index, _ = resolver
        self._mapping(
            index, "regulated/", "regulated-profile", metadata_precedence="reject"
        )

        with pytest.raises(ValueError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "x.pdf",
                        "prefix": "regulated",
                        "version": "something-else",
                    },
                )
            )

        assert "Refused" in str(excinfo.value)

    def test_a_reject_mapping_allows_an_agreeing_upload(self, resolver):
        index, _ = resolver
        self._mapping(
            index, "regulated/", "regulated-profile", metadata_precedence="reject"
        )

        result = index.handler(
            _event(
                "uploadDocument",
                {
                    "fileName": "x.pdf",
                    "prefix": "regulated",
                    "version": "regulated-profile",
                },
            )
        )

        assert result["objectKey"] == "regulated/x.pdf"

    def test_the_requested_version_is_still_what_gets_stamped(self, resolver):
        """Deliberate: the metadata records what was REQUESTED and the tracking row
        records what happened and why. Rewriting it here would make the two agree at
        ingest, so a mapping that overrode a user's selection would stop counting as
        a conflict -- losing the metric and the UI badge on exactly the case an
        operator wants to see."""
        index, _ = resolver
        self._mapping(index, "acme/", "mapped-profile")

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "x.pdf", "prefix": "acme", "version": "chosen"},
            )
        )

        presigned = json.loads(result["presignedUrl"])
        assert presigned["fields"]["x-amz-meta-config-version"] == "chosen"

    def test_a_leading_slash_cannot_bypass_a_reject_mapping(self, resolver):
        """S3 accepts '/regulated/x.pdf' as a key DISTINCT from 'regulated/x.pdf',
        and only the latter matches a mapping on 'regulated/'. Without
        canonicalization that is a one-character bypass."""
        index, _ = resolver
        self._mapping(
            index, "regulated/", "regulated-profile", metadata_precedence="reject"
        )

        with pytest.raises(ValueError):
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "x.pdf",
                        "prefix": "/regulated",
                        "version": "something-else",
                    },
                )
            )

    def test_an_unreadable_mapping_table_does_not_block_uploads(self, resolver):
        """Fails open on the ROUTING read while the SCOPE read fails closed. A
        mapping that cannot be read means "unmapped", which is the state the
        deployment was in before the feature; a scope that cannot be read means the
        caller cannot be placed."""
        index, _ = resolver

        class Boom:
            def Table(self, _name):
                raise RuntimeError("throttled")

        original = index._dynamodb
        try:
            index._prefix_mappings.__globals__["_dynamodb"] = Boom()
            assert index._prefix_mappings() == []
        finally:
            index._prefix_mappings.__globals__["_dynamodb"] = original

    def test_unreadable_attribute_mappings_fail_open_with_a_metric(
        self, resolver, monkeypatch
    ):
        """#1851: the attribute-mapping read fails open like the prefix one, and
        says so on its own metric."""
        index, _ = resolver
        emitted = []
        monkeypatch.setattr(index, "_emit", lambda name, *a, **k: emitted.append(name))

        class Boom:
            def Table(self, _name):
                raise RuntimeError("throttled")

        original = index._dynamodb
        try:
            index._attribute_mappings.__globals__["_dynamodb"] = Boom()
            assert index._attribute_mappings() == []
        finally:
            index._attribute_mappings.__globals__["_dynamodb"] = original
        monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)
        assert index._attribute_mappings() == []
        assert emitted == ["AttributeMappingLookupFailed"] * 2

    def test_an_unreadable_mapping_table_publishes_the_alarmed_metric(self, resolver):
        """The fail-open above is an AUTHORIZATION window, not only availability.

        This read and `queue_sender`'s happen seconds apart under two roles. If
        this one fails and that one succeeds, the upload is scope-checked against
        an apparently unmapped destination -- so it resolves in scope and passes --
        and is then assigned the mapping's profile at ingest, possibly outside the
        caller's scope. Allowing the upload is the right trade; leaving the window
        invisible is not, so this is the third emitter of the alarmed metric and
        the datum must be DIMENSIONLESS to be in the alarm's time series at all.
        """
        index, _ = resolver
        published = []

        class Boom:
            def Table(self, _name):
                raise RuntimeError("throttled")

        class Recorder:
            def put_metric_data(self, **kwargs):
                published.append(kwargs)

        original_ddb = index._dynamodb
        original_cw = index._cloudwatch
        try:
            index._prefix_mappings.__globals__["_dynamodb"] = Boom()
            index._emit.__globals__["_cloudwatch"] = Recorder()
            assert index._prefix_mappings() == []
        finally:
            index._prefix_mappings.__globals__["_dynamodb"] = original_ddb
            index._emit.__globals__["_cloudwatch"] = original_cw

        assert len(published) == 1
        assert published[0]["Namespace"] == index.METRIC_NAMESPACE
        datum = published[0]["MetricData"][0]
        assert datum["MetricName"] == "PrefixMappingLookupFailed"
        # `PrefixMappingLookupFailedAlarm` declares no Dimensions, so a dimensioned
        # datum is a different time series and the alarm would never see it.
        assert "Dimensions" not in datum

    def test_an_unset_configuration_table_is_reported_like_a_read_failure(
        self, resolver
    ):
        """The two branches produce the same window; only one used to say so.

        No table name means every destination reads as unmapped, so an upload is
        scope-checked against nothing and can still be assigned a mapping's profile
        at ingest. That is the same exposure a read failure opens, so it carries
        the same alarmed metric rather than being the one silent path.
        """
        index, _ = resolver
        published = []

        class Recorder:
            def put_metric_data(self, **kwargs):
                published.append(kwargs)

        original_cw = index._cloudwatch
        original_env = os.environ.pop("CONFIGURATION_TABLE_NAME", None)
        try:
            index._emit.__globals__["_cloudwatch"] = Recorder()
            assert index._prefix_mappings() == []
        finally:
            index._emit.__globals__["_cloudwatch"] = original_cw
            if original_env is not None:
                os.environ["CONFIGURATION_TABLE_NAME"] = original_env

        assert [d["MetricData"][0]["MetricName"] for d in published] == [
            "PrefixMappingLookupFailed"
        ]

    def test_telemetry_failure_does_not_fail_the_upload(self, resolver):
        """A metric that cannot be published must not turn into a 500.

        The emitter exists to make a degraded window visible; if it could raise, a
        CloudWatch outage would convert a successful fail-open into a failed upload
        -- strictly worse than the invisibility it was added to fix.
        """
        index, _ = resolver

        class Boom:
            def Table(self, _name):
                raise RuntimeError("throttled")

        class AlsoBroken:
            def put_metric_data(self, **_kwargs):
                raise RuntimeError("cloudwatch unavailable")

        original_ddb = index._dynamodb
        original_cw = index._cloudwatch
        try:
            index._prefix_mappings.__globals__["_dynamodb"] = Boom()
            index._emit.__globals__["_cloudwatch"] = AlsoBroken()
            assert index._prefix_mappings() == []
        finally:
            index._prefix_mappings.__globals__["_dynamodb"] = original_ddb
            index._emit.__globals__["_cloudwatch"] = original_cw

    def test_the_active_profile_route_is_scope_checked(self, resolver):
        """The widest upload shape there is: no `version`, no mapping match.

        The upload path performs no configuration-scope check before this change --
        it bounded the caller's Cognito group and the target bucket and nothing
        else -- so this is the shape the new control most needs to cover: the
        profile comes from neither the request nor a mapping but from whatever is
        active. It is also the shape most easily left uncovered, because the guard
        is skipped for a `None` profile and the resolver only resolves one if it is
        handed `active_profile`. That is what this pins.
        """
        index, _ = resolver
        self._activate("finance-prod")
        self._scope(index, "teamA")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(_event("uploadDocument", {"fileName": "x.pdf"}))

        assert str(excinfo.value).startswith("Unauthorized")
        assert "finance-prod" not in str(excinfo.value)

    def test_the_active_profile_route_allows_an_in_scope_caller(self, resolver):
        index, _ = resolver
        self._activate("teamA-prod")
        self._scope(index, "teamA-*")

        result = index.handler(_event("uploadDocument", {"fileName": "x.pdf"}))

        assert result["objectKey"] == "x.pdf"

    def test_a_pinned_mapping_agrees_with_an_unpinned_request(self, resolver):
        """The preview, the upload and ingest must give the same verdict.

        A `reject` mapping pinned to r7 against a request that names the profile but
        no revision: without `published_revision` injected here, the request's
        effective revision is None, "disagrees" with 7, and the upload is refused —
        a 400 on a legitimate upload that the preview said was fine and that ingest
        would have accepted.
        """
        index, _ = resolver
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        table.put_item(Item={"Configuration": "Config#reg", "PublishedRevision": 7})
        from idp_common.config.prefix_mappings import PrefixMappingStore

        PrefixMappingStore(table).put(
            "regulated/", "reg", config_revision=7, metadata_precedence="reject"
        )

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "x.pdf", "prefix": "regulated", "version": "reg"},
            )
        )

        assert result["objectKey"] == "regulated/x.pdf"

    def test_an_unwired_configuration_table_refuses_rather_than_degrading(
        self, resolver, monkeypatch
    ):
        """Fail CLOSED, matching the scope lookup rather than the ingest path.

        Degrading here would leave `active_profile` unanswerable, so an upload
        naming no profile resolves to no profile, which the scope guard cannot
        compare -- the check silently off for the commonest upload shape there is.
        """
        index, _ = resolver
        monkeypatch.delenv("CONFIGURATION_TABLE_NAME", raising=False)

        with pytest.raises(PermissionError):
            index.handler(_event("uploadDocument", {"fileName": "x.pdf"}))

    def test_a_scoped_caller_is_refused_when_nothing_is_activated(self, resolver):
        """The second upgrade-visible 403, and the one that is not an attack.

        `resolve_active_version` answers `default` on a stack where no profile has
        been activated, and `default` is outside a scoped caller's scope -- so a
        plain upload with no profile selected is refused. That is the right
        boundary (a document under a profile they cannot see is one they cannot
        find again), which is why the message has to say what to do instead.
        """
        index, _ = resolver
        self._activate("default")
        self._scope(index, "teamA")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(_event("uploadDocument", {"fileName": "x.pdf"}))

        message = str(excinfo.value)
        assert "Select a Configuration Profile" in message
        # Still names neither the refused profile nor the caller's scope.
        assert "default" not in message
        assert "teamA" not in message


TRACKING = "tracking-table"
OUTPUT = "output-bucket"
SECTION = {
    "fileName": "result.json",
    "prefix": "in/a b.pdf/sections/1",
    "bucket": OUTPUT,
}
PAGE = {
    "fileName": "result.json",
    "prefix": "in/a b.pdf/pages/1",
    "bucket": OUTPUT,
}


@pytest.fixture
def guarded(resolver, monkeypatch):
    """The resolver with an Output bucket and a tracking table, for section results."""
    _, s3 = resolver
    monkeypatch.setenv("OUTPUT_BUCKET", OUTPUT)
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(TRACKING)
    import index

    importlib.reload(index)
    yield index, table


def _tracking_row(table, status):
    # The key shape complete_section_review reads. The resolver replaces spaces in the
    # file name only, so the document is the prefix as given.
    table.put_item(Item={"PK": "doc#in/a b.pdf", "SK": "none", "HITLStatus": status})


@pytest.mark.unit
class TestAPageTextUnderReviewIsRefused:
    def test_an_in_review_document_is_refused_and_no_url_is_minted(
        self, guarded, monkeypatch
    ):
        index, table = guarded
        _tracking_row(table, "in_review")
        minted = []
        monkeypatch.setattr(
            index.s3_presign_client,
            "generate_presigned_post",
            lambda **kw: minted.append(kw) or {},
        )

        with pytest.raises(ValueError) as excinfo:
            index.handler(_event("uploadDocument", PAGE))

        assert str(excinfo.value).startswith("QUEUE_MANAGED:")
        assert minted == []

    @pytest.mark.parametrize("status", ["complete", "rejected", "REVIEW_COMPLETED"])
    def test_a_finished_or_legacy_review_gets_its_url(self, guarded, status):
        index, table = guarded
        _tracking_row(table, status)

        result = index.handler(_event("uploadDocument", PAGE))

        assert result["objectKey"] == "in/a b.pdf/pages/1/result.json"

    def test_a_document_with_no_tracking_row_is_refused(self, guarded):
        """A page's text belongs to a tracked document. With no row for any
        ancestor of the key there is no document it belongs to, so no URL is minted
        (see TestADocumentArtifactUploadIsScopedToItsDocument)."""
        index, _ = guarded

        with pytest.raises(PermissionError) as excinfo:
            index.handler(_event("uploadDocument", PAGE))

        assert str(excinfo.value).startswith("Unauthorized")

    def test_an_unset_tracking_table_refuses_page_text(self, guarded, monkeypatch):
        index, _ = guarded
        monkeypatch.delenv("TRACKING_TABLE")
        importlib.reload(index)

        with pytest.raises(PermissionError) as excinfo:
            index.handler(_event("uploadDocument", PAGE))

        assert str(excinfo.value).startswith("Unauthorized")

    def test_a_tracking_read_failure_raises(self, guarded, monkeypatch):
        from botocore.exceptions import ClientError

        index, _ = guarded

        def fail(**_kw):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceeded"}}, "GetItem"
            )

        monkeypatch.setattr(index._tracking_table, "get_item", fail)

        with pytest.raises(ClientError):
            index.handler(_event("uploadDocument", PAGE))

    def test_a_new_document_upload_is_unaffected(self, guarded):
        index, table = guarded
        _tracking_row(table, "in_review")

        assert index.handler(_event("uploadDocument", {"fileName": "x.pdf"}))[
            "presignedUrl"
        ]


def _in_scope_row(index, table):
    """A completed document no queue holds, in the Author caller's scope, so a
    refusal below is about the key and not about scope."""
    table.put_item(
        Item={
            "PK": "doc#in/a b.pdf",
            "SK": "none",
            "ConfigVersion": "finance-prod",
            "HITLStatus": "complete",
        }
    )
    _scope("finance-prod")
    index._user_scope_cache.clear()


@pytest.mark.unit
class TestTheOutputBucketTakesOnlyAPagesText:
    """Below a tracked, in-scope, not-queued document, ``uploadDocument`` writes a
    page's text and nothing else in the Output bucket."""

    @pytest.mark.parametrize(
        ("prefix", "file_name"),
        [
            ("in/a b.pdf/pages/1", "result.json"),
            ("in/a b.pdf/pages/3", "parsedResult.json"),
        ],
        ids=["ocr", "bda"],
    )
    def test_a_pages_text_is_accepted(self, guarded, prefix, file_name):
        index, table = guarded
        _in_scope_row(index, table)

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": file_name, "prefix": prefix, "bucket": OUTPUT},
                groups=("Author",),
            )
        )

        assert result["objectKey"] == f"{prefix}/{file_name}"

    @pytest.mark.parametrize(
        "relative",
        [
            "sections/1/result.json",
            "review/status.json",
            "review/drafts/c/1/000001.json",
            "pages/1/metering.json",
            "runs/r1/other.json",
            "summary/summary.json",
        ],
    )
    @pytest.mark.parametrize("groups", [("Admin",), ("Author",)])
    def test_every_other_object_of_the_document_is_refused(
        self, guarded, monkeypatch, relative, groups
    ):
        """Including a section result of a COMPLETED document no queue holds:
        section results are written through saveDocumentSectionEdits only."""
        index, table = guarded
        _in_scope_row(index, table)
        minted = _spy_mint(index, monkeypatch)
        prefix, _, file_name = f"in/a b.pdf/{relative}".rpartition("/")

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": file_name, "prefix": prefix, "bucket": OUTPUT},
                    groups=groups,
                )
            )

        assert isinstance(excinfo.value, index.s3_targets.ResourceAccessDenied)
        assert str(excinfo.value) == index._ARTIFACT_REFUSAL
        assert minted == []


@pytest.mark.unit
class TestStrictTenantIsolation:
    """``TenantIsolationMode=Strict`` at upload time.

    The same tenant-boundary rule ingest applies (``ingest_rejection_reason``), so a
    refusal is a 400 before a URL is minted rather than a FAILED row afterwards; and
    the strict scope rule, under which an unscoped non-Admin is denied while an
    Admin stays unrestricted.
    """

    Scope = TestTheDestinationsConfigurationScopeIsEnforced

    @pytest.fixture
    def strict(self, resolver, monkeypatch):
        monkeypatch.setenv("TENANT_ISOLATION_MODE", "Strict")
        index, _ = resolver
        from idp_common.config.tenants import TenantStore

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        TenantStore(table).put("acme", ["acme/"], "acme-*")
        TenantStore(table).put("globex", ["globex/"], "globex-*")
        self.Scope._mapping(index, "acme/", "acme-prod")
        index._user_scope_cache.clear()
        return index

    def _author(self, arguments):
        return _event("uploadDocument", arguments, groups=("Author",))

    def test_an_in_tenant_upload_is_allowed(self, strict):
        self.Scope._scope(strict, "acme-*")
        result = strict.handler(self._author({"fileName": "x.pdf", "prefix": "acme"}))
        assert result["objectKey"] == "acme/x.pdf"

    def test_an_unscoped_author_is_denied(self, strict):
        with pytest.raises(PermissionError):
            strict.handler(self._author({"fileName": "x.pdf", "prefix": "acme"}))

    def test_an_unscoped_admin_is_not(self, strict):
        result = strict.handler(
            _event("uploadDocument", {"fileName": "x.pdf", "prefix": "acme"})
        )
        assert result["objectKey"] == "acme/x.pdf"

    @pytest.mark.parametrize("mode", ["Off", "Strict"])
    def test_a_scoped_admin_stays_scoped_in_both_modes(self, strict, monkeypatch, mode):
        """This resolver holds an Admin who carries a scope row to it. Strict must
        not loosen that: only the deny sentinel an UNSCOPED caller resolves to is
        waived for an Admin, so Strict is never weaker than Off."""
        monkeypatch.setenv("TENANT_ISOLATION_MODE", mode)
        self.Scope._scope(strict, "globex-*")
        with pytest.raises(PermissionError):
            strict.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "prefix": "acme"})
            )

    def test_an_upload_outside_every_tenant_is_refused_before_a_url(self, strict):
        self.Scope._activate("shared")
        with pytest.raises(ValueError, match="outside every tenant"):
            strict.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "prefix": "loose"})
            )

    def test_naming_a_tenant_profile_from_outside_the_tenant_is_refused(self, strict):
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(CONFIG_TABLE)
        table.put_item(Item={"Configuration": "Config#acme-prod"})
        with pytest.raises(ValueError, match="belongs to tenant 'acme'"):
            strict.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "prefix": "globex", "version": "acme-prod"},
                )
            )

    def test_off_mode_does_not_consult_tenants(self, strict, monkeypatch):
        monkeypatch.setenv("TENANT_ISOLATION_MODE", "Off")
        self.Scope._activate("acme-prod")
        result = strict.handler(
            _event("uploadDocument", {"fileName": "x.pdf", "prefix": "loose"})
        )
        assert result["objectKey"] == "loose/x.pdf"


# ---------------------------------------------------------------------------
# Which buckets and keys uploadDocument may write
#
# The deployment allow-list says which buckets are ours. uploadDocument is for three
# of them only: a new document in the Input bucket, and an edited page text or section
# result of an existing document in the Output or Evaluation Baseline bucket. The
# Configuration bucket's library and sample key spaces ship with a deployment, and the
# Test Set bucket is written by the test-set operations.
# ---------------------------------------------------------------------------
BASELINE = "baseline-bucket"
TEST_SET = "test-set-bucket"


@pytest.fixture
def artifacts(guarded, monkeypatch, resolver):
    """`guarded`, plus an Evaluation Baseline and a Test Set bucket in the allow-list."""
    _, s3 = resolver
    monkeypatch.setenv("EVALUATION_BASELINE_BUCKET", BASELINE)
    monkeypatch.setenv("TEST_SET_BUCKET", TEST_SET)
    s3.create_bucket(Bucket=BASELINE)
    s3.create_bucket(Bucket=TEST_SET)
    index, table = guarded
    importlib.reload(index)
    yield index, table


def _document(table, key, profile="finance-prod"):
    table.put_item(Item={"PK": f"doc#{key}", "SK": "none", "ConfigVersion": profile})


def _scope(*versions):
    boto3.resource("dynamodb", region_name="us-east-1").Table(USERS_TABLE).put_item(
        Item={
            "PK": "USER#u1",
            "SK": "USER#u1",
            "email": "user@example.com",
            "allowedConfigVersions": list(versions),
        }
    )


def _spy_mint(index, monkeypatch):
    minted = []
    original = index.s3_presign_client.generate_presigned_post
    monkeypatch.setattr(
        index.s3_presign_client,
        "generate_presigned_post",
        lambda **kw: minted.append(kw) or original(**kw),
    )
    return minted


@pytest.mark.unit
class TestUploadDocumentWritesOnlyItsOwnDestinations:
    @pytest.mark.parametrize(
        ("prefix", "file_name"),
        [
            ("config_library", "catalog.json"),
            ("config_library/unified/my-template", "config.yaml"),
            ("config_library", "samples-manifest.json"),
            ("samples", "lending_package.pdf"),
        ],
    )
    def test_the_configuration_bucket_is_not_a_destination(
        self, artifacts, monkeypatch, prefix, file_name
    ):
        index, _ = artifacts
        minted = _spy_mint(index, monkeypatch)

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": file_name, "prefix": prefix, "bucket": CONFIG_BUCKET},
                    groups=("Author",),
                )
            )

        assert str(excinfo.value).startswith("Unauthorized")
        assert minted == []

    @pytest.mark.parametrize(
        "prefix", ["my-set", "my-set/input", "my-set/versions/1/baseline/doc.pdf"]
    )
    def test_the_test_set_bucket_is_not_a_destination(
        self, artifacts, monkeypatch, prefix
    ):
        index, _ = artifacts
        minted = _spy_mint(index, monkeypatch)

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "labels.zip", "prefix": prefix, "bucket": TEST_SET},
                    groups=("Author",),
                )
            )

        assert minted == []

    def test_the_input_bucket_still_takes_a_document_anywhere(self, artifacts):
        index, _ = artifacts

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "x.pdf", "prefix": "config_library/whatever"},
            )
        )

        assert result["objectKey"] == "config_library/whatever/x.pdf"


@pytest.mark.unit
class TestTheKeyIsBuiltFromAPlainNameAndACanonicalPrefix:
    @pytest.mark.parametrize(
        "file_name", ["../x.pdf", "a/b.pdf", "a\\b.pdf", "..", "bad\nname.pdf"]
    )
    def test_a_file_name_that_is_a_path_is_refused(self, artifacts, file_name):
        index, _ = artifacts

        with pytest.raises(ValueError):
            index.handler(_event("uploadDocument", {"fileName": file_name}))

    def test_a_parent_segment_in_the_prefix_is_refused(self, artifacts):
        index, _ = artifacts

        with pytest.raises(ValueError):
            index.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "prefix": "a/../b"})
            )

    @pytest.mark.parametrize("content_type", ["text/html,", "text/html,text/plain"])
    def test_a_content_type_that_is_not_one_media_type_is_refused(
        self, artifacts, content_type
    ):
        index, _ = artifacts

        with pytest.raises(ValueError):
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "contentType": content_type},
                )
            )

    def test_an_empty_content_type_is_stored_as_octet_stream(self, artifacts):
        """A browser reports `file.type` as "" for a type it does not know."""
        index, _ = artifacts

        result = index.handler(
            _event("uploadDocument", {"fileName": "x.bin", "contentType": ""})
        )

        fields = json.loads(result["presignedUrl"])["fields"]
        assert fields["Content-Type"] == "application/octet-stream"

    @pytest.mark.parametrize(
        "file_name, content_type",
        [
            ("x.xml", "application/xml"),
            ("x.xml", "text/xml"),
            ("x.xsl", "text/xsl"),
            ("x.svg", "image/svg+xml"),
            ("x.html", "text/html"),
            ("x.xhtml", "application/xhtml+xml"),
            ("x.js", "text/javascript"),
            ("x.pdf", "text/plain;x,text/html"),
        ],
    )
    def test_an_active_content_type_is_stored_as_octet_stream(
        self, artifacts, file_name, content_type
    ):
        """The signed POST fixes the stored type, so it is the field and the
        policy condition that must carry the safe value, not just the field."""
        index, _ = artifacts

        result = index.handler(
            _event(
                "uploadDocument", {"fileName": file_name, "contentType": content_type}
            )
        )

        post = json.loads(result["presignedUrl"])
        expected = (
            "text/plain"
            if content_type.startswith("text/plain")
            else "application/octet-stream"
        )
        assert post["fields"]["Content-Type"] == expected

    @pytest.mark.parametrize(
        "content_type",
        ["application/pdf", "image/png", "text/csv", "application/json"],
    )
    def test_a_document_content_type_is_stored_as_named(self, artifacts, content_type):
        index, _ = artifacts

        result = index.handler(
            _event("uploadDocument", {"fileName": "x.pdf", "contentType": content_type})
        )

        assert json.loads(result["presignedUrl"])["fields"]["Content-Type"] == (
            content_type
        )


@pytest.mark.unit
class TestADocumentArtifactUploadIsScopedToItsDocument:
    def test_a_section_baseline_of_a_tracked_document_is_accepted(self, artifacts):
        index, table = artifacts
        _document(table, "in/a b.pdf")

        result = index.handler(
            _event(
                "uploadDocument",
                {
                    "fileName": "result.json",
                    "prefix": "in/a b.pdf/sections/1",
                    "bucket": BASELINE,
                },
            )
        )

        assert result["objectKey"] == "in/a b.pdf/sections/1/result.json"

    def test_the_owner_is_the_longest_tracked_ancestor(self, artifacts):
        """`foo` and `foo/bar.pdf` both documents: `foo/bar.pdf/pages/1/...` is
        `foo/bar.pdf`'s, so its profile is the one checked."""
        index, table = artifacts
        _document(table, "foo", profile="teamA")
        _document(table, "foo/bar.pdf", profile="teamB")
        _scope("teamA")
        index._user_scope_cache.clear()

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "result.json",
                        "prefix": "foo/bar.pdf/pages/1",
                        "bucket": OUTPUT,
                    },
                    groups=("Author",),
                )
            )

    @pytest.mark.parametrize("bucket", [OUTPUT, BASELINE])
    def test_a_key_under_no_tracked_document_is_refused(
        self, artifacts, monkeypatch, bucket
    ):
        index, _ = artifacts
        minted = _spy_mint(index, monkeypatch)

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "report.json",
                        "prefix": "no-such-doc/evaluation",
                        "bucket": bucket,
                    },
                )
            )

        assert str(excinfo.value).startswith("Unauthorized")
        assert minted == []

    def test_a_document_key_itself_is_not_an_artifact_of_it(self, artifacts):
        """An object AT a document's key in these buckets belongs to no document:
        the owner must be a proper ancestor."""
        index, table = artifacts
        _document(table, "in/x.pdf")

        with pytest.raises(PermissionError):
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "prefix": "in", "bucket": BASELINE},
                )
            )

    def test_a_document_outside_the_callers_scope_is_refused(self, artifacts):
        index, table = artifacts
        _document(table, "in/a b.pdf", profile="finance-prod")
        _scope("teamA")
        index._user_scope_cache.clear()

        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {
                        "fileName": "result.json",
                        "prefix": "in/a b.pdf/sections/1",
                        "bucket": BASELINE,
                    },
                    groups=("Author",),
                )
            )

        assert "finance-prod" not in str(excinfo.value)

    def test_the_owner_profile_not_the_version_argument_is_what_is_checked(
        self, artifacts
    ):
        """No prefix mapping governs a non-Input write, so the `version` argument
        means nothing there; the owning document's profile is the subject."""
        index, table = artifacts
        _document(table, "ts/labels.pdf", profile="teamA")
        _scope("teamA")
        index._user_scope_cache.clear()

        result = index.handler(
            _event(
                "uploadDocument",
                {
                    "fileName": "result.json",
                    "prefix": "ts/labels.pdf/sections/1",
                    "bucket": BASELINE,
                    "version": "finance-prod",
                },
                groups=("Author",),
            )
        )

        assert result["objectKey"] == "ts/labels.pdf/sections/1/result.json"

    def test_an_out_of_scope_document_in_review_gets_the_uniform_refusal(
        self, artifacts
    ):
        """The in-review check answers 400 QUEUE_MANAGED. It runs after the owner
        check, so for a document outside the caller's scope the answer is the same
        403 whether or not that document is in a review queue."""
        index, table = artifacts
        table.put_item(
            Item={
                "PK": "doc#in/a b.pdf",
                "SK": "none",
                "ConfigVersion": "finance-prod",
                "HITLStatus": "in_review",
            }
        )
        _scope("teamA")
        index._user_scope_cache.clear()

        with pytest.raises(PermissionError) as excinfo:
            index.handler(_event("uploadDocument", PAGE, groups=("Author",)))

        assert str(excinfo.value) == index._ARTIFACT_REFUSAL


def _baseline(prefix):
    return {"fileName": "result.json", "prefix": prefix, "bucket": BASELINE}


@pytest.mark.unit
class TestATestRunDocumentsBaselineIsNotWritable:
    """A Test Studio run document's ground truth is its test set's; copyToBaseline
    refuses it for every role, and so does a direct baseline upload."""

    @pytest.mark.parametrize("groups", [("Admin",), ("Author",)])
    def test_a_document_in_a_runs_folder_is_refused(
        self, artifacts, monkeypatch, groups
    ):
        index, table = artifacts
        _document(table, "run-1/doc.pdf")
        table.put_item(Item={"PK": "testrun#run-1", "SK": "metadata"})
        _scope("finance-prod")
        index._user_scope_cache.clear()
        minted = _spy_mint(index, monkeypatch)

        with pytest.raises(ValueError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    _baseline("run-1/doc.pdf/sections/1"),
                    groups=groups,
                )
            )

        assert str(excinfo.value) == index.TEST_RUN_BASELINE_REFUSAL
        assert minted == []

    @pytest.mark.parametrize("groups", [("Admin",), ("Author",)])
    def test_a_document_marked_with_a_test_set_is_refused(
        self, artifacts, monkeypatch, groups
    ):
        index, table = artifacts
        table.put_item(
            Item={
                "PK": "doc#in/labelled.pdf",
                "SK": "none",
                "ConfigVersion": "finance-prod",
                "TestSetId": "set-1",
            }
        )
        _scope("finance-prod")
        index._user_scope_cache.clear()
        minted = _spy_mint(index, monkeypatch)

        with pytest.raises(ValueError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    _baseline("in/labelled.pdf/sections/1"),
                    groups=groups,
                )
            )

        assert str(excinfo.value) == index.TEST_RUN_BASELINE_REFUSAL
        assert minted == []

    def test_a_folder_that_is_not_a_run_is_still_accepted(self, artifacts):
        index, table = artifacts
        _document(table, "run-1/doc.pdf")

        result = index.handler(
            _event(
                "uploadDocument",
                _baseline("run-1/doc.pdf/sections/1"),
                groups=("Author",),
            )
        )

        assert result["objectKey"] == "run-1/doc.pdf/sections/1/result.json"


@pytest.mark.unit
class TestUploadDocumentAttributes:
    """#1851: caller-supplied document attributes on ``uploadDocument``.

    Each test reads the signed POST back and, where the transport matters, feeds the
    signed metadata through intake's own reader (``read_object_attributes``) — so
    what is asserted is that the document *arrives* with the attributes, not only
    that some fields were written.
    """

    @staticmethod
    def _post(result):
        import base64

        presigned = json.loads(result["presignedUrl"])
        fields = presigned["fields"]
        return fields, json.loads(base64.b64decode(fields["policy"]))

    @staticmethod
    def _signed_metadata(fields, policy):
        """The user metadata the POST will store, each name checked to be pinned
        to its value by an exact-match condition."""
        exact = {}
        for condition in policy["conditions"]:
            if isinstance(condition, dict):
                exact.update(condition)
        metadata = {}
        for name, value in fields.items():
            if name.startswith("x-amz-meta-"):
                assert exact.get(name) == value, name
                metadata[name[len("x-amz-meta-") :]] = value
        return metadata

    @staticmethod
    def _arrive(s3, metadata, key):
        from idp_common.document_attributes import read_object_attributes

        return read_object_attributes(metadata, INPUT_BUCKET, s3, document_key=key)

    def _upload(self, index, attributes, **arguments):
        arguments = {"fileName": "x.pdf", "attributes": attributes, **arguments}
        return index.handler(_event("uploadDocument", arguments))

    def test_a_small_set_is_signed_inline(self, resolver):
        index, s3 = resolver
        attributes = {"account_id": "ACME-0042", "region": "emea"}

        fields, policy = self._post(self._upload(index, attributes))
        metadata = self._signed_metadata(fields, policy)

        assert metadata == {
            "idp-attr-account-id": "ACME-0042",
            "idp-attr-region": "emea",
        }
        intake = self._arrive(s3, metadata, "x.pdf")
        assert intake.attributes == attributes and intake.dropped == []
        # Inline: no sidecar was written.
        assert "Contents" not in s3.list_objects_v2(Bucket=INPUT_BUCKET)

    def test_a_json_encoded_string_is_accepted(self, resolver):
        # AWSJSON: the UI sends a JSON.stringify'd object.
        index, s3 = resolver
        fields, policy = self._post(
            self._upload(index, json.dumps({"account_id": "ACME-0042"}))
        )
        assert self._signed_metadata(fields, policy) == {
            "idp-attr-account-id": "ACME-0042"
        }

    @pytest.mark.parametrize(
        "attributes",
        [
            {"note": "x" * 1000, "more": "y" * 1000, "rest": "z" * 100},  # > 2 KB
            {"amount": 12.5, "flags": [True, False]},  # not strings
            {"case-ref": "C-1"},  # '-' in a key does not survive inline
            {"name": "Zoë"},  # non-ASCII value
        ],
        ids=["too-large", "non-string", "hyphen-key", "non-ascii"],
    )
    def test_a_set_that_cannot_go_inline_uses_the_sidecar(self, resolver, attributes):
        index, s3 = resolver

        result = self._upload(index, attributes, prefix="inbox")
        fields, policy = self._post(result)
        metadata = self._signed_metadata(fields, policy)

        sidecar_key = "inbox/x.pdf.idp-attributes.json"
        body = s3.get_object(Bucket=INPUT_BUCKET, Key=sidecar_key)["Body"].read()
        # The hash is of the body actually written, and it is signed: every
        # metadata field here is pinned by an exact-match condition.
        assert metadata == {
            "idp-attributes-uri": f"s3://{INPUT_BUCKET}/{sidecar_key}",
            "idp-attributes-sha256": hashlib.sha256(body).hexdigest(),
        }
        assert json.loads(body) == attributes
        intake = self._arrive(s3, metadata, result["objectKey"])
        assert intake.attributes == attributes and intake.dropped == []

    def test_a_later_mint_for_the_same_key_does_not_supply_this_uploads_attributes(
        self, resolver
    ):
        """Two mints for one key: the first POST's signed hash no longer matches
        the sidecar the second wrote, so the first upload arrives without
        attributes and with the drop recorded, instead of with the second's."""
        index, s3 = resolver
        first = self._upload(index, {"name": "Zoë"}, prefix="inbox")
        self._upload(index, {"name": "Chloë"}, prefix="inbox")

        metadata = self._signed_metadata(*self._post(first))
        intake = self._arrive(s3, metadata, first["objectKey"])

        assert intake.attributes == {}
        assert [key for key, _ in intake.dropped] == ["(sidecar)"]

    def test_the_configuration_keys_count_toward_the_inline_limit(self, resolver):
        # 2,020 bytes inline on its own, so it fits; beside config-version and a
        # 40-character profile name it does not.
        index, s3 = resolver
        attributes = {"a": "v" * 1000, "b": "w" * 1000}
        inline = sum(len("idp-attr-" + k) + len(v) for k, v in attributes.items())
        chosen = "p" * 40
        _put_profile(chosen)
        assert inline <= 2048 < inline + len("config-version") + len(chosen)

        fields, policy = self._post(self._upload(index, attributes, version=chosen))
        metadata = self._signed_metadata(fields, policy)

        assert metadata["config-version"] == chosen
        assert "idp-attributes-uri" in metadata
        assert not any(name.startswith("idp-attr-") for name in metadata)

    @pytest.mark.parametrize(
        "attributes",
        [
            {"Account": "SENTINEL-VALUE"},
            {"account_id": {"nested": "SENTINEL-VALUE"}},
            {"account_id": "SENTINEL-VALUE" * 100},
            "not json",
            ["SENTINEL-VALUE"],
        ],
        ids=["key", "nested", "too-long", "not-json", "not-an-object"],
    )
    def test_an_invalid_set_is_refused_and_nothing_is_written(
        self, resolver, attributes
    ):
        index, s3 = resolver
        with pytest.raises(ValueError) as refused:
            self._upload(index, attributes, prefix="inbox")
        # Exactly ValueError: the dispatcher maps the runtime's errorType, the
        # class name, and only "ValueError" becomes a 400 rather than a 500.
        assert type(refused.value) is ValueError
        assert "SENTINEL-VALUE" not in str(refused.value)
        assert "Contents" not in s3.list_objects_v2(Bucket=INPUT_BUCKET)

    def test_attributes_are_refused_outside_the_input_bucket(
        self, resolver, monkeypatch
    ):
        monkeypatch.setenv("OUTPUT_BUCKET", "output-bucket")
        index, _ = resolver
        importlib.reload(index)
        with pytest.raises(ValueError, match="input bucket"):
            self._upload(
                index, {"account_id": "A"}, bucket="output-bucket", prefix="a.pdf"
            )

    @pytest.mark.parametrize(
        "attributes", [None, {}, ""], ids=["none", "empty", "blank"]
    )
    def test_no_attributes_leaves_the_post_unchanged(self, resolver, attributes):
        index, s3 = resolver
        arguments = {"fileName": "x.pdf", "version": "chosen", "revision": 3}
        if attributes is not None:
            arguments["attributes"] = attributes

        fields, policy = self._post(index.handler(_event("uploadDocument", arguments)))

        assert {k: v for k, v in fields.items() if k.startswith("x-amz-meta-")} == {
            "x-amz-meta-config-version": "chosen",
            "x-amz-meta-config-revision": "3",
        }
        assert [
            c
            for c in policy["conditions"]
            if isinstance(c, dict) and any(k.startswith("x-amz-meta-") for k in c)
        ] == [
            {"x-amz-meta-config-version": "chosen"},
            {"x-amz-meta-config-revision": "3"},
        ]
        assert "Contents" not in s3.list_objects_v2(Bucket=INPUT_BUCKET)

    def test_attribute_values_are_not_logged(self, resolver, caplog):
        index, _ = resolver
        caplog.set_level("DEBUG")
        self._upload(index, {"account_id": "SENTINEL-VALUE"})
        assert "attributes" in caplog.text
        assert "SENTINEL-VALUE" not in caplog.text


@pytest.mark.unit
class TestANewDocumentCannotTakeAKeyThatBelongsToSomethingElse:
    """A new document may not land in a test run's folder, where it would be read as
    one of the run's documents, or inside another document's outputs, where the two
    documents' objects could no longer be told apart."""

    @staticmethod
    def _run(table, run_id="bench-20261202-101500"):
        table.put_item(
            Item={"PK": f"testrun#{run_id}", "SK": "metadata", "Files": ["a.pdf"]}
        )
        return run_id

    def test_an_upload_into_a_test_runs_folder_is_refused(self, artifacts):
        index, table = artifacts
        run_id = self._run(table)

        with pytest.raises(PermissionError, match="Unauthorized") as excinfo:
            index.handler(
                _event("uploadDocument", {"fileName": "extra.pdf", "prefix": run_id})
            )
        assert type(excinfo.value).__name__ == "ResourceAccessDenied"

    def test_replacing_one_of_a_runs_own_documents_is_refused(self, artifacts):
        index, table = artifacts
        run_id = self._run(table)
        _document(table, f"{run_id}/a.pdf")

        with pytest.raises(PermissionError, match="Unauthorized"):
            index.handler(
                _event("uploadDocument", {"fileName": "a.pdf", "prefix": run_id})
            )

    def test_a_sample_copy_into_a_test_runs_folder_is_refused(self, artifacts):
        index, table = artifacts
        run_id = self._run(table)

        with pytest.raises(PermissionError, match="Unauthorized"):
            index.handler(
                _event(
                    "uploadSampleDocument",
                    {"sampleId": "bank-statement-multipage", "prefix": run_id},
                )
            )

    def test_a_folder_that_is_not_a_run_is_unaffected(self, artifacts):
        index, _table = artifacts

        result = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "x.pdf", "prefix": "bench-20261202-101500"},
            )
        )
        assert result["objectKey"] == "bench-20261202-101500/x.pdf"

    @pytest.mark.parametrize(
        "file_name, prefix",
        [
            ("sections", "loan.pdf"),  # the parent's section-results folder
            ("1", "loan.pdf/sections"),  # one section's folder
            ("result.json", "loan.pdf/sections/1"),  # an output object itself
        ],
    )
    def test_a_key_inside_another_documents_outputs_is_refused(
        self, artifacts, resolver, file_name, prefix
    ):
        index, table = artifacts
        _, s3 = resolver
        _document(table, "loan.pdf")
        s3.put_object(Bucket=OUTPUT, Key="loan.pdf/sections/1/result.json", Body=b"{}")

        with pytest.raises(PermissionError, match="Unauthorized"):
            index.handler(
                _event("uploadDocument", {"fileName": file_name, "prefix": prefix})
            )

    def test_a_sample_copy_inside_another_documents_outputs_is_refused(
        self, artifacts, resolver
    ):
        index, table = artifacts
        _, s3 = resolver
        _document(table, "loan.pdf")
        s3.put_object(
            Bucket=OUTPUT,
            Key="loan.pdf/sections/bank-statement-multipage.pdf/x.json",
            Body=b"{}",
        )

        with pytest.raises(PermissionError, match="Unauthorized"):
            index.handler(
                _event(
                    "uploadSampleDocument",
                    {
                        "sampleId": "bank-statement-multipage",
                        "prefix": "loan.pdf/sections",
                    },
                )
            )

    def test_a_document_nested_beside_the_parents_outputs_is_allowed(
        self, artifacts, resolver
    ):
        """Nesting itself is supported (`loan` and `loan/package.pdf`); only a key
        whose path already holds outputs is refused."""
        index, table = artifacts
        _, s3 = resolver
        _document(table, "loan")
        s3.put_object(Bucket=OUTPUT, Key="loan/sections/1/result.json", Body=b"{}")

        result = index.handler(
            _event("uploadDocument", {"fileName": "package.pdf", "prefix": "loan"})
        )
        assert result["objectKey"] == "loan/package.pdf"

    def test_re_uploading_an_existing_document_is_allowed(self, artifacts, resolver):
        """Its own outputs are under its key; that is not another document's."""
        index, table = artifacts
        _, s3 = resolver
        _document(table, "inbox/a.pdf")
        s3.put_object(
            Bucket=OUTPUT, Key="inbox/a.pdf/sections/1/result.json", Body=b"{}"
        )

        result = index.handler(
            _event("uploadDocument", {"fileName": "a.pdf", "prefix": "inbox"})
        )
        assert result["objectKey"] == "inbox/a.pdf"


@pytest.mark.unit
class TestAnUploadNamesAConfigurationThatExists:
    """An upload naming a profile, or a revision, that does not exist is refused,
    as reprocessing a document under one is, before anything is written."""

    @pytest.mark.parametrize(
        "arguments",
        [
            {"fileName": "x.pdf", "version": "no-such-profile"},
            {"fileName": "x.pdf", "version": "chosen", "revision": 99},
        ],
    )
    def test_an_upload_is_refused_and_no_url_is_minted(
        self, artifacts, monkeypatch, arguments
    ):
        index, _ = artifacts
        minted = _spy_mint(index, monkeypatch)
        with pytest.raises(ValueError, match="does not exist"):
            index.handler(_event("uploadDocument", arguments))
        assert minted == []

    def test_an_existing_profile_and_revision_are_accepted(self, artifacts):
        index, _ = artifacts
        out = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "x.pdf", "version": "chosen", "revision": 3},
            )
        )
        assert out["objectKey"] == "x.pdf"

    def test_a_sample_copy_is_refused_and_copies_nothing(self, artifacts):
        index, _ = artifacts
        s3 = boto3.client("s3", region_name="us-east-1")
        out = index.handler(
            _event(
                "uploadSampleDocument", {"sampleId": "w2", "version": "no-such-profile"}
            )
        )
        assert out["success"] is False
        assert "does not exist" in out["error"]
        assert "Contents" not in s3.list_objects_v2(Bucket=INPUT_BUCKET)


@pytest.mark.unit
class TestTheRevisionAnUploadRuns:
    """A caller who is not an Admin runs another revision only of a profile they
    may write; of `default` only its published revision."""

    @pytest.fixture
    def published(self, artifacts):
        _put_profile("default", (3, 5))
        boto3.resource("dynamodb", region_name="us-east-1").Table(
            CONFIG_TABLE
        ).update_item(
            Key={"Configuration": "Config#default"},
            UpdateExpression="SET PublishedRevision = :r",
            ExpressionAttributeValues={":r": 5},
        )
        return artifacts

    def test_an_author_is_refused_another_revision_of_default(
        self, published, monkeypatch
    ):
        index, _ = published
        minted = _spy_mint(index, monkeypatch)
        with pytest.raises(PermissionError, match="Only an Admin"):
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "version": "default", "revision": 3},
                    groups=("Author",),
                )
            )
        assert minted == []

    @pytest.mark.parametrize(
        ("groups", "version", "revision"),
        [
            (("Author",), "default", 5),
            (("Author",), "default", None),
            (("Admin",), "default", 3),
            (("Author",), "chosen", 3),
        ],
    )
    def test_what_is_still_accepted(self, published, groups, version, revision):
        index, _ = published
        arguments = {"fileName": "x.pdf", "version": version}
        if revision is not None:
            arguments["revision"] = revision
        out = index.handler(_event("uploadDocument", arguments, groups=groups))
        assert out["objectKey"] == "x.pdf"

    def test_a_sample_copy_by_an_author_is_refused_and_copies_nothing(self, published):
        index, _ = published
        s3 = boto3.client("s3", region_name="us-east-1")
        with pytest.raises(PermissionError, match="Only an Admin"):
            index.handler(
                _event(
                    "uploadSampleDocument",
                    {"sampleId": "w2", "version": "default", "revision": 3},
                    groups=("Author",),
                )
            )
        assert "Contents" not in s3.list_objects_v2(Bucket=INPUT_BUCKET)


@pytest.mark.unit
class TestAnUploadOverATrackedDocument:
    """An upload to a tracked document's key replaces it, so it is held to what
    reprocessing the document requires."""

    def test_an_unset_tracking_table_refuses_the_upload(self, artifacts, monkeypatch):
        # Whether the key is a tracked document cannot be answered, so nothing is
        # minted, as the placement and document-artifact checks do.
        index, _ = artifacts
        monkeypatch.setattr(index, "_tracking_table", None)
        minted = _spy_mint(index, monkeypatch)
        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event("uploadDocument", {"fileName": "x.pdf", "version": "chosen"})
            )
        assert str(excinfo.value) == index._ARTIFACT_REFUSAL
        assert minted == []

    def test_a_document_in_a_review_queue_is_refused_for_every_role(
        self, artifacts, monkeypatch
    ):
        index, table = artifacts
        table.put_item(
            Item={
                "PK": "doc#in/x.pdf",
                "SK": "none",
                "ConfigVersion": "chosen",
                "HITLStatus": "in_review",
            }
        )
        minted = _spy_mint(index, monkeypatch)
        with pytest.raises(ValueError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "prefix": "in", "version": "chosen"},
                )
            )
        assert str(excinfo.value).startswith("QUEUE_MANAGED:")
        assert minted == []

    def test_a_document_outside_the_callers_scope_is_refused(
        self, artifacts, monkeypatch
    ):
        index, table = artifacts
        _document(table, "in/x.pdf", profile="finance-prod")
        _scope("chosen")
        index._user_scope_cache.clear()
        minted = _spy_mint(index, monkeypatch)
        with pytest.raises(PermissionError) as excinfo:
            index.handler(
                _event(
                    "uploadDocument",
                    {"fileName": "x.pdf", "prefix": "in", "version": "chosen"},
                    groups=("Author",),
                )
            )
        assert str(excinfo.value) == index._ARTIFACT_REFUSAL
        assert minted == []

    def test_a_sample_copy_over_a_document_in_review_copies_nothing(self, artifacts):
        index, table = artifacts
        table.put_item(
            Item={"PK": "doc#W2_1.pdf", "SK": "none", "HITLStatus": "in_review"}
        )
        out = index.handler(
            _event("uploadSampleDocument", {"sampleId": "w2", "version": "fake-w2"})
        )
        assert out["success"] is False
        s3 = boto3.client("s3", region_name="us-east-1")
        assert "Contents" not in s3.list_objects_v2(Bucket=INPUT_BUCKET)

    def test_an_in_scope_document_not_in_review_can_be_replaced(self, artifacts):
        index, table = artifacts
        _document(table, "in/x.pdf", profile="chosen")
        out = index.handler(
            _event(
                "uploadDocument",
                {"fileName": "x.pdf", "prefix": "in", "version": "chosen"},
            )
        )
        assert out["objectKey"] == "in/x.pdf"
