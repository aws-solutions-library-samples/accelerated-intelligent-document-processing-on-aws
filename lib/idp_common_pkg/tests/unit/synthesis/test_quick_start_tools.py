# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for Quick Start Agent tool logic (the *_impl functions)."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import jsonschema
import pytest

pytestmark = pytest.mark.unit

GENERATION_JOB_SCHEMA = (
    Path(__file__).resolve().parents[5]
    / "feature-platform"
    / "idp-data-generator"
    / "contracts"
    / "generation-job.schema.json"
)


def _assert_is_generation_job(message):
    """The message is one the generator's processor reads, and holds nothing else."""
    assert GENERATION_JOB_SCHEMA.is_file(), (
        f"the generator's job contract is not at {GENERATION_JOB_SCHEMA}; if the "
        "extension moved, point this at its contracts/generation-job.schema.json"
    )
    schema = json.loads(GENERATION_JOB_SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(message)


SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "Paystub",
    "x-aws-idp-document-type": "Paystub",
    "type": "object",
    "description": "pay",
    "properties": {
        "NetPay": {
            "type": "number",
            "description": "net",
            "x-aws-idp-evaluation-method": "NUMERIC_EXACT",
        }
    },
}


ADMIN = {"cognito:groups": ["Admin"], "email": "admin@example.com", "sub": "a"}
SCOPED_AUTHOR = {
    "cognito:groups": ["Author"],
    "email": "author@example.com",
    "sub": "b",
}


@pytest.fixture(autouse=True)
def _admin_caller():
    """The generation tools read the signed-in caller; these tests run as an Admin
    unless they record another caller themselves."""
    from idp_common.agents.common.caller_context import caller_scope

    with caller_scope(ADMIN):
        yield


def _mock_bedrock(text):
    mc = Mock()
    mc.invoke_model.return_value = {}
    mc.extract_text_from_response.return_value = text
    return mc


