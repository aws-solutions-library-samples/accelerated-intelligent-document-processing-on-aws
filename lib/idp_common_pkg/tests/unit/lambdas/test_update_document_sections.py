# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Re-grouping a processed document's pages without reprocessing it.

The document-side counterpart to ``updateTestSetDocumentSections``, and the reason it
is not simply ``processChanges``: that operation clears each changed section's
extraction data and requeues the document, because it *delegates persistence to the
pipeline* — it never writes the document back, so the SQS run is the only thing that
saves the change. Reprocessing is its persistence mechanism, not something re-grouping
requires.

A grouping-only edit persists itself, as ``complete_section_review`` already does for
field edits, so the extracted values and any HITL corrections to them survive. These
tests pin that, and the one hazard a direct write introduces: racing a run that is
already in flight.
"""

import importlib.util
import logging
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.unit.lambdas import _review_env
from tests.unit.notifications._cfn_yaml import REPO_ROOT, load_cfn_yaml

_REPO_ROOT = os.path.join(os.path.dirname(__file__), "../../../../..")

_ENV = {
    "AWS_REGION": "us-east-1",
    "INPUT_BUCKET": "input-bucket",
    "OUTPUT_BUCKET": "output-bucket",
    "QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/1/q",
    "WORKING_BUCKET": "working-bucket",
}


@pytest.fixture
def resolver():
    """Load the flat Lambda `index.py` by path, with boto3 stubbed at import."""
    with patch.dict(os.environ, _ENV):
        with patch("boto3.client"), patch("boto3.resource"):
            spec = importlib.util.spec_from_file_location(
                "process_changes_resolver_index",
                os.path.join(
                    _REPO_ROOT,
                    "nested/api-resolvers/src/lambda/process_changes_resolver/index.py",
                ),
            )
            if spec is None or spec.loader is None:
                raise ImportError("Could not load process_changes_resolver/index.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            # These suites count the tracking-table reads of the checks; the
            # history entry a regroup records is test_process_changes_history.py's.
            mod._HISTORY_STORE_CACHE["store"] = None
            return mod


@pytest.fixture
def routing():
    """The processing mode a regroup in review reads: Pipeline unless a test says BDA.

    Yields the mock of ``bda_routing``, so a test can change the answer and can
    assert how, and whether, the mode was read.
    """
    with (
        patch("idp_common.config.ConfigurationManager"),
        patch(
            "idp_common.config.configuration_manager.bda_routing",
            return_value=SimpleNamespace(bda=False),
        ) as read,
    ):
        yield read


def _section(module, section_id, page_ids, classification, with_extraction=True):
    section = module.Section(
        section_id=section_id,
        classification=classification,
        page_ids=[str(p) for p in page_ids],
    )
    if with_extraction:
        # What must survive a re-grouping.
        section.extraction_result_uri = f"s3://out/{section_id}/result.json"
        section.attributes = {"total": f"from-{section_id}"}
    return section


def _document(module, sections, status="COMPLETED"):
    document = MagicMock()
    document.status = status
    document.sections = sections
    document.pages = {
        str(p): MagicMock(classification=None)
        for section in sections
        for p in section.page_ids
    }
    return document


def _event(object_key="packet.pdf", sections=None, groups=("Admin",)):
    return {
        "info": {"fieldName": "updateDocumentSections"},
        "identity": {"claims": {"cognito:groups": list(groups)}},
        "arguments": {"objectKey": object_key, "sections": sections or []},
    }


def _call(module, document, event):
    service = MagicMock()
    service.get_document.return_value = document
    with patch.object(module, "create_document_service", return_value=service):
        result = module.handler(event, None)
    return result, service


@pytest.mark.unit
class TestUpdateDocumentSections:
    def test_regrouping_preserves_extraction_and_does_not_requeue(self, resolver):
        """The property the whole operation exists for.

        processChanges would clear these values and requeue; a reviewer who corrected
        forty fields and then noticed the split was wrong would lose the forty.
        """
        document = _document(
            resolver,
            [
                _section(resolver, "1", [1, 2], "FieldTicket"),
                _section(resolver, "2", [3, 4], "Invoice"),
            ],
        )
        event = _event(
            sections=[
                {
                    "sectionId": "1",
                    "classification": "FieldTicket",
                    "pageIds": ["1", "2", "3"],
                },
                {"sectionId": "2", "classification": "Invoice", "pageIds": ["4"]},
            ]
        )

        result, service = _call(resolver, document, event)

        assert result["success"] is True
        assert [s.page_ids for s in document.sections] == [["1", "2", "3"], ["4"]]
        # Values kept, and attached to the section that carried them.
        assert document.sections[0].attributes == {"total": "from-1"}
        assert document.sections[1].attributes == {"total": "from-2"}
        assert document.sections[0].extraction_result_uri is not None
        # Persisted directly, not handed to the pipeline.
        service.update_document.assert_called_once_with(document)
        assert result["processingJobId"] is None

    def test_status_is_untouched_so_the_document_is_not_reprocessed(self, resolver):
        document = _document(resolver, [_section(resolver, "1", [1, 2], "Invoice")])
        event = _event(
            sections=[
                {"sectionId": "1", "classification": "Invoice", "pageIds": ["1", "2"]}
            ]
        )

        _call(resolver, document, event)

        # processChanges sets this to QUEUED and sends to SQS; that is exactly what this
        # operation must not do.
        assert document.status == "COMPLETED"

    def test_sections_are_ordered_by_first_page(self, resolver):
        """Consumers take a group index from list position, so order has to follow the
        document — same rule processChanges applies."""
        document = _document(
            resolver,
            [
                _section(resolver, "1", [3, 4], "FieldTicket"),
                _section(resolver, "2", [1, 2], "Invoice"),
            ],
        )
        event = _event(
            sections=[
                {
                    "sectionId": "1",
                    "classification": "FieldTicket",
                    "pageIds": ["3", "4"],
                },
                {"sectionId": "2", "classification": "Invoice", "pageIds": ["1", "2"]},
            ]
        )

        _call(resolver, document, event)

        assert [s.section_id for s in document.sections] == ["2", "1"]

    def test_page_classification_follows_its_new_section(self, resolver):
        """Otherwise a moved page keeps a class its section no longer has."""
        document = _document(
            resolver,
            [
                _section(resolver, "1", [1, 2], "FieldTicket"),
                _section(resolver, "2", [3], "Invoice"),
            ],
        )
        event = _event(
            sections=[
                {"sectionId": "1", "classification": "FieldTicket", "pageIds": ["1"]},
                {"sectionId": "2", "classification": "Invoice", "pageIds": ["2", "3"]},
            ]
        )

        _call(resolver, document, event)

        assert document.pages["2"].classification == "Invoice"
        assert document.pages["1"].classification == "FieldTicket"

    def test_a_new_section_carries_no_extraction_result(self, resolver):
        """Nothing has run over these pages as a group, and saying so beats inventing
        a copy of the original's values."""
        document = _document(resolver, [_section(resolver, "1", [1, 2, 3], "Invoice")])
        event = _event(
            sections=[
                {"sectionId": "1", "classification": "Invoice", "pageIds": ["1"]},
                {"sectionId": "9", "classification": "W2", "pageIds": ["2", "3"]},
            ]
        )

        _call(resolver, document, event)

        added = next(s for s in document.sections if s.section_id == "9")
        assert getattr(added, "extraction_result_uri", None) is None
        assert added.classification == "W2"

    def test_every_non_terminal_status_is_refused(self, resolver):
        """The one hazard a direct write introduces.

        processChanges is safe to call mid-run because it never writes — it hands the
        document to SQS. This would race the pipeline's own save.

        Enumerated from the Status enum rather than spot-checked. The first version of
        this test looped over QUEUED and RUNNING only, matching a guard that listed the
        same two — so the 14 statuses the pipeline actually spends its time in (OCR,
        CLASSIFYING, EXTRACTING, ASSESSING, SUMMARIZING, RULE_VALIDATION*, …) passed
        the check and got a read-modify-write underneath the running workflow. Driving
        the test off the enum means a new pipeline stage cannot reopen the hole
        unnoticed: it fails here until it is classified as terminal or not.
        """
        from idp_common.models import Status

        terminal = {
            Status.COMPLETED,
            Status.FAILED,
            Status.ABORTED,
            Status.REDACTED_SUPERSEDED,
        }
        non_terminal = [s for s in Status if s not in terminal]
        assert len(non_terminal) >= 14, "enum shrank; re-check the allow-list"

        for status in non_terminal:
            document = _document(
                resolver,
                [_section(resolver, "1", [1], "Invoice")],
                status=status.value,
            )
            event = _event(sections=[{"sectionId": "1", "pageIds": ["1"]}])

            result, service = _call(resolver, document, event)

            assert result["success"] is False, f"{status.value} was allowed through"
            service.update_document.assert_not_called()

    def test_every_terminal_status_is_allowed(self, resolver):
        """The other half: failing closed must not refuse a document nothing is writing.

        A reviewer fixing the split on a FAILED or ABORTED document is a legitimate
        thing to do, and REDACTED_SUPERSEDED is terminal too — a preprocessing hook
        made a redacted copy that processes separately and this original is left alone.
        """
        from idp_common.models import Status

        for status in (
            Status.COMPLETED,
            Status.FAILED,
            Status.ABORTED,
            Status.REDACTED_SUPERSEDED,
        ):
            document = _document(
                resolver,
                [_section(resolver, "1", [1], "Invoice")],
                status=status.value,
            )
            event = _event(sections=[{"sectionId": "1", "pageIds": ["1"]}])

            result, service = _call(resolver, document, event)

            assert result["success"] is True, f"{status.value} was refused"
            service.update_document.assert_called_once_with(document)

    def test_a_repeated_section_id_is_refused(self, resolver):
        """Otherwise it corrupts silently instead of failing.

        The rebuild looks each id up in existing_by_id, so two entries sharing one id
        resolve to the same Section object: it is appended twice and the second
        assignment overwrites page_ids, leaving the document holding two references to
        one section with the first group's pages in none. The page-level checks pass —
        both groups' pages are accounted for — so nothing else catches it.
        """
        document = _document(
            resolver,
            [
                _section(resolver, "1", [1, 2], "Invoice"),
                _section(resolver, "2", [3], "W2"),
            ],
        )
        event = _event(
            sections=[
                {"sectionId": "1", "pageIds": ["1"]},
                {"sectionId": "1", "pageIds": ["2"]},
                {"sectionId": "2", "pageIds": ["3"]},
            ]
        )

        result, service = _call(resolver, document, event)

        assert result["success"] is False
        assert "more than once" in result["message"]
        service.update_document.assert_not_called()

    def test_a_page_the_document_does_not_have_is_refused(self, resolver):
        """It used to be accepted into the section and then skipped by the
        classification loop, so the grouping claimed a page that does not exist."""
        document = _document(resolver, [_section(resolver, "1", [1, 2], "Invoice")])
        event = _event(sections=[{"sectionId": "1", "pageIds": ["1", "2", "99"]}])

        result, service = _call(resolver, document, event)

        assert result["success"] is False
        assert "99" in result["message"]
        service.update_document.assert_not_called()

    def test_a_non_numeric_page_id_is_refused_by_name(self, resolver):
        """It reached int() in the section sort and surfaced as a generic caught
        error, which tells a reviewer nothing about what to correct."""
        document = _document(resolver, [_section(resolver, "1", [1], "Invoice")])
        event = _event(sections=[{"sectionId": "1", "pageIds": ["1", "two"]}])

        result, service = _call(resolver, document, event)

        assert result["success"] is False
        assert "invalid page id" in result["message"]
        service.update_document.assert_not_called()

    def test_a_page_in_two_sections_is_refused(self, resolver):
        document = _document(
            resolver,
            [
                _section(resolver, "1", [1, 2], "Invoice"),
                _section(resolver, "2", [3], "W2"),
            ],
        )
        event = _event(
            sections=[
                {"sectionId": "1", "pageIds": ["1", "2", "3"]},
                {"sectionId": "2", "pageIds": ["3"]},
            ]
        )

        result, service = _call(resolver, document, event)

        assert result["success"] is False
        assert "in both section" in result["message"]
        service.update_document.assert_not_called()

    def test_dropping_a_grouped_page_is_refused(self, resolver):
        document = _document(
            resolver,
            [
                _section(resolver, "1", [1, 2], "Invoice"),
                _section(resolver, "2", [3], "W2"),
            ],
        )
        event = _event(sections=[{"sectionId": "1", "pageIds": ["1", "2"]}])

        result, service = _call(resolver, document, event)

        assert result["success"] is False
        assert "would no longer belong to any section" in result["message"]
        service.update_document.assert_not_called()

    def test_an_empty_section_is_refused(self, resolver):
        document = _document(resolver, [_section(resolver, "1", [1], "Invoice")])
        event = _event(
            sections=[
                {"sectionId": "1", "pageIds": ["1"]},
                {"sectionId": "2", "pageIds": []},
            ]
        )

        result, service = _call(resolver, document, event)

        assert result["success"] is False
        assert "has no pages" in result["message"]
        service.update_document.assert_not_called()


