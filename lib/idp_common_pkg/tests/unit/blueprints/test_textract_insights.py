# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Amazon Textract Insights as a BDA-mode service (idp_common.blueprints.textract_insights).

The schema rules pinned here were measured against the live CreateBlueprint API
in us-east-1: it rejects ``definitions``, ``instruction``, ``integer``,
``format``, inline objects, an empty description and an em dash, and accepts
``$defs``, ``description``, ``enum``, ``$ref`` properties and primitive arrays.
The job_metadata.json and completion-event shapes are copied from real jobs.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from idp_common.blueprints import backend as bk
from idp_common.blueprints import textract_insights as ti
from idp_common.blueprints.service import BlueprintService

REPO = Path(__file__).resolve().parents[5]

BDA_BLUEPRINT = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "class": "Payslip",
    "description": "An employee wage statement.",
    "type": "object",
    "definitions": {
        "Address": {
            "type": "object",
            "properties": {
                "City": {
                    "type": "string",
                    "inferenceType": "explicit",
                    "instruction": "City.",
                },
                "Zip": {
                    "type": "integer",
                    "inferenceType": "explicit",
                    "instruction": "Zip code.",
                    "format": "int",
                },
            },
        }
    },
    "properties": {
        "CompanyAddress": {"$ref": "#/definitions/Address", "instruction": "Employer."},
        "Rows": {
            "type": "array",
            "instruction": "Each row.",
            "items": {"$ref": "#/definitions/Address"},
        },
        "Tags": {"type": "array", "instruction": "Tags.", "items": {"type": "string"}},
        "PayDate": {
            "type": "string",
            "inferenceType": "explicit",
            "instruction": "x" * 700,
            "format": "date",
        },
        "Blank": {"type": "string", "inferenceType": "explicit", "instruction": "  "},
    },
}

# job_metadata.json from a real Textract Insights job (splitter on), trimmed.
TEXTRACT_JOB_METADATA = {
    "job_id": "15ae9c2a",
    "job_status": "PROCESSED",
    "output_metadata": [
        {
            "asset_id": 0,
            "asset_input_path": {
                "s3_bucket": "b",
                "s3_key": "input/lending_package.pdf",
            },
            "segment_metadata": [
                {
                    "extraction_path": "s3://b/out/15ae9c2a/0/extraction/0/result.json",
                    "custom_path": "s3://b/out/15ae9c2a/0/custom/0/result.json",
                    "custom_status": "MATCH",
                },
                {
                    "extraction_path": "s3://b/out/15ae9c2a/0/extraction/5/result.json",
                    "custom_status": "NO_MATCH",
                },
            ],
        }
    ],
}

BDA_JOB_METADATA = {
    "job_id": "j",
    "output_metadata": [
        {
            "asset_id": 0,
            "segment_metadata": [
                {
                    "standard_output_path": "s3://b/o/0/standard_output/0/result.json",
                    "custom_output_path": "s3://b/o/0/custom_output/0/result.json",
                    "custom_output_status": "MATCH",
                }
            ],
        }
    ],
}


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def assert_textract_dialect(schema: dict) -> None:
    assert "definitions" not in schema and "$schema" not in schema
    assert set(schema) <= {"class", "description", "$defs", "properties", "type"}
    for node in _walk(schema.get("properties", {})):
        assert "instruction" not in node
        assert "format" not in node
        assert node.get("type") != "integer"
        if "$ref" in node:
            assert node["$ref"].startswith("#/$defs/")
        if "description" in node:
            assert 1 <= len(node["description"]) <= ti.TEXTRACT_DESCRIPTION_MAX
    for node in _walk(schema.get("$defs", {})):
        assert "instruction" not in node and node.get("type") != "integer"


