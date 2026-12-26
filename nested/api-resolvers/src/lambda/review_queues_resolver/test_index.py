# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The review queues resolver as a dispatcher: group gate, caller, errors, queue CRUD.

The queue semantics (claims, leases, dispositions, membership) belong to
``idp_common.review_queues`` and are tested there. This suite pins what the handler
adds, with a stub service: every field is group-gated server-side before any work,
the caller and their config-version scope come from verified claims and fail
closed, domain errors leave as exactly ``PermissionError``, ``ValueError`` or
``ResourceNotFound``, and the queue-definition operations map the API shape.
"""

from unittest.mock import MagicMock, patch

import pytest
from _harness import event as _event
from _harness import load as _load
from _harness import stub_service as _stub_service

from idp_common import document_scope
from idp_common.api_adapter import ResourceAccessDenied, ResourceNotFound
from idp_common.review_queues import (
    ReviewAccessDenied,
    ReviewConflict,
    ReviewItemNotFound,
    ReviewValidationError,
)
from idp_common.review_queues import caller_scope as _caller_scope
from idp_common.review_queues.api_models import MyReviewQueues
from idp_common.review_queues.queue_defs import DEFAULT_RELEASE_REASONS, QueueDefinition

#: The operations a queue worker (Admin, Annotator or Reviewer) calls, and the Admin-only
#: rest. Pinned here, so a change to either set is a deliberate edit to this list.
_WORKER_FIELDS = dict.fromkeys(
    [
        "getMyReviewQueues",
        "listReviewQueueItems",
        "listMyReviewWork",
        "getReviewItem",
        "claimReviewItem",
        "claimNextReviewItem",
        "releaseReviewItem",
        "saveReviewDraft",
        "saveReviewAnswers",
        "completeReviewItem",
        "rejectReviewItem",
        "sendBackReviewItem",
        "getReviewCompletionPlan",
    ]
)
_ADMIN_FIELDS = dict.fromkeys(
    [
        "renewReviewLease",
        "skipReviewItem",
        "getReviewQueuesOverview",
        "forceReleaseReviewItem",
        "reassignReviewItem",
        "takeOverReviewItem",
        "moveReviewItem",
        "listReviewQueues",
        "listAnnotators",
        "createReviewQueue",
        "updateReviewQueue",
        "deleteReviewQueue",
        "testRoutingTable",
        "getReviewResult",
        "getReviewQuestionnaire",
        "listDocumentReviewResults",
    ]
)


def _echo(d, create, expected_version=None):
    """A store's put as the stub's side effect: the definition comes back as written."""
    return d


def _model(payload):
    m = MagicMock()
    m.model_dump.return_value = payload
    return m


@pytest.fixture
def module():
    m = _load()
    assert m._SERVICE is None  # no table at import
    m._SERVICE = _stub_service()
    return m


@pytest.mark.unit
class TestTheServiceIsBuilt:
    """The service completes reviews, and for that it asks this function for the
    mode and the configuration of a profile at a revision."""

    def _built_with(self):
        built = {}

        def factory(**kwargs):
            built.update(kwargs)

        with patch(
            "idp_common.review_queues.service.create_review_queue_service", factory
        ):
            m = _load()
        return m, built

    def test_with_a_resolver_of_the_configuration(self):
        m, built = self._built_with()

        assert set(built) == {"configuration_of"}
        manager = MagicMock(name="ConfigurationManager")
        with (
            patch.object(m, "_configuration_manager", return_value=manager),
            patch.object(m, "resolve_processing_mode", return_value="resolved") as read,
        ):
            assert built["configuration_of"]("lending", 4) == "resolved"
        read.assert_called_once_with(manager, "lending", 4)

    def test_an_item_with_no_profile_reads_the_default_one(self):
        m, built = self._built_with()

        with (
            patch.object(m, "_configuration_manager", return_value="manager"),
            patch.object(m, "resolve_processing_mode") as read,
        ):
            built["configuration_of"]("", None)
        read.assert_called_once_with("manager", "default", None)

    def test_no_configuration_is_read_when_the_function_loads(self):
        """The manager is built when the service first asks, not at import."""
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager"
        ) as manager:
            m = _load()

        manager.assert_not_called()
        assert m._CONFIG_MANAGERS == {}


@pytest.mark.unit
class TestGroupGate:
    def test_every_field_is_gated(self, module):
        assert set(module._FIELD_GROUPS) == set(module._FIELDS)

    def test_unsupported_field_is_a_bad_request(self, module):
        with pytest.raises(ValueError, match="unsupported field"):
            module.handler(_event("dropQueues"), None)

    @pytest.mark.parametrize(
        "field",
        [
            "createReviewQueue",
            "deleteReviewQueue",
            "reassignReviewItem",
            "skipReviewItem",
            "takeOverReviewItem",
        ],
    )
    def test_annotator_is_refused_admin_operations_before_any_work(self, module, field):
        with (
            patch.object(module, "_caller_context") as caller,
            pytest.raises(PermissionError, match="ROLE: .*Admin"),
        ):
            module.handler(_event(field, groups=("Annotator",)), None)
        caller.assert_not_called()
        assert module._SERVICE.mock_calls == []

    def test_the_pinned_lists_cover_every_operation(self, module):
        assert set(_WORKER_FIELDS) | set(_ADMIN_FIELDS) == set(module._FIELD_GROUPS)
        assert all(module._FIELD_GROUPS[f] == module._WORKERS for f in _WORKER_FIELDS)
        assert all(module._FIELD_GROUPS[f] == module._ADMIN for f in _ADMIN_FIELDS)

    @pytest.mark.parametrize("field", sorted(_WORKER_FIELDS))
    def test_reviewer_reaches_every_worker_operation(self, module, field):
        # Reviewers work Production queues as Annotators do: the group floor admits
        # them, and the service then decides the queue and the item.
        assert "Reviewer" in module._FIELD_GROUPS[field]
        with patch.object(module, "_caller_context") as caller:
            caller.return_value = MagicMock(is_admin=False)
            try:
                module.handler(_event(field, groups=("Reviewer",)), None)
            except PermissionError as exc:
                assert "ROLE" not in str(exc), f"{field} refused a Reviewer by role"
            except Exception:  # noqa: BLE001 — argument validation is not the question here
                pass
        caller.assert_called_once()

    @pytest.mark.parametrize("field", sorted(_ADMIN_FIELDS))
    def test_reviewer_is_refused_admin_operations(self, module, field):
        with (
            patch.object(module, "_caller_context") as caller,
            pytest.raises(PermissionError, match="ROLE: .*Admin"),
        ):
            module.handler(_event(field, groups=("Reviewer",)), None)
        caller.assert_not_called()

    def test_viewer_is_refused_worker_operations(self, module):
        with pytest.raises(PermissionError, match="ROLE"):
            module.handler(_event("listMyReviewWork", groups=("Viewer",)), None)

    def test_unconfigured_table_is_a_server_fault(self, module):
        module._SERVICE = None
        with pytest.raises(RuntimeError):
            module.handler(_event("getReviewQueuesOverview"), None)


class _Tracking:
    """A tracking table holding ``rows`` (keyed by PK); records each read."""

    def __init__(self, rows):
        self.rows = rows
        self.reads = []

    def get_item(self, Key, **_kwargs):
        self.reads.append(Key["PK"])
        row = self.rows.get(Key["PK"])
        return {"Item": row} if row is not None else {}


#: A Test Studio run's document, by each of the three markers that recognise one.
_RUN_DOCUMENTS = {
    "test-set-id": ("a.pdf", {"doc#a.pdf": {"TestSetId": "ts-1"}}),
    "submission-source": ("a.pdf", {"doc#a.pdf": {"SubmissionSource": "test-studio"}}),
    "run-folder": ("run-7/a.pdf", {"testrun#run-7": {"PK": "testrun#run-7"}}),
}


def _reviewer(groups=("Reviewer",)):
    return MagicMock(is_admin=False, groups=frozenset(groups))


@pytest.mark.unit
class TestTestStudioRunDocuments:
    """An operation naming a Test Studio run's document is refused to a caller
    without Test Studio, as the document reads refuse it, before the service runs."""

    @pytest.mark.parametrize("marker", sorted(_RUN_DOCUMENTS))
    @pytest.mark.parametrize("field", ["getReviewItem", "claimReviewItem"])
    def test_a_reviewer_is_refused(self, module, field, marker):
        key, rows = _RUN_DOCUMENTS[marker]
        module._tracking_table = lambda: _Tracking(rows)
        args = {"objectKey": key, "cycleId": "0" * 21}
        with (
            patch.object(module, "_caller_context", return_value=_reviewer()),
            pytest.raises(PermissionError, match="^Unauthorized: you are not"),
        ):
            module.handler(_event(field, args, groups=("Reviewer",)), None)
        assert module._SERVICE.mock_calls == []

    @pytest.mark.parametrize("groups", [("Annotator",), ("Reviewer", "Annotator")])
    def test_a_test_studio_role_is_answered_with_no_read(self, module, groups):
        tracking = _Tracking(_RUN_DOCUMENTS["submission-source"][1])
        module._tracking_table = lambda: tracking
        module._SERVICE.get_item_detail.return_value = _model({"objectKey": "a.pdf"})
        with patch.object(module, "_caller_context", return_value=_reviewer(groups)):
            module.handler(
                _event("getReviewItem", {"objectKey": "a.pdf"}, groups=groups), None
            )
        module._SERVICE.get_item_detail.assert_called_once()
        assert tracking.reads == []

    @pytest.mark.parametrize("field", ["getReviewItem", "claimReviewItem"])
    def test_a_run_document_refusal_is_attributed_to_the_document(self, module, field):
        key, rows = _RUN_DOCUMENTS["test-set-id"]
        module._tracking_table = lambda: _Tracking(rows)
        args = {"objectKey": key, "cycleId": "0" * 21}
        with (
            patch.object(module, "_caller_context", return_value=_reviewer()),
            pytest.raises(ResourceAccessDenied, match="^Unauthorized: you are not"),
        ):
            module.handler(_event(field, args, groups=("Reviewer",)), None)

    @pytest.mark.parametrize(
        "key",
        ["run-7/missing.pdf", "inbox/missing.pdf"],
        ids=["under-a-run-folder", "elsewhere"],
    )
    @pytest.mark.parametrize("field", ["getReviewItem", "claimReviewItem"])
    def test_a_key_naming_no_document_is_refused_as_a_withheld_one(
        self, module, field, key
    ):
        """A Reviewer gets the same answer for a key that names no document whether
        or not it sits under a test run's folder, so the answer does not say which
        runs exist; the service is not reached."""
        module._tracking_table = lambda: _Tracking(
            {"testrun#run-7": {"PK": "testrun#run-7"}}
        )
        module._SERVICE.get_item_detail.side_effect = ReviewItemNotFound(
            "NOT_FOUND", "no item"
        )
        module._SERVICE.claim.side_effect = ReviewItemNotFound("NOT_FOUND", "no item")
        args = {"objectKey": key, "cycleId": "0" * 21}
        with (
            patch.object(module, "_caller_context", return_value=_reviewer()),
            pytest.raises(ResourceAccessDenied) as refused,
        ):
            module.handler(_event(field, args, groups=("Reviewer",)), None)
        assert str(refused.value) == document_scope.REFUSAL
        assert module._SERVICE.mock_calls == []

    def test_a_workflow_case_item_is_not_read_as_a_document(self, module):
        """A case item's key names a case step, which has no tracking row; it is
        the service's to decide, not refused as a key that names no document."""
        tracking = _Tracking({})
        module._tracking_table = lambda: tracking
        module._SERVICE.get_item_detail.return_value = _model({"objectKey": "x"})
        key = "CASE#c-" + "0" * 32 + "#review"
        with patch.object(module, "_caller_context", return_value=_reviewer()):
            module.handler(
                _event("getReviewItem", {"objectKey": key}, groups=("Reviewer",)), None
            )
        module._SERVICE.get_item_detail.assert_called_once()
        assert tracking.reads == []

    @pytest.mark.parametrize("groups", [("Annotator",), ("Reviewer", "Annotator")])
    def test_a_test_studio_role_is_answered_for_a_key_naming_no_document(
        self, module, groups
    ):
        tracking = _Tracking({})
        module._tracking_table = lambda: tracking
        module._SERVICE.get_item_detail.side_effect = ReviewItemNotFound(
            "NOT_FOUND", "no item"
        )
        with (
            patch.object(module, "_caller_context", return_value=_reviewer(groups)),
            pytest.raises(ResourceNotFound),
        ):
            module.handler(
                _event(
                    "getReviewItem", {"objectKey": "inbox/missing.pdf"}, groups=groups
                ),
                None,
            )
        assert tracking.reads == []

    def test_a_production_document_reaches_the_service(self, module):
        module._tracking_table = lambda: _Tracking({"doc#inbox/a.pdf": {}})
        module._SERVICE.get_item_detail.return_value = _model({"objectKey": "x"})
        with patch.object(module, "_caller_context", return_value=_reviewer()):
            module.handler(_event("getReviewItem", {"objectKey": "inbox/a.pdf"}), None)
        module._SERVICE.get_item_detail.assert_called_once()