@pytest.mark.unit
class TestPerOperationRbac:
    def test_an_annotator_may_regroup_but_not_run_process_changes(self, resolver):
        """The two operations differ in what they destroy, so they differ in who may
        call them. updateDocumentSections matches completeSectionReview — the sibling
        that edits a section's content — while processChanges stays narrower because it
        regenerates extraction data."""
        assert resolver._OPERATION_GROUPS["updateDocumentSections"] == {
            "Admin",
            "Reviewer",
            "Annotator",
        }
        assert resolver._OPERATION_GROUPS["processChanges"] == {"Admin", "Reviewer"}

    def test_a_group_outside_the_operation_is_refused(self, resolver):
        document = _document(resolver, [_section(resolver, "1", [1], "Invoice")])
        event = _event(
            sections=[{"sectionId": "1", "pageIds": ["1"]}], groups=("Viewer",)
        )

        with pytest.raises(PermissionError, match="updateDocumentSections"):
            _call(resolver, document, event)

    def test_process_changes_still_refuses_an_annotator(self, resolver):
        # Widening the new operation must not widen the destructive one alongside it.
        event = {
            "info": {"fieldName": "processChanges"},
            "identity": {"claims": {"cognito:groups": ["Annotator"]}},
            "arguments": {"objectKey": "packet.pdf", "modifiedSections": []},
        }

        with pytest.raises(PermissionError, match="processChanges"):
            resolver.handler(event, None)

    def test_an_event_with_no_field_name_defaults_to_process_changes_rules(
        self, resolver
    ):
        # Direct invocations and older callers carry no info.fieldName; they must not
        # fall through to the wider group set.
        event = {
            "identity": {"claims": {"cognito:groups": ["Annotator"]}},
            "arguments": {"objectKey": "packet.pdf", "modifiedSections": []},
        }

        with pytest.raises(PermissionError, match="processChanges"):
            resolver.handler(event, None)