@pytest.mark.unit
class TestBackendSelection:
    def test_project_arn_names_its_service(self):
        assert (
            bk.backend_for_project_arn(
                "arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1"
            )
            == bk.BACKEND_TEXTRACT_INSIGHTS
        )
        assert (
            bk.backend_for_project_arn(
                "arn:aws-us-gov:textract:us-gov-west-1:123456789012:project/9feca0fb6bc1"
            )
            == bk.BACKEND_TEXTRACT_INSIGHTS
        )
        assert (
            bk.backend_for_project_arn(
                "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/abc"
            )
            == bk.BACKEND_BDA
        )
        assert bk.backend_for_project_arn(None) == bk.BACKEND_BDA
        assert bk.backend_for_project_arn("") == bk.BACKEND_BDA

    @pytest.mark.parametrize(
        "value,expected",
        [
            ("textract-insights", bk.BACKEND_TEXTRACT_INSIGHTS),
            ("Textract_Insights", bk.BACKEND_TEXTRACT_INSIGHTS),
            ("textract", bk.BACKEND_TEXTRACT_INSIGHTS),
            ("bedrock-data-automation", bk.BACKEND_BDA),
            (None, bk.BACKEND_BDA),
            ("something-else", bk.BACKEND_BDA),
        ],
    )
    def test_normalize_backend(self, value, expected):
        assert bk.normalize_backend(value) == expected

    def test_config_field_defaults_to_bda_and_normalizes(self):
        from idp_common.config.models import IDPConfig

        assert IDPConfig().blueprint_service == "bedrock-data-automation"
        assert (
            IDPConfig(blueprint_service="textract").blueprint_service
            == "textract-insights"
        )
        assert (
            IDPConfig(blueprint_service="").blueprint_service
            == "bedrock-data-automation"
        )
        with pytest.raises(Exception):
            IDPConfig(blueprint_service="sagemaker")

    def test_system_defaults_carry_the_setting(self):
        from idp_common.config.configuration_manager import ConfigurationManager

        root = REPO / "lib/idp_common_pkg/idp_common/config/system_defaults"
        for name in ("pattern-1.yaml", "pattern-2.yaml"):
            data = yaml.safe_load((root / name).read_text())
            assert data["blueprint_service"] == "bedrock-data-automation", name
        assert ConfigurationManager  # imported for its side effect of loading models


@pytest.mark.unit
class TestSchemaDialect:
    def test_translation_satisfies_every_measured_rule(self):
        out = ti.to_textract_schema(BDA_BLUEPRINT)
        assert_textract_dialect(out)
        assert out["$defs"]["Address"]["properties"]["Zip"] == {
            "type": "number",
            "inferenceType": "explicit",
            "description": "Zip code.",
        }
        assert out["properties"]["CompanyAddress"] == {
            "$ref": "#/$defs/Address",
            "description": "Employer.",
        }
        assert out["properties"]["Rows"]["items"] == {"$ref": "#/$defs/Address"}
        assert len(out["properties"]["PayDate"]["description"]) == 600
        assert out["properties"]["Blank"]["description"] == "-"
        # A definition body carries no description in either dialect.
        assert "description" not in out["$defs"]["Address"]

    def test_translation_is_deterministic_and_idempotent(self):
        once = ti.to_textract_schema(json.dumps(BDA_BLUEPRINT))
        assert ti.to_textract_schema(BDA_BLUEPRINT) == once
        assert ti.to_textract_schema(once) == once

    def test_read_back_is_bdas_dialect(self):
        back = ti.from_textract_schema(ti.to_textract_schema(BDA_BLUEPRINT))
        assert "definitions" in back and "$defs" not in back
        assert back["properties"]["CompanyAddress"]["$ref"] == "#/definitions/Address"
        assert (
            back["definitions"]["Address"]["properties"]["City"]["instruction"]
            == "City."
        )
        # BDA's dialect passes through unchanged.
        assert ti.from_textract_schema(BDA_BLUEPRINT) == BDA_BLUEPRINT

    def test_a_public_textract_blueprint_reads_back(self):
        public = {
            "class": "W2",
            "description": "IRS Form W-2.",
            "$defs": {
                "EmployerInfo": {
                    "properties": {
                        "ein": {
                            "type": "string",
                            "inferenceType": "explicit",
                            "description": "EIN.",
                        }
                    }
                }
            },
            "properties": {
                "employer": {"$ref": "#/$defs/EmployerInfo"},
                "wages": {
                    "type": "number",
                    "inferenceType": "explicit",
                    "description": "Box 1.",
                },
            },
        }
        svc = BlueprintService.__new__(BlueprintService)
        svc.blueprint_creator = _creator(MagicMock())
        svc._skipped_properties = []
        idp = svc.transform_bda_blueprint_to_idp_class_schema(public)
        assert idp["$id"] == "W2"
        assert idp["properties"]["wages"]["description"] == "Box 1."
        assert "EmployerInfo" in idp["$defs"]

    @pytest.mark.parametrize(
        "preset",
        ["lending-package-sample", "bank-statement-sample", "rvl-cdip", "fake-w2"],
    )
    def test_every_class_of_a_shipped_preset_translates(self, preset):
        """The real IDP-to-BDA transform followed by the Textract translation, for
        every class of the preset. The lending preset's six classes were also
        created live with this output and each read back byte-identical."""
        cfg = yaml.safe_load(
            (REPO / f"config_library/unified/{preset}/config.yaml").read_text()
        )
        svc = BlueprintService.__new__(BlueprintService)
        svc._skipped_properties = []
        classes = cfg.get("classes") or []
        assert classes
        for cls in classes:
            bda = svc._transform_json_schema_to_bedrock_blueprint(cls)
            assert_textract_dialect(ti.to_textract_schema(bda))