@pytest.mark.unit
class TestCaller:
    def test_admin_is_unscoped_and_never_looks_up_scope(self, module):
        module._SERVICE.overview.return_value = _model({"queues": []})
        with patch.object(_caller_scope, "resolve_allowed_config_versions") as scope:
            assert module.handler(_event("getReviewQueuesOverview"), None) == {
                "queues": []
            }
        scope.assert_not_called()
        caller = module._SERVICE.overview.call_args.args[0]
        assert (caller.is_admin, caller.allowed_versions) == (True, None)
        assert caller.email == "admin@example.com"

    def test_annotator_carries_their_scope(self, module):
        module._SERVICE.list_my_work.return_value = _model({"items": []})
        with patch.object(
            _caller_scope, "resolve_allowed_config_versions", return_value=["lending"]
        ):
            module.handler(
                _event("listMyReviewWork", groups=("Annotator",), email="a@x.com"),
                None,
            )
        caller = module._SERVICE.list_my_work.call_args.args[0]
        assert caller.is_admin is False
        assert caller.allowed_versions == ["lending"]

    def test_a_failed_scope_lookup_refuses(self, module):
        with (
            patch.object(
                _caller_scope,
                "resolve_allowed_config_versions",
                side_effect=RuntimeError("table down"),
            ),
            pytest.raises(PermissionError, match="OUT_OF_SCOPE"),
        ):
            module.handler(
                _event("listMyReviewWork", groups=("Annotator",), email="a@x.com"),
                None,
            )
        module._SERVICE.list_my_work.assert_not_called()

    @pytest.mark.parametrize("group", ["Reviewer", "Annotator"])
    def test_the_scope_lookup_receives_the_claim_as_issued(self, module, group):
        """EmailIndex matches the stored address exactly, so a lowercased lookup
        misses a mixed-case row and reads as unrestricted. The lookup gets the claim
        as issued; the caller's ``email`` stays lowercased."""
        module._SERVICE.list_my_work.return_value = _model({"items": []})
        recorded = []

        def lookup(email, **kwargs):
            recorded.append((email, kwargs.get("caller_sub")))
            return ["lending"]

        with patch.object(_caller_scope, "resolve_allowed_config_versions", lookup):
            module.handler(
                _event(
                    "listMyReviewWork", groups=(group,), email="Mixed.Case@Example.com"
                ),
                None,
            )
        assert recorded == [("Mixed.Case@Example.com", "sub-1")]
        caller = module._SERVICE.list_my_work.call_args.args[0]
        assert caller.email == "mixed.case@example.com"
        assert caller.allowed_versions == ["lending"]

    def test_no_caller_identity_refuses(self, module):
        event = _event("getReviewQueuesOverview")
        event["identity"]["claims"] = {"cognito:groups": ["Admin"]}
        with pytest.raises(PermissionError, match="ROLE: no caller identity"):
            module.handler(event, None)