# ---------------------------------------------------------------------------
# Per-object scope: admitting Annotator is not confining it
# ---------------------------------------------------------------------------
# `_OPERATION_GROUPS` admits Annotator, which decides which callers reach the
# operation. An Annotator is additionally confined to the test sets named in their
# `allowedTestSets`, which decides which DOCUMENTS they reach, and the two are
# separate controls in separate files. This operation's group list was copied from
# `completeSectionReview` and the per-object check was not, so the role was admitted
# and not confined.
#
# These tests drive the real `idp_common.testset_scope` rule rather than a stub: the
# rule is shared precisely so it cannot differ between call sites, and a test that
# stubbed it would pass on a resolver calling something else. Only the two DynamoDB
# tables underneath it are faked.
class _FakeTable:
    """A tracking or users table with exactly the two reads the scope path makes."""

    def __init__(self, *, item=None, allowed_test_sets=None, raises=None):
        self._item = item
        self._allowed = allowed_test_sets
        self._raises = raises
        self.get_item_calls = 0

    def get_item(self, **kwargs):
        self.get_item_calls += 1
        if self._raises is not None:
            raise self._raises
        return {"Item": self._item} if self._item is not None else {}

    def query(self, **kwargs):
        if self._raises is not None:
            raise self._raises
        if not self._allowed:
            return {"Items": []}
        return {"Items": [{"allowedTestSets": list(self._allowed)}]}


def _annotator_event(object_key="packet.pdf", sections=None, groups=("Annotator",)):
    event = _event(object_key=object_key, sections=sections, groups=groups)
    # The users table is keyed by email, so an Annotator with no resolvable email has
    # no scope and is refused — which would make every in-scope case below pass for
    # the wrong reason.
    event["identity"]["claims"]["email"] = "annotator@example.com"
    return event


def _call_scoped(module, document, event, *, tracking, users):
    """Drive `handler` with both tables faked and both table names configured."""
    service = MagicMock()
    service.get_document.return_value = document
    tables = {"tracking-table": tracking, "users-table": users}
    resource = MagicMock()
    resource.Table.side_effect = lambda name: tables[name]
    env = {"TRACKING_TABLE": "tracking-table", "USERS_TABLE_NAME": "users-table"}
    with patch.dict(os.environ, env):
        with patch("boto3.resource", return_value=resource):
            with patch.object(module, "create_document_service", return_value=service):
                result = module.handler(event, None)
    return result, service