@pytest.mark.unit
class TestResultLayout:
    def test_layout_is_read_from_the_segment_keys(self):
        assert (
            bk.layout_for_job_metadata(TEXTRACT_JOB_METADATA)
            is bk.TEXTRACT_INSIGHTS_LAYOUT
        )
        assert bk.layout_for_job_metadata(BDA_JOB_METADATA) is bk.BDA_LAYOUT
        assert bk.layout_for_job_metadata({}) is bk.BDA_LAYOUT
        assert bk.layout_for_job_metadata(None) is bk.BDA_LAYOUT
        assert bk.TEXTRACT_INSIGHTS_LAYOUT.custom_dir == "custom"
        assert bk.TEXTRACT_INSIGHTS_LAYOUT.standard_dir == "extraction"

    def test_segments_gain_bdas_key_names(self):
        seg = bk.TEXTRACT_INSIGHTS_LAYOUT.normalize_segment(
            TEXTRACT_JOB_METADATA["output_metadata"][0]["segment_metadata"][0]
        )
        assert seg["custom_output_status"] == "MATCH"
        assert seg["custom_output_path"].endswith("/custom/0/result.json")
        assert seg["standard_output_path"].endswith("/extraction/0/result.json")
        no_match = bk.TEXTRACT_INSIGHTS_LAYOUT.normalize_segment(
            TEXTRACT_JOB_METADATA["output_metadata"][0]["segment_metadata"][1]
        )
        assert no_match["custom_output_status"] == "NO_MATCH"
        assert "custom_output_path" not in no_match
        bda = BDA_JOB_METADATA["output_metadata"][0]["segment_metadata"][0]
        assert bk.BDA_LAYOUT.normalize_segment(bda) == bda


def _creator(client):
    creator = ti.TextractInsightsBlueprintCreator.__new__(
        ti.TextractInsightsBlueprintCreator
    )
    creator.region = None
    creator.client = client
    return creator