class TestSearchCatalog:
    def test_empty_when_no_config_classes_or_schemas(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(bt, "_all_config_classes", return_value=[]):
            out = json.loads(bt.search_catalog_impl("employee paystub"))
        assert out["matched"] is False

    def test_indexes_config_classes(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt
        from idp_common.synthesis import catalog as catalog_mod

        captured = {}

        def _fake_match(prompt, entries, **_kw):
            captured["entries"] = entries
            return entries[0] if entries else None

        with (
            patch.object(bt, "_all_config_classes", return_value=[SCHEMA]),
            patch.object(catalog_mod, "match_catalog", side_effect=_fake_match),
        ):
            out = json.loads(bt.search_catalog_impl("paystub"))

        # The user's existing Paystub class was indexed into the catalog.
        assert [e.name for e in captured["entries"]] == ["Paystub"]
        assert out["matched"] is True
        assert out["name"] == "Paystub"

    def test_config_load_failure_degrades(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        # _all_config_classes swallows errors and returns [] -> empty catalog.
        with patch.object(bt, "_all_config_classes", return_value=[]):
            out = json.loads(bt.search_catalog_impl("anything"))
        assert out["matched"] is False


class TestEstimateAndAvailability:
    def test_estimate_returns_json(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        out = json.loads(bt.estimate_generation_cost_impl(5, 7))
        assert out["documents"] == 5
        assert "estimated_usd_low" in out

    def test_availability_reports_unavailable(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(bt, "_generation_queue_url", return_value=None):
            assert "NOT available" in bt.check_generator_availability_impl()

    def test_availability_reports_available_when_extension_installed(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"):
            assert "is available" in bt.check_generator_availability_impl()


class TestAuthorTool:
    def test_authors_schema(self):
        import idp_common.bedrock as bedrock_mod
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(
            bedrock_mod, "BedrockClient", return_value=_mock_bedrock(json.dumps(SCHEMA))
        ):
            out = json.loads(bt.author_schema_from_prompt_impl("a paystub"))
            assert out["$id"] == "Paystub"


class TestRequestGenerationGuards:
    def test_blocks_when_extension_not_installed(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(bt, "_generation_queue_url", return_value=None):
            out = json.loads(
                bt.request_document_generation_impl(json.dumps(SCHEMA), "v1")
            )
            assert out["enqueued"] is False
            assert "not installed" in out["reason"]

    def test_enqueues_to_discovered_extension_queue(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        sent = {}

        def _capture(queue_url, message):
            sent["url"] = queue_url
            sent["body"] = message

        mgr = Mock()
        mgr.list_config_versions.return_value = [{"versionName": "v1"}]
        with (
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation", side_effect=_capture),
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
        ):
            out = json.loads(
                bt.request_document_generation_impl(
                    json.dumps(SCHEMA), "v1", doc_count=4
                )
            )
        assert out["enqueued"] is True
        assert sent["url"] == "https://sqs/q"
        assert sent["body"]["targetVersion"] == "v1"
        assert sent["body"]["docCount"] == 4
        assert sent["body"]["preauthoredSchema"] == SCHEMA
        assert sent["body"]["writer"] == {"admin": True, "scope": None}
        _assert_is_generation_job(sent["body"])

    @pytest.mark.parametrize(
        ("version", "listed"),
        [
            ("default", []),
            ("docsplit", [{"versionName": "docsplit", "managed": True}]),
        ],
    )
    def test_a_protected_profile_is_refused_before_anything_is_queued(
        self, version, listed
    ):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.list_config_versions.return_value = listed
        with (
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation") as enqueue,
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
        ):
            out = json.loads(
                bt.request_document_generation_impl(json.dumps(SCHEMA), version)
            )
        assert out["enqueued"] is False
        assert out["refused"] is True
        enqueue.assert_not_called()

    @pytest.mark.parametrize(
        "schema_text,key,expected",
        [
            ("[1, 2]", "error", "schema_text must be a JSON object"),
            (
                json.dumps({**SCHEMA, "properties": {"Pay": {"$ref": "#/$defs/X"}}}),
                "reason",
                "$ref target not found",
            ),
        ],
    )
    def test_refuses_a_schema_it_cannot_generate_from(self, schema_text, key, expected):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        enqueue = Mock()
        with (
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation", enqueue),
        ):
            out = json.loads(bt.request_document_generation_impl(schema_text, "v1"))
        assert expected in out[key]
        assert out.get("enqueued") is not True
        enqueue.assert_not_called()

    @pytest.mark.parametrize(
        ("version", "existing"),
        [
            ("other", True),  # exists, outside the scope
            ("brand-new", False),  # new, and no pattern entry covers it
        ],
    )
    def test_a_profile_the_caller_may_not_write_is_refused(self, version, existing):
        from idp_common.agents.common.caller_context import caller_scope
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt
        from idp_common.config.configuration_manager import ProfileWriteCheck

        mgr = Mock()
        mgr.list_config_versions.return_value = [{"versionName": "other"}]
        mgr.profile_write_check.side_effect = lambda profile, scope: ProfileWriteCheck(
            None if existing else f"Configuration Profile '{profile}' does not exist",
            exists=existing,
        )
        with (
            caller_scope(SCOPED_AUTHOR, config_scope=["claims-*"]),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation") as enqueue,
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
        ):
            out = json.loads(
                bt.request_document_generation_impl(json.dumps(SCHEMA), version)
            )
        assert out["enqueued"] is False
        assert out["refused"] is True
        assert version in out["reason"]
        enqueue.assert_not_called()

    def test_a_profile_in_scope_is_queued_with_the_writer(self):
        from idp_common.agents.common.caller_context import caller_scope
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt
        from idp_common.config.configuration_manager import ProfileWriteCheck

        sent = {}
        mgr = Mock()
        mgr.list_config_versions.return_value = [{"versionName": "claims-a"}]
        mgr.profile_write_check.return_value = ProfileWriteCheck(None, exists=True)
        with (
            caller_scope(SCOPED_AUTHOR, config_scope=["claims-*"]),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(
                bt, "_enqueue_generation", side_effect=lambda u, m: sent.update(m)
            ),
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
        ):
            out = json.loads(
                bt.request_document_generation_impl(json.dumps(SCHEMA), "claims-a")
            )
        assert out["enqueued"] is True
        assert sent["writer"] == {"admin": False, "scope": ["claims-*"]}
        _assert_is_generation_job(sent)

    def test_a_turn_with_no_recorded_caller_queues_nothing(self):
        from idp_common.agents.common.caller_context import caller_scope
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with (
            caller_scope(None),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation") as enqueue,
            patch("idp_common.config.configuration_manager.ConfigurationManager"),
        ):
            out = json.loads(
                bt.request_document_generation_impl(json.dumps(SCHEMA), "v1")
            )
        assert out["enqueued"] is False
        assert out["refused"] is True
        enqueue.assert_not_called()

    def test_queue_url_from_arn(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        url = bt._queue_url_from_arn(
            "arn:aws:sqs:us-east-1:123456789012:idp-feature-BootstrapQueue"
        )
        assert url == (
            "https://sqs.us-east-1.amazonaws.com/123456789012/"
            "idp-feature-BootstrapQueue"
        )


class TestGenerateFromExistingConfig:
    def test_list_config_versions(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.list_config_versions.return_value = [
            {"versionName": "v1", "isActive": True, "description": "d"}
        ]
        mgr.get_raw_configuration.return_value = {"classes": [SCHEMA]}
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=mgr,
        ):
            out = json.loads(bt.list_config_versions_impl())
        assert out["versions"][0]["versionName"] == "v1"
        assert out["versions"][0]["classes"] == ["Paystub"]
        assert out["versions"][0]["managed"] is False

    def test_generate_from_existing_enqueues(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.get_raw_configuration.return_value = {"classes": [SCHEMA]}
        sent = {}

        def _capture(queue_url, message):
            sent["body"] = message

        with (
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation", side_effect=_capture),
        ):
            out = json.loads(
                bt.generate_from_existing_config_impl("v1", "Paystub", doc_count=2)
            )
        assert out["enqueued"] is True
        assert sent["body"]["targetVersion"] == "v1"
        assert sent["body"]["docCount"] == 2
        _assert_is_generation_job(sent["body"])
        assert sent["body"]["fromExistingConfig"] is True
        assert sent["body"]["configVersion"] == "v1"
        assert sent["body"]["className"] == "Paystub"
        assert "preauthoredSchema" not in sent["body"]

    def test_generate_from_existing_refuses_a_profile_outside_scope(self):
        from idp_common.agents.common.caller_context import caller_scope
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.get_raw_configuration.return_value = {"classes": [SCHEMA]}
        with (
            caller_scope(SCOPED_AUTHOR, config_scope=["claims-*"]),
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation") as enqueue,
        ):
            out = json.loads(bt.generate_from_existing_config_impl("other", "Paystub"))
        assert out["enqueued"] is False
        assert out["refused"] is True
        mgr.get_raw_configuration.assert_not_called()
        enqueue.assert_not_called()

    def test_generate_from_existing_in_scope_carries_the_writer(self):
        from idp_common.agents.common.caller_context import caller_scope
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.get_raw_configuration.return_value = {"classes": [SCHEMA]}
        sent = {}
        with (
            caller_scope(SCOPED_AUTHOR, config_scope=["claims-*"]),
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(
                bt, "_enqueue_generation", side_effect=lambda u, m: sent.update(m)
            ),
        ):
            out = json.loads(
                bt.generate_from_existing_config_impl("claims-a", "Paystub")
            )
        assert out["enqueued"] is True
        assert sent["writer"] == {"admin": False, "scope": ["claims-*"]}
        _assert_is_generation_job(sent)

    def test_generate_from_existing_refuses_a_class_it_cannot_convert(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        broken = {**SCHEMA, "properties": {"Pay": {"$ref": "#/$defs/Missing"}}}
        mgr = Mock()
        mgr.get_raw_configuration.return_value = {"classes": [broken]}
        enqueue = Mock()
        with (
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
            patch.object(bt, "_enqueue_generation", enqueue),
        ):
            out = json.loads(bt.generate_from_existing_config_impl("v1", "Paystub"))
        assert out["enqueued"] is False
        assert "$ref target not found" in out["reason"]
        enqueue.assert_not_called()

    def test_generate_from_existing_missing_class(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.get_raw_configuration.return_value = {"classes": [SCHEMA]}
        with (
            patch(
                "idp_common.config.configuration_manager.ConfigurationManager",
                return_value=mgr,
            ),
            patch.object(bt, "_generation_queue_url", return_value="https://sqs/q"),
        ):
            out = json.loads(
                bt.generate_from_existing_config_impl("v1", "DoesNotExist")
            )
        assert out["enqueued"] is False
        assert "Paystub" in out["availableClasses"]


class TestListAvailableExtensions:
    def test_unavailable_when_table_env_missing(self, monkeypatch):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        monkeypatch.delenv("INSTALLED_FEATURES_TABLE", raising=False)
        out = json.loads(bt.list_available_extensions_impl())
        assert out["available"] is False
        assert out["extensions"] == []

    def test_lists_installed_extensions_sorted(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        rows = [
            {
                "featureId": "idp-data-generator",
                "displayName": "Test Set Generator",
                "installedVersion": "0.1.0",
                "featureApiEndpoint": "https://gen.example.com",
            },
            {
                "featureId": "idp-auto-optimizer",
                "displayName": "Auto Optimizer",
                "installedVersion": "0.1.3",
                "featureApiEndpoint": "https://tune.example.com",
            },
        ]
        with patch.object(bt, "_installed_features", return_value=rows):
            out = json.loads(bt.list_available_extensions_impl())

        assert out["available"] is True
        # sorted by displayName: "Auto Optimizer" < "Test Set Generator"
        assert [e["featureId"] for e in out["extensions"]] == [
            "idp-auto-optimizer",
            "idp-data-generator",
        ]

    def test_platform_disabled_degrades(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        # _installed_features returns None when the registry is unavailable
        # (env unset or the table read failed).
        with patch.object(bt, "_installed_features", return_value=None):
            out = json.loads(bt.list_available_extensions_impl())

        assert out["available"] is False
        assert out["extensions"] == []


class TestListSampleDocuments:
    def test_unavailable_when_bucket_env_missing(self, monkeypatch):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        monkeypatch.delenv("CONFIGURATION_BUCKET", raising=False)
        out = json.loads(bt.list_sample_documents_impl())
        assert out["available"] is False
        assert out["samples"] == []

    def test_reads_manifest_from_configuration_bucket(self, monkeypatch):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        monkeypatch.setenv("CONFIGURATION_BUCKET", "cfg-bucket")
        manifest = {
            "schemaVersion": "1.0",
            "samples": [
                {
                    "id": "lending_package",
                    "name": "Lending Package",
                    "kind": "document",
                },
                {"id": "w2", "name": "W-2 Forms", "kind": "batch", "fileCount": 20},
            ],
        }

        class _Body:
            def read(self):
                return json.dumps(manifest).encode("utf-8")

        class _S3:
            def get_object(self, Bucket, Key):
                assert Bucket == "cfg-bucket"
                assert Key == "config_library/samples-manifest.json"
                return {"Body": _Body()}

        with patch("boto3.client", return_value=_S3()):
            out = json.loads(bt.list_sample_documents_impl())

        assert out["available"] is True
        assert [s["id"] for s in out["samples"]] == ["lending_package", "w2"]

    def test_missing_manifest_degrades_gracefully(self, monkeypatch):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        monkeypatch.setenv("CONFIGURATION_BUCKET", "cfg-bucket")

        class _S3:
            def get_object(self, Bucket, Key):
                raise Exception("NoSuchKey")

        with patch("boto3.client", return_value=_S3()):
            out = json.loads(bt.list_sample_documents_impl())

        assert out["available"] is False
        assert out["samples"] == []


class TestActivateConfigVersion:
    def test_activates_the_named_version(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.list_config_versions.return_value = [{"versionName": "bootstrap-paystub"}]
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=mgr,
        ):
            out = json.loads(bt.activate_config_version_impl("bootstrap-paystub"))
        mgr.activate_version.assert_called_once_with("bootstrap-paystub")
        assert out == {"config_version": "bootstrap-paystub", "activated": True}

    def test_rejects_an_empty_name_without_touching_configuration(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager"
        ) as manager:
            out = json.loads(bt.activate_config_version_impl(""))
        manager.assert_not_called()
        assert out == {
            "activated": False,
            "refused": False,
            "error": "version_name is required",
        }

    def test_reports_a_failed_activation_instead_of_raising(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.list_config_versions.return_value = []
        mgr.activate_version.side_effect = ValueError("version not found")
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=mgr,
        ):
            out = json.loads(bt.activate_config_version_impl("missing"))
        assert out == {
            "config_version": "missing",
            "activated": False,
            "refused": False,
            "error": "version not found",
        }

    @pytest.mark.parametrize(
        ("version", "listed"),
        [
            ("default", [{"versionName": "default", "isActive": False}]),
            ("docsplit", [{"versionName": "docsplit", "managed": True}]),
        ],
    )
    def test_a_protected_profile_is_refused_before_anything_is_activated(
        self, version, listed
    ):
        """The same profiles the write tools refuse; none of them is activated."""
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.list_config_versions.return_value = listed
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=mgr,
        ):
            out = json.loads(bt.activate_config_version_impl(version))
        mgr.activate_version.assert_not_called()
        assert out["activated"] is False
        assert out["refused"] is True
        assert "View/Edit Configuration" in out["error"]

    def test_an_unreadable_profile_list_activates_nothing(self):
        """A listing that cannot be read is not taken to mean "nothing is managed"."""
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.list_config_versions.side_effect = RuntimeError("table unavailable")
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=mgr,
        ):
            out = json.loads(bt.activate_config_version_impl("quickstart-1"))
        mgr.activate_version.assert_not_called()
        assert out == {
            "config_version": "quickstart-1",
            "activated": False,
            "refused": False,
            "error": "The profile could not be checked; try again.",
        }


class TestRefineSchema:
    def test_reauthors_from_the_current_schema_keeping_its_class(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        refined = {**SCHEMA, "description": "pay, refined"}
        with patch.object(
            bt.schema_author, "author_class_schema", return_value=refined
        ) as author:
            out = json.loads(
                bt.refine_schema_impl(json.dumps(SCHEMA), "add the pay date")
            )
        author.assert_called_once_with(
            "add the pay date", class_name="Paystub", seed_schema=SCHEMA
        )
        assert out == refined

    def test_rejects_a_schema_that_is_not_json(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(bt.schema_author, "author_class_schema") as author:
            out = json.loads(bt.refine_schema_impl("{not json", "add a field"))
        author.assert_not_called()
        assert "not valid JSON" in out["error"]

    def test_reports_when_no_valid_schema_comes_back(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch.object(bt.schema_author, "author_class_schema", return_value=None):
            out = json.loads(bt.refine_schema_impl(json.dumps(SCHEMA), "x"))
        assert out == {"error": "Could not refine the schema"}


class TestGetClassSchema:
    OTHER = {**SCHEMA, "$id": "W2", "x-aws-idp-document-type": "W2"}

    def _get(self, raw, version="v1", class_name=""):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        mgr = Mock()
        mgr.get_raw_configuration.return_value = raw
        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager",
            return_value=mgr,
        ):
            out = json.loads(bt.get_class_schema_impl(version, class_name))
        return out, mgr

    def test_returns_the_only_class_when_no_name_is_given(self):
        out, mgr = self._get({"classes": [SCHEMA]})
        mgr.get_raw_configuration.assert_called_once_with("Config", "v1")
        assert out == {"versionName": "v1", "schema": SCHEMA}

    def test_returns_the_named_class(self):
        out, _ = self._get({"classes": [SCHEMA, self.OTHER]}, class_name="W2")
        assert out["schema"]["$id"] == "W2"

    def test_asks_for_a_name_when_the_version_holds_several_classes(self):
        out, _ = self._get({"classes": [SCHEMA, self.OTHER]})
        assert "specify class_name" in out["error"]
        assert out["availableClasses"] == ["Paystub", "W2"]

    def test_names_the_classes_it_has_when_the_named_one_is_missing(self):
        out, _ = self._get({"classes": [SCHEMA]}, class_name="Invoice")
        assert "Invoice" in out["error"]
        assert out["availableClasses"] == ["Paystub"]

    def test_reports_a_version_that_does_not_exist(self):
        out, _ = self._get(None, version="gone")
        assert out == {"error": "Config version 'gone' not found"}

    def test_requires_a_version_name(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        out = json.loads(bt.get_class_schema_impl(""))
        assert out == {"error": "version_name is required"}


class TestCreateConfigVersionErrors:
    def test_invalid_json_is_a_failure_without_accessing_configuration(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        with patch(
            "idp_common.config.configuration_manager.ConfigurationManager"
        ) as manager:
            out = json.loads(bt.create_config_version_impl("{", "v1"))

        manager.assert_not_called()
        assert out == {
            "activated": False,
            "refused": False,
            "error": "schema_text is not valid JSON",
        }

    @staticmethod
    def _create(merge_error):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt
        from idp_common.synthesis import bootstrap as bootstrap_mod

        with (
            patch("idp_common.config.configuration_manager.ConfigurationManager"),
            patch.object(
                bootstrap_mod, "merge_class_into_version", side_effect=merge_error
            ),
        ):
            return json.loads(bt.create_config_version_impl(json.dumps(SCHEMA), "v1"))

    def test_a_protected_profile_is_reported_as_refused(self):
        from idp_common.synthesis import bootstrap as bootstrap_mod

        out = self._create(bootstrap_mod.ProtectedProfileError("stack-managed"))
        assert out["refused"] is True
        assert out["activated"] is False
        assert "stack-managed" in out["error"]

    def test_a_failed_save_is_not_reported_as_a_refusal(self):
        out = self._create(RuntimeError("throttled"))
        assert out["refused"] is False
        assert "try again" in out["error"]
        assert "throttled" not in out["error"]


class TestSetProcessingOptionsTool:
    @staticmethod
    def _call(*args, error=None, applied=None):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt
        from idp_common.synthesis import bootstrap as bootstrap_mod

        with (
            patch("idp_common.config.configuration_manager.ConfigurationManager"),
            patch.object(
                bootstrap_mod,
                "set_processing_options",
                side_effect=error,
                return_value=applied,
            ) as setter,
        ):
            return json.loads(bt.set_processing_options_impl(*args)), setter

    def test_it_reports_what_it_applied(self):
        applied = {"summarization.enabled": False, "extraction.mode": "advanced"}
        out, setter = self._call("v1", "", False, True, applied=applied)
        assert out == {"config_version": "v1", "applied": applied}
        assert setter.call_args.kwargs["summaries"] is False
        assert setter.call_args.kwargs["long_tables"] is True

    def test_a_protected_profile_is_reported_as_refused(self):
        from idp_common.synthesis import bootstrap as bootstrap_mod

        out, _ = self._call(
            "docsplit", "one", None, error=bootstrap_mod.ProtectedProfileError("x")
        )
        assert out["refused"] is True

    def test_a_bad_request_is_not_a_refusal(self):
        out, _ = self._call("v1", "two", None, error=ValueError("must be one of"))
        assert out["refused"] is False
        assert "must be one of" in out["error"]

    def test_a_profile_that_no_longer_validates_is_not_reported_raw(self):
        from pydantic import BaseModel

        class _Strict(BaseModel):
            n: int

        try:
            _Strict.model_validate({"n": "not a number, stored secret"})
        except Exception as e:
            error = e
        out, _ = self._call("v1", "", None, True, error=error)
        assert out["refused"] is False
        assert "does not pass validation" in out["error"]
        assert "stored secret" not in out["error"]

    def test_a_failed_save_says_to_try_again(self):
        out, _ = self._call("v1", "one", None, error=RuntimeError("throttled"))
        assert out["refused"] is False
        assert "try again" in out["error"]
        assert "throttled" not in out["error"]

    def test_a_missing_profile_name_has_the_documented_shape(self):
        from idp_common.agents.quick_start.tools import bootstrap_tools as bt

        out = json.loads(bt.set_processing_options_impl("", "one"))
        assert out == {
            "config_version": "",
            "refused": False,
            "error": "version_name is required",
        }