@pytest.mark.unit
class TestAnnotatorObjectScope:
    @pytest.fixture(autouse=True)
    def _clear_scope_cache(self):
        """`testset_scope` caches a resolved scope per Lambda container."""
        from idp_common import testset_scope

        testset_scope.clear_scope_cache()
        yield
        testset_scope.clear_scope_cache()

    @pytest.fixture
    def document(self, resolver):
        return _document(resolver, [_section(resolver, "1", [1, 2], "Invoice")])

    @staticmethod
    def _regroup():
        return [{"sectionId": "1", "pageIds": ["1", "2"]}]

    # -- refused, with the resource-level class, and nothing written ----------
    def test_an_annotator_outside_the_documents_test_set_is_refused(
        self, resolver, document
    ):
        """The defect. The group floor admits the role; the object must not."""
        tracking = _FakeTable(item={"TestSetId": "set-they-do-not-have"})
        users = _FakeTable(allowed_test_sets=["set-they-do-have"])

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup()),
                tracking=tracking,
                users=users,
            )

    def test_the_refusal_writes_nothing(self, resolver, document):
        """A refusal that still saved the re-grouping would refuse nothing."""
        tracking = _FakeTable(item={"TestSetId": "set-they-do-not-have"})
        users = _FakeTable(allowed_test_sets=["set-they-do-have"])
        service = MagicMock()
        service.get_document.return_value = document
        tables = {"tracking-table": tracking, "users-table": users}
        resource = MagicMock()
        resource.Table.side_effect = lambda name: tables[name]
        env = {"TRACKING_TABLE": "tracking-table", "USERS_TABLE_NAME": "users-table"}
        with patch.dict(os.environ, env):
            with patch("boto3.resource", return_value=resource):
                with patch.object(
                    resolver, "create_document_service", return_value=service
                ):
                    with pytest.raises(resolver.ResourceAccessDenied):
                        resolver.handler(
                            _annotator_event(sections=self._regroup()), None
                        )
        service.update_document.assert_not_called()

    def test_a_document_in_no_test_set_is_refused(self, resolver, document):
        """Production HITL work, admitted only to the Annotator holding its review
        item (TestAnnotatorHoldingAProductionItem). Here the stack has no review
        queues, so it is refused rather than read as unscoped — a record with no
        `TestSetId` is the shape every non-test-set document in the deployment has,
        so treating absence as "no restriction" would make the check a no-op for all
        of them."""
        tracking = _FakeTable(item={"ObjectKey": "packet.pdf"})
        users = _FakeTable(allowed_test_sets=["set-a"])

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup()),
                tracking=tracking,
                users=users,
            )

    def test_an_annotator_with_no_assigned_test_sets_is_refused(
        self, resolver, document
    ):
        """A half-created annotator is denied everything, not granted everything."""
        tracking = _FakeTable(item={"TestSetId": "set-a"})
        users = _FakeTable(allowed_test_sets=None)

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup()),
                tracking=tracking,
                users=users,
            )

    # -- admitted, and the operation proceeds --------------------------------
    def test_an_annotator_inside_the_documents_test_set_may_regroup(
        self, resolver, document
    ):
        """The other half, and it is not optional.

        A test written only for the refusal passes on a resolver that refuses every
        annotator — which is what an unwired users table produces — and that would
        take the role's legitimate use away rather than confine it.
        """
        tracking = _FakeTable(item={"TestSetId": "set-a"})
        users = _FakeTable(allowed_test_sets=["set-a", "set-b"])

        result, service = _call_scoped(
            resolver,
            document,
            _annotator_event(sections=self._regroup()),
            tracking=tracking,
            users=users,
        )

        assert result["success"] is True
        service.update_document.assert_called_once()

    # -- roles the check does not apply to are unchanged ---------------------
    def test_admin_is_unaffected(self, resolver, document):
        """Pinned, because a scope check that caught the roles it does not apply to
        would break ordinary review. Neither table name is configured here, so a
        check that ran at all would fail closed and this would refuse."""
        document_key = "packet.pdf"
        result, service = _call(
            resolver,
            document,
            _event(
                object_key=document_key, sections=self._regroup(), groups=("Admin",)
            ),
        )

        assert result["success"] is True
        service.update_document.assert_called_once()

    def test_a_reviewer_regroups_a_production_document(self, resolver, document):
        """A Reviewer works production review: a document with no `TestSetId` is
        re-grouped as before, after the one tracking-table read."""
        tracking = _FakeTable(item={"ObjectKey": "packet.pdf"})
        result, service = _call_scoped(
            resolver,
            document,
            # A resolvable caller with no configuration scope: the profile check
            # that follows has nothing to restrict and reads nothing.
            _annotator_event(sections=self._regroup(), groups=("Reviewer",)),
            tracking=tracking,
            users=_FakeTable(),
        )

        assert result["success"] is True
        service.update_document.assert_called_once()
        assert tracking.get_item_calls == 1

    def test_a_reviewer_is_refused_a_test_set_document(
        self, resolver, document, caplog
    ):
        """Test-set documents are worked by Annotators: a Reviewer-only caller is
        refused, as an object refusal (`ResourceAccessDenied`, a `PermissionError`),
        with a WARNING "Forbidden" line, and nothing is written."""
        tracking = _FakeTable(item={"TestSetId": "set-a"})
        with caplog.at_level("WARNING"):
            with pytest.raises(
                resolver.ResourceAccessDenied,
                match="^Unauthorized: you are not permitted to act on that document",
            ) as raised:
                _call_scoped(
                    resolver,
                    document,
                    _event(sections=self._regroup(), groups=("Reviewer",)),
                    tracking=tracking,
                    users=_FakeTable(),
                )
        assert isinstance(raised.value, PermissionError)
        assert "Denied a document operation" in caplog.text
        assert tracking.get_item_calls == 1

    def test_a_reviewer_is_refused_a_run_document_marked_by_its_source(
        self, resolver, document
    ):
        """A run's document is recognised by its ``SubmissionSource`` as well as by
        a ``TestSetId``, from the same one read."""
        tracking = _FakeTable(item={"SubmissionSource": "test-studio"})
        with pytest.raises(
            resolver.ResourceAccessDenied,
            match="^Unauthorized: you are not permitted to act on that document",
        ):
            _call_scoped(
                resolver,
                document,
                _event(sections=self._regroup(), groups=("Reviewer",)),
                tracking=tracking,
                users=_FakeTable(),
            )
        assert tracking.get_item_calls == 1

    @pytest.mark.parametrize(
        "field_name", ["updateDocumentSections", "getProcessChangesPlan"]
    )
    def test_a_reviewer_is_refused_a_run_document_marked_by_its_folder(
        self, resolver, document, field_name
    ):
        """A document under a run's folder whose row carries no marker is a run's
        when the run has a record: the fake answers every key, the run record's
        included, with an empty item."""
        event = _event(
            object_key="run-7/packet.pdf",
            sections=self._regroup(),
            groups=("Reviewer",),
        )
        event["info"]["fieldName"] = field_name
        tracking = _FakeTable(item={})
        with pytest.raises(
            resolver.ResourceAccessDenied,
            match="^Unauthorized: you are not permitted to act on that document",
        ):
            _call_scoped(
                resolver, document, event, tracking=tracking, users=_FakeTable()
            )
        assert tracking.get_item_calls == 2

    @pytest.mark.parametrize(
        "object_key",
        ["run-7/missing.pdf", "inbox/missing.pdf"],
        ids=["run-folder", "elsewhere"],
    )
    @pytest.mark.parametrize(
        "field_name", ["updateDocumentSections", "getProcessChangesPlan"]
    )
    def test_a_reviewer_gets_one_answer_for_a_key_naming_no_document(
        self, resolver, document, field_name, object_key
    ):
        """A key no document is tracked under is refused as a withheld document is,
        whether or not it sits under a test run's folder (here run-7 has a record),
        so the answer does not say which runs exist; nothing is read or written."""

        class _OnlyARunRecord(_FakeTable):
            def get_item(self, **kwargs):
                self.get_item_calls += 1
                pk = kwargs["Key"]["PK"]
                return {"Item": {"PK": pk}} if pk == "testrun#run-7" else {}

        # A resolvable caller with no configuration scope, so the profile check
        # admits them and the refusal is the one under test.
        event = _annotator_event(
            object_key=object_key, sections=self._regroup(), groups=("Reviewer",)
        )
        event["info"]["fieldName"] = field_name
        with pytest.raises(resolver.ResourceAccessDenied) as raised:
            _call_scoped(
                resolver,
                document,
                event,
                tracking=_OnlyARunRecord(),
                users=_FakeTable(),
            )
        assert str(raised.value) == (
            "Unauthorized: you are not permitted to act on that document."
        )

    def test_a_reviewer_whose_document_cannot_be_read_is_refused(
        self, resolver, document
    ):
        """An unanswerable test-set lookup refuses, as it does for an Annotator."""
        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _event(sections=self._regroup(), groups=("Reviewer",)),
                tracking=_FakeTable(raises=RuntimeError("throttled")),
                users=_FakeTable(),
            )

    def test_a_caller_holding_both_reviewer_and_annotator_is_still_scoped(
        self, resolver, document
    ):
        """The intersection of the two roles, not the union.

        Admin and Author are the pair `testset_scope` treats as unscoped; Reviewer is
        deliberately not among them. Exempting it would turn object scope OFF for
        anyone holding both, and annotators are assigned by hand in Cognito, so
        holding both is an easy mistake to make.
        """
        tracking = _FakeTable(item={"TestSetId": "set-they-do-not-have"})
        users = _FakeTable(allowed_test_sets=["set-they-do-have"])

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(
                    sections=self._regroup(), groups=("Reviewer", "Annotator")
                ),
                tracking=tracking,
                users=users,
            )

    def test_an_admin_who_also_holds_annotator_is_not_scoped(self, resolver, document):
        """Admin owns the test sets; scoping it would break test-set management."""
        result, service = _call(
            resolver,
            document,
            _event(sections=self._regroup(), groups=("Admin", "Annotator")),
        )

        assert result["success"] is True
        service.update_document.assert_called_once()

    # -- fails closed --------------------------------------------------------
    def test_a_failed_test_set_read_refuses(self, resolver, document):
        """An authorization question that cannot be answered must not resolve to
        allowed on a path that mutates. It must not resolve to a fault either: this
        handler's catch-all turns an uncaught exception into a 200 saying the
        re-grouping did not happen, which answers a question about availability to a
        question about authorization."""
        tracking = _FakeTable(raises=RuntimeError("ProvisionedThroughputExceeded"))
        users = _FakeTable(allowed_test_sets=["set-a"])

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup()),
                tracking=tracking,
                users=users,
            )

    def test_a_failed_scope_lookup_refuses(self, resolver, document):
        """The other read on the path: resolving `allowedTestSets` itself."""
        tracking = _FakeTable(item={"TestSetId": "set-a"})
        users = _FakeTable(raises=RuntimeError("ProvisionedThroughputExceeded"))

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup()),
                tracking=tracking,
                users=users,
            )

    def test_an_unconfigured_users_table_refuses(self, resolver, document):
        """Where `USERS_TABLE_NAME` is unset there is no scope to resolve, so there
        is no annotator the check can admit. Pinned as a refusal because the
        alternative reading — no table, no restriction — is the one that would make
        the check a no-op in exactly the deployment that has not wired it."""
        tracking = _FakeTable(item={"TestSetId": "set-a"})
        resource = MagicMock()
        resource.Table.side_effect = lambda name: tracking
        service = MagicMock()
        service.get_document.return_value = document
        with patch.dict(os.environ, {"TRACKING_TABLE": "tracking-table"}):
            with patch("boto3.resource", return_value=resource):
                with patch.object(
                    resolver, "create_document_service", return_value=service
                ):
                    with pytest.raises(resolver.ResourceAccessDenied):
                        resolver.handler(
                            _annotator_event(sections=self._regroup()), None
                        )
        service.update_document.assert_not_called()

    # -- the refusal is not laundered into a fault ---------------------------
    def test_the_refusal_class_survives_the_handlers_error_handling(
        self, resolver, document
    ):
        """`ResourceAccessDenied` is recognised by class NAME across the invoke
        boundary, and it is what carries `authzControl: "resource"`.

        The handler's catch-all would re-wrap it into a 200 body with
        `success: false` — destroying both signals the dispatcher derives a status
        from, so the refusal would arrive as a success and not as a denial at all.
        What prevents that is the `except PermissionError: raise` arm sitting BEFORE
        the catch-all; this asserts the outcome rather than the arrangement.
        """
        tracking = _FakeTable(item={"TestSetId": "set-they-do-not-have"})
        users = _FakeTable(allowed_test_sets=["set-they-do-have"])

        with pytest.raises(resolver.ResourceAccessDenied) as excinfo:
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup()),
                tracking=tracking,
                users=users,
            )

        # The name is the contract: the exception object does not cross the invoke
        # boundary, only `errorType`, which the dispatcher compares to this string.
        assert type(excinfo.value).__name__ == "ResourceAccessDenied"
        # A subclass, so the dispatcher's 403 and `errorType: "Unauthorized"` are
        # unchanged and only the control label differs.
        assert isinstance(excinfo.value, PermissionError)
        # Not the group floor's refusal, which this resolver words after the
        # operation. A reader of the response must be able to tell "the floor stopped
        # admitting Annotator" from "the floor was fine and the object was refused".
        assert "requires" not in str(excinfo.value)

    def test_the_permission_arm_precedes_the_catch_all(self, resolver):
        """Read structurally, because the behavioural test above cannot distinguish
        "the arms are ordered correctly" from "the catch-all happens not to match".
        Reversing them is a two-line edit that leaves every other test here green.
        """
        import ast
        import inspect
        import textwrap

        source = textwrap.dedent(inspect.getsource(resolver.handler))
        handler = ast.parse(source).body[0]
        tries = [n for n in ast.walk(handler) if isinstance(n, ast.Try)]
        arms = [
            (h.type.id if isinstance(h.type, ast.Name) else None)
            for t in tries
            for h in t.handlers
        ]
        assert "PermissionError" in arms, (
            "the handler has no `except PermissionError` arm, so a refusal is "
            "swallowed by the catch-all and returned as a 200"
        )
        assert arms.index("PermissionError") < arms.index("Exception"), (
            "the catch-all precedes the PermissionError arm, so every refusal this "
            "resolver raises is re-wrapped into a 200 body"
        )

    # -- the check runs before argument validation ---------------------------
    def test_the_scope_check_precedes_argument_validation(self, resolver, document):
        """Each guard after it answers a 200 saying the request was malformed. Placed
        after any of them, the check would not be reached for the arguments that trip
        them — and `sections: []` is both one of those and what the live RBAC matrix
        drives this operation with, so the matrix's own cell would measure nothing.
        """
        tracking = _FakeTable(item={"TestSetId": "set-they-do-not-have"})
        users = _FakeTable(allowed_test_sets=["set-they-do-have"])

        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=[]),
                tracking=tracking,
                users=users,
            )