@pytest.mark.unit
class TestBlueprintCreatorAdapter:
    def test_create_blueprint_sends_textracts_dialect(self):
        client = MagicMock()
        client.create_blueprint.return_value = {
            "BlueprintArn": "arn:aws:textract:r:1:blueprint/abc"
        }
        result = _creator(client).create_blueprint(
            "DOCUMENT", "stack-Payslip-1", json.dumps(BDA_BLUEPRINT)
        )
        sent = json.loads(client.create_blueprint.call_args.kwargs["Schema"])
        assert_textract_dialect(sent)
        assert result["status"] == "success"
        assert (
            result["blueprint"]["blueprintArn"] == "arn:aws:textract:r:1:blueprint/abc"
        )
        assert result["blueprint"]["blueprintName"] == "stack-Payslip-1"

    def test_project_blueprint_list_round_trips_through_bda_shapes(self):
        client = MagicMock()
        client.get_project.return_value = {
            "CustomConfiguration": {
                "Blueprints": [
                    {"BlueprintArn": "arn:a", "BlueprintVersion": "2"},
                    {"BlueprintArn": "arn:b"},
                ]
            }
        }
        creator = _creator(client)
        assert creator.list_blueprints("arn:p") == {
            "blueprints": [
                {"blueprintArn": "arn:a", "blueprintVersion": "2"},
                {"blueprintArn": "arn:b"},
            ]
        }
        creator.bulk_update_data_automation_project(
            "arn:p",
            [
                {"blueprintArn": "arn:b", "blueprintVersion": 3},
                {"blueprintArn": "arn:c", "blueprintVersion": "1"},
            ],
        )
        sent = client.update_project.call_args.kwargs["CustomConfiguration"][
            "Blueprints"
        ]
        assert sent == [
            {"BlueprintArn": "arn:a", "BlueprintVersion": "2"},
            {"BlueprintArn": "arn:b", "BlueprintVersion": "3"},
            {"BlueprintArn": "arn:c", "BlueprintVersion": "1"},
        ]

    def test_project_with_no_custom_configuration_lists_none(self):
        client = MagicMock()
        client.get_project.return_value = {"ProjectArn": "arn:p"}
        assert _creator(client).list_blueprints("arn:p") is None

    def test_create_project_needs_no_bootstrap_blueprint_and_splits(self):
        client = MagicMock()
        client.create_project.return_value = {
            "ProjectArn": "arn:p",
            "Status": "COMPLETED",
        }
        assert _creator(client).create_data_automation_project("n", "d") == {
            "projectArn": "arn:p"
        }
        kwargs = client.create_project.call_args.kwargs
        assert "CustomConfiguration" not in kwargs
        assert kwargs["SplitterConfiguration"] == {"State": "ENABLED"}
        types = kwargs["ExtractionConfiguration"]["Granularity"]["Types"]
        assert "PAGE" in types and "ELEMENT" in types
        assert (
            "MARKDOWN"
            in kwargs["ExtractionConfiguration"]["OutputFormat"]["TextFormat"]["Types"]
        )

    def test_failed_project_creation_reads_as_none(self):
        client = MagicMock()
        client.create_project.return_value = {"ProjectArn": "arn:p", "Status": "FAILED"}
        assert _creator(client).create_data_automation_project("n", "d") is None

    def test_delete_blueprint_removes_versions_first(self):
        client = MagicMock()
        assert _creator(client).delete_blueprint("arn:b", "2") is True
        calls = [c.kwargs for c in client.delete_blueprint.call_args_list]
        assert calls == [
            {"BlueprintArn": "arn:b", "BlueprintVersion": "1"},
            {"BlueprintArn": "arn:b", "BlueprintVersion": "2"},
            {"BlueprintArn": "arn:b"},
        ]

    def test_list_with_prefix_paginates_account_blueprints(self):
        client = MagicMock()
        client.list_blueprints.side_effect = [
            {
                "Blueprints": [{"BlueprintArn": "a", "BlueprintName": "stack-A"}],
                "NextToken": "t",
            },
            {"Blueprints": [{"BlueprintArn": "b", "BlueprintName": "other-B"}]},
        ]
        found = _creator(client).list_all_blueprints_with_prefix("stack-")
        assert [b["blueprintArn"] for b in found] == ["a"]
        assert (
            client.list_blueprints.call_args_list[0].kwargs["ResourceOwner"]
            == "ACCOUNT"
        )
        assert client.list_blueprints.call_args_list[1].kwargs["NextToken"] == "t"