@pytest.mark.unit
class TestErrors:
    @pytest.mark.parametrize(
        ("raised", "expected"),
        [
            (ReviewAccessDenied("NOT_MEMBER", "no"), PermissionError),
            (ReviewConflict("ALREADY_CLAIMED", "taken"), ValueError),
            (ReviewValidationError("BAD_CURSOR", "bad"), ValueError),
            (ReviewItemNotFound("NOT_FOUND", "gone"), ResourceNotFound),
        ],
    )
    def test_domain_errors_leave_as_exact_builtins(self, module, raised, expected):
        module._SERVICE.overview.side_effect = raised
        with pytest.raises(expected) as exc:
            module.handler(_event("getReviewQueuesOverview"), None)
        assert type(exc.value) is expected
        assert str(raised) in str(exc.value)

    def test_bad_arguments_are_a_bad_request(self, module):
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(_event("getReviewQueuesOverview", {"x": 1}), None)
        module._SERVICE.overview.assert_not_called()


@pytest.mark.unit
class TestMyQueues:
    """``getMyReviewQueues``: what Review Management reads about the switches."""

    @pytest.mark.parametrize("enabled", [True, False, None])
    def test_the_answer_says_whether_review_routing_is_on(self, module, enabled):
        """``None`` is "could not be read", which the page does not warn about."""
        module._SERVICE.get_my_queues.return_value = MyReviewQueues(
            default_queue_enabled=True, review_routing_enabled=enabled
        )

        result = module.handler(_event("getMyReviewQueues"), None)

        assert result["reviewRoutingEnabled"] is enabled
        assert result["defaultQueueEnabled"] is True
        assert set(result) == {
            "queues",
            "myClaimCount",
            "items",
            "defaultQueueEnabled",
            "bulkSkipSyncLimit",
            "reviewRoutingEnabled",
        }