@pytest.mark.unit
class TestUnknownGroupRefused:
    """A caller in none of the operation's groups is refused before any write."""

    def test_update_document_sections_refuses_an_unknown_group(self, resolver):
        document = _document(resolver, [_section(resolver, "1", [1], "Invoice")])
        event = _event(
            sections=[{"sectionId": "1", "pageIds": ["1"]}], groups=("SomeOtherGroup",)
        )

        with pytest.raises(PermissionError, match="updateDocumentSections"):
            _call(resolver, document, event)


@pytest.mark.unit
@pytest.mark.usefixtures("routing")
class TestRegroupInReview:
    """A document in a review queue is regrouped only by the holder of its item.

    Regrouping is part of review. Phase 1 has ended and the finalize run hasn't
    started, so nothing is running on the document; the finalize run reprocesses the
    tracked document, so the grouping saved here is the one it finishes with. Anyone
    but the holder is refused, so a regroup never lands on work someone else holds.
    """

    HOLDER = "ann@example.com"

    @staticmethod
    def _in_review(module, hitl_status="in_review"):
        document = _document(
            module,
            [_section(module, "1", [1, 2], "Invoice")],
            status="HITL_IN_PROGRESS",
        )
        document.hitl_status = hitl_status
        return document

    def _event(self, email=HOLDER, groups=("Admin",)):
        event = _event(
            sections=[{"sectionId": "1", "pageIds": ["2", "1"]}], groups=groups
        )
        event["identity"]["claims"]["email"] = email
        return event

    @staticmethod
    def _store(state, owner_key=None, missing=False):
        store = MagicMock()
        store.get_item.return_value = (
            None
            if missing
            else SimpleNamespace(state=state, owner_key=owner_key, cycle_id="cycle-1")
        )
        return store

    def _run(self, module, document, event, store):
        with patch.object(module, "_REVIEW_STORE", store):
            return _call(module, document, event)

    def test_the_holder_may_regroup(self, resolver):
        store = self._store("CLAIMED", self.HOLDER)
        result, service = self._run(
            resolver, self._in_review(resolver), self._event(), store
        )
        assert result["success"] is True, result
        service.update_document.assert_called_once()
        store.get_item.assert_called_once_with("packet.pdf")

    @pytest.mark.parametrize(
        ("state", "owner", "code"),
        [
            ("OPEN", None, "NOT_ASSIGNED"),
            ("CLAIMED", "someone@example.com", "NOT_LEASE_HOLDER"),
            ("FINALIZING", HOLDER, "FINALIZING"),
        ],
    )
    def test_anyone_but_the_holder_is_refused_and_nothing_is_written(
        self, resolver, state, owner, code
    ):
        result, service = self._run(
            resolver,
            self._in_review(resolver),
            self._event(),
            self._store(state, owner),
        )
        assert result["success"] is False
        assert result["message"].startswith(code)
        service.update_document.assert_not_called()

    def test_a_missing_review_item_is_refused(self, resolver):
        result, service = self._run(
            resolver,
            self._in_review(resolver),
            self._event(),
            self._store(None, missing=True),
        )
        assert result["message"].startswith("NO_REVIEW_ITEM")
        service.update_document.assert_not_called()

    def test_a_stack_without_review_queues_is_refused(self, resolver):
        result, service = self._run(
            resolver, self._in_review(resolver), self._event(), None
        )
        assert result["message"].startswith("REVIEW_UNAVAILABLE")
        service.update_document.assert_not_called()

    def test_a_legacy_review_in_progress_is_still_refused_as_in_flight(self, resolver):
        """Only queue-managed review is regroupable; the legacy flow is unchanged."""
        store = self._store("CLAIMED", self.HOLDER)
        result, service = self._run(
            resolver,
            self._in_review(resolver, hitl_status="InProgress"),
            self._event(),
            store,
        )
        assert result["success"] is False
        assert "Wait for processing to finish" in result["message"]
        store.get_item.assert_not_called()
        service.update_document.assert_not_called()

    # ----- a document processed in Blueprint mode ------------------------------------

    def test_a_bda_document_in_review_is_refused_with_the_bda_message(
        self, resolver, routing
    ):
        """The run after the review would have to extract the regrouped sections."""
        routing.return_value = SimpleNamespace(bda=True)
        document = self._in_review(resolver)
        document.config_version, document.config_revision = "lending", 4
        store = self._store("CLAIMED", self.HOLDER)
        service = MagicMock()
        service.get_document.return_value = document

        with patch.object(resolver, "create_document_service", return_value=service):
            with pytest.raises(ValueError) as refused:
                self._run(resolver, document, self._event(), store)

        assert str(refused.value) == resolver._BDA_MODE_MESSAGE
        assert str(refused.value).startswith("BDA_MODE: ")
        # A refusal, which the dispatcher answers with a 400.
        assert resolver._is_refusal(refused.value)
        service.update_document.assert_not_called()
        store.delete_draft.assert_not_called()
        # The mode of the configuration the document is pinned to, read strictly.
        (_manager, profile), options = routing.call_args
        assert profile == "lending"
        assert options == {"raise_errors": True, "config_revision": 4}

    def test_a_mode_that_cannot_be_read_refuses_the_regroup(self, resolver, routing):
        routing.side_effect = RuntimeError("configuration table unavailable")
        service = MagicMock()
        service.get_document.return_value = self._in_review(resolver)

        with patch.object(resolver, "create_document_service", return_value=service):
            with pytest.raises(ValueError, match="could not be determined"):
                self._run(
                    resolver,
                    service.get_document.return_value,
                    self._event(),
                    self._store("CLAIMED", self.HOLDER),
                )

        service.update_document.assert_not_called()

    def test_the_holder_is_checked_before_the_mode_is_read(self, resolver, routing):
        routing.return_value = SimpleNamespace(bda=True)

        result, _ = self._run(
            resolver,
            self._in_review(resolver),
            self._event(),
            self._store("CLAIMED", "someone@example.com"),
        )

        assert result["message"].startswith("NOT_LEASE_HOLDER")
        routing.assert_not_called()

    def test_a_bda_document_that_is_not_in_review_is_regrouped_as_before(
        self, resolver, routing
    ):
        """Only a regroup in a review is followed by a run that extracts again."""
        routing.return_value = SimpleNamespace(bda=True)
        document = _document(resolver, [_section(resolver, "1", [1, 2], "Invoice")])
        store = self._store("CLAIMED", self.HOLDER)

        result, service = self._run(resolver, document, self._event(), store)

        assert result == {
            "success": True,
            "message": (
                "Page grouping saved as 1 section(s). Extracted values were kept "
                "and may no longer match their pages."
            ),
            "processingJobId": None,
        }
        service.update_document.assert_called_once()
        routing.assert_not_called()
        store.delete_draft.assert_not_called()

    # ----- what a saved regroup answers and discards ---------------------------

    def test_the_answer_says_when_the_new_sections_are_extracted(self, resolver):
        result, _ = self._run(
            resolver,
            self._in_review(resolver),
            self._event(),
            self._store("CLAIMED", self.HOLDER),
        )

        assert result == {
            "success": True,
            "message": (
                "Page grouping saved as 1 section(s). Sections that are new or "
                "whose pages changed are extracted again when the review is "
                "completed."
            ),
            "processingJobId": None,
        }

    @staticmethod
    def _three_sections(module):
        document = _document(
            module,
            [
                _section(module, "1", [1], "Invoice"),
                _section(module, "2", [2], "Invoice"),
                _section(module, "3", [3], "W2"),
            ],
            status="HITL_IN_PROGRESS",
        )
        document.hitl_status = "in_review"
        return document

    def _regroup(self, sections, object_key="packet.pdf"):
        event = _event(object_key=object_key, sections=sections)
        event["identity"]["claims"]["email"] = self.HOLDER
        return event

    def test_the_drafts_of_removed_sections_are_deleted(self, resolver):
        store = self._store("CLAIMED", self.HOLDER)
        # Sections 2 and 3 are merged into section 1.
        event = self._regroup([{"sectionId": "1", "pageIds": ["1", "2", "3"]}])

        result, _ = self._run(resolver, self._three_sections(resolver), event, store)

        assert result["success"] is True, result
        assert sorted(call.args for call in store.delete_draft.call_args_list) == [
            ("packet.pdf", "cycle-1", "2"),
            ("packet.pdf", "cycle-1", "3"),
        ]

    def test_a_regroup_that_removes_no_section_deletes_no_draft(self, resolver):
        store = self._store("CLAIMED", self.HOLDER)
        # Page 2 moves to section 3, and a section is added: none is removed.
        event = self._regroup(
            [
                {"sectionId": "1", "pageIds": ["1"]},
                {"sectionId": "3", "pageIds": ["2"]},
                {"sectionId": "4", "pageIds": ["3"], "classification": "W2"},
                {"sectionId": "2", "pageIds": ["4"]},
            ]
        )
        document = self._three_sections(resolver)
        document.pages["4"] = MagicMock(classification=None)

        result, _ = self._run(resolver, document, event, store)

        assert result["success"] is True, result
        store.delete_draft.assert_not_called()

    def test_the_row_is_written_before_the_drafts_are_deleted(self, resolver):
        order = []
        store = self._store("CLAIMED", self.HOLDER)
        store.delete_draft.side_effect = lambda *args: order.append("draft")
        document = self._three_sections(resolver)
        service = MagicMock()
        service.get_document.return_value = document
        service.update_document.side_effect = lambda _doc: order.append("row")
        event = self._regroup(
            [
                {"sectionId": "1", "pageIds": ["1", "2"]},
                {"sectionId": "3", "pageIds": ["3"]},
            ]
        )

        with patch.object(resolver, "_REVIEW_STORE", store):
            with patch.object(
                resolver, "create_document_service", return_value=service
            ):
                result = resolver.handler(event, None)

        assert result["success"] is True, result
        assert order == ["row", "draft"]

    def test_a_regroup_that_is_not_saved_deletes_no_draft(self, resolver):
        store = self._store("CLAIMED", self.HOLDER)
        document = self._three_sections(resolver)
        service = MagicMock()
        service.get_document.return_value = document
        service.update_document.side_effect = RuntimeError("the write failed")
        event = self._regroup([{"sectionId": "1", "pageIds": ["1", "2", "3"]}])

        with patch.object(resolver, "_REVIEW_STORE", store):
            with patch.object(
                resolver, "create_document_service", return_value=service
            ):
                result = resolver.handler(event, None)

        assert result["success"] is False
        store.delete_draft.assert_not_called()

    def test_a_delete_failure_is_logged_at_warning_and_the_regroup_still_succeeds(
        self, resolver, caplog
    ):
        store = self._store("CLAIMED", self.HOLDER)
        store.delete_draft.side_effect = [RuntimeError("throttled"), None]
        event = self._regroup([{"sectionId": "1", "pageIds": ["1", "2", "3"]}])

        with caplog.at_level(logging.WARNING, "idp_common.review_queues.regrouping"):
            result, service = self._run(
                resolver, self._three_sections(resolver), event, store
            )

        assert result["success"] is True, result
        service.update_document.assert_called_once()
        # The failure does not stop the next draft from being deleted.
        assert store.delete_draft.call_count == 2
        failures = [
            record
            for record in caplog.records
            if record.name == "idp_common.review_queues.regrouping"
        ]
        assert [record.levelno for record in failures] == [logging.WARNING]
        assert "review_draft_discard_failed" in failures[0].getMessage()

    def test_an_item_that_cannot_be_read_again_does_not_fail_the_regroup(
        self, resolver, caplog
    ):
        """The holder check read the item; the read for its cycle then fails."""
        store = self._store("CLAIMED", self.HOLDER)
        store.get_item.side_effect = [
            store.get_item.return_value,
            RuntimeError("throttled"),
        ]
        event = self._regroup([{"sectionId": "1", "pageIds": ["1", "2", "3"]}])

        with caplog.at_level(logging.WARNING, "idp_common.review_queues.regrouping"):
            result, _ = self._run(
                resolver, self._three_sections(resolver), event, store
            )

        assert result["success"] is True, result
        store.delete_draft.assert_not_called()
        assert any(
            record.levelno == logging.WARNING
            and "review_draft_discard_failed" in record.getMessage()
            for record in caplog.records
        )

    def test_an_item_that_is_gone_when_read_again_has_no_draft_to_delete(
        self, resolver
    ):
        """The holder check read the item; by the read for its cycle it is gone
        (released and removed in between), so there is no cycle to delete from."""
        store = self._store("CLAIMED", self.HOLDER)
        store.get_item.side_effect = [store.get_item.return_value, None]
        event = self._regroup([{"sectionId": "1", "pageIds": ["1", "2", "3"]}])

        result, _ = self._run(resolver, self._three_sections(resolver), event, store)

        assert result["success"] is True, result
        assert store.get_item.call_count == 2
        store.delete_draft.assert_not_called()

    # ----- against the real store ----------------------------------------------

    def _held(self, env):
        """A claimed item of the holder with a draft for sections 1 and 2."""
        _review_env.finalizing_item(
            env,
            state="CLAIMED",
            owner_key=self.HOLDER,
            sections=["1", "2"],
            disposition=None,
            disposed_by=None,
            disposed_at=None,
            finalize_token=None,
            finalize_execution_name=None,
        )
        _review_env.draft(env, "1")
        _review_env.draft(env, "2")

    @staticmethod
    def _drafted(env):
        drafts = env.store.list_drafts(_review_env.KEY, _review_env.CYCLE)
        return sorted(draft.section_id for draft in drafts)

    def _two_sections(self, module):
        document = _document(
            module,
            [
                _section(module, "1", [1], "Invoice"),
                _section(module, "2", [2], "Invoice"),
            ],
            status="HITL_IN_PROGRESS",
        )
        document.hitl_status = "in_review"
        return document

    def test_the_draft_record_of_a_removed_section_is_gone(self, resolver, review_env):
        self._held(review_env)
        merge = self._regroup(
            [{"sectionId": "1", "pageIds": ["1", "2"]}], _review_env.KEY
        )

        result, _ = self._run(
            resolver, self._two_sections(resolver), merge, review_env.store
        )

        assert result["success"] is True, result
        # Section 1 keeps its draft: its id was kept.
        assert self._drafted(review_env) == ["1"]

    def test_a_section_id_that_is_reused_has_no_draft(self, resolver, review_env):
        """A regroup removes section 2; a later one gives its id to a new section."""
        self._held(review_env)
        document = self._two_sections(resolver)
        merge = self._regroup(
            [{"sectionId": "1", "pageIds": ["1", "2"]}], _review_env.KEY
        )
        split = self._regroup(
            [
                {"sectionId": "1", "pageIds": ["1"]},
                {"sectionId": "2", "pageIds": ["2"], "classification": "W2"},
            ],
            _review_env.KEY,
        )

        merged, _ = self._run(resolver, document, merge, review_env.store)
        again, _ = self._run(resolver, document, split, review_env.store)

        assert (merged["success"], again["success"]) == (True, True)
        assert [s.section_id for s in document.sections] == ["1", "2"]
        # The new section 2 has no extraction result and no reviewer corrections.
        assert document.sections[1].extraction_result_uri is None
        assert self._drafted(review_env) == ["1"]