@pytest.mark.unit
class TestInvocation:
    def test_start_strips_the_trailing_slash_and_enables_eventbridge(self):
        client = MagicMock()
        client.start_document_insights.return_value = {"JobArn": "arn:job"}
        out = ti.start_document_insights(
            "arn:aws:textract:r:1:project/p",
            "s3://in/doc.pdf",
            "s3://w/doc.pdf/bda_responses/",
            client=client,
        )
        kwargs = client.start_document_insights.call_args.kwargs
        assert kwargs["OutputConfiguration"] == {
            "S3Uri": "s3://w/doc.pdf/bda_responses"
        }
        assert kwargs["NotificationConfiguration"] == {
            "EventBridgeConfiguration": {"State": "ENABLED"}
        }
        assert out == {"jobArn": "arn:job", "invocationArn": "arn:job"}

    def test_bda_service_routes_a_textract_project(self, monkeypatch):
        from idp_common.blueprints import runtime as bda_service

        client = MagicMock()
        client.start_document_insights.return_value = {"JobArn": "arn:job"}
        monkeypatch.setattr(bda_service, "textract_client", lambda: client)
        svc = bda_service.BlueprintRuntime(
            output_s3_uri="s3://w/k/bda_responses",
            dataAutomationProjectArn="arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1",
        )
        assert (
            svc.invoke_data_automation_async("s3://in/k")["invocationArn"] == "arn:job"
        )
        assert client.start_document_insights.call_args.kwargs["ProjectArn"].endswith(
            "project/9feca0fb6bc1"
        )

    def test_the_pool_is_sized_only_when_asked(self, monkeypatch):
        seen = []

        def fake_client(*_a, **kwargs):
            seen.append(kwargs["config"])
            return MagicMock()

        monkeypatch.setattr(ti.boto3, "client", fake_client)
        ti.textract_client("us-east-1", max_pool_connections=60)
        ti.textract_client("us-east-1")
        assert seen[0].max_pool_connections == 60
        assert seen[1].max_pool_connections == 10  # botocore's default

    def test_an_old_botocore_is_named(self, monkeypatch):
        fake = MagicMock(spec=["analyze_document"])
        monkeypatch.setattr(ti.boto3, "client", lambda *a, **k: fake)
        with pytest.raises(RuntimeError, match="1.44.8"):
            ti.textract_client("us-east-1")


@pytest.mark.unit
class TestSyncWiring:
    def test_service_picks_the_creator_from_backend_or_arn(self, monkeypatch):
        monkeypatch.setattr(
            "idp_common.blueprints.service.ConfigurationManager", MagicMock()
        )
        monkeypatch.setattr(ti, "textract_client", lambda region=None: MagicMock())
        svc = BlueprintService(backend="textract-insights")
        assert isinstance(svc.blueprint_creator, ti.TextractInsightsBlueprintCreator)
        assert svc._tracking_prefix() == "TextractInsightsProject#"
        svc = BlueprintService(
            dataAutomationProjectArn="arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1"
        )
        assert svc.is_textract_insights
        monkeypatch.setattr(
            "idp_common.blueprints.service.BDABlueprintCreator", MagicMock()
        )
        svc = BlueprintService()
        assert not svc.is_textract_insights
        assert svc._tracking_prefix() == "BdaProject#"

    def test_update_check_compares_in_the_services_dialect(self):
        """An unchanged class must not be re-versioned on every sync: the stored
        schema is Textract's dialect, so the comparison translates first."""
        svc = BlueprintService.__new__(BlueprintService)
        svc._skipped_properties = []
        svc.blueprint_creator = _creator(MagicMock())
        cfg = yaml.safe_load(
            (
                REPO / "config_library/unified/lending-package-sample/config.yaml"
            ).read_text()
        )
        cls = cfg["classes"][0]
        stored = ti.to_textract_schema(
            svc._transform_json_schema_to_bedrock_blueprint(cls)
        )
        assert svc._check_for_updates(cls, {"schema": json.dumps(stored)}) is False
        changed = json.loads(json.dumps(stored))
        first = next(iter(changed["properties"]))
        changed["properties"][first]["description"] = "something else"
        assert svc._check_for_updates(cls, {"schema": json.dumps(changed)}) is True

    def test_linked_project_on_the_other_service_is_not_reused(self):
        manager = MagicMock()
        manager.get_merged_configuration.return_value = MagicMock(
            blueprint_service="textract-insights"
        )
        manager.get_bda_project_arn.return_value = (
            "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/abc"
        )
        assert bk.linked_project_for_sync(manager, "v") == (
            None,
            bk.BACKEND_TEXTRACT_INSIGHTS,
        )
        # Reading from the service keeps the link it was given.
        arn, _ = bk.linked_project_for_sync(manager, "v", "bda_to_idp")
        assert arn and ":bedrock:" in arn
        manager.get_bda_project_arn.return_value = (
            "arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1"
        )
        assert bk.linked_project_for_sync(manager, "v")[0].endswith("9feca0fb6bc1")

    def test_unreadable_profile_keeps_bda(self):
        manager = MagicMock()
        manager.get_merged_configuration.side_effect = RuntimeError("boom")
        assert bk.configured_backend_for_version(manager, "v") == bk.BACKEND_BDA