@pytest.mark.unit
class TestQueueDefinitions:
    def test_create_maps_the_api_shape_both_ways(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        result = module.handler(
            _event(
                "createReviewQueue",
                {
                    "input": {
                        "id": " Claims ",
                        "priority": 70,
                        "timeLimitMinutes": 15,
                        "eligibleAnnotators": ["A@x.com"],
                        "rejectReasons": ["Blurry"],
                    }
                },
            ),
            None,
        )
        (definition,) = store.put.call_args.args
        assert store.put.call_args.kwargs == {"create": True}
        assert isinstance(definition, QueueDefinition)
        assert result == {
            "id": "claims",
            "name": "Claims",
            "description": None,
            "priority": 70,
            "checklist": [],
            "rejectReasons": ["Blurry"],
            "releaseReasons": list(DEFAULT_RELEASE_REASONS),
            "acceptedReasons": [],
            "reroutedReasons": [],
            "timeLimitMinutes": 15,
            "eligibleAnnotators": ["a@x.com"],
            "isDefaultQueue": False,
            "enabled": True,
            "version": 0,
            # A queue never given a questionnaire: today's behaviour (#1980).
            "questionnaire": None,
            "extractedData": "edit",
            "documentPages": "shown",
        }

    def test_create_takes_the_switch(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        result = module.handler(
            _event("createReviewQueue", {"input": {"id": "q", "enabled": False}}),
            None,
        )
        assert result["enabled"] is False

    def test_a_confidence_threshold_in_the_input_is_ignored(self, module):
        """An older client may still send one; queues have no threshold."""
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        result = module.handler(
            _event(
                "createReviewQueue",
                {"input": {"id": "q", "confidenceThreshold": 1.5}},
            ),
            None,
        )
        store.put.assert_called_once()
        assert "confidenceThreshold" not in result

    def test_update_writes_over_an_existing_queue(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = QueueDefinition(
            id="default", enabled=False, version=4
        )
        result = module.handler(
            _event("updateReviewQueue", {"input": {"id": "default"}}), None
        )
        # No version sent (an older client): the update is checked against the read
        # made here, so the merged switch cannot be one another write has replaced.
        assert store.put.call_args.kwargs == {"create": False, "expected_version": 4}
        assert result["isDefaultQueue"] is True
        # Left out of the input, the switch keeps its stored value.
        assert result["enabled"] is False
        store.invalidate.assert_called_once()

    def test_update_changes_the_switch(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = QueueDefinition(id="default", enabled=False)
        result = module.handler(
            _event(
                "updateReviewQueue",
                {
                    "input": {
                        "id": "default",
                        "enabled": True,
                    }
                },
            ),
            None,
        )
        assert result["enabled"] is True

    def test_update_keeps_the_stored_reason_lists_when_omitted(self, module):
        """A save that leaves a list out keeps it; it never resets to the defaults."""
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = QueueDefinition(
            id="claims",
            release_reasons=["Needs a specialist"],
            reject_reasons=["Blurry"],
            rerouted_reasons=[{"key": "fraud", "label": "Fraud", "target": "Fraud"}],
        )
        result = module.handler(
            _event("updateReviewQueue", {"input": {"id": "claims"}}), None
        )
        assert result["releaseReasons"] == ["Needs a specialist"]
        assert result["rejectReasons"] == ["Blurry"]
        assert result["reroutedReasons"] == [
            {"key": "fraud", "label": "Fraud", "target": "Fraud"}
        ]

    def test_update_sets_the_release_reasons_given(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = QueueDefinition(id="claims")
        result = module.handler(
            _event(
                "updateReviewQueue",
                {
                    "input": {
                        "id": "claims",
                        "releaseReasons": [" Busy ", "Busy", "Other"],
                        "acceptedReasons": [{"key": "checked", "label": "Checked"}],
                    }
                },
            ),
            None,
        )
        assert result["releaseReasons"] == ["Busy", "Other"]
        assert result["acceptedReasons"] == [
            {"key": "checked", "label": "Checked", "target": None}
        ]

    def test_skip_reasons_is_refused(self, module):
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(
                _event(
                    "updateReviewQueue",
                    {"input": {"id": "claims", "skipReasons": ["Busy"]}},
                ),
                None,
            )

    def test_skip_requires_a_reason(self, module):
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(
                _event(
                    "releaseReviewItem",
                    {"objectKey": "a.pdf", "cycleId": "0" * 21},
                ),
                None,
            )
        module._SERVICE.release.assert_not_called()

    def test_release_passes_its_reason_and_note_to_the_service(self, module):
        module._SERVICE.release.return_value = _model({"state": "OPEN"})
        module.handler(
            _event(
                "releaseReviewItem",
                {
                    "objectKey": "a.pdf",
                    "cycleId": "0" * 21,
                    "reason": "Out of time",
                    "reviewNote": "back tomorrow",
                },
            ),
            None,
        )
        args = module._SERVICE.release.call_args.args
        assert args[1:] == ("a.pdf", "0" * 21, "Out of time", "back tomorrow")

    def test_invalid_queue_input_is_a_bad_request(self, module):
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(
                _event("createReviewQueue", {"input": {"id": "bad/name"}}), None
            )
        module._SERVICE.directory.queue_defs.put.assert_not_called()

    def test_delete_moves_items_through_the_service(self, module):
        module._SERVICE.delete_queue.return_value = 3
        assert (
            module.handler(_event("deleteReviewQueue", {"id": " Claims "}), None)
            is True
        )
        (caller, queue_id), _ = module._SERVICE.delete_queue.call_args
        assert queue_id == "claims" and caller.is_admin

    def test_delete_is_refused_while_an_item_is_finalizing(self, module):
        module._SERVICE.delete_queue.side_effect = ReviewConflict(
            "QUEUE_FINALIZING", "try again in a minute"
        )
        with pytest.raises(ValueError, match="QUEUE_FINALIZING"):
            module.handler(_event("deleteReviewQueue", {"id": "claims"}), None)

    def test_skip_review_is_skip_all_reviews_on_one_item(self, module):
        module._SERVICE.skip_all_reviews.return_value = (
            _model({"objectKey": "a.pdf"}),
            True,
        )
        result = module.handler(
            _event(
                "skipReviewItem",
                {
                    "objectKey": "a.pdf",
                    "cycleId": "0" * 21,
                    "reason": "Duplicate document",
                    "reviewNote": "dup",
                },
            ),
            None,
        )
        assert result == {"objectKey": "a.pdf"}
        (_caller, key, cycle), kwargs = module._SERVICE.skip_all_reviews.call_args
        assert (key, cycle) == ("a.pdf", "0" * 21)
        assert kwargs == {
            "reason": "Duplicate document",
            "review_note": "dup",
            "source": "review_queue",
        }

    def test_complete_passes_the_result_reason_and_note(self, module):
        module._SERVICE.complete.return_value = _model({"objectKey": "a.pdf"})
        module.handler(
            _event(
                "completeReviewItem",
                {
                    "objectKey": "a.pdf",
                    "cycleId": "0" * 21,
                    "reviewResult": "rerouted",
                    "reason": "fraud_team",
                    "reviewNote": "forged",
                },
            ),
            None,
        )
        _args, kwargs = module._SERVICE.complete.call_args
        assert kwargs == {
            "review_result": "rerouted",
            "reason": "fraud_team",
            "review_note": "forged",
            "answers": None,
            "drafts": None,
            "channel": None,
        }

    def test_move_passes_the_note(self, module):
        module._SERVICE.move.return_value = _model({"objectKey": "a.pdf"})
        module.handler(
            _event(
                "moveReviewItem",
                {
                    "objectKey": "a.pdf",
                    "cycleId": "0" * 21,
                    "targetQueue": "fraud",
                    "reviewNote": "for the fraud team",
                },
            ),
            None,
        )
        args = module._SERVICE.move.call_args.args
        assert args[1:] == ("a.pdf", "0" * 21, "fraud", "for the fraud team")

    @pytest.mark.parametrize(
        "field",
        [
            "releaseReviewItem",
            "completeReviewItem",
            "rejectReviewItem",
            "skipReviewItem",
            "moveReviewItem",
        ],
    )
    def test_note_is_not_an_alias(self, module, field):
        args = {
            "objectKey": "a.pdf",
            "cycleId": "0" * 21,
            "reason": "Other (see note)",
            "targetQueue": "fraud",
            "note": "n",
        }
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(_event(field, args), None)

    def test_take_over_routes_to_the_service_with_the_admin_caller(self, module):
        module._SERVICE.take_over.return_value = _model({"objectKey": "a.pdf"})
        result = module.handler(
            _event("takeOverReviewItem", {"objectKey": "a.pdf", "cycleId": "0" * 21}),
            None,
        )
        assert result == {"objectKey": "a.pdf"}
        (caller, key, cycle), _ = module._SERVICE.take_over.call_args
        assert (key, cycle) == ("a.pdf", "0" * 21)
        assert caller.is_admin and caller.email == "admin@example.com"

    def test_take_over_of_an_open_item_is_a_bad_request(self, module):
        module._SERVICE.take_over.side_effect = ReviewConflict(
            "NOT_ASSIGNED", "the item isn't assigned; claim it instead"
        )
        with pytest.raises(ValueError, match="NOT_ASSIGNED"):
            module.handler(
                _event(
                    "takeOverReviewItem", {"objectKey": "a.pdf", "cycleId": "0" * 21}
                ),
                None,
            )

    def test_delete_needs_an_id(self, module):
        with pytest.raises(ValueError, match="id is required"):
            module.handler(_event("deleteReviewQueue", {"id": " "}), None)

    def test_list_annotators_needs_the_user_pool(self, module, monkeypatch):
        monkeypatch.delenv("USER_POOL_ID", raising=False)
        with pytest.raises(ValueError, match="USER_POOL_ID"):
            module.handler(_event("listAnnotators"), None)

    def test_list_annotators_reads_the_pool(self, module, monkeypatch):
        # Only Annotators are assigned work; Reviewers claim theirs.
        monkeypatch.setenv("USER_POOL_ID", "pool-1")
        with patch.object(
            module, "annotator_emails", return_value=["a@x.com"]
        ) as emails:
            assert module.handler(_event("listAnnotators"), None) == ["a@x.com"]
        emails.assert_called_once_with("pool-1")

    def test_list_annotators_for_items_asks_the_service_who_can_take_them(
        self, module, monkeypatch
    ):
        # The Assign dialog: only the Annotators every selected item can go to, as
        # the service judges an assignee (queue membership and scope).
        monkeypatch.setenv("USER_POOL_ID", "pool-1")
        candidates = [object()]
        module._SERVICE.eligible_assignees.return_value = ["a@x.com"]
        items = [
            {"objectKey": "a.pdf", "cycleId": "0" * 21},
            {"objectKey": "b.pdf", "cycleId": "1" * 21},
        ]
        with patch.object(
            module, "annotator_candidates", return_value=candidates
        ) as listed:
            assert module.handler(_event("listAnnotators", {"items": items}), None) == [
                "a@x.com"
            ]
        listed.assert_called_once_with("pool-1")
        caller, refs, given = module._SERVICE.eligible_assignees.call_args.args
        assert caller.is_admin
        assert refs == [("a.pdf", "0" * 21), ("b.pdf", "1" * 21)]
        assert given is candidates

    @pytest.mark.parametrize(
        "items",
        [[], [{"objectKey": "a.pdf"}], [{"objectKey": "a.pdf", "cycleId": "x"}]],
        ids=["empty", "no-cycle", "bad-cycle"],
    )
    def test_list_annotators_refuses_malformed_items(self, module, monkeypatch, items):
        monkeypatch.setenv("USER_POOL_ID", "pool-1")
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(_event("listAnnotators", {"items": items}), None)

    def test_list_annotators_refuses_more_items_than_one_dialog_asks_about(
        self, module, monkeypatch
    ):
        monkeypatch.setenv("USER_POOL_ID", "pool-1")
        items = [{"objectKey": f"{i}.pdf", "cycleId": "0" * 21} for i in range(101)]
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            module.handler(_event("listAnnotators", {"items": items}), None)


@pytest.mark.unit
class TestQueueVersions:
    """``updateReviewQueue`` is checked against the version the caller read (#1727)."""

    def test_the_version_sent_is_the_one_checked(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = QueueDefinition(id="claims", version=7)
        module.handler(
            _event("updateReviewQueue", {"input": {"id": "claims", "version": 3}}),
            None,
        )
        # The caller's version, not the newer one read here: that is what makes a
        # save built from an old read fail instead of overwriting.
        assert store.put.call_args.kwargs == {"create": False, "expected_version": 3}

    def test_version_0_is_sent_on_as_0(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = QueueDefinition(id="claims", version=5)
        module.handler(
            _event("updateReviewQueue", {"input": {"id": "claims", "version": 0}}),
            None,
        )
        assert store.put.call_args.kwargs["expected_version"] == 0

    @pytest.mark.parametrize("bad", [-1, True, "2", 1.5])
    def test_a_malformed_version_is_a_bad_request(self, module, bad):
        store = module._SERVICE.directory.queue_defs
        with pytest.raises(ValueError, match="BAD_ARGUMENT: version"):
            module.handler(
                _event(
                    "updateReviewQueue", {"input": {"id": "claims", "version": bad}}
                ),
                None,
            )
        store.put.assert_not_called()

    def test_a_queue_never_listed_is_read_through_get(self, module):
        """The Default queue is seeded by a listing; an update before one still works."""
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = None
        store.get.return_value = QueueDefinition(id="default", version=1)
        module.handler(_event("updateReviewQueue", {"input": {"id": "default"}}), None)
        store.get.assert_called_once_with("default")
        assert store.put.call_args.kwargs["expected_version"] == 1

    def test_an_update_of_no_queue_names_no_version(self, module):
        store = module._SERVICE.directory.queue_defs
        store.put.side_effect = _echo
        store.read_current.return_value = None
        store.get.return_value = None
        module.handler(_event("updateReviewQueue", {"input": {"id": "ghost"}}), None)
        assert store.put.call_args.kwargs == {"create": False, "expected_version": None}

    def test_a_refused_update_is_a_bad_request_naming_the_code(self, module):
        store = module._SERVICE.directory.queue_defs
        store.read_current.return_value = QueueDefinition(id="claims", version=2)
        store.put.side_effect = ReviewConflict("QUEUE_CHANGED", "reload it")
        with pytest.raises(ValueError) as exc:
            module.handler(
                _event("updateReviewQueue", {"input": {"id": "claims", "version": 1}}),
                None,
            )
        assert type(exc.value) is ValueError
        assert str(exc.value).startswith("QUEUE_CHANGED: ")

    def test_the_view_carries_the_version(self, module):
        store = module._SERVICE.directory.queue_defs
        store.list_page.return_value = ([QueueDefinition(id="claims", version=9)], None)
        page = module.handler(_event("listReviewQueues"), None)
        (view,) = page["items"]
        assert view["version"] == 9

    def test_the_listing_reads_past_the_cache(self, module):
        store = module._SERVICE.directory.queue_defs
        store.list_page.return_value = ([], None)
        module.handler(_event("listReviewQueues"), None)
        (limit, cursor), kwargs = store.list_page.call_args
        assert cursor is None
        assert kwargs == {"fresh": True}


@pytest.fixture
def moto_module(module):
    """The handler over a real ``QueueDefStore`` on a moto table."""
    import boto3
    from moto import mock_aws

    from idp_common.dynamodb.client import DynamoDBClient
    from idp_common.review_queues.queue_defs import QueueDefStore

    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName="hitl",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        client = DynamoDBClient(table_name="hitl", region="us-east-1")
        module._SERVICE.directory.queue_defs = QueueDefStore(lambda: client)
        yield module


@pytest.mark.unit
class TestLostUpdateOnMoto:
    """Two Admins save forms built from one listing. Measured on moto, not DynamoDB."""

    def _form(self, view, **changes):
        form = {k: v for k, v in view.items() if k != "isDefaultQueue"}
        form.update(changes)
        return {"input": form}

    def test_the_second_save_is_refused_and_the_first_kept(self, moto_module):
        h = moto_module.handler
        h(_event("createReviewQueue", {"input": {"id": "claims"}}), None)
        (view,) = [
            q
            for q in h(_event("listReviewQueues"), None)["items"]
            if q["id"] == "claims"
        ]
        first = h(_event("updateReviewQueue", self._form(view, priority=80)), None)
        assert first["version"] == view["version"] + 1
        with pytest.raises(ValueError, match="^QUEUE_CHANGED: "):
            h(
                _event(
                    "updateReviewQueue",
                    self._form(view, eligibleAnnotators=["b@example.com"]),
                ),
                None,
            )
        (stored,) = [
            q
            for q in h(_event("listReviewQueues"), None)["items"]
            if q["id"] == "claims"
        ]
        assert (stored["priority"], stored["eligibleAnnotators"]) == (80, [])
        # Reloaded, the second Admin's save goes through.
        again = h(
            _event(
                "updateReviewQueue",
                self._form(stored, eligibleAnnotators=["b@example.com"]),
            ),
            None,
        )
        assert (again["priority"], again["eligibleAnnotators"]) == (
            80,
            ["b@example.com"],
        )

    def test_an_old_client_sending_no_version_still_saves(self, moto_module):
        h = moto_module.handler
        h(_event("createReviewQueue", {"input": {"id": "claims"}}), None)
        (view,) = [
            q
            for q in h(_event("listReviewQueues"), None)["items"]
            if q["id"] == "claims"
        ]
        h(_event("updateReviewQueue", self._form(view, priority=80)), None)
        old = {k: v for k, v in self._form(view, priority=20)["input"].items()}
        old.pop("version")
        saved = h(_event("updateReviewQueue", {"input": old}), None)
        assert (saved["priority"], saved["version"]) == (20, view["version"] + 2)