@pytest.mark.unit
class TestTheReviewTableGrant:
    """The role allows what a regroup in review does to the review table.

    ``discard_drafts`` never raises, so a delete the role does not allow would
    only be a WARNING in the log of a deployed stack.
    """

    def test_the_role_reads_the_item_and_deletes_drafts_and_nothing_else(self):
        template = load_cfn_yaml(REPO_ROOT / "nested/api-resolvers/template.yaml")
        function = template["Resources"]["ProcessChangesResolverFunction"]
        review_table = "table/${HITLTableName}"
        granted = [
            statement
            for policy in function["Properties"]["Policies"]
            for branch in policy.get("!If", [])
            if isinstance(branch, dict)
            for statement in branch.get("Statement", [])
            if any(review_table in r.get("!Sub", "") for r in statement["Resource"])
        ]

        assert [statement["Effect"] for statement in granted] == ["Allow"]
        # GetItem: the holder check and the item's cycle. DeleteItem: the drafts.
        assert sorted(granted[0]["Action"]) == [
            "dynamodb:DeleteItem",
            "dynamodb:GetItem",
        ]
        # The table itself: neither call reads an index.
        assert [r["!Sub"] for r in granted[0]["Resource"]] == [
            "arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:"
            + review_table
        ]


# ---------------------------------------------------------------------------
# A production document in review: the Annotator holding its item may regroup it
# ---------------------------------------------------------------------------
#
# Regrouping is part of review. An Annotator may re-group a production document only
# while holding its review-queue item (CLAIMED, by their owner key from verified
# claims) and only within their configuration-profile scope; `regroup_refusal` then
# decides the in-review document as for every caller. The review store is faked; the
# scope rule (`scope_allows`) is the real one.
class _FakeReviewStore:
    def __init__(self, item=None, raises=None):
        self._item = item
        self._raises = raises
        #: The section ids whose draft was deleted.
        self.deleted = []

    def get_item(self, doc_key):
        if self._raises is not None:
            raise self._raises
        return self._item

    def delete_draft(self, doc_key, cycle_id, section_id):
        self.deleted.append(section_id)