@pytest.mark.unit
class TestReadBack:
    """Reading a service's blueprints back into IDP classes (``bda_to_idp``)."""

    @staticmethod
    def _service(creator=None):
        svc = BlueprintService.__new__(BlueprintService)
        svc._skipped_properties = []
        if creator is not None:
            svc.blueprint_creator = creator
        else:
            svc.blueprint_creator = MagicMock()
        return svc

    def test_an_array_of_objects_survives_the_bda_normalizer(self):
        """A pre-existing defect on both services: the normalizer replaced an
        array's ``{"$ref": ...}`` items with ``{"type": "string"}``, so a
        bda_to_idp sync turned every array of objects into an array of strings
        (measured on a deployed stack, for BDA and for Textract Insights)."""
        svc = self._service()
        normalized = svc._normalize_aws_blueprint_schema(BDA_BLUEPRINT)
        assert normalized["properties"]["Rows"]["items"] == {
            "$ref": "#/definitions/Address"
        }
        idp = svc.transform_bda_blueprint_to_idp_class_schema(normalized)
        assert idp["properties"]["Rows"]["items"] == {"$ref": "#/$defs/Address"}
        assert idp["properties"]["Tags"]["items"] == {"type": "string"}
        # A $ref field's instruction becomes its description, as on every field.
        assert idp["properties"]["CompanyAddress"] == {
            "$ref": "#/$defs/Address",
            "description": "Employer.",
        }

    @pytest.mark.parametrize(
        "preset", ["lending-package-sample", "bank-statement-sample"]
    )
    def test_textract_round_trip_is_exact(self, preset):
        """IDP class -> Textract blueprint -> IDP class -> Textract blueprint
        gives back the same blueprint, so bda_to_idp followed by idp_to_bda
        neither loses a field nor re-versions every blueprint."""
        svc = self._service(_creator(MagicMock()))
        cfg = yaml.safe_load(
            (REPO / f"config_library/unified/{preset}/config.yaml").read_text()
        )
        for cls in cfg["classes"]:
            stored = ti.to_textract_schema(
                svc._transform_json_schema_to_bedrock_blueprint(cls)
            )
            idp = svc.transform_bda_blueprint_to_idp_class_schema(
                svc._normalize_aws_blueprint_schema(stored)
            )
            again = ti.to_textract_schema(
                svc._transform_json_schema_to_bedrock_blueprint(idp)
            )
            assert again == stored, cls.get("$id")

    def test_a_repeat_sync_keeps_the_projects_pinned_versions(self):
        client = MagicMock()
        client.get_project.return_value = {
            "CustomConfiguration": {
                "Blueprints": [{"BlueprintArn": "arn:a", "BlueprintVersion": "3"}]
            }
        }
        _creator(client).bulk_update_data_automation_project(
            "arn:p", [{"blueprintArn": "arn:a", "blueprintVersion": None}]
        )
        sent = client.update_project.call_args.kwargs["CustomConfiguration"][
            "Blueprints"
        ]
        assert sent == [{"BlueprintArn": "arn:a", "BlueprintVersion": "3"}]


