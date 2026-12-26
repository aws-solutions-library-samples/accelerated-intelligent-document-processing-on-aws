# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""processChanges applies the checks saving review edits applies, for non-Admins.

A caller who is not an Admin may process changes on a document only while they own
its open review, not once the review has finished, not while the document is in
flight, and only inside their configuration scope. Admin is unaffected.

Drives the real resolver ``handler`` against moto: a tracking table, a users table
with the ``EmailIndex`` the scope lookup queries, the output and working buckets and
the document queue. Every refused case asserts the state is untouched — the
section's extraction object is still in S3, the review status is unchanged and no
message was queued — because a refusal raised after the writes would pass a test
that only checks the exception. Every allowed case asserts the opposite, so a check
that refused everything would fail here too.

Engine: moto, not DynamoDB. Nothing here depends on expression-language semantics
beyond a ``ProjectionExpression`` and a GSI equality query.
"""

import importlib.util
import os
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

_REPO_ROOT = os.path.join(os.path.dirname(__file__), "../../../../..")
TRACKING = "pc-caller-checks-tracking"
USERS = "pc-caller-checks-users"
CONFIG = "pc-caller-checks-config"
INPUT_BUCKET = "pc-input-bucket"
OUTPUT_BUCKET = "pc-output-bucket"
WORKING_BUCKET = "pc-working-bucket"
OBJECT_KEY = "packet.pdf"
DOC_KEY = {"PK": f"doc#{OBJECT_KEY}", "SK": "none"}
RESULT_KEY = f"{OBJECT_KEY}/sections/1/result.json"

_ENV = {
    "AWS_REGION": "us-east-1",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto dummy credential
    "AWS_SESSION_TOKEN": "testing",  # nosec B105 - moto dummy credential
    "TRACKING_TABLE": TRACKING,
    "USERS_TABLE_NAME": USERS,
    # The processing-mode read. Left empty here, which is pipeline mode;
    # test_process_changes_bda_mode.py seeds BDA profiles into it.
    "CONFIGURATION_TABLE_NAME": CONFIG,
    "INPUT_BUCKET": INPUT_BUCKET,
    "OUTPUT_BUCKET": OUTPUT_BUCKET,
    "WORKING_BUCKET": WORKING_BUCKET,
}

_PK_SK = [
    {"AttributeName": "PK", "KeyType": "HASH"},
    {"AttributeName": "SK", "KeyType": "RANGE"},
]


class _Env:
    def __init__(self, mod, queue_url):
        self.mod = mod
        self.queue_url = queue_url
        self.tracking = boto3.resource("dynamodb").Table(TRACKING)
        self.users = boto3.resource("dynamodb").Table(USERS)

    def row(self):
        return self.tracking.get_item(Key=DOC_KEY)["Item"]

    def result_exists(self):
        listed = boto3.client("s3").list_objects_v2(
            Bucket=OUTPUT_BUCKET, Prefix=RESULT_KEY
        )
        return listed.get("KeyCount", 0) == 1

    def queued(self):
        attrs = boto3.client("sqs").get_queue_attributes(
            QueueUrl=self.queue_url, AttributeNames=["ApproximateNumberOfMessages"]
        )
        return int(attrs["Attributes"]["ApproximateNumberOfMessages"])

    def scope(self, email, versions):
        self.users.put_item(
            Item={
                "PK": f"USER#{email}",
                "SK": f"USER#{email}",
                "email": email,
                "allowedConfigVersions": versions,
            }
        )


@contextmanager
def process_changes_env():
    """The moto doubles and a freshly loaded resolver, as an ``_Env``.

    A context manager rather than only a fixture so the BDA-mode suite can build
    the same environment without importing a fixture by name.
    """
    with patch.dict(os.environ, _ENV):
        os.environ.pop("HITL_TABLE_NAME", None)
        with mock_aws():
            ddb = boto3.resource("dynamodb")
            ddb.create_table(
                TableName=TRACKING,
                KeySchema=_PK_SK,
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            ddb.create_table(
                TableName=USERS,
                KeySchema=_PK_SK,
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
                TableName=CONFIG,
                KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "Configuration", "AttributeType": "S"}
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            s3 = boto3.client("s3")
            for bucket in (INPUT_BUCKET, OUTPUT_BUCKET, WORKING_BUCKET):
                s3.create_bucket(Bucket=bucket)
            # The uploaded document: clearing its rule validation files lists the
            # input bucket beneath its key.
            s3.put_object(Bucket=INPUT_BUCKET, Key=OBJECT_KEY, Body=b"%PDF")
            s3.put_object(Bucket=OUTPUT_BUCKET, Key=RESULT_KEY, Body=b'{"a": 1}')
            queue_url = boto3.client("sqs").create_queue(QueueName="pc-doc-queue")[
                "QueueUrl"
            ]
            os.environ["QUEUE_URL"] = queue_url
            spec = importlib.util.spec_from_file_location(
                "process_changes_caller_checks_index",
                os.path.join(
                    _REPO_ROOT,
                    "nested/api-resolvers/src/lambda/process_changes_resolver/index.py",
                ),
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            yield _Env(mod, queue_url)


@pytest.fixture
def env():
    with process_changes_env() as built:
        yield built


def _seed(env, **attributes):
    """A processed one-section document; HITL fields come from ``attributes``."""
    item = {
        **DOC_KEY,
        "ObjectKey": OBJECT_KEY,
        "ObjectStatus": "COMPLETED",
        "ConfigVersion": "tenant-a",
        "Sections": [
            {
                "Id": "1",
                "PageIds": [1],
                "Class": "invoice",
                "OutputJSONUri": f"s3://{OUTPUT_BUCKET}/{RESULT_KEY}",
            }
        ],
        "Pages": [{"Id": 1, "Class": "invoice"}],
        **attributes,
    }
    env.tracking.put_item(Item={k: v for k, v in item.items() if v is not None})


def _owned(**overrides):
    """A legacy review ``rev`` has claimed (claimReview's shape)."""
    return {
        "HITLTriggered": True,
        "HITLStatus": "InProgress",
        "HITLPendingReview": "true",
        "HITLReviewOwner": "rev",
        "HITLReviewOwnerEmail": "rev@example.com",
        **overrides,
    }


_RECLASSIFY = {
    "modifiedSections": [
        {"sectionId": "1", "classification": "receipt", "pageIds": ["1"]}
    ],
    "modifiedPages": [],
}


def _call(
    env,
    groups=("Reviewer",),
    username="rev",
    email="rev@example.com",
    sub=None,
    changes=None,
):
    """Process Changes; by default a reclassification of section 1, as the UI sends it.

    ``groups`` may be a string: a single-group claim can arrive unlisted.
    """
    claims = {
        "cognito:username": username,
        "email": email,
        "cognito:groups": groups if isinstance(groups, str) else list(groups),
    }
    if sub:
        claims["sub"] = sub
    return env.mod.handler(
        {
            "info": {"fieldName": "processChanges"},
            "identity": {
                "username": username,
                "claims": claims,
            },
            "arguments": {
                "objectKey": OBJECT_KEY,
                **(_RECLASSIFY if changes is None else changes),
            },
        },
        None,
    )


def _assert_untouched(env, hitl_status):
    row = env.row()
    assert row.get("HITLStatus") == hitl_status
    assert row["ObjectStatus"] != "QUEUED"
    assert env.result_exists(), "the section's extraction object was deleted"
    assert env.queued() == 0, "the document was requeued"


def _assert_processed(env, result):
    assert result["success"] is True, result
    assert env.row()["ObjectStatus"] == "QUEUED"
    assert not env.result_exists()
    assert env.queued() == 1


# --------------------------------------------------------------------- refused


@pytest.mark.unit
class TestOwnership:
    @pytest.mark.parametrize(
        "hitl",
        [
            pytest.param(_owned(HITLReviewOwner="alice"), id="owned-by-another"),
            pytest.param(
                {"HITLTriggered": True, "HITLStatus": "PendingReview"},
                id="pending-unclaimed",
            ),
            pytest.param(
                {"HITLTriggered": True, "HITLStatus": "Review Pending"},
                id="review-pending-unclaimed",
            ),
            pytest.param({}, id="no-review"),
        ],
    )
    def test_a_reviewer_who_does_not_own_the_review_is_refused(self, env, hitl):
        _seed(env, **hitl)
        with pytest.raises(PermissionError, match="review owner") as raised:
            _call(env)
        # Attributed to the object, not to the group floor.
        assert type(raised.value).__name__ == "ResourceAccessDenied"
        _assert_untouched(env, hitl.get("HITLStatus"))

    @pytest.mark.parametrize(
        "groups",
        [("Reviewer", "Author"), ("Reviewer", "Annotator"), ("Reviewer", "Viewer")],
    )
    def test_a_second_non_admin_group_grants_no_exemption(self, env, groups):
        # Only Admin is exempt. An Author or Annotator role beside Reviewer is still
        # a caller who must hold the open review.
        _seed(env, **_owned(HITLReviewOwner="alice"))
        with pytest.raises(PermissionError, match="review owner"):
            _call(env, groups=groups)
        _assert_untouched(env, "InProgress")

    def test_an_owner_matched_only_by_email_is_refused(self, env):
        # The sibling compares the owner to the username; an email that matches is
        # not ownership there either.
        _seed(env, **_owned(HITLReviewOwner="alice"))
        with pytest.raises(PermissionError, match="review owner"):
            _call(env, username="bob", email="rev@example.com")
        _assert_untouched(env, "InProgress")

    def test_an_owner_recorded_on_a_document_with_no_open_review_is_refused(self, env):
        # Ownership is of an OPEN review: a stale owner on a row with no review
        # status grants nothing.
        _seed(env, **_owned(HITLStatus=None))
        with pytest.raises(PermissionError, match="review owner"):
            _call(env)
        _assert_untouched(env, None)

    def test_an_unreadable_review_owner_refuses(self, env):
        _seed(env, **_owned())

        class _Unreadable:
            def get_item(self, **_):
                raise RuntimeError("throttled")

        with patch.object(
            env.mod, "_tracking_table_resource", return_value=_Unreadable()
        ):
            with pytest.raises(PermissionError, match="could not be verified"):
                _call(env)
        _assert_untouched(env, "InProgress")

    def test_a_reviewer_group_claim_given_as_a_string_is_not_an_admin(self, env):
        _seed(env, **_owned(HITLReviewOwner="alice"))
        with pytest.raises(PermissionError, match="review owner"):
            _call(env, groups="Reviewer")
        _assert_untouched(env, "InProgress")

    def test_a_caller_with_no_username_is_refused_even_on_an_unowned_row(self, env):
        _seed(env, **_owned(HITLReviewOwner=None))
        with pytest.raises(PermissionError, match="review owner"):
            _call(env, username="")
        _assert_untouched(env, "InProgress")


@pytest.mark.unit
class TestFinishedReview:
    @pytest.mark.parametrize(
        "status",
        [
            "Review Completed",
            "Completed",
            "Review Skipped",
            "Skipped",
            "COMPLETED",
            "complete",
            "rejected",
        ],
    )
    def test_the_owner_of_a_finished_review_is_refused(self, env, status):
        _seed(env, **_owned(HITLStatus=status))
        with pytest.raises(ValueError, match="already finished"):
            _call(env)
        _assert_untouched(env, status)


@pytest.mark.unit
class TestDocumentInFlight:
    @pytest.mark.parametrize(
        "status", ["RUNNING", "QUEUED", "EXTRACTING", "CLASSIFYING", "OCR"]
    )
    def test_the_owner_is_refused_while_the_document_is_processing(self, env, status):
        _seed(env, **_owned(), ObjectStatus=status)
        with pytest.raises(ValueError, match="Wait for processing to finish"):
            _call(env)
        row = env.row()
        assert row["ObjectStatus"] == status
        assert row["HITLStatus"] == "InProgress"
        assert env.result_exists()
        assert env.queued() == 0

    @pytest.mark.parametrize(
        "status",
        ["RUNNING", "QUEUED", "EXTRACTING", "CLASSIFYING", "OCR", "RULE_VALIDATION"],
    )
    def test_an_admin_is_refused_while_the_document_is_processing(self, env, status):
        """Process Changes queues a run, and a second run beside one in progress
        would have both write the document. The refusal is about the document's
        state, so it applies to an Admin too, and nothing is written."""
        _seed(env, **_owned(), ObjectStatus=status)
        with pytest.raises(ValueError, match="^RUN_IN_PROGRESS: ") as refused:
            _call(env, groups=("Admin",), username="admin", email="admin@example.com")
        # A refusal (400 through the dispatcher), not a processing error.
        assert env.mod._is_refusal(refused.value)
        assert status in str(refused.value)
        row = env.row()
        assert row["ObjectStatus"] == status
        assert row["HITLStatus"] == "InProgress"
        assert "HITLReviewedBy" not in row
        assert env.result_exists()
        assert env.queued() == 0

    @pytest.mark.parametrize(
        "status", ["QUARANTINED", "MALWARE_SCAN_FAILED", "MALWARE_SCANNING"]
    )
    def test_an_admin_cannot_requeue_a_document_the_malware_gate_holds(
        self, env, status
    ):
        """A run does not go back through the ingest gate, so queueing one here
        would hand a file nothing has cleared to OCR and Bedrock."""
        _seed(env, ObjectStatus=status)
        with pytest.raises(ValueError, match="^MALWARE_GATE: ") as refused:
            _call(env, groups=("Admin",), username="admin", email="admin@example.com")
        assert env.mod._is_refusal(refused.value)
        assert env.row()["ObjectStatus"] == status
        assert env.result_exists()
        assert env.queued() == 0


@pytest.mark.unit
class TestConfigScope:
    def test_a_scoped_owner_is_refused_a_document_outside_their_scope(self, env):
        env.scope("rev@example.com", ["tenant-b"])
        _seed(env, **_owned())
        with pytest.raises(PermissionError, match="configuration scope") as raised:
            _call(env)
        assert type(raised.value).__name__ == "ResourceAccessDenied"
        _assert_untouched(env, "InProgress")

    def test_a_scope_reached_through_the_sub_pointer_is_applied(self, env):
        # The row is found by the immutable Cognito sub, not by the email: the
        # caller's address matches no row, so only the sub join finds the scope.
        env.users.put_item(
            Item={"PK": "SUB#sub-rev", "SK": "SUB#sub-rev", "userId": "u-rev"}
        )
        env.users.put_item(
            Item={
                "PK": "USER#u-rev",
                "SK": "USER#u-rev",
                "email": "old-address@example.com",
                "allowedConfigVersions": ["tenant-b"],
            }
        )
        _seed(env, **_owned())
        with pytest.raises(PermissionError, match="configuration scope"):
            _call(env, sub="sub-rev")
        _assert_untouched(env, "InProgress")

    def test_a_scoped_owner_is_refused_a_document_naming_no_profile(self, env):
        env.scope("rev@example.com", ["tenant-a"])
        _seed(env, **_owned(), ConfigVersion=None)
        with pytest.raises(PermissionError, match="configuration scope"):
            _call(env)
        _assert_untouched(env, "InProgress")

    def test_an_unresolvable_scope_refuses(self, env):
        os.environ["USERS_TABLE_NAME"] = ""
        _seed(env, **_owned())
        with pytest.raises(PermissionError, match="could not be verified"):
            _call(env)
        _assert_untouched(env, "InProgress")


@pytest.mark.unit
class TestReviewerOnATestSetDocument:
    """Test-set documents are worked by Annotators: a Reviewer-only caller is refused
    processChanges on a document carrying a ``TestSetId``, even as its review owner,
    and nothing is written."""

    def test_a_reviewer_owner_is_refused_a_test_set_document(self, env, caplog):
        _seed(env, **_owned(), TestSetId="ts-1")
        with caplog.at_level("WARNING"):
            with pytest.raises(
                PermissionError,
                match="^Unauthorized: you are not permitted to act on that document",
            ) as raised:
                _call(env)
        # Attributed to the object, not to the group floor.
        assert type(raised.value).__name__ == "ResourceAccessDenied"
        assert "Denied a document operation" in caplog.text
        _assert_untouched(env, "InProgress")

    def test_a_reviewer_owner_is_refused_a_run_document_marked_by_its_source(self, env):
        """A run's document is recognised by its ``SubmissionSource`` as well, which
        the owner check's projected read has to carry."""
        _seed(env, **_owned(), SubmissionSource="test-studio")
        with pytest.raises(
            PermissionError,
            match="^Unauthorized: you are not permitted to act on that document",
        ):
            _call(env)
        _assert_untouched(env, "InProgress")

    def test_a_reviewer_is_refused_a_run_document_marked_by_its_folder(self, env):
        """A document under a run's folder, with no marker on its row, is a run's
        when the run has a record: processChanges's owner check judges the key it
        is given."""
        key = "run-7/packet.pdf"
        env.tracking.put_item(
            Item={"PK": f"doc#{key}", "SK": "none", **_owned()},
        )
        env.tracking.put_item(Item={"PK": "testrun#run-7", "SK": "metadata"})
        event = {
            "identity": {
                "username": "rev",
                "claims": {"cognito:groups": ["Reviewer"], "email": "rev@example.com"},
            }
        }
        document = SimpleNamespace(config_version="tenant-a", status="COMPLETED")
        with pytest.raises(
            PermissionError,
            match="^Unauthorized: you are not permitted to act on that document",
        ):
            env.mod._assert_caller_may_process(event, key, document)
        # Without the run record the same key is production work.
        env.tracking.delete_item(Key={"PK": "testrun#run-7", "SK": "metadata"})
        env.mod._assert_caller_may_process(event, key, document)

    @pytest.mark.parametrize(
        "key",
        ["run-7/missing.pdf", "inbox/missing.pdf"],
        ids=["run-folder", "elsewhere"],
    )
    def test_a_reviewer_gets_one_answer_for_a_key_naming_no_document(self, env, key):
        """A key no document is tracked under is refused as a withheld document is,
        whether or not it sits under a test run's folder, before the document is
        read, so the answer does not say which runs exist."""
        env.tracking.put_item(Item={"PK": "testrun#run-7", "SK": "metadata"})
        event = {
            "info": {"fieldName": "processChanges"},
            "identity": {
                "username": "rev",
                "claims": {"cognito:groups": ["Reviewer"], "email": "rev@example.com"},
            },
            "arguments": {"objectKey": key, **_RECLASSIFY},
        }
        with pytest.raises(PermissionError) as raised:
            env.mod.handler(event, None)
        assert type(raised.value).__name__ == "ResourceAccessDenied"
        assert str(raised.value) == (
            "Unauthorized: you are not permitted to act on that document."
        )
        assert env.queued() == 0

    def test_the_owner_check_refuses_a_key_naming_no_tracked_document(self, env):
        """The check that reads the review owner refuses an untracked key on its own,
        not only through the handler's earlier guard."""
        event = {
            "identity": {
                "username": "rev",
                "claims": {"cognito:groups": ["Reviewer"], "email": "rev@example.com"},
            }
        }
        document = SimpleNamespace(config_version="tenant-a", status="COMPLETED")
        with pytest.raises(PermissionError) as raised:
            env.mod._assert_caller_may_process(event, "inbox/missing.pdf", document)
        assert type(raised.value).__name__ == "ResourceAccessDenied"
        assert str(raised.value) == (
            "Unauthorized: you are not permitted to act on that document."
        )

    def test_a_tracked_row_with_no_projected_review_fields_is_still_a_row(self, env):
        """DynamoDB answers a projection with no ``Item`` when the row carries none
        of the projected attributes, so the owner check projects ``PK`` too: a
        tracked document never routed for review gets the ownership refusal, not
        the refusal of a key that names no document."""
        stored = {"PK": "doc#inbox/a.pdf", "SK": "none", "ObjectKey": "inbox/a.pdf"}

        class _Projecting:
            def get_item(self, Key, ProjectionExpression="", **_):
                if Key["PK"] != stored["PK"]:
                    return {}
                names = [n.strip() for n in ProjectionExpression.split(",")]
                item = {k: v for k, v in stored.items() if k in names}
                return {"Item": item} if item else {}

        event = {
            "identity": {
                "username": "rev",
                "claims": {"cognito:groups": ["Reviewer"], "email": "rev@example.com"},
            }
        }
        document = SimpleNamespace(config_version="tenant-a", status="COMPLETED")
        with patch.object(
            env.mod, "_tracking_table_resource", return_value=_Projecting()
        ):
            with pytest.raises(PermissionError, match="review owner"):
                env.mod._assert_caller_may_process(event, "inbox/a.pdf", document)

    @pytest.mark.parametrize("extra", ["Author", "Annotator"])
    def test_a_reviewer_who_also_works_test_sets_is_not_refused_by_this_rule(
        self, env, extra
    ):
        _seed(env, **_owned(), TestSetId="ts-1")
        _assert_processed(env, _call(env, groups=("Reviewer", extra)))

    def test_an_admin_processes_a_test_set_document(self, env):
        _seed(env, **_owned(HITLReviewOwner="alice"), TestSetId="ts-1")
        _assert_processed(env, _call(env, groups=("Admin",), username="admin"))


# --------------------------------------------------------------------- allowed


@pytest.mark.unit
class TestStillAllowed:
    @pytest.mark.parametrize(
        "status", ["InProgress", "ReviewInProgress", "PendingReview"]
    )
    def test_the_owner_of_an_open_review_processes_changes(self, env, status):
        _seed(env, **_owned(HITLStatus=status))
        _assert_processed(env, _call(env))
        row = env.row()
        assert row["HITLStatus"] == "Review Completed"
        assert row["HITLReviewedBy"] == "rev"

    @pytest.mark.parametrize("scope", [["tenant-a"], ["tenant-*"], ["x", "tenant-a"]])
    def test_a_scoped_owner_processes_a_document_inside_their_scope(self, env, scope):
        env.scope("rev@example.com", scope)
        _seed(env, **_owned())
        _assert_processed(env, _call(env))

    @pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "ABORTED"])
    def test_the_owner_processes_a_document_in_any_editable_status(self, env, status):
        _seed(env, **_owned(), ObjectStatus=status)
        _assert_processed(env, _call(env))

    @pytest.mark.parametrize(
        "case",
        [
            pytest.param(_owned(HITLReviewOwner="alice"), id="owned-by-another"),
            pytest.param({"HITLStatus": "PendingReview"}, id="unclaimed"),
            pytest.param({}, id="no-review"),
            pytest.param(_owned(HITLStatus="Review Completed"), id="finished"),
            pytest.param(_owned(HITLStatus="rejected"), id="queue-rejected"),
        ],
    )
    def test_an_admin_is_unaffected(self, env, case):
        # Admin is never scope-looked-up: an Admin with a restrictive row and no
        # reachable users table processes changes as before.
        env.scope("admin@example.com", ["tenant-b"])
        os.environ["USERS_TABLE_NAME"] = ""
        _seed(env, **case)
        result = _call(
            env, groups=("Admin",), username="admin", email="admin@example.com"
        )
        assert result["success"] is True, result
        assert not env.result_exists()
        assert env.queued() == 1

    def test_an_admin_group_claim_given_as_a_string_is_an_admin(self, env):
        _seed(env, **_owned(HITLReviewOwner="alice"))
        _assert_processed(env, _call(env, groups="Admin", username="admin"))

    def test_reviewer_and_admin_together_is_an_admin(self, env):
        _seed(env, **_owned(HITLReviewOwner="alice"))
        _assert_processed(
            env,
            _call(env, groups=("Reviewer", "Admin"), username="admin", email="a@x.com"),
        )