def _review_item(
    owner_key="annotator@example.com", state="CLAIMED", profile="profile-a"
):
    item = MagicMock()
    item.owner_key = owner_key
    item.state = state
    item.profile = profile
    return item


@pytest.mark.unit
@pytest.mark.usefixtures("routing")
class TestAnnotatorHoldingAProductionItem:
    @pytest.fixture
    def document(self, resolver):
        doc = _document(
            resolver,
            [
                _section(resolver, "1", [1], "Invoice"),
                _section(resolver, "2", [2], "W2"),
            ],
            status="HITL_IN_PROGRESS",
        )
        doc.hitl_status = "in_review"
        return doc

    @staticmethod
    def _regroup():
        return [{"sectionId": "1", "pageIds": ["1", "2"]}]

    def _call(self, resolver, document, *, store, scope=None, scope_raises=None):
        tracking = _FakeTable(item={"ObjectKey": "packet.pdf"})
        users = _FakeTable(allowed_test_sets=[])

        def scope_of(_claims):
            if scope_raises is not None:
                raise scope_raises
            return scope

        with patch.object(resolver, "_REVIEW_STORE", store):
            with patch.object(resolver, "_caller_config_scope", side_effect=scope_of):
                return _call_scoped(
                    resolver,
                    document,
                    _annotator_event(sections=self._regroup()),
                    tracking=tracking,
                    users=users,
                )

    def test_the_holder_may_regroup_and_the_grouping_is_saved(self, resolver, document):
        store = _FakeReviewStore(_review_item())
        result, service = self._call(
            resolver, document, store=store, scope=["profile-a"]
        )
        assert result["success"] is True
        service.update_document.assert_called_once()
        # Section 2 was merged into section 1, so its draft goes with it.
        assert store.deleted == ["2"]

    def test_an_unscoped_holder_may_regroup(self, resolver, document):
        result, service = self._call(
            resolver, document, store=_FakeReviewStore(_review_item())
        )
        assert result["success"] is True
        service.update_document.assert_called_once()

    @pytest.mark.parametrize(
        "item",
        [
            _review_item(owner_key="someone@example.com"),
            _review_item(state="OPEN", owner_key=None),
            _review_item(state="FINALIZING"),
            None,
        ],
        ids=["held-by-someone-else", "unclaimed", "finalizing", "no-review-item"],
    )
    def test_anyone_but_the_holder_is_refused_and_nothing_is_written(
        self, resolver, document, item
    ):
        service = MagicMock()
        service.get_document.return_value = document
        with patch.object(resolver, "create_document_service", return_value=service):
            with pytest.raises(resolver.ResourceAccessDenied):
                self._call(resolver, document, store=_FakeReviewStore(item))
        service.update_document.assert_not_called()

    @pytest.mark.parametrize(
        "profile", ["profile-b", ""], ids=["other-profile", "no-profile"]
    )
    def test_a_held_item_outside_the_callers_scope_is_refused(
        self, resolver, document, profile
    ):
        with pytest.raises(resolver.ResourceAccessDenied) as exc:
            self._call(
                resolver,
                document,
                store=_FakeReviewStore(_review_item(profile=profile)),
                scope=["profile-a"],
            )
        assert "configuration scope" in str(exc.value)

    def test_a_failed_review_item_read_refuses(self, resolver, document):
        with pytest.raises(resolver.ResourceAccessDenied) as exc:
            self._call(
                resolver, document, store=_FakeReviewStore(raises=RuntimeError("down"))
            )
        assert "could not be verified" in str(exc.value)

    def test_a_failed_scope_lookup_refuses(self, resolver, document):
        from idp_common.config_scope import ScopeLookupError

        with pytest.raises(resolver.ResourceAccessDenied) as exc:
            self._call(
                resolver,
                document,
                store=_FakeReviewStore(_review_item()),
                scope_raises=ScopeLookupError("users table unavailable"),
            )
        assert "could not be verified" in str(exc.value)

    def test_a_stack_with_no_review_queues_refuses(self, resolver, document):
        with pytest.raises(resolver.ResourceAccessDenied):
            self._call(resolver, document, store=None)