@pytest.mark.unit
def test_project_creation_needs_no_bootstrap_and_is_recorded_per_service(monkeypatch):
    import boto3
    from moto import mock_aws

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "cfg")
    monkeypatch.setenv("STACK_NAME", "stk")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="cfg",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        client = MagicMock()
        client.create_project.return_value = {
            "ProjectArn": "arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1",
            "Status": "COMPLETED",
        }
        svc = BlueprintService.__new__(BlueprintService)
        svc.backend = bk.BACKEND_TEXTRACT_INSIGHTS
        svc.region = "us-east-1"
        svc.blueprint_name_prefix = "stk"
        svc.blueprint_creator = _creator(client)
        arn = svc.get_or_create_project_for_version("v1")
        assert arn.endswith("project/9feca0fb6bc1")
        client.create_blueprint.assert_not_called()
        row = table.get_item(Key={"Configuration": "TextractInsightsProject#v1"})[
            "Item"
        ]
        assert row["ProjectArn"] == arn
        assert "Item" not in table.get_item(Key={"Configuration": "BdaProject#v1"})
        # A second call finds the recorded project instead of creating another.
        assert svc.get_or_create_project_for_version("v1") == arn
        assert client.create_project.call_count == 1


@pytest.mark.unit
class TestRuntimeOnTextractInsights:
    """BlueprintRuntime's synchronous helpers on a Textract Insights project."""

    PROJECT = "arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1"

    def _runtime(self, monkeypatch, client):
        from idp_common.blueprints import runtime

        monkeypatch.setattr(runtime, "textract_client", lambda: client)
        return runtime.BlueprintRuntime(
            output_s3_uri="s3://w/k/bda_responses",
            dataAutomationProjectArn=self.PROJECT,
        )

    def test_wait_polls_until_the_job_leaves_in_progress(self, monkeypatch):
        from idp_common.blueprints import runtime

        client = MagicMock()
        client.get_document_insights.side_effect = [
            {"Status": "QUEUED"},
            {"Status": "IN_PROGRESS"},
            {"Status": "SUCCEEDED"},
        ]
        monkeypatch.setattr(runtime.time, "sleep", lambda s: None)
        self._runtime(monkeypatch, client).wait_data_automation_invocation("arn:job")
        assert client.get_document_insights.call_count == 3

    def test_a_finished_job_reports_its_output_folder(self, monkeypatch):
        client = MagicMock()
        client.get_document_insights.return_value = {
            "Status": "Succeeded",  # read regardless of case
            "OutputConfiguration": {
                "S3Uri": "s3://w/k/bda_responses/j/job_metadata.json"
            },
        }
        out = self._runtime(monkeypatch, client).get_data_automation_invocation(
            "arn:job"
        )
        assert out == {
            "status": "success",
            "output_location": "s3://w/k/bda_responses/j",
        }

    def test_a_failed_job_reports_textracts_error(self, monkeypatch):
        client = MagicMock()
        client.get_document_insights.return_value = {
            "Status": "FAILED",
            "ErrorType": "InvalidDocument",
            "ErrorMessage": "Document format is invalid",
        }
        out = self._runtime(monkeypatch, client).get_data_automation_invocation(
            "arn:job"
        )
        assert out == {
            "status": "failed",
            "error_type": "InvalidDocument",
            "error_message": "Document format is invalid",
        }

    def test_a_single_blueprint_invocation_is_refused(self, monkeypatch):
        with pytest.raises(ValueError, match="not supported for a Textract"):
            self._runtime(monkeypatch, MagicMock()).invoke_data_automation_async(
                "s3://in/k", blueprintArn="arn:bp"
            )


@pytest.mark.unit
def test_an_inline_nested_textract_schema_is_read_back_at_every_depth():
    """A Textract blueprint whose nested object is inline (no $defs), as a project
    authored outside IDP can have: the nested description must become an
    instruction too, not be passed through as BDA's dialect."""
    native = {
        "class": "Invoice",
        "properties": {
            "vendor": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "inferenceType": "explicit",
                        "description": "Vendor name",
                    }
                },
            }
        },
    }
    back = ti.from_textract_schema(native)
    assert (
        back["properties"]["vendor"]["properties"]["name"]["instruction"]
        == "Vendor name"
    )