class _ScopedUsersTable:
    """A users table whose email lookup answers one ``allowedConfigVersions``."""

    def __init__(self, allowed_config_versions):
        self._allowed = allowed_config_versions

    def get_item(self, **kwargs):
        return {}

    def query(self, **kwargs):
        return {"Items": [{"allowedConfigVersions": list(self._allowed)}]}


@pytest.mark.unit
class TestProductionDocumentProfileScope:
    """A production document is re-grouped only within the caller's profile scope.

    Before this check a Reviewer, or an Author or Annotator who also held Reviewer,
    re-grouped any production document that was not in review whatever its profile:
    the only object checks on the path were the test-set ones.
    """

    @pytest.fixture(autouse=True)
    def _clear_caches(self, resolver):
        from idp_common import testset_scope

        testset_scope.clear_scope_cache()
        resolver._user_scope_cache.clear()
        yield
        testset_scope.clear_scope_cache()
        resolver._user_scope_cache.clear()

    @pytest.fixture
    def document(self, resolver):
        return _document(resolver, [_section(resolver, "1", [1, 2], "Invoice")])

    @staticmethod
    def _regroup():
        return [{"sectionId": "1", "pageIds": ["1", "2"]}]

    @pytest.mark.parametrize(
        "groups", [("Reviewer",), ("Author", "Reviewer"), ("Author", "Annotator")]
    )
    def test_a_document_outside_the_callers_scope_is_refused(
        self, resolver, document, groups
    ):
        tracking = _FakeTable(
            item={"ObjectKey": "packet.pdf", "ConfigVersion": "payroll"}
        )
        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup(), groups=groups),
                tracking=tracking,
                users=_ScopedUsersTable(["lending-*"]),
            )

    def test_the_refusal_writes_nothing(self, resolver, document):
        service = MagicMock()
        service.get_document.return_value = document
        tracking = _FakeTable(item={"ConfigVersion": "payroll"})
        users = _ScopedUsersTable(["lending-*"])
        tables = {"tracking-table": tracking, "users-table": users}
        resource = MagicMock()
        resource.Table.side_effect = lambda name: tables[name]
        env = {"TRACKING_TABLE": "tracking-table", "USERS_TABLE_NAME": "users-table"}
        with (
            patch.dict(os.environ, env),
            patch("boto3.resource", return_value=resource),
        ):
            with patch.object(
                resolver, "create_document_service", return_value=service
            ):
                with pytest.raises(resolver.ResourceAccessDenied):
                    resolver.handler(
                        _annotator_event(
                            sections=self._regroup(), groups=("Reviewer",)
                        ),
                        None,
                    )
        service.update_document.assert_not_called()

    def test_a_document_inside_the_callers_scope_is_regrouped(self, resolver, document):
        tracking = _FakeTable(item={"ConfigVersion": "lending-v2"})
        result, service = _call_scoped(
            resolver,
            document,
            _annotator_event(sections=self._regroup(), groups=("Reviewer",)),
            tracking=tracking,
            users=_ScopedUsersTable(["lending-*"]),
        )
        assert result["success"] is True
        service.update_document.assert_called_once()

    def test_a_document_with_no_tracking_row_is_refused_for_a_scoped_caller(
        self, resolver, document
    ):
        with pytest.raises(resolver.ResourceAccessDenied):
            _call_scoped(
                resolver,
                document,
                _annotator_event(sections=self._regroup(), groups=("Reviewer",)),
                tracking=_FakeTable(item=None),
                users=_ScopedUsersTable(["lending-*"]),
            )

    def test_an_admin_is_not_looked_up(self, resolver, document):
        tracking = _FakeTable(item={"ConfigVersion": "payroll"})
        result, _ = _call_scoped(
            resolver,
            document,
            _event(sections=self._regroup(), groups=("Admin",)),
            tracking=tracking,
            users=_ScopedUsersTable(["lending-*"]),
        )
        assert result["success"] is True
        assert tracking.get_item_calls == 0

    def test_a_tracking_read_that_fails_refuses_a_scoped_caller(
        self, resolver, document
    ):
        """Author + Annotator reaches only this check's read (the test-set check
        exempts Author), so a failure here is the failure under test."""
        service = MagicMock()
        service.get_document.return_value = document
        tracking = _FakeTable(raises=RuntimeError("ProvisionedThroughputExceeded"))
        users = _ScopedUsersTable(["lending-*"])
        tables = {"tracking-table": tracking, "users-table": users}
        resource = MagicMock()
        resource.Table.side_effect = lambda name: tables[name]
        env = {"TRACKING_TABLE": "tracking-table", "USERS_TABLE_NAME": "users-table"}
        with (
            patch.dict(os.environ, env),
            patch("boto3.resource", return_value=resource),
        ):
            with patch.object(
                resolver, "create_document_service", return_value=service
            ):
                with pytest.raises(resolver.ResourceAccessDenied):
                    resolver.handler(
                        _annotator_event(
                            sections=self._regroup(), groups=("Author", "Annotator")
                        ),
                        None,
                    )
        assert tracking.get_item_calls == 1
        service.update_document.assert_not_called()
